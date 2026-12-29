"""Reconcile submitted worker effects: earlier terms at startup, its own while it runs (#3133)."""
import asyncio
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from hashlib import sha256
from uuid import UUID, uuid5

from hivemind_authority.audit import encode, valid_receipt_detail, memory_target_space, operator_settlement
from hivemind_authority.protocol import Audit, StoreError

logger = logging.getLogger(__name__)

# Mirrors the store's WORKER_EFFECT_TIMEOUT_SECONDS: the 35 s physical deadline
# of one worker request plus margin. The store re-checks it; this copy only
# avoids calls it would refuse.
OWN_EFFECT_QUARANTINE_SECONDS = 40

_FIELDS = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action', 'target_kind', 'target_id')


class OwnEffects:
    """This worker's attempted effects whose settlement it has not seen recorded.

    Process-local and advisory: the store decides every settlement. An entry
    is added immediately before its ``attempted`` row is appended and dropped
    once the producer records ``committed`` or ``refused``. An ``uncertain``
    outcome, a failed settlement or an interrupted frame keeps the entry for
    the in-process reconciliation. Effects may run on authority threads, so
    every access takes the lock.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._entries = {}  # settles_event_id -> dict(tenant, space, job_id, job_term, effect)
        self._delete_logged = set()

    def __len__(self):
        with self._lock:
            return len(self._entries)

    def note(self, target, *, tenant, space, job_id, job_term, effect):
        with self._lock:
            self._entries[target] = dict(tenant=tenant, space=space, job_id=job_id, job_term=job_term, effect=effect)

    def settled(self, target):
        with self._lock:
            self._entries.pop(target, None)
            self._delete_logged.discard(target)

    def pending(self, running_jobs=()):
        """Entries whose job is not executing in this process, oldest first."""
        with self._lock:
            return [(target, dict(entry)) for target, entry in self._entries.items()
                    if entry['job_id'] not in running_jobs]

    def first_delete_report(self, target):
        """Whether a kept DELETE is reported now; it is reported once per entry."""
        with self._lock:
            if target in self._delete_logged:
                return False
            self._delete_logged.add(target)
            return True


def note_own_attempt(audit, tenant, space, worker_fence):
    """Record a worker attempt in the live worker's ledger before it is appended."""
    from .job_fence import CURRENT_EFFECT_LEDGER
    ledger = CURRENT_EFFECT_LEDGER.get()
    if ledger is None or type(worker_fence) is not tuple or len(worker_fence) != 4:
        return
    try:
        detail = json.loads(audit.detail)
        ledger.note(detail['settles_event_id'], tenant=tenant, space=space, job_id=worker_fence[0],
                    job_term=worker_fence[1], effect=detail.get('effect', 'put'))
    except (ValueError, TypeError, KeyError, AttributeError):
        return  # The append validates the row itself; the ledger is only a hint.


def note_own_settlement(event):
    """Drop a ledger entry once its producer recorded a final outcome."""
    from .job_fence import CURRENT_EFFECT_LEDGER
    ledger = CURRENT_EFFECT_LEDGER.get()
    if ledger is None or event.outcome not in ('committed', 'refused'):
        return
    try:
        target = event.event_id if event.outcome == 'committed' else json.loads(event.detail)['settles_event_id']
    except (ValueError, TypeError, KeyError, AttributeError):
        return
    ledger.settled(target)


