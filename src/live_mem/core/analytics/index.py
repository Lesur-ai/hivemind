# -*- coding: utf-8 -*-
"""Derived in-memory read index of analytics records (#697, contract §9).

The index is permission-independent and never authoritative: it folds the
records of ``_system/analytics/v1/`` into compact structures so a read needs
no analytics storage call. It is fed synchronously by the writer when a
segment is formed and, at startup, by a background warm-up of the retained
days. Ingestion is idempotent: segments are unioned by key, admissions
deduplicated by record id and operations resolved by the winner rule (§6.5).

Since OP5 (#1491) production serves :class:`~.persistent.PersistentIndex`,
which reuses these merge rules over the operational store. This resident
index remains the raw-history reference of the equivalence oracles and the
qualification harness.

Thread safety: values are never mutated in place, only replaced, so a read can
take shallow copies on the event loop and aggregate them in a worker thread.
"""

from __future__ import annotations

import asyncio
import logging
import marshal
import math
import struct
import threading
import zlib
import sys
from collections import OrderedDict
from collections.abc import Mapping, MutableMapping
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from types import MappingProxyType

from .records import (
    COLLECTION_DOMAINS,
    OPERATION_FAMILIES,
    TERMINAL_STATES,
    _COMMON_FIELDS,
    _OPERATION_FIELDS,
    parse_time,
    stable_agent_id,
)
from .store import DayLoad, day_start, load_day
from .coverage import compact_segment

logger = logging.getLogger("live_mem.analytics")

INGEST_CHUNK = 64
RETRY_SECONDS = 300
# A cursor older than this is refused, so a replaced revision is only needed
# while it is younger: older ones are pruned to bound memory.
CURSOR_TTL = timedelta(hours=1)
HOUR = 3600
# Distinct agent labels kept per space-hour; beyond it the hour reports an
# overflow and the active-agent count is null rather than a wrong number.
MAX_AGENTS_PER_HOUR = 256
_OP_FIELDS = _COMMON_FIELDS | _OPERATION_FIELDS
_intern = sys.intern


class CompactMap(Mapping):
    """An immutable scalar mapping with a shared field layout.

    Index rows repeat a handful of measure/gauge schemas. A values tuple
    avoids a dictionary and fresh key strings for every retained sample.
    Unknown non-scalar extensions keep their ordinary copied representation.
    """

    __slots__ = ("_keys", "_values")

    def __init__(self, keys, values):
        self._keys, self._values = keys, values

    def __iter__(self):
        return iter(self._keys)

    def __len__(self):
        return len(self._keys)

    def __getitem__(self, key):
        try:
            return self._values[self._keys.index(key)]
        except ValueError:
            raise KeyError(key) from None

    def get(self, key, default=None):
        try:
            return self._values[self._keys.index(key)]
        except ValueError:
            return default


class ValuePool:
    """Bounded, index-owned sharing; never globally intern caller labels."""

    LIMIT = 512
    METADATA_LIMIT = 16384
    TIME_LIMIT = 4096

    def __init__(self):
        self.labels = OrderedDict()
        self.immutable = OrderedDict()
        self.metadata = OrderedDict()
        self.times = OrderedDict()

    def time(self, value):
        """Bounded reuse of parsed UTC instants; invalid inputs stay unknown."""
        if type(value) is not str or not 10 <= len(value) <= 40:
            return None
        try:
            return self.times[value]
        except KeyError:
            found = ts(value)
            self.times[value] = found
            if len(self.times) > self.TIME_LIMIT:
                self.times.popitem(last=False)
            return found

    @staticmethod
    def _share(cache, value, limit=None):
        try:
            found = cache[value]
        except KeyError:
            cache[value] = value
            if len(cache) > (ValuePool.LIMIT if limit is None else limit):
                cache.popitem(last=False)
            return value
        cache.move_to_end(value)
        return found

    def label(self, value):
        return self._share(self.labels, value) if type(value) is str else value

    def identifier(self, value):
        return self._share(self.labels, value) if type(value) is bytes else value

    @staticmethod
    def immutable_shareable(value):
        # Only canonical shapes have type-preserving Python equality. Legacy
        # numeric labels must stay owned, not alias bool/int/float candidates.
        if type(value) is frozenset:
            return all(type(item) in (str, bytes) for item in value)
        if type(value) is tuple:
            return all(type(item) is str for item in value) or all(
                type(pair) is tuple and len(pair) == 2
                and type(pair[0]) is str and type(pair[1]) is int for pair in value)
        return False

    def share(self, value):
        # Large, usually unique agent sets belong only to their folds. Keeping
        # them as reuse candidates would turn a small LRU into a large reservoir.
        if len(value) > 32 or not self.immutable_shareable(value):
            return value
        return self._share(self.immutable, value)

    @staticmethod
    def metadata_shareable(value):
        # Python equality aliases bool/float/int values. Optional legacy fields
        # are not all typed on read; decline sharing rather than coercing them.
        return all(v is None or type(v) is str or type(v) is int for v in value)

    def share_metadata(self, value):
        if not self.metadata_shareable(value):
            return deepcopy(value)
        return self._share(self.metadata, value, limit=self.METADATA_LIMIT)

    def mapping(self, values):
        if any(type(v) not in (str, int, float, bool, type(None)) for v in values.values()):
            return deepcopy(values)
        keys = self.share(tuple(self.label(k) for k in sorted(values)))
        return CompactMap(keys, tuple(self.label(values[k]) for k in keys))



_OP_NAMES = tuple(sorted(OPERATION_FAMILIES))


def _packed_key(kind, key):
    if kind == "ops" and type(key) is not bytes:
        return bytes([_OP_NAMES.index(key[0])]) + key[1].encode("utf-8", errors="surrogatepass")
    return key


def _logical_key(kind, key):
    return (_OP_NAMES[key[0]], key[1:].decode("utf-8", errors="surrogatepass")) if kind == "ops" else key



