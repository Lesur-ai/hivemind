"""OP5 (#1491) persistent Analytics read model on the real OP1 store.

Search/reuse decisions: PLAN-1491-analytics-persistent-index. Formulas are
proven by replaying the existing read contracts (same assertions) through a
cold reopen of the persisted index after every flush; the tests below cover
only what the RAM index cannot express: restart I/O, import/resume,
revision/purge replay, crash/unknown-commit windows, failure and bounds.
"""
from __future__ import annotations

import asyncio
import gc
import json
import logging
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from hivemind_storage.operational import CommitUnknown
from hivemind_storage.sqlite import StoreError
from live_mem.core.analytics import persistent as module
from live_mem.core.analytics.persistent import NAME, PersistentIndex
from live_mem.core.operational import OperationalRuntime, initialize
# OP7 (#1493): imported before the autouse isolation replaces the attribute.
from live_mem.core.operational_backup import verify_binding as REAL_VERIFY_BINDING


def _runtime_config(directory):
    directory.mkdir(mode=0o700)
    config = SimpleNamespace(operational_directory=str(directory))
    initialize(config)
    return config


@pytest.fixture
async def runtime(tmp_path):
    value = OperationalRuntime(_runtime_config(tmp_path / "operational"))
    await value.start()
    yield value
    await value.close()


class _Deferred:
    """``Operation`` of a runtime still starting (sync ``Env`` constructors)."""

    def __init__(self, started, method, args, kwargs):
        self.started, self.call = started, (method, args, kwargs)

    async def wait(self):
        runtime = await asyncio.shield(self.started)
        method, args, kwargs = self.call
        return await runtime.begin(method, *args, **kwargs).wait()


class Indexes:
    """Process-like lifecycle of persistent indexes; one OP1 store per instance."""

    def __init__(self, tmp_path):
        self.tmp_path, self.tasks, self.runtimes = tmp_path, [], []

    def _begin(self):
        runtime = OperationalRuntime(_runtime_config(self.tmp_path / f"instance-{len(self.runtimes)}"))
        started = asyncio.ensure_future(self._start_runtime(runtime))
        self.runtimes.append((runtime, started))
        return lambda method, *args, **kwargs: _Deferred(started, method, args, kwargs)

    @staticmethod
    async def _start_runtime(runtime):
        await runtime.start()
        return runtime

    def fresh(self, registry, **kwargs):
        index = PersistentIndex(self._begin(), registry=registry, **kwargs)
        index._opened = index.ready = True  # empty projection: open() finds nothing
        self._start(index)
        return index

    def _start(self, index):
        index._task = asyncio.get_running_loop().create_task(index.persist_loop())
        self.tasks.append(index._task)

    async def restart(self, old, storage, registry, clock, **kwargs):
        """Stop ``old`` after its commits; reopen its store cold and catch up."""
        await old.drain()
        old._task.cancel()
        index = PersistentIndex(old._begin, registry=registry, **kwargs)
        self._start(index)
        await index.open()
        await index.catch_up(storage, registry.cache, clock)
        index.ready = True
        return index

    async def close(self):
        for task in self.tasks:
            task.cancel()
        for runtime, started in self.runtimes:
            await started
            await runtime.close()


@pytest.fixture
async def indexes(tmp_path):
    value = Indexes(tmp_path)
    yield value
    await value.close()


@pytest.fixture
def persistent_env(indexes, monkeypatch):
    """Existing read Env served by the persistent index, reopened per flush."""
    from tests import test_analytics_read as existing
    init, flush = existing.Env.__init__, existing.Env.flush

    def patched_init(self, *args, **kwargs):
        init(self, *args, **kwargs)
        self.index = indexes.fresh(self.registry)
        self.writer.index = self.surface._index = self.index

    async def patched_flush(self):
        await flush(self)
        self.index = await indexes.restart(self.index, self.storage, self.registry, self.clock)
        self.writer.index = self.surface._index = self.index

    monkeypatch.setattr(existing.Env, "__init__", patched_init)
    monkeypatch.setattr(existing.Env, "flush", patched_flush)
    return existing


# Excluded only where an existing test asserts RAM-index internals
# (synchronous ``view``, ``_ops``, ``_admissions``): overlay snapshot dedup is
# re-proven below with the handle API; cursor expiry is ReadSurface-owned.
CONTRACTS = [
    ("test_summary_sections_match_hand_counted_operations", {}),
    ("test_outcome_filter_narrows_series_but_keeps_kpi_breakdowns", {}),
    ("test_consolidation_measure_series_is_scoped_complete_and_filter_independent",
     {"window": "7d", "buckets": 7}),
    ("test_zero_denominators_and_missing_measures_are_null", {}),
    ("test_uncollected_family_is_null_not_observed_zero", {}),
    ("test_document_indexing_reconciles_jobs_revisions_archives_and_utc_days", {}),
    ("test_document_indexing_observed_zero_source_gaps_and_ambiguous_identity", {}),
    ("test_home_identity_ranking_categories_and_replay_reconcile", {"window": "7d"}),
    ("test_home_stable_agent_boundary_overflow_and_filtered_scope", {"identities": 257}),
    ("test_home_heatmap_remainder_and_unknown_vs_observed_zero", {}),
    ("test_agent_history_of_one_space_counts_each_agent_and_its_last_note", {}),
    ("test_agent_history_is_unknown_without_short_and_incomplete_after_a_loss", {}),
    ("test_unauthorized_and_nonexistent_ids_are_indistinguishable", {}),
    ("test_revocation_applies_at_the_next_read_within_the_cache_lifetime", {}),
    ("test_delete_hides_history_at_once_and_recreate_starts_empty", {}),
    ("test_unreadable_generation_hides_history_and_is_reported", {}),
    ("test_buffered_record_with_a_known_generation_is_served_and_pending", {}),
    ("test_comparison_needs_coverage_of_both_windows", {}),
    ("test_pages_never_skip_or_repeat_equal_times_and_shared_job_ids", {}),
    ("test_a_revision_between_pages_cannot_move_a_row_across_the_cursor", {}),
    ("test_page_stays_under_the_response_cap", {}),
    ("test_operations_rows_are_filtered_by_authorization", {}),
    ("test_backlog_uses_latest_snapshot_and_unavailable_groups_stay_missing", {}),
    ("test_comparison_counts_the_previous_window_exactly_to_its_end", {}),
    ("test_r1_f1_two_revisions_after_the_cursor_keep_the_row", {}),
    ("test_r1_f2_admissions_at_or_after_as_of_are_never_counted", {}),
    ("test_r1_f3_flag_only_unavailable_sample_hides_older_values", {}),
    ("test_r1_f4_page_budget_counts_degraded_coverage_metadata", {}),
    ("test_r8_f1_retained_destinations_never_exceed_the_summary_cap", {}),
    ("test_r9_f1_unverified_inventory_keeps_both_responses_under_the_cap", {}),
]


@pytest.mark.parametrize("case,kwargs", CONTRACTS, ids=[c for c, _ in CONTRACTS])
async def test_persisted_index_reopened_cold_preserves_existing_read_contracts(
        persistent_env, monkeypatch, case, kwargs):
    # Same assertions as the RAM index; every flush is a process restart of
    # the index (new instance, empty cache, catch-up from history).
    function = getattr(persistent_env, case)
    import inspect
    if "monkeypatch" in inspect.signature(function).parameters:
        kwargs = {**kwargs, "monkeypatch": monkeypatch}
    await function(**kwargs)


# ── what only a persisted index can get wrong ─────────────────────────
HISTORY_PREFIX = "_system/analytics/v1/"


def _count_io(storage, monkeypatch):
    calls = {"get": 0, "list": 0}
    get, listing = storage.get, storage.list_objects

    async def counted_get(key):
        if key.startswith(HISTORY_PREFIX + "seg/") or key.startswith(HISTORY_PREFIX + "day/"):
            calls["get"] += 1
        return await get(key)

    async def counted_list(prefix, **kwargs):
        if prefix.startswith(HISTORY_PREFIX):
            calls["list"] += 1
        return await listing(prefix, **kwargs)

    monkeypatch.setattr(storage, "get", counted_get)
    monkeypatch.setattr(storage, "list_objects", counted_list)
    return calls


def _counts(summary):
    k = summary["kpis"]
    return (k["notes_received"]["value"], k["consolidations_executed"]["value"],
            summary["families"]["short"]["bytes_received"],
            summary["home_activity"]["totals"]["notes_received"])


