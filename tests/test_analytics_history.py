"""Durable analytics history, STATS-1a (#694, PORTAL_ANALYTICS_V170.md §6).

Deterministic clock and an in-memory storage double with failure injection;
no real S3, network, LLM or Graph dependency.
"""

from __future__ import annotations

import asyncio
import json
import threading
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from live_mem.core import analytics
from live_mem.core.analytics import coverage as cov
from live_mem.core.analytics import records as rec
from live_mem.core.analytics import store, writer as writer_module
from live_mem.core.analytics import start_analytics as REAL_START_ANALYTICS
from live_mem.core.analytics.generations import (
    GenerationRegistry,
    encode_generation,
    Generation,
    generation_key,
)
from live_mem.core.analytics.store import MutableObjectCache, load_segment_day, parse_segment
from live_mem.core.analytics.writer import AnalyticsWriter

from tests.analytics_history_support import (
    T0, Clock, FakeStorage, MemorySpool, make_space, make_writer, _status, records_of, op,
)


@pytest.mark.parametrize("sealed", [False, True])
async def test_history_parser_leaves_event_loop_available(monkeypatch, sealed):
    """A loop callback must run while either real parser is suspended."""
    storage, clock = FakeStorage(), Clock()
    writer, registry = make_writer(storage, clock)
    clock.advance(seconds=300)
    await writer.flush_if_due()
    if sealed:
        from live_mem.core.analytics.maintenance import MaintenanceReport, seal_day
        await seal_day(storage, registry.cache, registry, T0.date(),
                       T0 + timedelta(days=2), MaintenanceReport())
    parser_name = "parse_day" if sealed else "parse_segment"
    parser = getattr(store, parser_name)
    loop = asyncio.get_running_loop()
    entered, release = asyncio.Event(), threading.Event()

    def blocked_parser(*args):
        loop.call_soon_threadsafe(entered.set)
        if not release.wait(2):
            raise RuntimeError("parser blocked its own release callback")
        return parser(*args)

    monkeypatch.setattr(store, parser_name, blocked_parser)
    task = asyncio.create_task(store.load_day(storage, registry.cache, T0.date()))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        release.set()
        loaded = await task
        assert loaded.records and not loaded.unreadable
    finally:
        release.set()
        await asyncio.gather(task, return_exceptions=True)


# ── records ─────────────────────────────────────────────────────────────


def test_builders_refuse_free_text_and_unknown_values():
    for code in (*range(32), 127):
        with pytest.raises(rec.RecordError, match="label_invalid"):
            rec.admission(space="alpha", note_key="k", admitted_at=T0, size=1,
                          agent="before" + chr(code) + "after", category="observation")
    assert rec.admission(space="alpha", note_key="k", admitted_at=T0, size=1,
                         agent="é \u2028", category="observation")["agent"] == "é \u2028"
    with pytest.raises(rec.RecordError):
        rec.operation(**op("alpha", "consolidation", "j1", 1, "failed"), measures={"note": "text"})
    with pytest.raises(rec.RecordError):
        rec.operation(**op("alpha", "consolidation", "j1", 1, "failed"), error="Provider said: boom")
    with pytest.raises(rec.RecordError):
        rec.operation(**op("alpha", "graph", "j1", 1, "failed"))
    with pytest.raises(rec.RecordError):
        rec.admission(space="alpha", note_key="k", admitted_at=T0, size=1, category="secret")
    with pytest.raises(rec.RecordError):
        rec.snapshot(as_of=T0, space="alpha", destination="d")
    with pytest.raises(rec.RecordError):
        rec.operation(**op("../x", "consolidation", "j1", 1, "failed"))
    good = rec.operation(
        **op("alpha", "consolidation", "j1", 1, "succeeded"),
        measures={"notes_processed": 3, "batches_ok": True, "oldest_at": T0},
    )
    assert good["notes_processed"] == 3 and good["oldest_at"] == rec.iso(T0)


def test_admission_never_stores_note_key_and_ids_are_per_generation():
    note_key = "alpha/live/20261012T100000_agent_observation_abcd.md"
    built = rec.admission(space="alpha", note_key=note_key, admitted_at=T0, size=12,
                          agent="agent", category="observation")
    first = rec.finalize(built, writer="a" * 32, gen="1" * 32)
    replay = rec.finalize(built, writer="b" * 32, gen="1" * 32)
    other_gen = rec.finalize(built, writer="a" * 32, gen="2" * 32)
    assert note_key not in json.dumps(first)
    assert "_ident" not in first
    assert first["id"] == replay["id"]  # another writer replays the same admission
    assert first["id"] != other_gen["id"]
    assert first["agent_id"] is None  # legacy labels never become identity
    known = rec.admission(space="alpha", note_key=note_key, admitted_at=T0, size=12,
                          agent="renamed", category="observation",
                          agent_id="00000000-0000-0000-0000-000000000001")
    identified = rec.finalize(known, writer="a" * 32, gen="1" * 32)
    assert identified["agent_id"] == known["agent_id"]
    assert identified["id"] == first["id"]  # authorship extension cannot defeat dedup
    with pytest.raises(rec.RecordError, match="agent_id_invalid"):
        rec.admission(space="alpha", note_key=note_key, admitted_at=T0, size=12,
                      agent_id="display-name", category="observation")