class LayoutRegistry:
    """Bounded process-local schemas only; rows keep immutable numeric ids.

    Mutable lookup dictionaries never enter a row tuple: CPython cannot
    untrack a tuple containing a mutable container even when it is scalar.
    Every index references this registry for complete memory accounting.
    """
    __slots__ = ("by_names", "layouts", "_lock")
    LIMIT = 512

    def __init__(self):
        self.by_names = {(): 0}
        self.layouts = [((), {})]
        self._lock = threading.Lock()

    def register(self, names):
        found = self.by_names.get(names)
        if found is not None:
            return found
        if len(names) > 32 or any(type(k) is not str or len(k) > 64 for k in names):
            return names  # preserve extensions without retaining a huge schema
        with self._lock:
            found = self.by_names.get(names)
            if found is not None:
                return found
            if len(self.layouts) >= self.LIMIT:
                return names  # exact tuple fallback, no eviction/id reuse
            found = len(self.layouts)
            self.layouts.append((names, dict(zip(names, range(len(names))))))
            self.by_names[names] = found
            return found


LAYOUT_REGISTRY = LayoutRegistry()

# Native immutable tuples become untracked by CPython's ordinary GC. They
# contain only exact scalar values and other immutable tuples/bytes.
META, OP, REV, TIMES, LAYOUT, VALUES, HISTORY = range(7)
_META_NAMES = ("space", "gen", "family", "state", "writer", "origin", "channel",
               "requested_by", "parent", "error", "reason", "attempts", "destination")
(M_SPACE, M_GEN, M_FAMILY, M_STATE, M_WRITER, M_ORIGIN, M_CHANNEL,
 M_REQUESTED_BY, M_PARENT, M_ERROR, M_REASON, M_ATTEMPTS, M_DESTINATION) = range(13)
_TIME_NAMES = ("recorded", "queued", "started", "finished")
T_RECORDED, T_QUEUED, T_STARTED, T_FINISHED = 0, 8, 16, 24
_TIME_STRUCT = struct.Struct("<4d")


def _row_tuple(row, pool=None):
    if type(row) is tuple:
        return row
    if pool is None and hasattr(row, "_tuple"):
        return row._tuple
    meta = tuple(getattr(row, name) for name in _META_NAMES)
    names = tuple(row.measures or ())
    if pool:
        meta = pool.share_metadata(meta)
    layout = LAYOUT_REGISTRY.register(names)
    values = tuple(row.measures[k] for k in names)
    times = _TIME_STRUCT.pack(*(math.nan if (v := getattr(row, name)) is None else v
                                for name in _TIME_NAMES))
    return (meta, row.op, row.rev, times, layout, values,
            tuple(_row_tuple(r, pool) for r in row.history))


def row_time(row, offset):
    value = struct.unpack_from("<d", row[TIMES], offset)[0]
    return None if math.isnan(value) else value


def row_terminal(row):
    return row[META][M_STATE] in TERMINAL_STATES


def row_key(row):
    return row_terminal(row), row[REV], row_time(row, T_RECORDED)


def measure_get(row, name, default=None):
    layout = row[LAYOUT]
    if type(layout) is int:
        position = LAYOUT_REGISTRY.layouts[layout][1].get(name)
        return default if position is None else row[VALUES][position]
    try:
        return row[VALUES][layout.index(name)]
    except ValueError:
        return default


def row_measures(row):
    layout = row[LAYOUT]
    names = LAYOUT_REGISTRY.layouts[layout][0] if type(layout) is int else layout
    return dict(zip(names, row[VALUES]))


def replace_row(row, **changes):
    if type(row) is not tuple:
        return row.replaced(**changes)
    meta = row[META]
    if any(name in _META_NAMES for name in changes):
        updated = list(meta)
        for name, value in changes.items():
            if name in _META_NAMES:
                updated[_META_NAMES.index(name)] = value
        meta = tuple(updated)
    times = row[TIMES]
    if any(name in _TIME_NAMES for name in changes):
        updated = list(_TIME_STRUCT.unpack(times))
        for name, value in changes.items():
            if name in _TIME_NAMES:
                updated[_TIME_NAMES.index(name)] = math.nan if value is None else value
        times = _TIME_STRUCT.pack(*updated)
    layout, values = row[LAYOUT], row[VALUES]
    if "measures" in changes:
        measures = changes["measures"] or {}
        layout, values = LAYOUT_REGISTRY.register(tuple(measures)), tuple(measures.values())
    history = row[HISTORY]
    if "history" in changes:
        history = tuple(_row_tuple(r) for r in changes["history"])
    return (meta, changes.get("op", row[OP]), changes.get("rev", row[REV]),
            times, layout, values, history)



class OperationBlock(Mapping):
    """Immutable keys and native row tuples; no per-read expansion."""
    __slots__ = ("_keys", "_rows")

    def __init__(self, values):
        self._keys = tuple(values)
        self._rows = tuple(_row_tuple(r) for r in values.values())

    def __getitem__(self, key):
        try:
            return self._rows[self._keys.index(key)]
        except ValueError:
            raise KeyError(key) from None

    def __iter__(self):
        return iter(self._keys)

    def __len__(self):
        return len(self._keys)

    def items(self):
        return zip(self._keys, self._rows)

    def values(self):
        return iter(self._rows)


def _pack_value(kind, value):
    if kind == "admissions":
        return (value.count, value.bytes, value.categories, value.agents, value.agents_overflow,
                value.agent_counts, value.unknown_agents, value.native_labels)
    if kind == "snapshots":
        return value[0], dict(value[1])
    return value


def _unpack_value(kind, value):
    if kind == "admissions":
        return AdmissionFold(*value)
    return value


def _unpack_block(kind, blob):
    if isinstance(blob, OperationBlock):
        return blob
    # Only bytes produced in this process; no persisted/untrusted marshal.
    return {k: _unpack_value(kind, v) for k, v in marshal.loads(
        zlib.decompress(blob), allow_code=False).items()}