async def _reconcile_attempt(jobs, storage, attempt, *, owner, term, clock, call, own):
    """Settle one worker attempt by exact evidence; return its state afterwards.

    ``settled``: a committed or refused row already settles it (or an operator
    settlement did); ``committed`` or ``refused``: this call recorded that
    outcome. ``kept``: a DELETE, never settled from object evidence.
    ``waiting`` (own attempts only): its job may still have a request in flight.
    Startup (``own=False``) accepts only attempts of an earlier worker term; the
    live worker (``own=True``) only its own, of this term.
    """
    detail = json.loads(attempt['detail'])
    if not valid_receipt_detail(detail):
        raise ValueError
    target = detail['settles_event_id']
    if (attempt['event_id'] != str(uuid5(UUID(target), 'attempted'))
            or (detail['worker_term'] != term or detail['worker_id'] != owner if own else detail['worker_term'] >= term)
            or detail['object_key'] != attempt['target_id']
            or detail['space_id'] != memory_target_space(attempt['target_id'])
            or type(detail['content_sha256']) is not str or type(detail['content_bytes']) is not int
            or detail['content_bytes'] > 1024 * 1024):
        raise ValueError
    committed, takeover, refused, uncertain = await call(
        jobs.store.read, None, lambda q: tuple(q.audit_event(event_id) for event_id in (
            target, str(uuid5(UUID(target), 'takeover')), str(uuid5(UUID(target), 'refused')),
            str(uuid5(UUID(target), 'uncertain')))))
    async def operator_settled():
        return await call(jobs.store.read, None, lambda q: operator_settlement(q.store._db, attempt, target))
    if await operator_settled():
        return 'settled'
    expected = {k: v for k, v in detail.items() if k != 'settles_event_id'}
    for row, outcome, body in ((committed, 'committed', expected),
                               (takeover, 'refused', detail | {'reason': 'takeover'}),
                               (uncertain, 'uncertain', detail)):
        if row is not None and (row['outcome'] != outcome or json.loads(row['detail']) != body
                                or any(row[k] != attempt[k] for k in _FIELDS)):
            raise ValueError
    if committed is not None or takeover is not None:
        return 'settled'
    if refused is not None and uncertain is None:
        if (refused['outcome'] != 'refused' or any(refused[k] != attempt[k] for k in _FIELDS)
                or json.loads(refused['detail']) != detail):
            raise ValueError
        return 'settled'
    # Absence or presence after a conditional DELETE cannot prove who
    # caused it. Keep the attempt unsettled for operator recovery.
    if detail.get('effect', 'put') == 'delete':
        return 'kept'
    if own:
        # The store refuses this settlement while a request of the job could
        # still land; do not read storage or write before that point.
        job = await call(jobs.store.read, None, lambda q: q.worker_job(detail['job_id']))
        if (job is None or job['state'] != 'running' or job['lease_owner'] != owner
                or job['lease_term'] != detail['job_term']):
            raise StoreError('job_lease_lost')
        ready = (datetime.fromisoformat(job['lease_until'])
                 + timedelta(seconds=OWN_EFFECT_QUARANTINE_SECONDS))
        if datetime.fromisoformat(clock()) < ready:
            return 'waiting'
    try:
        observed = await storage.read_exact_bytes(attempt['target_id'], max_bytes=1024 * 1024)
    except Exception:
        logger.warning('Worker recovery cannot read storage evidence: space=%s, job=%s, event=%s',
                       detail['space_id'], detail['job_id'], target)
        raise
    exact = (detail.get('effect', 'put') == 'put' and type(observed) is bytes
             and len(observed) == detail['content_bytes']
             and sha256(observed).hexdigest() == detail['content_sha256'])
    result_id = target if exact else str(uuid5(UUID(target), 'takeover'))
    body = expected if exact else detail | {'reason': 'takeover'}
    result = Audit(result_id, clock(), *(attempt[k] for k in _FIELDS),
                   'committed' if exact else 'refused', encode(body).decode())
    try:
        await call(jobs.store.append_takeover_audit, result, owner=owner, term=term)
    except StoreError:
        if not await operator_settled():
            raise
        return 'settled'
    return result.outcome


def _report_delete(detail_space, job_id, target):
    logger.warning('Worker DELETE needs operator settlement: space=%s, job=%s, event=%s', detail_space, job_id, target)


RECOVERY_MARKER = 'worker-recovery.json'


@contextmanager
def startup_recovery(settings, *, owner, term):
    """Report startup recovery from the first read of the trail until jobs can be dispatched (#4310).

    Yields the counts to fill. The worker serves no endpoint and shares only the
    store and the operational volume with Core, so a marker there lets Core's
    /health show the recovery. It is display only: nothing decides from it, and
    recovery runs without it when the volume cannot be written.
    """
    from .operational import operational_directory
    # Warning level: the worker process configures no logging, so an info line would not be printed.
    logger.warning('Worker startup recovery started: term=%s', term)
    started, counts = time.monotonic(), dict.fromkeys(('settled', 'committed', 'refused', 'kept'), 0)
    path, complete = None, False
    try:
        path = operational_directory(settings) / RECOVERY_MARKER
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as stream:
            json.dump([owner, term], stream)
    except Exception as error:
        logger.warning('Worker startup recovery is not shown in /health (%s)', type(error).__name__)
    try:
        yield counts
        complete = True
    finally:
        if path is not None:
            try:
                path.unlink(missing_ok=True)
            except OSError as error:
                logger.warning('Worker startup recovery marker not removed (%s)', type(error).__name__)
        logger.warning('Worker startup recovery %s: term=%s examined=%s committed=%s refused=%s '
                       'already_settled=%s operator_needed=%s seconds=%.1f', 'finished' if complete else 'stopped',
                       term, sum(counts.values()), counts['committed'], counts['refused'], counts['settled'],
                       counts['kept'], time.monotonic() - started)