def test_same_job_id_in_two_spaces_stays_two_operations():
    a = rec.finalize(rec.operation(**op("alpha", "consolidation", "job", 1, "succeeded")),
                     writer="a" * 32, gen="1" * 32)
    b = rec.finalize(rec.operation(**op("beta", "consolidation", "job", 1, "succeeded")),
                     writer="a" * 32, gen="1" * 32)
    assert a["id"] != b["id"]
    assert rec.operation_identity(a) != rec.operation_identity(b)


def _stored(state, rev, at):
    record = rec.finalize(rec.operation(**op("alpha", "consolidation", "j", rev, state)),
                          writer="a" * 32, gen="1" * 32)
    record["recorded_at"] = rec.iso(at)
    return record


def test_winner_keeps_terminal_over_later_active_and_takes_corrections():
    terminal = _stored("succeeded", 1, T0)
    late_active = _stored("running", 2, T0 + timedelta(minutes=5))  # replayed, higher rev
    winners = cov.resolve_operations([terminal, late_active], writer_ends={}, live_writer="a" * 32)
    assert list(winners.values())[0]["state"] == "succeeded"
    correction = _stored("failed", 3, T0 + timedelta(minutes=9))
    winners = cov.resolve_operations([terminal, late_active, correction], writer_ends={},
                                     live_writer="a" * 32)
    assert [w["state"] for w in winners.values()] == ["failed"]


def _segment(records, writer="a" * 32, seq=0, start=T0, end=T0 + timedelta(minutes=1)):
    key = store.segment_key(start.date(), writer, seq)
    return key, store.encode_segment(writer=writer, seq=seq, start=start, end=end,
                                     records=records, dropped_by_space={})


def test_unknown_version_or_kind_fails_the_whole_object_and_extra_fields_are_ignored():
    record = rec.finalize(rec.lifecycle(event="writer_started", at=T0), writer="a" * 32, gen=None)
    record["recorded_at"] = rec.iso(T0)
    key, body = _segment([dict(record, future_field=1)])
    info, rows = parse_segment(key, body)
    assert rows[0]["future_field"] == 1 and info.writer == "a" * 32
    for mutate in ({"v": 2}, {"kind": "mystery"}):
        _, bad = _segment([dict(record, **mutate)])
        with pytest.raises(rec.RecordError):
            parse_segment(key, bad)
    header, *rest = body.split("\n")
    with pytest.raises(rec.RecordError):
        parse_segment(key, "\n".join([header.replace('"v":1', '"v":2', 1), *rest]))


# ── writer ──────────────────────────────────────────────────────────────


async def test_flush_triggers_on_age_count_and_heartbeat():
    storage, clock = FakeStorage(), Clock()
    w, _ = make_writer(storage, clock)
    clock.advance(seconds=299)
    await w.flush_if_due()
    assert storage.puts == []  # writer_started is 299 s old
    clock.advance(seconds=1)
    await w.flush_if_due()
    assert len(storage.puts) == 1
    for i in range(writer_module.FLUSH_COUNT):
        w.emit(rec.lifecycle, event="writer_started", at=T0 + timedelta(seconds=i))
    await w.flush_if_due()
    assert len(storage.puts) == 2
    clock.advance(seconds=899)
    await w.flush_if_due()
    assert len(storage.puts) == 2
    clock.advance(seconds=1)
    await w.flush_if_due()
    key, body = storage.puts[-1]
    info, rows = parse_segment(key, body)
    assert rows == [] and info.end == clock.now  # heartbeat proves liveness


async def test_segments_never_cross_utc_midnight():
    storage, clock = FakeStorage(), Clock(datetime(2026, 10, 12, 23, 59, tzinfo=timezone.utc))
    w, _ = make_writer(storage, clock)
    clock.advance(seconds=30)
    w.emit(rec.lifecycle, event="writer_started", at=clock.now)
    clock.advance(seconds=40)  # 00:00:10 next day
    w.emit(rec.lifecycle, event="writer_stopped", at=clock.now)
    await w.flush_if_due()
    keys = sorted(storage.segments())
    assert [k.split("/")[4] for k in keys] == ["2026-10-12", "2026-10-13"]
    first, rows_first = parse_segment(keys[0], storage.objects[keys[0]])
    second, rows_second = parse_segment(keys[1], storage.objects[keys[1]])
    midnight = datetime(2026, 10, 13, tzinfo=timezone.utc)
    assert first.end == midnight and second.start == midnight
    assert {r["event"] for r in rows_first} == {"writer_started"}
    # #697: the first flush of a UTC day restates what the writer collects.
    assert [r["event"] for r in rows_second] == ["writer_stopped", "writer_active"]
    assert rows_second[1]["collects"] == sorted(rec.COLLECTED_DOMAINS)