class PartitionView(MutableMapping):
    """Request-owned lazy materialisation of an immutable chunk snapshot."""

    def __init__(self, kind, blocks, owners, tail, fields):
        self.kind, self.blocks, self.owners, self.tail = kind, blocks, owners, tail
        self.fields = fields
        self._data, self._decoded = None, {}

    def block(self, i):
        if i not in self._decoded:
            self._decoded[i] = _unpack_block(self.kind, self.blocks[i])
        return self._decoded[i]

    def materialize(self):
        if self._data is None:
            data = {}
            for i, block in enumerate(self.blocks):
                data.update((k, v) for k, v in self.block(i).items()
                            if self.owners.get(k) == i)
            data.update(self.tail)
            self._data = data
        return self._data

    def __getitem__(self, key):
        key = _packed_key(self.kind, key)
        if self._data is not None:
            return self._data[key]
        if key in self.tail:
            return self.tail[key]
        return self.block(self.owners[key])[key]

    def __setitem__(self, key, value):
        key = _packed_key(self.kind, key)
        self.materialize()[key] = value
        if self.kind == "snapshots":
            self.fields = self.fields.union(value[1])

    def __delitem__(self, key):
        key = _packed_key(self.kind, key)
        del self.materialize()[key]

    def __iter__(self):
        return (_logical_key(self.kind, k) for k in (
            self._data if self._data is not None else self.owners.keys() | self.tail.keys()))

    def __len__(self):
        return len(self._data) if self._data is not None else len(self.owners.keys() | self.tail.keys())

    def items(self):
        if self.kind == "admissions" and self._data is None:
            return self._stream_items()
        return ((_logical_key(self.kind, k), v) for k, v in self.materialize().items())

    def _stream_items(self):
        for i, blob in enumerate(self.blocks):
            for key, value in _unpack_block(self.kind, blob).items():
                if self.owners.get(key) == i and key not in self.tail:
                    yield key, value
        yield from self.tail.items()

    def items_between(self, start, end):
        """Admission hours in a range, without decoding unrelated retained days.

        Owners and blocks are immutable snapshot references. An overlapping
        block is decoded once; tail replacements still win over its old rows.
        """
        if self._data is not None:
            yield from ((h, f) for h, f in self._data.items() if start <= h < end)
            return
        needed = {i for h, i in self.owners.items() if start <= h < end and h not in self.tail}
        for i in sorted(needed):
            for h, fold in _unpack_block(self.kind, self.blocks[i]).items():
                if start <= h < end and self.owners.get(h) == i and h not in self.tail:
                    yield h, fold
        yield from ((h, f) for h, f in self.tail.items() if start <= h < end)

    def values(self):
        if self._data is not None:
            return self._data.values()
        return self._stream_values()

    def _stream_values(self):
        # Resolve consumes values only. Do not retain decoded identity keys or
        # whole-block dictionaries for the lifetime of a large request.
        for i, blob in enumerate(self.blocks):
            block = self._decoded.get(i)
            if block is None:
                block = _unpack_block(self.kind, blob)
            for key, value in block.items():
                if self.owners.get(key) == i and key not in self.tail:
                    yield value
        yield from self.tail.values()


def _encode_block(kind, values):
    """Encode an owned snapshot only; never receive or mutate a live index."""
    return (OperationBlock(values) if kind == "ops" else
            zlib.compress(marshal.dumps({k: _pack_value(kind, v)
                                         for k, v in values.items()}, 4), level=1))


def _encode_blocks(kind, snapshots):
    return [_encode_block(kind, values) for values in snapshots]


_ID_SEQUENCE = struct.Struct("<Q")
_ID_ROW_BYTES = 16 + _ID_SEQUENCE.size


def _encode_admission_ids(snapshots):
    """Exact sorted digests/sequences, not a probabilistic dedup filter."""
    blobs = []
    for raw, tail in snapshots:
        values = {raw[i:i + 16]: _ID_SEQUENCE.unpack_from(raw, i + 16)[0]
                  for i in range(0, len(raw), _ID_ROW_BYTES)}
        values.update(tail)
        blobs.append(b"".join(key + _ID_SEQUENCE.pack(sequence)
                              for key, sequence in sorted(values.items())))
    return blobs


class AdmissionIds:
    """Process-local exact membership with a compact immutable base and tail.

    A sequence is retained for every digest: an old request's overlay must
    never mistake an admission ingested later for one in its own snapshot.
    """
    __slots__ = ("raw", "tail", "token")

    def __init__(self):
        self.raw, self.tail, self.token = b"", {}, None

    def _base_get(self, key, default=None):
        lo, hi, raw = 0, len(self.raw) // _ID_ROW_BYTES, self.raw
        while lo < hi:
            mid = (lo + hi) // 2
            offset = mid * _ID_ROW_BYTES
            found = raw[offset:offset + 16]
            if found < key:
                lo = mid + 1
            elif found > key:
                hi = mid
            else:
                return _ID_SEQUENCE.unpack_from(raw, offset + 16)[0]
        return default

    def get(self, key, default=None):
        sequence = self.tail.get(key)
        return sequence if sequence is not None else self._base_get(key, default)

    def __contains__(self, key):
        return key in self.tail or bool(self.raw and self._base_get(key) is not None)

    def __setitem__(self, key, sequence):
        self.tail[key] = sequence

    def prepare(self):
        self.token = object()
        return self.token, self.raw, dict(self.tail)

    def publish(self, token, frozen, raw):
        if token is self.token:
            self.raw = raw
            self.tail = {key: seq for key, seq in self.tail.items()
                         if key not in frozen or seq != frozen[key]}


