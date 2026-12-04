"""One process-owned projector of retained MID captures, not MID recovery."""
import asyncio
import base64
import contextlib
import time
from datetime import datetime, timezone

from .mid_archive import (ERRORS, REJECTION_REASONS, archive_bytes, archive_index_hold,
                          capture_id, pending_prefix, projection_diagnostic, projection_paused, require,
                          source_path, space_identity, validate_record)
from .mid_policy import projection_eligibility

import logging

logger = logging.getLogger(__name__)


# A manual retry answers an interactive request, whose transport does not wait
# long: its LONG probes keep this fixed budget, whatever a pass is given.
_RETRY_TIMEOUT_SECONDS = 60.0


def _long_timeout_seconds():
    """The operator's budget for all the LONG calls of one capture in a pass."""
    from ..config import get_settings
    return float(get_settings().mid_archive_projection_timeout_seconds)


class _JobFailure(ValueError):
    def __init__(self, code, diagnostic):
        super().__init__(code)
        self.diagnostic = diagnostic


class MidArchiveProjector:
    def __init__(self, storage=None, long_engine=None, registry=None, locks=None, clock=time.time):
        from .engines import get_engine_registry
        from .locks import get_lock_manager
        from .storage import get_storage
        self.storage = storage if storage is not None else get_storage()
        self.registry = registry if registry is not None else get_engine_registry()
        self.long_engine = long_engine if long_engine is not None else self.registry.long_engine()
        self.locks = locks if locks is not None else get_lock_manager()
        self.clock = clock
        self._run_lock = asyncio.Lock()

    async def run_once(self):
        """Discover only current live-space prefixes; never sweep old backups."""
        from ..config import get_settings
        if not get_settings().mid_auto_archive:
            return
        async with self._run_lock:
            for prefix in await self.storage.list_prefixes(''):
                space_id = prefix.rstrip('/')
                if not space_id or space_id.startswith('_'):
                    continue
                await self.run_space(space_id)

    async def run_space(self, space_id):
        from ..config import get_settings
        # The single per-space admission point (#1993): an excluded space's
        # pending prefix is not even listed, so its backlog stays as is.
        try:
            if await projection_eligibility(get_settings(), space_id) != 'eligible':
                return
            items = await self.storage.list_objects(pending_prefix(space_id))
            for item in items:
                from hivemind_inference.selective_maintenance import operation
                async with operation('core', space_id, 'mutation'), self.locks.space_lifecycle(space_id):
                    await self._project_record(space_id, item['Key'])
        except asyncio.CancelledError:
            raise
        except Exception:
            # Storage outage leaves all persisted work retryable next pass.
            return {'error': 'projection_unavailable'}

    async def _local(self, record, space_id, effect):
        """#2962: an ``off`` capture's own effect runs behind the maintenance pause."""
        if isinstance(record, dict) and 'submission' in record:
            from .local_mode import local_effect
            return await local_effect(space_id, 'background', effect)
        return await effect()

    async def _save(self, key, record, *, failed=False):
        await self._local(record, record.get('space_id') if isinstance(record, dict) else None,
                          lambda: self.storage.put_json(key, record))
        require(await self.storage.get_json(key) == record)
        from .analytics.activity import archive as observe_archive
        if record.get("error") != "identity_changed":
            observe_archive(record["space_id"], record, failed=failed)

    async def _project_record(self, space_id, key):
        from .write_sink import DirectLocalWriteSink
        record = None
        capture_scope = None
        job_scope = None
        phase, bank_path = 'destination', None
        try:
            from ..config import get_settings
            if await projection_eligibility(get_settings(), space_id) != 'eligible':
                return
            # Both objects are re-read under the lifecycle lock. A stale list
            # cannot resurrect a record removed by delete/recreate.
            raw = await self.storage.get_json(key)
            if raw is None:
                return
            record = validate_record(raw, space_id, key)
            record.setdefault('completed', [])
            from .analytics.activity import archive as observe_archive
            if projection_paused(record) or self.clock() < record['next_attempt_at']:
                return
            # LOCAL-2 (§7.5): a capture of another auth mode epoch is held:
            # retained unchanged, never submitted, never deleted.
            if await self._held(record, space_id):
                record = None
                return
            if 'submission' in record:
                # #2913: an ``off`` capture's proven submission is the local
                # authority of its own LONG binding and ingestion, bound to
                # this task only; ``_held`` rechecks it before each effect.
                from .local_mode import local_job_scope
                job_scope = local_job_scope(record['submission'], space_id)
                job_scope.__enter__()
            from .auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
            if runtime is not None and runtime.native_route_ready and record['version'] == 2:
                from .auth_capture import reference
                from ..auth.context import _graph_caller
                capture_scope = _graph_caller.set(reference(record))
            meta = await self.storage.get_json(f'{space_id}/_meta.json')
            incarnation, binding = space_identity(meta, space_id, archive=record['version'] == 2)
            require(incarnation == record['space_created_at'], 'identity_changed')
            if record['binding_sha256'] is not None:
                require(binding == record['binding_sha256'], 'identity_changed')
            try:
                sink = await self.registry.resolve_sink(space_id)
                require(isinstance(sink, DirectLocalWriteSink), 'route_refused')
            except Exception:
                raise ValueError('route_refused') from None
            deadline = time.monotonic() + _long_timeout_seconds()
            archive = record['version'] == 2
            if archive and archive_index_hold(await self._long_call(
                    deadline, self.long_engine.archive_index_status, space_id)):
                return
            observe_archive(space_id, record, started=True)
            if record['binding_sha256'] is None:
                if binding is None:
                    if await self._held(record, space_id):
                        record = None
                        return
                    prepared = await self._long_call(deadline, self.long_engine.prepare_ingest, space_id)
                    require(isinstance(prepared, dict) and prepared.get('status') == 'ok',
                            'projection_unavailable')
                meta = await self.storage.get_json(f'{space_id}/_meta.json')
                current_incarnation, current_binding = space_identity(meta, space_id, archive=record['version'] == 2)
                require(current_incarnation == record['space_created_at'] and current_binding is not None,
                        'identity_changed')
                require(binding is None or binding == current_binding, 'identity_changed')
                record['binding_sha256'] = current_binding
                # Pin and verify the actual destination BEFORE any document
                # can leave storage, including when a later acknowledgement is lost.
                await self._save(key, record)
            if archive:
                if await self._held(record, space_id):
                    record = None
                    return
                prepared = await self._long_call(
                    deadline, self.long_engine.prepare_archive_ingest, space_id,
                    preimage_id=record['preimage_id'],
                )
                require(isinstance(prepared, dict) and prepared.get('status') == 'ok'
                        and prepared.get('ontology_mode') in ('auto', 'frozen'),
                        'projection_unavailable')
                if prepared['ontology_mode'] == 'auto':
                    phase = 'preparation'
                    complete = await self._bootstrap_capture(space_id, key, record, deadline)
                    if complete is None or (complete and await self._held(record, space_id)):
                        record = None  # Held: retained unchanged (LOCAL-2 §7.5).
                        return
                    if complete:
                        await self._local(record, space_id, lambda: self.storage.delete(key))
                        observe_archive(space_id, record, state="succeeded")
                    else:
                        record.update(next_attempt_at=self.clock() + 30)
                        await self._save(key, record)
                    return
            complete, invalid_authorship = True, False
            for document in record['documents']:
                bank_path = document['bank_path']
                path = source_path(record, document)
                if path in record['completed']:
                    continue
                phase = 'source_verification'
                raw_bytes = await archive_bytes(self.storage, record, document)
                phase = 'indexing'
                if await self._document_done(space_id, path, document['sha256'], deadline, archive=archive):
                    await self._acknowledge(key, record, path)
                    continue
                job_id = record['jobs'].get(path)
                if job_id:
                    job = await self._long_call(
                        deadline, self.long_engine.archive_ingest_status if archive else
                        self.long_engine.ingest_status, space_id, job_id)
                    require(isinstance(job, dict), 'projection_unavailable')
                    status = job.get('status')
                    if status in ('queued', 'running'):
                        require(job.get('source_path') == path and job.get('sha256') == document['sha256'],
                                'document_unverified')
                        complete = False
                        continue
                    if status not in ('not_found', 'failed', 'cancelled', 'succeeded', 'skipped'):
                        raise ValueError('projection_unavailable')
                    # A succeeded job without a succeeded persisted document is
                    # not proof, and must not trigger an immediate extraction loop.
                    if status in ('succeeded', 'skipped'):
                        # The job may finish after the first document read.
                        # Only a fresh persisted proof can acknowledge it.
                        if await self._document_done(space_id, path, document['sha256'], deadline, archive=archive):
                            await self._acknowledge(key, record, path)
                            continue
                        raise ValueError('document_unverified')
                    record['jobs'].pop(path, None)
                    if status in ('failed', 'cancelled'):
                        raise self._job_failure(record, job, bank_path=bank_path)
                require(bool(raw_bytes), 'document_unverified')
                from .control_errors import ControlError
                try:
                    payload = self._payload(record, document, raw_bytes)
                except ControlError:
                    complete, invalid_authorship = False, True
                    continue
                phase = 'submission'
                if await self._held(record, space_id):
                    record = None
                    return
                # Only an ``off`` capture adds its provenance; others call unchanged.
                provenance = ({'_submission': record['submission']} if 'submission' in record else {})
                if archive:
                    result = await self._long_call(deadline, self.long_engine.ingest_archive,
                                                   space_id, documents=[payload], automatic=False,
                                                   **provenance)
                else:
                    # Existing v1 captures keep the destination they were pinned to.
                    from .analytics.activity import archive_submission
                    token = archive_submission.set(True)
                    try:
                        result = await self._long_call(deadline, self.long_engine.ingest_async,
                                                       space_id, documents=[payload], **provenance)
                    finally:
                        archive_submission.reset(token)
                require(isinstance(result, dict) and result.get('status') == 'ok', 'projection_unavailable')
                responses = result.get('items')
                require(isinstance(responses, list) and len(responses) == 1, 'projection_unavailable')
                item = responses[0]
                require(isinstance(item, dict) and item.get('source_path') == path, 'document_unverified')
                require(item.get('status') in ('queued', 'running', 'succeeded', 'skipped'),
                        'projection_unavailable')
                if item.get('status') in ('queued', 'running'):
                    require(bool(item.get('job_id')), 'projection_unavailable')
                if item.get('job_id'):
                    jobs = {**record['jobs'], path: item['job_id']}
                    validate_record({**record, 'jobs': jobs}, space_id, key)
                    record['jobs'] = jobs
                await self._save(key, record)
                phase = 'indexing'
                if await self._document_done(space_id, path, document['sha256'], deadline, archive=archive):
                    await self._acknowledge(key, record, path)
                else:
                    complete = False
            if complete:
                if await self._held(record, space_id):
                    record = None
                    return
                await self._local(record, space_id, lambda: self.storage.delete(key))
                observe_archive(space_id, record, state="succeeded")
            else:
                if invalid_authorship:
                    record['error'] = 'projection_unavailable'
                    record['diagnostic'] = None
                record.update(next_attempt_at=self.clock() + 30)
                await self._save(key, record)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if record is None:
                return  # Corrupt work is retained and reported by passive status.
            from .store_effect_guard import MaintenanceRefusal
            if isinstance(error, MaintenanceRefusal):
                # #2962: a paused space holds this capture: retained unchanged,
                # no failure recorded, retried on a later pass.
                logger.info("MID archive capture held by maintenance — space=%s", space_id)
                return
            code = str(error) if isinstance(error, ValueError) and str(error) in ERRORS else 'projection_unavailable'
            record['failures'] += 1
            if code == 'invalid_output':
                record['invalid_output_failures'] = record.get('invalid_output_failures', 0) + 1
            else:
                record['rejection_reason'] = None
            record.update(error=code, next_attempt_at=self.clock() + min(3600, 30 * 2 ** min(record['failures'] - 1, 7)))
            detail = error.diagnostic if isinstance(error, _JobFailure) else {'phase': phase, 'bank_path': bank_path}
            record['diagnostic'] = projection_diagnostic(detail, record['documents'])
            if record['diagnostic'] is not None:
                record['diagnostic']['observed_at'] = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
            await self._save(key, record, failed=True)
        finally:
            if job_scope is not None:
                job_scope.__exit__(None, None, None)
            if capture_scope is not None:
                from ..auth.context import _graph_caller
                _graph_caller.reset(capture_scope)

    @staticmethod
    def _job_failure(record, job, *, bank_path=None, phase='indexing'):
        # Interpret only the constructor's fixed code and whitelisted diagnostic.
        # Provider error text and rejected completion never enter the intent.
        automatic = job.get('automatic_ontology')
        preparation = automatic.get('preparation') if isinstance(automatic, dict) else None
        detail = {'phase': 'extraction' if job.get('current_step') == 'llm_extract' else phase,
                  'bank_path': bank_path, 'job_id': job.get('job_id')}
        if isinstance(preparation, dict) and preparation.get('status') == 'failed':
            detail.update(phase='preparation', category=preparation.get('category'),
                          reason=preparation.get('diagnostic') or preparation.get('rejection_reason'),
                          correlation_id=preparation.get('correlation_id'))
        elif isinstance(job.get('inference_error'), dict):
            from hivemind_inference import InferenceError
            try:
                failure = InferenceError(**job['inference_error'])
                if failure.role == 'embedding':
                    detail['phase'] = 'embedding'
                detail.update(category=failure.category, reason=failure.diagnostic,
                              correlation_id=failure.correlation_id)
            except (TypeError, ValueError):
                pass
        code = ('inference_' + detail['category'] if detail.get('category') in
                ('timeout', 'rate_limited', 'unavailable') else 'projection_unavailable')
        if job.get('error') in ('invalid_output', 'unresolved_relation_endpoints'):
            reason = ('unresolved_relation_endpoints' if job['error'] == 'unresolved_relation_endpoints'
                      else automatic.get('rejection_reason') if isinstance(automatic, dict) else None)
            if job['error'] == 'unresolved_relation_endpoints':
                detail['phase'] = 'extraction'
            record['rejection_reason'] = reason if isinstance(reason, str) and reason in REJECTION_REASONS else None
            detail['reason'] = record['rejection_reason']
            code = 'invalid_output'
        elif job.get('error') in ('inference_timeout', 'inference_rate_limited', 'inference_unavailable'):
            code = job['error']
        # Preserve embedding's historical capped-backoff policy. The safe
        # diagnostic still exposes timeout; non-embedding timeouts keep their pause.
        if (code == 'inference_timeout' and detail.get('phase') == 'embedding'
                and detail.get('category') == 'timeout'):
            code = 'projection_unavailable'
        return _JobFailure(code, projection_diagnostic(detail, record['documents']))

    async def _held(self, record, space_id) -> bool:
        """Whether a capture belongs to another auth mode epoch (or a sealed space)."""
        from .local_mode import job_hold, local_admission
        code = await job_hold(record.get('submission') or record.get('mode_context'), space_id, storage=self.storage)
        if code is None and 'submission' in record:
            # #2962: an ``off`` capture also waits while its space is paused.
            from .store_effect_guard import MaintenanceRefusal
            try:
                await local_admission(space_id, 'background')
            except MaintenanceRefusal as error:
                code = str(error)
        if code is not None:
            logger.warning("MID archive capture held — space=%s preimage=%s reason=%s",
                           space_id, record.get('preimage_id'), code)
        return code is not None

    async def retry_capture(self, space_id, preimage_id):
        """Make one failed capture due for the existing worker; never ingest here."""
        from ..config import get_settings
        from .write_sink import DirectLocalWriteSink
        key = pending_prefix(space_id) + capture_id(space_id, preimage_id) + '.json'
        async with self.locks.space_lifecycle(space_id):
            # Refused before any read or LONG probe, so retry state is untouched.
            eligibility = await projection_eligibility(get_settings(), space_id)
            if eligibility in ('global_pause', 'space_disabled'):
                return {'status': 'error', 'outcome': 'refused', 'resumed': False,
                        'failure_reason': 'archive_disabled', 'message': ('MID archive transfer is disabled for this space.'
                            if eligibility == 'space_disabled' else 'MID archive transfer is disabled.')}
            if eligibility != 'eligible':
                return {'status': 'error', 'outcome': 'refused', 'resumed': False,
                        'failure_reason': 'archive_not_allowlisted',
                        'message': 'Automatic MID archive transfer is not enabled for this space.'}
            raw = await self.storage.get_json(key)
            if raw is None:
                return {'status': 'error', 'outcome': 'refused', 'resumed': False,
                        'failure_reason': 'capture_not_pending',
                        'message': 'This capture is no longer in the pending inventory. Refresh status.'}
            record = validate_record(raw, space_id, key)
            meta = await self.storage.get_json(f'{space_id}/_meta.json')
            incarnation, binding = space_identity(meta, space_id, archive=record['version'] == 2)
            require(incarnation == record['space_created_at'], 'identity_changed')
            if record['binding_sha256'] is None:
                return {'status': 'error', 'outcome': 'refused', 'resumed': False,
                        'failure_reason': 'destination_unpinned',
                        'message': 'This capture has no pinned LONG destination yet. Manual retry is unavailable until the worker records one.'}
            require(binding == record['binding_sha256'], 'identity_changed')
            try:
                sink = await self.registry.resolve_sink(space_id)
            except Exception:
                raise ValueError('route_refused') from None
            require(isinstance(sink, DirectLocalWriteSink), 'route_refused')
            from .local_mode import job_hold
            hold = await job_hold(record.get('submission') or record.get('mode_context'), space_id, storage=self.storage)
            if hold is not None:
                # LOCAL-2 (§5, §7.5): a retry never re-executes another epoch's
                # inputs, and a held capture is not even probed in LONG.
                return {'status': 'error', 'outcome': 'refused', 'resumed': False,
                        'failure_reason': hold, 'code': hold,
                        'message': 'This capture belongs to another auth mode epoch; it stays held.'}
            active = False
            deadline = time.monotonic() + _RETRY_TIMEOUT_SECONDS
            if record['version'] == 2:
                index_hold = archive_index_hold(await self._long_call(
                    deadline, self.long_engine.archive_index_status, space_id))
                if index_hold:
                    return {'status': 'error', 'outcome': 'refused', 'resumed': False,
                            'failure_reason': index_hold['code'], 'hold': index_hold,
                            'message': 'Rebuild the Memory Vault index before retrying this capture.'}
            for document in record['documents']:
                await archive_bytes(self.storage, record, document)
                path = source_path(record, document)
                job_id = record['jobs'].get(path)
                if job_id and path not in record.get('completed', []):
                    job = await self._long_call(deadline, self.long_engine.archive_ingest_status
                        if record['version'] == 2 else self.long_engine.ingest_status, space_id, job_id)
                    require(isinstance(job, dict) and job.get('status') in (
                        'queued', 'running', 'not_found', 'failed', 'cancelled', 'succeeded', 'skipped'), 'document_unverified')
                    if job['status'] in ('queued', 'running'):
                        require(job.get('job_id') == job_id and job.get('source_path') == path
                                and job.get('sha256') == document['sha256'], 'document_unverified')
                        active = True
            if all(source_path(record, d) in record.get('completed', []) for d in record['documents']):
                return {'status': 'error', 'outcome': 'refused', 'resumed': False,
                        'failure_reason': 'no_pending_files', 'message': 'Every file in this capture is already acknowledged.'}
            if active:
                return {'status': 'ok', 'outcome': 'already_running', 'resumed': False,
                        'message': 'A matching archive job is already queued or running; no retry state was changed.'}
            if not record.get('error') and not projection_paused(record):
                return {'status': 'ok', 'outcome': 'pending', 'resumed': False,
                        'message': 'This capture is already pending; no failed retry state was changed.'}
            record.update(error=None, failures=0, invalid_output_failures=0,
                          rejection_reason=None, next_attempt_at=0)
            try:
                await self._save(key, record)
            except Exception:
                return {'status': 'unknown', 'outcome': 'unknown', 'resumed': False,
                        'message': 'Retry scheduling could not be confirmed. Refresh status before requesting another attempt.'}
            return {'status': 'ok', 'outcome': 'accepted', 'resumed': True,
                    'message': 'Archive retry scheduled for the next worker pass; ingestion success is not yet verified.'}

    @staticmethod
    def _payload(record, document, raw_bytes):
        from .auth_authorship import read_sources
        sources = read_sources(raw_bytes.decode('utf8'))
        return {
            'filename': document['bank_path'].rsplit('/', 1)[-1],
            'source_path': source_path(record, document), 'sha256': document['sha256'],
            'content_base64': base64.b64encode(raw_bytes).decode('ascii'),
            'metadata': {'provenance': 'mid_archive', 'preimage_id': record['preimage_id'],
                         'bank_path': document['bank_path'], 'captured_at': record['created_at'],
                         **({'authorship_sources': sources} if sources else {})},
        }

    async def _bootstrap_capture(self, space_id, key, record, deadline):
        """Craft from the entire immutable capture, replaying the same fingerprint.

        Construction and provider retries belong to Graph's existing worker.
        Partial queue history never turns this into a different initial corpus.
        """
        # First admission goes directly to the idempotent Graph batch API.
        # Reading every absent document first can exhaust the pass indefinitely.
        # A lost ACK replays the identical batch; Graph owns its checkpoints.
        if record['jobs'] or record['completed']:
            complete, running, failure, finished_jobs = True, False, None, []
            for document in record['documents']:
                path = source_path(record, document)
                if path in record['completed']:
                    continue
                if await self._document_done(space_id, path, document['sha256'], deadline, archive=True):
                    await self._acknowledge(key, record, path)
                    continue
                complete = False
                job_id = record['jobs'].get(path)
                if job_id:
                    job = await self._long_call(deadline, self.long_engine.archive_ingest_status,
                                               space_id, job_id)
                    require(isinstance(job, dict), 'projection_unavailable')
                    state = job.get('status')
                    if state in ('queued', 'running'):
                        require(job.get('source_path') == path and job.get('sha256') == document['sha256'],
                                'document_unverified')
                        running = True
                    elif state in ('succeeded', 'skipped'):
                        if await self._document_done(space_id, path, document['sha256'], deadline, archive=True):
                            await self._acknowledge(key, record, path)
                        else:
                            raise ValueError('document_unverified')
                    elif state in ('failed', 'cancelled', 'not_found'):
                        finished_jobs.append(path)
                        if state != 'not_found':
                            code = self._job_failure(record, job, bank_path=document['bank_path'], phase='preparation')
                            if str(failure) != 'invalid_output':
                                failure = code
                    else:
                        raise ValueError('document_unverified')
            if running:
                return False  # Sibling jobs belong to one construction cycle.
            for path in finished_jobs:
                record['jobs'].pop(path, None)
            if failure:
                raise failure
            if complete or all(source_path(record, d) in record['completed'] for d in record['documents']):
                return True
        payload = []
        for document in record['documents']:
            raw_bytes = await archive_bytes(self.storage, record, document)
            require(bool(raw_bytes), 'document_unverified')
            payload.append(self._payload(record, document, raw_bytes))
        if await self._held(record, space_id):
            return None
        result = await self._long_call(deadline, self.long_engine.ingest_archive,
                                       space_id, documents=payload, automatic=True,
                                       **({'_submission': record['submission']} if 'submission' in record else {}))
        require(isinstance(result, dict) and result.get('status') == 'ok', 'projection_unavailable')
        items = result.get('items')
        expected = {doc['source_path'] for doc in payload}
        require(isinstance(items, list) and len(items) == len(payload)
                and all(isinstance(item, dict) for item in items)
                and {item.get('source_path') for item in items} == expected, 'document_unverified')
        jobs = dict(record['jobs'])
        for item in items:
            require(item.get('status') in ('queued', 'running', 'succeeded', 'skipped'),
                    'projection_unavailable')
            if item['status'] in ('queued', 'running'):
                require(bool(item.get('job_id')), 'projection_unavailable')
            if item.get('job_id'):
                jobs[item['source_path']] = item['job_id']
        validate_record({**record, 'jobs': jobs}, space_id, key)
        record['jobs'] = jobs
        await self._save(key, record)
        complete = True
        for document in record['documents']:
            path = source_path(record, document)
            if path in record['completed']:
                continue
            if await self._document_done(space_id, path, document['sha256'], deadline, archive=True):
                await self._acknowledge(key, record, path)
            else:
                complete = False
        return complete

    async def _acknowledge(self, key, record, path):
        # A persisted document proof needs no re-read on later bounded passes.
        record['completed'].append(path)
        record['jobs'].pop(path, None)
        record.update(error=None, failures=0, invalid_output_failures=0, rejection_reason=None, diagnostic=None)
        await self._save(key, record)

    async def _long_call(self, deadline, operation, *args, **kwargs):
        # One monotonic budget for all LONG calls of this capture. Storage
        # writes stay outside it. Bridge provisioning drains any local write
        # already begun before propagating cancellation, so that cleanup may
        # outlast the network budget while retaining the lifecycle lock.
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('projection_unavailable')
        return await asyncio.wait_for(operation(*args, **kwargs), timeout=remaining)

    async def _document_done(self, space_id, path, sha, deadline, *, archive=False):
        operation = self.long_engine.get_archive_document if archive else self.long_engine.get_document
        response = await self._long_call(deadline, operation,
                                         space_id, source_path=path)
        require(isinstance(response, dict), 'projection_unavailable')
        # Existing Graph document_get has an exact untyped absence envelope,
        # pinned against the real server by test_long_document_catalog.
        # test_document_read_not_found_never_downloads (id and source_path).
        if (response.get('status') == 'not_found' or response ==
                {'status': 'error', 'message': f"Document '{path}' not found"}):
            return False
        require(response.get('status') == 'ok', 'projection_unavailable')
        doc = response.get('document')
        require(isinstance(doc, dict) and doc.get('source_path') == path and doc.get('sha256') == sha,
                'document_unverified')
        return doc.get('ingestion_status') == 'succeeded'


_projector_task = None


async def start_mid_archive_projector():
    """Idempotent process startup; never an MCP-session lifecycle hook."""
    global _projector_task
    if _projector_task is not None and not _projector_task.done():
        return
    worker = MidArchiveProjector()
    async def run():
        while True:
            try:
                await worker.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                pass  # Passive storage status remains the diagnostic surface.
            await asyncio.sleep(30)
    _projector_task = asyncio.create_task(run(), name='mid-archive-projector')


async def stop_mid_archive_projector():
    global _projector_task
    task, _projector_task = _projector_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