async def test_failed_put_retries_same_key_with_frozen_bytes_and_no_double_count():
    storage, clock = FakeStorage(), Clock()
    make_space(storage)
    spool = MemorySpool()
    w, _ = make_writer(storage, clock, spool=spool)
    w.emit(rec.operation, **op("alpha", "consolidation", "j1", 1, "succeeded"))
    storage.fail_puts, storage.apply_then_raise = 1, True
    storage.fail_prefix = store.SEGMENT_PREFIX
    clock.advance(seconds=300)
    await w.flush_if_due()
    # OP4: durably accepted locally, but the applied-then-failed PUT is unconfirmed.
    assert w.live_state().durable_end == T0 + timedelta(seconds=300)
    assert w.intake_status()["exported_end"] == rec.iso(T0)
    assert spool.unexported() and spool.calls.count("prune_exported") == 0
    w.emit(rec.lifecycle, event="writer_stopped", at=clock.now)
    clock.advance(seconds=1)
    await w.flush_if_due()  # inside backoff: nothing sent
    clock.advance(seconds=10)
    await w.flush_if_due()
    segment_puts = [p for p in storage.puts if p[0].startswith(store.SEGMENT_PREFIX)]
    assert segment_puts[0] == segment_puts[1]  # same key, same bytes
    load = await load_segment_day(storage, T0.date())
    operations = [r for r in load.records.values() if r["kind"] == "operation"]
    assert len(operations) == 1
    assert w.intake_status()["exported_end"] == rec.iso(T0 + timedelta(seconds=300))
    assert [e.source_revision for e in spool.unexported()] == ["seq-0000000001"]  # only the open group


async def test_buffer_overflow_counts_drops_per_space_and_opens_a_space_gap(monkeypatch):
    monkeypatch.setattr(writer_module, "BUFFER_CAP", 3)
    storage, clock = FakeStorage(), Clock()
    make_space(storage)
    w, _ = make_writer(storage, clock)  # writer_started occupies one slot
    accepted = [
        w.emit(rec.admission, space="alpha", note_key=f"n{i}", admitted_at=T0, size=1,
               category="observation")
        for i in range(5)
    ]
    assert accepted == [True, True, False, False, False]
    clock.advance(seconds=300)
    await w.flush_if_due()
    load = await load_segment_day(storage, T0.date())
    assert load.segments[0].dropped_by_space == {"alpha": 3}
    coverage = cov.compute_coverage([load], T0, clock.now)
    assert coverage.dropped_records == {"alpha": 3}
    assert coverage.space_gaps == [
        {"scope": "alpha", "from": rec.iso(T0), "to": rec.iso(clock.now), "cause": "buffer_dropped"}
    ]
    assert not coverage.complete


async def test_emit_never_raises_into_business_code_when_storage_fails():
    storage, clock = FakeStorage(), Clock()
    storage.fail_all = True
    w, _ = make_writer(storage, clock)
    assert w.emit(rec.operation, **op("alpha", "nope", "j", 1, "failed")) is False
    assert w.emit(rec.operation, **op("alpha", "consolidation", "j", 1, "failed")) is True
    w.observe_http("/mcp", "not-a-status", 1.0)
    clock.advance(seconds=300)
    await w.flush_if_due()  # gen resolution and PUT fail; nothing raises
    assert w.pending_records == 2  # lifecycle + operation still pending
    storage.fail_all = False
    clock.advance(seconds=60)
    await w.flush_if_due()
    rows = records_of(storage)
    stored_op = next(r for r in rows if r["kind"] == "operation")
    assert stored_op["gen"] is None  # never served
    info, _ = parse_segment(*next(iter(storage.segments().items())))
    assert info.dropped_by_space == {"alpha": 1}  # the invalid record is a visible gap


async def test_cancelled_flush_never_loses_buffered_records():
    storage, clock = FakeStorage(), Clock()
    make_space(storage)
    w, _ = make_writer(storage, clock)
    w.emit(rec.operation, **op("alpha", "consolidation", "j1", 1, "running"))
    storage.get_gate, storage.get_entered = asyncio.Event(), asyncio.Event()
    clock.advance(seconds=300)
    task = asyncio.create_task(w.flush_if_due())
    await storage.get_entered.wait()  # blocked in generation resolution
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert w.pending_records == 2
    storage.get_gate = None
    await w.flush_if_due()
    assert {r["kind"] for r in records_of(storage)} == {"lifecycle", "operation"}


