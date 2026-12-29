"""Deployment worker lease, durable job execution, and process entrypoint."""
import asyncio
import logging
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from contextvars import copy_context
from datetime import datetime, timedelta
from collections.abc import Awaitable, Callable, Mapping

from hivemind_authority.jobs import JobExecutionError, JobOwnershipConflict, JobRepository
from hivemind_authority.protocol import StoreError
from .core.exact_io import _finish_local


_DISPATCH_PAGE_SIZE = 16
# A claim that finds nothing to run for a candidate costs a writer transaction
# that scans the space's whole effect history (#3168). The same candidate is
# offered again after 2 s, then 4, 8 ... up to 60 s: a write still in flight
# delays a job by at most 2 s, and a space held for hours costs about one scan
# a minute instead of one a second. 60 s matches the worker lease the restart
# procedure already waits for; a restarted worker starts with no record, so
# that procedure's delays are unchanged.
_BLOCKED_CLAIM_RETRY_FIRST_SECONDS = 2
_BLOCKED_CLAIM_RETRY_MAX_SECONDS = 60
# A live worker settles its own unsettled effects (#3133) at most this often,
# and only while it holds one whose job is no longer executing here. With the
# held job's lease ended at the hold, the job ends within the 40 s physical
# quarantine plus this interval, instead of waiting for a restart.
_OWN_EFFECT_SWEEP_SECONDS = 15
logger = logging.getLogger(__name__)


def _log_job_hold(job, reason):
    if job is not None:
        logger.warning('Durable job held: reason=%s space=%s job=%s kind=%s attempt=%s',
                       reason, job['space_id'], job['job_id'], job['kind'], job['attempts'])


def _log_job_failure(job, code, diagnostic, outcome):
    """One content-free line per failed attempt: ids and closed codes only (#2919)."""
    from hivemind_authority.job_diagnostics import safe_diagnostic
    stop = safe_diagnostic(diagnostic) or {}
    state = outcome.get('state') if type(outcome) is dict else None
    logger.warning('Durable job attempt failed: job=%s kind=%s space=%s attempt=%s error=%s phase=%s cause=%s '
                   'state=%s', job['job_id'], job['kind'], job['space_id'], job['attempts'], code,
                   stop.get('phase', 'unknown'), stop.get('cause', 'unobserved'), state or 'unknown')


_OAUTH_POLICY_MISSING = (
    'Durable worker has no OAuth policy while the authority store holds OAuth connections: jobs requested '
    'by OAuth agents are refused at admission (cause oauth_policy_missing). Give the worker the same '
    'AUTH_RUNTIME_OAUTH_POLICY_FILE as Core and recreate both services, for example '
    '"docker compose up -d hivemind hivemind-worker"; a restart does not reload .env. If OAuth was turned '
    'off on purpose, this stops once the remaining OAuth connections expire.')


def _oauth_in_use(q, now):
    """Whether OAuth agents can still present credentials: live access, live family or Claude trust.

    Registered clients alone do not count: they outlive a deliberate shutdown of OAuth.
    """
    for tenant in q.scan('tenants'):
        if tenant['status'] != 'active':
            continue
        scoped = q.scoped(tenant['tenant_id'])
        if any(row['kind'] == 'oauth' and row['revoked_at'] is None
               and (row['not_after'] is None or now < row['not_after']) for row in scoped.scan('credentials')):
            return True
        if any(row['kind'] == 'family' and row['revoked_at'] is None and now < row['expires_at']
               for row in scoped.scan('oauth_grants')):
            return True
        trust = scoped.get('claude_tenant_trust', (tenant['tenant_id'],))
        if trust is not None and trust['issuer'] is not None:
            return True
    return False


async def _check_oauth_policy(runtime, store, clock):
    """Say loudly at startup when OAuth jobs would be refused; never blocks the worker."""
    if getattr(getattr(runtime, 'native', None), 'oauth', None) is not None:
        return
    try:
        now = clock()
        in_use = await asyncio.to_thread(store.read, None, lambda q: _oauth_in_use(q, now))
    except Exception:
        logger.warning('Durable worker could not compare its OAuth policy with the authority store')
        return
    if in_use:
        logger.error(_OAUTH_POLICY_MISSING)


