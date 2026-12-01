"""Durable analytics intake and resumable export (OP4 #1490).

Existing-test search and scope: DESIGN/hivemind/plans/PLAN-1490-analytics-durable-intake.
Single-row spool durability is proven by test_operational_store.py and the
writer cadence by test_analytics_history.py; these cases add the writer's
commit/export boundaries across real process death, uncertain outcomes,
outages, disk exhaustion, late union and lifecycle identity.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import MutableMapping
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, unquote

import pytest

from hivemind_storage.operational import OperationalStore
from hivemind_storage.sqlite import StoreError
from live_mem.core.analytics import coverage as cov
from live_mem.core.analytics import records as rec
from live_mem.core.analytics import spool as sp
from live_mem.core.analytics import store, writer as writer_module
from live_mem.core.analytics.maintenance import run_maintenance
from live_mem.core.analytics.store import load_day, load_segment_day

from tests.test_analytics_maintenance import MaintStorage
from tests.analytics_history_support import (
    SPOOL_DEPLOYMENT, T0, Clock, FakeStorage, MemorySpool, make_space, make_writer, real_spool,
    records_of,
)

A, B = "a" * 32, "b" * 32
AGENT = "00000000-0000-4000-8000-0000000000aa"


class _Files(MutableMapping):
    def __init__(self, root: Path):
        self.root = root

    def _path(self, key):
        return self.root / quote(key, safe="")

    def __getitem__(self, key):
        try:
            return self._path(key).read_text(encoding="utf-8")
        except FileNotFoundError:
            raise KeyError(key) from None

    def __setitem__(self, key, value):
        path = self._path(key)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(value, encoding="utf-8")
        os.replace(temporary, path)

    def __delitem__(self, key):
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            raise KeyError(key) from None

    def __iter__(self):
        return iter(sorted(unquote(p.name) for p in self.root.iterdir() if not p.name.endswith(".tmp")))

    def __len__(self):
        return sum(1 for _ in self)


class DirStorage(FakeStorage):
    """FakeStorage whose objects survive the process (one file per key)."""

    def __init__(self, root):
        super().__init__()
        Path(root).mkdir(exist_ok=True)
        self.objects = _Files(Path(root))


def _admit(writer, prefix, n, clock):
    for i in range(n):
        assert writer.emit(rec.admission, space="alpha", note_key=f"{prefix}{i}", admitted_at=clock.now,
                           size=1, category="todo", agent="agent", agent_id=AGENT)


CRASHES = ("before_commit", "after_commit", "before_put", "after_put", "ambiguous_put", "after_ack")


def _child(crash, spool_dir, storage_dir, signal):
    async def run():
        spool, runtime = real_spool(spool_dir, create=False)
        storage, clock = DirStorage(storage_dir), Clock()
        writer, _ = make_writer(storage, clock, spool=spool, writer_id=A)
        _admit(writer, "a", 3, clock)
        clock.advance(seconds=1)
        await writer.flush_if_due()  # take A: durably accepted, open group
        assert writer.intake_status()["accepted"] == 4
        _admit(writer, "b", 2, clock)
        clock.advance(seconds=300 if crash not in ("before_commit", "after_commit") else 1)
        store_ = runtime.store

        def die():
            signal.send(crash)
            os._exit(77)

        if crash in ("before_commit", "after_commit"):
            original = store_._commit

            def commit(c):
                if crash == "after_commit":
                    original(c)
                die()
            store_._commit = commit
        elif crash in ("before_put", "after_put", "ambiguous_put"):
            put = storage.put

            async def crash_put(key, content, content_type="text/plain; charset=utf-8"):
                if not key.startswith(store.SEGMENT_PREFIX):
                    return await put(key, content, content_type)
                if crash != "before_put":
                    storage.objects[key] = content
                if crash == "ambiguous_put":
                    raise RuntimeError("response lost")
                die()
            storage.put = crash_put
        else:
            store_.prune_exported = lambda *args, **kwargs: die()
        await writer.flush_if_due()
        die()  # an ambiguous PUT returned: the process dies right after it

    asyncio.run(run())


@pytest.mark.parametrize("crash", CRASHES)
def test_accepted_records_survive_real_process_death_and_export_once(tmp_path, crash):
    import multiprocessing
    spool_dir, storage_dir = tmp_path / "operational", tmp_path / "s3"
    spool_dir.mkdir(mode=0o700)
    OperationalStore(spool_dir / "operational.db", deployment_id=SPOOL_DEPLOYMENT, create=True).close()
    storage = DirStorage(storage_dir)
    make_space(storage)
    ctx = multiprocessing.get_context("spawn")
    reader, sender = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_child, args=(crash, str(spool_dir), str(storage_dir), sender))
    process.start()
    try:
        assert reader.poll(60)
        assert reader.recv() == crash
        process.join(30)
        assert process.exitcode == 77
    finally:
        if process.is_alive():
            process.terminate()
            process.join()
        reader.close()
        sender.close()

    async def restart():
        spool, runtime = real_spool(spool_dir, create=False)
        try:
            clock = Clock(T0 + timedelta(minutes=20))
            writer, registry = make_writer(DirStorage(storage_dir), clock, spool=spool, writer_id=B)
            await writer.flush_if_due()
            await writer.flush_if_due()
            gen, why = await registry.verified("alpha", "2026-10-01T00:00:00+00:00")
            left = await spool.call("pending")
            return writer, gen, why, left, await spool.call("exported")
        finally:
            await runtime.close()

    writer, gen, why, left, exported = asyncio.run(restart())
    rows = records_of(DirStorage(storage_dir))
    admissions = [r for r in rows if r["kind"] == "admission"]
    expected = 3 if crash == "before_commit" else 5
    # No loss of accepted rows and no double counting, even before id deduplication.
    assert len(admissions) == len({r["id"] for r in admissions}) == expected
    assert why == "ok" and {r["gen"] for r in admissions} == {gen}
    assert {(r["writer"], r["agent_id"]) for r in admissions} == {(A, AGENT)}
    assert [r["event"] for r in rows if r["kind"] == "lifecycle" and r["writer"] == A] == ["writer_started"]
    assert {e.incarnation for e in left} <= {B} and exported == ()
    assert writer.intake_status()["state"] == "ok"
    if crash == "before_commit":
        # The uncommitted interval is never claimed: a gap, not a silent miss.
        load = asyncio.run(load_segment_day(DirStorage(storage_dir), T0.date()))
        gaps = cov.compute_coverage([load], T0, T0 + timedelta(seconds=2)).gaps
        assert gaps and gaps[-1]["cause"] == "process_down"


@pytest.mark.parametrize("applied", [True, False])
async def test_commit_unknown_replays_the_exact_take_and_counts_once(applied):
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    make_space(storage)
    w, _ = make_writer(storage, clock, spool=spool)
    _admit(w, "n", 2, clock)
    if applied:
        spool.unknown.add("append_pending_batch")
    else:
        from hivemind_storage.operational import CommitUnknown
        spool.fail["append_pending_batch"] = CommitUnknown("operational_commit_unknown")
    clock.advance(seconds=1)
    await w.flush_if_due()
    status = w.intake_status()
    assert (status["state"], status["unknown"], status["accepted"]) == ("unknown", 3, 0)
    assert w.pending_records == 3 and len(w._buffer) == 3  # nothing released or re-planned
    w.emit(rec.admission, space="alpha", note_key="later", admitted_at=clock.now, size=1, category="todo")
    clock.advance(seconds=300)
    await w.flush_if_due()  # replay verbatim, then the next take
    assert len(spool.batches) == 3 and spool.batches[1] == spool.batches[0]
    assert not set(e.event_id for e in spool.batches[2]) & set(e.event_id for e in spool.batches[0])
    await w.flush_if_due()
    admissions = [r for r in records_of(storage) if r["kind"] == "admission"]
    assert len(admissions) == len({r["id"] for r in admissions}) == 3
    assert w.intake_status()["state"] == "ok" and w.intake_status()["accepted"] == 4


async def test_cancelled_commit_keeps_its_owned_operation_and_settles_it():
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    w, _ = make_writer(storage, clock, spool=spool)
    gate, entered = asyncio.Event(), asyncio.Event()
    begin = spool.start

    def gated(method, *args, **kwargs):
        if method != "append_pending_batch" or gate.is_set():
            return begin(method, *args, **kwargs)
        future = asyncio.get_running_loop().create_future()

        async def later():
            entered.set()
            await gate.wait()
            outcome = begin(method, *args, **kwargs)
            future.set_result(await outcome.wait())
        asyncio.get_running_loop().create_task(later())
        from live_mem.core.operational import Operation
        return Operation(future)

    spool.start = gated
    clock.advance(seconds=1)
    flush = asyncio.create_task(w.flush_if_due())
    await entered.wait()
    flush.cancel()
    with pytest.raises(asyncio.CancelledError):
        await flush
    assert w.intake_status()["state"] == "unknown" and spool.rows == {}
    gate.set()
    clock.advance(seconds=300)
    await w.flush_if_due()
    assert spool.calls.count("append_pending_batch") == 2  # the owned outcome, then the next take
    assert [r["event"] for r in records_of(storage)] == ["writer_started"]


async def test_long_export_outage_keeps_accepted_records_and_bounds_the_spool(monkeypatch):
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    make_space(storage)
    w, _ = make_writer(storage, clock, spool=spool)
    storage.fail_puts, storage.fail_prefix = 10**9, store.SEGMENT_PREFIX
    for step in range(80):  # 80 groups: beyond the former 64-segment RAM limit
        _admit(w, f"s{step}-", 2, clock)
        clock.advance(seconds=301)
        await w.flush_if_due()
    assert w.intake_status()["accepted"] == 161 and storage.segments() == {}
    rows = len(spool.unexported())
    monkeypatch.setattr(writer_module, "MAX_SPOOL_ROWS", rows)
    monkeypatch.setattr(writer_module, "BUFFER_CAP", 3)
    accepted = [w.emit(rec.admission, space="alpha", note_key=f"x{i}", admitted_at=clock.now, size=1,
                       category="todo") for i in range(5)]
    clock.advance(seconds=1)
    await w.flush_if_due()
    assert accepted == [True] * 3 + [False] * 2
    assert w.intake_status()["state"] == "spool_full" and len(spool.unexported()) == rows
    monkeypatch.setattr(writer_module, "MAX_SPOOL_ROWS", 10**6)
    storage.fail_puts = 0
    for _ in range(8):
        clock.advance(seconds=61)
        await w.flush_if_due()
    admissions = [r for r in records_of(storage) if r["kind"] == "admission"]
    assert len(admissions) == len({r["id"] for r in admissions}) == 163
    loads = [await load_segment_day(storage, T0.date())]
    assert cov.compute_coverage(loads, T0, clock.now).dropped_records == {"alpha": 2}
    assert {e.source_revision for e in spool.unexported()} == {sp.seq_label(w._seq)}
    assert w.intake_status()["spool_rows"] == len(spool.unexported())


async def test_disk_full_keeps_submitted_records_and_never_touches_accepted_rows(tmp_path):
    from contextlib import contextmanager
    directory = tmp_path / "operational"
    directory.mkdir(mode=0o700)
    spool, runtime = real_spool(directory, create=True)
    try:
        storage, clock = FakeStorage(), Clock()
        make_space(storage)
        w, _ = make_writer(storage, clock, spool=spool)
        clock.advance(seconds=1)
        await w.flush_if_due()
        before = await spool.call("pending")
        original = runtime.store._connection
        # OperationalStore reuses one connection; restore its connection-scoped
        # page limit before retrying after the simulated disk-full condition.
        with original() as connection:
            previous_limit = connection.execute("PRAGMA max_page_count").fetchone()[0]

        @contextmanager
        def full(**kwargs):
            with original(**kwargs) as c:
                c.execute(f"PRAGMA max_page_count={c.execute('PRAGMA page_count').fetchone()[0]}")
                yield c
        runtime.store._connection = full
        for i in range(400):
            w.emit(rec.operation, space="alpha", family="consolidation", op=f"j{i}", rev=1,
                   state="succeeded", measures={f"m{k}": k for k in range(30)})
        clock.advance(seconds=1)
        await w.flush_if_due()
        assert w.intake_status()["state"] == "store_full" and len(w._buffer) == 400
        assert await spool.call("pending") == before
        assert runtime.store.status.state.value == "degraded"
        assert runtime.store.status.code == "store_full"
        buffered = tuple(w._buffer)
        refused_chunk = w._chunk
        clock.advance(seconds=1)
        await w.flush_if_due()
        assert w._chunk > refused_chunk
        assert w.intake_status()["state"] == "store_full" and tuple(w._buffer) == buffered
        assert await spool.call("pending") == before
        assert runtime.store.status.state.value == "degraded"
        assert runtime.store.status.code == "store_full"
        runtime.store._connection = original
        with original() as connection:
            assert connection.execute(f"PRAGMA max_page_count={previous_limit}").fetchone()[0] == previous_limit
        clock.advance(seconds=300)
        await w.flush_if_due()
        await w.flush_if_due()
        operations = [r for r in records_of(storage) if r["kind"] == "operation"]
        assert len(operations) == len({r["id"] for r in operations}) == 400
        assert w.intake_status()["state"] == "ok" and not w._buffer
        assert runtime.store.status.state.value == "ready"
        assert runtime.store.status.code == "validated"
    finally:
        await runtime.close()


async def test_late_export_after_seal_is_unioned_by_the_next_seal():
    storage, clock, spool = MaintStorage(), Clock(), MemorySpool()
    make_space(storage)
    a, registry = make_writer(storage, clock, spool=spool, writer_id=A)
    for i in range(300):
        a.emit(rec.operation, space="alpha", family="consolidation", op=f"late{i}", rev=1, state="succeeded")
    clock.advance(seconds=1)
    await a.flush_if_due()  # durably accepted; the process then dies before export
    b, _ = make_writer(storage, clock, spool=MemorySpool(), writer_id=B)
    clock.advance(seconds=300)
    await b.flush_if_due()
    clock.now = T0 + timedelta(days=1, hours=3)
    calls = len(spool.calls)
    report = await run_maintenance(storage, registry.cache, registry, now=clock.now, retention_days=62)
    assert report.sealed_days == [T0.date().isoformat()]
    assert len(spool.calls) == calls and spool.unexported()  # maintenance never reads the spool
    restarted, _ = make_writer(storage, clock, spool=spool, writer_id="c" * 32)
    await restarted.flush_if_due()
    assert [k for k in storage.segments() if f"/{A}-" in k]  # the late segment
    report = await run_maintenance(storage, registry.cache, registry, now=clock.now, retention_days=62)
    assert report.sealed_days == [T0.date().isoformat()] and not storage.segments()
    load = await load_day(storage, registry.cache, T0.date())
    newest = sorted(k for k in storage.objects if k.startswith(store.day_key(T0.date())))[-1]
    assert json.loads(storage.objects[newest].split("\n", 1)[0]).get("container") == 2
    assert len([r for r in load.records.values() if r["kind"] == "operation"]) == 300
    assert {s.writer for s in load.segments} == {A, B}  # union, sealed history kept


async def test_age_expiry_never_retires_unexported_spool_rows():
    storage, clock, spool = MaintStorage(), Clock(), MemorySpool()
    make_space(storage)
    a, registry = make_writer(storage, clock, spool=spool, writer_id=A)
    _admit(a, "n", 2, clock)
    clock.advance(seconds=1)
    await a.flush_if_due()  # the process dies with the obligation unexported
    rows = list(spool.unexported())
    later = T0 + timedelta(days=90)
    await run_maintenance(storage, registry.cache, registry, now=later, retention_days=62)
    assert spool.unexported() == rows  # age cleanup only deletes exported history
    clock.now = later
    restarted, _ = make_writer(storage, clock, spool=spool, writer_id=B)
    await restarted.flush_if_due()
    assert not [e for e in spool.unexported() if e.incarnation == A]
    assert len([r for r in records_of(storage) if r["kind"] == "admission"]) == 2
    report = await run_maintenance(storage, registry.cache, registry, now=later, retention_days=62)
    assert report.expired_days == [T0.date().isoformat()]  # then the unchanged age policy applies
    gaps = cov.compute_coverage([], T0, T0 + timedelta(hours=1),
                                retained_from=store.day_start(later.date() - timedelta(days=62))).gaps
    assert [g["cause"] for g in gaps] == ["retention_expired"]


async def test_restart_keeps_capture_generation_and_actor_after_delete_and_restore():
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    make_space(storage, created_at="C1")
    a, registry = make_writer(storage, clock, spool=spool, writer_id=A)
    _admit(a, "n", 2, clock)
    clock.advance(seconds=1)
    await a.flush_if_due()
    old_gen, _ = await registry.verified("alpha", "C1")
    # The process dies; the space is then deleted and restored (new generation).
    make_space(storage, created_at="C2")
    b, registry_b = make_writer(storage, clock, spool=spool, writer_id=B)
    new_gen = await registry_b.start_new("alpha", "C2")
    clock.advance(seconds=300)
    await b.flush_if_due()
    admissions = [r for r in records_of(storage) if r["kind"] == "admission"]
    assert {(r["gen"], r["writer"], r["agent_id"]) for r in admissions} == {(old_gen, A, AGENT)}
    assert new_gen not in (None, old_gen)
    assert await registry_b.verified("alpha", "C2") == (new_gen, "ok")  # old rows are never served


async def test_take_is_one_bounded_transaction_and_overflow_is_a_counted_drop(monkeypatch):
    monkeypatch.setattr(writer_module, "ROW_BYTES", 2048)
    monkeypatch.setattr(writer_module, "MAX_TAKE_ROWS", 6)
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    make_space(storage)
    w, _ = make_writer(storage, clock, spool=spool)
    _admit(w, "n", 60, clock)
    clock.advance(seconds=300)
    await w.flush_if_due()
    assert spool.calls.count("append_pending_batch") == 1
    load = await load_segment_day(storage, T0.date())
    admissions = [r for r in load.records.values() if r["kind"] == "admission"]
    dropped = load.segments[0].dropped_by_space.get("alpha", 0)
    assert dropped > 0 and len(admissions) + dropped == 60
    assert w.intake_status()["dropped"] == dropped and w.intake_status()["accepted"] == len(admissions) + 1


@pytest.mark.parametrize("damage", ["missing_part", "hole"])
async def test_invalid_spool_group_is_never_exported_or_pruned(damage):
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    a, _ = make_writer(storage, clock, spool=spool, writer_id=A)
    for _ in range(2):  # two contiguous chunks of one open group
        clock.advance(seconds=1)
        a.emit(rec.lifecycle, event="writer_active", at=clock.now)
        await a.flush_if_due()
    key = sorted(spool.rows)[0]
    payload = json.loads(spool.rows[key][0].payload)
    if damage == "missing_part":
        payload["parts"] = 2
    else:  # chunk 0 ends before chunk 1 starts: an unprovable interval
        payload["to"] = rec.iso(rec.parse_time(payload["to"]) - timedelta(milliseconds=500))
    damaged = sp.row_event(payload)
    spool.rows[key][0] = damaged
    b, _ = make_writer(storage, clock, spool=spool, writer_id=B)
    clock.advance(seconds=300)
    await b.flush_if_due()
    assert not [k for k in storage.segments() if f"/{A}-" in k] and spool.rows[key][0] == damaged
    assert len([e for e in spool.unexported() if e.incarnation == A]) == 2
    assert [k for k in storage.segments() if f"/{B}-" in k]  # later groups still export
    assert b.intake_status()["invalid_groups"] == 1


async def test_store_refusal_before_commit_keeps_the_take_in_memory():
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    w, _ = make_writer(storage, clock, spool=spool)
    spool.fail["append_pending_batch"] = StoreError("store_busy")
    w.observe_http("/mcp", 200, 3)
    clock.advance(seconds=1)
    await w.flush_if_due()
    assert w.intake_status()["state"] == "store_busy" and spool.rows == {} and len(w._buffer) == 1
    clock.advance(seconds=300)
    await w.flush_if_due()
    services = [r for r in records_of(storage) if r["kind"] == "service"]
    assert [s["paths"]["/mcp"]["requests"] for s in services] == [1]  # deltas restored, once


async def test_segment_is_acknowledged_only_after_an_identical_read_back():
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    w, _ = make_writer(storage, clock, spool=spool)
    storage.put_override = lambda key, content: content.replace('"writer_started"', '"writer_stopped"')
    clock.advance(seconds=300)
    await w.flush_if_due()
    assert "acknowledge_export" not in spool.calls and spool.unexported()
    assert w.intake_status()["export_error"] == "segment_write_failed"
    storage.put_override = None
    clock.advance(seconds=61)
    await w.flush_if_due()
    assert [r["event"] for r in records_of(storage)] == ["writer_started"]
    assert spool.calls.count("acknowledge_export") == 1


@pytest.mark.parametrize("lost_reply", [None, "acknowledge_export", "prune_exported"])
async def test_warm_index_learns_a_recovered_group_even_when_its_retirement_reply_is_lost(lost_reply):
    # Round-1 finding R1-F1 (PR #1508): ingestion must not depend on a clean retirement.
    from live_mem.core.analytics.index import AnalyticsIndex
    storage, clock, spool = FakeStorage(), Clock(), MemorySpool()
    make_space(storage)
    a, registry = make_writer(storage, clock, spool=spool, writer_id=A)
    a.emit(rec.operation, space="alpha", family="consolidation", op="j1", rev=1, state="succeeded")
    clock.advance(seconds=1)
    await a.flush_if_due()  # accepted, then the process dies
    gen, _ = await registry.verified("alpha", "2026-10-01T00:00:00+00:00")
    b, _ = make_writer(storage, clock, spool=spool, writer_id=B)
    b.index = AnalyticsIndex()
    b.index.ready = True  # already warmed: it never reloads this readable day
    if lost_reply:
        spool.unknown.add(lost_reply)
    clock.advance(seconds=1)
    await b.flush_if_due()
    await b.flush_if_due()  # reload the backlog after the uncertain retirement
    assert [r["op"] for r in records_of(storage) if r["kind"] == "operation"] == ["j1"]
    assert list(b.index.view([("alpha", gen)], admin=True).ops[("alpha", gen)]) == [("consolidation", "j1")]
    assert not [e for e in spool.unexported() if e.incarnation == A] and spool._exported() == ()