async def test_stop_appends_writer_stopped_and_bounds_the_final_flush(monkeypatch):
    storage, clock = FakeStorage(), Clock()
    w, _ = make_writer(storage, clock)
    await w.stop()
    events = [r["event"] for r in records_of(storage)]
    assert events == ["writer_started", "writer_stopped"]
    assert w.emit(rec.lifecycle, event="writer_started", at=T0) is False

    monkeypatch.setattr(writer_module, "SHUTDOWN_FLUSH_SECONDS", 0.05)
    hung = FakeStorage()
    hung.put_gate = asyncio.Event()  # never released
    w2, _ = make_writer(hung, Clock())
    await asyncio.wait_for(w2.stop(), 2)
    assert hung.segments() == {}  # coverage ends at the last durable segment


# ── restart, coverage, deduplication ───────────────────────────────────


async def test_restart_turns_in_process_active_operations_unknown_but_keeps_long_jobs():
    storage, clock = FakeStorage(), Clock()
    make_space(storage)
    a, _ = make_writer(storage, clock, writer_id="a" * 32)
    a.emit(rec.operation, **op("alpha", "consolidation", "c1", 1, "running"))
    a.emit(rec.operation, **op("alpha", "long_document", "g1", 1, "running"))
    clock.advance(seconds=300)
    await a.flush_if_due()
    a_end = clock.now
    clock.advance(minutes=10)  # crash: no writer_stopped
    b, _ = make_writer(storage, clock, writer_id="b" * 32)
    clock.advance(seconds=300)
    await b.flush_if_due()
    load = await load_segment_day(storage, T0.date())
    winners = cov.resolve_operations(
        load.records.values(), writer_ends=cov.writer_coverage_ends([load]), live_writer=b.writer_id
    )
    by_family = {k[2]: v for k, v in winners.items()}
    assert by_family["consolidation"]["state"] == "unknown"
    assert by_family["consolidation"]["reason"] == "process_restarted"
    assert by_family["consolidation"]["finished_at"] == rec.iso(a_end)
    assert by_family["long_document"]["state"] == "running"
    # The live writer's own active operations stay active.
    live = cov.resolve_operations(load.records.values(), writer_ends={}, live_writer=a.writer_id)
    assert {v["state"] for v in live.values()} == {"running"}


async def test_coverage_reports_collection_start_outage_and_pending_records():
    storage, clock = FakeStorage(), Clock()
    a, _ = make_writer(storage, clock, writer_id="a" * 32)
    clock.advance(seconds=300)
    await a.flush_if_due()
    await a.stop()
    a_end = a.live_state().durable_end  # 1 ms after its last record
    clock.advance(minutes=30)
    b, _ = make_writer(storage, clock, writer_id="b" * 32)
    b_start = clock.now
    clock.advance(minutes=5)
    b.emit(rec.lifecycle, event="writer_started", at=clock.now)
    load = await load_segment_day(storage, T0.date())
    window = (T0 - timedelta(hours=1), clock.now)
    coverage = cov.compute_coverage([load], *window, live=b.live_state())
    assert coverage.gaps == [
        {"from": rec.iso(window[0]), "to": rec.iso(T0), "cause": "collection_not_started"},
        {"from": rec.iso(a_end), "to": rec.iso(b_start), "cause": "process_down"},
    ]
    assert coverage.pending_records == 2 and coverage.collection_started_at == T0
    covered = (a_end - T0) + (clock.now - b_start)
    assert coverage.ratio == round(covered / (window[1] - window[0]), 6)


async def test_live_interval_joins_durable_segments_without_seams():
    storage, clock = FakeStorage(), Clock(T0 + timedelta(microseconds=123456))
    w, _ = make_writer(storage, clock)
    clock.advance(seconds=300, microseconds=654321)
    await w.flush_if_due()
    clock.advance(seconds=7, microseconds=999)
    load = await load_segment_day(storage, T0.date())
    coverage = cov.compute_coverage([load], w.started_at, clock.now, live=w.live_state())
    assert coverage.gaps == [] and coverage.ratio == 1.0


async def test_unreadable_segment_makes_its_day_a_source_unreachable_gap():
    storage, clock = FakeStorage(), Clock()
    w, _ = make_writer(storage, clock)
    clock.advance(seconds=300)
    await w.flush_if_due()
    key = next(iter(storage.segments()))
    storage.objects[key] = storage.objects[key].replace('"v":1', '"v":9', 1)
    load = await load_segment_day(storage, T0.date())
    assert load.unreadable == ["unknown_version"] and load.records == {}
    coverage = cov.compute_coverage([load], T0, clock.now)
    assert [g["cause"] for g in coverage.gaps] == ["source_unreachable"]
    assert coverage.ratio == 0.0


