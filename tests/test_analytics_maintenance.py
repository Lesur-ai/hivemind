"""Seal, purge and retention of analytics history, STATS-1c (#694, §6.4).

Deterministic clock and in-memory storage with failure injection; no network.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from live_mem.core.analytics import coverage as cov
from live_mem.core.analytics import records as rec
from live_mem.core.analytics import store
from live_mem.core.analytics.generations import (
    Generation,
    GenerationRegistry,
    encode_generation,
    generation_key,
)
from live_mem.core.analytics.maintenance import run_maintenance
from live_mem.core.analytics.store import MutableObjectCache, day_key, day_version_key, load_day
from live_mem.core.analytics.writer import AnalyticsWriter
from tests.analytics_history_support import Clock, FakeStorage, MemorySpool, make_space, op

D1 = datetime(2026, 10, 10, 9, 0, tzinfo=timezone.utc)
NOW = datetime(2026, 10, 12, 3, 0, tzinfo=timezone.utc)  # after the 02:00 seal delay


class MaintStorage(FakeStorage):
    def __init__(self):
        super().__init__()
        self.deleted: list[str] = []
        self.fail_delete: set[str] = set()
        self.delete_then_raise: set[str] = set()
        self.pause_once: dict[str, tuple[asyncio.Event, asyncio.Event]] = {}

    async def get(self, key):
        pause = self.pause_once.pop(key, None)
        value = await super().get(key)
        if pause is not None:
            entered, release = pause
            entered.set()
            await release.wait()
        return value

    async def delete(self, key):
        if key in self.fail_delete:
            raise RuntimeError("delete failed")
        self.deleted.append(key)
        self.objects.pop(key, None)
        if key in self.delete_then_raise:
            raise RuntimeError("delete applied, reply lost")

    async def list_prefixes(self, prefix, delimiter="/", max_prefixes=0):
        names = sorted({
            prefix + k[len(prefix):].split(delimiter, 1)[0] + delimiter
            for k in self.objects
            if k.startswith(prefix) and delimiter in k[len(prefix):]
        })
        return names


def setup(storage, clock):
    cache = MutableObjectCache(storage)
    registry = GenerationRegistry(storage, cache, clock=clock)
    return cache, registry


async def write_day(storage, clock, registry, space="alpha", n=3, writer_id="a" * 32):
    """Durable segments for ``clock.now``'s day, with ``n`` operations."""

    w = AnalyticsWriter(storage, registry, clock=clock, writer_id=writer_id, health_probes={},
                        spool=MemorySpool())
    for i in range(n):
        w.emit(rec.operation, **op(space, "consolidation", f"j{i}", 1, "succeeded"))
    clock.now += timedelta(minutes=5)
    await w.flush_if_due()
    return w


def day_files(storage, day):
    return sorted(k for k in storage.objects if k.startswith(day_key(day)))


def segments(storage, day):
    prefix = f"{store.SEGMENT_PREFIX}{day.isoformat()}/"
    return sorted(k for k in storage.objects if k.startswith(prefix))


async def snapshot_of(storage, cache, day):
    load = await load_day(storage, cache, day)
    return (
        sorted(load.records),
        sorted((s.writer, s.seq, s.start, s.end) for s in load.segments),
        load.unreadable,
    )


async def test_seal_merges_reads_back_then_deletes_segments_and_reads_identically():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    await write_day(storage, clock, registry, writer_id="b" * 32)
    before = await snapshot_of(storage, cache, D1.date())
    merged = segments(storage, D1.date())
    report = await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert report.sealed_days == [D1.date().isoformat()] and report.skipped == []
    assert segments(storage, D1.date()) == [] and storage.deleted == merged
    # The day file was written before any segment deletion.
    puts = [k for k, _ in storage.puts]
    assert day_version_key(D1.date(), 0) in puts
    assert await snapshot_of(storage, cache, D1.date()) == before
    load = await load_day(storage, cache, D1.date())
    ends = cov.writer_coverage_ends([load])
    assert set(ends) == {"a" * 32, "b" * 32}  # writer coverage survives sealing


async def test_today_is_never_sealed():
    storage, clock = MaintStorage(), Clock(NOW - timedelta(hours=1))
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    report = await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert report.sealed_days == [] and segments(storage, NOW.date())


