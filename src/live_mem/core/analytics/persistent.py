# -*- coding: utf-8 -*-
"""Persistent Analytics read model over the OP1 operational store (OP5 #1491).

Derived and non-authoritative. One OP1 projection holds per-partition
operation shards, admission hour folds and per-admission entries, snapshot
samples, instance service samples and the per-day replay checkpoints of the
history it absorbed. A restart reopens that state, lists each retained day
once and replays only what changed.

Reads are served by a resident :class:`~.index.AnalyticsIndex` used as a
bounded cache of whole partitions: a partition is decoded from the store on
first use and kept compact by that index's own packing; committed records are
applied to resident partitions with the same merge rules. One persister task
serializes every write and reads the rows it rewrites from the store. A view
is ``resident committed state ⊕ delta`` (records ingested, not yet committed),
both swapped synchronously on the event loop when a commit returns. A day's
replay checkpoint commits after every effect of its batch and every merge is
idempotent, so an interrupted batch is replayed safely before readiness.
Authorization never comes from here: callers verify generations and scope.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import sys
import zlib
from collections import OrderedDict
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from hivemind_storage.operational import CommitUnknown, ProjectionCheckpoint, ProjectionRow
from hivemind_storage.sqlite import StoreError

from .coverage import compact_segment, S_KEY, S_START
from .index import (
    HISTORY, HOUR, LAYOUT, LAYOUT_REGISTRY, META, M_FAMILY, OP, REV, VALUES, T_QUEUED,
    T_RECORDED, T_STARTED, T_FINISHED, _TIME_STRUCT, AdmissionFold, AnalyticsIndex,
    OpRow, _row_tuple, merge_admission, merge_operation, merge_snapshot, row_time, ts,
)
from .records import COLLECTION_DOMAINS, GEN_RE, SPACE_ID_RE, WRITER_RE
from .store import DayLoad, day_key, day_start, day_versions, load_day, load_segment_day

logger = logging.getLogger("live_mem.analytics")

NAME = "analytics.index"
# Replay obligations that must survive a reset of NAME (never reset itself).
OBLIGATIONS = "analytics.obligations"
FORMAT = "analytics-index/1"
PART_BYTES = 60000          # below OP1's 64 KiB payload bound
MAX_PARTS = 99
MAX_EXPANDED = 64 * 1024 * 1024
SHARDS = 16
MAX_DELTA = 20000           # ingested records awaiting commit (memory bound)
RESIDENT_BYTES = 48 * 1024 * 1024
RESIDENT_FACTOR = 3         # packed resident bytes per stored byte (measured, §PLAN)
IO_SLOTS = 4                # leave OP1's 16 admissions to catalog and intake
BUSY_ATTEMPTS = 50
BUSY_SECONDS = 0.02
UNKNOWN_ATTEMPTS = 3
RETRY_SECONDS = 300
ARCH_SAMPLES = 8
MAX_BATCH = 100
INSTANCE = "_i"
BACKLOG = "index_backlog"
SOURCE = "long_archive_backlog"


class IndexUnavailable(Exception):
    """Persisted state cannot be read or written; reads fail closed."""


class IndexCorrupt(Exception):
    """A derived row does not decode: the projection must be rebuilt."""


# ── value codec ───────────────────────────────────────────────────────
def _pack(value) -> bytes:
    raw = json.dumps(value, separators=(",", ":"), ensure_ascii=True, sort_keys=True).encode("ascii")
    return zlib.compress(raw, 6)


def _unpack(blob: bytes):
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(blob, MAX_EXPANDED + 1)
        if len(raw) > MAX_EXPANDED or not decoder.eof or decoder.unconsumed_tail:
            raise ValueError("expanded")
        return json.loads(raw)
    except (ValueError, zlib.error, UnicodeError) as exc:
        raise IndexCorrupt("value") from exc


def _parts(key: str, value) -> list[tuple[str, bytes]]:
    blob = _pack(value)
    count = max(1, math.ceil(len(blob) / PART_BYTES))
    if count > MAX_PARTS:
        raise ValueError("index_value_too_large")
    return [(f"{key}#{count:02d}.{i:02d}", blob[i * PART_BYTES:(i + 1) * PART_BYTES])
            for i in range(count)]


def _part_keys(key: str, count: int) -> list[str]:
    return [f"{key}#{count:02d}.{i:02d}" for i in range(count)]


def _assemble(rows) -> dict:
    """Logical key → decoded value of complete multipart rows; else corrupt."""
    groups: dict[str, dict] = {}
    for row in rows:
        key, _, suffix = row.key.rpartition("#")
        try:
            count, index = (int(x) for x in suffix.split("."))
        except ValueError:
            raise IndexCorrupt("part_key") from None
        group = groups.setdefault(key, {"n": count, "p": {}})
        if group["n"] != count or not 0 <= index < count or index in group["p"]:
            raise IndexCorrupt("parts")
        group["p"][index] = row.payload
    out = {}
    for key, group in groups.items():
        if len(group["p"]) != group["n"]:
            raise IndexCorrupt("parts")
        blob = b"".join(group["p"][i] for i in range(group["n"]))
        out[key] = (group["n"], _unpack(blob), len(blob))
    return out


def _b(value):
    """Hashable scalars: bytes become a tagged list (lists are never hashable)."""
    return ["b", value.hex()] if type(value) is bytes else value


def _ub(value):
    if type(value) is list:
        if len(value) != 2 or value[0] != "b" or type(value[1]) is not str:
            raise IndexCorrupt("tag")
        return bytes.fromhex(value[1])
    if type(value) is dict:
        raise IndexCorrupt("tag")
    return value


def _time(value):
    if value is not None and type(value) not in (int, float):
        raise IndexCorrupt("time")
    return value


def enc_row(row) -> list:
    layout = row[LAYOUT]
    names = LAYOUT_REGISTRY.layouts[layout][0] if type(layout) is int else layout
    times = [row_time(row, o) for o in (T_RECORDED, T_QUEUED, T_STARTED, T_FINISHED)]
    return [list(row[META]), row[OP], row[REV], times, list(names), list(row[VALUES]),
            [enc_row(h) for h in row[HISTORY]]]


def dec_row(value, shared=None) -> tuple:
    if type(value) is not list or len(value) != 7:
        raise IndexCorrupt("row")
    meta, op, rev, times, names, values, history = value
    if (type(meta) is not list or len(meta) != 13 or type(times) is not list or len(times) != 4
            or type(names) is not list or type(values) is not list or len(names) != len(values)
            or type(history) is not list or any(type(n) is not str for n in names)
            or any(type(meta[i]) is not str for i in range(5)) or type(rev) is not int):
        raise IndexCorrupt("row")
    packed = _TIME_STRUCT.pack(*(math.nan if _time(t) is None else float(t) for t in times))
    # Interned labels and shared metadata tuples keep decoded rows as compact
    # as the RAM index's pooled ones (thread-safe: sys.intern only).
    meta = tuple(sys.intern(v) if type(v) is str and len(v) <= 128 else v for v in meta)
    if shared is not None and all(v is None or type(v) in (str, int) for v in meta):
        meta = shared.setdefault(meta, meta)
    op = sys.intern(op) if type(op) is str and len(op) <= 128 else op
    return (meta, op, rev, packed, LAYOUT_REGISTRY.register(tuple(names)), tuple(values),
            tuple(dec_row(h, shared) for h in history))


def enc_fold(fold: AdmissionFold) -> list:
    return [fold.count, fold.bytes, [[_b(c), n] for c, n in fold.categories],
            sorted((_b(a) for a in fold.agents), key=repr), fold.agents_overflow,
            [[_b(i), n, label] for i, n, label in fold.agent_counts], fold.unknown_agents,
            fold.native_labels]


def dec_fold(value) -> AdmissionFold:
    if type(value) is not list or len(value) != 8:
        raise IndexCorrupt("fold")
    count, size, cats, agents, overflow, counts, unknown, native = value
    if (type(count) is not int or type(size) is not int or type(cats) is not list
            or type(agents) is not list or type(overflow) is not bool or type(counts) is not list
            or type(unknown) is not int or type(native) is not bool):
        raise IndexCorrupt("fold")
    try:
        return AdmissionFold(count, size, tuple((_ub(c), n) for c, n in cats),
                             frozenset(_ub(a) for a in agents), overflow,
                             tuple((_ub(i), n, label) for i, n, label in counts), unknown, native)
    except (TypeError, ValueError):
        raise IndexCorrupt("fold") from None


def _enc_samples(samples: dict) -> list:
    return [[moment, recorded, dict(gauges)] for moment, (recorded, gauges) in sorted(samples.items())]


def _dec_samples(value) -> dict:
    if type(value) is not list:
        raise IndexCorrupt("samples")
    out = {}
    for item in value:
        if (type(item) is not list or len(item) != 3 or type(item[0]) not in (int, float)
                or type(item[1]) not in (int, float) or type(item[2]) is not dict):
            raise IndexCorrupt("samples")
        out[item[0]] = (item[1], {sys.intern(k): v for k, v in item[2].items()})
    return out


def enc_segment(s) -> list:
    s = compact_segment(s)
    return [s[0], s[1], s[2], s[3].isoformat(), s[4].isoformat(), [list(p) for p in s[5]], s[6], s[7]]


def dec_segment(value) -> tuple:
    try:
        key, writer, seq, start, end, dropped, part, parts = value
        start, end = datetime.fromisoformat(start), datetime.fromisoformat(end)
        if (type(key) is not str or type(writer) is not str or type(seq) is not int
                or start.tzinfo is None or end.tzinfo is None or type(part) is not int
                or type(parts) is not int):
            raise ValueError
        return (key, writer, seq, start, end, tuple((k, n) for k, n in dropped), part, parts)
    except (TypeError, ValueError):
        raise IndexCorrupt("segment") from None


def shard_of(identity) -> int:
    family, op = identity
    raw = f"{family}\x00{op}".encode("utf-8", errors="surrogatepass")
    return zlib.crc32(raw) % SHARDS


def _day(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        raise IndexCorrupt("day") from None


def _hour_day(hour: int) -> date:
    return datetime.fromtimestamp(hour * HOUR, timezone.utc).date()


def _pkey(p, kind, suffix=None) -> str:
    base = f"p:{p[0]}:{p[1]}:{kind}"
    return base if suffix is None else f"{base}:{suffix}"


def _meta_key(p) -> str:
    return f"i:p:{p[0]}:{p[1]}"



# ── RAM structures ────────────────────────────────────────────────────
@dataclass
class DayState:
    """Replay checkpoint of one retained history day (working copy in RAM)."""
    version: int | None = None
    imported: bool = False
    segments: dict = field(default_factory=dict)   # key → compact segment
    unreadable: tuple = ()
    partitions: set = field(default_factory=set)
    service_parts: int = 0                          # parts of its ``i:s`` row
    # Replay obligations: segment keys whose contributions are missing (a
    # refused batch, a projection reset) until history lists them again.
    pending: set = field(default_factory=set)

    def encode(self) -> dict:
        return {"v": self.version, "imp": self.imported,
                "seg": [enc_segment(s) for _, s in sorted(self.segments.items())],
                "unr": list(self.unreadable), "parts": sorted(list(p) for p in self.partitions),
                "sp": self.service_parts, "pend": sorted(self.pending)}

    @classmethod
    def decode(cls, value) -> "DayState":
        if type(value) is not dict:
            raise IndexCorrupt("day")
        try:
            version, imported = value["v"], value["imp"]
            if (version is not None and type(version) is not int) or type(imported) is not bool:
                raise ValueError
            segments = {s[S_KEY]: s for s in map(dec_segment, value["seg"])}
            unreadable = tuple(value["unr"])
            partitions = {(s, g) for s, g in value["parts"]}
            sp, pending = value["sp"], set(value["pend"])
            if (type(sp) is not int or any(type(c) is not str for c in unreadable)
                    or any(type(k) is not str for k in pending)):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise IndexCorrupt("day") from None
        return cls(version, imported, segments, unreadable, partitions, sp, pending)

    def copy(self) -> "DayState":
        return DayState(self.version, self.imported, dict(self.segments), self.unreadable,
                        set(self.partitions), self.service_parts, set(self.pending))


@dataclass
class PartMeta:
    """Committed directory of one partition's rows; always resident."""
    folds: dict = field(default_factory=dict)      # day → parts
    samples: dict = field(default_factory=dict)    # day → parts
    entries: dict = field(default_factory=dict)    # day → parts
    shards: dict = field(default_factory=dict)     # shard → (parts, oldest winner)
    last: float | None = None
    arch: tuple = ()                               # latest archive samples
    # Durable purge marker: the rows it lists are being deleted; never served.
    purging: bool = False

    def encode(self) -> dict:
        return {"a": {d.isoformat(): n for d, n in sorted(self.folds.items())},
                "n": {d.isoformat(): n for d, n in sorted(self.samples.items())},
                "e": {d.isoformat(): n for d, n in sorted(self.entries.items())},
                "o": {str(s): [n, oldest] for s, (n, oldest) in sorted(self.shards.items())},
                "last": self.last, "arch": [list(a) for a in self.arch], "pg": self.purging}

    @classmethod
    def decode(cls, value) -> "PartMeta":
        try:
            meta = cls({_day(d): n for d, n in value["a"].items()},
                       {_day(d): n for d, n in value["n"].items()},
                       {_day(d): n for d, n in value["e"].items()},
                       {int(s): (n, _time(o)) for s, (n, o) in value["o"].items()},
                       _time(value["last"]), tuple(tuple(a) for a in value["arch"]), value["pg"])
            if type(meta.purging) is not bool:
                raise ValueError
            counts = [*meta.folds.values(), *meta.samples.values(), *meta.entries.values(),
                      *(n for n, _ in meta.shards.values())]
            if (any(type(n) is not int or not 1 <= n <= MAX_PARTS for n in counts)
                    or any(not 0 <= s < SHARDS for s in meta.shards)
                    or any(len(a) != 3 for a in meta.arch)):
                raise ValueError
        except (KeyError, TypeError, ValueError, AttributeError):
            raise IndexCorrupt("meta") from None
        return meta

    def keys(self, p) -> list[str]:
        keys = []
        for kind, days in (("0a", self.folds), ("0n", self.samples), ("1e", self.entries)):
            for d, n in days.items():
                keys += _part_keys(_pkey(p, kind, d.isoformat()), n)
        for s, (n, _) in self.shards.items():
            keys += _part_keys(_pkey(p, "0o", f"{s:02x}"), n)
        return keys

    def empty(self) -> bool:
        return not (self.folds or self.samples or self.entries or self.shards)