async def test_replayed_observation_from_another_writer_counts_once():
    storage, clock = FakeStorage(), Clock()
    make_space(storage)
    a, registry = make_writer(storage, clock, writer_id="a" * 32)
    b = AnalyticsWriter(storage, registry, clock=clock, writer_id="b" * 32, health_probes={},
                        spool=MemorySpool())
    for w in (a, b):
        w.emit(rec.operation, **op("alpha", "long_document", "g1", 2, "succeeded"))
    clock.advance(seconds=300)
    await a.flush_if_due()
    await b.flush_if_due()
    load = await load_segment_day(storage, T0.date())
    assert len([r for r in load.records.values() if r["kind"] == "operation"]) == 1


# ── round-1 findings (R1-F1..F3) ────────────────────────────────────────


async def test_r1_f1_buffered_record_keeps_the_generation_known_at_append():
    storage, clock = FakeStorage(), Clock()
    make_space(storage, created_at="C1")
    w, registry = make_writer(storage, clock)
    w.emit(rec.admission, space="alpha", note_key="n0", admitted_at=T0, size=1, category="todo")
    clock.advance(seconds=300)
    await w.flush_if_due()
    old_gen, _ = await registry.verified("alpha", "C1")
    w.emit(rec.admission, space="alpha", note_key="n1", admitted_at=clock.now, size=1,
           category="todo")
    # Deleted and re-created before the buffered admission is flushed.
    registry.invalidate("alpha")
    make_space(storage, created_at="C2")
    w.emit(rec.admission, space="alpha", note_key="n2", admitted_at=clock.now, size=1,
           category="todo")
    clock.advance(seconds=300)
    await w.flush_if_due()
    new_gen, reason = await registry.verified("alpha", "C2")
    assert reason == "ok" and new_gen != old_gen
    by_size = {}
    for r in records_of(storage):
        if r["kind"] == "admission":
            by_size.setdefault(r["gen"], []).append(r)
    assert len(by_size[old_gen]) == 2 and len(by_size[new_gen]) == 1


async def test_r1_f1_unbound_record_is_never_served_after_a_lifecycle_event():
    storage, clock = FakeStorage(), Clock()
    make_space(storage, created_at="C1")
    w, registry = make_writer(storage, clock)
    w.emit(rec.admission, space="alpha", note_key="n1", admitted_at=T0, size=1, category="todo")
    registry.invalidate("alpha")  # space_delete hook before the first flush
    make_space(storage, created_at="C2")
    clock.advance(seconds=300)
    await w.flush_if_due()
    admission = next(r for r in records_of(storage) if r["kind"] == "admission")
    assert admission["gen"] is None


async def test_r2_f1_lifecycle_event_during_a_flush_never_reuses_a_stale_resolution():
    storage, clock = FakeStorage(), Clock()
    make_space(storage, "alpha", created_at="C1")
    make_space(storage, "beta", created_at="B1")
    w, registry = make_writer(storage, clock)
    w.emit(rec.admission, space="alpha", note_key="a1", admitted_at=T0, size=1, category="todo")
    w.emit(rec.admission, space="beta", note_key="b1", admitted_at=T0, size=1, category="todo")
    entered, release = asyncio.Event(), asyncio.Event()
    storage.pause_once = {"beta/_meta.json": (entered, release)}
    clock.advance(seconds=300)
    flush = asyncio.create_task(w.flush_if_due())
    await entered.wait()  # alpha resolved (C1), flush now awaiting beta
    old_gen, _ = await registry.verified("alpha", "C1")
    registry.invalidate("alpha")  # deleted and re-created meanwhile
    make_space(storage, "alpha", created_at="C2")
    w.emit(rec.admission, space="alpha", note_key="a2", admitted_at=clock.now, size=1,
           category="todo")
    release.set()
    await flush
    new_gen, reason = await registry.verified("alpha", "C2")
    assert reason == "ok" and new_gen not in (None, old_gen)
    alpha = {r["recorded_at"]: r["gen"] for r in records_of(storage)
             if r["kind"] == "admission" and r["space"] == "alpha"}
    assert sorted(alpha.values(), key=str) == sorted([None, new_gen], key=str)
    assert registry.binding("alpha")[1] == new_gen  # no stale memory from the old resolution


