"""Shared deterministic analytics-history doubles and builders.

Keep this support independent of test modules so editing a test body does not
invalidate every analytics/AUTH consumer of the shared storage and clock.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

from hivemind_storage.operational import (
    MAX_BATCH, CommitUnknown, ExportedEvent, OperationalStore, PendingStats, _event_values,
)
from hivemind_storage.sqlite import ConditionFailed, StoreError
from live_mem.core.analytics import store
from live_mem.core.analytics.generations import GenerationRegistry
from live_mem.core.analytics.spool import Spool
from live_mem.core.analytics.store import MutableObjectCache, parse_segment
from live_mem.core.analytics.writer import AnalyticsWriter
from live_mem.core.operational import Operation

T0 = datetime(2026, 10, 12, 10, 0, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, **delta):
        self.now += timedelta(**delta)


class FakeStorage:
    """Dict-backed storage with the StorageService calls analytics uses."""

    def __init__(self):
        self.objects: dict[str, str] = {}
        self.puts: list[tuple[str, str]] = []
        self.fail_puts = 0
        self.fail_prefix = ""
        self.apply_then_raise = False
        self.fail_get: set[str] = set()
        self.fail_all = False
        self.put_gate: asyncio.Event | None = None
        self.get_gate: asyncio.Event | None = None
        self.get_entered: asyncio.Event | None = None
        self.put_override = None

    async def put(self, key, content, content_type="text/plain; charset=utf-8"):
        if self.fail_all:
            raise RuntimeError("storage down")
        self.puts.append((key, content))
        if self.put_gate is not None:
            await self.put_gate.wait()
        if self.fail_puts and key.startswith(self.fail_prefix):
            self.fail_puts -= 1
            if self.apply_then_raise:
                self.objects[key] = content
            raise RuntimeError("put failed")
        self.objects[key] = self.put_override(key, content) if self.put_override else content

    async def get(self, key):
        if self.fail_all or key in self.fail_get:
            raise RuntimeError("get failed")
        value = self.objects.get(key)  # read first, then pause: a stale observation
        pause = getattr(self, "pause_once", {}).pop(key, None)
        if pause is not None:
            entered, release = pause
            entered.set()
            await release.wait()
        if self.get_gate is not None:
            self.get_entered.set()
            await self.get_gate.wait()
        return value

    async def get_json(self, key):
        text = await self.get(key)
        return None if text is None else json.loads(text)

    async def list_objects(self, prefix, max_keys=0):
        if self.fail_all:
            raise RuntimeError("list failed")
        rows = [
            {"Key": k, "Size": len(v.encode("utf-8")), "LastModified": ""}
            for k, v in sorted(self.objects.items())
            if k.startswith(prefix)
        ]
        return rows[:max_keys] if max_keys else rows

    async def test_connection(self):
        return {"status": "ok"}

    def segments(self):
        return {k: v for k, v in self.objects.items() if k.startswith(store.SEGMENT_PREFIX)}


class MemorySpool(Spool):
    """In-memory double of the OP1 ``pending`` methods the writer uses (OP4).

    It mirrors their contract: row validation and bounds, whole-batch
    conflict refusal, exact replay, ordered unexported pages, receipt CAS and
    pruning of acknowledged rows only. Process-death witnesses use the real
    SQLite :class:`OperationalStore` instead (``real_spool``).
    """

    def __init__(self):
        super().__init__(self._begin)
        self.rows: dict[str, list] = {}
        self.calls: list[str] = []
        self.batches: list[tuple] = []  # every append attempt, verbatim
        self.fail: dict[str, BaseException] = {}  # method -> raised before any effect
        self.unknown: set[str] = set()  # method -> applied, then CommitUnknown

    def _begin(self, method, *args, **kwargs):
        self.calls.append(method)
        if method == "append_pending_batch":
            self.batches.append(args[0])
        future = asyncio.get_running_loop().create_future()
        try:
            if method in self.fail:
                raise self.fail.pop(method)
            future.set_result(getattr(self, "_" + method)(*args, **kwargs))
            if method in self.unknown:
                self.unknown.discard(method)
                future = asyncio.get_running_loop().create_future()
                future.set_exception(CommitUnknown("operational_commit_unknown"))
        except BaseException as exc:
            if not future.done():
                future.set_exception(exc)
        return Operation(future)

    @staticmethod
    def _batch(values):
        if type(values) is not tuple or not 1 <= len(values) <= MAX_BATCH:
            raise StoreError("operational_limit")
        for value in values:
            _event_values(value)
        return values

    def _append_pending_batch(self, values):
        self._batch(values)
        if len({v.event_id for v in values}) != len(values):
            raise StoreError("operational_input")
        results = []
        for value in values:
            old = self.rows.get(value.event_id)
            if old is not None and old[0] != value:
                raise ConditionFailed("operational_event_conflict")
            results.append(old is None)
        for value in values:
            self.rows.setdefault(value.event_id, [value, None])
        return tuple(results)

    def _pending(self, *, after="", limit=100):
        return tuple(e for k, (e, r) in sorted(self.rows.items()) if r is None and k > after)[:limit]

    def _exported(self, *, after="", limit=100):
        return tuple(ExportedEvent(e, r) for k, (e, r) in sorted(self.rows.items())
                     if r is not None and k > after)[:limit]

    def _pending_stats(self):
        open_rows = [e for e, r in self.rows.values() if r is None]
        return PendingStats(len(open_rows), sum(len(e.payload) for e in open_rows),
                            min((e.occurred_at for e in open_rows), default=None),
                            sum(1 for _, r in self.rows.values() if r is not None))

    def _acknowledge_export(self, values, *, export_revision):
        self._batch(values)
        for value in values:
            old = self.rows.get(value.event_id)
            if old is None or old[0] != value or old[1] not in (None, export_revision):
                raise ConditionFailed("operational_export_conflict")
        for value in values:
            self.rows[value.event_id][1] = export_revision

    def _prune_exported(self, values, *, export_revision):
        self._batch(values)
        present = [v for v in values if v.event_id in self.rows]
        for value in present:
            old = self.rows[value.event_id]
            if old[0] != value or old[1] != export_revision:
                raise ConditionFailed("operational_export_conflict")
        for value in present:
            del self.rows[value.event_id]
        return len(present)

    def unexported(self):
        return [e for e, r in self.rows.values() if r is None]


SPOOL_DEPLOYMENT = "00000000-0000-4000-8000-000000001490"


def real_spool(directory, *, create):
    """A spool on the real SQLite store behind the real process-owned runtime."""

    from live_mem.core.operational import OperationalRuntime

    directory = Path(directory)
    store = OperationalStore(directory / "operational.db", deployment_id=SPOOL_DEPLOYMENT, create=create)
    runtime = OperationalRuntime(SimpleNamespace(operational_directory=str(directory)))
    runtime.store = store
    return Spool(runtime.begin), runtime


def make_space(storage, space_id="alpha", created_at="2026-10-01T00:00:00+00:00"):
    storage.objects[f"{space_id}/_meta.json"] = json.dumps({"created_at": created_at})


class StorageCatalog:
    """Double of ``CoreCatalog.query`` (OP2) over the fake storage.

    It publishes what OP2 would hold for these objects: one fresh row per
    metadata-proven space, an unknown row when the metadata is unreadable and
    no row when it is absent. It reuses the storage seams existing tests
    already fault-inject (root listing, metadata reads).
    """

    def __init__(self, storage):
        self.storage = storage
        self.queries = 0

    async def query(self, *, after="", limit=100):
        from live_mem.core.analytics.records import SPACE_ID_RE
        from live_mem.core.core_catalog import CatalogPage, CatalogSpace

        self.queries += 1
        prefixes = await self.storage.list_prefixes("")
        ids = sorted(p.rstrip("/") for p in prefixes
                     if not p.startswith("_") and SPACE_ID_RE.fullmatch(p.rstrip("/")))
        rows = []
        for space in (i for i in ids if i > after):
            try:
                meta = await self.storage.get_json(f"{space}/_meta.json")
                freshness = "fresh"
            except Exception:
                meta, freshness = {}, "unknown"
            if meta is None:
                continue
            metadata = meta if isinstance(meta, dict) and freshness == "fresh" else {}
            rows.append(CatalogSpace(space, None, None, dict(metadata), None, None, None, None,
                                     freshness, None))
            if len(rows) == limit:
                break
        return CatalogPage(tuple(rows), True, rows[-1].space_id if len(rows) == limit else "", None)


def catalog_inventory(storage, **kwargs):
    from live_mem.core.analytics.inventory import SpaceInventory

    catalog = StorageCatalog(storage)
    return SpaceInventory(lambda: catalog, **kwargs)


def make_writer(storage, clock, *, spool=None, **kwargs):
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    probes = {"s3": lambda: _status("ok")}
    spool = spool if spool is not None else MemorySpool()
    writer = AnalyticsWriter(storage, registry, clock=clock, health_probes=probes, spool=spool, **kwargs)
    writer.inventory = catalog_inventory(storage, clock=clock)
    return writer, registry


async def _status(value):
    return {"status": value, "message": "probe detail that must not be stored"}


def records_of(storage):
    out = []
    for key, body in sorted(storage.segments().items()):
        _, rows = parse_segment(key, body)
        out.extend(rows)
    return out


def op(space, family, op_id, rev, state, **extra):
    return dict(space=space, family=family, op=op_id, rev=rev, state=state, **extra)