def _described(diagnostic):
    """Pass a stop description only when one was observed."""
    return {} if diagnostic is None else {'diagnostic': diagnostic}


async def _drain_call(awaitable):
    task = asyncio.ensure_future(awaitable)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await _finish_local((task,))
        raise


class WorkerSupervisor:
    """Own the deployment lease while fenced reconciliation and work run."""
    def __init__(self, jobs, *, owner, clock, lease_seconds=60, quarantine_seconds=40,
                 fail_stop=None, store_call=None):
        if type(lease_seconds) is not int or not 3 <= lease_seconds <= 3600:
            raise ValueError('invalid worker lease')
        self.jobs, self.owner, self.clock = jobs, owner, clock
        self.lease_seconds, self.quarantine_seconds = lease_seconds, quarantine_seconds
        self.fail_stop = fail_stop or (lambda: os._exit(70))
        self.store_call = store_call or asyncio.to_thread
        self.halted = asyncio.Event()

    async def run(self, serve, reconcile, prepare=None):
        lease = await _drain_call(self.store_call(self.jobs.acquire_worker, self.owner, self.clock(),
                                        lease_seconds=self.lease_seconds,
                                        quarantine_seconds=self.quarantine_seconds))
        term = lease['term']
        renewal = None
        async def heartbeat():
            nonlocal renewal
            while True:
                await asyncio.sleep(self.lease_seconds / 3)
                renewal = asyncio.create_task(self.store_call(
                    self.jobs.heartbeat_worker, self.owner, term, self.clock(),
                    lease_seconds=self.lease_seconds))
                try:
                    await asyncio.wait_for(asyncio.shield(renewal), timeout=self.lease_seconds / 3)
                except Exception:
                    self.halted.set()
                    logger.error('Durable worker deployment heartbeat failed')
                    self.fail_stop()
                    raise RuntimeError('worker fail-stop returned') from None
        async def execute():
            from .core.job_fence import CURRENT_WORKER_FENCE
            token = CURRENT_WORKER_FENCE.set((self.jobs, self.owner, term, self.clock, self.fail_stop))
            try:
                if prepare is not None:
                    await prepare()  # Reads only: they may run before the quarantine ends.
                while self.clock() < lease['not_before']:
                    remaining = (datetime.fromisoformat(lease['not_before']) -
                                 datetime.fromisoformat(self.clock())).total_seconds()
                    await asyncio.sleep(min(1, max(remaining, 0.01)))
                await _drain_call(self.store_call(self.jobs.check_worker, self.owner, term, self.clock()))
                await reconcile()
                await _drain_call(self.store_call(self.jobs.check_worker, self.owner, term, self.clock()))
                await serve()
            finally:
                CURRENT_WORKER_FENCE.reset(token)
        heartbeat_task = asyncio.create_task(heartbeat())
        work_task = asyncio.create_task(execute())
        try:
            done, _ = await asyncio.wait((heartbeat_task, work_task), return_when=asyncio.FIRST_COMPLETED)
            if heartbeat_task in done:
                await heartbeat_task
            await work_task
        finally:
            self.halted.set()
            work_task.cancel()
            try:
                # In-flight effects still need the deployment fence to settle.
                await _drain_call(asyncio.gather(work_task, return_exceptions=True))
            finally:
                heartbeat_task.cancel()
                owned = (heartbeat_task,) if renewal is None else (heartbeat_task, renewal)
                await _drain_call(asyncio.gather(*owned, return_exceptions=True))


