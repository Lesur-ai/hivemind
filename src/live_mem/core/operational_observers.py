"""OP3: LONG counts and consolidation-lane observations in the operational store.

Two background producers write the OP1 `observations` table so readers never
ask Graph or the queue per viewer. Core pulls through the existing Core->Graph
client (identical on S3 and SQLite); Graph never writes Core state. A producer
only publishes what its source owner confirmed: a Graph read, or the live
queue. Nothing here resumes, replays or authorizes anything, and a publication
failure can never fail the business operation that triggered it.

Contract and cadence: docs/OPERATIONAL_STORE.md, PLAN-1489.
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import time
from dataclasses import dataclass, replace
from datetime import datetime, timezone

from hivemind_storage.operational import Freshness, Observation, SourceBinding
from hivemind_storage.sqlite import ConditionFailed, StoreError

from . import consolidation_queue, graph_bridge
from .core_catalog import SPACE_ID, get_core_catalog
from .graph_bridge import LongReading
from .operational import get_operational_runtime

logger = logging.getLogger('live_mem.observers')

LONG_SOURCE, LONG_METRIC = 'graph.long', 'long'
JOB_SOURCE, JOB_METRIC, JOB_EPOCH = 'core.jobs', 'lane', 'lane.v1'

# Cadence. Work is proportional to spaces, never to viewers; the values are
# measured in tests/test_operational_observers.py and are not a service level.
LONG_REFRESH_SECONDS = 1800      # safety net for Graph-direct changes Core cannot see
LONG_RETRY_SECONDS = 300         # a failed reading is retried sooner than a good one
LONG_MAX_AGE_SECONDS = 7200      # reader horizon: older readings are shown stale
LONG_BATCH = 25                  # spaces per Graph session (one session per batch)
JOB_HEARTBEAT_SECONDS = 10800    # idle lanes are re-confirmed this often
JOB_MAX_AGE_SECONDS = 86400      # OP1 ceiling; lane changes are event-driven
SWEEP_PAGE_SECONDS = 2.0         # one catalog page (<=100 spaces) per step
BACKOFF_SECONDS = 5.0
MAX_DIRTY = 10000

# `long` packs `documents << 4 | state`; `documents` is only meaningful for 1.
KNOWN, NOT_CONNECTED, INVALID_RESPONSE, TIMEOUT, ERROR, UNREACHABLE, UNCONFIRMED, UNOBSERVABLE = range(1, 9)
_STATES = {
    KNOWN: ('known', None), NOT_CONNECTED: ('not_connected', None),
    INVALID_RESPONSE: ('unknown', 'invalid_response'), TIMEOUT: ('unavailable', 'timeout'),
    ERROR: ('unavailable', 'error'), UNREACHABLE: ('unavailable', 'unreachable'),
    UNCONFIRMED: ('unknown', 'memory_unconfirmed'), UNOBSERVABLE: ('unavailable', 'unobservable'),
}
_CODES = {pair: code for code, pair in _STATES.items()}
_UNRESOLVED_EPOCH = hashlib.sha256(b'graph.long.v1|unresolved').hexdigest()


def pack_long(reading: LongReading) -> int:
    code = _CODES[(reading.state, reading.reason)]
    return (reading.documents << 4 | code) if code == KNOWN else code


def pack_lane(running: bool, queued: int) -> int:
    return queued << 1 | int(running)


@dataclass(frozen=True)
class LongView:
    state: str                 # known | not_connected | unknown | unavailable
    reason: str | None
    documents: int | None      # only for `known`; never inferred as zero
    freshness: str             # fresh | stale | unknown (never observed)
    observed_at: datetime | None


@dataclass(frozen=True)
class LaneView:
    running: bool | None
    queued: int | None
    freshness: str
    observed_at: datetime | None


def _age(row, now, limit):
    stale = row.freshness is not Freshness.FRESH or (now - row.observed_at).total_seconds() > limit
    return 'stale' if stale else 'fresh'


def decode_long(row, now) -> LongView:
    if row is None or row.value is None:
        return LongView('unknown', 'not_observed', None, 'unknown', None)
    code, documents = row.value & 15, row.value >> 4
    if code not in _STATES or (code != KNOWN and documents):
        return LongView('unknown', 'invalid_response', None, 'unknown', row.observed_at)
    state, reason = _STATES[code]
    return LongView(state, reason, documents if code == KNOWN else None,
                    _age(row, now, LONG_MAX_AGE_SECONDS), row.observed_at)


def decode_lane(row, now) -> LaneView:
    if row is None or row.value is None:
        return LaneView(None, None, 'unknown', None)
    return LaneView(bool(row.value & 1), row.value >> 1, _age(row, now, JOB_MAX_AGE_SECONDS), row.observed_at)


_owner = None


def get_operational_observers():
    return _owner


async def observed(space_id: str, *, now: datetime | None = None, observers=None) -> tuple[LongView, LaneView]:
    """Both observations of a space from one OP1 read: no Graph, queue or LIST I/O.

    The caller (OP6) still checks current rights and local visibility. A
    restarted process reads retained values as `stale` until it reconfirms them,
    and so does a space whose confirmed outcome this process has noticed but not
    yet republished: the old value is never presented as newly current.
    """
    now = now or datetime.now(timezone.utc)
    rows = await get_operational_runtime().begin('observations', space_id, now=now,
                                                 max_age_seconds=JOB_MAX_AGE_SECONDS).wait()
    by_source = {(row.binding.source, row.metric): row for row in rows}
    long = decode_long(by_source.get((LONG_SOURCE, LONG_METRIC)), now)
    lane = decode_lane(by_source.get((JOB_SOURCE, JOB_METRIC)), now)
    owner = observers or _owner
    if owner is not None:
        if long.freshness == 'fresh' and owner.long.pending(space_id):
            long = replace(long, freshness='stale')
        if lane.freshness == 'fresh' and owner.jobs.pending(space_id):
            lane = replace(lane, freshness='stale')
    return long, lane


class _Publisher:
    """Writes one source-bound row, fenced by the current catalog incarnation."""

    def __init__(self, runtime):
        self.runtime = runtime
        self._sequence = {}

    async def _db(self, method, *args, **kwargs):
        return await self.runtime.begin(method, *args, **kwargs).wait()

    async def _next_sequence(self, space, source, metric):
        last = self._sequence.get((space, source))
        if last is None:
            # Resume after a restart: strictly greater than the retained row.
            rows = await self._db('observations', space, now=datetime.now(timezone.utc), max_age_seconds=1)
            last = max((row.sequence for row in rows
                        if row.binding.source == source and row.metric == metric), default=0)
        return last + 1

    async def publish(self, space, source, metric, *, incarnation, epoch, source_revision, value, observed_at,
                      current=lambda: True):
        """Publish one fresh volatile value; False when the reading is not current.

        Not current means the space was deleted/recreated/restored (another
        incarnation), a newer notice superseded the reading (`current()` is the
        in-process generation fence) or it stayed unstable across one retry.
        `current()` is evaluated immediately before each store submission, with
        no await between the two, so a notice that lands during the database
        awaits can never be followed by a write of the superseded reading. A
        catalog revision change retired the binding with its rows, so it is
        rebound from the record read here and the in-memory reading republished.
        """
        for _ in range(2):
            record = await self._db('catalog', space)
            if record is None or record.incarnation != incarnation or not current():
                return False
            binding = SourceBinding(space, record.incarnation, record.revision, source, epoch)
            try:
                stored = await self._db('source_epoch', space, source)
                if stored != epoch:
                    if not current():
                        return False
                    await self._db('bind_source', binding, expected_epoch=stored)
                    self._sequence.pop((space, source), None)
                sequence = await self._next_sequence(space, source, metric)
                if not current():
                    return False
                await self._db('put_observation', Observation(binding, metric, source_revision, sequence,
                                                              observed_at, value, Freshness.FRESH, True))
            except ConditionFailed:
                self._sequence.pop((space, source), None)  # raced a catalog or epoch change: read again
                continue
            self._sequence[(space, source)] = sequence
            return True
        return False


class _Worker:
    """One task, a coalesced FIFO of due spaces and a catalog sweep."""

    def __init__(self, runtime):
        self.runtime = runtime
        self.publisher = _Publisher(runtime)
        self.dirty: dict[str, float] = {}   # space -> monotonic due time
        # In-process generation per space. An immediate notice supersedes any read
        # or publication that started earlier, so a late reply never overwrites
        # newer truth. Sweeps and delayed nudges do not bump it.
        self.generation: dict[str, int] = {}
        # Confirmed outcomes noticed but not yet republished: readers must not
        # present the stored value as fresh (a routine age refresh is not one).
        self._noticed: set[str] = set()
        self._wake = asyncio.Event()
        self._task = None
        self._cursor = ''
        self._next_sweep = 0.0

    def notify(self, space, delay=0.0):
        """Synchronous and I/O-free: callers are business code that must not wait."""
        if type(space) is not str or not SPACE_ID.fullmatch(space):
            return
        if delay <= 0:
            self.generation[space] = self.generation.get(space, 0) + 1
            self._noticed.add(space)
        if space not in self.dirty and len(self.dirty) >= MAX_DIRTY:
            return  # the sweep still repairs it
        due = time.monotonic() + delay
        self.dirty[space] = min(self.dirty.get(space, due), due)
        self._wake.set()

    def pending(self, space):
        return space in self._noticed

    def _published(self, space, generation):
        """A publication that began after the latest immediate notice settles it."""
        if self.generation.get(space, 0) == generation:
            self._noticed.discard(space)

    def _due(self, limit):
        now = time.monotonic()
        return [space for space, due in self.dirty.items() if due <= now][:limit]

    def _sleep_for(self):
        horizon = min([self._next_sweep, *self.dirty.values()])
        return max(0.01, horizon - time.monotonic())

    def start(self):
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name=type(self).__name__)

    async def _run(self):
        while True:
            self._wake.clear()
            try:
                wait = await self._step()
            except asyncio.CancelledError:
                raise
            except Exception:
                # Store degraded/closed/busy or a programming fault: never into
                # business code. Work lost here is rediscovered by the sweep.
                logger.warning('%s: cycle failed; retrying', type(self).__name__)
                wait = BACKOFF_SECONDS
            if wait:
                try:
                    await asyncio.wait_for(self._wake.wait(), wait)
                except TimeoutError:
                    pass

    async def close(self):
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _sweep_records(self):
        records = await self.publisher._db('catalog_page', after=self._cursor, limit=100)
        self._cursor = records[-1].space_id if len(records) == 100 else ''
        self._next_sweep = time.monotonic() + SWEEP_PAGE_SECONDS
        return records


class LongObserver(_Worker):
    """`graph.long`: confirmed Graph document counts, bounded and coalesced."""

    def __init__(self, runtime, bridge=None):
        super().__init__(runtime)
        self._bridge = bridge

    def _due_row(self, rows, now):
        row = next((r for r in rows if r.binding.source == LONG_SOURCE and r.metric == LONG_METRIC), None)
        if row is None or row.freshness is not Freshness.FRESH:
            return True
        age = (now - row.observed_at).total_seconds()
        healthy = row.value is not None and row.value & 15 in (KNOWN, NOT_CONNECTED, UNOBSERVABLE)
        return age >= (LONG_REFRESH_SECONDS if healthy else LONG_RETRY_SECONDS)

    async def _step(self):
        # The sweep goes first when due (at most one page per SWEEP_PAGE_SECONDS),
        # so sustained notices on hot spaces can never starve reconciliation.
        if time.monotonic() >= self._next_sweep:
            now = datetime.now(timezone.utc)
            for record in await self._sweep_records():
                rows = await self.publisher._db('observations', record.space_id, now=now,
                                                max_age_seconds=LONG_REFRESH_SECONDS)
                if self._due_row(rows, now):
                    self.dirty.setdefault(record.space_id, time.monotonic())
        ready = self._due(LONG_BATCH)
        if ready:
            for space in ready:
                self.dirty.pop(space)
            await self._observe(ready)
            return 0
        return self._sleep_for()

    async def _observe(self, spaces):
        captured = {}
        for space in spaces:  # fences first, before any remote I/O
            record = await self.publisher._db('catalog', space)
            if record is not None:
                captured[space] = (record.incarnation, self.generation.get(space, 0))
            else:
                self._noticed.discard(space)  # no catalog record: nothing to present
        if not captured:
            return
        if len(self.generation) > MAX_DIRTY:
            # Bounded memory: a dropped fence only makes an in-flight read look
            # superseded (it is retried), never accepted.
            keep = set(self.dirty) | set(captured)
            self.generation = {s: g for s, g in self.generation.items() if s in keep}
            self._noticed &= keep
        bridge = self._bridge or graph_bridge.get_graph_bridge()
        at = datetime.now(timezone.utc)  # read start, not publication time
        try:
            readings = await bridge.observe_long(list(captured))
        except Exception:
            readings = {}
        for space, (incarnation, generation) in captured.items():
            # One fence, in the publisher, evaluated right before each store submission: a
            # superseded reading is dropped there (its notice already queued a newer read).
            reading = readings.get(space) or LongReading('unavailable', 'error')
            try:
                epoch = (reading.binding or await self.publisher._db('source_epoch', space, LONG_SOURCE)
                         or _UNRESOLVED_EPOCH)
                value = pack_long(reading)
                if await self.publisher.publish(
                        space, LONG_SOURCE, LONG_METRIC, incarnation=incarnation, epoch=epoch,
                        source_revision=hashlib.sha256(f'{epoch}|{value}'.encode()).hexdigest(),
                        value=value, observed_at=at,
                        current=lambda s=space, g=generation: self.generation.get(s, 0) == g):
                    self._published(space, generation)
            except Exception:
                logger.warning('long observer: publication failed; retrying')
                self.dirty.setdefault(space, time.monotonic() + BACKOFF_SECONDS)


class JobObserver(_Worker):
    """`core.jobs`: the live lane (running, queued) and nothing else.

    No outcome, result, requester or agent is stored, so the row is safe for
    every reader. The queue is process-local: after a restart every retained
    row is volatile-stale until this process republishes its own truth.
    """

    async def _step(self):
        if time.monotonic() >= self._next_sweep:  # first when due: notices cannot starve it
            now = datetime.now(timezone.utc)
            for record in await self._sweep_records():
                rows = await self.publisher._db('observations', record.space_id, now=now,
                                                max_age_seconds=JOB_HEARTBEAT_SECONDS)
                row = next((r for r in rows if r.binding.source == JOB_SOURCE and r.metric == JOB_METRIC), None)
                value = await self._sweep_lane(record.space_id)
                if row is None or row.freshness is not Freshness.FRESH or row.value != value:
                    self.dirty.setdefault(record.space_id, time.monotonic())
        ready = self._due(100)
        for space in ready:
            self.dirty.pop(space)
            await self._publish(space)
        if ready:
            return 0
        return self._sleep_for()

    async def _sweep_lane(self, space):
        """The same read tells the catalog what the worker process did to a space."""
        queue = consolidation_queue.peek_consolidation_queue()
        if queue is None:
            return pack_lane(False, 0)
        running, queued, activity = await queue.lane_activity(space)
        catalog = get_core_catalog()
        if activity is not None and catalog is not None:
            catalog.observe_jobs(space, activity.mark)
        return pack_lane(running, queued)

    async def _lane(self, space):
        queue = consolidation_queue.peek_consolidation_queue()
        running, queued = await queue.lane_snapshot(space) if queue is not None else (False, 0)
        return pack_lane(running, queued)

    async def _publish(self, space):
        generation = self.generation.get(space, 0)
        record = await self.publisher._db('catalog', space)
        if record is None:
            self._noticed.discard(space)
            return
        at = datetime.now(timezone.utc)
        value = await self._lane(space)
        try:
            if await self.publisher.publish(
                    space, JOB_SOURCE, JOB_METRIC, incarnation=record.incarnation, epoch=JOB_EPOCH,
                    source_revision=self.runtime.status.process_epoch, value=value, observed_at=at,
                    current=lambda: self.generation.get(space, 0) == generation):
                self._published(space, generation)
        except Exception:
            logger.warning('job observer: publication failed; retrying')
            self.dirty.setdefault(space, time.monotonic() + BACKOFF_SECONDS)


class OperationalObservers:
    """Process owner: registers the notices, runs both producers, stops them."""

    def __init__(self, runtime, bridge=None):
        self.long = LongObserver(runtime, bridge)
        self.jobs = JobObserver(runtime)

    def _catalog_published(self, space):
        # OP1 retired this space's rows with the record revision: republish.
        self.long.notify(space)
        self.jobs.notify(space)

    async def start(self):
        global _owner
        _owner = self
        graph_bridge.set_long_listener(self.long.notify)
        consolidation_queue.set_lane_listener(self.jobs.notify)
        catalog = get_core_catalog()
        if catalog is not None:
            catalog.listeners.append(self._catalog_published)
        self.long.start()
        self.jobs.start()

    async def close(self):
        global _owner
        if _owner is self:
            _owner = None
        graph_bridge.set_long_listener(None)
        consolidation_queue.set_lane_listener(None)
        catalog = get_core_catalog()
        if catalog is not None and self._catalog_published in catalog.listeners:
            catalog.listeners.remove(self._catalog_published)
        await asyncio.gather(self.long.close(), self.jobs.close())