async def test_crash_between_seal_and_delete_never_double_counts_and_resumes():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    before = await snapshot_of(storage, cache, D1.date())
    leftover = segments(storage, D1.date())
    storage.fail_delete.update(leftover)
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert segments(storage, D1.date()) == leftover  # listed in the day file, still present
    assert await snapshot_of(storage, cache, D1.date()) == before
    storage.fail_delete.clear()
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1), retention_days=62)
    assert segments(storage, D1.date()) == []
    assert await snapshot_of(storage, cache, D1.date()) == before


async def test_unverified_seal_deletes_nothing():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    kept = segments(storage, D1.date())

    before = await snapshot_of(storage, cache, D1.date())

    def drop_last_record(key, content):
        if not key.startswith(day_key(D1.date())):
            return content
        lines = content.rstrip("\n").split("\n")
        header = json.loads(lines[0])
        header["records"] -= 1
        return "\n".join([json.dumps(header)] + lines[1:-1]) + "\n"

    storage.put_override = drop_last_record
    report = await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert report.skipped == [(D1.date().isoformat(), "seal_unverified")]
    assert segments(storage, D1.date()) == kept
    assert storage.deleted == [day_version_key(D1.date(), 0)]  # only its own version
    # The unverified version is withdrawn: readers stay complete.
    assert day_files(storage, D1.date()) == []
    assert await snapshot_of(storage, cache, D1.date()) == before


async def test_unverified_version_that_cannot_be_withdrawn_is_a_visible_gap_never_silent():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    storage.put_override = lambda key, content: (  # valid JSON, wrong content
        content.replace('"succeeded"', '"failed"', 1)
        if key.startswith(day_key(D1.date())) else content)
    storage.fail_delete.add(day_version_key(D1.date(), 0))
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    load = await load_day(storage, cache, D1.date())
    assert load.unreadable == ["day_unreadable"]  # never trusted, never silently partial
    assert cov.compute_coverage([load], D1, D1 + timedelta(minutes=5)).ratio == 0.0
    storage.fail_delete.clear()
    storage.put_override = None
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1), retention_days=62)
    load = await load_day(storage, cache, D1.date())
    assert load.unreadable == [] and segments(storage, D1.date()) == []
    assert len([r for r in load.records.values() if r["kind"] == "operation"]) == 3


async def test_late_segment_is_merged_by_union_without_losing_sealed_history():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry, n=2)
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    first = set((await load_day(storage, cache, D1.date())).records)
    clock.now = D1 + timedelta(hours=3)
    await write_day(storage, clock, registry, space="alpha", n=1, writer_id="c" * 32)  # late
    late = set((await load_day(storage, cache, D1.date())).records) - first
    assert late
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1), retention_days=62)
    assert segments(storage, D1.date()) == []
    assert set((await load_day(storage, cache, D1.date())).records) == first | late


@pytest.mark.parametrize("corruption", ["unknown_version", "unreadable"])
async def test_unreadable_day_file_is_left_untouched(corruption):
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    storage.objects[day_version_key(D1.date(), 0)] = json.dumps({"v": 9}) + "\n"
    if corruption == "unreadable":
        storage.fail_get.add(day_version_key(D1.date(), 0))
    kept = dict(storage.objects)
    report = await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert report.skipped == [(D1.date().isoformat(), "day_unreadable")]
    storage.fail_get.clear()
    assert storage.objects == kept and storage.deleted == []


async def test_unreadable_segment_stays_residual_and_is_never_deleted():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    await write_day(storage, clock, registry, writer_id="b" * 32)
    bad = segments(storage, D1.date())[0]
    storage.objects[bad] = storage.objects[bad].replace('"v":1', '"v":7', 1)
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert segments(storage, D1.date()) == [bad] and bad not in storage.deleted
    load = await load_day(storage, cache, D1.date())
    assert load.unreadable == ["unknown_version"]