async def test_r2_f1_resolution_interrupted_by_a_lifecycle_event_is_not_remembered():
    storage, clock = FakeStorage(), Clock()
    make_space(storage, "alpha", created_at="C1")
    w, registry = make_writer(storage, clock)
    w.emit(rec.admission, space="alpha", note_key="a1", admitted_at=T0, size=1, category="todo")
    entered, release = asyncio.Event(), asyncio.Event()
    storage.pause_once = {"alpha/_meta.json": (entered, release)}
    clock.advance(seconds=300)
    flush = asyncio.create_task(w.flush_if_due())
    await entered.wait()  # alpha's resolution has read C1 and is in flight
    registry.invalidate("alpha")
    make_space(storage, "alpha", created_at="C2")
    w.emit(rec.admission, space="alpha", note_key="a2", admitted_at=clock.now, size=1,
           category="todo")
    release.set()
    await flush
    new_gen, reason = await registry.verified("alpha", "C2")
    assert reason == "ok"
    alpha = [r["gen"] for r in records_of(storage) if r["kind"] == "admission"]
    assert sorted(alpha, key=str) == sorted([None, new_gen], key=str)
    assert registry.binding("alpha")[1] == new_gen


async def test_r1_f2_interval_is_covered_only_when_every_part_is_durable(monkeypatch):
    monkeypatch.setattr(writer_module, "MAX_SEGMENT_RECORDS", 2)
    storage, clock = FakeStorage(), Clock()
    w, _ = make_writer(storage, clock, writer_id="a" * 32)
    for i in range(4):  # 5 records with writer_started: parts of 2, 2, 1
        w.emit(rec.lifecycle, event="writer_started", at=T0 + timedelta(seconds=i))
    storage.fail_puts, storage.fail_prefix = 1, store.segment_key(T0.date(), "a" * 32, 1)
    clock.advance(seconds=300)
    await w.flush_if_due()
    assert w.intake_status()["exported_end"] == rec.iso(T0)  # part 0 alone proves nothing
    load = await load_segment_day(storage, T0.date())  # then the process crashes
    assert [(s.part, s.parts) for s in load.segments] == [(0, 3)]
    coverage = cov.compute_coverage([load], T0, clock.now)
    assert coverage.ratio == 0.0 and not coverage.complete
    assert cov.writer_coverage_ends([load]) == {}
    clock.advance(seconds=10)
    await w.flush_if_due()
    load = await load_segment_day(storage, T0.date())
    coverage = cov.compute_coverage([load], T0, T0 + timedelta(seconds=300))
    assert coverage.ratio == 1.0
    assert w.intake_status()["exported_end"] == rec.iso(T0 + timedelta(seconds=300))


async def test_r1_f3_same_revision_terminal_observation_wins_through_the_load_path():
    storage, clock = FakeStorage(), Clock()
    make_space(storage)
    a, registry = make_writer(storage, clock, writer_id="a" * 32)
    a.emit(rec.operation, **op("alpha", "consolidation", "j1", 1, "succeeded"))
    clock.advance(seconds=300)
    await a.flush_if_due()
    b = AnalyticsWriter(storage, registry, clock=clock, writer_id="b" * 32, health_probes={},
                        spool=MemorySpool())
    b.emit(rec.operation, **op("alpha", "consolidation", "j1", 1, "running"))  # later, same rev
    clock.advance(seconds=300)
    await b.flush_if_due()
    load = await load_segment_day(storage, T0.date())
    ops = [r for r in load.records.values() if r["kind"] == "operation"]
    assert [r["state"] for r in ops] == ["succeeded"]
    winners = cov.resolve_operations(load.records.values(),
                                     writer_ends=cov.writer_coverage_ends([load]),
                                     live_writer=b.writer_id)
    assert [w["state"] for w in winners.values()] == ["succeeded"]


# ── generations ─────────────────────────────────────────────────────────


async def test_first_sight_starts_a_generation_bound_to_created_at():
    storage, clock = FakeStorage(), Clock()
    make_space(storage, created_at="C1")
    w, registry = make_writer(storage, clock)
    w.emit(rec.admission, space="alpha", note_key="n", admitted_at=T0, size=3, category="todo")
    clock.advance(seconds=300)
    await w.flush_if_due()
    gen, reason = await registry.verified("alpha", "C1")
    assert reason == "ok" and gen is not None
    admission = next(r for r in records_of(storage) if r["kind"] == "admission")
    assert admission["gen"] == gen
    assert await registry.verified("alpha", "C2") == (None, "superseded")


@pytest.mark.parametrize("change", ["rebound", "closed", "superseded"])
async def test_positive_evidence_starts_a_new_generation(change):
    storage, clock = FakeStorage(), Clock()
    make_space(storage, created_at="C1")
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    old = Generation("alpha", "0" * 32, "C1", T0 - timedelta(days=2), None)
    if change == "rebound":
        old = Generation("alpha", "0" * 32, "C0", old.started_at, None)
    elif change == "closed":
        old = Generation("alpha", "0" * 32, "C1", old.started_at, T0 - timedelta(days=1))
    else:
        storage.objects[store.DISABLED_KEY] = json.dumps(
            {"v": 1, "id": "d" * 32, "disabled_at": rec.iso(T0 - timedelta(days=1))})
    storage.objects[generation_key("alpha")] = encode_generation(old)
    gen = await registry.for_write("alpha")
    assert gen not in (None, "0" * 32)
    assert await registry.verified("alpha", "C1") == (gen, "ok")


