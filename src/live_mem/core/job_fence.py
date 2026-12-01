"""Worker-owned job lease propagated to detached effect tasks."""
import asyncio
from contextvars import ContextVar
from contextlib import contextmanager
from threading import Timer

from hivemind_authority.protocol import StoreError

WORKER_REQUEST_TIMEOUT_SECONDS = 35

CURRENT_JOB_FENCE = ContextVar('hivemind_job_fence', default=None)
CURRENT_JOB_STOP = ContextVar('hivemind_job_stop', default=lambda: False)


def stop_at_boundary():
    """Observe graceful shutdown before starting the next native unit/effect."""
    if CURRENT_JOB_STOP.get()():
        raise asyncio.CancelledError

CURRENT_WORKER_FENCE = ContextVar('hivemind_worker_fence', default=None)
CURRENT_EFFECT_ATTEMPT = ContextVar('hivemind_effect_attempt', default=None)
# The live worker's record of its own effects that are not known settled (#3133).
CURRENT_EFFECT_LEDGER = ContextVar('hivemind_effect_ledger', default=None)


async def await_owned_effect(task):
    """Keep a worker lane occupied until its shielded write has settled."""
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        if CURRENT_JOB_FENCE.get() is not None:
            from .exact_io import _finish_local
            await _finish_local((task,))
        raise


def append_fenced(append, store, event, clock, fence):
    """Keep the unfenced audit call contract for ordinary API effects."""
    if fence is None:
        return append(store, event, clock)
    return append(store, event, clock, fence=fence)


def check_worker_before_effect(key, content, operation):
    """Fail-stop if a worker has lost its deployment lease before submission."""
    fence = CURRENT_WORKER_FENCE.get()
    if fence is None:
        return
    jobs, owner, term, clock, fail_stop = fence
    try:
        job = CURRENT_JOB_FENCE.get()
        attempt = CURRENT_EFFECT_ATTEMPT.get()
        if job is None or attempt is None:
            raise RuntimeError('worker_untracked_effect')
        jobs.check_worker_effect(owner, term, job[0], job[1], attempt, key, content, operation, clock())
    except Exception as error:
        # A job can expire while the deployment worker still owns its lease.
        # Refuse that physical effect without killing the other space lanes.
        if isinstance(error, StoreError) and str(error) == 'job_lease_lost':
            raise
        fail_stop()
        raise RuntimeError('worker fail-stop returned') from None


def current_effect_fence():
    job = CURRENT_JOB_FENCE.get()
    worker = CURRENT_WORKER_FENCE.get()
    if job is None:
        if worker is not None:
            raise RuntimeError('worker effect lacks job fence')
        return None
    if worker is None:
        return job
    return (*job, worker[1], worker[2])


def bind_worker_details(details):
    """Persist the owner of a worker effect for precise takeover recovery."""
    fence = current_effect_fence()
    if fence is None or len(fence) == 2:
        return details
    return details | dict(job_id=fence[0], job_term=fence[1], worker_id=fence[2], worker_term=fence[3])


def reject_untracked_worker_effect():
    if CURRENT_WORKER_FENCE.get() is not None:
        raise RuntimeError('worker_untracked_effect')


@contextmanager
def effect_attempt(event_id):
    token = CURRENT_EFFECT_ATTEMPT.set(event_id)
    try:
        yield
    finally:
        CURRENT_EFFECT_ATTEMPT.reset(token)


def run_worker_effect(call, key, content, operation):
    """Apply a hard process deadline to the one SDK effect attempt."""
    fence = CURRENT_WORKER_FENCE.get()
    if fence is None:
        return call()
    deadline = Timer(WORKER_REQUEST_TIMEOUT_SECONDS, fence[4])
    deadline.daemon = True
    deadline.start()
    try:
        check_worker_before_effect(key, content, operation)
        return call()
    finally:
        deadline.cancel()