async def test_purge_drops_only_records_that_can_never_be_served():
    storage, clock = MaintStorage(), Clock(D1)
    for space in ("open", "closed", "ambiguous", "absent"):
        make_space(storage, space)
    cache, registry = setup(storage, clock)
    w = AnalyticsWriter(storage, registry, clock=clock, writer_id="a" * 32, health_probes={},
                        spool=MemorySpool())
    for space in ("open", "closed", "ambiguous", "absent", "ghost"):
        w.emit(rec.operation, **op(space, "consolidation", "j", 1, "succeeded"))
    clock.now += timedelta(minutes=5)
    await w.flush_if_due()
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)  # seal first
    by_space = {r["space"]: r for r in (await load_day(storage, cache, D1.date())).records.values()
                if r["kind"] == "operation"}
    assert set(by_space) == {"open", "closed", "ambiguous", "absent"}  # gen-null "ghost" purged

    closed = json.loads(storage.objects[generation_key("closed")])
    closed["closed_at"] = rec.iso(NOW)
    storage.objects[generation_key("closed")] = json.dumps(closed)
    storage.fail_get.add(generation_key("ambiguous"))
    del storage.objects[generation_key("absent")]
    cache._entries.clear()
    report = await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1),
                                   retention_days=62)
    storage.fail_get.clear()
    remaining = {r["space"] for r in (await load_day(storage, cache, D1.date())).records.values()
                 if r["kind"] == "operation"}
    assert remaining == {"open", "ambiguous", "absent"}
    assert report.purged_records == 1  # only "closed"


async def test_superseded_generation_is_purged_from_a_sealed_day():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage, created_at="C1")
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    newer = Generation("alpha", "9" * 32, "C1", NOW, None)
    storage.objects[generation_key("alpha")] = encode_generation(newer)
    cache._entries.clear()
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1), retention_days=62)
    load = await load_day(storage, cache, D1.date())
    assert [r for r in load.records.values() if r["kind"] == "operation"] == []


async def test_retention_deletes_only_days_older_than_the_cutoff():
    storage, clock = MaintStorage(), Clock(D1 - timedelta(days=40))
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)  # 40 days before D1
    old_day = clock.now.date()
    await run_maintenance(storage, cache, registry, now=NOW - timedelta(days=30), retention_days=62)
    assert day_files(storage, old_day)  # sealed, retained
    clock.now = D1
    await write_day(storage, clock, registry)
    report = await run_maintenance(storage, cache, registry, now=NOW, retention_days=31)
    assert report.expired_days == [old_day.isoformat()]
    assert day_files(storage, old_day) == [] and segments(storage, old_day) == []
    assert day_files(storage, D1.date())


async def test_read_overlapping_a_seal_retries_into_a_complete_snapshot():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    await write_day(storage, clock, registry, writer_id="b" * 32)
    expected = await snapshot_of(storage, cache, D1.date())
    entered, release = asyncio.Event(), asyncio.Event()
    storage.pause_once[segments(storage, D1.date())[0]] = (entered, release)
    reader = asyncio.create_task(snapshot_of(storage, cache, D1.date()))
    await entered.wait()  # the reader saw no sealed version and is reading segments
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert segments(storage, D1.date()) == []
    release.set()
    assert await reader == expected


async def test_coverage_reports_retention_expired_before_the_oldest_retained_day():
    start = D1 - timedelta(days=3)
    retained = datetime(2026, 10, 9, tzinfo=timezone.utc)
    coverage = cov.compute_coverage([], start, D1, retained_from=retained,
                                    collection_started_at=start)
    assert [g["cause"] for g in coverage.gaps] == ["retention_expired", "process_down"]
    assert coverage.gaps[0]["to"] == rec.iso(retained)


async def test_writer_runs_maintenance_once_per_day_after_the_seal_delay(monkeypatch):
    storage, clock = MaintStorage(), Clock(datetime(2026, 10, 12, 1, 59, tzinfo=timezone.utc))
    _, registry = setup(storage, clock)
    w = AnalyticsWriter(storage, registry, clock=clock, health_probes={}, spool=MemorySpool())
    assert not w._maintenance_due(clock.now)
    clock.now = datetime(2026, 10, 12, 2, 0, tzinfo=timezone.utc)
    assert w._maintenance_due(clock.now)
    w._start_maintenance(clock.now)
    await w._maintenance
    assert w.last_maintenance is not None
    assert not w._maintenance_due(clock.now + timedelta(hours=5))
    assert w._maintenance_due(clock.now + timedelta(days=1))


def test_retention_days_are_bounded():
    from live_mem.config import Settings

    for bad in (30, 401):
        with pytest.raises(ValueError, match="ANALYTICS_RETENTION_DAYS"):
            Settings(analytics_retention_days=bad)
    assert Settings(analytics_retention_days=31).analytics_retention_days == 31


