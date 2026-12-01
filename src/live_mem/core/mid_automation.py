"""Server policy for MID maintenance; uses existing locks, engines and captures."""
from live_mem.auth.context import read_authority
from hivemind_authority.loader import offload_read
import asyncio
import json
import logging
import re
import time
from datetime import datetime, timezone
from uuid import uuid4

from ..config import get_settings
from .engines import RegistryRefused, get_engine_registry
from .hivemind.models import CorruptedStateError
from .write_sink import DirectLocalWriteSink, StagedWriteNotImplemented
from .storage import get_storage

logger = logging.getLogger(__name__)


async def automation_policy(space_id):
    """Policy as it applies to one space; archive_enabled is the effective value.

    archive_eligibility tells operators whether a disabled transfer comes from
    the global MID_AUTO_ARCHIVE pause or from MID_AUTO_ARCHIVE_SPACES exclusion
    (#1993). The list itself is never echoed into a space's status.
    """
    from .mid_archive import archive_eligibility
    from .mid_policy import mid_overrides
    settings = get_settings()
    eligibility = archive_eligibility(settings, space_id)
    size, archive = await mid_overrides(space_id)
    if eligibility == 'eligible' and archive is False:
        eligibility = 'space_disabled'
    return {
        'compaction_enabled': settings.mid_auto_compact,
        'archive_enabled': eligibility == 'eligible',
        'archive_eligibility': eligibility,
        'compaction_trigger': 'after_successful_consolidation',
        'file_threshold_bytes': size if size is not None else settings.bank_file_max_size,
        'archive_override': archive,
        'scope': 'direct_local',
    }


def _now():
    return datetime.now(timezone.utc).isoformat()


def _normalized_instant(value):
    """Normalize imported ISO timestamps before comparing store incarnations."""
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    except (AttributeError, TypeError, ValueError, OverflowError):
        raise AutomaticConsolidationRefused('space_identity_unverified') from None


def _same_instant(left, right):
    return _normalized_instant(left) == _normalized_instant(right)


async def compact_after_consolidation(space_id, *, native_identity=None, local_submission=None):
    """Caller holds the consolidation lock; never acknowledge SHORT here.

    A maintenance failure is not a consolidation rollback. Fresh engine routing
    and the compactor's final guard retain the manual path's authority boundary.

    Under native authentication the follow-up runs whoever started the job
    (#2287). A Portal session or an automatic consent keeps compacting under
    its own purpose-bound maintenance identity. Any other caller, such as an
    agent credential, lends nothing: the instance policy's closed identity
    admits the compaction effects, so the caller gains no right.

    Under local mode (#2913) the follow-up runs under the job's own captured
    ``local_declared`` submission: every compaction effect re-proves its epoch
    and common space, and the archive capture records that provenance.
    """
    if not get_settings().mid_auto_compact:
        return {'status': 'disabled'}
    started = _now()
    entered = False
    token = None
    from .auth_maintenance import current_maintenance
    from contextlib import nullcontext
    try:
        if native_identity is not None and local_submission is not None:
            raise ValueError('local submission excludes every other identity')
        if native_identity is not None:
            token = current_maintenance.set(await _followup_identity(space_id, native_identity))
        from .local_mode import local_job_scope
        scope = nullcontext() if local_submission is None else local_job_scope(local_submission, space_id)
        with scope:
            engine = await get_engine_registry().mid_engine(space_id)
            if not isinstance(engine.write_sink, DirectLocalWriteSink):
                raise StagedWriteNotImplemented(op='compact', key=f'{space_id}/bank/')
            entered = True
            result = await engine.compact_bank(space_id, dry_run=False)
        if type(result) is not dict or result.get('status') not in ('ok', 'error', 'partial'):
            raise ValueError('invalid_compaction_result')
        result = dict(result)
        if result['status'] == 'ok' and result.get('files_over_limit') == 0:
            result['status'] = 'not_needed'
    except asyncio.CancelledError as error:
        # Preserve the completed consolidation result even during shutdown.
        # An interrupted apply may need recovery; never assert it did not write.
        error.mid_auto_compaction_result = {
            'status': 'cancelled', 'recovery_required': entered,
            'started_at': started, 'finished_at': _now(),
        }
        # The existing transaction annotates a cancellation after attempting
        # rollback. Retain that safe receipt, especially its recovery location.
        from .consolidator import _sanitize_compaction_failure_payloads
        rollback = getattr(error, 'compaction_rollback_failures', None)
        if isinstance(rollback, tuple):
            error.mid_auto_compaction_result.update(
                recovery_required=bool(rollback),
                rollback_outcome='unverified' if rollback else 'restored',
                failures=_sanitize_compaction_failure_payloads(list(rollback)),
            )
        preimage = getattr(error, 'compaction_preimage_id', None)
        if isinstance(preimage, str):
            error.mid_auto_compaction_result['preimage_id'] = preimage
        raise
    except (RegistryRefused, StagedWriteNotImplemented):
        result = {'status': 'not_applicable', 'reason': 'direct_local_route_required',
                  'recovery_required': entered}
    except CorruptedStateError:
        result = {'status': 'error', 'reason': 'hivemind_state_corrupt', 'recovery_required': True}
    except Exception:
        # Provider exceptions may contain document content or credentials.
        result = {'status': 'error', 'reason': 'compaction_failed', 'recovery_required': entered}
    finally:
        if token is not None:
            current_maintenance.reset(token)
    return {**result, 'started_at': started, 'finished_at': _now()}