class PackedPartition(MutableMapping):
    """Event-loop-owned mutable tail over lossless immutable derived chunks.

    Owner maps and block tuples are replaced, never changed in place, so a
    worker's captured view cannot observe a later pack. Only the tail contains
    mutable admission lists; views copy their requested edge hours separately.
    """

    def __init__(self, kind, values):
        self.kind, self.blocks, self.owners = kind, (), {}
        self.tail = {_packed_key(kind, k): v for k, v in values.items()}
        self.fields = frozenset()
        self._pack_token = None

    def freeze(self):
        if not self.tail:
            return
        self._pack_token = object()
        self._publish(self.tail, _encode_block(self.kind, self.tail))
        self.tail = {}

    def _publish(self, frozen, blob):
        if self.kind == "snapshots":
            self.fields = self.fields.union(k for _, gauges in frozen.values() for k in gauges)
        self.owners = {**self.owners, **dict.fromkeys(frozen, len(self.blocks))}
        self.blocks = (*self.blocks, blob)

    def prepare_freeze(self):
        token = self._pack_token = object()
        # Entry lists alone grow in place. Copy them before giving the worker
        # ownership; every other value is immutable/replaced by ingestion.
        frozen = ({k: list(v) for k, v in self.tail.items()} if self.kind == "entries"
                  else dict(self.tail))
        return token, frozen

    def publish_freeze(self, token, frozen, blob):
        if self._pack_token is not token:
            return  # a newer freeze owns publication; tail data was never removed
        self._publish(frozen, blob)
        self.tail = {k: v for k, v in self.tail.items()
                     if k not in frozen or v != frozen[k]}

    def snapshot(self):
        fields = self.fields
        if self.kind == "snapshots":
            fields = fields.union(k for _, gauges in self.tail.values() for k in gauges)
        return PartitionView(self.kind, self.blocks, self.owners, dict(self.tail), fields)

    def peek(self, key, default=None):
        key = _packed_key(self.kind, key)
        if key in self.tail:
            return self.tail[key]
        owner = self.owners.get(key)
        if owner is None:
            return default
        return _unpack_block(self.kind, self.blocks[owner])[key]

    def __getitem__(self, key):
        key = _packed_key(self.kind, key)
        if key not in self.tail:
            if key not in self.owners:
                raise KeyError(key)
            self.tail[key] = self.peek(key)
        return self.tail[key]

    def __setitem__(self, key, value):
        key = _packed_key(self.kind, key)
        self.tail[key] = value

    def __delitem__(self, key):
        key = _packed_key(self.kind, key)
        if key not in self.tail and key not in self.owners:
            raise KeyError(key)
        self.tail.pop(key, None)
        self.owners = {k: v for k, v in self.owners.items() if k != key}

    def __iter__(self):
        return (_logical_key(self.kind, k) for k in self.owners.keys() | self.tail.keys())

    def __len__(self):
        return len(self.owners.keys() | self.tail.keys())

    def items(self):
        return self.snapshot().items()

    def values(self):
        return self.snapshot().values()


def _snapshot(part):
    return part.snapshot() if isinstance(part, PackedPartition) else dict(part)


def ts(value) -> float | None:
    """Epoch seconds of a stored ISO UTC time, ``None`` when absent or invalid."""

    if value is None:
        return None
    try:
        return parse_time(value).timestamp()
    except Exception:
        return None


def at(value: float | None) -> str | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="milliseconds")


class OpRow:
    """One operation revision, compact and immutable by convention."""

    __slots__ = (
        "space", "gen", "family", "op", "rev", "state", "recorded", "writer",
        "origin", "channel", "requested_by", "parent", "queued", "started",
        "finished", "error", "reason", "attempts", "destination", "measures",
        "history", "_tuple",
    )

    def __init__(self, record: dict, pool=None):
        time = pool.time if pool else ts
        self.space = _intern(record["space"])
        self.gen = _intern(record["gen"])
        self.family = _intern(record["family"])
        self.op = record["op"]
        self.rev = record["rev"]
        self.state = _intern(record["state"])
        self.recorded = time(record["recorded_at"])
        self.writer = _intern(record["writer"])
        self.origin = record.get("origin")
        self.channel = record.get("channel")
        self.requested_by = record.get("requested_by")
        self.parent = record.get("parent")
        self.queued = time(record.get("queued_at"))
        self.started = time(record.get("started_at"))
        self.finished = time(record.get("finished_at"))
        self.error = record.get("error")
        self.reason = record.get("reason")
        attempts = record.get("attempts")
        self.attempts = attempts if type(attempts) is int else None
        self.destination = record.get("destination")
        measures = {
            k: v for k, v in record.items() if k not in _OP_FIELDS and v is not None
        }
        self.measures = (pool.mapping(measures) if pool and measures else measures) or None
        if pool:
            for name in ("op", "origin", "channel", "requested_by", "parent", "error", "reason", "destination"):
                setattr(self, name, pool.label(getattr(self, name)))
        # The other retained revisions of the operation, oldest key first.
        self.history = ()
        self._tuple = _row_tuple(self, pool)

    def __getitem__(self, index):
        return self.history if index == HISTORY else self._tuple[index]

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_STATES

    @property
    def key(self) -> tuple:
        return (self.terminal, self.rev, self.recorded)

    def replaced(self, **changes) -> "OpRow":
        clone = OpRow.__new__(OpRow)
        for name in OpRow.__slots__:
            if name != "_tuple":
                setattr(clone, name, changes.get(name, getattr(self, name)))
        clone._tuple = replace_row(self._tuple, **changes)
        return clone


