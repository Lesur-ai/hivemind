"""Store-backed admission and execution of space-scoped maintenance jobs."""
import asyncio
import json
import logging
from uuid import uuid4

from hivemind_authority.job_diagnostics import safe_diagnostic
from hivemind_authority.jobs import BATCH_FAILURE_CODES, GC_REFUSAL_CODES, JobExecutionError, JobRepository, valid_continuation
from hivemind_authority.loader import offload_read
from hivemind_authority.protocol import StoreError
from .job_identity import capture_job_identity, _space

logger = logging.getLogger(__name__)


class _JobProjection(dict):
    # Caller-bound attribution can access this non-mapping slot. Generic JSON
    # projections of the job, its result and progress cannot expose it.
    __slots__ = ('note_author_refs',)


class DurableConsolidationQueue:
    parallelism_model = 'one_lane_per_space'
    worker_process_model = 'one_worker_per_deployment'

    def __init__(self, runtime):
        self.runtime = runtime
        self.jobs = JobRepository(runtime.authority, clock=lambda: runtime.clock())
        self._locks = {}
        self._sealed = False
        self._inflight = set()

    async def enqueue(self, space_id, agent, requested_by, *, native_identity=None, automatic=False, _kind='consolidation', _options=None):
        if self._sealed:
            raise RuntimeError('maintenance_queue_closed')
        if (type(space_id) is not str or not space_id or type(agent) is not str
                or type(requested_by) is not str or not requested_by or type(automatic) is not bool
                or not automatic and native_identity is None or _kind not in ('consolidation', 'compaction', 'gc')
                or _kind in ('compaction', 'gc') and (agent or automatic)):
            raise StoreError('input')
        from .reservation_guard import assert_space_not_reserved
        async with self.space_admission_lock(space_id):
            if self._sealed:
                raise RuntimeError('maintenance_queue_closed')
            await assert_space_not_reserved(space_id)
            if _kind == 'gc':
                from .auth_policy import RequestIdentity
                if type(native_identity) is not RequestIdentity:
                    raise StoreError('input')
                self.runtime.gc._actor(native_identity, audit_refusal=True, space=space_id)
            trigger = None
            if automatic:
                if agent or requested_by != 'automatic' or native_identity is not None:
                    raise StoreError('input')
                lane = await self.get_space_readiness_summary(space_id)
                if lane['running_job_id'] or lane['queued_count']:
                    return {'status': 'waiting', 'reason': 'lane_busy'}
                from .mid_automation import get_auto_consolidation_service
                service = get_auto_consolidation_service()
                eligible = await service.eligibility(space_id)
                if eligible['status'] != 'ready':
                    return eligible
                from .auth_compaction_policy import policy_identity
                native_identity = await policy_identity(space_id, 'consolidate')
                trigger = {'kind': 'note_threshold', **{k: eligible[k] for k in
                           ('threshold', 'source', 'eligible_notes', 'space_created_at')}}
            identity = await capture_job_identity(self.runtime, native_identity, space_id, agent, automatic=automatic)
            if trigger is not None:
                from datetime import datetime
                try:
                    if (datetime.fromisoformat(trigger['space_created_at']) !=
                            datetime.fromisoformat(identity['space_created_at'])):
                        raise ValueError
                except (TypeError, ValueError):
                    raise StoreError('constraint') from None
                trigger['space_created_at'] = identity['space_created_at']
            subject = identity['subject']
            actor = subject.get('agent_id') if subject['kind'] == 'agent' else subject.get('user_id')
            if not automatic and requested_by != actor:
                raise StoreError('input')
            job_id = {'compaction': 'compact_', 'consolidation': 'consol_', 'gc': 'gc_'}[_kind] + uuid4().hex
            payload = dict(identity=identity, selected=agent, requested_by=requested_by)
            if trigger is not None:
                payload['trigger'] = trigger
            if _options is not None:
                payload['options'] = _options
            from .analytics.activity import durable_generation
            generation = await durable_generation(space_id, identity['space_created_at'])
            if self._sealed:
                raise RuntimeError('maintenance_queue_closed')
            task = asyncio.create_task(asyncio.to_thread(self.jobs.enqueue, identity['tenant_id'], job_id, space_id,
                                                         _kind, payload, self.runtime.clock(), coalesce=bool(agent),
                                                         analytics_generation=generation))
            self._inflight.add(task)
            cancelled = False
            try:
                while True:
                    try:
                        admitted = await asyncio.shield(task)
                        break
                    except asyncio.CancelledError:
                        cancelled = True
                        if task.done():
                            raise
                if cancelled:
                    raise asyncio.CancelledError
            finally:
                self._inflight.discard(task)
        return await self.get_job(admitted['job_id'])

    async def enqueue_compaction(self, space_id, requested_by, *, native_identity):
        return await self.enqueue(space_id, '', requested_by, native_identity=native_identity, _kind='compaction')

    async def enqueue_gc(self, space_id, requested_by, *, native_identity, max_age, delete_only, expected, selected_keys):
        if (type(max_age) is not int or not 0 <= max_age <= 365000 or type(delete_only) is not bool
                or type(expected) is not str or not expected or len(expected) > 2048
                or selected_keys is not None and (type(selected_keys) is not list or len(selected_keys) > 512
                    or any(type(key) is not str or len(key.encode()) > 1024 for key in selected_keys)
                    or len(set(selected_keys)) != len(selected_keys))):
            raise StoreError('input')
        return await self.enqueue(space_id, '', requested_by, native_identity=native_identity, _kind='gc',
                                  _options=dict(max_age=max_age, delete_only=delete_only,
                                                expected=expected, selected_keys=selected_keys))

    @staticmethod
    def _project(row, position=0):
        from .consolidation_queue import NO_AUTO_POLLING_CONTRACT, NO_AUTO_POLLING_NEXT_ACTION
        status = JobRepository.project(row, include_author_refs=True)
        try:
            body = json.loads(row['payload'])
            work = body['work']
            requested_by, selected = work['requested_by'], work['selected']
            if type(requested_by) is not str or not requested_by or type(selected) is not str:
                raise ValueError
        except (ValueError, TypeError, KeyError):
            raise StoreError('constraint') from None
        state = status['state']
        public_status = 'failed' if state == 'dead_letter' else state
        # Keep the status understood by existing lane/catalog/inspector
        # clients. The phase distinguishes cancellation from ordinary failure.
        phase = 'cancelled' if JobRepository.consolidation_interrupted(status) else public_status
        projected = dict(job_id=row['job_id'], space_id=row['space_id'], agent=selected, requested_by=requested_by,
                    kind={'compaction': 'manual_compaction', 'consolidation': 'consolidation', 'gc': 'gc'}[row['kind']],
                    status=public_status, state=state,
                    scope='agent' if selected else 'all_agents',
                    scope_label=f'Agent: {selected}' if selected else 'All agents',
                    queue_position=position, attempts=status['attempts'], requested_at=status['created_at'],
                    queued_at=status['created_at'], started_at=status['started_at'], finished_at=status['finished_at'],
                    error=status['error_code'], result=status['result'], guarantee='durable',
                    progress=(status.get('progress') or {'phase': 'running'}) if state == 'running' else
                        {**(status.get('progress') or {}), 'phase': phase},
                    next_action=NO_AUTO_POLLING_NEXT_ACTION, polling=dict(NO_AUTO_POLLING_CONTRACT))
        if row['kind'] == 'consolidation' and (last_activity := body.get('last_seen_at')):
            # JobRepository.project has validated the durable observation.
            projected['last_activity_at'] = last_activity
        if 'trigger' in work:
            projected['trigger'] = work['trigger']
        if 'inference_budget' in status:
            projected['inference_budget'] = status['inference_budget']
        if 'diagnostic' in status:
            # Why the last attempt stopped. It describes the past and grants nothing.
            projected['diagnostic'] = status['diagnostic']
        if 'note_author_refs' in status:
            projected = _JobProjection(projected)
            projected.note_author_refs = status['note_author_refs']
        return projected

    async def get_job(self, job_id):
        if type(job_id) is not str or not job_id:
            raise StoreError('input')
        row = await asyncio.to_thread(self.runtime.authority.read, None, lambda q: q.worker_job(job_id))
        if row is None or row['kind'] not in ('consolidation', 'compaction', 'gc'):
            return {'status': 'not_found', 'message': f"Consolidation job '{job_id}' not found"}
        return self._project(row)

    async def get_space_summary(self, space_id):
        _, tenant, _ = _space(self.runtime, space_id)
        active, recent = await asyncio.to_thread(self.runtime.authority.read, tenant,
            lambda q: (q.active_jobs_for_space(space_id), q.recent_jobs_for_space(space_id, 10)))
        rows = sorted((r for r in active if r['kind'] in ('consolidation', 'compaction', 'gc')),
                      key=lambda r: r['enqueue_seq'])
        running = next((self._project(r, 1) for r in rows if r['state'] == 'running'), None)
        pending = [self._project(r, i + 2 if running else i + 1)
                   for i, r in enumerate(r for r in rows if r['state'] == 'queued')]
        latest = [self._project(r) for r in recent if r['kind'] in ('consolidation', 'compaction', 'gc')]
        state = 'running' if running else 'queued' if pending else 'failed' if latest and latest[0]['status'] == 'failed' else 'idle'
        from ..config import get_settings
        return dict(space_id=space_id, lane_state=state, parallelism_model=self.parallelism_model,
                    worker_process_model=self.worker_process_model,
                    guarantee='durable', running_job=running, queued_count=len(pending),
                    queued_job_ids=[r['job_id'] for r in pending], queued_jobs=pending,
                    latest_jobs=latest, manual_compaction=next((r for r in latest if r['kind'] == 'manual_compaction'), None),
                    service_config={'batch_size': get_settings().consolidation_batch_size})

    async def get_space_readiness_summary(self, space_id):
        _, tenant, _ = _space(self.runtime, space_id)
        rows = await asyncio.to_thread(self.runtime.authority.read, tenant,
                                       lambda q: q.active_jobs_for_space(space_id))
        return dict(running_job_id=next((r['job_id'] for r in rows if r['state'] == 'running'), ''),
                    queued_count=sum(r['state'] == 'queued' for r in rows))

    async def active_automatic_jobs(self):
        """Every queued or running automatic consolidation job, by space, in one store read (#3727).

        The producer counts its lane bound from this, not from what it remembers, so a Core
        restart starts from the jobs still in the durable queue.
        """
        def automatic(row):
            try:
                return row['kind'] == 'consolidation' and json.loads(row['payload'])['work']['requested_by'] == 'automatic'
            except (ValueError, TypeError, KeyError):
                return False

        def read(instance):
            found = {}
            for tenant in instance.scan('tenants'):
                q = instance.scoped(tenant['tenant_id'])
                for space in q.scan('spaces'):
                    for row in q.active_jobs_for_space(space['space_id']):
                        if automatic(row):
                            found[row['space_id']] = row['job_id']
            return found
        return await asyncio.to_thread(self.runtime.authority.read, None, read)

    async def lane_snapshot(self, space_id):
        summary = await self.get_space_readiness_summary(space_id)
        return bool(summary['running_job_id']), summary['queued_count']

    async def lane_activity(self, space_id):
        activity = await asyncio.to_thread(self.jobs.space_activity, space_id, self.runtime.clock())
        return activity.running, activity.queued, activity

    def space_admission_lock(self, space_id):
        return self._locks.setdefault(space_id, asyncio.Lock())

    async def close(self):
        self._sealed = True
        if self._inflight:
            await asyncio.gather(*(asyncio.shield(task) for task in tuple(self._inflight)), return_exceptions=True)