class JobWorker:
    def __init__(self, jobs: JobRepository, handlers: Mapping[str, Callable[..., Awaitable[dict | None]]],
                 *, owner: str, clock: Callable[[], str], lease_seconds: int = 60, store_call=None,
                 diagnose: Callable[[BaseException], dict | None] | None = None, storage=None):
        if type(owner) is not str or not owner or type(lease_seconds) is not int or not 3 <= lease_seconds <= 3600:
            raise ValueError('invalid worker configuration')
        from .core.job_recovery import OwnEffects
        self.jobs, self.handlers = jobs, dict(handlers)
        self.owner, self.clock, self.lease_seconds = owner, clock, lease_seconds
        self.store_call = store_call or asyncio.to_thread
        # Closed classifier of handler exceptions; without one, none is described.
        self.diagnose = diagnose
        # Object storage for the exact read of an own unsettled effect; without
        # it, only a restart reconciles (#3133).
        self.storage = storage
        self.effects = OwnEffects()
        self._reconciling = {}  # Ledger target -> its running reconciliation task.
        self.executing = set()  # Job IDs whose handler or terminal write runs in this process.

    async def _call(self, method, *args, **kwargs):
        return await _drain_call(self.store_call(method, *args, **kwargs))

    def _diagnostic(self, error):
        """Closed description of a handler failure; classification never fails a job."""
        if isinstance(error, JobExecutionError):
            return error.diagnostic
        if self.diagnose is None:
            return None
        try:
            return self.diagnose(error)
        except Exception:
            return None

    async def _finish(self, job, method, *args, **kwargs):
        """Write a terminal outcome; name the cause when an unsettled effect refuses it."""
        try:
            return await self._call(method, *args, **kwargs)
        except JobOwnershipConflict as conflict:
            if conflict.reason == 'effect_unsettled':
                # The row cannot be closed and would otherwise only look
                # running. Best effort: the refusal itself is what propagates.
                try:
                    await self._call(self.jobs.hold, job['tenant_id'], job['job_id'], self.owner,
                                     job['lease_term'], self.clock(),
                                     {'cause': 'effect_unsettled', 'phase': 'settlement'})
                except Exception:
                    pass
            raise

    async def _check_global(self):
        from .core.job_fence import CURRENT_WORKER_FENCE
        fence = CURRENT_WORKER_FENCE.get()
        if fence is None:
            return
        jobs, owner, term, clock, fail_stop = fence
        try:
            if jobs.store is not self.jobs.store or owner != self.owner:
                raise StoreError('lease_lost')
            await self._call(lambda: jobs.check_worker(owner, term, clock()))
        except Exception:
            logger.error('Durable worker deployment lease check failed')
            fail_stop()
            raise RuntimeError('worker fail-stop returned') from None

    async def claim(self, tenant, *, candidate=None, stopping=lambda: False):
        await self._check_global()
        if stopping():
            return None
        from .core.job_fence import CURRENT_WORKER_FENCE
        fence = CURRENT_WORKER_FENCE.get()
        claim = asyncio.create_task(self.store_call(self.jobs.claim, tenant, self.owner, self.clock(),
            lease_seconds=self.lease_seconds, kinds=tuple(self.handlers),
            worker_term=fence[2] if fence else None, candidate=candidate))
        try:
            job = await _drain_call(claim)
            await self._check_global()
        except asyncio.CancelledError:
            if not claim.cancelled() and claim.exception() is None:
                _log_job_hold(claim.result(), 'claim_cancelled')
            raise
        except StoreError as error:
            if str(error) == 'lease_lost':
                await self._check_global()
            raise
        return job

    async def run_once(self, tenant: str, *, stopping=lambda: False) -> str:
        job = await self.claim(tenant, stopping=stopping)
        if job is None:
            return 'idle'
        return await self.execute(job, stopping=stopping)

    async def execute(self, job, *, stopping):
        if stopping():
            _log_job_hold(job, 'claim_abandoned')
            return 'idle'
        tenant = job['tenant_id']
        job_id, term = job['job_id'], job['lease_term']
        handler = self.handlers.get(job['kind'])
        if handler is None:
            await self._call(self.jobs.fail, tenant, job_id, self.owner, term,
                                    self.clock(), 'worker_failed')
            return 'failed'
        from .core.job_fence import CURRENT_JOB_FENCE
        from .core.analytics.activity import JobUsage, job_observation, job_usage
        from .config import get_settings

        async def handle():
            # The dispatch task and the handler can be scheduled on different
            # loop turns. An observed stop must win even on the latter turn.
            if stopping():
                raise _LaunchStopped
            from .core.job_fence import CURRENT_JOB_STOP
            stop_token = CURRENT_JOB_STOP.set(stopping)
            try:
                return await handler(job)
            finally:
                CURRENT_JOB_STOP.reset(stop_token)

        from .core.job_fence import CURRENT_EFFECT_LEDGER
        token = CURRENT_JOB_FENCE.set((job_id, term))
        ledger_token = CURRENT_EFFECT_LEDGER.set(self.effects)
        activity = {} if get_settings().analytics_enabled else None
        # Model tokens and MID file writes of this attempt, per minute (#2170).
        usage = JobUsage(lambda: datetime.fromisoformat(self.clock())) if activity is not None else None

        def report(now, *, final=False):
            return usage.report(now, final=final) if usage is not None else None

        observation_token = job_observation.set(activity)
        usage_token = job_usage.set(usage)
        self.executing.add(job_id)
        try:
            task = asyncio.create_task(handle())
        except BaseException:
            self.executing.discard(job_id)
            raise
        finally:
            job_usage.reset(usage_token)
            job_observation.reset(observation_token)
            CURRENT_EFFECT_LEDGER.reset(ledger_token)
            CURRENT_JOB_FENCE.reset(token)
        try:
            while not task.done():
                done, _ = await asyncio.wait((task,), timeout=self.lease_seconds / 3)
                if done:
                    break
                try:
                    now = self.clock()
                    row = await self._call(self.jobs.heartbeat, tenant, job_id, self.owner,
                                                  term, now, lease_seconds=self.lease_seconds, usage=report(now))
                except JobOwnershipConflict:
                    _log_job_hold(job, 'lease_lost')
                    return 'lease_lost'
                if row['state'] != 'running':
                    _log_job_hold(job, 'lease_lost')
                    return 'lease_lost'
            try:
                result = await task
            except _LaunchStopped:
                _log_job_hold(job, 'claim_abandoned')
                return 'idle'
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
                now = self.clock()
                updated = await self._call(self.jobs.fail, tenant, job_id, self.owner, term,
                                        now, 'worker_failed', activity=activity,
                                        cancelled=activity is not None, usage=report(now, final=True))
                return 'succeeded' if type(updated) is dict and updated.get('state') == 'succeeded' else 'failed'
            except Exception as error:
                await self._check_global()
                code = error.code if isinstance(error, JobExecutionError) else 'worker_failed'
                result = error.result if isinstance(error, JobExecutionError) else None
                stop = self._diagnostic(error)
                now = self.clock()
                # The store decides from the closed cause whether another
                # attempt is useful; no exception text is passed.
                updated = await self._finish(job, self.jobs.fail, tenant, job_id, self.owner, term,
                                   now, code, result=result, activity=activity, usage=report(now, final=True),
                                   **_described(stop))
                _log_job_failure(job, code, stop, updated)
                return 'succeeded' if type(updated) is dict and updated.get('state') == 'succeeded' else 'failed'
            await self._check_global()
            if isinstance(result, dict) and result.get('status') == 'partial':
                # The consolidator explicitly reports that mutations may have
                # happened; repeating inference could apply them twice.
                now = self.clock()
                updated = await self._finish(job, self.jobs.fail, tenant, job_id, self.owner, term,
                                   now, {'compaction': 'compaction_partial', 'gc': 'gc_partial'}.get(job['kind'], 'consolidation_partial'),
                                   result=result, activity=activity, usage=report(now, final=True),
                                   **_described(result.get('diagnostic')))
                return 'succeeded' if type(updated) is dict and updated.get('state') == 'succeeded' else 'failed'
            now = self.clock()
            await self._finish(job, self.jobs.succeed, tenant, job_id, self.owner, term, now, result,
                               activity=activity, usage=report(now, final=True))
            return 'succeeded'
        finally:
            try:
                if not task.done():
                    task.cancel()
                await _drain_call(asyncio.gather(task, return_exceptions=True))
            finally:
                self.executing.discard(job_id)

    def _forget_reconciliation(self, target, task):
        # Only the task that owns the record may remove it.
        if self._reconciling.get(target) is task:
            del self._reconciling[target]

    async def reconcile_own_effects(self, on_released=None):
        """Settle this worker's own unsettled effects of jobs no longer executing here (#3133).

        Each entry is reconciled in its own task, so a storage read that
        stalls holds back only its own entry: other entries, of this call or
        of a later one, proceed, and an entry whose reconciliation is still
        running is never started twice. ``on_released(tenant, space)`` runs as
        each effect is settled. Returns the pairs settled by the entries this
        call started. Without storage or a worker fence this does nothing.
        """
        from .core.job_fence import CURRENT_WORKER_FENCE
        from .core.job_recovery import reconcile_own_effect
        fence = CURRENT_WORKER_FENCE.get()
        if self.storage is None or fence is None:
            return set()
        if not any(target not in self._reconciling for target, _ in self.effects.pending(self.executing)):
            return set()
        await self._check_global()
        _, owner, term, clock, _ = fence
        # Select and register with no await in between: a sweep that
        # overlaps this one sees every entry started here as in flight.
        started = []
        for target, entry in self.effects.pending(self.executing):
            if target in self._reconciling:
                continue
            task = asyncio.ensure_future(reconcile_own_effect(
                self.jobs, self.storage, self.effects, target, entry, owner=owner, term=term, clock=clock,
                store_call=self._call))
            self._reconciling[target] = task
            task.add_done_callback(lambda done, target=target: self._forget_reconciliation(target, done))
            started.append(task)
        released = set()
        try:
            for finished in asyncio.as_completed(started):
                try:
                    pair = await finished
                except StoreError as error:
                    if str(error) == 'lease_lost':
                        await self._check_global()
                    raise
                if pair is not None:
                    released.add(pair)
                    if on_released is not None:
                        on_released(*pair)
        except BaseException:
            for task in started:
                task.cancel()
            await _drain_call(asyncio.gather(*started, return_exceptions=True))
            raise
        return released