def announced_worker(settings):
    """The (worker_id, term) that announced a recovery, or ``None``.

    A stopped worker can leave its marker behind: the caller matches it with
    the live worker lease.
    """
    from .operational import operational_directory
    try:
        fd = os.open(operational_directory(settings) / RECOVERY_MARKER, os.O_RDONLY | os.O_NOFOLLOW)
        with os.fdopen(fd, 'rb') as stream:
            owner, term = json.loads(stream.read(1024))
        return owner, term
    except Exception:
        return None


async def recover_worker_effects(jobs, storage, *, owner, term, clock, store_call=None, attempts=None, counts=None):
    """Resolve each old worker attempt that no committed row settles, by exact evidence or refusal.

    Committed history is not examined (owner decision, #4310), so the work does
    not grow with it. A commit that contradicts its attempt is refused when a
    job of its space is claimed. The authority transaction rechecks the current
    deployment lease, quarantine, original attempt and all audit fields
    immediately before writing the result. ``attempts`` is the list when the
    caller already read it under this worker's lease: the store then refuses any
    append of an earlier term, so none can be missing. ``counts`` receives the
    number per state.
    """
    call = store_call or asyncio.to_thread
    await call(jobs.check_worker, owner, term, clock())
    if attempts is None:
        attempts = await call(jobs.store.uncommitted_worker_attempts)
    for attempt in attempts:
        try:
            detail = json.loads(attempt['detail'])
            if 'job_id' not in detail:
                continue
            state = await _reconcile_attempt(jobs, storage, attempt, owner=owner, term=term, clock=clock,
                                             call=call, own=False)
            if counts is not None:
                counts[state] += 1
            if state == 'kept':
                _report_delete(detail['space_id'], detail['job_id'], detail['settles_event_id'])
        except (ValueError, KeyError, TypeError, AttributeError):
            raise StoreError('audit') from None


async def reconcile_own_effect(jobs, storage, ledger, target, entry, *, owner, term, clock, store_call=None):
    """Settle one of this live worker's own unsettled effects without a restart (#3133).

    Same rules as startup: the exact postimage of a PUT is recorded
    ``committed``, a missing or different object ``refused``; a DELETE stays
    unsettled and is reported once. Reads are by primary key. An entry that
    cannot be read or settled yet stays for a later sweep. Returns the entry's
    (tenant, space) once its effect is settled, by this call or already, else
    ``None``. Only ``lease_lost`` propagates.
    """
    call = store_call or asyncio.to_thread
    try:
        attempt = await call(jobs.store.read, None,
                             lambda q: q.audit_event(str(uuid5(UUID(target), 'attempted'))))
        if attempt is None:
            ledger.settled(target)  # The attempt was never recorded: nothing to settle.
            return None
        owned = json.loads(attempt['detail'])
        if (owned.get('worker_id'), owned.get('worker_term')) != (owner, term):
            # An attempt of the same effect by an earlier producer (a
            # reused event id): not this worker's to settle.
            ledger.settled(target)
            return None
        state = await _reconcile_attempt(jobs, storage, attempt, owner=owner, term=term, clock=clock,
                                         call=call, own=True)
    except StoreError as error:
        if str(error) == 'lease_lost':
            raise
        if str(error) == 'job_lease_lost':
            # The job is no longer this worker's to close: leave the
            # attempt to startup or operator reconciliation, said once.
            ledger.settled(target)
            logger.warning('Worker effect left for startup reconciliation: space=%s job=%s event=%s',
                           entry['space'], entry['job_id'], target)
            return None
        logger.warning('Worker effect reconciliation deferred: space=%s job=%s event=%s error=%s',
                       entry['space'], entry['job_id'], target,
                       str(error) if str(error).replace('_', '').isalpha() else 'other')
        return None
    except (ValueError, KeyError, TypeError, AttributeError):
        logger.warning('Worker effect reconciliation deferred: space=%s job=%s event=%s error=audit',
                       entry['space'], entry['job_id'], target)
        return None
    except Exception as error:
        logger.warning('Worker effect reconciliation deferred: space=%s job=%s event=%s error=unexpected '
                       'exception=%s', entry['space'], entry['job_id'], target, type(error).__name__)
        return None
    if state in ('settled', 'committed', 'refused'):
        ledger.settled(target)
        if state != 'settled':
            logger.warning('Worker effect reconciled without restart: space=%s job=%s event=%s effect=%s '
                           'outcome=%s', entry['space'], entry['job_id'], target, entry['effect'], state)
        return entry['tenant'], entry['space']
    if state == 'kept' and ledger.first_delete_report(target):
        _report_delete(entry['space'], entry['job_id'], target)
    return None