@dataclass(frozen=True, slots=True)
class AdmissionFold:
    """Admissions of one space generation in one UTC hour.

    Every update is bounded: categories are a closed set of seven, agents a
    hash set of at most :data:`MAX_AGENTS_PER_HOUR` labels (membership O(1),
    a copy only when a new label joins), beyond which ``agents_overflow``
    is set.
    """

    count: int = 0
    bytes: int = 0
    categories: tuple = ()
    agents: frozenset = frozenset()
    agents_overflow: bool = False
    # (stable UUID, notes, observed display label). Never key by a label.
    agent_counts: tuple = ()
    unknown_agents: int = 0
    # Proves every identified label so far matched its ID, including after pack.
    native_labels: bool = True
    # Ingest-only accelerator; immutable and omitted from packed read values.
    _agent_lookup: Mapping | None = field(default=None, compare=False, repr=False)

    def add(self, size: int, category, agent, pool=None, agent_id=None,
            display_name=None) -> "AdmissionFold":
        categories = self.categories
        if category is not None:
            for i, (key, n) in enumerate(categories):
                if key is category or key == category:
                    categories = categories[:i] + ((key, n + 1),) + categories[i + 1:]
                    break
            else:
                categories = tuple(sorted((*categories, (category, 1))))
        agents, overflow = self.agents, self.agents_overflow
        new_identity = False
        if agent is not None and agent not in agents:
            # Native labels and stable IDs share the same interned bytes.
            # The legacy-set check already proves this is a new identity.
            new_identity = self.native_labels and agent_id is not None and agent is agent_id
            if len(agents) < MAX_AGENTS_PER_HOUR:
                agents = agents | {agent}
            else:
                overflow = True
        if pool:
            if categories is not self.categories:
                categories = pool.share(categories)
            if agents is not self.agents:
                agents = pool.share(agents)
        packed = self.agent_counts
        lookup = self._agent_lookup
        unknown = self.unknown_agents
        if agent_id is None:
            unknown += 1
        elif not overflow:
            label = display_name if type(display_name) is str and display_name else None
            i = None
            if not new_identity:
                if lookup is None:
                    lookup = MappingProxyType({row[0]: i for i, row in enumerate(packed)})
                i = lookup.get(agent_id)
            if i is not None:
                ident, n, old_label = packed[i]
                # Deterministic observed name; update only this immutable counter.
                if old_label is not None:
                    label = min(old_label, label) if label is not None else old_label
                packed = packed[:i] + ((ident, n + 1, label),) + packed[i + 1:]
            else:
                if len(packed) < MAX_AGENTS_PER_HOUR:
                    packed = (*packed, (agent_id, 1, label))
                    # Rebuild lazily only if an identity repeats later. Unique
                    # authors need no lookup allocation/copy per admission.
                    lookup = None
                else:
                    overflow = True
        if overflow:
            packed = ()  # unusable sample; edge prefixes are rebuilt from entries
            lookup = None
        return AdmissionFold(self.count + 1, self.bytes + size, categories, agents, overflow,
                             packed, unknown,
                             self.native_labels and (agent_id is None or agent == agent_id), lookup)


_EMPTY_ADMISSION_FOLD = AdmissionFold()


def prefix_fold(entries: list, offset_ms: int, start_ms: int = 0) -> AdmissionFold:
    """Admissions of an hour in ``[start_ms, offset_ms)``, in one linear pass
    over its entries in any order (§3.10: never prorated). ``start_ms`` serves a
    window that does not begin on the hour (the one-hour window, #2158)."""

    count = size = 0
    cats, agents, counts, overflow, unknown, native_labels = {}, set(), {}, False, 0, True
    for offset, entry_bytes, category, agent, agent_id, display_name in entries:
        if offset >= offset_ms or offset < start_ms:
            continue
        count += 1
        size += entry_bytes
        if category is not None:
            cats[category] = cats.get(category, 0) + 1
        if agent is not None and agent not in agents:
            if len(agents) < MAX_AGENTS_PER_HOUR:
                agents.add(agent)
            else:
                overflow = True
        if agent_id is None:
            unknown += 1
        elif not overflow and (agent_id in counts or len(counts) < MAX_AGENTS_PER_HOUR):
            native_labels = native_labels and agent == agent_id
            n, label = counts.get(agent_id, (0, None))
            labels = [v for v in (label, display_name) if type(v) is str and v]
            counts[agent_id] = (n + 1, min(labels) if labels else None)
        else:
            overflow = True
    if overflow:
        counts = {}
    return AdmissionFold(count, size, tuple(sorted(cats.items())), frozenset(agents), overflow,
                         tuple((ident, n, label) for ident, (n, label) in counts.items()), unknown,
                         native_labels)


def merge_operation(part: dict, row: OpRow) -> None:
    """Keep the winning revision (§6.5) and every other retained revision.

    A read at an earlier ``as_of`` (a cursor) needs the best revision recorded
    before it, however many revisions arrived since; :meth:`AnalyticsIndex.evict`
    bounds the history to what an accepted cursor can still need.
    """

    identity = (row[META][M_FAMILY], row[OP])
    current = part.get(identity)
    if current is None:
        part[identity] = replace_row(row, history=()) if row[HISTORY] else row
        return
    revisions = {row_key(r): r for r in current[HISTORY]}
    revisions[row_key(current)] = replace_row(current, history=())
    if row_key(row) in revisions:
        return  # the same observation again
    revisions[row_key(row)] = replace_row(row, history=()) if row[HISTORY] else row
    winner = revisions.pop(max(revisions))
    part[identity] = replace_row(winner, history=tuple(sorted(revisions.values(), key=lambda r: row_key(r))))