async def _followup_identity(space_id, native_identity):
    from dataclasses import replace
    from .auth_maintenance import MaintenanceIdentity
    from .auth_automation_values import AutomaticIdentity
    if type(native_identity) in (MaintenanceIdentity, AutomaticIdentity):
        return replace(native_identity, purpose='compact')
    from .auth_compaction_policy import policy_compaction_identity
    return await policy_compaction_identity(space_id)


class AutomaticConsolidationRefused(ValueError):
    """A closed operator-facing reason, never provider or source content."""


def _local_mode():
    # #2913 (§5, §7.5): under ``off`` automatic work runs with the producer's
    # own captured ``local_declared`` submission and re-proves the admitted
    # epoch before every effect. Admission is the first lifespan step, before
    # this producer can start.
    from .local_mode import local_mode_active
    return local_mode_active()


def validate_control_record(record, *, created_at=None):
    fields = {'version', 'space_created_at', 'threshold', 'pending_job'}
    if type(record) is dict and record.get('version') == 2:
        fields.add('last_result')
    if type(record) is dict and record.get('version') == 3:
        fields.update(('authorization_id', 'automatic_runs_used'))
        if 'last_result' in record:
            fields.add('last_result')
    if (type(record) is not dict or set(record) != fields or type(record['version']) is not int
            or record['version'] not in (1, 2, 3) or type(record['space_created_at']) is not str
            or not record['space_created_at'] or created_at is not None and record['space_created_at'] != created_at
            or record['threshold'] is not None and (type(record['threshold']) is not int or record['threshold'] < 0)
            or record['pending_job'] is not None and (type(record['pending_job']) is not str
                or not re.fullmatch(r'consol_[a-f0-9]{32}', record['pending_job']))):
        raise AutomaticConsolidationRefused('automatic_state_invalid')
    if record['version'] == 3:
        from hivemind_identity.values import canonical_uuid
        try:
            canonical_uuid(record['authorization_id'])
        except Exception:
            raise AutomaticConsolidationRefused('automatic_state_invalid') from None
        if type(record['automatic_runs_used']) is not int or record['automatic_runs_used'] < 0:
            raise AutomaticConsolidationRefused('automatic_state_invalid')
    if record['version'] == 2 or record['version'] == 3 and 'last_result' in record:
        result = record['last_result']
        result_fields = {'job_id', 'status', 'notes_processed', 'finished_at', 'maintenance_status'}
        if type(result) is dict and 'failure_reason' in result:
            result_fields.add('failure_reason')
        if (type(result) is not dict or set(result) != result_fields
                or result.get('failure_reason') not in (None, 'automation_capacity')
                or type(result['job_id']) is not str or not re.fullmatch(r'consol_[a-f0-9]{32}', result['job_id'])
                or result['status'] not in ('ok', 'error', 'partial', 'cancelled', 'not_run')
                or type(result['notes_processed']) is not int or result['notes_processed'] < 0
                or result['maintenance_status'] not in ('ok', 'error', 'partial', 'cancelled', 'not_run', 'not_needed', 'disabled', 'not_applicable')):
            raise AutomaticConsolidationRefused('automatic_state_invalid')
        try:
            if datetime.fromisoformat(result['finished_at']).tzinfo is None:
                raise ValueError
        except (TypeError, ValueError):
            raise AutomaticConsolidationRefused('automatic_state_invalid') from None
    return record