async def test_current_generation_is_reused_not_restarted():
    storage, clock = FakeStorage(), Clock()
    make_space(storage, created_at="C1")
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    current = Generation("alpha", "7" * 32, "C1", T0 - timedelta(days=2), None)
    storage.objects[generation_key("alpha")] = encode_generation(current)
    assert await registry.for_write("alpha") == "7" * 32
    assert storage.puts == []


@pytest.mark.parametrize("evidence", ["unreadable", "unknown_version", "marker_unreadable"])
async def test_ambiguous_evidence_never_starts_a_generation_or_serves_history(evidence):
    storage, clock = FakeStorage(), Clock()
    make_space(storage, created_at="C1")
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    current = Generation("alpha", "7" * 32, "C1", T0 - timedelta(days=2), None)
    storage.objects[generation_key("alpha")] = encode_generation(current)
    if evidence == "unreadable":
        storage.fail_get.add(generation_key("alpha"))
    elif evidence == "unknown_version":
        storage.objects[generation_key("alpha")] = encode_generation(current).replace('"v":1', '"v":2')
    else:
        storage.fail_get.add(store.DISABLED_KEY)
    assert await registry.for_write("alpha") is None
    assert storage.puts == []
    assert await registry.verified("alpha", "C1") == (None, "unverified")


async def test_absent_space_or_failed_read_back_yields_no_generation():
    storage, clock = FakeStorage(), Clock()
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    assert await registry.for_write("ghost") is None  # no _meta.json
    assert storage.puts == []
    make_space(storage, created_at="C1")
    storage.put_override = lambda key, content: content.replace('"C1"', '"C9"')
    assert await registry.for_write("alpha") is None
    assert await registry.verified("alpha", "C1") == (None, "superseded")


async def test_marker_supersedes_by_identity_even_when_clocks_went_backwards():
    storage, clock = FakeStorage(), Clock()
    make_space(storage, created_at="C1")
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    old = await registry.for_write("alpha")
    # A disabled process whose clock is behind the generation's start.
    clock.now = T0 - timedelta(hours=1)
    await registry.mark_disabled()
    marker = json.loads(storage.objects[store.DISABLED_KEY])
    assert rec.parse_time(marker["disabled_at"]) < T0
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    assert await registry.verified("alpha", "C1") == (None, "superseded")
    new = await registry.for_write("alpha")
    assert new not in (None, old)
    assert await registry.verified("alpha", "C1") == (new, "ok")
    second = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    await second.mark_disabled()  # another disabled run, same instant
    third = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    assert await third.verified("alpha", "C1") == (None, "superseded")


# ── mutable object cache ───────────────────────────────────────────────


async def test_cache_never_serves_a_stale_body_after_an_applied_then_failed_put():
    storage = FakeStorage()
    storage.objects["k"] = "old"
    cache = MutableObjectCache(storage)
    assert await cache.read("k") == "old"
    storage.fail_puts, storage.apply_then_raise = 1, True
    with pytest.raises(RuntimeError):
        await cache.write("k", "new")
    assert await cache.read("k") == "new"


async def test_cache_evicts_after_a_cancelled_put():
    storage = FakeStorage()
    storage.objects["k"] = "old"
    cache = MutableObjectCache(storage)
    await cache.read("k")
    storage.put_gate = asyncio.Event()
    task = asyncio.create_task(cache.write("k", "new"))
    await asyncio.sleep(0)
    storage.objects["k"] = "new"  # the backend applied it; the response is lost
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert await cache.read("k") == "new"


async def test_read_overlapping_a_rewrite_never_caches_the_old_body():
    storage = FakeStorage()
    storage.objects["k"] = "old"
    cache = MutableObjectCache(storage)
    gate = storage.get_gate = asyncio.Event()
    storage.get_entered = asyncio.Event()
    reader = asyncio.create_task(cache.read("k"))
    await storage.get_entered.wait()  # value "old" already fetched
    storage.get_gate = None
    await cache.write("k", "new")
    gate.set()
    assert await reader == "old"  # a read that started first may return it
    assert await cache.read("k") == "new"


# ── service and health ─────────────────────────────────────────────────