async def execute_consolidation(runtime, row):
    """Execute a claimed store job after reconstructing current authority."""
    from . import consolidation_queue
    from .analytics.activity import (InferenceActivity, compaction_totals, job_observation, observe_job,
                                     time_value, track_inference)
    from .job_fence import await_owned_effect
    from .job_identity import restore_job_identity
    from .locks import get_lock_manager
    try:
        if row['kind'] != 'consolidation' or row['state'] != 'running':
            raise ValueError
        work = json.loads(row['payload'])['work']
        if type(work) is not dict or set(work) not in ({'identity', 'selected', 'requested_by'},
                                                       {'identity', 'selected', 'requested_by', 'trigger'},
                                                       {'identity', 'selected', 'requested_by', 'after'}):
            raise ValueError
        space, selected = row['space_id'], work['selected']
        # #3722: a follow-up job continues its predecessor's backlog after this key.
        after = work.get('after', '')
        if type(after) is not str or after and not valid_continuation(space, after):
            raise ValueError
        if work['identity']['tenant_id'] != row['tenant_id']:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise StoreError('constraint') from None
    from .stop_diagnostics import tag_phase
    try:
        identity = await restore_job_identity(runtime, work['identity'], space, selected,
                                              job=dict(work, kind=row['kind']))
    except Exception as error:
        # The same refusal is raised; only its phase is remembered.
        tag_phase(error, 'admission')
        raise
    async with get_lock_manager().consolidation(space):
        automatic = work.get('trigger')
        if automatic is not None:
            from types import SimpleNamespace
            from .auth_compaction_policy import PolicyMaintenanceIdentity
            from .mid_automation import get_auto_consolidation_service
            if (type(identity) is not PolicyMaintenanceIdentity or identity.purpose != 'consolidate'
                    or selected or type(automatic) is not dict
                    or set(automatic) != {'kind', 'threshold', 'source', 'eligible_notes', 'space_created_at'}
                    or automatic['kind'] != 'note_threshold'
                    or automatic['space_created_at'] != work['identity']['space_created_at']):
                raise StoreError('constraint')
            service = get_auto_consolidation_service()
            admission = await service.begin(SimpleNamespace(space_id=space, job_id=row['job_id'],
                native_identity=identity, automatic_incarnation=automatic['space_created_at']))
            if admission.get('status') != 'ready':
                raise RuntimeError('automatic_consolidation_refused')
        try:
            storage = await runtime.mid.facade(identity, space, selected)
        except Exception as error:
            tag_phase(error, 'admission')
            raise
        storage.scan_after = after
        jobs = JobRepository(runtime.authority, clock=runtime.clock)
        authors_reported = False

        async def write_job(method, *args, **kwargs):
            # A checkpoint that was already submitted belongs to this lane,
            # even if its handler is cancelled before the thread returns.
            task = asyncio.create_task(asyncio.to_thread(
                method, row['tenant_id'], row['job_id'], row['lease_owner'], row['lease_term'],
                runtime.clock(), *args, **kwargs))
            return await await_owned_effect(task)

        async def inference_budget(operation, amount):
            sources = ({key: source['content_sha256'] for key, source in storage.note_sources.items()}
                       if operation == 'start' else None)
            return await write_job(jobs.inference_budget, operation, amount, sources=sources)

        checkpoint = json.loads(row['payload']).get('continuation')
        continuation = None
        if checkpoint is not None:
            from .consolidation_continuation import ConsolidationContinuation
            async def retain(operation, amount):
                return await write_job(jobs.consolidation_checkpoint, operation, amount)
            continuation = storage.continuation = ConsolidationContinuation(storage, row, checkpoint, retain)

        async def progress(value):
            nonlocal authors_reported
            value = dict(value)
            if not authors_reported and 'notes_total' in value:
                try:
                    value['note_author_refs'] = await offload_read(runtime.authority, storage.consolidation_author_refs)
                except Exception:
                    pass  # Attribution is optional, even when progress can still be written.
            if value.get('phase') == 'done':
                value['phase'] = 'consolidated'  # Downstream maintenance is not done yet.
            await write_job(jobs.progress, value)
            authors_reported = authors_reported or 'note_author_refs' in value

        usage, result = InferenceActivity(), None
        try:
            with track_inference(usage):
                result = await consolidation_queue.get_consolidator().consolidate(
                    space, agent=selected, enforce_cooldown=False, storage=storage, progress_callback=progress,
                    inference_budget_callback=inference_budget)
        finally:
            usage.observe_job(result)
        more = getattr(storage, 'more_after', None)
        # #3722: the rest of the backlog follows in a new job. Each link
        # consumes a note or moves the cursor forward, so a chain ends. The
        # cursor is recorded with the committed window, so the follow-up is
        # queued in the transaction that ends this job, however it ends.
        if (automatic is None and type(result) is dict and result.get('status') == 'ok' and type(more) is str
                and (more > after or result.get('notes_processed', 0) > 0)):
            result = dict(result, continue_after=more)
        if continuation is not None and continuation.can_retry(result):
            # Preserve the automatic pending job/charged run. The existing
            # queue will retry under a fresh lease and current admission;
            # journal and receipts, never this result, decide what is reusable.
            raise JobExecutionError('worker_failed', result, safe_diagnostic(result.get('diagnostic')))
        if type(result) is dict and result.get('status') == 'ok' and result.get('notes_processed', 0) > 0:
            from .auth_maintenance import MaintenanceIdentity
            from .mid_automation import compact_after_consolidation, get_auto_consolidation_service
            try:
                await write_job(jobs.record_consolidation_result, result, activity=job_observation.get())
            except Exception:
                # No maintenance begins without durable preservation. Let the
                # worker finalize already committed work without replay.
                interrupted = dict(result, status='partial', auto_compaction={
                    'status': 'not_run', 'recovery_required': continuation is not None})
                if continuation is not None and continuation.can_retry(interrupted):
                    raise JobExecutionError('worker_failed', interrupted) from None
                return interrupted
            if continuation is not None:
                try:
                    await continuation.release_completed_markers()
                except Exception:
                    # The MID result is already durable. Unreleased markers
                    # still block automatic admission and can be reconciled
                    # through the existing journal owner.
                    logger.warning('Journal pending-marker cleanup deferred: space=%s', space)
            try:
                await progress({'phase': 'compacting'})
            except Exception:
                pass  # Telemetry has the same best-effort boundary as the consolidator.

            # #2287: every caller's successful job is followed by the instance's
            # compaction policy; the follow-up chooses its own authority.
            try:
                followup = await compact_after_consolidation(space, native_identity=identity)
            except asyncio.CancelledError as error:
                # The notes already committed. Keep maintenance cancellation
                # separate instead of requeueing inference.
                followup = getattr(error, 'mid_auto_compaction_result',
                    {'status': 'cancelled', 'recovery_required': True})
            result = dict(result, auto_compaction=followup)
            observe_job({'auto_compaction': dict(
                started_at=time_value(followup.get('started_at')),
                finished_at=time_value(followup.get('finished_at')), **compaction_totals(followup))})
            # Keep the committed consolidation outcome, as the legacy queue
            # does. Maintenance has its own outcome and automatic hold.
            if not selected and type(identity) is MaintenanceIdentity:
                try:
                    # This is the Portal's verified manual recovery path.
                    # The existing finish guard preserves the marker if the
                    # follow-up failed, was skipped, or still needs recovery.
                    await get_auto_consolidation_service().finish(space, result, identity=identity)
                except Exception:
                    logger.warning('Automatic consolidation admission remains paused: space=%s', space)
        if automatic is not None:
            try:
                await service.finish(space, result, job_id=row['job_id'], identity=identity)
            except Exception:
                # Consolidation may already have committed; never infer again
                # merely because its automatic-control finalization failed.
                return dict(result, status='partial', apply_may_have_mutated=True)
    if type(result) is not dict or result.get('status') not in ('ok', 'partial'):
        # The engine's closed stop description travels with the failure; the
        # store sanitizes it again and keeps it outside the result.
        stop = safe_diagnostic(result.get('diagnostic')) if type(result) is dict else None
        if (type(result) is dict and type(result.get('failure_reason')) is str
                and result['failure_reason'] in BATCH_FAILURE_CODES):
            raise JobExecutionError(result['failure_reason'], result, stop)
        if stop is not None:
            # A stop outside the batch codes used to lose its result and cause.
            raise JobExecutionError('worker_failed', result, stop)
        raise RuntimeError('consolidation_failed')
    return result