class _LaunchStopped(Exception):
    pass


class _ClaimBackoff:
    """Candidates whose last claim ran nothing, and when to offer them again.

    Only a hint for the scheduler, kept in this process: the claim transaction
    still decides. A record names the candidate's job, so a claim that returned
    nothing because it closed that job (dead letter, recovered result) never
    delays the space's next job, which has another ID. At most one record per
    space with a claimable job in the latest complete pass.
    """

    def __init__(self):
        self._records = {}  # (tenant, space) -> (job_id, refused_at, retry_at, delay)

    def __len__(self):
        return len(self._records)

    def holds(self, tenant, space):
        return (tenant, space) in self._records

    def due(self, tenant, space, job_id, now):
        record = self._records.get((tenant, space))
        if record is None or record[0] != job_id:
            return True
        at = datetime.fromisoformat(now)
        # A clock that moved back must not stretch the delay.
        return at >= record[2] or at < record[1]

    def refused(self, tenant, space, job_id, now):
        record = self._records.get((tenant, space))
        delay = (min(record[3] * 2, _BLOCKED_CLAIM_RETRY_MAX_SECONDS)
                 if record is not None and record[0] == job_id else _BLOCKED_CLAIM_RETRY_FIRST_SECONDS)
        at = datetime.fromisoformat(now)
        self._records[(tenant, space)] = (job_id, at, at + timedelta(seconds=delay), delay)

    def claimed(self, tenant, space):
        self._records.pop((tenant, space), None)

    def keep_only(self, seen):
        """Forget spaces that no longer have a claimable job."""
        for key in self._records.keys() - seen:
            del self._records[key]