async def test_service_deltas_are_per_interval_and_never_subtracted_across_processes():
    storage, clock = FakeStorage(), Clock()
    a, registry = make_writer(storage, clock, writer_id="a" * 32)
    a.observe_http("/mcp", 200, 3)
    a.observe_http("/mcp", 404, 30)
    a.observe_http("/mcp", 503, 20000)
    clock.advance(seconds=300)
    await a.flush_if_due()
    clock.advance(seconds=900)
    await a.flush_if_due()  # no requests: no service record
    b = AnalyticsWriter(storage, registry, clock=clock, writer_id="b" * 32, health_probes={},
                        spool=MemorySpool())
    b.observe_http("/mcp", 200, 7)
    clock.advance(seconds=300)
    await b.flush_if_due()
    services = [r for r in records_of(storage) if r["kind"] == "service"]
    assert len(services) == 2
    first, second = sorted(services, key=lambda r: r["writer"])
    stats = first["paths"]["/mcp"]
    assert (stats["requests"], stats["errors_4xx"], stats["errors_5xx"]) == (3, 1, 1)
    assert stats["latency_hist"][0] == 1 and stats["latency_hist"][-1] == 1
    assert sum(stats["latency_hist"]) == 3
    assert second["paths"]["/mcp"]["requests"] == 1  # new process starts from zero
    assert first["from"] == rec.iso(T0)


async def test_health_sample_stores_statuses_only():
    storage, clock = FakeStorage(), Clock()
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)

    async def boom():
        raise RuntimeError("https://user:secret@provider.example")

    async def slow():
        await asyncio.sleep(3600)

    w = AnalyticsWriter(storage, registry, clock=clock, spool=MemorySpool(), health_probes={
        "s3": lambda: _status("ok"), "llmaas": boom, "graph": slow})
    original = writer_module.HEALTH_PROBE_TIMEOUT_SECONDS
    writer_module.HEALTH_PROBE_TIMEOUT_SECONDS = 0.01
    try:
        await w.sample_health()
    finally:
        writer_module.HEALTH_PROBE_TIMEOUT_SECONDS = original
    await w.stop()
    sample = next(r for r in records_of(storage) if r.get("dependencies"))
    assert sample["dependencies"] == {"s3": "ok", "llmaas": "error", "graph": "error"}
    text = json.dumps(sample)
    assert "secret" not in text and "probe detail" not in text


# ── process wiring ─────────────────────────────────────────────────────


@pytest.fixture
def wired(monkeypatch):
    storage = FakeStorage()
    settings = SimpleNamespace(analytics_enabled=True, analytics_retention_days=62, hourly_summaries_enabled=False)
    monkeypatch.setattr("live_mem.config.get_settings", lambda: settings)
    monkeypatch.setattr("live_mem.core.storage.get_storage", lambda: storage)
    spool = MemorySpool()  # the started process-owned operational runtime (OP4)
    monkeypatch.setattr("live_mem.core.operational.get_operational_runtime",
                        lambda: SimpleNamespace(begin=spool.start))
    return storage, settings


async def test_lifespan_start_and_stop_write_a_bounded_segment(wired):
    storage, _ = wired
    await REAL_START_ANALYTICS()
    try:
        writer = analytics.get_writer()
        assert writer is not None
        analytics.observe_http("/mcp", 200, 1.0)
        assert analytics.emit(rec.lifecycle, event="writer_started", at=T0) is True
    finally:
        await analytics.stop_analytics()
    assert analytics.get_writer() is None
    rows = records_of(storage)
    assert [r["event"] for r in rows if r["kind"] == "lifecycle"][-1] == "writer_stopped"
    assert any(r["kind"] == "service" for r in rows)
    assert all(k.startswith(rec.PREFIX) for k in storage.objects)


async def test_disabled_mode_collects_nothing_and_writes_only_the_marker(wired):
    storage, settings = wired
    settings.analytics_enabled = False
    await REAL_START_ANALYTICS()
    try:
        assert analytics.get_writer() is None
        assert analytics.emit(rec.lifecycle, event="writer_started", at=T0) is False
        analytics.observe_http("/mcp", 200, 1.0)
        for _ in range(50):
            if store.DISABLED_KEY in storage.objects:
                break
            await asyncio.sleep(0.01)
    finally:
        await analytics.stop_analytics()
    assert list(storage.objects) == [store.DISABLED_KEY]


async def test_metrics_middleware_feeds_the_writer_without_changing_metrics(wired):
    from live_mem.middleware import MetricsMiddleware

    await REAL_START_ANALYTICS()
    try:
        async def app(scope, receive, send):
            await send({"type": "http.response.start", "status": 201, "headers": []})
            await send({"type": "http.response.body", "body": b""})

        middleware = MetricsMiddleware(app)
        sent = []

        async def send(message):
            sent.append(message)

        await middleware({"type": "http", "path": "/api/tool"}, None, send)
        writer = analytics.get_writer()
        assert writer._service._paths["/api/tool"]["requests"] == 1
        sent.clear()
        await middleware({"type": "http", "path": "/metrics",
                          "headers": [(b"accept", b"application/json")]}, None, send)
        body = json.loads(sent[-1]["body"])
        assert set(body) == {"uptime_seconds", "total_requests", "total_errors", "by_path",
                             "status_codes"}
    finally:
        await analytics.stop_analytics()