async def test_routine_restart_lists_each_day_once_and_rereads_nothing(persistent_env, indexes, monkeypatch):
    env = await persistent_env.populated()
    before = await env.summary(window="30d")
    calls = _count_io(env.storage, monkeypatch)
    env.index = env.writer.index = env.surface._index = await indexes.restart(
        env.index, env.storage, env.registry, env.clock)
    retained = env.index.retention_days + 1
    # One version LIST and one segment LIST per retained day; no history GET.
    assert calls == {"get": 0, "list": 2 * retained}
    assert env.index.stats["import_days"] == 0 and env.index.stats["refreshed_days"] == retained
    env.surface._cache.clear()
    after = await env.surface.summary(persistent_env.ADMIN, window="30d")
    assert after == before


async def test_import_reads_history_once_and_resumes_at_the_first_incomplete_day(
        persistent_env, indexes, monkeypatch):
    from datetime import timedelta
    from live_mem.core.analytics import store as history
    from live_mem.core.analytics.index import AnalyticsIndex
    env = persistent_env.Env()
    for day in range(3):  # three history days, each with its own segments
        env.note("alpha", f"n{day}", minutes=-30, size=10 + day)
        env.op("alpha", f"c{day}", "succeeded")
        await env.flush()
        env.clock.advance(days=1)
    oracle = AnalyticsIndex()
    await oracle.warm(env.storage, env.registry.cache, env.clock)
    # A new instance store with existing v1/v2 history: one-time import.
    fresh = indexes.fresh(env.registry)
    fresh._opened = fresh.ready = False
    loaded, original = [], history.load_day

    async def interrupted(storage, cache, day):
        if len(loaded) == env.index.retention_days - 1:
            raise RuntimeError("interrupted import")
        loaded.append(day)
        return await original(storage, cache, day)

    monkeypatch.setattr(module, "load_day", interrupted)
    await fresh.open()
    with pytest.raises(RuntimeError, match="interrupted import"):
        await fresh.catch_up(env.storage, env.registry.cache, env.clock)
    monkeypatch.setattr(module, "load_day", original)
    calls = _count_io(env.storage, monkeypatch)
    resumed = await indexes.restart(fresh, env.storage, env.registry, env.clock)
    # Completed days are only listed; the remaining days are imported.
    assert resumed.stats["import_days"] == env.index.retention_days + 1 - len(loaded)
    assert resumed.stats["refreshed_days"] == len(loaded)
    surface = persistent_env.ReadSurface(env.writer, resumed, persistent_env.catalog_inventory(
        env.storage, clock=env.clock), clock=env.clock)
    reference = persistent_env.ReadSurface(env.writer, oracle, persistent_env.catalog_inventory(
        env.storage, clock=env.clock), clock=env.clock)
    for window in ("24h", "7d", "30d"):
        got = await surface.summary(persistent_env.ADMIN, window=window)
        assert got == await reference.summary(persistent_env.ADMIN, window=window)
    assert calls["get"] > 0  # the remaining days really came from history


@pytest.mark.parametrize("dies_at", ["i:d:", "p:"])
async def test_crash_between_effects_and_replay_checkpoint_replays_once(persistent_env, indexes, monkeypatch,
                                                                       dies_at):
    # "i:d:": effects committed, checkpoint lost (replay must not double count).
    # "p:": effects lost (a checkpoint written first would hide them forever).
    env = persistent_env.Env()
    env.note("alpha", "a1")
    env.op("alpha", "c1", "succeeded", measures={"notes_processed": 2})
    apply = PersistentIndex._apply

    async def dies(self, rows, removed):
        if any(k.startswith(dies_at) for k, _ in rows):
            raise RuntimeError("process died in this transaction")
        return await apply(self, rows, removed)

    monkeypatch.setattr(PersistentIndex, "_apply", dies)
    env.clock.advance(seconds=301)
    await env.writer.flush_if_due()  # export + index, without the fixture's restart
    for _ in range(50):
        if env.index.stats["persist_errors"]:
            break
        await asyncio.sleep(0.01)
    assert bool(await env.index._rows("p:", "p;")) == (dies_at == "i:d:")
    assert not await env.index._rows("i:d:", "i:d;")
    env.index._task.cancel()  # the process dies here; nothing else is drained
    monkeypatch.setattr(PersistentIndex, "_apply", apply)
    env.index._delta.clear()
    env.index._delta_count = 0
    env.index._dirty_days.clear()
    env.index._writers_dirty = False
    restarted = await indexes.restart(env.index, env.storage, env.registry, env.clock)
    env.index = env.writer.index = env.surface._index = restarted
    s = await env.summary()
    assert s["kpis"]["notes_received"]["value"] == 1
    assert s["kpis"]["consolidations_executed"]["value"] == 1
    assert s["families"]["consolidation"]["notes_processed"]["sum"] == 2


@pytest.mark.parametrize("applied", [True, False])
async def test_unknown_commit_is_read_back_never_guessed(persistent_env, indexes, applied):
    env = persistent_env.Env()
    begin = env.index._begin
    state = {"armed": True}

    def flaky(method, *args, **kwargs):
        operation = begin(method, *args, **kwargs)
        if method == "apply_projection" and state["armed"]:
            state["armed"] = False

            class Unknown:
                async def wait(self):
                    if applied:
                        await operation.wait()
                    else:
                        operation.call = ("checkpoint", (NAME,), {})  # never applied
                        await operation.wait()
                    raise CommitUnknown("operational_commit_unknown")
            return Unknown()
        return operation

    env.index._begin = flaky
    env.note("alpha", "a1")
    env.op("alpha", "c1", "succeeded")
    await env.flush()
    s = await env.summary()
    assert state["armed"] is False
    assert (s["kpis"]["notes_received"]["value"], s["kpis"]["consolidations_executed"]["value"]) == (1, 1)


async def test_store_failure_fails_closed_instead_of_an_empty_answer(persistent_env, indexes):
    env = await persistent_env.populated()
    begin = env.index._begin

    def corrupt(method, *args, **kwargs):
        if method == "projection_rows":
            raise StoreError("store_corrupt")
        return begin(method, *args, **kwargs)

    restarted = PersistentIndex(corrupt, registry=env.registry)
    restarted._opened = restarted.ready = True
    restarted._metas = dict(env.index._metas)  # resident directory, rows unreadable
    env.surface._index = restarted
    env.surface._cache.clear()
    s = await env.surface.summary(persistent_env.ADMIN, window="24h")
    assert s == {"status": "unavailable", "reason": "index_unavailable", "as_of": s["as_of"]}
    page = await env.surface.operations(persistent_env.ADMIN)
    assert page["status"] == "unavailable" and page["reason"] == "index_unavailable"


async def test_bounded_delta_reports_a_gap_then_reloads_the_day(persistent_env, indexes):
    from live_mem.core.analytics.persistent import BACKLOG
    env = persistent_env.Env()
    env.index.max_delta = 2
    for i in range(5):
        env.note("alpha", f"n{i}")
    env.clock.advance(seconds=301)
    await env.writer.flush_if_due()  # exported; the index refuses the batch
    await env.index.drain()
    s = await env.summary(window="24h")
    # Nothing partial is counted and the day is visibly incomplete.
    assert s["kpis"]["notes_received"]["value"] in (0, None)
    assert any(BACKLOG in st.unreadable for st in env.index._days.values())
    assert s["coverage"]["complete"] is False and s["coverage"]["gaps"]
    env.index.max_delta = 1000
    await env.index.refresh(env.storage, env.registry.cache, env.clock)
    env.surface._cache.clear()
    s = await env.summary(window="24h")
    assert s["kpis"]["notes_received"]["value"] == 5
    assert not any(st.unreadable for st in env.index._days.values())