async def _dispatch(worker, supervisor, stop, *, once):
    """One scheduler, with a task only for an admitted space."""
    store = worker.jobs.store
    active = set()
    completed = asyncio.Event()

    def stopping():
        return supervisor.halted.is_set() or (stop is not None and stop.is_set())

    async def lane(job):
        try:
            outcome = await worker.execute(job, stopping=stopping)
            if outcome == 'lease_lost':
                await worker._check_global()
        except JobOwnershipConflict as error:
            _log_job_hold(job, error.reason)
            await worker._check_global()
        finally:
            active.remove(job['space_id'])
            completed.set()

    def inventory(q):
        return ([row['tenant_id'] for row in q.scan('tenants') if row['status'] == 'active'],
                q.last_job_sequence())

    def candidates(q, tenant, now, after, through):
        tail = q.audit_tail()
        effective = max(now, tail['at_utc']) if tail else now
        return q.scoped(tenant).dispatch_page(effective, tuple(worker.handlers), after, through,
                                             _DISPATCH_PAGE_SIZE, consolidation_cutoff=now)

    async def wait_for_work():
        # No per-space polling. A finished lane can wake the dispatcher early.
        waiters = [asyncio.create_task(completed.wait())]
        if stop is not None:
            waiters.append(asyncio.create_task(stop.wait()))
        try:
            await asyncio.wait(waiters, timeout=1, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for waiter in waiters:
                waiter.cancel()
            await _drain_call(asyncio.gather(*waiters, return_exceptions=True))

    if once:
        tenants, _ = await worker._call(store.read, None, inventory)
        results = []
        for tenant in tenants:
            if stopping():
                break
            outcome = await worker.run_once(tenant, stopping=stopping)
            if outcome == 'lease_lost':
                raise RuntimeError('worker_recovery_required')
            if outcome != 'idle':
                results.append(outcome)
        return results

    # A space blocked by an unsettled effect stays a candidate on every pass,
    # and each claim of it is a writer transaction that scans its history
    # before refusing (#3168). Hold such a candidate back for a while instead.
    backoff = _ClaimBackoff()
    sweep = {'next': None}

    def released(tenant, space):
        # Offer the space at once: its held job can now be closed.
        backoff.claimed(tenant, space)
        completed.set()

    async def reconcile():
        # A failed sweep must not end the dispatcher's TaskGroup; the next
        # sweep retries. A lost deployment lease fail-stops in the worker.
        try:
            await worker.reconcile_own_effects(on_released=released)
        except Exception:
            logger.warning('Durable worker could not reconcile its own effects; it retries')

    def start_sweep(tasks):
        # Not single-flight: an entry still being reconciled is skipped by the
        # worker, so one stalled read never holds back the other entries.
        if stopping() or worker.storage is None:
            return
        now = datetime.fromisoformat(worker.clock())
        if sweep['next'] is not None and now < sweep['next'] and now >= sweep['next'] - timedelta(
                seconds=_OWN_EFFECT_SWEEP_SECONDS):
            return  # Not yet due (a clock that moved back makes it due).
        if not any(target not in worker._reconciling for target, _ in worker.effects.pending(worker.executing)):
            return
        sweep['next'] = now + timedelta(seconds=_OWN_EFFECT_SWEEP_SECONDS)
        tasks.create_task(reconcile())

    async with asyncio.TaskGroup() as tasks:
        while not stopping():
            start_sweep(tasks)
            completed.clear()
            tenants, through = await worker._call(store.read, None, inventory)
            pages = dict.fromkeys(tenants, 0)
            seen = set()
            while pages and not stopping():
                # Round-robin pages bounded by the pass's high-water mark.
                # An arriving backlog cannot extend one tenant's turn.
                for tenant, after in tuple(pages.items()):
                    if stopping():
                        break
                    rows = await worker._call(store.read, None,
                        lambda q: candidates(q, tenant, worker.clock(), after, through))
                    for _, job_id, space in rows:
                        if stopping():
                            break
                        seen.add((tenant, space))
                        if space in active or not backoff.due(tenant, space, job_id, worker.clock()):
                            continue
                        job = await worker.claim(tenant, candidate=(job_id, space), stopping=stopping)
                        if job is None:
                            if not stopping():
                                backoff.refused(tenant, space, job_id, worker.clock())
                            continue
                        backoff.claimed(tenant, space)
                        if stopping():
                            _log_job_hold(job, 'claim_abandoned')
                        else:
                            active.add(space)
                            tasks.create_task(lane(job))
                    if len(rows) == _DISPATCH_PAGE_SIZE:
                        pages[tenant] = rows[-1][0]
                    else:
                        del pages[tenant]
                    await asyncio.sleep(0)
            if not stopping():
                # Only a complete pass shows which candidates are gone.
                backoff.keep_only(seen)
                await wait_for_work()
    return []


async def run_worker(runtime, *, owner, stop=None, once=False, handlers=None, store_call=None):
    """Run one deployment-scoped worker; caller owns runtime startup/shutdown."""
    from .config import get_settings
    from .core.durable_queue import execute_consolidation, execute_compaction, execute_gc
    from .core.job_fence import CURRENT_WORKER_FENCE
    from .core.job_recovery import recover_worker_effects, startup_recovery
    jobs = JobRepository(runtime.authority, clock=lambda: runtime.clock())
    if handlers is None:
        async def consolidate(row):
            return await execute_consolidation(runtime, row)
        async def compact(row):
            return await execute_compaction(runtime, row)
        async def gc(row):
            return await execute_gc(runtime, row)
        handlers = {'consolidation': consolidate, 'compaction': compact, 'gc': gc}
    if not handlers:
        raise StoreError('input')
    # The storage SDK uses the default executor. A slow provider must not
    # queue deployment and job lease renewals behind its physical calls.
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix='worker-authority') as executor:
        async def offload_store(method, *args, **kwargs):
            context = copy_context()
            return await asyncio.get_running_loop().run_in_executor(
                executor, lambda: context.run(method, *args, **kwargs))

        call = store_call or offload_store
        from .core.stop_diagnostics import exception_diagnostic
        worker = JobWorker(jobs, handlers, owner=owner, clock=runtime.clock, store_call=call,
                           diagnose=exception_diagnostic, storage=runtime.storage)
        supervisor = WorkerSupervisor(jobs, owner=owner, clock=runtime.clock, store_call=call)
        results, counts, attempts = [], None, None
        # Closed when recovery ends; a failure or a stop before that closes it as stopped.
        with ExitStack() as reported:
            async def prepare():
                # #4310: read the audit trail once, under this worker's lease and before its quarantine ends.
                nonlocal counts, attempts
                _, holder, term, _, _ = CURRENT_WORKER_FENCE.get()
                counts = reported.enter_context(startup_recovery(get_settings(), owner=holder, term=term))
                attempts = await _drain_call(call(jobs.store.uncommitted_worker_attempts))

            async def recover():
                _, holder, term, clock, _ = CURRENT_WORKER_FENCE.get()
                await recover_worker_effects(jobs, runtime.storage, owner=holder, term=term, clock=clock,
                                             store_call=worker._call, attempts=attempts, counts=counts)
                reported.close()

            async def serve():
                results.extend(await _dispatch(worker, supervisor, stop, once=once))
            await supervisor.run(serve, recover, prepare)
        return results