@dataclass
class Slots:
    """Decoded committed rows of some slots of one partition (owned copy)."""
    shards: dict = field(default_factory=dict)     # shard → {identity: row}
    folds: dict = field(default_factory=dict)      # day → {hour: fold}
    samples: dict = field(default_factory=dict)    # day → {"s": {...}, "a": {...}}
    entries: dict = field(default_factory=dict)    # day → EntryDay


@dataclass
class EntryDay:
    entries: dict = field(default_factory=dict)    # hour → tuple of entries
    ids: frozenset = frozenset()


@dataclass
class ServiceDay:
    service: dict = field(default_factory=dict)    # id → (start, end, writer, paths)
    health: dict = field(default_factory=dict)     # id → (start, dependencies)
    destinations: dict = field(default_factory=dict)  # dest → {as_of: (recorded, gauges)}


EMPTY_ENTRIES = EntryDay()


def _dec_slots(p, groups: dict) -> Slots:
    slots, shared = Slots(), {}
    prefix = _pkey(p, "")
    for key, (_, value, _size) in groups.items():
        kind, _, suffix = key[len(prefix):].partition(":")
        if kind == "0o":
            if type(value) is not list:
                raise IndexCorrupt("shard")
            rows = {}
            for item in value:
                row = dec_row(item, shared)
                rows[(row[META][M_FAMILY], row[OP])] = row
            slots.shards[int(suffix, 16)] = rows
        elif kind == "0a":
            if type(value) is not dict:
                raise IndexCorrupt("folds")
            slots.folds[_day(suffix)] = {int(h): dec_fold(f) for h, f in value.items()}
        elif kind == "0n":
            if type(value) is not dict:
                raise IndexCorrupt("samples")
            slots.samples[_day(suffix)] = {k: _dec_samples(value.get(k, [])) for k in ("s", "a")}
        elif kind == "1e":
            slots.entries[_day(suffix)] = _dec_entries(value)
        else:
            raise IndexCorrupt("kind")
    return slots


def _resident(slots: Slots, last):
    """Plain structures of a whole partition, as the RAM index stores them."""
    ops = {}
    for rows in slots.shards.values():
        ops.update(rows)
    folds, entries, snaps, srcs = {}, {}, {}, {}
    for day in slots.folds.values():
        folds.update(day)
    for day in slots.entries.values():
        entries.update({h: list(v) for h, v in day.entries.items()})
    for day in slots.samples.values():
        snaps.update(day.get("s", {}))
        srcs.update(day.get("a", {}))
    return ops, folds, entries, snaps, srcs


def _dec_entries(value) -> EntryDay:
    if type(value) is not dict or type(value.get("e")) is not dict or type(value.get("ids")) is not list:
        raise IndexCorrupt("entries")
    entries = {}
    for hour, items in value["e"].items():
        out = []
        for item in items:
            if type(item) is not list or len(item) != 6 or type(item[0]) is not int or type(item[1]) is not int:
                raise IndexCorrupt("entries")
            out.append((item[0], item[1], _ub(item[2]), _ub(item[3]), _ub(item[4]), item[5]))
        entries[int(hour)] = tuple(out)
    if any(type(i) is not str for i in value["ids"]):
        raise IndexCorrupt("entries")
    return EntryDay(entries, frozenset(value["ids"]))


def _enc_entries(day: EntryDay) -> dict:
    return {"e": {str(h): [[o, b, _b(c), _b(a), _b(i), d] for o, b, c, a, i, d in items]
                  for h, items in sorted(day.entries.items())},
            "ids": sorted(day.ids)}


def _dec_service(value) -> ServiceDay:
    if type(value) is not dict:
        raise IndexCorrupt("service")
    try:
        service = {k: (_time(s), _time(e), w, paths) for k, (s, e, w, paths) in value["svc"].items()}
        health = {k: (_time(s), deps) for k, (s, deps) in value["hl"].items()}
        destinations = {d: _dec_samples(v) for d, v in value["dst"].items()}
    except (KeyError, TypeError, ValueError, AttributeError):
        raise IndexCorrupt("service") from None
    return ServiceDay(service, health, destinations)