async def test_r1_f2_incomplete_part_group_stays_uncovered_after_sealing(monkeypatch):
    from live_mem.core.analytics import writer as writer_module

    monkeypatch.setattr(writer_module, "MAX_SEGMENT_RECORDS", 2)
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    w = AnalyticsWriter(storage, registry, clock=clock, writer_id="a" * 32, health_probes={},
                        spool=MemorySpool())
    for i in range(4):
        w.emit(rec.lifecycle, event="writer_started", at=D1 + timedelta(seconds=i))
    storage.fail_puts, storage.fail_prefix = 1, store.segment_key(D1.date(), "a" * 32, 1)
    clock.now += timedelta(minutes=5)
    await w.flush_if_due()  # part 1 of 3 lost: the process then crashes
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    load = await load_day(storage, cache, D1.date())
    assert [(s.part, s.parts) for s in load.segments] == [(0, 3)]  # sealed alone
    assert day_files(storage, D1.date()) and segments(storage, D1.date()) == []
    coverage = cov.compute_coverage([load], D1, D1 + timedelta(minutes=5))
    assert coverage.ratio == 0.0
    # Same fault through the read path's request-local complete-group cache.
    from types import SimpleNamespace
    from dataclasses import replace
    from live_mem.core.analytics.aggregate import Coverages
    from live_mem.core.analytics.index import IndexView
    foreign = replace(load.segments[0], writer="b" * 32, part=0, parts=1)
    view = IndexView(segments=[*load.segments, foreign],
                     collects={"a" * 32: frozenset({"consolidation"})})
    request = SimpleNamespace(live=None, live_collects=frozenset(), retained_from=D1,
                              maintenance=(), maintenance_gaps=(),
                              maintenance_unavailable=False, maintenance_unverified=False)
    cached = Coverages(view, request)
    assert cached.get(None, D1, D1 + timedelta(minutes=5)).ratio == 1.0
    assert cached.get("consolidation", D1, D1 + timedelta(minutes=5)).ratio == 0.0


@pytest.mark.parametrize("bound", ["wire", "expanded"])
async def test_seal_refuses_a_day_file_the_reader_could_not_read(monkeypatch, bound):
    from live_mem.core.analytics import maintenance

    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry, n=120 if bound == "expanded" else 3)
    before = await snapshot_of(storage, cache, D1.date())
    kept = segments(storage, D1.date())
    monkeypatch.setattr(maintenance if bound == "wire" else store, "MAX_DAY_BYTES",
                        200 if bound == "wire" else 4096)
    report = await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert report.skipped == [(D1.date().isoformat(), "day_too_large")]
    assert day_files(storage, D1.date()) == [] and segments(storage, D1.date()) == kept
    assert await snapshot_of(storage, cache, D1.date()) == before


async def test_corrupted_read_back_is_rewritten_before_any_deletion():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    before = await snapshot_of(storage, cache, D1.date())
    calls = {"n": 0}

    def corrupt_first_day_write(key, content):
        if key.startswith(day_key(D1.date())):
            calls["n"] += 1
            if calls["n"] == 1:
                return content.replace('"succeeded"', '"failed"', 1)  # same ids, wrong content
        return content

    storage.put_override = corrupt_first_day_write
    report = await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert report.sealed_days == [D1.date().isoformat()] and calls["n"] == 2
    assert segments(storage, D1.date()) == []
    assert await snapshot_of(storage, cache, D1.date()) == before
    ops = [r for r in (await load_day(storage, cache, D1.date())).records.values()
           if r["kind"] == "operation"]
    assert {r["state"] for r in ops} == {"succeeded"}