async def test_revision_purges_a_closed_generation_and_never_resurrects_it(indexes):
    import json
    from datetime import timedelta
    from live_mem.core.analytics import records as rec
    from live_mem.core.analytics.generations import generation_key
    from live_mem.core.analytics.maintenance import run_maintenance
    from live_mem.core.analytics.writer import AnalyticsWriter
    from tests.analytics_history_support import Clock, MemorySpool, make_space, op
    from tests.test_analytics_maintenance import D1, NOW, MaintStorage, setup
    storage, clock = MaintStorage(), Clock(D1)
    for space in ("open", "closed"):
        make_space(storage, space)
    cache, registry = setup(storage, clock)
    writer = AnalyticsWriter(storage, registry, clock=clock, writer_id="a" * 32, health_probes={},
                             spool=MemorySpool())
    index = writer.index = indexes.fresh(registry)
    for space in ("open", "closed"):
        writer.emit(rec.operation, **op(space, "consolidation", "j", 1, "succeeded"))
    clock.now += timedelta(minutes=5)
    await writer.flush_if_due()
    await index.drain()
    gens = {p[0]: p for p in index._metas}
    assert set(gens) == {"open", "closed"}
    index.history_revised(await run_maintenance(storage, cache, registry, now=NOW, retention_days=62))
    clock.now = NOW
    await index.refresh(storage, cache, clock)  # a seal is a revision; nothing closed yet
    assert set(p[0] for p in index._metas) == {"open", "closed"}
    closed = json.loads(storage.objects[generation_key("closed")])
    closed["closed_at"] = rec.iso(NOW)
    storage.objects[generation_key("closed")] = json.dumps(closed)
    cache._entries.clear()
    report = await run_maintenance(storage, cache, registry, now=NOW + timedelta(days=1), retention_days=62)
    assert report.purged_records == 1
    index.history_revised(report)
    clock.now = NOW + timedelta(days=1)
    await index.refresh(storage, cache, clock)
    await index.drain()
    p = gens["closed"]
    assert p not in index._metas and gens["open"] in index._metas
    assert await index._rows(f"p:{p[0]}:{p[1]}:", f"p:{p[0]}:{p[1]};") == []
    # A restart replays nothing of the closed generation (no resurrection).
    restarted = await indexes.restart(index, storage, registry, clock)
    assert p not in restarted._metas and gens["open"] in restarted._metas


async def test_retention_eviction_removes_expired_rows_and_reads_apply_the_limit(persistent_env, indexes):
    from datetime import timedelta
    from hivemind_storage.operational import PendingEvent
    env = await persistent_env.populated()
    from tests.analytics_history_support import T0
    pending = PendingEvent("op5-keep", "_instance", "w", "test", "r", T0, b"{}")
    await env.index._call("append_pending", pending)
    env.clock.advance(days=env.index.retention_days + 2)
    # Before eviction every read already applies the age limit.
    handle = await env.index.prepare([("alpha", env.registry._memory["alpha"][0])], admin=True,
                                     now=env.clock())
    view = handle.view(as_of=env.clock())
    handle.release()
    assert not any(view.ops.values()) and not any(view.admissions.values()) and not view.segments
    await env.index.evict(env.clock())
    assert await env.index._rows("p:", "p;") == []
    assert await env.index._rows("i:d:", "i:d;") == []
    assert not env.index._metas
    assert await env.index._call("pending") == (pending,)  # durable spool untouched