def _enc_service(day: ServiceDay) -> dict:
    return {"svc": {k: list(v) for k, v in sorted(day.service.items())},
            "hl": {k: list(v) for k, v in sorted(day.health.items())},
            "dst": {d: _enc_samples(v) for d, v in sorted(day.destinations.items())}}


def _partition_of(record):
    if "space" not in record:
        return None
    space, gen = record.get("space"), record.get("gen")
    if type(gen) is not str or type(space) is not str:
        return False  # never served (§6.6)
    if not SPACE_ID_RE.fullmatch(space) or not GEN_RE.fullmatch(gen):
        return False
    return (space, gen)


def _admission_day(record):
    admitted = ts(record.get("admitted_at"))
    return None if admitted is None else _hour_day(int(admitted // HOUR))


def _snapshot_day(record):
    moment = ts(record.get("as_of"))
    return None if moment is None else datetime.fromtimestamp(moment, timezone.utc).date()


def _record_day(record):
    moment = ts(record.get("recorded_at"))
    return None if moment is None else datetime.fromtimestamp(moment, timezone.utc).date()





# ── pure merge (runs in a worker thread on owned copies) ─────────────
def merge_partition(slots: Slots, meta: PartMeta, records: list):
    """Merged slots, new meta, touched slots and newly counted admission ids.

    ``slots`` holds the committed rows of every slot ``records`` touch; the
    merge rules are the RAM index's idempotent ones and admissions are
    deduplicated by the record ids persisted with their entries.
    """
    shards, folds, samples = dict(slots.shards), dict(slots.folds), dict(slots.samples)
    entries = dict(slots.entries)
    meta = replace(meta, folds=dict(meta.folds), samples=dict(meta.samples),
                   entries=dict(meta.entries), shards=dict(meta.shards))
    touched = {"o": set(), "a": set(), "n": set(), "e": set()}
    open_entries, fresh = {}, set()
    for record in records:
        kind = record.get("kind")
        try:
            if kind == "operation":
                row = OpRow(record)
                if row_time(row, T_RECORDED) is None:
                    continue
                shard = shard_of((row.family, row.op))
                if shard not in touched["o"]:
                    shards[shard] = dict(shards.get(shard, {}))
                    touched["o"].add(shard)
                merge_operation(shards[shard], _row_tuple(row))
            elif kind == "admission":
                day = _admission_day(record)
                if day is None or type(record.get("bytes")) is not int:
                    continue
                if day not in open_entries:
                    old = entries.get(day, EMPTY_ENTRIES)
                    open_entries[day] = ({h: list(v) for h, v in old.entries.items()}, set(old.ids))
                    folds[day] = dict(folds.get(day, {}))
                hours, ids = open_entries[day]
                if record["id"] in ids:
                    continue  # exact replay of an admission already counted
                if merge_admission(folds[day], hours, record) is None:
                    continue
                ids.add(record["id"])
                fresh.add(record["id"])
                touched["a"].add(day)
                touched["e"].add(day)
                admitted = ts(record["admitted_at"])
                if meta.last is None or admitted > meta.last:
                    meta.last = admitted
            elif kind == "snapshot":
                day = _snapshot_day(record)
                if day is None or ts(record.get("recorded_at")) is None:
                    continue
                if day not in touched["n"]:
                    old = samples.get(day, {})
                    samples[day] = {"s": dict(old.get("s", {})), "a": dict(old.get("a", {}))}
                    touched["n"].add(day)
                merge_snapshot(samples[day]["s"], record)
                if "archive_inventory_available" in record:
                    merge_snapshot(samples[day]["a"], record)
                    gauges = samples[day]["a"][ts(record["as_of"])]
                    candidate = (ts(record["as_of"]), gauges[0],
                                 gauges[1].get("archive_inventory_available") is True)
                    meta.arch = tuple(sorted({*meta.arch, candidate}, reverse=True)[:ARCH_SAMPLES])
        except Exception as exc:
            # Same tolerance as the RAM index: one malformed record is skipped.
            logger.warning("analytics: record not indexed (%s)", type(exc).__name__)
    for day in touched["e"]:
        hours, ids = open_entries[day]
        entries[day] = EntryDay({h: tuple(v) for h, v in hours.items()}, frozenset(ids))
    return Slots(shards, folds, samples, entries), meta, touched, fresh


def _sorted_rows(rows: dict) -> list:
    return [enc_row(r) for _, r in sorted(rows.items(), key=lambda kv: repr(kv[0]))]


def encode_changes(p, slots: Slots, old_meta: PartMeta, meta: PartMeta, touched, meta_parts: int):
    """Rows/removals of a merged partition; sets ``meta`` part counts.

    The partition's directory (its meta row) is part of the same batch, so
    a committed directory always describes exactly the committed rows.
    """
    rows, removed = [], []

    def put(kind, suffix, value, old_count):
        key = _pkey(p, kind, suffix)
        parts = _parts(key, value)
        if old_count and old_count != len(parts):
            removed.extend(_part_keys(key, old_count))
        rows.extend(parts)
        return len(parts)

    for shard in sorted(touched["o"]):
        items = slots.shards[shard]
        oldest = min((row_time(r, T_RECORDED) for r in items.values()), default=None)
        old = old_meta.shards.get(shard)
        meta.shards[shard] = (put("0o", f"{shard:02x}", _sorted_rows(items), old[0] if old else 0), oldest)
    for day in sorted(touched["a"]):
        value = {str(h): enc_fold(f) for h, f in sorted(slots.folds[day].items())}
        meta.folds[day] = put("0a", day.isoformat(), value, old_meta.folds.get(day, 0))
    for day in sorted(touched["e"]):
        meta.entries[day] = put("1e", day.isoformat(), _enc_entries(slots.entries[day]),
                                old_meta.entries.get(day, 0))
    for day in sorted(touched["n"]):
        value = {k: _enc_samples(v) for k, v in slots.samples[day].items()}
        meta.samples[day] = put("0n", day.isoformat(), value, old_meta.samples.get(day, 0))
    meta_rows = _parts(_meta_key(p), meta.encode())
    if meta_parts and meta_parts != len(meta_rows):
        removed.extend(_part_keys(_meta_key(p), meta_parts))
    rows.extend(meta_rows)
    return rows, removed, len(meta_rows)


def _touched_slots(records):
    shards, folds, samples = set(), set(), set()
    for record in records:
        kind = record.get("kind")
        if kind == "operation" and type(record.get("family")) is str:
            shards.add(shard_of((record["family"], record.get("op"))))
        elif kind == "admission" and (d := _admission_day(record)):
            folds.add(d)
        elif kind == "snapshot" and (d := _snapshot_day(record)):
            samples.add(d)
    return shards, folds, samples


@dataclass
class _ResidentLoad:
    """The one read in flight of a cold partition and the requests waiting on it."""
    task: asyncio.Future | None = None
    # Their shields, which a cancellation reaches at once: the requests resume later.
    readers: list = field(default_factory=list)

    def abandoned(self) -> bool:
        return all(reader.cancelled() for reader in self.readers)


# ── the index ─────────────────────────────────────────────────────────
class PersistentIndex:
    """Production read model; same view contract as :class:`AnalyticsIndex`."""

    def __init__(self, begin, *, retention_days: int = 62, registry=None,
                 resident_bytes: int = RESIDENT_BYTES, max_delta: int = MAX_DELTA):
        self._begin = begin
        self.retention_days = retention_days
        self.registry = registry
        self.resident_bytes = resident_bytes
        self.max_delta = max_delta
        self.ready = False
        self.unavailable: str | None = None
        self.projection_epoch = 0
        self._reset_pending = False
        self._checkpoint: ProjectionCheckpoint | None = None
        # A transaction whose outcome is unknown: resolved before any other.
        self._unresolved: ProjectionCheckpoint | None = None
        self._opened = False
        self._early: list = []
        self._io = asyncio.Semaphore(IO_SLOTS)
        self._write = asyncio.Lock()
        # Working instance state (complete and small).
        self._days: dict[date, DayState] = {}
        self._writers: dict[str, tuple] = {}
        self._dirty_days: set = set()
        self._writers_dirty = False
        # Committed directories and part counts (always resident).
        self._metas: dict[tuple, PartMeta] = {}
        self._purging: dict[tuple, PartMeta] = {}  # interrupted purges to resume
        self._orphans: list = []  # unreferenced instance rows found at open
        self._meta_parts: dict[tuple, int] = {}
        self._inst_parts: dict[str, int] = {}
        # Bounded resident partitions in a RAM index used as the read cache.
        self._ram = self._new_ram()
        self._resident: OrderedDict = OrderedDict()   # partition → estimated bytes
        self._resident_size = 0
        self._service_loaded = False
        self._service_version = 0
        self._oblig_parts: dict = {}  # day → parts of its durable obligation row
        self._sizes: dict = {}     # partition → {logical key: stored bytes}
        self._ram_cutoff: date | None = None
        self._ram_loads = 0  # resident_loads already covered by the retention pass
        self._retaining = asyncio.Lock()
        self._pins: dict = {}
        self._versions: dict = {}
        self._loading: dict = {}
        self._packing: asyncio.Future | None = None
        # Ingested records awaiting commit: partition → [(record, replay)].
        self._delta: dict = {}
        self._delta_count = 0
        self._wake = asyncio.Event()
        self._idle = asyncio.Event()
        self._idle.set()
        self._revised: set = set()
        self._purges: set = set()
        self._attention = asyncio.Event()
        self._evicted_day: date | None = None
        self.stats = {"import_days": 0, "refreshed_days": 0, "reloaded_days": 0,
                      "transactions": 0, "persist_errors": 0, "rebuilds": 0,
                      "resident_loads": 0, "resident_evictions": 0, "last_error": ""}

    def _new_ram(self) -> AnalyticsIndex:
        ram = AnalyticsIndex(retention_days=self.retention_days)
        ram.ready = True
        return ram

    # ── OP1 calls ──────────────────────────────────────────────────────
    async def _call(self, method, *args, **kwargs):
        async with self._io:
            for attempt in range(BUSY_ATTEMPTS):
                try:
                    operation = self._begin(method, *args, **kwargs)
                except StoreError as exc:
                    if str(exc) == "operational_busy" and attempt < BUSY_ATTEMPTS - 1:
                        await asyncio.sleep(BUSY_SECONDS)
                        continue
                    raise
                return await operation.wait()

    async def _rows(self, after: str, before: str, name: str = NAME) -> list:
        out = []
        while True:
            page = await self._call("projection_rows", name, after=after, before=before, limit=MAX_BATCH)
            out.extend(page)
            if len(page) < MAX_BATCH:
                return out
            after = page[-1].key

    async def _resolve(self) -> None:
        """Settle an earlier unknown outcome before any new revision.

        Committed: adopt it (its batch is replayed idempotently, since its
        installs never ran). Not committed: keep the expected checkpoint.
        Anything else means the projection moved under us: rebuild.
        """
        attempt = self._unresolved
        if attempt is None:
            return
        back = await self._call("checkpoint", NAME)
        if back == attempt:
            self._checkpoint = back
            # Its installs never ran: resident partitions may lack effects the
            # replay now finds already committed (admissions are not fresh
            # twice). Reload them from the committed rows instead.
            for p in list(self._resident):
                self._versions[p] = self._versions.get(p, 0) + 1
                self._drop_resident(p)
            # Loads already reading pre-commit rows must not publish them.
            for p in list(self._loading):
                self._versions[p] = self._versions.get(p, 0) + 1
        elif back != self._checkpoint:
            raise IndexCorrupt("checkpoint_moved")
        self._unresolved = None

    async def _apply(self, rows, removed) -> None:
        """One CAS transaction; an unknown outcome is read back, never guessed."""
        await self._resolve()
        expected = self._checkpoint
        generation = expected.generation if expected is not None else uuid4().hex
        checkpoint = ProjectionCheckpoint(NAME, generation, uuid4().hex, FORMAT)
        payload = tuple(ProjectionRow(k, checkpoint.revision, v) for k, v in rows)
        self._unresolved = checkpoint
        for _ in range(UNKNOWN_ATTEMPTS):
            try:
                await self._call("apply_projection", checkpoint, payload, expected=expected,
                                 removed=tuple(removed))
                break
            except CommitUnknown:
                # A failed read-back leaves ``_unresolved`` for the next batch.
                back = await self._call("checkpoint", NAME)
                if back == checkpoint:
                    break
                if back != expected:
                    raise IndexCorrupt("checkpoint_moved") from None
            except StoreError:
                # Refused before COMMIT (OP1): nothing was applied.
                self._unresolved = None
                raise
        else:
            raise IndexUnavailable("index_commit_unknown")
        self._unresolved = None
        self._checkpoint = checkpoint
        self.stats["transactions"] += 1

    async def _commit(self, groups) -> None:
        """Pack (rows, removed, install) groups into ≤100-row transactions.

        A group is never split; its install runs synchronously right after
        the transaction holding it returns.
        """
        rows, removed, installs = [], [], []
        for g_rows, g_removed, install in groups:
            if len(g_rows) + len(g_removed) > MAX_BATCH:
                raise IndexUnavailable("index_value_too_large")
            if len(rows) + len(removed) + len(g_rows) + len(g_removed) > MAX_BATCH:
                await self._apply(rows, removed)
                for done in installs:
                    done()
                rows, removed, installs = [], [], []
            rows += g_rows
            removed += g_removed
            installs.append(install)
        if rows or removed:
            await self._apply(rows, removed)
        for done in installs:
            done()

    async def _put_instance(self, key, value):
        parts = await asyncio.to_thread(_parts, key, value)
        old = self._inst_parts.get(key, 0)
        removed = _part_keys(key, old) if old and old != len(parts) else []

        def install():
            self._inst_parts[key] = len(parts)
        return parts, removed, install

    def _drop_instance(self, key):
        old = self._inst_parts.get(key, 0)
        return [], _part_keys(key, old) if old else [], lambda: self._inst_parts.pop(key, None)

    async def _read(self, keys) -> dict:
        """Assembled logical values of ``keys`` (each fetched by its own range)."""
        rows = []
        for key in keys:
            rows += await self._rows(key + "#", key + "$")
        return await asyncio.to_thread(_assemble, rows)

    async def _oblig_apply(self, rows, removed) -> None:
        """Rare writes of the obligations projection, CAS on a fresh read."""
        expected = await self._call("checkpoint", OBLIGATIONS)
        generation = expected.generation if expected is not None else uuid4().hex
        checkpoint = ProjectionCheckpoint(OBLIGATIONS, generation, uuid4().hex, FORMAT)
        payload = tuple(ProjectionRow(k, checkpoint.revision, v) for k, v in rows)
        try:
            await self._call("apply_projection", checkpoint, payload, expected=expected,
                             removed=tuple(removed))
        except CommitUnknown:
            if await self._call("checkpoint", OBLIGATIONS) != checkpoint:
                raise IndexUnavailable("index_commit_unknown") from None

    async def _save_obligations(self, obligations: dict) -> None:
        """Durably record ``day → segment keys`` before contributions vanish."""
        batch, removed, counts = [], [], {}
        for day, keys in sorted(obligations.items()):
            key = f"o:{day.isoformat()}"
            parts = await asyncio.to_thread(_parts, key, sorted(keys))
            old = self._oblig_parts.get(day, 0)
            if len(batch) + len(removed) + len(parts) + (old if old != len(parts) else 0) > MAX_BATCH:
                await self._oblig_apply(batch, removed)
                batch, removed = [], []
            batch += parts
            if old and old != len(parts):
                removed += _part_keys(key, old)
            counts[day] = len(parts)
        if batch or removed:
            await self._oblig_apply(batch, removed)
        self._oblig_parts.update(counts)

    async def _load_obligations(self) -> None:
        rows = await self._rows("o:", "o;", OBLIGATIONS)
        groups = await asyncio.to_thread(_assemble, rows)
        for key, (count, value, _) in groups.items():
            if type(value) is not list or any(type(k) is not str for k in value):
                raise IndexCorrupt("obligations")
            day = _day(key[2:])
            state = self._day_state(day)
            state.pending |= set(value)
            if state.pending and BACKLOG not in state.unreadable:
                state.unreadable = (*state.unreadable, BACKLOG)
            self._oblig_parts[day] = count

    async def _clear_obligations(self) -> None:
        """Retire durable obligations whose day no longer has any pending."""
        done = [d for d in self._oblig_parts if not (self._days.get(d) and self._days[d].pending)]
        if not done:
            return
        removed = [k for d in done for k in _part_keys(f"o:{d.isoformat()}", self._oblig_parts[d])]
        for batch in _whole_batches(removed):
            await self._oblig_apply([], batch)
            for key in batch:
                self._oblig_parts.pop(_day(key.rpartition("#")[0][2:]), None)

    # ── open / rebuild ────────────────────────────────────────────────
    async def open(self) -> None:
        async with self._write:
            checkpoint = await self._call("checkpoint", NAME)
            if checkpoint is not None and not checkpoint.reset and checkpoint.position != FORMAT:
                # Another derived format: rebuild explicitly, never reinterpret.
                checkpoint = await self._call("reset_projection", NAME, expected=checkpoint)
                self.stats["rebuilds"] += 1
            self._checkpoint = checkpoint
            try:
                await self._load_instance()
            except IndexCorrupt:
                await self._reset()
            await self._load_obligations()
            self._opened = True
        early, self._early = self._early, []
        for segments, records, replay in early:
            self._ingest(segments, records, replay=replay)

    async def _load_instance(self) -> None:
        rows = await self._rows("i:", "i;")
        decoded = await asyncio.to_thread(_decode_instance, rows)
        self._days, metas, self._writers, self._meta_parts, self._inst_parts = decoded
        # A service row without its day checkpoint (an older crash) is reclaimed.
        self._orphans = sorted(k for k in self._inst_parts if k.startswith("i:s:")
                               and _day(k[4:]) not in self._days)
        self._purging = {p: m for p, m in metas.items() if m.purging}
        self._metas = {p: m for p, m in metas.items() if not m.purging}
        if self._purging:
            self._purges.update(self._purging)  # resumed by the persister
        if self._purging or self._orphans:
            self._wake.set()

    async def _reset(self) -> None:
        """Explicit reset of the derived projection; a full import follows.

        Records awaiting commit and the working segment coverage are kept, so
        live observations survive; every retained day is reimported.
        """
        # Every absorbed or pending segment becomes a durable obligation
        # BEFORE the reset erases contributions and day checkpoints.
        await self._save_obligations({d: st.pending | set(st.segments) for d, st in self._days.items()
                                      if st.pending or st.segments})
        checkpoint = await self._call("checkpoint", NAME)
        # An earlier attempt may already have committed the reset before its
        # outcome was lost. The reset checkpoint proves there are no rows left.
        if checkpoint is not None and not checkpoint.reset:
            checkpoint = await self._call("reset_projection", NAME, expected=checkpoint)
        self._checkpoint = checkpoint
        for day, state in self._days.items():
            # Their committed contributions are gone: every absorbed segment
            # becomes an obligation again (a gap) until history lists it.
            if state.segments:
                state.pending.update(state.segments)
                if BACKLOG not in state.unreadable:
                    state.unreadable = (*state.unreadable, BACKLOG)
            state.segments = {}
            state.imported, state.version, state.service_parts = False, None, 0
        self._dirty_days.update(self._days)
        self._writers_dirty = True
        self._metas, self._meta_parts, self._inst_parts = {}, {}, {}
        self._purging = {}
        self._purges.clear()
        for key in list(self._resident):
            self._versions[key] = self._versions.get(key, 0) + 1
        self._ram, self._resident, self._resident_size = self._new_ram(), OrderedDict(), 0
        self._service_loaded, self._ram_cutoff = False, None
        self._sizes = {}
        self._service_version += 1
        self._unresolved = None
        self.stats["rebuilds"] += 1
        logger.warning("analytics: persistent index reset; reimporting history")

    def _request_rebuild(self) -> None:
        if self._reset_pending:
            return
        self._reset_pending = True
        self.ready = False
        self.projection_epoch += 1
        # Old readers still own their loads. New readers must never join them.
        self._loading.clear()
        self._idle.set()  # let catch-up escape a drain before the reset
        self._attention.set()

    async def rebuild(self) -> None:
        """Await the reset, including for restore without a running worker."""
        self._request_rebuild()
        async with self._write:
            if self._reset_pending:
                await self._reset()
                self._reset_pending = False
                self.unavailable = None  # catch-up may drain before the persister runs
                self._wake.set()

    # ── ingestion (event loop, no I/O) ────────────────────────────────
    def cutoff_day(self, now: datetime) -> date:
        return now.date() - timedelta(days=self.retention_days)

    def _day_state(self, day: date) -> DayState:
        state = self._days.get(day)
        if state is None:
            state = self._days[day] = DayState()
        return state

    def ingest_formed(self, segments, records, *, replay: bool = False) -> None:
        """Writer hook at segment formation: synchronous, no I/O.

        ``replay`` marks records that may already be committed (a previous
        process's group exported now); reads skip them until their commit
        deduplicates them, so nothing is ever counted twice meanwhile.
        """
        segments, records = list(segments), list(records)
        if not self._opened:
            self._early.append((segments, records, replay))
            return
        self._ingest(segments, records, replay=replay)

    def _ingest(self, segments, records, *, day=None, replay=True) -> bool:
        days = {s.start.date() for s in segments}
        if day is not None:
            days.add(day)
        elif segments and all(compact_segment(s)[S_KEY] in self._days.get(s.start.date(), DayState()).segments
                              for s in segments):
            return True  # already absorbed (a group exported after being indexed)
        if self._delta_count + len(records) > self.max_delta:
            # Bounded memory: these days become visibly incomplete and are
            # reloaded from history once persistence catches up.
            for d in days:
                state = self._day_state(d)
                if BACKLOG not in state.unreadable:
                    state.unreadable = (*state.unreadable, BACKLOG)
                self._dirty_days.add(d)
            for info in segments:
                compact = compact_segment(info)
                self._day_state(compact[S_START].date()).pending.add(compact[S_KEY])
            self._wake.set()
            return False
        only = next(iter(days)) if len(days) == 1 else None
        for info in segments:
            compact = compact_segment(info)
            self._day_state(compact[S_START].date()).segments[compact[S_KEY]] = compact
            self._dirty_days.add(compact[S_START].date())
        for record in records:
            p = _partition_of(record)
            if p is False:
                continue
            if p is None:
                if record.get("kind") == "lifecycle":
                    self._lifecycle(record)
                    continue
                if record.get("kind") not in ("service", "snapshot"):
                    continue
                p = INSTANCE
            else:
                target = only or _record_day(record)
                if target is not None:
                    self._day_state(target).partitions.add(p)
                    self._dirty_days.add(target)
            self._delta.setdefault(p, []).append((record, replay))
            self._delta_count += 1
        self._idle.clear()
        self._wake.set()
        return True

    def _lifecycle(self, record) -> None:
        writer, moment = record.get("writer"), ts(record.get("at"))
        if type(writer) is not str or not WRITER_RE.fullmatch(writer):
            return
        collects, start = self._writers.get(writer, (frozenset(), None))
        if type(record.get("collects")) is list:
            collects = collects | frozenset(d for d in record["collects"] if d in COLLECTION_DOMAINS)
        if record.get("event") == "writer_started" and moment is not None:
            start = moment
        if (collects, start) != self._writers.get(writer):
            self._writers[writer] = (collects, start)
            self._writers_dirty = True

    async def ingest_day(self, load: DayLoad, *, previous: DayState | None = None) -> None:
        """Merge one loaded day and wait until it is committed (bounded RAM).

        A changed sealed version is a revision: partitions it no longer holds
        are purged only when their generation is conclusively closed.
        """
        if previous is not None and not load.unreadable and load.version != previous.version:
            present = {p for r in load.records.values() if (p := _partition_of(r))}
            for p in previous.partitions - present:
                if await self._conclusively_closed(p):
                    self._purges.add(p)
        records = list(load.records.values())
        step = max(1, self.max_delta // 2)
        for start in range(0, max(1, len(records)), step):
            if not self._ingest(load.segments if start == 0 else [], records[start:start + step], day=load.day):
                raise IndexUnavailable("index_backlog")
            await self.drain()
        state = self._day_state(load.day)
        state.version = load.version
        unreadable = tuple(load.unreadable)
        state.pending -= set(state.segments)
        if state.pending:
            # A refused or reset group not yet listable (still being exported)
            # keeps its day visibly incomplete until a later reload absorbs it.
            unreadable = (*unreadable, BACKLOG)
        state.unreadable = unreadable
        state.imported = True
        self._dirty_days.add(load.day)
        self._wake.set()
        await self.drain()

    async def _conclusively_closed(self, p) -> bool:
        registry = self.registry
        if registry is None:
            return False
        try:
            gen, conclusive = await registry.open_generation(p[0])
        except Exception:
            return False
        return conclusive and gen != p[1]

    def history_revised(self, report) -> None:
        """Maintenance hook: days it resealed are reloaded from history."""
        for name in getattr(report, "sealed_days", ()):
            try:
                self._revised.add(date.fromisoformat(name))
            except ValueError:
                pass

    # ── persister ─────────────────────────────────────────────────────
    def _busy(self) -> bool:
        return bool(self._delta_count or self._dirty_days or self._writers_dirty or self._purges
                    or self._orphans)

    async def drain(self) -> None:
        """Wait until everything ingested so far is committed."""
        while True:
            if self._reset_pending:
                raise IndexUnavailable("index_rebuilding")
            if not self._busy():
                return
            if self.unavailable:
                raise IndexUnavailable(self.unavailable)
            self._idle.clear()
            self._wake.set()
            await self._idle.wait()

    async def persist_loop(self) -> None:
        failures = 0
        while True:
            await self._wake.wait()
            self._wake.clear()
            try:
                async with self._write:
                    if self._reset_pending:
                        continue  # only the run loop may recover a live index
                    await self._persist_once()
                failures = 0
                self.unavailable = None
            except asyncio.CancelledError:
                raise
            except IndexCorrupt:
                self.stats["persist_errors"] += 1
                self._request_rebuild()
                continue
            except Exception as exc:
                failures += 1
                code = str(exc) if isinstance(exc, (StoreError, IndexUnavailable)) else type(exc).__name__
                self.stats["persist_errors"] += 1
                self.stats["last_error"] = code
                logger.warning("analytics: persistent index write failed (%s)", code)
                if failures >= 3:
                    self.unavailable = "index_unavailable"
                self._idle.set()
                await asyncio.sleep(min(60.0, 0.5 * 2 ** min(failures, 7)))
                self._wake.set()
                continue
            if self._busy():
                self._wake.set()
            else:
                self._idle.set()

    async def _persist_once(self) -> None:
        if self._orphans:
            await self._commit([self._drop_instance(k) for k in self._orphans])
            self._orphans = []
        for p in sorted(self._purges):
            await self._purge(p)
            self._purges.discard(p)
        taken = {p: len(v) for p, v in self._delta.items()}
        days = {d: self._days[d].copy() for d in self._dirty_days if d in self._days}
        self._dirty_days.clear()
        writers = dict(self._writers) if self._writers_dirty else None
        self._writers_dirty = False
        try:
            groups = []
            for p in sorted(k for k in taken if k != INSTANCE):
                groups.append(await self._partition_group(p, [r for r, _ in self._delta[p][:taken[p]]]))
            if INSTANCE in taken:
                groups.extend(await self._instance_groups(
                    [r for r, _ in self._delta[INSTANCE][:taken[INSTANCE]]], days))
            await self._commit(groups)
            # Replay checkpoints commit after every effect they describe.
            tail = [await self._put_instance(f"i:d:{d.isoformat()}", s.encode()) for d, s in sorted(days.items())]
            if writers is not None:
                tail.append(await self._put_instance(
                    "i:w", {w: [sorted(c), s] for w, (c, s) in sorted(writers.items())}))
            await self._commit(tail)
            # Only after the day checkpoints record their cleared pending set.
            await self._clear_obligations()
        except BaseException:
            self._dirty_days.update(days)
            if writers is not None:
                self._writers_dirty = True
            raise

    def _taken(self, p, count) -> None:
        current = self._delta.get(p, [])
        self._delta_count -= min(count, len(current))
        if current[count:]:
            self._delta[p] = current[count:]
        else:
            self._delta.pop(p, None)

    async def _slots(self, p, *, shards=(), folds=(), samples=(), entries=()) -> Slots:
        """Committed rows of the named slots, read from the store (no cache)."""
        meta = self._metas.get(p)
        if meta is None:
            return Slots()
        keys = ([_pkey(p, "0o", f"{s:02x}") for s in sorted(shards) if s in meta.shards]
                + [_pkey(p, "0a", d.isoformat()) for d in sorted(folds) if d in meta.folds]
                + [_pkey(p, "0n", d.isoformat()) for d in sorted(samples) if d in meta.samples]
                + [_pkey(p, "1e", d.isoformat()) for d in sorted(entries) if d in meta.entries])
        groups = await self._read(keys)
        if set(groups) != set(keys):
            raise IndexCorrupt("slot_missing")
        return await asyncio.to_thread(_dec_slots, p, groups)

    async def _partition_group(self, p, records):
        old_meta = self._metas.get(p, PartMeta())
        shards, folds, samples = _touched_slots(records)
        slots = await self._slots(p, shards=shards, folds=folds, samples=samples, entries=folds)
        merged, meta, touched, fresh = await asyncio.to_thread(merge_partition, slots, old_meta, records)
        rows, removed, meta_parts = await asyncio.to_thread(
            encode_changes, p, merged, old_meta, meta, touched, self._meta_parts.get(p, 0))
        written = _logical_sizes(rows)
        count = len(records)

        def install():
            self._metas[p] = meta
            self._meta_parts[p] = meta_parts
            self._versions[p] = self._versions.get(p, 0) + 1
            self._sizes.setdefault(p, {}).update(written)
            if p in self._resident:
                self._apply_resident(p, records, fresh)
                self._account(p)
            self._taken(p, count)
        return rows, removed, install

    def _apply_resident(self, p, records, fresh) -> None:
        """Committed records into a resident partition, with the same rules."""
        ram = self._ram
        for record in records:
            kind = record.get("kind")
            try:
                if kind == "operation":
                    ram._ingest_operation(OpRow(record, ram._pool))
                elif kind == "admission" and record["id"] in fresh:
                    admitted = ram._pool.time(record.get("admitted_at"))
                    if merge_admission(ram._admissions.setdefault(p, {}), ram._entries.setdefault(p, {}),
                                       record, ram._pool, _admitted=admitted) is not None:
                        ram._last_admitted[p] = max(ram._last_admitted.get(p, 0.0), admitted)
                elif kind == "snapshot":
                    ram._ingest_snapshot(record)
            except Exception as exc:
                logger.warning("analytics: record not indexed (%s)", type(exc).__name__)

    async def _instance_groups(self, records, days):
        by_day: dict[date, list] = {}
        for record in records:
            moment = ts(record.get("from") if record.get("kind") == "service" else record.get("as_of"))
            if moment is not None and ts(record.get("recorded_at")) is not None:
                by_day.setdefault(datetime.fromtimestamp(moment, timezone.utc).date(), []).append(record)
        groups = []
        for day, items in sorted(by_day.items()):
            key = f"i:s:{day.isoformat()}"
            old = ServiceDay()
            if self._inst_parts.get(key):
                found = await self._read([key])
                if key not in found:
                    raise IndexCorrupt("service_missing")
                old = await asyncio.to_thread(_dec_service, found[key][1])
            new = ServiceDay(dict(old.service), dict(old.health),
                             {d: dict(v) for d, v in old.destinations.items()})
            for record in items:
                _merge_service(new, record)
            rows, removed, install = await self._put_instance(key, _enc_service(new))
            # The day directory names the committed service row; it is
            # written in the tail after this row.
            days.setdefault(day, self._day_state(day).copy()).service_parts = len(rows)

            def done(d=day, n=len(rows), installed=install, items=items):
                installed()
                self._day_state(d).service_parts = n
                self._service_version += 1
                if self._service_loaded:
                    for record in items:
                        self._apply_service(record)
            groups.append((rows, removed, done))
        count = len(records)
        groups.append(([], [], lambda: self._taken(INSTANCE, count)))
        return groups

    def _apply_service(self, record) -> None:
        if record.get("kind") == "service":
            self._ram._ingest_service(record)
        elif type(record.get("destination")) is str:
            self._ram._ingest_snapshot(record)

    async def _purge(self, p) -> None:
        """Remove every row of a conclusively closed partition."""
        meta = self._purging.get(p) or self._metas.get(p)
        if meta is not None:
            # A durable marker first: the directory keeps listing every row
            # until all of them are gone, so an interrupted purge resumes at
            # open and nothing is ever orphaned or served meanwhile.
            # The RAM inventory is kept before any write, so a refused or
            # unknown marker transaction leaves the retry everything to delete.
            self._purging[p] = meta
            if not meta.purging:
                marked = replace(meta, purging=True)
                rows = _parts(_meta_key(p), marked.encode())
                old = self._meta_parts.get(p, 1)
                await self._apply(rows, _part_keys(_meta_key(p), old) if old != len(rows) else [])
                self._meta_parts[p] = len(rows)
                meta = self._purging[p] = marked
            self._metas.pop(p, None)  # durably marked: never served from here
            for batch in _whole_batches(meta.keys(p)):
                await self._apply([], batch)
            await self._apply([], _part_keys(_meta_key(p), self._meta_parts.get(p, 1)))
        self._purging.pop(p, None)
        self._metas.pop(p, None)
        self._meta_parts.pop(p, None)
        self._sizes.pop(p, None)
        self._versions[p] = self._versions.get(p, 0) + 1
        self._drop_resident(p)
        records = self._delta.pop(p, [])
        self._delta_count -= len(records)
        for day, state in self._days.items():
            if p in state.partitions:
                state.partitions.discard(p)
                self._dirty_days.add(day)

    # ── resident cache ────────────────────────────────────────────────
    def _account(self, p) -> None:
        """Resident estimate from the partition's current stored row sizes."""
        size = sum(self._sizes.get(p, {}).values()) * RESIDENT_FACTOR
        self._resident_size += size - self._resident.get(p, 0)
        self._resident[p] = size
        self._shrink()

    def _drop_resident(self, p) -> None:
        size = self._resident.pop(p, None)
        if size is None:
            return
        self._resident_size -= size
        ram = self._ram
        for store in (ram._ops, ram._admissions, ram._entries, ram._snapshots, ram._last_admitted):
            store.pop(p, None)
        ram._snapshots.pop((*p, SOURCE), None)

    def _shrink(self) -> None:
        for p in list(self._resident):
            if self._resident_size <= self.resident_bytes:
                return
            if not self._pins.get(p):
                self._drop_resident(p)
                self.stats["resident_evictions"] += 1

    async def _make_resident(self, p) -> None:
        epoch = self.projection_epoch
        while epoch == self.projection_epoch and p in self._metas and p not in self._resident:
            load = self._loading.get(p)
            if load is None or load.task.done():  # done: cancelled before its first step
                load = self._loading[p] = _ResidentLoad()
                load.task = asyncio.ensure_future(self._load_partition(p, load))
            # Never finished here, so this really suspends: awaiting a done
            # future does not yield, and this loop would starve the event loop.
            reader = asyncio.shield(load.task)
            load.readers.append(reader)
            await reader
        if epoch == self.projection_epoch and p in self._resident:
            self._resident.move_to_end(p)

    async def _load_partition(self, p, load) -> None:
        """Read a cold partition once for all its readers; none of them owns the work.

        It leaves ``_loading`` and publishes in the step that ends the decode:
        no reader can find it finished, or the partition decoded but unpublished.
        """
        version = self._versions.get(p, 0)
        try:
            ops, folds, entries, snaps, srcs, size = await self._decode_partition(p)
        except Exception as exc:
            if not load.abandoned():
                raise
            logger.warning("analytics: abandoned partition load failed (%s)", type(exc).__name__)
            return  # nobody to answer: the next read retries and reports it
        finally:
            current = self._loading.get(p) is load
            if current:
                del self._loading[p]
        if not current or load.abandoned():
            return  # the projection changed or every reader is gone
        if self._versions.get(p, 0) != version or p in self._resident or p not in self._metas:
            return  # a commit or purge replaced it while reading: its readers load again
        ram, meta = self._ram, self._metas[p]
        ram._ops[p], ram._admissions[p], ram._entries[p], ram._snapshots[p] = ops, folds, entries, snaps
        if srcs:
            ram._snapshots[(*p, SOURCE)] = srcs
        if folds and meta.last is not None:
            ram._last_admitted[p] = meta.last
        self._sizes[p] = size
        self._resident[p] = 0
        self._account(p)
        self.stats["resident_loads"] += 1
        self._shrink()
        self._schedule_pack()

    async def _decode_partition(self, p):
        prefix = _pkey(p, "")
        rows = await self._rows(prefix, prefix[:-1] + ";")
        size = _logical_sizes([(r.key, r.payload) for r in rows])

        def decode():
            slots = _dec_slots(p, _assemble(rows))
            return (*_resident(slots, None), size)
        return await asyncio.to_thread(decode)

    def _schedule_pack(self) -> None:
        # Background compaction with the RAM index's own immutable chunks.
        if self._packing is None or self._packing.done():
            self._packing = asyncio.ensure_future(self._ram.pack())

    async def _load_service(self) -> None:
        epoch = self.projection_epoch
        while epoch == self.projection_epoch and not self._service_loaded:
            version = self._service_version
            keys = sorted(k for k, n in self._inst_parts.items() if k.startswith("i:s:") and n)
            found = await self._read(keys)
            if set(found) != set(keys):
                raise IndexCorrupt("service_missing")
            days = await asyncio.to_thread(lambda: [_dec_service(found[k][1]) for k in keys])
            if (epoch == self.projection_epoch and self._service_version == version
                    and not self._service_loaded):
                self._publish_service(days)
                return
            # A service commit landed while reading: retry on the same projection.

    def _publish_service(self, days) -> None:
        ram = self._ram
        for day in days:
            ram._service.update(day.service)
            ram._health.update(day.health)
            for dest, samples in day.destinations.items():
                ram._destinations.setdefault(dest, {}).update(samples)
        self._service_loaded = True

    # ── retention ─────────────────────────────────────────────────────
    async def evict(self, now: datetime) -> None:
        """Reclaim expired rows; reads evict the resident cache by the same rule."""
        first = self.cutoff_day(now)
        limit = day_start(first).timestamp()
        await self.drain()
        async with self._write:
            groups = []
            for day in sorted(d for d in self._days if d < first):
                # One transaction per day: its checkpoint and service row go together.
                _, drop_day, done_day = self._drop_instance(f"i:d:{day.isoformat()}")
                _, drop_service, done_service = self._drop_instance(f"i:s:{day.isoformat()}")
                groups.append(([], drop_day + drop_service,
                               lambda d=day, a=done_day, b=done_service: (a(), b(), self._days.pop(d, None))))
            for p, meta in sorted(self._metas.items()):
                groups.extend(await self._evict_partition(p, meta, first, limit))
            await self._commit(groups)
            retained = {s[1] for d, st in self._days.items() for s in st.segments.values()}
            for writer, (_, start) in list(self._writers.items()):
                if writer not in retained and (start is None or start < limit):
                    del self._writers[writer]
                    self._writers_dirty = True
            if self._writers_dirty:
                writers = {w: [sorted(c), s] for w, (c, s) in sorted(self._writers.items())}
                await self._commit([await self._put_instance("i:w", writers)])
                self._writers_dirty = False
            self._evicted_day = first

    async def _evict_partition(self, p, meta, first, limit):
        new = replace(meta, folds={d: n for d, n in meta.folds.items() if d >= first},
                      samples={d: n for d, n in meta.samples.items() if d >= first},
                      entries={d: n for d, n in meta.entries.items() if d >= first},
                      shards=dict(meta.shards))
        removed, rows = [], []
        for kind, old, kept in (("0a", meta.folds, new.folds), ("0n", meta.samples, new.samples),
                                ("1e", meta.entries, new.entries)):
            for d, n in old.items():
                if d not in kept:
                    removed += _part_keys(_pkey(p, kind, d.isoformat()), n)
        stale = sorted(s for s, (_, oldest) in meta.shards.items() if oldest is not None and oldest < limit)
        if not removed and not stale:
            return []
        slots = await self._slots(p, shards=stale)
        for shard in stale:
            # The RAM index's age rule: an operation leaves with its winner.
            kept = {k: r for k, r in slots.shards.get(shard, {}).items() if row_time(r, T_RECORDED) >= limit}
            key = _pkey(p, "0o", f"{shard:02x}")
            count = meta.shards[shard][0]
            if kept:
                parts = await asyncio.to_thread(_parts, key, _sorted_rows(kept))
                if count != len(parts):
                    removed += _part_keys(key, count)
                rows += parts
                new.shards[shard] = (len(parts), min(row_time(r, T_RECORDED) for r in kept.values()))
            else:
                removed += _part_keys(key, count)
                new.shards.pop(shard, None)
        old_parts = self._meta_parts.get(p, 1)
        if new.empty():
            removed += _part_keys(_meta_key(p), old_parts)
            meta_parts = 0
        else:
            meta_rows = _parts(_meta_key(p), new.encode())
            if old_parts != len(meta_rows):
                removed += _part_keys(_meta_key(p), old_parts)
            rows += meta_rows
            meta_parts = len(meta_rows)

        written = _logical_sizes(rows)
        gone = {k.rpartition("#")[0] for k in removed} - set(written)

        def install():
            self._versions[p] = self._versions.get(p, 0) + 1
            if meta_parts:
                self._metas[p], self._meta_parts[p] = new, meta_parts
                sizes = self._sizes.setdefault(p, {})
                for key in gone:
                    sizes.pop(key, None)
                sizes.update(written)
                if p in self._resident:
                    self._account(p)
            else:
                self._metas.pop(p, None)
                self._meta_parts.pop(p, None)
                self._sizes.pop(p, None)
                self._drop_resident(p)
        if len(rows) + len(removed) <= MAX_BATCH:
            return [(rows, removed, install)]
        # A very large partition: whole expired values first (each complete in
        # one transaction), then the rewrite with the old parts it replaces.
        rewritten = {k.rpartition("#")[0] for k, _ in rows}
        with_rows = [k for k in removed if k.rpartition("#")[0] in rewritten]
        others = [k for k in removed if k.rpartition("#")[0] not in rewritten]
        return ([([], batch, lambda: None) for batch in _whole_batches(others)]
                + [(rows, with_rows, install)])

    # ── catch-up, import and refresh ──────────────────────────────────
    async def catch_up(self, storage, cache, clock) -> None:
        """Import absent days; otherwise replay only what history changed."""
        now = clock()
        first, last = self.cutoff_day(now), now.date()
        if self._evicted_day != first:
            await self.evict(now)
        day = first
        while day <= last:
            state = self._days.get(day)
            if state is None or not state.imported:
                self.stats["import_days"] += 1
                await self.ingest_day(await load_day(storage, cache, day), previous=state)
            elif state.unreadable or day in self._revised:
                self._revised.discard(day)
                self.stats["reloaded_days"] += 1
                await self.ingest_day(await load_day(storage, cache, day), previous=state)
            else:
                await self._refresh_day(storage, cache, day, state)
            day += timedelta(days=1)

    async def warm(self, storage, cache, clock) -> None:
        """The RAM index's warm-up counterpart: idempotent catch-up, then ready."""
        if not self._opened:
            await self.open()
        epoch = self.projection_epoch
        await self.catch_up(storage, cache, clock)
        self.ready = not self._reset_pending and epoch == self.projection_epoch

    async def pack(self, *, force=True) -> None:
        """The RAM index's compaction counterpart: commit what is pending."""
        await self.drain()
        await self._ram.pack(force=force)

    async def _refresh_day(self, storage, cache, day, state) -> None:
        """One version LIST and one segment LIST; GET only new segments."""
        self.stats["refreshed_days"] += 1
        key = day_key(day)
        for _ in range(3):
            before = cache.version(key)
            try:
                versions = await day_versions(storage, day)
            except Exception:
                break
            newest = versions[0][0] if versions else None
            if newest != state.version:
                break  # a seal or purge revised the day
            residual = await load_segment_day(storage, day, skip=frozenset(state.segments))
            after = cache.version(key)
            if before == after and after[1] == 0:
                if residual.unreadable:
                    break
                if (residual.records or residual.segments) and not self._ingest(
                        residual.segments, list(residual.records.values()), day=day):
                    raise IndexUnavailable("index_backlog")
                await self.drain()
                return
        self.stats["reloaded_days"] += 1
        await self.ingest_day(await load_day(storage, cache, day), previous=state)

    async def run(self, storage, cache, clock) -> None:
        """Open, catch up, then keep retention and revised days current."""
        persister = asyncio.ensure_future(self.persist_loop())
        try:
            while True:
                self._attention.clear()
                try:
                    if not self._opened:
                        await self.open()
                    if self._reset_pending:
                        await self.rebuild()
                    if self.ready:
                        await self.refresh(storage, cache, clock)
                    else:
                        await self.warm(storage, cache, clock)
                except asyncio.CancelledError:
                    raise
                except IndexCorrupt:
                    if self._opened:
                        self._request_rebuild()
                    else:
                        self.unavailable = "index_unavailable"
                        logger.warning("analytics: persistent index could not open corrupt state")
                except StoreError as exc:
                    # Persisted state is not usable: reads fail closed.
                    self.unavailable = "index_unavailable"
                    logger.warning("analytics: persistent index unavailable (%s)", str(exc) or "store_error")
                except Exception as exc:
                    logger.warning("analytics: persistent index catch-up failed (%s)", type(exc).__name__)
                try:
                    await asyncio.wait_for(self._attention.wait(), RETRY_SECONDS)
                except asyncio.TimeoutError:
                    pass
        finally:
            persister.cancel()
            try:
                await persister
            except BaseException:
                pass

    async def refresh(self, storage, cache, clock) -> None:
        """Retention, revised and unreadable days (the RAM index's retry loop)."""
        now = clock()
        if self._evicted_day != self.cutoff_day(now):
            await self.evict(now)
        for day in sorted(d for d, s in self._days.items()
                          if d >= self.cutoff_day(now)
                          and (s.unreadable or d in self._revised or s.pending)):
            self._revised.discard(day)
            self.stats["reloaded_days"] += 1
            await self.ingest_day(await load_day(storage, cache, day), previous=self._days[day])

    # ── read side ─────────────────────────────────────────────────────
    def positive_inventory_spaces(self, now) -> set:
        """Restart invalidation hints from resident metas plus the delta."""
        cutoff = now.timestamp()
        limit = day_start(self.cutoff_day(now)).timestamp()
        latest = {}

        def offer(p, moment, recorded, available):
            if (moment is None or recorded is None or moment > cutoff or recorded > cutoff
                    or moment < limit):
                return
            prior = latest.get(p)
            if prior is None or (moment, recorded) >= prior[:2]:
                latest[p] = (moment, recorded, available)
        for p, meta in self._metas.items():
            for moment, recorded, available in meta.arch:
                offer(p, moment, recorded, available)
        for p, records in self._delta.items():
            if p != INSTANCE:
                for r, _ in records:
                    if r.get("kind") == "snapshot" and "archive_inventory_available" in r:
                        offer(p, ts(r.get("as_of")), ts(r.get("recorded_at")),
                              r["archive_inventory_available"] is True)
        return {p[0] for p, value in latest.items() if value[2]}

    def _retention_due(self, cutoff) -> bool:
        return self._ram_cutoff != cutoff or (self._evicted_day != cutoff and
                                              self._ram_loads != self.stats["resident_loads"])

    async def prepare(self, partitions, *, admin: bool, edge_hours=(), extra_hours=(), now=None):
        """Make the needed partitions resident and pin them; the handle builds the view."""
        if self.unavailable:
            raise IndexUnavailable(self.unavailable)
        epoch = self.projection_epoch
        self._check_read_epoch(epoch)
        parts = [tuple(p) for p in partitions]
        handle = _Handle(self, parts, admin)
        try:
            moment = now or datetime.now(timezone.utc)
            cutoff = self.cutoff_day(moment)
            for p in parts:
                handle.pin(p)
                await self._make_resident(p)
                self._check_read_epoch(epoch)
            if admin:
                await self._load_service()
                self._check_read_epoch(epoch)
            # The resident cache follows the store's age rule. Rows loaded
            # before the store's own eviction ran are evicted here as well,
            # even when the request that loaded them was cancelled meanwhile.
            if self._retention_due(cutoff):
                async with self._retaining:  # one pass at a time: it covers those waiting
                    self._check_read_epoch(epoch)
                    if self._retention_due(cutoff):
                        loads = self.stats["resident_loads"]
                        await self._ram.evict_async(moment)
                        self._check_read_epoch(epoch)
                        self._ram_cutoff, self._ram_loads = cutoff, loads
        except StoreError as exc:
            handle.release()
            raise IndexUnavailable(str(exc) or "index_unavailable") from None
        except IndexCorrupt:
            handle.release()
            if self.projection_epoch == epoch:
                self._request_rebuild()
            raise IndexUnavailable("index_rebuilding") from None
        except BaseException:
            handle.release()
            raise
        return handle

    def _check_read_epoch(self, epoch: int) -> None:
        if not self.ready or self.projection_epoch != epoch:
            raise IndexUnavailable("index_rebuilding")


class _Handle:
    """Pinned resident partitions of one request; :meth:`view` is synchronous."""

    def __init__(self, index: PersistentIndex, parts, admin):
        self.index, self.parts, self.admin = index, parts, admin
        self._pinned = []

    def pin(self, p) -> None:
        self.index._pins[p] = self.index._pins.get(p, 0) + 1
        self._pinned.append(p)

    def release(self) -> None:
        index = self.index
        for p in self._pinned:
            index._pins[p] -= 1
            if not index._pins[p]:
                del index._pins[p]
        self._pinned = []
        index._shrink()

    def entries_snapshot(self, partition):
        """Resident committed admission entries of a pinned partition (#2159).

        Fresh delta records are not in it: the view's edge hours carry them.
        """
        if partition in self.index._metas and partition not in self.index._resident:
            raise LookupError("partition not prepared")
        return self.index._ram.entries_snapshot(partition)

    def view(self, *, as_of: datetime, edge_hours=()):
        """``resident committed ⊕ delta`` at this instant (event loop, no I/O)."""
        index = self.index
        for p in self.parts:
            if p in index._metas and p not in index._resident:
                raise LookupError("partition not prepared")
        if self.admin and not index._service_loaded and any(
                k.startswith("i:s:") and n for k, n in index._inst_parts.items()):
            raise LookupError("service not prepared")
        view = index._ram.view(self.parts, admin=self.admin, edge_hours=edge_hours)
        first = index.cutoff_day(as_of)
        view.segments = [s for d, st in index._days.items() if d >= first for s in st.segments.values()]
        view.unreadable = {d: st.unreadable for d, st in index._days.items() if d >= first and st.unreadable}
        view.collects = {w: c for w, (c, _) in index._writers.items()}
        view.starts = {w: s for w, (_, s) in index._writers.items() if s is not None}
        seen = set()
        # Fresh delta records join the request's own copies (the overlay
        # rule); replays wait for their deduplicating commit.
        for p in self.parts:
            for record, replay in index._delta.get(p, ()):
                if replay:
                    continue
                kind = record.get("kind")
                try:
                    if kind == "operation":
                        row = OpRow(record)
                        if row_time(row, T_RECORDED) is not None:
                            merge_operation(view.ops.setdefault(p, {}), row)
                    elif kind == "admission":
                        admitted = merge_admission(view.admissions.setdefault(p, {}),
                                                   view.entries.setdefault(p, {}), record)
                        if admitted is not None:
                            seen.add(record["id"])
                            view.last_admitted[p] = max(view.last_admitted.get(p, 0.0), admitted)
                    elif kind == "snapshot":
                        merge_snapshot(view.snapshots.setdefault(p, {}), record)
                        if "archive_inventory_available" in record:
                            target = view.sources.setdefault(p, {}).setdefault(SOURCE, {})
                            merge_snapshot(target, record)
                except Exception:
                    continue  # the RAM index skips the same malformed record
        if self.admin:
            for record, replay in index._delta.get(INSTANCE, ()):
                if replay:
                    continue
                if record.get("kind") == "service":
                    start, end = ts(record.get("from")), ts(record.get("to"))
                    if start is not None and end is not None and type(record.get("paths")) is dict:
                        view.service.append((start, end, record["writer"], record["paths"]))
                    elif start is not None and type(record.get("dependencies")) is dict:
                        view.health.append((start, record["dependencies"]))
                elif type(record.get("destination")) is str:
                    merge_snapshot(view.destinations.setdefault(record["destination"], {}), record)
        view.admission_seen = lambda admitted, record_id, upto=None: record_id in seen
        return view


def _whole_batches(keys):
    """≤100-key batches that never split one logical value's parts."""
    groups = {}
    for key in keys:
        groups.setdefault(key.rpartition("#")[0], []).append(key)
    batch = []
    for parts in groups.values():
        if len(parts) > MAX_BATCH:
            raise IndexUnavailable("index_value_too_large")
        if len(batch) + len(parts) > MAX_BATCH:
            yield batch
            batch = []
        batch += parts
    if batch:
        yield batch


def _logical_sizes(rows) -> dict:
    """Stored bytes per logical key of (part key, payload) rows."""
    sizes = {}
    for key, payload in rows:
        logical = key.rpartition("#")[0]
        sizes[logical] = sizes.get(logical, 0) + len(payload)
    return sizes


def _merge_service(day: ServiceDay, record) -> None:
    if record.get("kind") == "service":
        start, end = ts(record.get("from")), ts(record.get("to"))
        if start is None or end is None:
            return
        if type(record.get("paths")) is dict:
            day.service[record["id"]] = (start, end, record["writer"], record["paths"])
        elif type(record.get("dependencies")) is dict:
            day.health[record["id"]] = (start, record["dependencies"])
    elif type(record.get("destination")) is str:
        merge_snapshot(day.destinations.setdefault(record["destination"], {}), record)


def _decode_instance(rows):
    days, metas, writers, meta_parts, inst_parts = {}, {}, {}, {}, {}
    # Service rows are decoded lazily for administrator reads; count only.
    for row in rows:
        if row.key.startswith("i:s:"):
            key, _, suffix = row.key.rpartition("#")
            try:
                inst_parts[key] = int(suffix.split(".")[0])
            except ValueError:
                raise IndexCorrupt("part_key") from None
    groups = _assemble([r for r in rows if not r.key.startswith("i:s:")])
    for key, (count, value, _) in groups.items():
        if key.startswith("i:d:"):
            days[_day(key[4:])] = DayState.decode(value)
            inst_parts[key] = count
        elif key.startswith("i:p:"):
            space, _, gen = key[4:].partition(":")
            if not SPACE_ID_RE.fullmatch(space) or not GEN_RE.fullmatch(gen):
                raise IndexCorrupt("partition")
            metas[(space, gen)] = PartMeta.decode(value)
            meta_parts[(space, gen)] = count
        elif key == "i:w":
            if type(value) is not dict:
                raise IndexCorrupt("writers")
            for writer, item in value.items():
                if type(item) is not list or len(item) != 2 or type(item[0]) is not list:
                    raise IndexCorrupt("writers")
                writers[writer] = (frozenset(item[0]), _time(item[1]))
            inst_parts[key] = count
        else:
            raise IndexCorrupt("instance")
    for day, state in days.items():
        if state.service_parts != inst_parts.get(f"i:s:{day.isoformat()}", 0):
            raise IndexCorrupt("service_directory")
    return days, metas, writers, meta_parts, inst_parts
