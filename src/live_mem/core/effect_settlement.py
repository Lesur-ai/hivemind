"""Settle a verified MID/SHORT effect when the authority store is briefly busy (#3163).

The producer of an effect appends its settling audit row (``committed``,
``uncertain`` or ``refused``) once it knows what its request did. When that
append meets a busy store (SQLite busy timeout, PostgreSQL lock timeout or a
lost connection, all mapped to ``StoreError('conflict')``) and nothing was
written, the same producer makes the same append again for a bounded time.
This is not a release rule (#1826): it records the outcome the producer's own
frame already proved, under the producer fence the store re-checks on every
try. Everything else keeps the previous outcome, ``control_recovery_required``.
"""
import asyncio
import json
import logging
import re
import threading
import time
from uuid import UUID, uuid5

from hivemind_authority.loader import offload_read
from hivemind_authority.protocol import StoreError

from .control_errors import ControlError
from .job_recovery import note_own_settlement

logger = logging.getLogger(__name__)

# Wall-clock budget after which no new try starts, counted from the first
# try. It covers the observed busy periods (a 6.5 s writer lock in the #3134
# replay, a ~7 s gap on prod1) with room for a second one.
#
# What this helper enforces: no try starts after the budget and no readback
# starts more than _READBACK_ADMISSION_SECONDS after it is queued; the
# authority executor is shared and its queue is unbounded, so work still
# queued at its bound is abandoned and never runs late.
#
# What it inherits from the store: a started call returns when the store call
# returns. The store bounds its lock waits (SQLite busy timeout 5 s;
# PostgreSQL lock_timeout 5 s per lock, connect_timeout 5 s for a write
# connection, pool wait 5 s for a read) but not a stalled command or COMMIT,
# nor SQLite's blocking shared file lock during exclusive maintenance; that is
# true of every authority call, not only of this one. A started call is
# always waited for, never abandoned, because it may still commit.
#
# So the settlement's length is 15 s plus at most one started try and one
# readback, each as long as the store lets it run. When those calls end
# within their store timeouts (5 s on SQLite; on PostgreSQL 10 s for a write,
# connect plus lock, and 5 s of pool wait for the readback) it ends within
# about 32 s, under WORKER_REQUEST_TIMEOUT_SECONDS (35 s) and the 45 s stop
# allowance of the shipped Compose worker. A store call stalled beyond them extends it as it
# would extend any other authority call of the worker.
SETTLEMENT_RETRY_SECONDS = 15
_READBACK_ADMISSION_SECONDS = 2
# A failed SQLite try has already waited its busy timeout; these pauses only
# keep immediate failures (a refused connection, an in-memory double) from
# spinning.
_FIRST_PAUSE_SECONDS = 0.25
_MAX_PAUSE_SECONDS = 2.0
_CODE = re.compile(r'[a-z_]{1,40}')


def _code(error):
    """A store error code is a closed identifier; anything else is not logged as such."""
    text = str(error)
    return text if _CODE.fullmatch(text) else 'other'


class _NotStarted(Exception):
    """The call never began: it was abandoned in the queue and wrote nothing."""


def _consume(future):
    if not future.cancelled():
        future.exception()


async def _admitted(store, admit_by, call, *args, on_start=None, on_return=None):
    """Run one authority call off the loop only if it starts before ``admit_by``.

    The decision to start (in the executor thread) and the decision to
    abandon (on the loop, at the bound or on cancellation) take one lock, so a
    call either runs entirely or not at all. A started call stays owned until
    it returns, even if the caller is cancelled: it may still commit, and
    returning first would let a later step, or the store's close, race it.
    """
    gate, state = threading.Lock(), {'started': False, 'abandoned': False}

    def guarded():
        with gate:
            if state['abandoned'] or time.monotonic() >= admit_by:
                state['abandoned'] = True
                raise _NotStarted
            state['started'] = True
            if on_start is not None:
                on_start()
        result = call(*args)
        if on_return is not None:
            on_return()
        return result

    def abandon():
        with gate:
            if not state['started']:
                state['abandoned'] = True
            return state['abandoned']

    future = asyncio.ensure_future(offload_read(store, guarded))
    try:
        return await asyncio.wait_for(asyncio.shield(future), max(admit_by - time.monotonic(), 0))
    except TimeoutError:
        if future.done():
            return future.result()  # The call itself raised TimeoutError: its own outcome.
        if abandon():
            future.add_done_callback(_consume)
            raise _NotStarted from None
    except asyncio.CancelledError:
        if abandon():
            future.add_done_callback(_consume)
            raise
        from .exact_io import _finish_local
        await _finish_local((future,))
        raise
    # Started before its bound: wait for its own outcome.
    try:
        return await asyncio.shield(future)
    except asyncio.CancelledError:
        from .exact_io import _finish_local
        await _finish_local((future,))
        raise


def _context(event, space, effect):
    from .job_fence import current_effect_fence
    fence = current_effect_fence()
    try:
        original = json.loads(event.detail).get('settles_event_id', event.event_id)
        attempt = str(uuid5(UUID(original), 'attempted'))
    except (ValueError, TypeError, AttributeError):
        attempt = '-'
    return ('worker' if fence is not None else 'core', fence[0] if fence is not None else '-',
            space, attempt, effect, event.outcome)