def merge_admission(folds: dict, entries: dict, record: dict, pool=None, *, _admitted=None) -> float | None:
    """Fold one admission and keep its millisecond offset; returns its time,
    ``None`` if it is malformed.

    ``entries`` maps each hour to an append-only list of offsets and measures
    (any order, O(1) per admission), so a window ending inside the hour counts
    exactly with one linear pass at read time.
    """

    admitted = _admitted
    if admitted is None:
        admitted = pool.time(record.get("admitted_at")) if pool else ts(record.get("admitted_at"))
    size = record.get("bytes")
    if admitted is None or type(size) is not int:
        return None
    hour = int(admitted // HOUR)
    category, agent = record.get("category"), record.get("agent")
    identity = record.get("agent_id")
    try:
        parsed_id = stable_agent_id(identity)
        agent_id = bytes.fromhex(parsed_id.replace("-", "")) if parsed_id else None
    except ValueError:
        agent_id = None
    display_name = record.get("agent_display_name")
    if "agent_display_name" not in record and agent != record.get("agent_id"):
        display_name = agent  # compatible old label-bearing records, never UUID-as-name
    if agent_id is not None and agent == identity:
        agent = agent_id  # native client_name is this same UUID; parse it only once
    elif type(agent) is str and len(agent) == 36:
        try:
            label_id = stable_agent_id(agent)
            agent = bytes.fromhex(label_id.replace("-", ""))
        except ValueError:
            pass
    if pool:
        category, display_name = pool.label(category), pool.label(display_name)
        if agent_id is not None and agent is agent_id:
            agent = agent_id = pool.identifier(agent_id)
        else:
            agent, agent_id = pool.identifier(pool.label(agent)), pool.identifier(agent_id)
    folds[hour] = folds.get(hour, _EMPTY_ADMISSION_FOLD).add(
        size, category, agent, pool, agent_id, display_name)
    entries.setdefault(hour, []).append((round((admitted % HOUR) * 1000), size, category,
                                        agent, agent_id, display_name))
    return admitted


def merge_snapshot(target: dict, record: dict, pool=None) -> None:
    as_of, recorded = ts(record.get("as_of")), ts(record.get("recorded_at"))
    if as_of is None or recorded is None:
        return
    gauges = {
        k: v for k, v in record.items()
        if k not in _COMMON_FIELDS and k not in ("as_of", "destination")
    }
    current = target.get(as_of)
    if current is None or recorded > current[0]:
        target[as_of] = (recorded, pool.mapping(gauges) if pool else gauges)


def effective(row: OpRow | None, as_of: float) -> OpRow | None:
    """The revision of an operation visible at ``as_of`` (§3.2).

    ``as_of`` closes the window ``[from, to)``: a revision recorded at or after
    it, even within the same millisecond as the read, is not visible, so the
    pages of one cursor cannot see a revision recorded after the first page.
    """

    if row is None:
        return None
    if row_time(row, T_RECORDED) < as_of:
        return row
    visible = [r for r in row[HISTORY] if row_time(r, T_RECORDED) < as_of]
    return max(visible, key=lambda r: row_key(r)) if visible else None


@dataclass
class IndexView:
    """Shallow copies taken on the event loop; safe to aggregate off-loop."""

    ops: dict = field(default_factory=dict)
    admissions: dict = field(default_factory=dict)
    # Per-admission offsets of the edge hours only (window ends).
    entries: dict = field(default_factory=dict)
    last_admitted: dict = field(default_factory=dict)
    snapshots: dict = field(default_factory=dict)
    # Additive source namespaces: equal-time backlog/other-family samples
    # cannot erase indexing coverage. Legacy snapshot consumers stay unchanged.
    sources: dict = field(default_factory=dict)
    destinations: dict = field(default_factory=dict)
    service: list = field(default_factory=list)
    health: list = field(default_factory=list)
    segments: list = field(default_factory=list)
    unreadable: dict = field(default_factory=dict)
    collects: dict = field(default_factory=dict)
    starts: dict = field(default_factory=dict)
    admission_seen: object = None


def _prune(row: OpRow, horizon: float) -> OpRow:
    if row_time(row, T_RECORDED) < horizon:
        return replace_row(row, history=())  # the winner is visible to every read
    recent = tuple(r for r in row[HISTORY] if row_time(r, T_RECORDED) >= horizon)
    older = [r for r in row[HISTORY] if row_time(r, T_RECORDED) < horizon]
    if older:
        recent = (max(older, key=lambda r: row_key(r)),) + recent
    return replace_row(row, history=recent) if len(recent) != len(row[HISTORY]) else row


class AnalyticsIndex:
    def __init__(self, *, retention_days: int = 62):
        self.retention_days = retention_days
        self.ready = False
        self._pool = ValuePool()
        self._layout_registry = LAYOUT_REGISTRY
        self._segments: dict[date, dict] = {}
        self._unreadable: dict[date, tuple] = {}
        self._ops: dict[tuple, dict] = {}
        self._admissions: dict[tuple, dict] = {}
        # partition -> hour -> admission offsets (append-only, any order).
        # Lists grow in place: a read copies only the edge hours it needs.
        self._entries: dict[tuple, dict] = {}
        # hour -> {record id digest: ingestion sequence}; the sequence lets a
        # read check membership as of its snapshot, not as of now.
        self._admission_ids: dict[int, AdmissionIds] = {}
        self._ingested = 0
        self._last_admitted: dict[tuple, float] = {}
        self._snapshots: dict[tuple, dict] = {}
        self._destinations: dict[str, dict] = {}
        self._service: dict[str, tuple] = {}
        self._health: dict[str, tuple] = {}
        self._collects: dict[str, frozenset] = {}
        self._starts: dict[str, float] = {}

    # ── ingestion ─────────────────────────────────────────────────────
    def ingest_formed(self, segments, records, *, replay: bool = False) -> None:
        """Writer hook at segment formation: synchronous, no I/O.

        ``replay`` is informational here: every ingestion is deduplicated.
        """

        for info in segments:
            self._segments.setdefault(info.start.date(), {})[info.key] = compact_segment(info)
        for record in records:
            self._ingest(record)

    async def ingest_day(self, load: DayLoad) -> None:
        """Merge one loaded day; yields to the loop between chunks."""

        # Keep a retry visibly incomplete until all of its chunks are indexed.
        # Cancellation leaves this gap for the next idempotent retry.
        self._unreadable[load.day] = tuple(load.unreadable) or ("index_loading",)
        for position, record in enumerate(list(load.records.values())):
            self._ingest(record)
            if position % INGEST_CHUNK == INGEST_CHUNK - 1:
                await asyncio.sleep(0)
        self._segments.setdefault(load.day, {}).update({s.key: compact_segment(s) for s in load.segments})
        if load.unreadable:
            self._unreadable[load.day] = tuple(load.unreadable)
        else:
            self._unreadable.pop(load.day, None)

    def _ingest(self, record: dict) -> None:
        try:
            kind = record.get("kind")
            if "space" in record and type(record.get("gen")) is not str:
                return  # never served (§6.6)
            if kind == "operation":
                self._ingest_operation(OpRow(record, self._pool))
            elif kind == "admission":
                self._ingest_admission(record)
            elif kind == "snapshot":
                self._ingest_snapshot(record)
            elif kind == "service":
                self._ingest_service(record)
            elif kind == "lifecycle":
                self._ingest_lifecycle(record)
        except Exception as exc:
            logger.warning("analytics: record not indexed (%s)", type(exc).__name__)

    def _ingest_operation(self, row: OpRow) -> None:
        if row_time(row, T_RECORDED) is not None:
            merge_operation(self._ops.setdefault((row[META][M_SPACE], row[META][M_GEN]), {}), _row_tuple(row))

    def _ingest_admission(self, record: dict) -> None:
        admitted = self._pool.time(record.get("admitted_at"))
        if admitted is None:
            return
        hour = int(admitted // HOUR)
        seen = self._admission_ids.get(hour)
        if seen is None:
            seen = self._admission_ids[hour] = AdmissionIds()
        digest = bytes.fromhex(record["id"])
        if digest in seen:
            return
        partition = (_intern(record["space"]), _intern(record["gen"]))
        if merge_admission(
            self._admissions.setdefault(partition, {}),
            self._entries.setdefault(partition, {}),
            record,
            self._pool,
            _admitted=admitted,
        ) is None:
            return
        self._ingested += 1
        seen[digest] = self._ingested
        if admitted > self._last_admitted.get(partition, 0.0):
            self._last_admitted[partition] = admitted

    def _ingest_snapshot(self, record: dict) -> None:
        if "space" in record:
            merge_snapshot(self._snapshots.setdefault((record["space"], record["gen"]), {}), record, self._pool)
            if "archive_inventory_available" in record:
                key = (record["space"], record["gen"], "long_archive_backlog")
                merge_snapshot(self._snapshots.setdefault(key, {}), record, self._pool)
        elif type(record.get("destination")) is str:
            merge_snapshot(self._destinations.setdefault(record["destination"], {}), record, self._pool)

    def _ingest_service(self, record: dict) -> None:
        start, end = ts(record.get("from")), ts(record.get("to"))
        if start is None or end is None:
            return
        if type(record.get("paths")) is dict:
            self._service[record["id"]] = (start, end, record["writer"], record["paths"])
        elif type(record.get("dependencies")) is dict:
            self._health[record["id"]] = (start, record["dependencies"])

    def _ingest_lifecycle(self, record: dict) -> None:
        writer, moment = record.get("writer"), ts(record.get("at"))
        collects = record.get("collects")
        if type(collects) is list:
            domains = frozenset(d for d in collects if d in COLLECTION_DOMAINS)
            self._collects[writer] = self._collects.get(writer, frozenset()) | domains
        if record.get("event") == "writer_started" and moment is not None:
            self._starts[writer] = moment

    def has_admission(self, admitted: float, record_id: str, upto: float = float("inf")) -> bool:
        """Whether the admission was ingested, at or before sequence ``upto``."""

        seen = self._admission_ids.get(int(admitted // HOUR))
        sequence = seen.get(bytes.fromhex(record_id)) if seen is not None else None
        return sequence is not None and sequence <= upto

    # ── retention ─────────────────────────────────────────────────────
    def cutoff_day(self, now: datetime) -> date:
        return now.date() - timedelta(days=self.retention_days)

    def _evict_steps(self, now):
        first = self.cutoff_day(now)
        limit, horizon = day_start(first).timestamp(), (now - CURSOR_TTL).timestamp()
        for store in (self._segments, self._unreadable):
            for day in [d for d in store if d < first]:
                del store[day]
        for hour in [h for h in self._admission_ids if h * HOUR < limit]:
            del self._admission_ids[hour]

        def kept(kind, key, value):
            if kind == "ops":
                return (_prune(value, horizon) if value[HISTORY] else value) if row_time(value, T_RECORDED) >= limit else None
            return value if (key * HOUR if kind in ("admissions", "entries") else key) >= limit else None

        for kind, store in (("ops", self._ops), ("admissions", self._admissions),
                            ("entries", self._entries), ("snapshots", self._snapshots),
                            ("snapshots", self._destinations)):
            for partition, part in list(store.items()):
                if isinstance(part, PackedPartition):
                    replacement = PackedPartition(kind, {})
                    for i, blob in enumerate(part.blocks):
                        if (isinstance(blob, OperationBlock) and len(blob) >= 128
                                and all(part.owners.get(k) == i for k in blob)
                                and all(row_time(r, T_RECORDED) >= limit and not r[HISTORY] for r in blob.values())):
                            replacement.freeze()
                            replacement.owners = {**replacement.owners,
                                **dict.fromkeys(blob, len(replacement.blocks))}
                            replacement.blocks = (*replacement.blocks, blob)
                            yield
                            continue
                        replacement.tail.update({k: value for k, v in _unpack_block(kind, blob).items()
                            if part.owners.get(k) == i and (value := kept(kind, k, v)) is not None})
                        if len(replacement.tail) >= 128:
                            replacement.freeze()
                        yield
                    # Writers may have appended while the immutable chunks were
                    # processed. Read the current tail at publication, without an
                    # await, so no newly accepted revision or offset is lost.
                    replacement.tail.update({k: value for k, v in part.tail.items()
                                        if (value := kept(kind, k, v)) is not None})
                    replacement.freeze()
                    if replacement.owners:
                        store[partition] = replacement
                    else:
                        del store[partition]
                else:
                    replacement = {k: value for k, v in part.items()
                                   if (value := kept(kind, k, v)) is not None}
                    if replacement:
                        store[partition] = replacement
                    else:
                        del store[partition]
                yield
        for partition in list(self._last_admitted):
            if partition not in self._admissions:
                self._last_admitted.pop(partition, None)
        self._service = {k: v for k, v in self._service.items() if v[0] >= limit}
        self._health = {k: v for k, v in self._health.items() if v[0] >= limit}

    def evict(self, now: datetime) -> None:
        """Synchronous helper for small index users; never touches storage."""
        for _ in self._evict_steps(now):
            pass

    async def evict_async(self, now):
        """Runtime retention/pruning in bounded immutable-chunk slices."""
        for _ in self._evict_steps(now):
            await asyncio.sleep(0)

        # Reuse candidates are not retained observations: forget obsolete
        # queued metadata while keeping canonical tuples of current rows.
        current = OrderedDict()
        for part in list(self._ops.values()):
            for position, row in enumerate(_snapshot(part).values()):
                meta = row[META]
                if self._pool.metadata_shareable(meta) and meta not in current:
                    current[meta] = meta
                    if len(current) > ValuePool.METADATA_LIMIT:
                        current.popitem(last=False)
                if position % 256 == 255:
                    await asyncio.sleep(0)
            await asyncio.sleep(0)
        self._pool.metadata = current

    async def pack(self, *, force=True):
        """Bounded partition slices; no mutation or live state in a worker."""
        for kind, store in (("ops", self._ops), ("admissions", self._admissions),
                            ("entries", self._entries), ("snapshots", self._snapshots)):
            batch = []
            for key, part in list(store.items()):
                if not isinstance(part, PackedPartition):
                    part = store[key] = PackedPartition(kind, part)
                if part.tail and (force or kind != "ops" or len(part.tail) >= 16):
                    batch.append((part, *part.prepare_freeze()))
            if batch:
                # One owned batch per kind avoids one thread hop per space.
                blobs = await asyncio.to_thread(_encode_blocks, kind, [frozen for _, _, frozen in batch])
                for position, ((part, token, frozen), blob) in enumerate(zip(batch, blobs)):
                    part.publish_freeze(token, frozen, blob)
                    if position % 16 == 15:
                        await asyncio.sleep(0)
            await asyncio.sleep(0)

        ids = [(seen, *seen.prepare()) for seen in list(self._admission_ids.values()) if seen.tail]
        if ids:
            blobs = await asyncio.to_thread(_encode_admission_ids,
                                           [(raw, tail) for _, _, raw, tail in ids])
            for position, ((seen, token, _, frozen), raw) in enumerate(zip(ids, blobs)):
                seen.publish(token, frozen, raw)
                if position % 16 == 15:
                    await asyncio.sleep(0)

    def positive_inventory_spaces(self, now) -> set:
        """Restart invalidation hints from the already loaded, bounded index."""
        latest = {}
        cutoff = now.timestamp()
        for key, samples in self._snapshots.items():
            if len(key)!=3 or key[2]!="long_archive_backlog":
                continue
            for moment, (recorded, gauges) in samples.items():
                if moment>cutoff or recorded>cutoff:
                    continue
                partition = key[:2]
                prior = latest.get(partition)
                if prior is None or (moment,recorded)>=prior[:2]:
                    latest[partition] = (moment,recorded,gauges.get("archive_inventory_available") is True)
        return {partition[0] for partition, value in latest.items() if value[2]}

    # ── warm-up ───────────────────────────────────────────────────────
    async def warm(self, storage, cache, clock) -> None:
        """Load every retained day once, then mark the index ready."""

        now = clock()
        day, last = self.cutoff_day(now), now.date()
        while day <= last:
            await self.ingest_day(await load_day(storage, cache, day))
            await self.pack(force=False)
            day += timedelta(days=1)
        await self.evict_async(clock())
        await self.pack()
        self.ready = True

    async def run(self, storage, cache, clock) -> None:
        """Warm up, then evict expired days and retry unreadable ones."""

        while not self.ready:
            try:
                await self.warm(storage, cache, clock)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("analytics: index warm-up failed (%s); retrying", type(exc).__name__)
                await asyncio.sleep(RETRY_SECONDS)
        while True:
            await asyncio.sleep(RETRY_SECONDS)
            try:
                await self.evict_async(clock())
                await self.pack()
                for day in sorted(self._unreadable):
                    await self.ingest_day(await load_day(storage, cache, day))
                    await self.pack()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("analytics: index refresh failed (%s)", type(exc).__name__)

    # ── read view ─────────────────────────────────────────────────────
    async def prepare(self, partitions, *, admin: bool, edge_hours=(), extra_hours=(), now=None):
        """Same handle contract as the persistent index; nothing to load."""

        return _RamHandle(self, list(partitions), admin)

    def view(self, partitions, *, admin: bool, edge_hours=()) -> IndexView:
        """Shallow copies of the served partitions; called on the event loop.

        ``edge_hours`` are the hours containing a window end: only their
        admission entries are copied (the lists grow in place).
        """

        return IndexView(
            ops={p: _snapshot(self._ops.get(p, {})) for p in partitions},
            admissions={p: _snapshot(self._admissions.get(p, {})) for p in partitions},
            entries={
                p: {h: list(self._entries[p].peek(h, ()) if isinstance(self._entries.get(p), PackedPartition)
                           else self._entries.get(p, {}).get(h, ())) for h in edge_hours}
                for p in partitions
            },
            last_admitted={p: self._last_admitted[p] for p in partitions if p in self._last_admitted},
            snapshots={p: _snapshot(self._snapshots.get(p, {})) for p in partitions},
            sources={p: {f: _snapshot(self._snapshots.get((*p, f), {}))
                         for f in ("long_archive_backlog",)} for p in partitions},
            destinations={d: dict(v) for d, v in self._destinations.items()} if admin else {},
            service=list(self._service.values()) if admin else [],
            health=list(self._health.values()) if admin else [],
            segments=[s for day in list(self._segments.values()) for s in list(day.values())],
            unreadable=dict(self._unreadable),
            collects=dict(self._collects),
            starts=dict(self._starts),
            admission_seen=lambda admitted, rid, upto=self._ingested: self.has_admission(
                admitted, rid, upto
            ),
        )

    def entries_snapshot(self, partition):
        """``hour -> admission entries`` of one partition, for a worker thread (#2159).

        Nothing is decoded here: packed blocks are immutable and are decoded by
        the reader, once per block. Only the unpacked tail (the admissions since
        the last pack, a few minutes) is copied, because its lists grow in place.
        """
        part = self._entries.get(partition)
        if isinstance(part, PackedPartition):
            view = part.snapshot()
            view.tail = {hour: list(listed) for hour, listed in view.tail.items()}
            return view
        return {hour: list(listed) for hour, listed in (part or {}).items()}


class _RamHandle:
    """Synchronous view of the resident index (raw-history reference)."""

    def __init__(self, index, partitions, admin):
        self.index, self.partitions, self.admin = index, partitions, admin

    def view(self, *, as_of=None, edge_hours=()) -> IndexView:
        return self.index.view(self.partitions, admin=self.admin, edge_hours=edge_hours)

    def entries_snapshot(self, partition):
        return self.index.entries_snapshot(partition)

    def release(self) -> None:
        pass
