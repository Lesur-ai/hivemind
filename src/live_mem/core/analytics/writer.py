# -*- coding: utf-8 -*-
"""The single in-process analytics writer (contract §6.3, §6.7, OP4 #1490).

Request paths only call :meth:`AnalyticsWriter.emit` / ``observe_http`` and
``usage.count_read`` (#2171): a bounded, non-raising, in-memory append
(*submitted*) or counter increment. About once per second
the writer task commits the whole buffer as one atomic take in the operational
``pending`` table (*durably accepted*): generations are resolved first and every
record is finalized, so nothing is re-bound later. Segment groups are formed at
the historical cadence and each closed group is exported under deterministic
keys, read back and only then acknowledged and pruned (*exported*). A durably
accepted record survives a crash: the next process exports it unchanged.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import secrets
from collections import Counter, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from hivemind_storage.operational import MAX_BATCH, CommitUnknown
from hivemind_storage.sqlite import ConditionFailed, StoreError

from . import records as rec
from . import spool as sp
from .coverage import LiveWriter
from .records import (
    COLLECTED_DOMAINS,
    INSTANCE_SCOPE,
    LATENCY_EDGES_MS,
    SPACE_ID_RE,
    iso,
    next_midnight,
    parse_time,
    truncate_ms,
    utc_now,
)
from .store import MAX_SEGMENT_RECORDS, SEGMENT_CONTENT_TYPE

logger = logging.getLogger("live_mem.analytics")

FLUSH_AGE_SECONDS = 300
FLUSH_COUNT = 500
HEARTBEAT_SECONDS = 900
BUFFER_CAP = 20000
SHUTDOWN_FLUSH_SECONDS = 5.0
POLL_SECONDS = 1.0
# An idle writer still commits its interval, so a crash loses at most this much
# proven coverage (never records: those are committed within one poll).
LIVENESS_SECONDS = 60
HEALTH_INTERVAL_SECONDS = 3600
HEALTH_PROBE_TIMEOUT_SECONDS = 20.0
RETRY_BASE_SECONDS = 1
RETRY_MAX_SECONDS = 60
MAX_DROP_SCOPES = 10000
# Spool rows stay under OP1's 64 KiB payload; one take is one transaction and
# one group is acknowledged and pruned in one transaction.
ROW_BYTES = 60 * 1024
MAX_TAKE_ROWS = MAX_BATCH
MAX_GROUP_ROWS = MAX_BATCH
# Unexported spool bound: beyond it takes wait (backpressure) and the buffer
# cap turns new observations into counted drops, never an unbounded spool.
MAX_SPOOL_ROWS = 200_000
MAX_SPOOL_BYTES = 256 * 1024 * 1024
EXPORT_GROUPS_PER_CYCLE = 16
SCAN_PAGES_PER_CYCLE = 50


_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_MS = timedelta(milliseconds=1)
USAGE_BLOCK_MS = rec.USAGE_BLOCK_MINUTES * 60_000
USAGE_MAX_BLOCKS = 4000
USAGE_RECENT = 8


def _ms(value: datetime) -> int:
    return (value - _EPOCH) // _MS


def _at(ms: int) -> datetime:
    return _EPOCH + ms * _MS


_COUNTERS = {rec.USAGE_SAMPLE: rec.USAGE_COUNTERS, rec.READS_SAMPLE: rec.READ_TIERS}


class UsageMeter:
    """Per-minute counters of each space: work usage (#2170) and memory reads (#2171).

    One cumulative sample per (space, lifecycle epoch, block of five minutes,
    sample code), emitted again with the same ``as_of`` and therefore the same
    id: storage and indexes keep the latest. ``as_of`` is the block start, or
    the start of this writer if later, so a restarted writer never replaces the
    samples of the previous one. The samples of one space never share an
    ``as_of``, nor with the other space samples of this writer (merged by
    ``as_of``).

    Work usage is emitted on every change. A memory read only increments its
    row in memory (:meth:`count_read`): its block is emitted by :meth:`flush`,
    which the writer calls before every take freezes its interval and the read
    surface before it snapshots the buffer, so no committed or live interval
    covers a read that is not in it, and a busy space adds one sample per take
    instead of one per read.
    """

    def __init__(self, writer):
        self._writer = writer
        self._blocks: dict = {}
        self._others: dict = {}
        self._dirty: set = set()
        # space -> ``as_of`` of its samples forgotten in the current block: a
        # block counted again after eviction gets a new sample, summed with the
        # one already emitted, never the same id with fewer counts.
        self._retired: dict = {}
        self._block = -1
        self._last = -1
        self._seen = -1

    def add(self, space: str, counts, *, sample: str = rec.USAGE_SAMPLE, defer: bool = False) -> None:
        writer = self._writer
        if not SPACE_ID_RE.fullmatch(space):
            return
        # The observation sets the block and minute: the wall clock, kept
        # non-decreasing here, never the emission floor moved on in _emit.
        self._seen = now = max(self._seen, _ms(truncate_ms(writer._clock())))
        block = now - now % USAGE_BLOCK_MS
        if block > self._block:
            # Older blocks are never counted again: their ``as_of`` are free.
            self._block = block
            self._retired.clear()
        binding = writer.registry.binding(space)
        # A sample bound before the generation was known is stamped, when
        # flushed, with the generation resolved in the same lifecycle epoch:
        # the block keeps counting when only the generation becomes known.
        key = (space, binding[0], block, sample)
        entry = self._blocks.get(key)
        if entry is not None and entry[1][1] not in (None, binding[1]):
            entry = None  # another generation in the same epoch: never mix
        if entry is None:
            # A replaced block first emits the counts it still holds.
            for old in [k for k in self._blocks if k[0] == space and k[3] == sample]:
                self._forget(old)
            while len(self._blocks) >= USAGE_MAX_BLOCKS:
                self._forget(next(iter(self._blocks)))
            as_of = max(block, _ms(writer.started_at))
            held = {e[0] for k, e in self._blocks.items() if k[0] == space}
            held |= self._retired.get(space, set())
            while as_of in self._others.get(space, ()) or as_of in held:
                as_of += 1
            entry = (as_of, binding, {})
        elif entry[1][1] is None and binding[1] is not None:
            entry = (entry[0], binding, entry[2])
        self._blocks[key] = entry
        row = entry[2].setdefault((now - block) // 60_000, [0] * len(_COUNTERS[sample]))
        for index, value in enumerate(counts):
            row[index] += value
        if defer:
            self._dirty.add(key)
        else:
            self._emit(key)

    def count_read(self, space: str, tier: int) -> None:
        """One successful agent read of a tier (request path): memory only, never raises."""

        writer = self._writer
        try:
            if writer._stopped:
                # After the final take: never in an interval of this writer.
                writer._drop(space if SPACE_ID_RE.fullmatch(space) else INSTANCE_SCOPE, writer._now())
                return
            counts = [0] * len(rec.READ_TIERS)
            counts[tier] = 1
            self.add(space, counts, sample=rec.READS_SAMPLE, defer=True)
        except Exception:
            # A read that could not be counted makes its window unknown.
            try:
                writer._drop(space if type(space) is str and SPACE_ID_RE.fullmatch(space)
                             else INSTANCE_SCOPE, writer._now())
            except Exception:
                pass

    @property
    def pending(self) -> bool:
        return bool(self._dirty)

    def unbound(self) -> dict:
        """Spaces with counts not yet emitted and no known generation: lifecycle epoch."""

        return {key[0]: key[1] for key in self._dirty
                if key in self._blocks and self._blocks[key][1][1] is None}

    def flush(self) -> None:
        """Emit every block holding counts not yet emitted; never raises, never awaits."""

        for key in list(self._dirty):
            self._dirty.discard(key)
            if key not in self._blocks:
                continue
            try:
                self._emit(key)
            except Exception:
                try:
                    self._writer._drop(key[0], self._writer._now())
                except Exception:
                    pass

    def _forget(self, key) -> None:
        if key in self._dirty:
            self._dirty.discard(key)
            try:
                self._emit(key)
            except Exception:
                try:
                    self._writer._drop(key[0], self._writer._now())
                except Exception:
                    pass
        as_of = self._blocks.pop(key)[0]
        if as_of >= self._block:
            self._retired.setdefault(key[0], set()).add(as_of)

    def _emit(self, key) -> None:
        writer = self._writer
        self._dirty.discard(key)
        space, _epoch, block, sample = key
        as_of, binding, rows = self._blocks[key]
        if binding[1] is None:
            # The generation became known since the count, in the same epoch.
            current = writer.registry.binding(space)
            if current[0] == binding[0] and current[1] is not None:
                binding = current
                self._blocks[key] = (as_of, binding, rows)
        if _ms(writer._now()) <= self._last:
            # Re-emissions of one cumulative sample share its id and the later
            # ``recorded_at`` wins: two in one millisecond would keep the first,
            # so the writer clock (non-decreasing) moves one millisecond on.
            # Only the emission order moves; the counts stay in their minute.
            writer._floor = _at(self._last + 1)
        gauges = {"block_at": _at(block)}
        for minute, values in sorted(rows.items()):
            for name, value in zip(_COUNTERS[sample], values):
                if value:
                    gauges[f"{name}_{minute}"] = value
        submitted = writer.emit(rec.snapshot, binding=binding, as_of=_at(as_of), space=space,
                                sample=sample, gauges=gauges)
        self._last = _ms(writer._floor)  # the emitted record's millisecond
        if not submitted and writer._stopped and sample == rec.READS_SAMPLE:
            # A stopped writer refuses without counting: deferred reads must not vanish.
            writer._drop(space, writer._now())

    def place(self, fields: dict) -> dict:
        """Move another space sample off an ``as_of`` held by a meter sample."""

        space, as_of = fields.get("space"), fields.get("as_of")
        if type(space) is not str or fields.get("sample") in _COUNTERS:
            return fields
        if type(as_of) is str:
            as_of = parse_time(as_of)
        if type(as_of) is not datetime:
            return fields
        ms = _ms(truncate_ms(as_of))
        held = {entry[0] for key, entry in self._blocks.items() if key[0] == space}
        moved = ms
        while moved in held:
            moved += 1
        recent = self._others.get(space)
        if recent is None:
            if len(self._others) >= USAGE_MAX_BLOCKS:
                del self._others[next(iter(self._others))]
            recent = self._others[space] = deque(maxlen=USAGE_RECENT)
        recent.append(moved)
        return fields if moved == ms else {**fields, "as_of": _at(moved)}


class ServiceAccumulator:
    """HTTP deltas since the last committed take, in process memory only.

    Each interval starts from zero, so a process restart can never produce a
    negative difference: counters are never subtracted across processes.
    """

    def __init__(self):
        self._paths: dict[str, dict] = {}

    def observe(self, bucket: str, status: int, elapsed_ms: float) -> None:
        bucket = sp.fold_bucket(self._paths, bucket)
        stats = self._paths.get(bucket)
        if stats is None:
            stats = self._paths[bucket] = {
                "requests": 0,
                "errors_4xx": 0,
                "errors_5xx": 0,
                "latency_ms_sum": 0.0,
                "latency_hist": [0] * (len(LATENCY_EDGES_MS) + 1),
            }
        elapsed = max(0.0, float(elapsed_ms))
        stats["requests"] += 1
        if 400 <= status < 500:
            stats["errors_4xx"] += 1
        elif status >= 500:
            stats["errors_5xx"] += 1
        stats["latency_ms_sum"] += elapsed
        index = len(LATENCY_EDGES_MS)
        for position, edge in enumerate(LATENCY_EDGES_MS):
            if elapsed <= edge:
                index = position
                break
        stats["latency_hist"][index] += 1

    def drain(self) -> dict:
        paths, self._paths = self._paths, {}
        return paths

    def restore(self, paths: dict) -> None:
        """Give back the deltas of a take that was not committed."""

        for bucket, stats in paths.items():
            sp.add_stats(self._paths, bucket, stats)


@dataclass
class _Take:
    """One planned transaction and the writer state it produces once committed."""

    events: tuple
    rows: list
    taken: int
    consumed: dict
    service: dict
    end: datetime
    now: datetime
    next_chunk: int
    seq: int
    open_rows: list
    open_raw: list
    open_records: int
    open_first: datetime | None
    seals: list
    accepted: int
    dropped: int
    operation: object = None


def _page_scopes(events) -> list:
    counted = []
    for event in events:
        try:
            row = sp.decode_row(event)
        except Exception:
            continue  # reported by the exporter, which never acknowledges it
        counted.append(((event.incarnation, event.source_revision), sp.scopes([row])))
    return counted


def _build_group(events, max_records: int) -> list:
    return sp.build_segment([sp.decode_row(e) for e in events], max_records=max_records)


async def _default_s3_probe(storage):
    from ..service_health import service_health_snapshot

    return service_health_snapshot()["services"].get("s3", {"status": "warning"})


async def _default_inference_probe():
    from ..service_health import service_health_snapshot

    return service_health_snapshot()["services"].get("llmaas", {"status": "warning"})


class AnalyticsWriter:
    def __init__(self, storage, registry, *, spool, clock=utc_now, writer_id: str | None = None,
                 health_probes: dict | None = None, retention_days: int = 62,
                 collects=COLLECTED_DOMAINS):
        from .long_activity import LongActivity
        self.long_activity = LongActivity(self)
        self._storage = storage
        self._spool = spool
        self._registry = registry
        self.registry = registry
        self._clock = clock
        self.writer_id = writer_id or secrets.token_hex(16)
        self._floor = truncate_ms(clock())
        self.started_at = self._now()
        self._buffer: deque = deque()
        self._drops: dict[tuple[str, str], int] = {}
        self._service = ServiceAccumulator()
        self.usage = UsageMeter(self)
        self._interval_from = self.started_at
        self._last_commit = self.started_at
        self._last_seal = self.started_at
        self._chunk = 0
        # The open segment group: committed rows not yet sealed into a segment.
        self._seq = 0
        self._open: list[dict] = []
        self._open_raw: list = []
        self._open_records = 0
        self._open_first: datetime | None = None
        self._durable_end = self.started_at
        self._exported_end = self.started_at
        self._in_doubt: _Take | None = None
        self._recovered = False
        self._scan_after: str | None = None
        self._spool_rows = 0
        self._spool_bytes = 0
        # (writer, seq label) -> unexported records per space scope.
        self._groups: dict[tuple[str, str], Counter] = {}
        self._failures = 0
        self._retry_at: datetime | None = None
        self.intake_error = ""
        self.export_error = ""
        # Groups that can never be exported as stored: kept, never pruned.
        self._invalid: set[tuple[str, str]] = set()
        self.submitted = self.accepted = self.exported = self.dropped = 0
        self._last_health: datetime | None = None
        self.retention_days = retention_days
        self._maintained_day = None
        self._maintenance: asyncio.Task | None = None
        self.last_maintenance = None
        self._sampling: asyncio.Task | None = None
        self._last_sampling = None
        from .snapshots import SpaceSampler
        self._space_sampler = SpaceSampler(self)
        self.last_maintenance_at: datetime | None = None
        # The derived read index (#697), fed when a segment group is sealed.
        self.index = None
        # Shared catalog-backed space inventory (OP5) of the samplers.
        self.inventory = None
        self.collects = frozenset(collects)
        self._active_day = self.started_at.date()
        self._stopped = False
        self._lock = asyncio.Lock()
        self._health_probes = health_probes or {
            "s3": lambda: _default_s3_probe(storage),
            "llmaas": _default_inference_probe,
        }
        self.emit(rec.lifecycle, event="writer_started", at=self.started_at, collects=self.collects)

    # ── request-path API: never raises, never awaits ──────────────────
    def _now(self) -> datetime:
        """Non-decreasing wall clock, so records stay inside their interval.

        Truncated to the stored millisecond precision, so in-memory interval
        bounds equal the persisted ones and coverage has no sub-ms seams.
        """

        now = truncate_ms(self._clock())
        if now < self._floor:
            now = self._floor
        self._floor = now
        return now

    def _drop(self, scope: str, at: datetime) -> None:
        key = (at.date().isoformat(), scope)
        if key not in self._drops and len(self._drops) >= MAX_DROP_SCOPES:
            key = (key[0], INSTANCE_SCOPE)
        self._drops[key] = self._drops.get(key, 0) + 1
        self.dropped += 1

    def emit(self, builder, /, *, binding=None, **fields) -> bool:
        """Validate and submit one record; a failure is counted, never raised.

        ``True`` means *submitted*, not yet durable: the record is committed by
        the writer task within about one poll interval.
        """

        try:
            if self._stopped:
                return False
            now = self._now()
            space = fields.get("space")
            scope = space if type(space) is str and SPACE_ID_RE.fullmatch(space) else INSTANCE_SCOPE
        except Exception:
            return False
        try:
            if len(self._buffer) >= BUFFER_CAP:
                self._drop(scope, now)
                return False
            if builder is rec.snapshot:
                fields = self.usage.place(fields)
            record = builder(**fields)
            record["recorded_at"] = iso(now)
            if "space" in record:
                # Bind now, from memory: the generation is that of the
                # incarnation current at append time, never a later one.
                record["_bind"] = binding if binding is not None else self.registry.binding(record["space"])
            self._buffer.append(record)
            self.submitted += 1
            return True
        except Exception:
            # An invalid record is a lost observation: it opens a visible gap.
            try:
                self._drop(scope, now)
            except Exception:
                pass
            return False

    def observe_http(self, bucket: str, status: int, elapsed_ms: float) -> None:
        try:
            if not self._stopped:
                self._service.observe(bucket, int(status), elapsed_ms)
        except Exception:
            pass

    # ── state read by coverage ────────────────────────────────────────
    @property
    def pending_records(self) -> int:
        """Submitted or durably accepted records not yet exported."""

        return len(self._buffer) + sum(sum(c.values()) for c in self._groups.values())

    def buffered(self) -> list:
        """Raw records not yet sealed into the read index (read overlay, #697)."""

        return list(self._open_raw) + list(self._buffer)

    def pending_by_space(self) -> Counter:
        """Not yet exported records per space scope (no I/O)."""

        counts = Counter(
            r["space"] if "space" in r else INSTANCE_SCOPE for r in list(self._buffer)
        )
        for scopes in list(self._groups.values()):
            counts.update(scopes)
        return counts

    def live_state(self) -> LiveWriter:
        return LiveWriter(self.writer_id, self.started_at, self._durable_end, self.pending_records)

    def intake_status(self) -> dict:
        """Outcome counters and the persisted backlog; fixed codes only."""

        if self._in_doubt is not None:
            state = "unknown"
        elif self.intake_error:
            state = self.intake_error
        elif not self._recovered:
            state = "recovering"
        else:
            state = "ok"
        return {
            "state": state,
            "export_error": self.export_error or None,
            "submitted": self.submitted,
            "accepted": self.accepted,
            "exported": self.exported,
            "dropped": self.dropped,
            "unknown": self._in_doubt.accepted if self._in_doubt is not None else 0,
            "buffered": len(self._buffer),
            "invalid_groups": len(self._invalid),
            "spool_rows": self._spool_rows,
            "spool_bytes": self._spool_bytes,
            "durable_end": iso(self._durable_end),
            "exported_end": iso(self._exported_end),
        }

    # ── writer task: intake ───────────────────────────────────────────
    def _seal_due(self, now: datetime, records: int, first: datetime | None,
                  last_seal: datetime | None = None) -> bool:
        if now - (last_seal or self._last_seal) >= timedelta(seconds=HEARTBEAT_SECONDS):
            return True
        if records >= FLUSH_COUNT:
            return True
        return first is not None and now - first >= timedelta(seconds=FLUSH_AGE_SECONDS)

    def _take_due(self, now: datetime) -> bool:
        if self._buffer or self._drops:
            return True
        if now >= next_midnight(self._interval_from):
            return True
        if now - self._last_commit >= timedelta(seconds=LIVENESS_SECONDS):
            return True
        return self._seal_due(now, self._open_records, self._open_first)

    async def _resolve(self) -> dict:
        """Resolve unknown generations before anything is taken.

        Every await happens before the buffer is read, so a cancelled writer
        task can never lose taken records or advance coverage past them.
        """

        # space -> (generation, lifecycle epoch observed before resolving it).
        # A resolution whose epoch moved while awaiting is redone, so stamping
        # (synchronous, at planning) only uses resolutions of the current epoch.
        gens: dict[str, tuple[str | None, int]] = {}
        while True:
            missing = self._missing(gens)
            if not missing:
                return gens
            for space in sorted(missing):
                epoch = self.registry.lifecycle_epoch(space)
                try:
                    gens[space] = (await self._registry.for_write(space), epoch)
                except Exception:
                    gens[space] = (None, epoch)

    def _missing(self, gens: dict) -> set:
        """Spaces of buffered records or deferred reads (#2171) still to resolve."""

        unknown = {r["space"] for r in self._buffer if "space" in r and r["_bind"][1] is None}
        unknown.update(self.usage.unbound())
        return {space for space in unknown
                if gens.get(space, (None, None))[1] != self.registry.lifecycle_epoch(space)}

    def _unbound_counts(self, gens: dict) -> None:
        """Count a drop for each meter sample this take cannot bind (#2171).

        A failed generation lookup (metadata unreadable) leaves the sample
        without a generation, never served: its counts are lost, so its space's
        window becomes unknown rather than short. Synchronous, before the plan
        freezes the drops.
        """

        for record in self._buffer:
            if (record.get("sample") in _COUNTERS and "space" in record
                    and record["_bind"][1] is None and self._stamp(record, gens) is None):
                self._drop(record["space"], self._now())

    def _stamp(self, record: dict, gens: dict) -> str | None:
        """Generation of a buffered record, decided by its append-time binding.

        A generation known at append time is kept even if the space changed
        since (the record then stays hidden with its old incarnation). Without
        one, the generation resolved now is used only if no lifecycle event
        happened since the append; otherwise ``None`` (never served).
        """

        if "space" not in record:
            return None
        epoch, known = record["_bind"]
        if known is not None:
            return known
        gen, resolved_epoch = gens.get(record["space"], (None, None))
        if not epoch == resolved_epoch == self.registry.lifecycle_epoch(record["space"]):
            return None
        return gen

    def _pack(self, writer, seq, chunk, start, end, records, drops, service) -> list[dict]:
        """Rows of one chunk, each under ``ROW_BYTES`` (records first)."""

        head = {"v": 1, "kind": sp.KIND, "writer": writer, "seq": seq, "chunk": chunk,
                "part": MAX_TAKE_ROWS, "parts": MAX_TAKE_ROWS, "from": iso(start), "to": iso(end)}
        base = len(sp.encode(dict(head, records=[], dropped_by_space={}, service=None)).encode()) + 32
        items = [("r", r, len(sp.encode(r).encode()) + 1) for r in records]
        items += [("d", (k, n), len(sp.encode({k: n}).encode())) for k, n in sorted(drops.items())]
        if service is not None:
            items.append(("s", service, len(sp.encode(service).encode())))
        parts, size = [[]], base
        for item in items:
            if parts[-1] and size + item[2] > ROW_BYTES:
                parts.append([])
                size = base
            parts[-1].append(item)
            size += item[2]
        rows = []
        for position, part in enumerate(parts):
            rows.append(dict(
                head, part=position, parts=len(parts),
                records=[v for kind, v, _ in part if kind == "r"],
                dropped_by_space=dict(v for kind, v, _ in part if kind == "d"),
                service=next((v for kind, v, _ in part if kind == "s"), None),
            ))
        return rows

    def _plan(self, now: datetime, gens: dict, *, force: bool) -> _Take | None:
        """Freeze the buffer into rows without awaiting.

        The interval ``[interval_from, end)`` is split per UTC day; the drops
        and HTTP deltas observed before ``end`` ride in the same transaction,
        so a committed interval never hides a lost observation. Only the HTTP
        deltas move into the take (given back unless it commits) and the clock
        floor advances; the buffer and drops are released by :meth:`_apply`.
        """

        taken = list(self._buffer)
        drops = dict(self._drops)
        start, end = self._interval_from, now
        if taken:
            last = parse_time(taken[-1]["recorded_at"])
            if last >= end:
                end = last + timedelta(milliseconds=1)
        self._floor = max(self._floor, end)
        bounds, cursor = [], start
        while True:
            boundary = next_midnight(cursor)
            if boundary >= end:
                bounds.append((cursor, end))
                break
            bounds.append((cursor, boundary))
            cursor = boundary
        days = [s.date().isoformat() for s, _ in bounds]
        raw = [[] for _ in bounds]
        for record in taken:
            at = parse_time(record["recorded_at"])
            raw[next((i for i, (s, e) in enumerate(bounds) if s <= at < e), len(bounds) - 1)].append(record)
        extra: Counter = Counter()
        final = [[] for _ in bounds]
        for index, group in enumerate(raw):
            kept = []
            for record in group:
                stored = rec.finalize(record, writer=self.writer_id, gen=self._stamp(record, gens))
                if len(sp.encode(stored).encode()) > ROW_BYTES // 2:
                    # Can never fit a spool row: a counted, visible loss.
                    extra[(days[index], record.get("space", INSTANCE_SCOPE))] += 1
                    continue
                kept.append(record)
                final[index].append(stored)
            raw[index] = kept
        consumed = {k: n for k, n in drops.items() if k[0] in days}
        service = None
        paths = self._service.drain()
        if paths:
            try:
                rec.service_interval(start=start, end=end, paths=paths)
                service = {"from": iso(start), "to": iso(end), "paths": paths}
            except Exception:
                extra[(days[-1], INSTANCE_SCOPE)] += 1
        while True:
            take = self._simulate(now, bounds, final, raw, consumed, extra, service, force=force)
            if len(take.events) <= MAX_TAKE_ROWS:
                break
            # Too large for one transaction: the newest records become drops.
            index = max(i for i, group in enumerate(final) if group) if any(final) else None
            if index is None:
                break
            cut = max(1, len(final[index]) // 10)
            for record in final[index][-cut:]:
                extra[(days[index], record.get("space", INSTANCE_SCOPE))] += 1
            final[index], raw[index] = final[index][:-cut], raw[index][:-cut]
        if len(take.events) > MAX_TAKE_ROWS:
            self._service.restore(paths)
            self.intake_error = "take_too_large"
            return None
        size = sum(len(e.payload) for e in take.events)
        if self._spool_rows + len(take.events) > MAX_SPOOL_ROWS or self._spool_bytes + size > MAX_SPOOL_BYTES:
            self._service.restore(paths)
            self.intake_error = "spool_full"
            return None
        take.taken, take.consumed, take.service = len(taken), consumed, paths
        take.dropped = sum(extra.values())
        return take

    def _simulate(self, now, bounds, final, raw, consumed, extra, service, *, force) -> _Take:
        drops: dict[str, dict] = {}
        for (day, scope), n in list(consumed.items()) + list(extra.items()):
            drops.setdefault(day, {})
            drops[day][scope] = drops[day].get(scope, 0) + n
        seq, chunk = self._seq, self._chunk
        open_rows, open_raw = list(self._open), list(self._open_raw)
        records, first, last_seal = self._open_records, self._open_first, self._last_seal
        seals, rows = [], []

        def seal():
            nonlocal seq, open_rows, open_raw, records, first, last_seal
            seals.append((seq, open_rows))
            seq += sp.group_parts(records, any(r["service"] for r in open_rows), MAX_SEGMENT_RECORDS)
            open_rows, open_raw, records, first, last_seal = [], [], 0, None, now

        for index, ((s, e), done) in enumerate(zip(bounds, final)):
            day = s.date().isoformat()
            packed = self._pack(self.writer_id, seq, chunk, s, e, done, drops.get(day, {}),
                                service if index == len(bounds) - 1 else None)
            if open_rows and (parse_time(open_rows[0]["from"]).date() != s.date()
                              or len(open_rows) + len(packed) > MAX_GROUP_ROWS):
                seal()
                for row in packed:
                    row["seq"] = seq
            rows.extend(packed)
            open_rows = open_rows + packed
            open_raw = open_raw + raw[index]
            if done and first is None:
                first = parse_time(done[0]["recorded_at"])
            records += len(done)
            chunk += 1
            if index < len(bounds) - 1:
                seal()
        if force or len(bounds) > 1 or self._seal_due(now, records, first, last_seal):
            seal()
        return _Take(
            events=tuple(sp.row_event(r) for r in rows), rows=rows, taken=0, consumed={}, service={},
            end=bounds[-1][1], now=now, next_chunk=chunk, seq=seq, open_rows=open_rows,
            open_raw=open_raw, open_records=records, open_first=first, seals=seals,
            accepted=sum(len(r["records"]) for r in rows), dropped=0,
        )

    def _count(self, take: _Take) -> None:
        for event, row in zip(take.events, take.rows):
            # A recovery scan that has not reached this row yet counts it.
            if self._scan_after is None or event.event_id <= self._scan_after:
                key = (event.incarnation, event.source_revision)
                self._groups.setdefault(key, Counter()).update(sp.scopes([row]))
        self._spool_rows += len(take.events)
        self._spool_bytes += sum(len(e.payload) for e in take.events)

    def _apply(self, take: _Take) -> None:
        """The take is committed: release it from memory, seal its groups."""

        for _ in range(take.taken):
            self._buffer.popleft()
        for key, count in take.consumed.items():
            left = self._drops.get(key, 0) - count
            if left > 0:
                self._drops[key] = left
            else:
                self._drops.pop(key, None)
        self._interval_from = take.end
        self._last_commit = take.now
        self._chunk = take.next_chunk
        self._count(take)
        for seq, rows in take.seals:
            self._sealed(seq, rows, take.now)
        self._seq = take.seq
        self._open, self._open_raw = take.open_rows, take.open_raw
        self._open_records, self._open_first = take.open_records, take.open_first
        self.accepted += take.accepted
        self.dropped += take.dropped
        self.intake_error = ""

    def _sealed(self, seq: int, rows: list, now: datetime) -> None:
        self._durable_end = parse_time(rows[-1]["to"])
        self._last_seal = now
        if self.index is None:
            return
        try:
            built = sp.build_segment(rows, max_records=MAX_SEGMENT_RECORDS)
        except Exception as exc:
            logger.warning("analytics: index ingestion failed (%s)", type(exc).__name__)
            return
        self._ingest(built)

    def _rollback(self, take: _Take, code: str) -> None:
        """Nothing was committed: the buffer and drops stay; ids are not reused."""

        self._service.restore(take.service)
        self._chunk = take.next_chunk
        self.intake_error = code

    async def _settle(self) -> bool:
        """Answer an uncertain take by its owned outcome or an exact replay."""

        take = self._in_doubt
        if take is None:
            return True
        try:
            if take.operation is None:
                take.operation = self._spool.start("append_pending_batch", take.events)
            await take.operation.wait()
        except asyncio.CancelledError:
            raise
        except CommitUnknown:
            take.operation = None
            return False
        except ConditionFailed:
            # Another body owns these ids: ours never committed.
            take.operation = None
            self._in_doubt = None
            self._rollback(take, "intake_conflict")
            return True
        except StoreError as exc:
            take.operation = None
            self.intake_error = str(exc) or "intake_unavailable"
            return False
        except Exception:
            take.operation = None
            return False
        self._in_doubt = None
        self._apply(take)
        return True

    async def _take(self, *, force: bool) -> None:
        while True:
            gens = await self._resolve()
            # No await from here to the plan: every read counted before the
            # interval end is in the buffer the take freezes (#2171). Reads
            # counted while resolving, on a space still unresolved, resolve first.
            self.usage.flush()
            if not self._missing(gens):
                break
        self._unbound_counts(gens)
        take = self._plan(self._now(), gens, force=force)
        if take is None:
            return
        try:
            take.operation = self._spool.start("append_pending_batch", take.events)
        except Exception as exc:
            self._rollback(take, str(exc) if isinstance(exc, StoreError) else "intake_unavailable")
            return
        self._in_doubt = take
        try:
            await take.operation.wait()
        except asyncio.CancelledError:
            raise  # in doubt with its owned operation; settled later
        except CommitUnknown:
            take.operation = None
            self.intake_error = "commit_unknown"
            return
        except StoreError as exc:
            # Refused before COMMIT (busy, full, read-only, conflict): rolled back.
            self._in_doubt = None
            self._rollback(take, str(exc) or "intake_unavailable")
            logger.warning("analytics: intake not committed (%s)", str(exc) or type(exc).__name__)
            return
        except Exception:
            take.operation = None
            self.intake_error = "commit_unknown"
            return
        self._in_doubt = None
        self._apply(take)

    async def _recover(self) -> bool:
        """Load the persisted backlog once and retire leftover acknowledged rows."""

        if self._recovered:
            return True
        try:
            stats = await self._spool.call("pending_stats")
            after = sp.EVENT_PREFIX
            while True:
                page = await self._spool.call("exported", after=after, limit=MAX_BATCH)
                mine = [e for e in page if e.event.event_id.startswith(sp.EVENT_PREFIX)]
                by_receipt: dict[str, list] = {}
                for item in mine:
                    by_receipt.setdefault(item.export_revision, []).append(item.event)
                for receipt, events in by_receipt.items():
                    await self._spool.call("prune_exported", tuple(events), export_revision=receipt)
                if len(page) < MAX_BATCH or not mine:
                    break
                after = page[-1].event.event_id
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.intake_error = str(exc) if isinstance(exc, StoreError) else "spool_unavailable"
            return False
        self._spool_rows, self._spool_bytes = stats.rows, stats.bytes
        self._groups.clear()
        self._invalid.clear()
        self._scan_after = sp.EVENT_PREFIX
        self._recovered = True
        self.intake_error = ""
        return True

    async def _scan(self) -> None:
        """Count recovered rows per space scope, a bounded page run per cycle."""

        for _ in range(SCAN_PAGES_PER_CYCLE):
            if self._scan_after is None:
                return
            try:
                page = await self._spool.call("pending", after=self._scan_after, limit=MAX_BATCH)
            except asyncio.CancelledError:
                raise
            except Exception:
                return
            mine = [e for e in page if e.event_id.startswith(sp.EVENT_PREFIX)]
            # Decoding a page is CPU work: keep it off the event loop.
            for key, counts in await asyncio.to_thread(_page_scopes, mine):
                self._groups.setdefault(key, Counter()).update(counts)
            if len(mine) < len(page):
                self._scan_after = None
                return
            if len(page) < MAX_BATCH:
                self._scan_after = None
                return
            self._scan_after = page[-1].event_id

    # ── writer task: export ───────────────────────────────────────────
    def _backoff(self, now: datetime, code: str) -> None:
        self._failures += 1
        delay = min(RETRY_MAX_SECONDS, RETRY_BASE_SECONDS * 2 ** min(self._failures, 6))
        self._retry_at = now + timedelta(seconds=delay)
        self.export_error = code

    async def _put_verified(self, built) -> bool:
        for key, body, _, _ in built:
            try:
                await self._storage.put(key, body, content_type=SEGMENT_CONTENT_TYPE)
                back = await self._storage.get(key)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("analytics: segment write failed (%s)", type(exc).__name__)
                return False
            if back != body:
                logger.warning("analytics: segment read-back differs; kept pending")
                return False
        return True

    async def _send(self, now: datetime, *, ignore_backoff: bool = False) -> None:
        """Export closed groups oldest first; delete nothing on ambiguity."""

        if self._in_doubt is not None or not self._recovered:
            return
        after = sp.EVENT_PREFIX
        for _ in range(EXPORT_GROUPS_PER_CYCLE):
            if not ignore_backoff and self._retry_at is not None and now < self._retry_at:
                return
            try:
                page = await self._spool.call("pending", after=after, limit=MAX_BATCH)
            except asyncio.CancelledError:
                raise
            except Exception:
                return
            rows = [e for e in page if e.event_id.startswith(sp.EVENT_PREFIX)]
            if not rows:
                return
            key = (rows[0].incarnation, rows[0].source_revision)
            group = []
            for event in rows:
                if (event.incarnation, event.source_revision) != key:
                    break
                group.append(event)
            if key == (self.writer_id, sp.seq_label(self._seq)):
                after = sp.after_writer(self.writer_id)  # the live open group
                continue
            if len(group) == len(page) == MAX_BATCH:
                try:
                    probe = await self._spool.call("pending", after=group[-1].event_id, limit=1)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    return
                if probe and (probe[0].incarnation, probe[0].source_revision) == key:
                    # Over one acknowledgement: never exported or pruned in part.
                    self._invalid.add(key)
                    after = sp.after_writer(key[0])
                    continue
            try:
                built = await asyncio.to_thread(_build_group, group, MAX_SEGMENT_RECORDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                # Never exported, acknowledged or pruned: kept for diagnosis.
                if key not in self._invalid:
                    logger.warning("analytics: unexportable spool group kept")
                self._invalid.add(key)
                after = group[-1].event_id
                continue
            if not await self._put_verified(built):
                self._backoff(now, "segment_write_failed")
                return
            self._failures = 0
            self._retry_at = None
            if key[0] != self.writer_id:
                # A previous process's group: the index learns it as soon as it
                # is verified in S3, before its retirement can become uncertain
                # (ingestion is idempotent; a later retry ingests it again).
                # It may already be indexed: a replay until deduplicated.
                self._ingest(built, replay=True)
            digest = hashlib.sha256("\n".join(
                f"{k} {hashlib.sha256(b.encode('utf-8')).hexdigest()}" for k, b, _, _ in built
            ).encode("ascii")).hexdigest()
            receipt = "sha256:" + digest
            try:
                await self._spool.call("acknowledge_export", tuple(group), export_revision=receipt)
                await self._spool.call("prune_exported", tuple(group), export_revision=receipt)
            except asyncio.CancelledError:
                self._recovered = False
                raise
            except Exception:
                # Outcome unknown: reload the backlog before deciding anything.
                self._recovered = False
                self.export_error = "acknowledgement_unknown"
                return
            self._retired(key, group, built)
            after = group[-1].event_id

    def _retired(self, key, group, built) -> None:
        self._groups.pop(key, None)
        self._spool_rows = max(0, self._spool_rows - len(group))
        self._spool_bytes = max(0, self._spool_bytes - sum(len(e.payload) for e in group))
        records = [r for b in built for r in b[3]]
        self.exported += sum(1 for r in records if r["kind"] != "service")
        self.export_error = ""
        if key[0] == self.writer_id:
            self._exported_end = max(self._exported_end, built[0][2].end)

    def _ingest(self, built, *, replay: bool = False) -> None:
        if self.index is None:
            return
        try:
            self.index.ingest_formed([b[2] for b in built], [r for b in built for r in b[3]],
                                     replay=replay)
        except Exception as exc:
            # The read index is derived; it never affects collection.
            logger.warning("analytics: index ingestion failed (%s)", type(exc).__name__)

    # ── writer task: cycle ────────────────────────────────────────────
    async def _cycle(self, *, force: bool) -> None:
        if not await self._recover():
            return
        await self._scan()
        if not await self._settle():
            return
        if force or self._take_due(self._now()):
            await self._take(force=force)
        await self._send(self._now(), ignore_backoff=force)

    async def _form(self) -> None:
        """Commit and seal everything submitted so far (tests, shutdown)."""

        if await self._recover() and await self._settle():
            await self._take(force=True)

    def _mark_active(self, now: datetime) -> None:
        """Restate what this writer collects on its first flush of a UTC day."""

        if now.date() != self._active_day:
            self._active_day = now.date()
            self.emit(rec.lifecycle, event="writer_active", at=now, collects=self.collects)

    async def flush_if_due(self) -> None:
        async with self._lock:
            if self._stopped:
                return
            self._mark_active(self._now())
            await self._cycle(force=False)

    async def sample_health(self) -> None:
        now = self._now()
        dependencies = {}
        for name, probe in self._health_probes.items():
            try:
                block = await asyncio.wait_for(probe(), HEALTH_PROBE_TIMEOUT_SECONDS)
                status = block.get("status") if isinstance(block, dict) else None
                dependencies[name] = status if status in rec.DEPENDENCY_STATUSES else "error"
            except asyncio.CancelledError:
                raise
            except Exception:
                dependencies[name] = "error"
        self._last_health = now
        self.emit(rec.health_sample, at=now, dependencies=dependencies)

    async def maintain(self) -> None:
        """Seal, purge and expire closed days (§6.4); never concurrent with itself."""

        from .maintenance import run_maintenance

        self.last_maintenance = await run_maintenance(
            self._storage, self.registry.cache, self.registry,
            now=self._now(), retention_days=self.retention_days,
        )
        self.last_maintenance_at = self._now()
        revised = getattr(self.index, "history_revised", None)
        if revised is not None:
            # Resealed days are revisions the persistent index replays (OP5).
            revised(self.last_maintenance)

    def _maintenance_due(self, now: datetime) -> bool:
        from .maintenance import SEAL_DELAY

        midnight = next_midnight(now) - timedelta(days=1)
        return (
            now >= midnight + SEAL_DELAY
            and self._maintained_day != now.date()
            and (self._maintenance is None or self._maintenance.done())
        )

    def _start_maintenance(self, now: datetime) -> None:
        self._maintained_day = now.date()
        task = asyncio.get_running_loop().create_task(self._maintain_logged(), name="analytics-maintenance")
        self._maintenance = task

    async def _maintain_logged(self) -> None:
        try:
            await self.maintain()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("analytics: maintenance failed (%s)", type(exc).__name__)

    async def _sample_spaces_logged(self) -> None:
        try:
            await self._space_sampler.sample()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("analytics: space sampling unavailable (%s)", type(exc).__name__)

    async def run(self) -> None:
        while True:
            now = self._now()
            wait = min(POLL_SECONDS, max(0.0, (next_midnight(now) - now).total_seconds()))
            await asyncio.sleep(wait)
            try:
                if self._last_health is None or self._now() - self._last_health >= timedelta(
                    seconds=HEALTH_INTERVAL_SECONDS
                ):
                    await self.sample_health()
                from .snapshots import INTERVAL_SECONDS
                now = self._now()
                if ((self._sampling is None or self._sampling.done())
                        and (self._last_sampling is None or now - self._last_sampling >= timedelta(seconds=INTERVAL_SECONDS))):
                    self._last_sampling = now
                    self._sampling = asyncio.create_task(self._sample_spaces_logged(), name="analytics-space-sampling")
                await self.flush_if_due()
                if self._maintenance_due(self._now()):
                    self._start_maintenance(self._now())
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("analytics: writer cycle failed (%s)", type(exc).__name__)

    async def stop(self) -> None:
        """Append ``writer_stopped`` and make one commit/export attempt bounded by 5 s.

        Whatever is durably accepted but not exported stays in the spool and is
        exported by the next process.
        """

        if self._stopped:
            return
        if self._sampling is not None and not self._sampling.done():
            self._sampling.cancel()
            try:
                await self._sampling
            except asyncio.CancelledError:
                pass
        if self._maintenance is not None and not self._maintenance.done():
            self._maintenance.cancel()
            try:
                await self._maintenance
            except BaseException:
                pass
        self.emit(rec.lifecycle, event="writer_stopped", at=self._now())

        async def final():
            async with self._lock:
                # Deferred reads are emitted while the writer still accepts
                # records; a read counted after this is a counted drop.
                self.usage.flush()
                self._stopped = True
                await self._cycle(force=True)

        try:
            await asyncio.wait_for(final(), SHUTDOWN_FLUSH_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("analytics: final flush timed out; accepted records stay in the spool")
        except Exception as exc:
            logger.warning("analytics: final flush failed (%s)", type(exc).__name__)
        finally:
            self._stopped = True