def report_interrupted(event, error, *, space, effect):
    """Name why an attempted effect ends ``uncertain`` or ``refused`` (#3133).

    One line per interrupted frame, before its settlement is appended:
    ids, the outcome it will record and the exception class, never the
    object key, the bytes, an exception message or a credential. An
    ``uncertain`` outcome keeps its space blocked until it is reconciled, so
    it is a warning; a refusal settles the attempt and is informational.
    """
    level = logging.WARNING if event.outcome == 'uncertain' else logging.INFO
    # _code keeps only a closed identifier ([a-z_], no path or digit), else 'other'.
    logger.log(level, 'Memory effect interrupted: producer=%s job=%s space=%s attempt=%s effect=%s outcome=%s '
               'error=%s exception=%s', *_context(event, space, effect), _code(error), type(error).__name__)


def report_attempt_failed(event, error, *, space, effect):
    """Name a refused ``attempted`` append whose commit is not known (#3133).

    The effect is not submitted. If the row did commit, its space stays
    blocked until the attempt is reconciled; this line says why.
    """
    logger.warning('Memory effect attempt not recorded: producer=%s job=%s space=%s attempt=%s effect=%s '
                   'outcome=%s error=%s exception=%s', *_context(event, space, effect), _code(error),
                   type(error).__name__)


async def settle_effect(store, append, event, matches, *, space, effect, on_refusal=None):
    """Append ``event`` once, retrying only a busy store that wrote nothing.

    ``append(event)`` makes one fenced append and stamps its own time.
    ``matches(row)`` says whether an existing row with ``event.event_id`` is
    exactly this settlement (a lost acknowledgement). ``on_refusal(code)`` runs
    on the caller's loop for a store refusal that is not retried.
    """
    context = _context(event, space, effect)
    deadline = time.monotonic() + SETTLEMENT_RETRY_SECONDS
    pause, started, landed, code, kind = _FIRST_PAUSE_SECONDS, [], [], None, None

    def finish(level, verdict, final_code, error_kind):
        # Content-free by construction: ids and closed codes only, never the
        # object key, the bytes, an exception message or a credential.
        logger.log(level, 'Memory effect settlement %s: producer=%s job=%s space=%s attempt=%s effect=%s '
                   'outcome=%s error=%s exception=%s tries=%d', verdict, *context, final_code, error_kind, len(started))

    def fail(final_code, error_kind):
        finish(logging.WARNING, 'failed', final_code, error_kind)
        raise ControlError('control_recovery_required') from None

    while True:
        try:
            # Only a try that started counts; one abandoned in the queue wrote nothing.
            await _admitted(store, deadline, append, event, on_start=lambda: started.append(True),
                            on_return=lambda: landed.append(True))
        except asyncio.CancelledError:
            # A started try was waited for: if it returned, the store recorded
            # the settlement and only the caller was cancelled.
            if not landed:
                finish(logging.WARNING, 'failed', 'cancelled', 'CancelledError')
            else:
                if len(started) > 1:
                    finish(logging.INFO, 'retried', code, kind)
                note_own_settlement(event)
            raise
        except _NotStarted:
            fail('not_started', '-')  # Queued past the budget: abandoned, nothing written.
        except StoreError as error:
            code, kind = _code(error), type(error).__name__
        except Exception as error:
            fail('unexpected', type(error).__name__)
        else:
            if len(started) > 1:
                finish(logging.INFO, 'retried', code, kind)
            note_own_settlement(event)
            return
        if code != 'conflict':
            # The fence is gone (lease_lost), the row is refused (constraint,
            # including an operator settlement already recorded) or the input
            # or audit chain is wrong: another try would not make it valid.
            if on_refusal is not None:
                on_refusal(code)
            fail(code, kind)
        try:
            row = await _admitted(store, time.monotonic() + _READBACK_ADMISSION_SECONDS,
                                  store.read, None, lambda q: q.audit_event(event.event_id))
        except asyncio.CancelledError:
            finish(logging.WARNING, 'failed', 'cancelled', 'CancelledError')
            raise
        except _NotStarted:
            fail('readback_not_started', '-')
        except StoreError as error:
            if str(error) != 'conflict':
                fail('readback_' + _code(error), type(error).__name__)
            row = None  # The readback met the same busy store: nothing is known to be written.
        except Exception as error:
            fail('readback_unexpected', type(error).__name__)
        if row is not None:
            # A commit whose acknowledgement was lost is this exact row; any
            # other row under this id is foreign evidence and is never retried.
            try:
                same = matches(row)
            except Exception as error:
                fail('readback_unexpected', type(error).__name__)
            if same:
                if len(started) > 1:
                    finish(logging.INFO, 'retried', code, kind)
                note_own_settlement(event)
                return
            fail('evidence_mismatch', kind)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            fail(code, kind)
        try:
            await asyncio.sleep(min(pause, remaining))
        except asyncio.CancelledError:
            finish(logging.WARNING, 'failed', 'cancelled', 'CancelledError')
            raise
        pause = min(pause * 2, _MAX_PAUSE_SECONDS)
        if time.monotonic() >= deadline:
            fail(code, kind)