async def test_overlay_dedup_uses_the_prepared_snapshot_not_later_commits(persistent_env, indexes):
    # The RAM test asserts the same oracle through its synchronous view.
    from live_mem.core.analytics import aggregate
    env = await persistent_env.populated(identities=True)
    gen = env.registry._memory["alpha"][0]
    env.note("alpha", "buffered", minutes=-30, agent_id="00000000-0000-4000-8000-000000000002")
    buffer = env.writer.buffered()
    hours = {int(env.clock().timestamp() // 3600) - 1, int(env.clock().timestamp() // 3600)}
    handle = await env.index.prepare([("alpha", gen)], admin=True, extra_hours=hours, now=env.clock())
    view = handle.view(as_of=env.clock())
    handle.release()
    env.clock.advance(seconds=301)
    await env.writer.flush_if_due()
    await env.index.drain()  # the buffered admission is now committed
    aggregate.overlay(view, buffer, env.writer.writer_id, {"alpha": gen})
    assert sum(f.count for f in view.admissions[("alpha", gen)].values()) == 4
    assert sum(row[1] for f in view.admissions[("alpha", gen)].values() for row in f.agent_counts) == 2


async def test_inventory_is_the_catalog_and_owns_no_storage_scan():
    from live_mem.core.analytics.inventory import SpaceInventory
    from live_mem.core.core_catalog import CatalogPage, CatalogSpace

    def row(space, freshness, created="2026-10-01T00:00:00+00:00"):
        return CatalogSpace(space, "i", "r", {"created_at": created}, None, None, None, None, freshness, None)

    class Catalog:
        def __init__(self):
            self.pages = [((row("alpha", "fresh"), row("beta", "stale")), "beta"),
                          ((row("gamma", "unknown"), row("Bad id!", "fresh")), "")]
            self.calls = []

        async def query(self, *, after="", limit=100):
            self.calls.append(after)
            rows, nxt = self.pages[len(self.calls) - 1]
            return CatalogPage(rows, False, nxt, None)

    catalog = Catalog()
    inventory = SpaceInventory(lambda: catalog)
    assert await inventory.spaces() == {"alpha": "2026-10-01T00:00:00+00:00",
                                        "beta": "2026-10-01T00:00:00+00:00", "gamma": None}
    assert catalog.calls == ["", "beta"]
    with pytest.raises(RuntimeError, match="space_catalog_unavailable"):
        await SpaceInventory(lambda: None).spaces()


async def test_malformed_derived_row_fails_the_read_then_the_run_loop_reimports(persistent_env, indexes, monkeypatch):
    env = await persistent_env.populated()
    gen = env.registry._memory["alpha"][0]
    await env.index.drain()
    shard = next(iter(env.index._metas[("alpha", gen)].shards))
    key = f"p:alpha:{gen}:0o:{shard:02x}"
    count = env.index._metas[("alpha", gen)].shards[shard][0]
    # A digest-valid OP1 row whose derived payload no longer decodes.
    await env.index._apply([(f"{key}#{count:02d}.00", b"not zlib")], [])
    env.index._task.cancel()
    restarted = PersistentIndex(env.index._begin, registry=env.registry)
    monkeypatch.setattr(module, "RETRY_SECONDS", 0.05)
    reset_entered, allow_reset = asyncio.Event(), asyncio.Event()
    catch_up_entered, allow_catch_up = asyncio.Event(), asyncio.Event()
    stale_error, release_stale = asyncio.Event(), asyncio.Event()
    snapshot_taken, release_snapshot = asyncio.Event(), asyncio.Event()
    persist_entered, release_persist = asyncio.Event(), asyncio.Event()
    oblig_apply, catch_up = restarted._oblig_apply, restarted.catch_up
    make_resident = restarted._make_resident
    maintenance = env.surface._maintenance
    call = restarted._call
    obligation_attempts = reset_calls = 0

    async def hold_obligation_write(rows, removed):
        nonlocal obligation_attempts
        if rows:
            obligation_attempts += 1
            reset_entered.set()
            await allow_reset.wait()
            if obligation_attempts == 1:
                raise StoreError("test_obligations_unavailable")
        return await oblig_apply(rows, removed)

    async def lose_reset_result(method, *args, **kwargs):
        nonlocal reset_calls
        result = await call(method, *args, **kwargs)
        if method == "reset_projection":
            reset_calls += 1
            if reset_calls == 1:
                raise CommitUnknown("test_reset_outcome_lost")
        return result

    async def hold_reimport(*args):
        if allow_reset.is_set():
            catch_up_entered.set()
            await allow_catch_up.wait()
        await catch_up(*args)

    async def delay_old_decode_error(partition):
        try:
            await make_resident(partition)
        except module.IndexCorrupt:
            if asyncio.current_task() is stale_reader:
                stale_error.set()
                await release_stale.wait()
            raise

    async def delay_old_summary(*args):
        if asyncio.current_task() is stale_summary:
            snapshot_taken.set()
            await release_snapshot.wait()
        return await maintenance(*args)

    monkeypatch.setattr(restarted, "_oblig_apply", hold_obligation_write)
    monkeypatch.setattr(restarted, "_call", lose_reset_result)
    monkeypatch.setattr(restarted, "catch_up", hold_reimport)
    monkeypatch.setattr(restarted, "_make_resident", delay_old_decode_error)
    monkeypatch.setattr(env.surface, "_maintenance", delay_old_summary)
    # A repaired index may still report a valid partial summary whose SHORT
    # source has not been collected. Exercise that existing intermediate state
    # deterministically instead of relying on relative scheduler speed.
    original_summary = env.surface.summary
    warming_seen = False
    async def summary_with_collecting_source(*args, **kwargs):
        nonlocal warming_seen
        result = await original_summary(*args, **kwargs)
        if restarted.stats['rebuilds'] and not warming_seen and result['status'] in ('ok', 'partial'):
            warming_seen = True
            result = {**result, 'status': 'partial', 'families': {**result['families'],
                'short': {'collected': False, 'reason': 'not_collected'}}}
        return result
    monkeypatch.setattr(env.surface, 'summary', summary_with_collecting_source)
    run = asyncio.ensure_future(restarted.run(env.storage, env.registry.cache, env.clock))
    stale_reader = stale_summary = None
    try:
        for _ in range(200):
            if restarted.ready:
                break
            await asyncio.sleep(0.01)
        env.surface._index = env.writer.index = restarted
        env.surface._cache.clear()
        stale_summary = asyncio.create_task(original_summary(persistent_env.ADMIN, space_ids="beta", window="24h"))
        await asyncio.wait_for(snapshot_taken.wait(), WATCHDOG_SECONDS)
        stale_reader = asyncio.create_task(restarted.prepare([("alpha", gen)], admin=False))
        await asyncio.wait_for(stale_error.wait(), WATCHDOG_SECONDS)
        persist_once = restarted._persist_once

        async def report_write_corruption():
            if not persist_entered.is_set():
                persist_entered.set()
                await release_persist.wait()
                raise module.IndexCorrupt("test_persister_corruption")
            await persist_once()

        monkeypatch.setattr(restarted, "_persist_once", report_write_corruption)
        restarted._wake.set()
        await asyncio.wait_for(persist_entered.wait(), WATCHDOG_SECONDS)
        first = await env.surface.summary(persistent_env.ADMIN, window="24h")
        assert first["status"] == "unavailable" and first["reason"] in ("index_unavailable", "index_warming")
        release_persist.set()
        await asyncio.wait_for(reset_entered.wait(), WATCHDOG_SECONDS)
        assert restarted.stats["persist_errors"] == 1
        answers = await asyncio.gather(
            restarted.prepare([], admin=False), restarted.prepare([("alpha", gen)], admin=False),
            return_exceptions=True,
        )
        assert all(isinstance(answer, module.IndexUnavailable) for answer in answers)
        assert not restarted.ready
        allow_reset.set()
        await asyncio.wait_for(catch_up_entered.wait(), WATCHDOG_SECONDS)
        assert obligation_attempts == 3
        assert reset_calls == 1
        during_reimport = await env.surface.summary(persistent_env.ADMIN, window="24h")
        assert during_reimport["status"] == "unavailable"
        allow_catch_up.set()
        for _ in range(500):
            await asyncio.sleep(0.01)
            if restarted.ready and restarted.stats["rebuilds"]:
                env.surface._cache.clear()
                again = await env.surface.summary(persistent_env.ADMIN, window="24h")
                if (again["status"] in ("ok", "partial")
                        and again["families"]["short"].get("collected") is True):
                    break
        assert warming_seen
        release_stale.set()
        with pytest.raises(module.IndexUnavailable):
            await stale_reader
        assert restarted.ready  # a report from the replaced projection cannot start recovery
        release_snapshot.set()
        assert (await stale_summary)["status"] == "unavailable"
        assert restarted.stats["rebuilds"] == 1
        assert _counts(again) == (4, 3, 350, 4)  # exact after reimport, never empty
    finally:
        allow_reset.set()
        stale_reads = [task for task in (stale_reader, stale_summary) if task is not None]
        for task in stale_reads:
            task.cancel()
        await asyncio.gather(*stale_reads, return_exceptions=True)
        run.cancel()
        await asyncio.gather(run, return_exceptions=True)


async def test_refused_group_keeps_its_gap_until_its_export_is_absorbed(persistent_env, indexes):
    from live_mem.core.analytics.persistent import BACKLOG
    from live_mem.core.analytics.store import SEGMENT_PREFIX
    env = persistent_env.Env()
    env.index.max_delta = 1
    env.note("alpha", "n1")
    env.note("alpha", "n2")
    env.storage.fail_puts, env.storage.fail_prefix = 1000, SEGMENT_PREFIX
    env.clock.advance(seconds=301)
    await env.writer.flush_if_due()  # durable in the spool, refused by the index, not exported
    env.index.max_delta = 1000
    await env.index.refresh(env.storage, env.registry.cache, env.clock)
    day = env.clock().date()
    assert BACKLOG in env.index._days[day].unreadable  # nothing listable absorbed it yet
    env.storage.fail_puts = 0
    env.clock.advance(seconds=301)
    await env.writer.flush_if_due()  # the writer exports its own group (no re-ingest)
    await env.index.refresh(env.storage, env.registry.cache, env.clock)
    assert not env.index._days[day].unreadable and not env.index._days[day].pending
    env.surface._cache.clear()
    s = await env.summary(window="24h")
    assert s["kpis"]["notes_received"]["value"] == 2


async def _live_flush(env):
    """Writer flush without the fixture's restart (one process)."""
    env.clock.advance(seconds=301)
    await env.writer.flush_if_due()
    await env.index.drain()


async def test_commits_reach_resident_partitions_without_reloading_them(persistent_env, indexes):
    env = persistent_env.Env()
    env.note("alpha", "a1")
    await _live_flush(env)
    assert (await env.summary())["kpis"]["notes_received"]["value"] == 1  # alpha now resident
    loads = env.index.stats["resident_loads"]
    env.note("alpha", "a2")
    env.op("alpha", "c1", "succeeded")
    await _live_flush(env)  # committed; the delta is empty again
    assert not env.index._delta
    env.surface._cache.clear()
    s = await env.summary()
    assert s["kpis"]["notes_received"]["value"] == 2 and s["kpis"]["consolidations_executed"]["value"] == 1
    assert env.index.stats["resident_loads"] == loads  # applied in place, not reloaded


async def test_uncommitted_replay_is_never_counted_twice(persistent_env, indexes):
    from tests.analytics_history_support import records_of
    from live_mem.core.analytics.store import SEGMENT_PREFIX, parse_segment
    env = persistent_env.Env()
    env.note("alpha", "a1")
    env.op("alpha", "c1", "succeeded")
    await _live_flush(env)
    before = await env.summary()
    env.index._task.cancel()  # freeze the persister: the replay stays in the delta
    segments = [parse_segment(k, v) for k, v in sorted(env.storage.segments().items())]
    # A previous process's group exported again: same records, unknown absorption.
    env.index._days.clear()
    env.index.ingest_formed([s for s, _ in segments], [r for _, rows in segments for r in rows], replay=True)
    assert env.index._delta
    env.surface._cache.clear()
    after = await env.summary()
    assert _counts(after)[:2] == _counts(before)[:2] == (1, 1)


# ── round 1 findings (PR #1567) ───────────────────────────────────────
async def test_r1_f2_rebuild_keeps_unexported_groups_as_gaps_until_history_lists_them(persistent_env, indexes):
    from live_mem.core.analytics.persistent import BACKLOG
    from live_mem.core.analytics.store import SEGMENT_PREFIX
    env = persistent_env.Env()
    env.note("alpha", "a1")
    env.storage.fail_puts, env.storage.fail_prefix = 1000, SEGMENT_PREFIX
    await _live_flush(env)  # indexed and committed, not exported (S3 outage)
    await env.index.rebuild()  # committed contributions erased
    await env.index.catch_up(env.storage, env.registry.cache, env.clock)
    env.index.ready = True
    env.surface._cache.clear()
    s = await env.summary()
    day = env.clock().date()
    assert BACKLOG in env.index._days[day].unreadable and s["coverage"]["complete"] is False
    # R2: the obligation is persisted, so a restart during the outage keeps it.
    env.index = env.writer.index = env.surface._index = await indexes.restart(
        env.index, env.storage, env.registry, env.clock)
    assert env.index._days[day].pending and BACKLOG in env.index._days[day].unreadable
    await env.index.refresh(env.storage, env.registry.cache, env.clock)
    assert env.index._days[day].pending and BACKLOG in env.index._days[day].unreadable
    env.storage.fail_puts = 0
    env.clock.advance(seconds=301)
    await env.writer.flush_if_due()  # the writer exports its own group, no re-ingest
    await env.index.refresh(env.storage, env.registry.cache, env.clock)
    env.surface._cache.clear()
    s = await env.summary()
    assert s["kpis"]["notes_received"]["value"] == 1
    assert not env.index._days[day].unreadable and not env.index._days[day].pending


async def test_r1_f3_failed_read_back_of_an_unknown_commit_recovers(persistent_env, indexes):
    env = persistent_env.Env()
    begin = env.index._begin
    plan = {"unknown": 1, "readback_fails": 1}

    class Raises:
        def __init__(self, inner, exc):
            self.inner, self.exc = inner, exc

        async def wait(self):
            if self.inner is not None:
                await self.inner.wait()
            raise self.exc

    def faulty(method, *args, **kwargs):
        if method == "apply_projection" and plan["unknown"]:
            plan["unknown"] -= 1
            return Raises(begin(method, *args, **kwargs), CommitUnknown("operational_commit_unknown"))
        if method == "checkpoint" and not plan["unknown"] and plan["readback_fails"]:
            plan["readback_fails"] -= 1
            return Raises(None, StoreError("store_io"))
        return begin(method, *args, **kwargs)

    env.note("alpha", "a0")
    await _live_flush(env)
    assert (await env.summary())["kpis"]["notes_received"]["value"] == 1  # alpha resident
    env.index._begin = faulty
    env.note("alpha", "a1")
    await _live_flush(env)  # committed; its read-back failed once; the retry resolves it
    env.note("alpha", "a2")
    await _live_flush(env)
    assert env.index.unavailable is None and env.index._unresolved is None
    assert env.index.stats["persist_errors"] >= 1 and not plan["unknown"] and not plan["readback_fails"]
    env.surface._cache.clear()
    assert (await env.summary())["kpis"]["notes_received"]["value"] == 3  # warm, before any restart
    env.index = env.writer.index = env.surface._index = await indexes.restart(
        env.index, env.storage, env.registry, env.clock)
    assert (await env.summary())["kpis"]["notes_received"]["value"] == 3


async def test_r1_f4_service_commit_during_cache_loading_is_not_lost(persistent_env, indexes, monkeypatch):
    from tests.analytics_history_support import records_of
    env = persistent_env.Env()
    env.writer.observe_http("/mcp", 200, 1.0)
    await _live_flush(env)
    (service,) = [r for r in records_of(env.storage) if r["kind"] == "service"]
    read, entered, release = env.index._read, asyncio.Event(), asyncio.Event()

    async def paused(keys):
        found = await read(keys)
        if any(k.startswith("i:s:") for k in keys) and not entered.is_set():
            entered.set()  # only the loader's first read pauses, not the persister
            await release.wait()
        return found

    monkeypatch.setattr(env.index, "_read", paused)
    loading = asyncio.ensure_future(env.index._load_service())
    await entered.wait()
    # A second service sample of the same day commits while the load is paused.
    later = {**service, "id": "f" * 32, "paths": {"/api/tool": service["paths"]["/mcp"]}}
    env.index._ingest([], [later], replay=False)
    await env.index.drain()
    release.set()
    await loading
    paths = {path for start, end, writer, by_path in env.index._ram._service.values() for path in by_path}
    assert {"/mcp", "/api/tool"} <= paths


async def test_r1_f5_resident_estimate_follows_commits_and_bounds_the_cache(persistent_env, indexes):
    env = persistent_env.Env()
    env.op("alpha", "seed", "succeeded")
    await _live_flush(env)
    await env.summary()  # alpha resident
    p = ("alpha", env.registry._memory["alpha"][0])
    initial = env.index._resident[p]
    env.index.resident_bytes = initial * 3
    for i in range(300):
        env.op("alpha", f"op-{i}", "succeeded")
    await _live_flush(env)
    assert p not in env.index._resident or env.index._resident[p] > initial
    assert env.index._resident_size <= env.index.resident_bytes
    assert env.index.stats["resident_evictions"] >= 1  # grew past the bound, unpinned
    env.surface._cache.clear()
    assert (await env.summary())["kpis"]["consolidations_executed"]["value"] == 301


# ── round 3 findings (PR #1567): remaining failure windows ────────────
async def test_r3_reset_obligations_survive_a_crash_before_any_day_checkpoint(persistent_env, indexes):
    from live_mem.core.analytics.persistent import BACKLOG, OBLIGATIONS
    from live_mem.core.analytics.store import SEGMENT_PREFIX
    env = persistent_env.Env()
    env.note("alpha", "a1")
    env.storage.fail_puts, env.storage.fail_prefix = 1000, SEGMENT_PREFIX
    await _live_flush(env)  # indexed and committed, not exported (S3 outage)
    day = env.clock().date()
    old = env.index
    old._task.cancel()  # no persister: nothing after the reset can commit
    await old.rebuild()  # obligations saved, then the projection reset
    assert not await old._rows("i:d:", "i:d;")  # day checkpoints are gone
    # The process dies here; a new one reopens the store during the outage.
    index = PersistentIndex(old._begin, registry=env.registry)
    indexes._start(index)
    await index.open()
    await index.catch_up(env.storage, env.registry.cache, env.clock)
    index.ready = True
    env.index = env.writer.index = env.surface._index = index
    assert index._days[day].pending and BACKLOG in index._days[day].unreadable
    env.storage.fail_puts = 0
    env.clock.advance(seconds=301)
    await env.writer.flush_if_due()  # the writer exports its own group
    await index.refresh(env.storage, env.registry.cache, env.clock)
    await index.drain()
    assert not index._days[day].pending and not index._days[day].unreadable
    assert await index._rows("o:", "o;", OBLIGATIONS) == []  # retired once absorbed
    env.surface._cache.clear()
    assert (await env.summary())["kpis"]["notes_received"]["value"] == 1


async def test_r3_adoption_fences_a_cold_load_already_in_flight(persistent_env, indexes):
    env = persistent_env.Env()
    env.note("alpha", "a0")
    await _live_flush(env)
    p = ("alpha", env.registry._memory["alpha"][0])
    assert p not in env.index._resident  # cold
    rows, entered, release = env.index._rows, asyncio.Event(), asyncio.Event()

    async def paused(after, before, name=module.NAME):
        found = await rows(after, before, name)
        if after == f"p:{p[0]}:{p[1]}:" and not entered.is_set():
            entered.set()  # pre-commit rows already read; publication waits
            await release.wait()
        return found

    env.index._rows = paused
    load = asyncio.ensure_future(env.index._make_resident(p))
    await entered.wait()
    begin = env.index._begin
    plan = {"unknown": 1, "readback_fails": 1}

    class Raises:
        def __init__(self, inner, exc):
            self.inner, self.exc = inner, exc

        async def wait(self):
            if self.inner is not None:
                await self.inner.wait()
            raise self.exc

    def faulty(method, *args, **kwargs):
        if method == "apply_projection" and plan["unknown"] and args and args[0].name == module.NAME:
            plan["unknown"] -= 1
            return Raises(begin(method, *args, **kwargs), CommitUnknown("operational_commit_unknown"))
        if method == "checkpoint" and not plan["unknown"] and plan["readback_fails"]:
            plan["readback_fails"] -= 1
            return Raises(None, StoreError("store_io"))
        return begin(method, *args, **kwargs)

    resolve = env.index._resolve

    async def resolve_then_publish():
        adopting = env.index._unresolved is not None
        await resolve()
        if adopting and not release.is_set():
            # The paused cold load publishes between adoption and the retry's
            # install: exactly the window a missing fence leaves stale.
            release.set()
            await asyncio.wait({load})

    env.index._resolve = resolve_then_publish
    env.index._begin = faulty
    env.note("alpha", "a1")
    await _live_flush(env)  # committed, read-back failed, then adopted on the retry
    assert not plan["unknown"] and not plan["readback_fails"] and env.index._unresolved is None
    assert release.is_set() and load.done()
    await load
    env.surface._cache.clear()
    assert (await env.summary())["kpis"]["notes_received"]["value"] == 2  # warm, exact


# ── round 4 finding (PR #1567): deletions never split a logical value ─
async def test_r4_crash_between_obligation_cleanup_batches_never_leaves_a_fragment(persistent_env, indexes):
    import secrets
    from datetime import timedelta
    from live_mem.core.analytics.persistent import OBLIGATIONS
    env = persistent_env.Env()
    index = env.index
    base = env.clock().date() - timedelta(days=300)  # long expired
    obligations = {base + timedelta(days=i): {f"seg/{i}"} for i in range(99)}
    # One poorly compressible day spills over several parts.
    obligations[base + timedelta(days=99)] = {secrets.token_hex(40) for _ in range(4000)}
    await index._save_obligations(obligations)
    assert index._oblig_parts[base + timedelta(days=99)] > 1
    apply, calls = index._oblig_apply, []

    async def dies_on_second(rows, removed):
        calls.append(len(removed))
        if len(calls) == 2:
            raise RuntimeError("process died between cleanup transactions")
        return await apply(rows, removed)

    index._oblig_apply = dies_on_second
    with pytest.raises(RuntimeError):
        await index._clear_obligations()  # these days are no longer retained
    reopened = PersistentIndex(index._begin, registry=env.registry)
    await reopened.open()  # no IndexCorrupt from a half-deleted multipart value
    assert reopened._oblig_parts  # the surviving obligations are whole values
    await reopened.evict(env.clock())  # retention drops the expired days...
    await reopened._clear_obligations()  # ...and their obligations are retired
    assert await reopened._rows("o:", "o;", OBLIGATIONS) == []


async def test_r4_crash_during_purge_resumes_and_removes_every_row(persistent_env, indexes):
    # R4 class sibling, completed in R5: an interrupted purge leaves neither a
    # fragment nor orphaned rows; the durable marker resumes it at open.
    env = await persistent_env.populated()
    p = ("alpha", env.registry._memory["alpha"][0])
    beta = ("beta", env.registry._memory["beta"][0])
    index = env.index
    await index.drain()
    index._task.cancel()
    apply, calls = index._apply, []

    async def dies_mid_purge(rows, removed):
        calls.append((rows, removed))
        if len(calls) == 2:
            raise RuntimeError("process died during the purge")
        return await apply(rows, removed)

    index._apply = dies_mid_purge
    with pytest.raises(RuntimeError):
        await index._purge(p)
    assert [k for k, _ in calls[0][0]] and all(k.startswith("i:p:") for k, _ in calls[0][0])  # marker first
    prefix = f"p:{p[0]}:{p[1]}:"
    assert await index._rows(prefix, prefix[:-1] + ";")  # rows remain after the crash
    reopened = PersistentIndex(index._begin, registry=env.registry)
    indexes._start(reopened)
    await reopened.open()
    assert p not in reopened._metas and p in reopened._purging  # never served, resumed
    await reopened.drain()
    assert await reopened._rows(prefix, prefix[:-1] + ";") == []
    assert await reopened._rows(f"i:p:{p[0]}:{p[1]}", f"i:p:{p[0]}:{p[1]};") == []
    assert not reopened._purging and beta in reopened._metas


def test_r4_deletion_batches_keep_every_logical_value_whole():
    from live_mem.core.analytics.persistent import MAX_BATCH, _part_keys, _whole_batches
    keys = [k for i in range(99) for k in _part_keys(f"p:a:{'0' * 32}:0a:day-{i}", 1)]
    keys += _part_keys("p:a:" + "0" * 32 + ":0o:00", 3) + _part_keys("i:p:a:" + "0" * 32, 2)
    batches = list(_whole_batches(keys))
    assert sorted(k for b in batches for k in b) == sorted(keys)
    for batch in batches:
        assert len(batch) <= MAX_BATCH
        logical = {k.rpartition("#")[0] for k in batch}
        for value in logical:  # every part of a value sits in the same batch
            assert {k for k in keys if k.rpartition("#")[0] == value} <= set(batch)


async def test_r5_expired_day_rows_leave_together_and_orphans_are_reclaimed(persistent_env, indexes):
    from datetime import timedelta
    env = persistent_env.Env()
    env.writer.observe_http("/mcp", 200, 1.0)
    env.note("alpha", "a1")
    await _live_flush(env)
    index = env.index
    day = env.clock().date()
    assert index._inst_parts.get(f"i:s:{day.isoformat()}")
    # An older crash left a service row whose day checkpoint is gone.
    await index._apply([], index._drop_instance(f"i:d:{day.isoformat()}")[1])
    index._task.cancel()
    reopened = PersistentIndex(index._begin, registry=env.registry)
    indexes._start(reopened)
    await reopened.open()
    assert reopened._orphans == [f"i:s:{day.isoformat()}"]
    await reopened.drain()
    assert await reopened._rows("i:s:", "i:s;") == [] and not reopened._orphans
    # Retention removes a day's checkpoint and service row in one transaction.
    env.writer.observe_http("/mcp", 200, 1.0)
    env.note("alpha", "a2")
    env.index = env.writer.index = env.surface._index = reopened
    await _live_flush(env)
    assert reopened._inst_parts.get(f"i:s:{day.isoformat()}") and reopened._inst_parts.get(f"i:d:{day.isoformat()}")
    groups = []
    commit = reopened._commit

    async def recorded(batch):
        groups.extend(sorted(removed) for _, removed, _ in batch)  # never-split units
        return await commit(batch)

    reopened._commit = recorded
    await reopened.evict(env.clock() + timedelta(days=reopened.retention_days + 2))
    day_units = [g for g in groups if any(k.startswith("i:d:") for k in g)]
    assert day_units and all(any(k.startswith("i:s:") for k in g) for g in day_units)
    assert await reopened._rows("i:s:", "i:s;") == [] and await reopened._rows("i:d:", "i:d;") == []


async def test_r6_refused_purge_marker_keeps_the_inventory_for_the_retry(persistent_env, indexes):
    env = await persistent_env.populated()
    p = ("alpha", env.registry._memory["alpha"][0])
    beta = ("beta", env.registry._memory["beta"][0])
    index = env.index
    await index.drain()
    apply, refused = index._apply, []

    async def refuse_marker_once(rows, removed):
        if not refused and any(k.startswith("i:p:alpha:") for k, _ in rows):
            refused.append(True)
            raise StoreError("operational_busy")  # refused before COMMIT
        return await apply(rows, removed)

    index._apply = refuse_marker_once
    index._purges.add(p)
    index._wake.set()
    await index.drain()  # the persister retries after the refusal
    assert refused
    prefix = f"p:{p[0]}:{p[1]}:"
    assert await index._rows(prefix, prefix[:-1] + ";") == []
    assert p not in index._metas and p not in index._purging
    restarted = await indexes.restart(index, env.storage, env.registry, env.clock)
    assert p not in restarted._metas and beta in restarted._metas
    assert await restarted._rows(prefix, prefix[:-1] + ";") == []


# ── #1918: concurrent cold reads of one partition ─────────────────────
# Search: rg -n 'resident|concurrent|_loading|cancel|shield' on this file and
# rg -n '_make_resident' tests. test_r3_adoption_fences_a_cold_load_already_in_flight,
# test_store_failure_fails_closed_instead_of_an_empty_answer and
# test_r1_f5_resident_estimate_follows_commits_and_bounds_the_cache each have a
# single reader; the cases below add what they cannot express: several readers
# of one load, their cancellation, and a read arriving as the decode returns.
WATCHDOG_SECONDS = 60


async def _late_cold_read(directory):
    """Child process of the test below; a spin here can only be stopped from outside."""
    from tests.test_analytics_read import ADMIN, Env
    indexes = Indexes(Path(directory))
    env = Env()
    index = env.index = env.writer.index = env.surface._index = indexes.fresh(env.registry)
    env.op("alpha", "late-read-proof", "succeeded")
    await _live_flush(env)
    p = ("alpha", env.registry._memory["alpha"][0])
    assert p in index._metas and p not in index._resident
    loop, decode, late, beats, at_decode = asyncio.get_running_loop(), index._decode_partition, [], [], []

    async def heartbeat():
        while True:
            beats.append(loop.time())
            await asyncio.sleep(0.01)

    async def decode_then_enqueue(q):
        decoded = await decode(q)
        if not at_decode:
            # Runnable before the request that started this load can resume. A
            # request already past its scope resolution: running those awaits
            # here would let the first request finish and hide the interleaving.
            at_decode.append(len(beats))
            loop.call_soon(lambda: late.append(asyncio.ensure_future(env.surface._prepare({p[0]: p[1]}, False))))
        return decoded

    index._decode_partition = decode_then_enqueue
    pulse = asyncio.ensure_future(heartbeat())
    page = await env.surface.operations(ADMIN, window="24h")
    handle = await late[0]
    await asyncio.sleep(0.05)
    print(json.dumps({
        "status": page["status"], "ops": [row["op_id"] for row in page["rows"]],
        "late_rows": len(handle.view(as_of=env.clock()).ops[p]),
        "progressed": len(beats) > at_decode[0],
        "resident": p in index._resident, "loading": len(index._loading),
        "loads": index.stats["resident_loads"]}), flush=True)
    handle.release()
    pulse.cancel()
    await indexes.close()


def test_1918_read_arriving_as_a_decode_returns_cannot_starve_the_event_loop(tmp_path):
    program = ("import asyncio, faulthandler, sys\n"
               "from tests.test_analytics_persistent import _late_cold_read\n"
               f"faulthandler.dump_traceback_later({WATCHDOG_SECONDS - 10})\n"
               "asyncio.run(_late_cold_read(sys.argv[1]))\n")
    try:
        completed = subprocess.run(
            [sys.executable, "-c", program, str(tmp_path)],
            cwd=Path(__file__).resolve().parents[1],
            env={**os.environ, "PYTHONPATH": os.pathsep.join(filter(None, sys.path))},
            capture_output=True, text=True, timeout=WATCHDOG_SECONDS, check=False)
    except subprocess.TimeoutExpired as exc:
        pytest.fail(f"event loop starved, child killed after {WATCHDOG_SECONDS}s:\n{exc.stdout}\n{exc.stderr}")
    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout.splitlines()[-1]) == {
        "status": "ok", "ops": ["late-read-proof"], "late_rows": 1, "progressed": True,
        "resident": True, "loading": 0, "loads": 1}


class _HeldDecode:
    """The real decode of a partition, counted and held open until released."""

    def __init__(self, index, *failures):
        self.decode, self.failures = index._decode_partition, list(failures)
        self.calls, self.finished, self.release = 0, asyncio.Event(), asyncio.Event()
        index._decode_partition = self

    async def __call__(self, p):
        self.calls += 1
        decoded = await self.decode(p)
        self.finished.set()  # the rows are read: anything committed now makes them stale
        await self.release.wait()
        if self.failures:
            raise self.failures.pop(0)
        return decoded


async def _cold_partition(env, space="alpha"):
    env.op(space, "seed", "succeeded")
    await _live_flush(env)
    p = (space, env.registry._memory[space][0])
    assert p in env.index._metas and p not in env.index._resident
    return p


def _readers(env, p, count):
    return [asyncio.ensure_future(env.index.prepare([p], admin=False, now=env.clock())) for _ in range(count)]


async def _settle():
    """Let every runnable task reach its next real suspension."""
    for _ in range(50):
        await asyncio.sleep(0)


def _rows(env, handle, p):
    return sorted(key for key in handle.view(as_of=env.clock()).ops[p])


def _assert_idle(index):
    assert index._loading == {} and index._pins == {}


async def test_1918_concurrent_readers_share_one_decode_and_the_same_rows(persistent_env, indexes):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    decode = _HeldDecode(index)
    index.resident_bytes = 1  # any published partition is over the bound
    readers = _readers(env, p, 3)
    await decode.finished.wait()
    await _settle()
    assert decode.calls == 1 and p in index._loading and p not in index._resident
    decode.release.set()
    handles = await asyncio.wait_for(asyncio.gather(*readers), WATCHDOG_SECONDS)
    assert decode.calls == 1 and index.stats["resident_loads"] == 1 and index._loading == {}
    assert p in index._resident  # over the bound but pinned: readers keep their rows
    rows = [_rows(env, handle, p) for handle in handles]
    assert len(rows[0]) == 1 and rows == [rows[0]] * 3
    for handle in handles:
        assert p in index._resident  # the last pin alone lets the bound apply
        handle.release()
    _assert_idle(index)
    assert p not in index._resident and index._resident_size == 0


@pytest.mark.parametrize("cancelled", [0, 1], ids=["first-reader", "joined-reader"])
async def test_1918_cancelling_one_reader_keeps_the_shared_load(persistent_env, indexes, cancelled):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    decode = _HeldDecode(index)
    readers = _readers(env, p, 2)
    await decode.finished.wait()
    await _settle()
    readers[cancelled].cancel()
    await _settle()
    assert readers[cancelled].cancelled() and p in index._loading  # the work goes on
    decode.release.set()
    handle = await asyncio.wait_for(readers[1 - cancelled], WATCHDOG_SECONDS)
    assert decode.calls == 1 and index.stats["resident_loads"] == 1
    assert len(_rows(env, handle, p)) == 1
    handle.release()
    _assert_idle(index)


@pytest.mark.parametrize("cancel_first", [True, False], ids=["cancelled-then-released", "released-then-cancelled"])
async def test_1918_load_abandoned_by_every_reader_publishes_nothing_then_retries(persistent_env, indexes, cancel_first):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    decode = _HeldDecode(index)
    readers = _readers(env, p, 2)
    await decode.finished.wait()
    await _settle()
    if not cancel_first:
        decode.release.set()  # the load resumes before the readers can see their cancellation
    for reader in readers:
        reader.cancel()
    await _settle()
    assert all(reader.cancelled() for reader in readers) and index._pins == {}
    decode.release.set()
    await _settle()
    _assert_idle(index)
    assert p not in index._resident and p not in index._ram._ops and index.stats["resident_loads"] == 0
    handle = await asyncio.wait_for(index.prepare([p], admin=False, now=env.clock()), WATCHDOG_SECONDS)
    assert decode.calls == 2 and index.stats["resident_loads"] == 1
    assert len(_rows(env, handle, p)) == 1
    handle.release()
    _assert_idle(index)


async def _after_the_cutoff_pass(index, env):
    """A later instant making the seed rows expired, this cutoff's pass already run."""
    from datetime import timedelta
    later = env.clock() + timedelta(days=index.retention_days + 5)
    (await index.prepare([], admin=False, now=later)).release()
    return later


def _count_passes(index):
    evict, passes = index._ram.evict_async, []

    def counted(now):
        passes.append(now)
        return evict(now)

    index._ram.evict_async = counted
    return passes


async def _published_for_a_request_cancelled_afterwards(index, p, later):
    pack = index._schedule_pack
    reader = asyncio.ensure_future(index.prepare([p], admin=False, now=later))

    def cancel_then_pack():
        reader.cancel()  # published for a live request, cancelled before its own pass
        pack()

    index._schedule_pack = cancel_then_pack
    await asyncio.wait({reader}, timeout=WATCHDOG_SECONDS)
    index._schedule_pack = pack
    assert reader.cancelled() and p in index._resident and index._ram._ops[p]


async def test_1918_rows_published_for_a_request_cancelled_afterwards_still_follow_retention(persistent_env, indexes):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    later = await _after_the_cutoff_pass(index, env)
    await _published_for_a_request_cancelled_afterwards(index, p, later)
    passes = _count_passes(index)
    handle = await asyncio.wait_for(index.prepare([p], admin=False, now=later), WATCHDOG_SECONDS)
    assert _rows(env, handle, p) == [] and len(passes) == 1
    handle.release()
    (await index.prepare([p], admin=False, now=later)).release()
    assert len(passes) == 1  # nothing published since: no other pass
    _assert_idle(index)


async def test_1918_concurrent_reads_share_one_retention_pass(persistent_env, indexes):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    later = await _after_the_cutoff_pass(index, env)
    await _published_for_a_request_cancelled_afterwards(index, p, later)
    await index._packing  # a packed partition: its pass yields between its blocks
    passes = _count_passes(index)
    handles = await asyncio.wait_for(asyncio.gather(*(index.prepare([p], admin=False, now=later) for _ in range(2))),
                                     WATCHDOG_SECONDS)
    assert [_rows(env, handle, p) for handle in handles] == [[], []] and len(passes) == 1
    for handle in handles:
        handle.release()
    _assert_idle(index)


async def test_1918_rows_published_during_a_retention_pass_get_the_next_one(persistent_env, indexes):
    env = persistent_env.Env()
    p, q = await _cold_partition(env), await _cold_partition(env, "beta")
    index = env.index
    later = await _after_the_cutoff_pass(index, env)
    await _published_for_a_request_cancelled_afterwards(index, p, later)
    evict = index._ram.evict_async

    async def publishing_behind_the_pass(now):
        await evict(now)
        index._ram.evict_async = evict
        await _published_for_a_request_cancelled_afterwards(index, q, later)

    index._ram.evict_async = publishing_behind_the_pass
    handle = await asyncio.wait_for(index.prepare([p], admin=False, now=later), WATCHDOG_SECONDS)
    assert _rows(env, handle, p) == [] and index._ram._ops[q]  # not seen by that pass
    handle.release()
    handle = await asyncio.wait_for(index.prepare([q], admin=False, now=later), WATCHDOG_SECONDS)
    assert _rows(env, handle, q) == []
    handle.release()
    _assert_idle(index)


async def test_1918_rows_of_a_prepare_cancelled_on_a_later_partition_still_follow_retention(persistent_env, indexes):
    env = persistent_env.Env()
    p, q = await _cold_partition(env), await _cold_partition(env, "beta")
    index = env.index
    later = await _after_the_cutoff_pass(index, env)
    decode = index._decode_partition
    reader = asyncio.ensure_future(index.prepare([p, q], admin=False, now=later))

    async def cancelled_on_the_second(partition):
        if partition == q:
            reader.cancel()
        return await decode(partition)

    index._decode_partition = cancelled_on_the_second
    await asyncio.wait({reader}, timeout=WATCHDOG_SECONDS)
    assert reader.cancelled() and p in index._resident

    async def abandoned_load_ended():
        while index._loading:
            await asyncio.sleep(0.01)

    await asyncio.wait_for(abandoned_load_ended(), WATCHDOG_SECONDS)
    assert q not in index._resident
    handle = await asyncio.wait_for(index.prepare([p], admin=False, now=later), WATCHDOG_SECONDS)
    assert _rows(env, handle, p) == []
    handle.release()
    _assert_idle(index)


async def test_1918_reader_joining_an_abandoned_load_gets_its_rows(persistent_env, indexes):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    decode = _HeldDecode(index)
    (first,) = _readers(env, p, 1)
    await decode.finished.wait()
    first.cancel()
    await _settle()
    (late,) = _readers(env, p, 1)
    await _settle()
    decode.release.set()
    handle = await asyncio.wait_for(late, WATCHDOG_SECONDS)
    assert decode.calls == 1 and index.stats["resident_loads"] == 1
    assert len(_rows(env, handle, p)) == 1
    handle.release()
    _assert_idle(index)


async def test_1918_failure_of_an_abandoned_load_is_reported_and_retried(persistent_env, indexes, caplog):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    decode = _HeldDecode(index, StoreError("store_io"))
    unhandled = []
    asyncio.get_running_loop().set_exception_handler(lambda _, context: unhandled.append(context))
    (reader,) = _readers(env, p, 1)
    await decode.finished.wait()
    reader.cancel()
    await _settle()
    with caplog.at_level(logging.WARNING, logger="live_mem.analytics"):
        decode.release.set()
        await _settle()
    gc.collect()  # an unretrieved task exception is reported when the task is collected
    assert not unhandled
    assert any("StoreError" in record.getMessage() for record in caplog.records)
    _assert_idle(index)
    assert p not in index._resident
    handle = await asyncio.wait_for(index.prepare([p], admin=False, now=env.clock()), WATCHDOG_SECONDS)
    assert decode.calls == 2 and len(_rows(env, handle, p)) == 1
    handle.release()
    _assert_idle(index)


async def test_1918_failed_load_reaches_every_reader_then_a_retry_succeeds(persistent_env, indexes):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    decode = _HeldDecode(index, StoreError("store_io"))
    admin = persistent_env.ADMIN
    requests = [asyncio.ensure_future(env.surface.operations(admin, window="24h")),
                asyncio.ensure_future(env.surface.summary(admin, window="24h"))]
    await decode.finished.wait()
    await _settle()
    decode.release.set()
    for answer in await asyncio.wait_for(asyncio.gather(*requests), WATCHDOG_SECONDS):
        assert answer == {"status": "unavailable", "reason": "index_unavailable", "as_of": answer["as_of"]}
    assert decode.calls == 1 and p not in index._resident
    _assert_idle(index)
    page = await env.surface.operations(admin, window="24h")
    summary = await env.surface.summary(admin, window="24h")
    assert decode.calls == 2 and index.stats["resident_loads"] == 1
    assert page["status"] == "ok" and [row["op_id"] for row in page["rows"]] == ["seed"]
    assert summary["kpis"]["consolidations_executed"]["value"] == 1
    _assert_idle(index)


async def test_1918_commit_during_a_shared_load_is_read_again_for_every_reader(persistent_env, indexes):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    decode = _HeldDecode(index)
    readers = _readers(env, p, 2)
    await decode.finished.wait()
    await _settle()
    env.op("alpha", "committed-meanwhile", "succeeded")
    await _live_flush(env)
    assert p not in index._resident  # the commit cannot reach what is not published
    decode.release.set()
    handles = await asyncio.wait_for(asyncio.gather(*readers), WATCHDOG_SECONDS)
    assert decode.calls == 2 and index.stats["resident_loads"] == 1  # one shared reread
    assert [len(_rows(env, handle, p)) for handle in handles] == [2, 2]
    for handle in handles:
        handle.release()
    _assert_idle(index)


async def test_1918_purge_during_a_shared_load_publishes_nothing(persistent_env, indexes):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    await index.drain()
    index._task.cancel()
    decode = _HeldDecode(index)
    readers = _readers(env, p, 2)
    await decode.finished.wait()
    await _settle()
    apply, applied = index._apply, []

    async def release_once_marked(rows, removed):
        applied.append(rows)
        if len(applied) == 2:
            # Durably marked and out of the directory, its version not bumped yet.
            assert p not in index._metas
            decode.release.set()
            await _settle()
        return await apply(rows, removed)

    index._apply = release_once_marked
    await index._purge(p)
    assert len(applied) > 2 and decode.release.is_set()
    handles = await asyncio.wait_for(asyncio.gather(*readers), WATCHDOG_SECONDS)
    assert decode.calls == 1 and index.stats["resident_loads"] == 0
    assert p not in index._resident and p not in index._ram._ops and p not in index._sizes
    assert [_rows(env, handle, p) for handle in handles] == [[], []]
    for handle in handles:
        handle.release()
    _assert_idle(index)


async def test_1918_load_cancelled_before_it_ran_leaves_no_permanent_entry(persistent_env, indexes):
    env = persistent_env.Env()
    p = await _cold_partition(env)
    index = env.index
    (reader,) = _readers(env, p, 1)
    await asyncio.sleep(0)  # the reader registered the load; its first step is still queued
    index._loading[p].task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await reader
    assert index._pins == {}
    handle = await asyncio.wait_for(index.prepare([p], admin=False, now=env.clock()), WATCHDOG_SECONDS)
    assert index.stats["resident_loads"] == 1 and len(_rows(env, handle, p)) == 1
    handle.release()
    _assert_idle(index)


async def test_op7_restore_keeps_unexported_groups_as_gaps_through_the_binding_gate(persistent_env, indexes,
                                                                                      tmp_path):
    # PR #2151 R1-F3: the OP7 rebuild of a restored image goes through OP5's own
    # reset, so the day checkpoint's absorbed-but-unexported segment survives
    # as a durable obligation (the r1_f2 export-outage case, through the gate).
    from datetime import datetime, timezone
    from live_mem.core import operational_backup as ob
    from live_mem.core.analytics.persistent import BACKLOG
    from live_mem.core.analytics.store import SEGMENT_PREFIX
    from tests.test_operational_recovery import SnapshotMemoryStorage
    async def held():
        pass
    env = persistent_env.Env()
    env.note("alpha", "a1")
    env.storage.fail_puts, env.storage.fail_prefix = 1000, SEGMENT_PREFIX
    await _live_flush(env)  # indexed and committed, not exported (S3 outage)
    day = env.clock().date()
    assert env.index._days[day].segments or env.index._days[day].pending
    (runtime, _), = indexes.runtimes
    canonical = SnapshotMemoryStorage()
    assert await REAL_VERIFY_BINDING(runtime, canonical, fence=held) == "bound"
    out = tmp_path / "op7-out"
    out.mkdir(mode=0o700)
    image = ob.write_local_snapshot(runtime.settings, out, now=datetime.now(timezone.utc))
    target = tmp_path / "op7-restored"
    target.mkdir(mode=0o700)
    await ob.restore(canonical, target, snapshot_path=image)
    restored = OperationalRuntime(SimpleNamespace(operational_directory=str(target)))
    await restored.start()
    try:
        assert await REAL_VERIFY_BINDING(restored, canonical, fence=held) == "restored"
        index = PersistentIndex(restored.begin, registry=env.registry)
        indexes._start(index)
        await index.open()
        await index.catch_up(env.storage, env.registry.cache, env.clock)
        assert index._days[day].pending and BACKLOG in index._days[day].unreadable
    finally:
        index._task.cancel()
        await restored.close()