async def test_failed_reseal_never_loses_sealed_history_and_a_later_seal_recovers():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry, n=2)
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    sealed = set((await load_day(storage, cache, D1.date())).records)
    clock.now = D1 + timedelta(hours=3)
    await write_day(storage, clock, registry, n=1, writer_id="c" * 32)  # late segment
    complete = set((await load_day(storage, cache, D1.date())).records)
    assert sealed < complete

    def truncate(key, content):  # every reseal publishes a damaged, parseable version
        if key.startswith(day_key(D1.date())) and key != day_version_key(D1.date(), 0):
            return content.replace('"succeeded"', '"failed"', 1)
        return content

    storage.put_override = truncate
    report = await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1),
                                   retention_days=62)
    assert report.skipped == [(D1.date().isoformat(), "seal_unverified")]
    load = await load_day(storage, cache, D1.date())
    assert set(load.records) == complete and load.unreadable == []
    assert cov.compute_coverage([load], D1, D1 + timedelta(minutes=5)).ratio == 1.0

    storage.put_override = None
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=2), retention_days=62)
    assert len(day_files(storage, D1.date())) == 1
    assert day_files(storage, D1.date()) != [day_version_key(D1.date(), 0)]
    assert segments(storage, D1.date()) == []
    assert set((await load_day(storage, cache, D1.date())).records) == complete


async def test_a_newer_version_unreadable_is_a_gap_and_is_never_superseded():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry, n=2)
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)  # V0
    clock.now = D1 + timedelta(hours=3)
    await write_day(storage, clock, registry, n=1, writer_id="c" * 32)
    storage.fail_delete.add(day_version_key(D1.date(), 0))  # V0 survives V1's seal
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1), retention_days=62)
    v1 = day_version_key(D1.date(), 1)
    assert day_files(storage, D1.date()) == [day_version_key(D1.date(), 0), v1]
    complete = set((await load_day(storage, cache, D1.date())).records)
    storage.fail_get.add(v1)  # V1 temporarily unreadable
    load = await load_day(storage, cache, D1.date())
    assert load.unreadable == ["day_unreadable"]  # a visible gap, never V0's subset
    clock.now = D1 + timedelta(hours=5)
    await write_day(storage, clock, registry, n=1, writer_id="d" * 32)  # late segment
    late = segments(storage, D1.date())
    report = await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=2),
                                   retention_days=62)
    assert (D1.date().isoformat(), "day_unreadable") in report.skipped
    assert v1 in storage.objects and segments(storage, D1.date()) == late  # nothing superseded
    storage.fail_get.clear()
    storage.fail_delete.clear()
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=3), retention_days=62)
    final = set((await load_day(storage, cache, D1.date())).records)
    assert complete < final and segments(storage, D1.date()) == []
    assert day_files(storage, D1.date()) == [day_version_key(D1.date(), 2)]


async def test_r3_lost_delete_reply_never_lets_a_withdrawal_hit_a_verified_replacement():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    await write_day(storage, clock, registry)
    complete = set((await load_day(storage, cache, D1.date())).records)
    v0 = day_version_key(D1.date(), 0)
    storage.put_override = lambda key, content: (
        content.replace('"succeeded"', '"failed"', 1) if key == v0 else content)
    storage.delete_then_raise.add(v0)  # every DELETE of v0 applies, its reply is lost
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    assert v0 not in storage.objects and v0 in cache.unverified
    storage.put_override = None
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1), retention_days=62)
    files = day_files(storage, D1.date())
    assert files and v0 not in files and segments(storage, D1.date()) == []
    storage.delete_then_raise.clear()
    await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=2), retention_days=62)
    assert day_files(storage, D1.date()) == files and v0 not in cache.unverified
    assert set((await load_day(storage, cache, D1.date())).records) == complete


def _day_envelope(header, rows):
    import hashlib
    body = '\n'.join(json.dumps(r, separators=(',', ':'), ensure_ascii=False)
                     for r in [header, *rows]) + '\n'
    return body + json.dumps({'kind': 'day_end', 'sha256': hashlib.sha256(body.encode()).hexdigest()}) + '\n'


async def _compressed_fixture():
    storage, clock = MaintStorage(), Clock(D1)
    make_space(storage)
    cache, registry = setup(storage, clock)
    writer = await write_day(storage, clock, registry, n=120)
    writer.emit(rec.operation, **op("alpha", "consolidation", "j\u2028-é-🔥", 1, "succeeded"),
                measures={"future_count": 1 << 80, "future_available": False, "future_missing": None})
    clock.advance(seconds=300)
    await writer.flush_if_due()
    raw = await load_day(storage, cache, D1.date())
    await run_maintenance(storage, cache, registry, now=NOW, retention_days=62)
    body = storage.objects[day_version_key(D1.date(), 0)]
    lines = [json.loads(line) for line in body.split('\n') if line]
    assert lines[0]['container'] == 2
    return body, lines[0], lines[1], raw