async def execute_compaction(runtime, row):
    from .analytics.activity import compaction_totals, observe_job
    from .job_identity import restore_job_identity
    from .auth_maintenance import current_maintenance
    from .engines import get_engine_registry
    from .locks import get_lock_manager
    from .write_sink import DirectLocalWriteSink, StagedWriteNotImplemented
    try:
        work = json.loads(row['payload'])['work']
        if (row['kind'] != 'compaction' or row['state'] != 'running' or work['selected'] != ''
                or set(work) != {'identity', 'selected', 'requested_by'}
                or work['identity']['tenant_id'] != row['tenant_id']):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise StoreError('constraint') from None
    space = row['space_id']
    identity = await restore_job_identity(runtime, work['identity'], space, '')
    async with get_lock_manager().consolidation(space):
        token = current_maintenance.set(identity)
        try:
            engine = await get_engine_registry().mid_engine(space)
            if not isinstance(engine.write_sink, DirectLocalWriteSink):
                raise StagedWriteNotImplemented(op='compact', key=f'{space}/bank/')
            with engine._tool_compaction_authority(space):
                result = await engine.compact_bank(space, dry_run=False)
        finally:
            current_maintenance.reset(token)
    if type(result) is not dict or result.get('status') not in ('ok', 'partial'):
        raise RuntimeError('compaction_failed')
    observe_job(compaction_totals(result))
    return result


async def execute_gc(runtime, row):
    from .job_identity import restore_job_identity
    try:
        work = json.loads(row['payload'])['work']
        if (row['kind'] != 'gc' or row['state'] != 'running' or work['selected'] != ''
                or set(work) != {'identity', 'selected', 'requested_by', 'options'}
                or work['identity']['tenant_id'] != row['tenant_id']):
            raise ValueError
        options = work['options']
        if type(options) is not dict or set(options) != {'max_age', 'delete_only', 'expected', 'selected_keys'}:
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise StoreError('constraint') from None
    identity = await restore_job_identity(runtime, work['identity'], row['space_id'], '')
    result = await runtime.gc.run(identity, row['space_id'], options['max_age'], True,
                                  options['delete_only'], options['expected'], options['selected_keys'])
    if type(result) is dict and result.get('reason') in GC_REFUSAL_CODES:
        raise JobExecutionError(result['reason'], {'status': 'error'})
    if type(result) is not dict or result.get('status') not in ('ok', 'partial'):
        raise RuntimeError('gc_failed')
    return result