class _NoHousekeeping:
    def __init__(self, *_args, **_kwargs):
        pass

    def start(self):
        pass

    async def stop(self):
        pass

    async def close(self):
        pass


async def start_worker_runtime():
    """Open the authority without taking the API's exclusive private stores."""
    from datetime import datetime, timezone
    from hivemind_authority.schema import open_configured
    from .config import get_settings
    from .core import auth_runtime, local_mode, reservation_guard
    from .core.locks import get_lock_manager
    from .core.storage import get_storage
    settings, storage = get_settings(), get_storage()
    if (auth_runtime.get_auth_runtime() is not None or reservation_guard.has_reservation_checker()
            or reservation_guard.has_direct_local_checker()):
        raise RuntimeError('worker_runtime_exists')
    store, runtime = open_configured(settings), None
    def clock():
        return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    async def check_reservation(space):
        await reservation_guard.assert_no_active_source_preparation(storage, space)
    async def check_provenance(space):
        await reservation_guard.assert_no_source_preparation_provenance(storage, space)
    reservation_guard.register_reservation_checker(check_reservation)
    reservation_guard.register_direct_local_checker(check_provenance)
    try:
        # open_configured has just verified the audit trail for this worker.
        local_mode.admit_store_mode(store, settings.hivemind_auth, worker=True)
        runtime = auth_runtime.AuthRuntime(settings, storage, get_lock_manager(), clock, authority=store)
        runtime._authority_private_root = None
        runtime._oidc_connections_file = None
        context = auth_runtime.make_authority_context(store, storage, image_digest=settings.authority_image_digest,
            storage_mode=settings.storage_backend, audit_prefix=settings.authority_audit_prefix,
            jobs_factory=_NoHousekeeping)
        auth_runtime._runtime = runtime
        await runtime.start(authority_context=context, worker=True)
        await _check_oauth_policy(runtime, store, clock)
        return runtime
    except BaseException:
        reservation_guard.clear_reservation_checker()
        reservation_guard.clear_direct_local_checker()
        auth_runtime._runtime = None
        if runtime is None:
            await asyncio.to_thread(store.close)
        else:
            try:
                await runtime.close()
            except BaseException:
                pass
        raise