class AutoConsolidationService:
    """One instance producer, using the existing per-space job lanes.

    The optional space-local control object is outside bank/prompt. Its pending
    marker only inhibits automatic admission after an uncertain run; it is not
    a consolidation receipt or a source-deletion/recovery authority.
    """
    def __init__(self, *, queue, clock=time.time):
        self.queue, self.clock = queue, clock
        self._task = None
        self._checks = {}
        self._mid_attempts = {}

    @staticmethod
    def _key(space_id):
        return f'{space_id}/_auto_consolidation.json'

    async def _context(self, space_id, *, submission=None):
        from .auth_runtime import get_auth_runtime
        from .space import SPACE_ID_REGEX
        if type(space_id) is not str or not SPACE_ID_REGEX.fullmatch(space_id):
            raise AutomaticConsolidationRefused('space_identity_unverified')
        if _local_mode():
            return await self._local_context(space_id, submission)
        runtime = get_auth_runtime()
        if runtime is not None and not getattr(getattr(runtime, 'mid', None), 'ready', False):
            raise AutomaticConsolidationRefused('native_maintenance_unqualified')
        if runtime is None:
            sink = await get_engine_registry().resolve_sink(space_id)
        else:
            from .hivemind.lifecycle import WriteRoute, resolve_write_route
            from .reservation_guard import assert_space_not_reserved, assert_direct_local_allowed
            await assert_space_not_reserved(space_id)
            if await resolve_write_route(runtime.storage, space_id) is not WriteRoute.DIRECT_LOCAL:
                raise AutomaticConsolidationRefused('direct_local_route_required')
            await assert_direct_local_allowed(space_id)
            sink = DirectLocalWriteSink(storage=runtime.storage, space_id=space_id)
        if not isinstance(sink, DirectLocalWriteSink):
            raise AutomaticConsolidationRefused('direct_local_route_required')
        meta = await sink.storage.get_json(f'{space_id}/_meta.json')
        if type(meta) is not dict or type(meta.get('created_at')) is not str or not meta['created_at']:
            raise AutomaticConsolidationRefused('space_identity_unverified')
        store_mode = runtime is not None and getattr(runtime, 'authority', None) is not None
        if store_mode:
            created_at = _normalized_instant(meta['created_at'])
            meta = dict(meta, created_at=created_at)
        record = await sink.storage.get_json(self._key(space_id))
        if record is None:
            record = dict(version=1, space_created_at=meta['created_at'], threshold=None, pending_job=None)
        validate_control_record(record, created_at=None if store_mode else meta['created_at'])
        if store_mode:
            if not _same_instant(record['space_created_at'], meta['created_at']):
                raise AutomaticConsolidationRefused('space_identity_unverified')
            record['space_created_at'] = meta['created_at']
            from .auth_automation import store_policy_rows, store_ticket_rights, identity_of
            snapshot = (await offload_read(getattr(runtime, 'authority', None), runtime.authority_snapshot))
            space, row = store_policy_rows(snapshot, space_id)
            if (space is None or space['status'] != 'active' or space['retired_at'] is not None
                    or not _same_instant(space['created_at'], meta['created_at'])):
                raise AutomaticConsolidationRefused('space_identity_unverified')
            identity = None
            authorized = False
            authorization_id = None
            threshold = None
            if row is not None and row['revoked_at'] is None:
                authorization_id = row['authorization_id']
                threshold = row['threshold']
                effective_threshold = (get_settings().auto_consolidation_threshold
                    if threshold is None else threshold)
                authorized = True
                # A zero threshold is a valid, explicit disabled consent. It
                # must remain visible as policy even though it grants no run.
                if effective_threshold > 0:
                    candidate = type('Consent', (), dict(row, space_created_at=row['space_incarnation']))()
                    try:
                        checked = store_ticket_rights(runtime.authority, row['tenant_id'], candidate,
                            default_threshold=get_settings().auto_consolidation_threshold)
                    except Exception:
                        checked = None
                    if checked is not None:
                        identity = identity_of(checked)
                    else:
                        authorized = False
                        authorization_id = None
                        threshold = None
            record = dict(record, threshold=threshold,
                          _authorization_id=authorization_id,
                          _personal=space['kind'] == 'personal',
                          _authorized=authorized, _identity=identity)
            if identity is not None:
                if record['version'] != 3 or record['authorization_id'] != identity.authorization_id:
                    record.update(version=3, authorization_id=identity.authorization_id, automatic_runs_used=0)
                record['_store_mode'] = True
            from .store_effect_guard import MaintenanceRefusal, admit_memory_effect
            try:
                (await offload_read(getattr(runtime, 'authority', None), admit_memory_effect, runtime, space_id, 'background'))
                maintenance_reason = None
            except MaintenanceRefusal as error:
                maintenance_reason = str(error)
            record['_maintenance_reason'] = maintenance_reason
            return sink, record, meta
        return sink, record, meta

    async def _local_context(self, space_id, submission):
        """The ``off`` control context of one common space (#2913).

        The space must be common, active and outside Mesh in the current store
        epoch; the control object is read and written through storage that
        re-proves that epoch before every effect, with ``submission`` as its
        provenance (the producer's own, or the configuring caller's). No
        AUTH17 consent, capacity or principal is read or written.
        """
        from .local_mode import LocalJobStorage, LocalModeError, automatic_submission, current_mode_state, prove_local_effect
        from .reservation_guard import assert_space_not_reserved
        state = current_mode_state()
        try:
            submission = automatic_submission() if submission is None else submission
            await prove_local_effect(state.epoch, space_id)
        except LocalModeError as error:
            # Fixed codes only: mode_changed, mode_unverifiable, space_unavailable.
            raise AutomaticConsolidationRefused(str(error)) from None
        await assert_space_not_reserved(space_id)
        resolved = await get_engine_registry().resolve_sink(space_id)
        if not isinstance(resolved, DirectLocalWriteSink):
            raise AutomaticConsolidationRefused('direct_local_route_required')
        storage = LocalJobStorage(resolved.storage, submission, space_id)
        sink = DirectLocalWriteSink(storage=storage, space_id=space_id)
        meta = await storage.get_json(f'{space_id}/_meta.json')
        if type(meta) is not dict or type(meta.get('created_at')) is not str or not meta['created_at']:
            raise AutomaticConsolidationRefused('space_identity_unverified')
        record = await storage.get_json(self._key(space_id))
        if record is None:
            record = dict(version=1, space_created_at=meta['created_at'], threshold=None, pending_job=None)
        validate_control_record(record)
        if not _same_instant(record['space_created_at'], meta['created_at']):
            raise AutomaticConsolidationRefused('space_identity_unverified')
        return sink, dict(record, _local=state.origin_instance_id), meta

    def _policy(self, record):
        inherited = record['threshold'] is None
        return {'threshold': get_settings().auto_consolidation_threshold if inherited else record['threshold'],
                'source': 'instance' if inherited else 'space', 'pending_job': record['pending_job'],
                **({'authorization_id': record['_authorization_id'], 'authorized': record['_authorized']}
                   if '_authorized' in record else {})}

    async def _write(self, space_id, sink, record, *, identity=None, phase='control'):
        from .auth_automation import AutomaticCapacityRefused, ControlError
        attempt_key = None
        try:
            from .auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
            # #2913: an ``off`` control object is written through its
            # epoch-proving sink, never through an AUTH17 MID commit.
            local = '_local' in record
            record = {key: value for key, value in record.items() if not key.startswith('_')}
            if not local and runtime is not None and getattr(runtime, 'authority', None) is not None:
                if identity is None:
                    raise AutomaticConsolidationRefused('automation_authority_unavailable')
                key = self._key(space_id)
                content = json.dumps(record, ensure_ascii=False, indent=2)
                attempt_key = (space_id, key)
                attempt = self._mid_attempts.get(attempt_key)
                if attempt is not None:
                    await runtime.mid.commit(attempt['identity'], space_id, '', key, 'put',
                        attempt['content'], attempt['etag'], attempt['preimage'],
                        attempt_id=attempt['attempt_id'])
                    observed = await runtime.storage.read_exact_observation(key, max_bytes=1024 * 1024)
                    if observed is None or observed.content.decode('utf8') != attempt['content']:
                        raise ValueError('retry_readback')
                    self._mid_attempts.pop(attempt_key, None)
                    if attempt['content'] == content:
                        return
                if len(self._mid_attempts) >= 512:
                    raise AutomaticCapacityRefused()
                if attempt is None or attempt['content'] != content:
                    prior = await runtime.storage.read_exact_observation(key, max_bytes=1024 * 1024)
                    attempt = dict(attempt_id=str(uuid4()), content=content,
                        etag=None if prior is None else prior.etag,
                        preimage=None if prior is None else prior.content.decode('utf8'),
                        identity=identity, phase=phase)
                    self._mid_attempts[attempt_key] = attempt
                await runtime.mid.commit(attempt['identity'], space_id, '', key, 'put',
                    attempt['content'], attempt['etag'], attempt['preimage'],
                    attempt_id=attempt['attempt_id'])
                observed = await runtime.storage.read_exact_observation(key, max_bytes=1024 * 1024)
                if observed is None or observed.content.decode('utf8') != content:
                    raise ValueError('readback')
                self._mid_attempts.pop(attempt_key, None)
            else:
                await sink.put_json(self._key(space_id), record)
                await sink.commit(reason='automatic_consolidation_control')
                if await sink.storage.get_json(self._key(space_id)) != record:
                    raise ValueError('readback')
        except asyncio.CancelledError:
            raise
        except AutomaticCapacityRefused:
            if attempt_key is not None:
                self._mid_attempts.pop(attempt_key, None)
            # This allocation was refused before a ticket or physical write.
            raise AutomaticConsolidationRefused('automation_capacity') from None
        except Exception as error:
            if (attempt_key is not None and isinstance(error, ControlError)
                    and str(error) in ('control_authority', 'control_capacity', 'control_conflict', 'control_input')):
                self._mid_attempts.pop(attempt_key, None)
            raise AutomaticConsolidationRefused('automatic_state_unverified') from None

    async def _settle_cached_control_attempt(self, space_id, sink):
        """Replay one uncertain control write before deriving a later write."""
        attempt = self._mid_attempts.get((space_id, self._key(space_id)))
        if attempt is None:
            return False
        await self._write(space_id, sink, json.loads(attempt['content']), identity=attempt['identity'],
                          phase=attempt['phase'])
        return True

    async def configure(self, space_id, threshold, *, expected=None, authorize=None):
        if threshold != 'default' and (type(threshold) is not int or threshold < 0):
            raise ValueError('threshold must be a non-negative integer or default')
        submission = None
        if _local_mode():
            # The configuring request's own provenance proves this write.
            from ..auth.context import get_local_caller
            caller = get_local_caller()
            if caller is None:
                raise AutomaticConsolidationRefused('local_caller_required')
            submission = caller.submission()
        async with self.queue.space_admission_lock(space_id):
            from .reservation_guard import assert_space_not_reserved
            await assert_space_not_reserved(space_id)
            sink, record, meta = await self._context(space_id, submission=submission)
            if await self._settle_cached_control_attempt(space_id, sink):
                sink, record, meta = await self._context(space_id, submission=submission)
            if authorize is not None:
                denied = authorize()
                if denied:
                    return denied
            if expected is not None:
                current = self._policy(record)
                current['space_created_at'] = meta['created_at']
                fields = {'source', 'threshold', 'space_created_at'}
                if '_authorized' in record:
                    fields.add('authorization_id')
                if (type(expected) is not dict or set(expected) != fields
                        or type(expected['threshold']) is not int
                        or expected != {key: current[key] for key in expected}):
                    raise AutomaticConsolidationRefused('policy_conflict')
            from .auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
            if runtime is not None and '_local' not in record:
                lane = await self.queue.get_space_summary(space_id)
                jobs = [lane.get('running_job'), *lane.get('queued_jobs', [])]
                # Routine edits must not invalidate an admitted job's authority;
                # explicit disable deliberately stops its next effects.
                if threshold != 0 and any(
                    isinstance(job, dict) and job.get('trigger', {}).get('kind') == 'note_threshold'
                    for job in jobs
                ):
                    raise AutomaticConsolidationRefused('automatic_run_active')
                from .auth_automation import configure
                from ..auth.context import get_effective_token_info
                saved = await configure(runtime, get_effective_token_info(), space_id, meta['created_at'], threshold)
                record.update(threshold=saved.threshold, _authorization_id=saved.authorization_id, _authorized=True)
            else:
                record['threshold'] = None if threshold == 'default' else threshold
                await self._write(space_id, sink, record, phase='configure')
        self._checks.pop(space_id, None)
        return {'status': 'ok', **self._policy(record)}

    @staticmethod
    def _refused(reason):
        ineligible = reason in ('native_maintenance_unqualified', 'local_maintenance_unqualified',
                                'direct_local_route_required', 'space_unavailable')
        return {'status': 'not_applicable' if ineligible else 'blocked', 'reason': reason}

    async def eligibility(self, space_id):
        """Caller owns queue admission; re-used before work under its bank lock."""
        from collections import Counter
        from .consolidator import _consolidatable_notes, _source_capacity_quarantine
        from .consolidation_queue import get_consolidator
        from .auth_authorship import read_author
        try:
            sink, record, meta = await self._context(space_id)
            policy = self._policy(record)
            if record.get('_maintenance_reason') is not None:
                return {**policy, 'status': 'blocked', 'reason': record['_maintenance_reason']}
            if (record.get('_store_mode') and
                    (space_id, self._key(space_id)) in self._mid_attempts):
                return {**policy, 'status': 'blocked', 'reason': 'automatic_run_needs_attention'}
            if record['pending_job'] is not None:
                return {**policy, 'status': 'blocked', 'reason': 'automatic_run_needs_attention'}
            if record.get('_authorized') is False:
                return {**policy, 'status': 'disabled', 'reason': 'automation_not_authorized'}
            if policy['threshold'] == 0:
                return {**policy, 'status': 'disabled', 'reason': 'disabled_by_policy'}
            storage = sink.storage
            identity = None if '_local' in record else (await read_authority(self.native_identity, space_id))
            if identity is not None:
                from .auth_runtime import get_auth_runtime
                try:
                    storage = await get_auth_runtime().mid.facade(identity, space_id, '')
                except Exception:
                    return {**policy, 'status': 'blocked', 'reason': 'automation_authority_unavailable'}
            # Check pacing before either the inventory or any note body. The
            # existing durable timestamp also survives bounded-history eviction
            # and a clean restart; live job completion includes maintenance.
            summary = await self.queue.get_space_summary(space_id)
            finished = [datetime.fromisoformat(job['finished_at']).timestamp()
                        for job in summary['latest_jobs'] if job.get('finished_at')
                        and not (job.get('result') or {}).get('automatic_skip_reason')]
            stamp = meta.get('last_consolidation')
            if stamp is not None:
                try:
                    previous = datetime.fromisoformat(stamp)
                    if previous.tzinfo is None:
                        raise ValueError
                    finished.append(previous.timestamp())
                except (TypeError, ValueError, OverflowError):
                    raise AutomaticConsolidationRefused('automatic_state_invalid') from None
            if finished and self.clock() - max(finished) < get_settings().consolidation_cooldown_seconds:
                return {**policy, 'status': 'waiting', 'reason': 'cooldown'}
            # A raw count is only an upper bound: authorship/receipt deferrals
            # still decide exact eligibility when a candidate reaches threshold.
            objects = await storage.list_objects(f'{space_id}/live/')
            pending = sum(not row['Key'].endswith('.keep') for row in objects)
            if pending < policy['threshold']:
                return {**policy, 'status': 'waiting', 'reason': 'below_threshold', 'pending_notes': pending}
            notes = await _consolidatable_notes(storage, space_id)
            if '_local' in record:
                # Only this deployment's local notes (§6): other kinds need an
                # explicit common selection by a caller.
                from .local_mode import local_origin_note
                notes = [row for row in notes if local_origin_note(row.get('content'), record['_local'])]
            elif identity is None and any(read_author(row.get('content')) is not None for row in notes):
                return self._refused('native_maintenance_unqualified')
            consolidator = get_consolidator()
            quarantined = _source_capacity_quarantine(
                space_id, notes, getattr(consolidator, '_context_window', 0)
            )
            if quarantined:
                notes = [note for note in notes if note['key'] not in quarantined]
                policy = {**policy, 'quarantined_notes': dict(Counter(quarantined.values()))}
            if identity is not None and len(notes) >= policy['threshold']:
                from .auth_automation import capacity_allows, consolidation_cost
                from .consolidation_journal import Journal
                journal = Journal(storage, space_id, lambda: None)
                if await journal._pending():
                    return {**policy, 'status': 'blocked', 'reason': 'automatic_run_needs_attention'}
                batches = await journal.batches(notes, consolidator._batch_size)
                if getattr(get_auth_runtime(), 'authority', None) is None:
                    raise AutomaticConsolidationRefused('automation_authority_unavailable')
                from .auth_automation import store_capacity
                observation = store_capacity(identity, required=consolidation_cost(len(notes), len(batches)),
                    runs_used=record.get('automatic_runs_used', 0), personal=record['_personal'])
                if not capacity_allows(observation):
                    return {**policy, 'status': 'blocked', 'reason': 'automation_capacity', 'capacity': observation}
                policy = {**policy, 'capacity': observation}
            return {**policy, 'space_created_at': record['space_created_at'], 'eligible_notes': len(notes),
                    'status': 'ready' if len(notes) >= policy['threshold'] else 'waiting',
                    'reason': 'note_threshold' if len(notes) >= policy['threshold'] else 'below_threshold'}
        except AutomaticConsolidationRefused as error:
            return self._refused(str(error))
        except Exception:
            return self._refused('automatic_state_unavailable')

    @staticmethod
    def native_identity(space_id):
        from .auth_runtime import get_auth_runtime
        from .auth_automation import identity_of
        if _local_mode():
            return None  # No AUTH17 consent is ever read under ``off``.
        runtime = get_auth_runtime()
        if runtime is not None and getattr(runtime, 'authority', None) is not None:
            from .auth_automation import store_policy_rows, store_ticket_rights
            try:
                space, row = store_policy_rows(runtime.authority_snapshot(), space_id)
                if (space is None or row is None or row['revoked_at'] is not None
                        or not _same_instant(space['created_at'], row['space_incarnation'])):
                    return None
                candidate = type('Consent', (), dict(row, space_created_at=row['space_incarnation']))()
                checked = store_ticket_rights(runtime.authority, row['tenant_id'], candidate,
                    default_threshold=get_settings().auto_consolidation_threshold)
                return identity_of(checked)
            except Exception:
                return None
        return None

    async def check_space(self, space_id):
        try:
            from .auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
            blocked = None
            if runtime is not None and getattr(runtime, 'authority', None) is not None:
                async with self.queue.space_admission_lock(space_id):
                    sink, record, _ = await self._context(space_id)
                    if await self._settle_cached_control_attempt(space_id, sink):
                        sink, record, _ = await self._context(space_id)
                        if record['pending_job'] is not None:
                            blocked = {**self._policy(record), 'status': 'blocked',
                                       'reason': 'automatic_run_needs_attention'}
            result = blocked if blocked is not None else await self.queue.enqueue(
                space_id, '', 'automatic', automatic=True)
        except asyncio.CancelledError:
            raise
        except Exception:
            result = self._refused('automatic_state_unavailable')
        self._checks[space_id] = {k: v for k, v in result.items()
            if k in ('status', 'reason', 'threshold', 'source', 'eligible_notes', 'pending_notes',
                     'quarantined_notes', 'job_id', 'capacity')}
        if isinstance(result.get('trigger'), dict):
            self._checks[space_id].update({k: result['trigger'][k]
                for k in ('threshold', 'source', 'eligible_notes')})
        self._checks[space_id]['checked_at'] = _now()
        return result

    async def begin(self, job):
        """A verified marker precedes every automatic provider or bank effect."""
        async with self.queue.space_admission_lock(job.space_id):
            from .auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
            if runtime is not None and getattr(runtime, 'authority', None) is not None:
                sink, current, _ = await self._context(job.space_id)
                pending = self._mid_attempts.get((job.space_id, self._key(job.space_id)))
                pending_phase = None if pending is None else pending['phase']
                if await self._settle_cached_control_attempt(job.space_id, sink):
                    sink, current, _ = await self._context(job.space_id)
                    if current['pending_job'] is not None and current['pending_job'] != job.job_id:
                        return {'status': 'blocked', 'reason': 'automatic_run_needs_attention'}
                if current.get('_maintenance_reason') is not None:
                    return {'status': 'blocked', 'reason': current['_maintenance_reason']}
                if (current.get('_store_mode') and current['pending_job'] == job.job_id
                        and current['space_created_at'] == job.automatic_incarnation
                        and (await read_authority(self.native_identity, job.space_id)) == job.native_identity):
                    # A retry replays the caller-owned MID attempt with its
                    # original preimage and attempt id, even after a lost reply.
                    attempt_key = next((key for key, value in self._mid_attempts.items()
                        if key[0] == job.space_id and value.get('content')
                        and json.loads(value['content']).get('pending_job') == job.job_id), None)
                    if attempt_key is not None:
                        await self._write(job.space_id, sink, json.loads(self._mid_attempts[attempt_key]['content']),
                                          identity=job.native_identity,
                                          phase=self._mid_attempts[attempt_key]['phase'])
                    if pending_phase in (None, 'begin'):
                        return {'status': 'ready'}
                    return {'status': 'blocked', 'reason': 'automatic_run_needs_attention'}
            eligible = await self.eligibility(job.space_id)
            if eligible['status'] != 'ready':
                return eligible
            if (await read_authority(self.native_identity, job.space_id)) != job.native_identity:
                return {'status': 'blocked', 'reason': 'automation_authority_changed'}
            if eligible['space_created_at'] != job.automatic_incarnation:
                return {'status': 'blocked', 'reason': 'space_identity_unverified'}
            sink, record, _ = await self._context(job.space_id)
            if record['space_created_at'] != job.automatic_incarnation:
                return {'status': 'blocked', 'reason': 'space_identity_unverified'}
            record['pending_job'] = job.job_id
            if record.get('_store_mode'):
                record['automatic_runs_used'] = record.get('automatic_runs_used', 0) + 1
            try:
                await self._write(job.space_id, sink, record, identity=job.native_identity, phase='begin')
            except AutomaticConsolidationRefused as error:
                if str(error) == 'automation_capacity':
                    return {'status': 'blocked', 'reason': 'automation_capacity'}
                raise
        return {'status': 'ready'}

    async def finish(self, space_id, result, *, job_id=None, compaction=False, identity=None):
        """Known successful manual/global or automatic maintenance can resume it."""
        if type(result) is not dict:
            return
        if job_id is not None:
            async with self.queue.space_admission_lock(space_id):
                sink, record, _ = await self._context(space_id)
                if await self._settle_cached_control_attempt(space_id, sink):
                    sink, record, _ = await self._context(space_id)
                if record['pending_job'] == job_id and '_authorized' in record:
                    record.update(version=3 if record.get('_store_mode') or record['version'] == 3 else 2,
                        last_result=dict(job_id=job_id, status=result.get('status')
                        if result.get('status') in ('ok', 'error', 'partial', 'cancelled', 'not_run') else 'error',
                        notes_processed=result.get('notes_processed') if type(result.get('notes_processed')) is int
                        and result['notes_processed'] >= 0 else 0, finished_at=_now(),
                        maintenance_status=(result.get('auto_compaction') or {}).get('status', 'not_run')))
                    if (result.get('failure_reason') == 'automation_capacity'
                            or any(failure.get('error') == 'compaction_preimage_capacity'
                                for failure in (result.get('auto_compaction') or {}).get('failures', []))):
                        record['last_result']['failure_reason'] = 'automation_capacity'
                    await self._write(space_id, sink, record, identity=identity, phase='result')
        capacity_preflight = (result.get('status') == 'not_run'
            and result.get('failure_reason') == 'automation_capacity'
            and result.get('automatic_capacity_preflight') is True and result.get('notes_processed') == 0)
        if result.get('status') != 'ok' and not capacity_preflight:
            return
        auto = result.get('auto_compaction')
        if not isinstance(auto, dict) and job_id is None and not compaction:
            return  # an empty manual consolidation did not verify maintenance
        if isinstance(auto, dict) and (auto.get('status') not in ('ok', 'not_needed', 'disabled')
                                      or auto.get('recovery_required')):
            return
        async with self.queue.space_admission_lock(space_id):
            try:
                sink, record, _ = await self._context(space_id)
                if await self._settle_cached_control_attempt(space_id, sink):
                    sink, record, _ = await self._context(space_id)
            except AutomaticConsolidationRefused as error:
                if str(error) in ('native_maintenance_unqualified', 'local_maintenance_unqualified',
                                  'direct_local_route_required', 'space_unavailable'):
                    return  # no automatic pause exists to clear on these routes
                raise
            if record['pending_job'] is None or (job_id is not None and record['pending_job'] != job_id):
                return
            record['pending_job'] = None
            await self._write(space_id, sink, record, identity=identity, phase='clear')
            self._checks.pop(space_id, None)

    async def status(self, space_id, *, lane=None):
        try:
            _, record, _ = await self._context(space_id)
            policy = self._policy(record)
            lane = lane if lane is not None else await self.queue.get_space_summary(space_id)
            active = lane.get('running_job')
            state = 'disabled' if policy['threshold'] == 0 or record.get('_authorized') is False else 'waiting'
            reason = ('automation_not_authorized' if record.get('_authorized') is False else
                      'disabled_by_policy' if state == 'disabled' else 'eligibility_not_checked')
            last_check = dict(self._checks.get(space_id, {}))
            observation = None
            if state == 'waiting' and record.get('last_result', {}).get('status') == 'ok':
                reason = 'last_run_completed'
            if state == 'waiting' and last_check.get('status') in ('waiting', 'blocked', 'not_applicable'):
                state, reason = last_check['status'], last_check['reason']
            if state in ('waiting', 'blocked') and record.get('_authorized'):
                from .auth_runtime import get_auth_runtime
                try:
                    runtime = get_auth_runtime()
                    identity = (await read_authority(self.native_identity, space_id))
                    from .auth_automation import capacity_allows, consolidation_cost
                    size = max(1, get_settings().consolidation_batch_size)
                    threshold = policy['threshold']
                    if getattr(runtime, 'authority', None) is None:
                        raise RuntimeError('automation_authority_unavailable')
                    from .auth_automation import store_capacity
                    observation = store_capacity(identity,
                        required=consolidation_cost(threshold, (threshold + size - 1) // size),
                        runs_used=record.get('automatic_runs_used', 0), personal=record['_personal'])
                    if not capacity_allows(observation):
                        state, reason = 'blocked', 'automation_capacity'
                except Exception:
                    state, reason = 'blocked', 'automation_authority_unavailable'
            if policy['pending_job']:
                state, reason = 'blocked', 'automatic_run_needs_attention'
            if record.get('_maintenance_reason') is not None:
                state, reason = 'blocked', record['_maintenance_reason']
            if isinstance(active, dict) and active.get('trigger', {}).get('kind') == 'note_threshold':
                state, reason = active['status'], 'note_threshold'
            return {**policy, 'global_threshold': get_settings().auto_consolidation_threshold,
                    'space_created_at': record['space_created_at'],
                    'state': state, 'reason': reason,
                    'last_check': last_check, **({'capacity': observation} if observation is not None else {}), **({'last_result': record.get('last_result')} if record['version'] in (2, 3) else {})}
        except AutomaticConsolidationRefused as error:
            refused = self._refused(str(error))
        except Exception:
            refused = self._refused('automatic_state_unavailable')
        return {'state': refused['status'], 'reason': refused['reason'],
                'threshold': None, 'source': None, 'pending_job': None}

    async def _loop(self):
        while True:
            try:
                if _local_mode():
                    candidates = await self._local_candidates()
                    for space_id in candidates:
                        await self.check_space(space_id)
                    self._checks = {k: v for k, v in self._checks.items() if k in set(candidates)}
                else:
                    from .auth_runtime import get_auth_runtime
                    runtime = get_auth_runtime()
                    if runtime is not None and getattr(runtime, 'authority', None) is not None:
                        snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
                        default = get_settings().auto_consolidation_threshold
                        enabled = {(row['tenant_id'], row['space_id'], row['space_incarnation'])
                            for row in snapshot.tables['consolidation_consents']
                            if row['revoked_at'] is None
                            and (default if row['threshold'] is None else row['threshold']) > 0}
                        # Selection only avoids idle storage work. Admission and
                        # begin still recheck live consent, rights and Mesh fences.
                        candidates = {row['space_id'] for row in snapshot.tables['spaces']
                            if row['status'] == 'active' and row['retired_at'] is None
                            and (row['tenant_id'], row['space_id'], row['created_at']) in enabled}
                        # Lost replies must remain observable after consent is disabled;
                        # filtering them out would strand the existing recovery owner.
                        candidates.update(space for space, _ in self._mid_attempts)
                        candidates = sorted(candidates)
                    else:
                        prefixes = await get_storage().list_prefixes('')
                        candidates = [prefix.rstrip('/') for prefix in prefixes
                                      if not prefix.rstrip('/').startswith('_')]
                    present = set(candidates)
                    for space_id in candidates:
                        await self.check_space(space_id)
                    self._checks = {k: v for k, v in self._checks.items() if k in present}
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.warning('Automatic consolidation eligibility could not be checked')
            await asyncio.sleep(30)

    @staticmethod
    async def _local_candidates():
        """Common, active, non-Mesh spaces of the ``off`` deployment's tenant.

        Personal, Mesh-bound and retired spaces are never selected; sealed
        spaces are excluded again by every effect's epoch and space proof.
        """
        from .auth_runtime import get_auth_runtime
        from .local_mode import current_mode_state, space_visible
        state = current_mode_state()
        runtime = get_auth_runtime()
        if (state is None or state.mode != 'off' or not state.store_bound
                or runtime is None or getattr(runtime, 'authority', None) is None):
            return []
        snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
        deployment = snapshot.deployment
        if ((deployment['auth_mode'], deployment['auth_mode_epoch']) != ('off', state.epoch)
                or deployment['instance_id'] != state.origin_instance_id):
            return []
        tenant = deployment['default_tenant_id']
        return sorted(row['space_id'] for row in snapshot.tables['spaces']
                      if row['tenant_id'] == tenant and row['kind'] == 'common'
                      and row['status'] == 'active' and row['retired_at'] is None
                      and not row['mesh_bound'] and space_visible(row['space_id']))

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._loop())

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None


_auto_consolidation_service = None


def get_auto_consolidation_service():
    global _auto_consolidation_service
    if _auto_consolidation_service is None:
        from .consolidation_queue import get_consolidation_queue
        _auto_consolidation_service = AutoConsolidationService(queue=get_consolidation_queue())
    return _auto_consolidation_service


async def start_auto_consolidation():
    global _auto_consolidation_service
    if _auto_consolidation_service is None or _auto_consolidation_service._task is None:
        from .consolidation_queue import get_consolidation_queue
        _auto_consolidation_service = AutoConsolidationService(queue=get_consolidation_queue())
    _auto_consolidation_service.start()


async def stop_auto_consolidation():
    # Keep the service available while the existing queue drains/finishes.
    if _auto_consolidation_service is not None:
        await _auto_consolidation_service.stop()