async def test_compressed_day_and_legacy_jsonl_preserve_records_and_coverage():
    body, header, payload, raw = await _compressed_fixture()
    packed_segments, packed_rows = store.parse_day(D1.date(), 0, body)
    legacy_header = {k: v for k, v in header.items() if k not in ('container', 'encoding', 'raw_bytes')}
    legacy = _day_envelope(legacy_header, list(raw.records.values()))
    old_segments, old_rows = store.parse_day(D1.date(), 0, legacy)
    assert packed_segments == old_segments == raw.segments
    by_id = lambda rows: {r['id']: r for r in rows}
    assert by_id(packed_rows) == by_id(old_rows) == raw.records
    assert len(body.encode()) < len(legacy.encode()) / 2


@pytest.mark.parametrize('fault', ['base64', 'truncated', 'trailing', 'second-member',
                                   'declared-small', 'declared-oversize', 'container', 'future-container', 'encoding', 'count'])
async def test_compressed_day_refuses_invalid_payload_even_with_valid_outer_checksum(fault):
    import base64
    import gzip
    body, header, payload, _ = await _compressed_fixture()
    compressed = base64.b64decode(payload['data'])
    if fault == 'base64':
        payload['data'] += '!'
    elif fault == 'truncated':
        payload['data'] = base64.b64encode(compressed[:-1]).decode()
    elif fault in ('trailing', 'second-member'):
        extra = b'junk' if fault == 'trailing' else gzip.compress(b'\n', mtime=0)
        payload['data'] = base64.b64encode(compressed + extra).decode()
    elif fault == 'declared-small':
        header['raw_bytes'] = 1
    elif fault == 'declared-oversize':
        header['raw_bytes'] = store.MAX_DAY_BYTES
    elif fault == 'container':
        header['container'] = True  # bool must never stand in for version 1/2
    elif fault == 'future-container':
        header['container'] = 3
    elif fault == 'encoding':
        header['encoding'] = 'unknown'
    else:
        header['records'] += 1
    with pytest.raises(rec.RecordError):
        store.parse_day(D1.date(), 0, _day_envelope(header, [payload]))


async def test_compressed_day_decompression_is_bounded_before_output_allocation(monkeypatch):
    _, header, payload, _ = await _compressed_fixture()
    decoder = store.zlib.decompressobj
    header['raw_bytes'] = 1
    calls = []

    class BoundedDecoder:
        def __init__(self, *args, **kwargs):
            self.inner = decoder(*args, **kwargs)

        def decompress(self, data, max_length=0):
            calls.append(max_length)
            assert 0 < max_length <= header['raw_bytes'] + 1
            return self.inner.decompress(data, max_length)

        def __getattr__(self, name):
            return getattr(self.inner, name)

    monkeypatch.setattr(store.zlib, 'decompressobj', BoundedDecoder)
    with pytest.raises(rec.RecordError):
        store.parse_day(D1.date(), 0, _day_envelope(header, [payload]))
    assert calls == [2]


async def test_more_than_a_thousand_days_are_all_maintained():
    # #3752: the day listing is not capped at 1,000 days (about 2.7 years).
    from live_mem.core.storage import StorageInventoryLimitError

    class Bounded(MaintStorage):
        async def list_prefixes(self, prefix, delimiter="/", max_prefixes=0):
            names = await super().list_prefixes(prefix, delimiter, 0)
            if 0 < max_prefixes <= len(names):
                raise StorageInventoryLimitError("bounded prefix inventory was truncated")
            return names

    storage, clock = Bounded(), Clock(datetime(2026, 10, 12, 3, 0, tzinfo=timezone.utc))
    cache, registry = setup(storage, clock)
    first = datetime(2022, 1, 1).date()
    days = [first + timedelta(days=i) for i in range(1200)]
    for day in days:
        storage.objects[f"{store.SEGMENT_PREFIX}{day.isoformat()}/{'a' * 32}-0000000001.jsonl"] = "{}"
    report = await run_maintenance(storage, cache, registry, now=clock.now, retention_days=60)
    assert ("*", "listing_failed") not in report.skipped
    assert len(report.expired_days) == len([d for d in days if d < (clock.now - timedelta(days=60)).date()])
    assert not any(k.startswith(store.SEGMENT_PREFIX + "2022") for k in storage.objects)