async def run_entrypoint(*, stop=None):
    from uuid import uuid4
    from hivemind_inference.asgi_lifespan import run_finalizers
    from .core.auth_runtime import close_auth_runtime
    from .config import get_settings
    if get_settings().hivemind_auth == 'off':
        # The local-mode exception keeps its in-process queue; hold no worker
        # lease and open no authority or private stores in the idle service.
        await (asyncio.Event() if stop is None else stop).wait()
        return
    runtime = await start_worker_runtime()
    try:
        if runtime is None or getattr(runtime, 'authority', None) is None:
            raise RuntimeError('worker_authority_unavailable')
        await run_worker(runtime, owner='worker_' + uuid4().hex, stop=stop)
    finally:
        from .core import reservation_guard, storage as storage_module
        async def close_storage():
            storage = storage_module._storage
            if storage is None:
                return
            failure = await run_finalizers(storage.close_exact_io, storage.close_legacy_io)
            storage_module._storage = None
            if failure is not None:
                raise failure
        failure = await _drain_call(run_finalizers(
            close_auth_runtime, reservation_guard.clear_reservation_checker,
            reservation_guard.clear_direct_local_checker, close_storage))
        if failure is not None:
            raise failure


def main():
    import signal

    async def serve():
        from .core.job_fence import WORKER_REQUEST_TIMEOUT_SECONDS
        loop = asyncio.get_running_loop()
        task = asyncio.current_task()
        terminating = False
        stop, deadline = asyncio.Event(), None
        def terminate():
            nonlocal terminating, deadline
            terminating = True
            if stop.is_set():
                task.cancel()
            else:
                stop.set()
                deadline = loop.call_later(WORKER_REQUEST_TIMEOUT_SECONDS, task.cancel)
        previous = signal.signal(signal.SIGTERM, lambda *_: loop.call_soon_threadsafe(terminate))
        try:
            await run_entrypoint(stop=stop)
        except asyncio.CancelledError:
            if not terminating:
                raise
        finally:
            if deadline is not None:
                deadline.cancel()
            signal.signal(signal.SIGTERM, previous)

    asyncio.run(serve())


if __name__ == '__main__':
    main()
