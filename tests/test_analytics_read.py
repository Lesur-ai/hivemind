"""Permission-scoped analytics read surface, STATS-4 (#697, contract §7–§9).

Deterministic clock and the STATS-1 in-memory storage double; the read
surface runs against a real writer, generation registry and derived index.
No real S3, network, LLM or Graph dependency.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from live_mem.core import analytics
from live_mem.core.analytics import aggregate
from live_mem.core.analytics import records as rec
from live_mem.core.analytics.index import AnalyticsIndex, OpRow, effective, HISTORY
from live_mem.core.analytics.read import ReadSurface
from live_mem.core.analytics.generations import generation_key
from tests.analytics_history_support import Clock, FakeStorage, make_space, catalog_inventory, make_writer

T0 = datetime(2026, 10, 12, 10, 0, 0, tzinfo=timezone.utc)
ALL = rec.COLLECTION_DOMAINS
ADMIN = {"permissions": ["admin"], "allowed_resources": [], "client_name": "root"}


def reader(*spaces):
    return {"permissions": ["read"], "allowed_resources": list(spaces), "client_name": "viewer"}


@pytest.fixture(params=["read", "managed", "local"])
def scoped_caller(request, monkeypatch):
    if request.param == "read":
        yield reader("alpha")
        return
    from live_mem.auth import context
    from live_mem.core import auth_runtime, local_mode

    if request.param == "local":
        # LOCAL-5 (#1666): profile L on common spaces; "beta" and "gamma" are
        # the sealed spaces, the local counterpart of "outside the allowlist".
        monkeypatch.setattr(local_mode, "_state", local_mode.ModeState(
            "off", 1, {"beta", "gamma"}, "33333333-3333-4333-8333-333333333333"))
        with context.local_caller_scope(local_mode.admit_caller([b"claude"])):
            yield context.get_local_caller().token_view()
        return

    if request.param == "managed":
        # #1257: current per-space resource rights of a managed credential.
        rights = {"alpha": frozenset({"read", "write"})}
        monkeypatch.setattr(auth_runtime, "_runtime", SimpleNamespace(
            managed_actions=lambda info, space, actions: rights.get(space, frozenset()) & set(actions),
            managed_spaces=lambda info: tuple(sorted(rights))))
        yield {"type": context.MANAGED_TYPE, "mode": "managed", "permissions": [],
               "allowed_resources": [], "client_name": "managed-agent"}
        return


class Storage(FakeStorage):
    async def list_prefixes(self, prefix, delimiter="/", max_prefixes=0):
        return sorted({k.split("/", 1)[0] + "/" for k in self.objects if "/" in k})


class Env:
    def __init__(self, collects=None):
        self.storage, self.clock = Storage(), Clock(T0)
        for space in ("alpha", "beta", "gamma"):
            make_space(self.storage, space)
        self.writer, self.registry = make_writer(
            self.storage, self.clock, **({} if collects is None else {"collects": collects})
        )
        self.index = AnalyticsIndex()
        self.index.ready = True
        self.writer.index = self.index
        self.surface = ReadSurface(
            self.writer, self.index, catalog_inventory(self.storage, clock=self.clock), clock=self.clock
        )

    def at(self, **delta):
        return T0 + timedelta(**delta)

    def op(self, space, op, state, *, family="consolidation", rev=1, minutes=-60, run=120, **extra):
        finished = self.at(minutes=minutes)
        times = dict(queued_at=finished - timedelta(seconds=run + 30),
                     started_at=finished - timedelta(seconds=run))
        if state in rec.TERMINAL_STATES:
            times["finished_at"] = finished
        times.update(extra.pop("times", {}))
        assert self.writer.emit(rec.operation, space=space, family=family, op=op, rev=rev,
                                state=state, **times, **extra)

    def note(self, space, key, *, minutes=-30, size=100, agent="agent-a", category="decision",
             agent_id=None):
        assert self.writer.emit(rec.admission, space=space, note_key=key,
                                admitted_at=self.at(minutes=minutes), size=size,
                                agent=agent, category=category, agent_id=agent_id)

    async def flush(self):
        self.clock.advance(seconds=301)
        await self.writer.flush_if_due()

    async def summary(self, token=ADMIN, **kw):
        result = await self.surface.summary(token, **{"window": "24h", **kw})
        assert result["status"] in ("ok", "partial"), result
        return result


async def populated(collects=ALL, *, identities=False):
    env = Env(collects)
    env.note("alpha", "a1", agent_id="00000000-0000-4000-8000-000000000001" if identities else None)
    env.note("alpha", "a2", agent="agent-b", category="todo")
    env.note("alpha", "a3", minutes=-90)
    env.note("beta", "b1", size=50)
    env.op("alpha", "c1", "succeeded", measures={"notes_processed": 5, "notes_total": 5})
    env.op("alpha", "c2", "failed", run=600, measures={"notes_processed": 0})
    env.op("alpha", "c3", "queued", rev=0)
    env.op("beta", "c1", "succeeded", run=30, measures={"notes_processed": 3})
    env.op("beta", "k1", "succeeded", family="compaction", origin="automatic", parent="c1",
           measures={"compacted_bytes_before": 100, "compacted_bytes_after": 140})
    for space in ("alpha", "beta"):
        env.op(space, "dest-1:job-1", "succeeded", family="long_document", destination="dest-1",
               measures={"created_entities": 7, "created_relations": 2, "documents_submitted": 1})
    await env.flush()
    return env


# ── aggregation: hand-counted fixture ─────────────────────────────────
async def test_summary_sections_match_hand_counted_operations():
    env = await populated()
    s = await env.summary()
    assert s["scope"] == {"spaces_count": 3, "denied_spaces": []}
    k = s["kpis"]
    assert k["notes_received"]["value"] == 4 and k["notes_received"]["processed"] == 8
    assert k["consolidations_executed"] == {**k["consolidations_executed"], "value": 3, "active": 1}
    assert (k["notes_per_consolidation"]["numerator"], k["notes_per_consolidation"]["denominator"]) == (8, 2)
    assert k["success_rate"]["numerator"] == 5 and k["success_rate"]["denominator"] == 6
    assert k["success_rate"]["failures"] == 1
    short = s["families"]["short"]
    assert (short["notes_received"], short["bytes_received"], short["active_agents"]) == (4, 350, 2)
    assert short["categories"] == {"decision": 3, "todo": 1}
    cons = s["families"]["consolidation"]
    assert cons["outcomes"]["succeeded"] == 2 and cons["outcomes"]["failed"] == 1
    assert cons["active"]["queued"] == 1 and cons["requested"] == 4
    # A size increase stays a negative gain, never clamped (§3.7).
    gain = s["compaction"]["gain"]
    assert (gain["gain_bytes"], gain["ratio"], gain["n"]) == (-40, -0.4, 1)
    # A Graph job shared by two spaces creates its entities once (§4.4).
    docs = s["long"]["documents"]
    assert docs["created_entities"]["sum"] == 7 and docs["shared_job_operations"] == 2
    durations = s["distributions"]["consolidation"]["execution_s"]
    assert (durations["n"], durations["p50"], durations["max"]) == (3, 120.0, 600.0)
    assert sum(s["series"]["consolidation"]) == 3 and sum(s["series"]["short"]) == 4
    assert [r["space_id"] for r in s["ranking"]["rows"]] == ["alpha", "beta"]
    assert s["heatmap"]["spaces"] == ["alpha", "beta"] and sum(map(sum, s["heatmap"]["cells"])) == 6
    home = s["home_activity"]
    assert home["totals"]["notes_received"] == 4
    assert home["totals"]["active_spaces"] == 2
    assert sum(n or 0 for n in home["histogram"]) == 4
    assert home["heatmap"]["spaces"] == ["alpha", "beta"]
    assert [sum(n or 0 for n in row) for row in home["heatmap"]["cells"]] == [3, 1]
    assert sum(n or 0 for n in home["heatmap"]["others"]["counts"]) == 0
    assert sum(c["notes"] for c in home["categories"]) == 4
    assert {c["category"] for c in home["categories"]} == rec.CATEGORIES
    # Old admissions carry a display label, never a stable identity.
    assert home["agents"]["unknown_notes"] == 4
    assert home["totals"]["contributing_agents"] is None
    assert home["agents"]["rows"] == []
    assert home["agents"]["others"] == {"agents": 0, "notes": 0}
    assert s["errors"] == [] and "service" in s


async def test_outcome_filter_narrows_series_but_keeps_kpi_breakdowns():
    env = await populated()
    s = await env.summary(outcomes="failed")
    assert sum(s["series"]["consolidation"]) == 1
    assert s["kpis"]["consolidations_executed"]["value"] == 3


@pytest.mark.parametrize("window,buckets", [("24h", 24), ("7d", 7), ("30d", 30)])
async def test_consolidation_measure_series_is_scoped_complete_and_filter_independent(window, buckets):
    env = Env()
    for n in range(120):
        measures = {"notes_processed": 2}
        if n < 80:
            measures.update(llm_prompt_tokens=10, llm_completion_tokens=5)
        env.op("alpha", f"c-{n}", "failed" if n % 2 else "succeeded", measures=measures)
    env.op("beta", "other", "succeeded", measures={"notes_processed": 900, "llm_prompt_tokens": 900, "llm_completion_tokens": 900})
    await env.flush()
    s = await env.summary(reader("alpha"), window=window, outcomes="failed")
    series = s["consolidation_activity"]
    assert series["collected"] is True and len(series["buckets"]) == buckets
    assert sum(bucket["operations"] for bucket in series["buckets"]) == 120
    assert sum(bucket["notes_processed"] or 0 for bucket in series["buckets"]) == 240
    assert sum(bucket["notes_reported"] for bucket in series["buckets"]) == 120
    assert sum(bucket["prompt_tokens"] or 0 for bucket in series["buckets"]) == 800
    assert sum(bucket["completion_tokens"] or 0 for bucket in series["buckets"]) == 400
    assert sum(bucket["tokens_reported"] for bucket in series["buckets"]) == 80
    assert all(bucket["notes_processed"] is None and bucket["prompt_tokens"] is None
               for bucket in series["buckets"] if not bucket["operations"])
    assert s["families"]["consolidation"]["notes_processed"]["sum"] == 240


async def test_zero_denominators_and_missing_measures_are_null():
    env = Env()
    env.op("alpha", "c1", "cancelled", times={"started_at": None})
    await env.flush()
    s = await env.summary()
    assert s["kpis"]["success_rate"]["value"] is None
    assert s["kpis"]["notes_per_consolidation"]["value"] is None
    assert s["families"]["consolidation"]["notes_processed"]["sum"] is None
    bucket = next(item for item in s["consolidation_activity"]["buckets"] if item["operations"])
    assert bucket == {"operations": 1, "notes_processed": None, "notes_reported": 0,
                      "prompt_tokens": None, "completion_tokens": None, "tokens_reported": 0}
    assert s["distributions"]["consolidation"]["execution_s"]["excluded"] == 1


async def test_uncollected_family_is_null_not_observed_zero():
    env = await populated(collects={"service"})
    s = await env.summary()
    assert s["kpis"]["notes_received"] == {"value": None, "unit": "notes", "reason": "not_collected"}
    assert s["families"]["consolidation"] == {"collected": False, "reason": "not_collected"}
    assert s["consolidation_activity"] == {"collected": False, "reason": "not_collected"}
    assert s["series"]["short"] is None and s["backlog"]["collected"] is False
    assert s["coverage"]["families"]["short"]["collected"] is False
    assert s["home_activity"]["reason"] == "not_collected"
    assert all(v is None for v in s["home_activity"]["totals"].values())


async def test_consolidation_measure_series_filtered_out_is_not_zero():
    env = await populated()
    s = await env.summary(families="short")
    assert s["consolidation_activity"] == {"collected": False, "reason": "filtered_out"}


@pytest.mark.parametrize("collects", [None, {"short", "service"}])
async def test_writer_records_what_it_collects(collects):
    env = Env(collects=collects)
    await env.flush()
    started = [r for r in env.index._starts]
    assert started == [env.writer.writer_id]
    assert env.index._collects[env.writer.writer_id] == (ALL if collects is None else collects)


# ── document indexing: event and source reconciliation ────────────────
async def test_document_indexing_reconciles_jobs_revisions_archives_and_utc_days():
    env = Env()
    midnight = T0.replace(hour=0)
    before = midnight - timedelta(milliseconds=1)
    def job(space, ident, state="succeeded", rev=1, finished=midnight, **extra):
        env.op(space, "dest:" + ident, state, family="long_document", rev=rev,
               destination="dest", times={"finished_at": finished},
               measures={"documents_submitted": 1}, **extra)
    job("alpha", "retry", "running", rev=0)
    job("alpha", "retry", finished=before)
    job("alpha", "retry", rev=2, finished=before)  # correction, same event
    job("beta", "retry", finished=before)  # shared destination/job
    job("alpha", "reindex", finished=midnight)  # new job, same document
    job("alpha", "failed", "failed")
    job("alpha", "skipped", "skipped")
    job("alpha", "future", finished=env.at(days=1))
    job("alpha", "conflict", finished=midnight)
    job("beta", "conflict", finished=env.at(days=-31))
    job("alpha", "submission_unbound")  # synthetic identity without a Graph job
    env.op("alpha", "capture", "succeeded", family="long_archive",
           times={"queued_at": before, "finished_at": midnight},
           measures={"documents": 3, "archive_separate": False, "failed_passes": 2})
    env.op("alpha", "partial-capture", "partial", family="long_archive",
           measures={"documents": 5})
    # A shared job in an invisible space must not supply a conflict or count.
    job("gamma", "retry", finished=env.at(minutes=-1))
    await env.flush()
    await env.index.warm(env.storage, env.registry.cache, env.clock)
    await env.index.pack()
    s = await env.summary(reader("alpha", "beta"), window="30d")
    d = s["document_indexing"]
    assert d["metric"] == "successful_document_indexing_events" and d["unit"] == "documents"
    assert len(d["values"]) == 30 and d["values"][-2:] == [1, 1]
    assert all(v is None for v in d["values"][:-2])
    assert d["total"] == 2 and d["status"] == "partial"
    assert d["provenance"]["direct_events"] == 2
    assert d["provenance"]["ambiguous_archives"] == 2
    assert d["provenance"]["ambiguous_documents"] == 2
    assert d["coverage"]["buckets"][-1]["complete"] is False
    assert s["series"]["long_document"][-2:] == [2, 5]  # old operation metric unchanged
    env.clock.advance(seconds=16)
    replay = (await env.summary(reader("alpha", "beta"), window="30d"))["document_indexing"]
    assert replay == d  # warm replay and retained revisions never increment events
    filtered = (await env.summary(reader("alpha"), window="30d", outcomes="failed"))["document_indexing"]
    assert filtered["status"] == "unavailable" and filtered["reason"] == "filtered_out"


async def test_document_indexing_observed_zero_source_gaps_and_ambiguous_identity():
    env = Env()
    # Establish a current generation even in an empty space.
    await env.registry.for_write("alpha")
    def source(at, available=True, limited=False):
        # Local archive discovery is independent of Graph availability.
        # Missing/failed/limited inventory cannot certify idle zero.
        assert env.writer.emit(rec.snapshot, space="alpha", as_of=at,
            sample="long_archive_backlog", gauges={"archive_inventory_available": available and not limited})
        assert env.writer.emit(rec.snapshot, space="alpha", as_of=at,
            sample="long_document_source", gauges={"long_document_source_available": False,
                                                  "long_document_source_limited": False})
    source(env.clock())
    await env.flush()
    await env.index.pack()  # source namespaces, not only operation rows
    env.clock.advance(hours=2)
    d = (await env.summary(reader("alpha")))["document_indexing"]
    assert d["values"][:21] == [None] * 21
    assert d["values"][-2:] == [0, 0]
    assert d["coverage"]["buckets"][-2]["complete"]
    assert d["total"] is None  # partial whole-window zero is still unknown
    for rev, state in enumerate(("queued", "running", "blocked")):
        env.op("alpha", "dest:lagged", state, family="long_document", rev=rev,
               destination="dest", times={"queued_at": env.at(hours=1),
                                          "started_at": env.at(hours=1), "finished_at": None},
               measures={"documents_submitted": 1})
        await env.flush()
        unresolved = (await env.summary(reader("alpha")))["document_indexing"]
        assert unresolved["values"][-2:] == [None, None], "active-direct-uncertainty"
        assert not any(b["complete"] for b in unresolved["coverage"]["buckets"][-2:])
    # The observer can report success later, backdated into an earlier hour.
    env.op("alpha", "dest:lagged", "succeeded", family="long_document", rev=3,
           destination="dest", times={"queued_at": env.at(hours=1), "started_at": env.at(hours=1),
                                      "finished_at": env.at(hours=1, minutes=5)},
           measures={"documents_submitted": 1})
    await env.flush()
    resolved = (await env.summary(reader("alpha")))["document_indexing"]
    assert resolved["values"][-2:] == [1, 0]
    assert resolved["coverage"]["buckets"][-2]["complete"]
    source(env.clock(), limited=True)
    env.op("alpha", "unbound", "succeeded", family="long_document",
           minutes=121, measures={"documents_submitted": 1})
    await env.flush()
    limited = (await env.summary(reader("alpha")))["document_indexing"]
    assert limited["values"][-1] is None
    assert limited["provenance"]["ambiguous_documents"] == 1
    assert not limited["coverage"]["buckets"][-1]["complete"]
    uncollected = Env(collects={"short"})
    await uncollected.flush()
    absent = (await uncollected.summary(reader("alpha")))["document_indexing"]
    assert absent["status"] == "unavailable" and absent["reason"] == "not_collected"
    assert absent["total"] is None and all(v is None for v in absent["values"])
    source(env.clock())
    await env.flush()
    env.clock.advance(days=31)
    complete = (await env.summary(reader("alpha"), window="30d"))["document_indexing"]
    assert complete["status"] == "ok" and complete["total"] == 0
    assert complete["values"] == [0] * 30
    assert complete["coverage"]["complete"]


async def test_document_indexing_real_idle_inventory_without_graph_and_recovery(monkeypatch):
    env = Env()
    worker = env.writer.long_activity
    worker.restored = True
    await env.registry.for_write("alpha")
    async def no_graph(space, archive=False):
        # Resolution really occurs after inventory; equal timestamps hide R2-F1.
        env.clock.advance(milliseconds=5)
        return None
    monkeypatch.setattr(worker, "_resolve", no_graph)
    # Legacy Graph flags alone are not historical inventory proof.
    assert env.writer.emit(rec.snapshot, space="alpha", as_of=env.clock(),
        sample="long_archive_source", gauges={"long_archive_source_available": True,
                                               "long_archive_source_limited": False})
    await env.flush()
    legacy = (await env.summary(reader("alpha")))["document_indexing"]
    assert all(v is None for v in legacy["values"])
    await worker.cycle()
    emitted = list(env.writer._buffer)
    inventory = next(r for r in emitted if r.get("sample") == "long_archive_backlog" and r.get("space") == "alpha")
    graph = next(r for r in emitted if r.get("sample") == "long_archive_source" and r.get("space") == "alpha"
                 and r.get("long_archive_source_available") is False)
    assert inventory.get("archive_inventory_available") is True
    assert graph["as_of"] > inventory["as_of"]
    await env.flush()
    await env.index.pack()
    env.clock.advance(hours=2)
    good = (await env.summary(reader("alpha")))["document_indexing"]
    assert good["values"][-2:] == [0, 0]
    # A local storage outage must invalidate the independent proof.
    env.storage.fail_all = True
    await worker.cycle()
    env.storage.fail_all = False
    await env.flush()
    env.clock.advance(hours=1)
    failed = (await env.summary(reader("alpha")))["document_indexing"]
    assert failed["values"][-1] is None
    assert not failed["coverage"]["buckets"][-1]["complete"]
    await worker.cycle()
    await env.flush()
    env.clock.advance(hours=2)
    recovered = (await env.summary(reader("alpha")))["document_indexing"]
    assert recovered["values"][-2:] == [0, 0]
    import asyncio
    from live_mem.core.analytics.long_activity import LongActivity
    # Same lifecycle pattern as the existing previous-writer restart oracle.
    for restart in ("observer", "writer", "late_root", "late_pending"):
        env.clock.advance(seconds=60)
        if restart != "observer":
            env.writer, env.registry = make_writer(env.storage, env.clock, collects=ALL)
            env.index = AnalyticsIndex()
            env.writer.index = env.index
            env.surface = ReadSurface(env.writer, env.index,
                catalog_inventory(env.storage, clock=env.clock), clock=env.clock)
        else:
            env.writer.long_activity = LongActivity(env.writer)
        worker = env.writer.long_activity
        worker.restored = True
        monkeypatch.setattr(worker, "_resolve", no_graph)
        original_list = env.storage.list_objects
        original_prefixes = env.storage.list_prefixes
        failed_bucket = None
        async def restarting_stall(prefix, **kw):
            if prefix.startswith("alpha/_mid_archive_pending/"):
                if restart == "writer" and not env.index.ready:
                    await env.index.warm(env.storage, env.registry.cache, env.clock)
                await asyncio.sleep(60)
            return await original_list(prefix, **kw)
        monkeypatch.setattr(env.storage, "list_objects", restarting_stall)
        if restart == "late_root":
            async def root_error(*args, **kw):
                raise OSError("inventory unavailable")
            monkeypatch.setattr(env.storage, "list_prefixes", root_error)
        from live_mem.core.analytics import long_activity as observer
        monkeypatch.setattr(observer, "CYCLE_SECONDS", .1)
        for _ in range(2):
            env.clock.advance(hours=1)
            await worker.cycle()
            if restart.startswith("late_") and not env.index.ready:
                monkeypatch.setattr(env.storage, "list_prefixes", original_prefixes)
                await env.index.warm(env.storage, env.registry.cache, env.clock)
                await env.flush()
                for _ in range(3):
                    env.clock.advance(seconds=60)
                    await worker.cycle()  # real poll cadence, still before hourly snapshot
                    await env.writer._form()
                    await env.writer._send(env.clock(), ignore_backoff=True)
                late = await env.summary(reader("alpha"))
                failed_bucket = late["window"]["buckets"][-1]
                assert late["document_indexing"]["values"][-1] is None, "ready-after-failure"
            else:
                await env.flush()
            first = (await env.summary(reader("alpha")))["document_indexing"]
            assert first["values"][-1] is None, "warming-cycle-failure-must-be-unknown"
        env.clock.advance(hours=2)
        restarted = (await env.summary(reader("alpha")))["document_indexing"]
        assert restarted["values"][-2:] == [None, None], "restart-inventory-timeout"
        assert not any(b["complete"] for b in restarted["coverage"]["buckets"][-2:])
        monkeypatch.setattr(env.storage, "list_objects", original_list)
        for _ in range(4):  # #3752: the interrupted rotation finishes over one-minute cycles ...
            env.clock.advance(seconds=61)
            await worker.cycle()
        env.clock.advance(hours=1)
        await worker.cycle()  # ... and the next hourly rotation observes the space that was left out
        await env.flush()
        env.clock.advance(hours=2)
        recovered = await env.summary(reader("alpha"))
        assert recovered["document_indexing"]["values"][-2:] == [0, 0]
        if failed_bucket is not None:
            i = recovered["window"]["buckets"].index(failed_bucket)
            assert recovered["document_indexing"]["values"][i] is None
            assert not recovered["document_indexing"]["coverage"]["buckets"][i]["complete"]
    # Over-cap source samples can evict an idle positive from the dedup cache.
    from unittest.mock import AsyncMock
    from live_mem.core.analytics import long_activity as observer
    monkeypatch.setattr(observer, "MAX_SPACES", 2)
    monkeypatch.setattr(observer, "MAX_SAMPLES", 12)  # the dedup cache cap this test evicts from (#3752)
    names = ["alpha", "beta"] + [f"over{i}" for i in range(4)]
    for name in names:
        if name not in ("alpha", "beta"):
            make_space(env.storage, name)
    monkeypatch.setattr(env.storage, "list_prefixes", AsyncMock(return_value=[s + "/" for s in names]))
    await worker.cycle()
    await env.flush()
    original_list = env.storage.list_objects
    async def stalled_pending(prefix, **kw):
        if prefix.startswith("alpha/_mid_archive_pending/"):
            await asyncio.sleep(60)
        return await original_list(prefix, **kw)
    monkeypatch.setattr(env.storage, "list_objects", stalled_pending)
    monkeypatch.setattr(observer, "CYCLE_SECONDS", .01)
    for _ in range(4):  # #3752: the rotation (2 spaces a cycle) reaches alpha again on the fourth pass
        env.clock.advance(hours=1)
        await worker.cycle()  # over-cap loop evicts alpha, then pending LIST times out
        await env.flush()
    env.clock.advance(hours=2)
    evicted = (await env.summary(reader("alpha")))["document_indexing"]
    assert evicted["values"][-2:] == [None, None], "evicted-inventory-timeout"
    assert not any(b["complete"] for b in evicted["coverage"]["buckets"][-2:])


# ── permissions ───────────────────────────────────────────────────────
def agent_uuid(i):
    from uuid import UUID
    return str(UUID(int=i + 1))


@pytest.mark.parametrize("window", ["24h", "7d", "30d"])
async def test_home_identity_ranking_categories_and_replay_reconcile(window, monkeypatch):
    env = Env()
    categories = sorted(rec.CATEGORIES)
    for i, category in enumerate(categories):
        # Two identities deliberately share a display label. A rename of id 0
        # remains one contributor, while equal counts sort by stable UUID.
        env.note("alpha", f"a-{i}", minutes=1, category=category,
                 agent="same-name", agent_id=agent_uuid(i))
    env.note("beta", "renamed", minutes=1, agent="renamed", agent_id=agent_uuid(0))
    env.note("alpha", "a-0", minutes=1, category=categories[0],
             agent="same-name", agent_id=agent_uuid(0))  # duplicate admission
    await env.flush()
    await env.index.pack()  # stable counts must survive compressed folds
    build = aggregate.home.build
    checked = []

    def compare_coverage(total, req, cov, unverified):
        result = build(total, req, cov, unverified)
        for i, bucket in enumerate(result.get("coverage", {}).get("buckets", [])):
            start = req.start + i * req.step
            exact = cov.get("short", start, min(start + req.step, req.end))
            assert bucket["ratio"] == exact.ratio
        checked.append(True)
        return result

    monkeypatch.setattr(aggregate.home, "build", compare_coverage)
    s = await env.summary(window=window, outcomes="failed", rank_by="operations")
    h = s["home_activity"]
    assert h["totals"] == {"notes_received": 8, "contributing_agents": 7, "active_spaces": 2}
    assert sum(n or 0 for n in h["histogram"]) == 8
    assert sum(sum(n or 0 for n in row) for row in h["heatmap"]["cells"]) == 8
    assert sum(c["notes"] for c in h["categories"]) == 8
    assert all(c["notes"] >= 1 and c["label"] for c in h["categories"])
    assert h["unknown_category_notes"] == 0
    ranking = h["agents"]
    assert ranking["available"] and ranking["unknown_notes"] == 0
    assert [r["agent_id"] for r in ranking["rows"]] == [agent_uuid(i) for i in range(5)]
    assert ranking["rows"][0] == {"agent_id": agent_uuid(0), "display_name": "renamed", "notes": 2}
    assert ranking["others"] == {"agents": 2, "notes": 2}
    assert sum(r["notes"] for r in ranking["rows"]) + ranking["others"]["notes"] == 8
    assert len(h["histogram"]) == (24 if window == "24h" else int(window[:-1]))
    assert len(h["coverage"]["buckets"]) == len(h["histogram"])
    assert h["coverage"]["buckets"][-1]["partial_window"]
    assert checked
    filtered = await env.summary(window=window, families="consolidation")
    assert filtered["home_activity"]["reason"] == "filtered_out"
    # A newly observed late event belongs to its business hour. Re-observing
    # that admission after another flush cannot inflate any chart dimension.
    for _ in range(2):
        env.note("alpha", "late", minutes=-30, agent="renamed", agent_id=agent_uuid(0))
        await env.flush()
    late = (await env.summary(window=window))["home_activity"]
    assert late["totals"]["notes_received"] == 9
    assert late["agents"]["rows"][0]["notes"] == 3
    assert sum(n or 0 for n in late["histogram"]) == 9
    assert sum(c["notes"] for c in late["categories"]) == 9
    assert sum(sum(n or 0 for n in row) for row in late["heatmap"]["cells"]) == 9
    # #3382: current names read for this caller replace the stored labels over hourly folds too; counts and
    # order do not move. An agent the store does not name, an empty name or a key that is not a UUID leave
    # the stored label.
    from live_mem.core import consolidation_identity
    answer = [{agent_uuid(0): "claude-alex", agent_uuid(4): "zeta", agent_uuid(2): "", "not-a-uuid": "x"}]

    async def current_names(info):
        return answer[0]

    monkeypatch.setattr(consolidation_identity, "current_agent_names", current_names)
    current = (await env.summary(window=window))["home_activity"]
    assert [(r["agent_id"], r["display_name"]) for r in current["agents"]["rows"]] == [
        (agent_uuid(0), "claude-alex"), *((agent_uuid(i), "same-name") for i in range(1, 4)),
        (agent_uuid(4), "zeta")]
    strip = lambda rows: [{k: v for k, v in r.items() if k != "display_name"} for r in rows]
    assert strip(current["agents"]["rows"]) == strip(late["agents"]["rows"])
    assert current["agents"]["others"] == late["agents"]["others"]
    assert current["totals"] == late["totals"] and current["coverage"] == late["coverage"]
    answer[0] = None
    assert (await env.summary(window=window))["home_activity"]["agents"] == late["agents"]


@pytest.mark.parametrize("identities", [256, 257])
async def test_home_stable_agent_boundary_overflow_and_filtered_scope(identities):
    env = Env()
    for i in range(identities):
        env.note("beta", f"b-{i}", minutes=1, agent=agent_uuid(0), agent_id=agent_uuid(i))
    env.note("alpha", "allowed", minutes=1, agent="allowed", agent_id=agent_uuid(999))
    # Overflow strictly after as_of cannot contaminate the prefix ranking.
    env.note("alpha", "future", minutes=7, agent="future", agent_id=agent_uuid(1000))
    await env.flush()
    await env.index.pack()
    h = (await env.summary())["home_activity"]
    if identities == 256:
        assert h["agents"]["available"]
        assert h["totals"]["contributing_agents"] == 257  # cap is per space/hour
        assert h["agents"]["others"] == {"agents": 252, "notes": 252}
    else:
        assert h["agents"]["reason"] == "agent_overflow"
        assert h["agents"]["rows"] is None and h["agents"]["others"] is None
        assert h["totals"]["contributing_agents"] is None
        assert h["coverage"]["agent_counts_complete"] is False
    allowed = (await env.summary(reader("alpha")))["home_activity"]
    assert allowed["totals"] == {"notes_received": 1, "contributing_agents": 1, "active_spaces": 1}
    assert allowed["agents"]["rows"] == [{"agent_id": agent_uuid(999), "display_name": "allowed", "notes": 1}]
    assert allowed["agents"]["others"] == {"agents": 0, "notes": 0}
    # Exercise completed-hour fold too, not just the edge-hour prefix.
    env.clock.advance(hours=1)
    full = (await env.summary(space_ids="beta"))["home_activity"]
    assert full["agents"]["available"] == (identities == 256)
    assert full["totals"]["notes_received"] == identities
    # A packed mixed-label hour can later receive native client_name UUIDs for
    # those same identities. This adds notes, never a second identity counter.
    for i in range(identities):
        env.note("beta", f"native-{i}", minutes=1, agent=agent_uuid(i), agent_id=agent_uuid(i))
    await env.flush()
    await env.index.pack()
    mixed = (await env.summary(space_ids="beta"))["home_activity"]
    assert mixed["agents"]["available"] == (identities == 256)
    assert mixed["totals"]["notes_received"] == 2 * identities
    if identities == 256:
        assert mixed["totals"]["contributing_agents"] == 256
        assert sum(row["notes"] for row in mixed["agents"]["rows"]) + mixed["agents"]["others"]["notes"] == 512


async def test_home_heatmap_remainder_and_unknown_vs_observed_zero():
    env = Env()
    for i in range(27):
        space = f"space-{i:02}"
        make_space(env.storage, space)
        env.note(space, "note", minutes=1)
    await env.flush()
    h = (await env.summary())["home_activity"]
    assert h["totals"]["notes_received"] == h["totals"]["active_spaces"] == 27
    assert h["heatmap"]["spaces"] == [f"space-{i:02}" for i in range(25)]
    assert h["heatmap"]["others"]["spaces"] == h["heatmap"]["omitted"] == 2
    assert sum(n or 0 for n in h["heatmap"]["others"]["counts"]) == 2
    assert h["histogram"][0] is None  # collection had not started
    assert h["coverage"]["complete"] is False
    assert h["agents"]["unknown_notes"] == 27
    env.clock.advance(hours=2)
    zero = (await env.summary(space_ids="gamma"))["home_activity"]
    assert zero["totals"]["notes_received"] is None
    assert zero["totals"]["notes_received_reason"] == "incomplete_history"
    assert zero["histogram"][-2:] == [0, 0]  # observed, empty hours
    env.clock.advance(hours=24)
    complete = (await env.summary(space_ids="gamma"))["home_activity"]
    assert complete["coverage"]["complete"]
    assert complete["totals"] == {"notes_received": 0, "contributing_agents": 0, "active_spaces": 0}
    env.writer._drop("alpha", env.clock())
    await env.flush()
    lost = (await env.summary(space_ids="alpha"))["home_activity"]
    assert lost["coverage"]["dropped_records"] == 1
    assert not lost["coverage"]["complete"]
    # The loss has no reliable admission timestamp, so no other hour may
    # silently claim complete collection either (R1-4).
    assert not any(bucket["complete"] for bucket in lost["coverage"]["buckets"])
    other = (await env.summary(reader("gamma")))["home_activity"]
    assert other["coverage"]["dropped_records"] == 0
    assert other["coverage"]["complete"]


@pytest.mark.parametrize("section", ["home_activity", "document_indexing", "consolidation_activity"])
async def test_home_section_failure_keeps_other_sections(monkeypatch, section):
    env = await populated()

    def failed(*args, **kwargs):
        raise ValueError("private internal detail")

    if section == "home_activity":
        monkeypatch.setattr(aggregate.home, "build", failed)
    elif section == "document_indexing":
        monkeypatch.setattr(aggregate, "document_indexing_section", failed)
    else:
        monkeypatch.setattr(aggregate, "consolidation_activity_section", failed)
    s = await env.summary()
    assert s["status"] == "partial" and s[section] is None
    assert s["errors"] == [{"section": section, "code": "section_failed"}]
    assert s["kpis"]["notes_received"]["value"] == 4
    assert "private internal detail" not in json.dumps(s)


@pytest.mark.parametrize("surface", ["summary", "operations"])
@pytest.mark.parametrize("change", ["permissions", "lifecycle", "v2-invalidated", "v2-rescoped"])
async def test_summary_withholds_inflight_scope_change_and_does_not_cache(monkeypatch, change, surface):
    env = await populated()
    token = reader("alpha", "beta")
    from live_mem.auth import context
    monkeypatch.setattr(context, "_fresh_token_store", {})
    monkeypatch.setattr(context, "_invalidated_token_hashes", set())
    if change.startswith("v2-"):
        token["token_hash"] = "h" * 64
        context.update_fresh_token(dict(token))
    original = getattr(aggregate, surface)

    def revoked(*args, **kwargs):
        body = original(*args, **kwargs)
        if change == "permissions":
            token["allowed_resources"] = ["alpha"]
        elif change == "v2-invalidated":
            context.invalidate_token_in_store(token["token_hash"])
        elif change == "v2-rescoped":
            context.update_fresh_token({**token, "allowed_resources": ["alpha"]})
        else:
            env.surface.invalidate()
        return body

    monkeypatch.setattr(aggregate, surface, revoked)
    result = await getattr(env.surface, surface)(token)
    assert result["status"] == "unavailable" and result["reason"] == "scope_changed"
    assert "home_activity" not in result and "rows" not in result and not env.surface._cache
    assert "document_indexing" not in result
    assert "consolidation_activity" not in result


@pytest.mark.parametrize("change", ["permissions", "lifecycle"])
@pytest.mark.parametrize("stage", ["prepare", "aggregate"])
@pytest.mark.parametrize("tool", ["summary", "operations"])
async def test_inflight_scope_change_during_any_await_is_withheld(monkeypatch, change, stage, tool):
    # OP5 (#1491): the summary/aggregate case above stays; this covers the
    # awaited index preparation and the operations page (R1-F1).
    if (tool, stage) == ("summary", "aggregate"):
        pytest.skip("covered by test_summary_withholds_inflight_scope_change_and_does_not_cache")
    env = await populated()
    token = reader("alpha", "beta")

    def change_scope():
        if change == "permissions":
            token["allowed_resources"] = ["alpha"]
        else:
            env.surface.invalidate()

    if stage == "prepare":
        prepare = env.index.prepare

        async def revoked(*args, **kwargs):
            handle = await prepare(*args, **kwargs)
            change_scope()
            return handle
        monkeypatch.setattr(env.index, "prepare", revoked)
    else:
        original = aggregate.operations

        def revoked(*args, **kwargs):
            body = original(*args, **kwargs)
            change_scope()
            return body
        monkeypatch.setattr(aggregate, "operations", revoked)
    result = await getattr(env.surface, tool)(token)
    assert result == {"status": "unavailable", "reason": "scope_changed", "as_of": result["as_of"]}
    assert not env.surface._cache


async def test_scoped_caller_never_receives_other_spaces_or_instance_figures(scoped_caller):
    env = await populated()
    assert env.writer.emit(rec.snapshot, as_of=env.at(minutes=-5), destination="outside-scope",
                           gauges={"documents": 5, "entities": 50, "relations": 20})
    await env.flush()
    s = await env.summary(scoped_caller, space_ids="alpha,beta,ghost")
    assert s["scope"] == {"spaces_count": 1, "denied_spaces": ["beta", "ghost"]}
    assert "service" not in s and s["restricted_sections"] == ["service", "long.destinations"]
    assert "destinations" not in s["long"]
    assert [r["space_id"] for r in s["ranking"]["rows"]] == ["alpha"]
    assert s["kpis"]["notes_received"]["value"] == 3
    assert sum(b["notes_processed"] or 0 for b in s["consolidation_activity"]["buckets"]) == 5
    assert s["home_activity"]["totals"]["notes_received"] == 3
    assert s["home_activity"]["heatmap"]["spaces"] == ["alpha"]
    # Filtering precedes aggregation: beta's copy of the shared job is gone.
    assert s["long"]["documents"]["shared_job_operations"] == 0
    assert s["document_indexing"]["total"] == 1
    assert s["document_indexing"]["provenance"]["direct_events"] == 1
    assert all(g["cause"] == "collection_gap" for g in s["coverage"]["gaps"])
    # Without requested ids, the scope is the allowlist itself.
    default = await env.summary(scoped_caller)
    assert default["scope"] == {"spaces_count": 1, "denied_spaces": []}
    assert default["kpis"]["notes_received"]["value"] == 3

    page = await env.surface.operations(scoped_caller, space_ids="alpha,beta,ghost", limit=100)
    assert page["scope"] == {"spaces_count": 1, "denied_spaces": ["beta", "ghost"]}
    assert {row["space_id"] for row in page["rows"]} == {"alpha"}
    assert {g["cause"] for g in page["coverage"]["gaps"]} == {"collection_gap"}


async def test_unauthorized_and_nonexistent_ids_are_indistinguishable():
    env = await populated()
    one = await env.summary(reader("alpha"), space_ids="beta")
    two = await env.summary(reader("alpha"), space_ids="ghost")
    assert one["scope"]["denied_spaces"] == ["beta"] and two["scope"]["denied_spaces"] == ["ghost"]
    strip = lambda r: {k: v for k, v in r.items() if k not in ("filters", "scope", "as_of")}
    assert strip(one) == strip(two)


async def test_admin_primed_cache_is_never_returned_to_a_scoped_caller(scoped_caller):
    env = await populated()
    admin = await env.summary(ADMIN, space_ids="alpha")
    scoped = await env.summary(scoped_caller, space_ids="alpha")
    assert "service" in admin and "service" not in scoped
    assert scoped["restricted_sections"] == ["service", "long.destinations"]
    assert scoped["consolidation_activity"] == admin["consolidation_activity"]


async def test_revocation_applies_at_the_next_read_within_the_cache_lifetime():
    env = await populated()
    before = await env.summary(reader("alpha", "beta"))
    after = await env.summary(reader("alpha"))
    assert before["scope"]["spaces_count"] == 2 and after["scope"]["spaces_count"] == 1
    assert [r["space_id"] for r in after["ranking"]["rows"]] == ["alpha"]
    assert after["home_activity"]["totals"]["notes_received"] == 3
    assert after["home_activity"]["heatmap"]["spaces"] == ["alpha"]


async def test_tokens_without_read_are_refused(monkeypatch):
    env = await populated()
    result = await env.surface.summary({"type": "auth17", "permissions": [], "allowed_resources": []})
    assert result["code"] == "permission_denied"


async def test_delete_hides_history_at_once_and_recreate_starts_empty(monkeypatch):
    env = await populated()
    monkeypatch.setattr(analytics, "_writer", env.writer)
    monkeypatch.setattr(analytics, "_read", env.surface)
    assert (await env.summary())["kpis"]["notes_received"]["value"] == 4
    analytics.close_generation("beta")  # space_delete hook, before any deletion
    hidden = await env.summary()
    assert [r["space_id"] for r in hidden["ranking"]["rows"]] == ["alpha"]
    del env.storage.objects["beta/_meta.json"]
    analytics.space_changed("beta")  # deletion settled
    assert (await env.summary())["scope"]["spaces_count"] == 2
    make_space(env.storage, "beta", created_at="2026-10-12T09:00:00+00:00")
    analytics.space_changed("beta")
    recreated = await env.summary(space_ids="beta")
    assert recreated["scope"]["spaces_count"] == 1
    assert recreated["kpis"]["notes_received"]["value"] == 0 and recreated["ranking"]["rows"] == []
    assert recreated["home_activity"]["totals"]["notes_received"] is None
    assert recreated["home_activity"]["heatmap"]["spaces"] == []
    assert recreated["document_indexing"]["total"] is None
    assert recreated["document_indexing"]["provenance"]["direct_events"] == 0


async def test_unreadable_generation_hides_history_and_is_reported():
    env = await populated()
    env.storage.fail_get.add(generation_key("beta"))
    env.registry.cache._evict(generation_key("beta"))
    s = await env.summary()
    assert s["status"] == "partial" and s["coverage"]["history_unverified"] == ["beta"]
    assert s["home_activity"]["coverage"]["complete"] is False
    only_unverified = await env.summary(space_ids="beta")
    assert only_unverified["home_activity"]["reason"] == "history_unverified"
    assert only_unverified["document_indexing"]["reason"] == "history_unverified"
    assert only_unverified["document_indexing"]["total"] is None
    assert all(v is None for v in only_unverified["home_activity"]["totals"].values())
    assert [r["space_id"] for r in s["ranking"]["rows"]] == ["alpha"]


async def test_agent_history_of_one_space_counts_each_agent_and_its_last_note():
    """#2159: space_info's roster history, one verified generation, buffered records included."""
    env = Env()
    env.note("alpha", "a1", minutes=-30, agent="old-name", agent_id=agent_uuid(1))
    env.note("alpha", "a2", minutes=-10, agent="new-name", agent_id=agent_uuid(1))
    env.note("alpha", "a3", minutes=-3 * 24 * 60, agent="sleeper", agent_id=agent_uuid(2))
    env.note("alpha", "a4", minutes=-5, agent="legacy-label")
    env.note("beta", "b1", minutes=-5, agent="other-space", agent_id=agent_uuid(3))
    await env.flush()
    await env.index.pack()  # counts survive compressed partitions
    env.note("alpha", "a5", minutes=4, agent="legacy-label")  # still in the writer buffer
    at = lambda **delta: env.at(**delta).timestamp()
    expected = {
        ("agent", agent_uuid(1)): (2, at(minutes=-10), "new-name"),
        ("agent", agent_uuid(2)): (1, at(minutes=-3 * 24 * 60), "sleeper"),
        ("label", "legacy-label"): (2, at(minutes=4), "legacy-label"),
    }
    history = await env.surface.agent_history("alpha")
    assert history["agents"] == expected and history["complete"] is True
    # Counted from the start of SHORT collection, here later than the retained window.
    assert rec.iso(env.surface._retained_from(env.clock())) < history["from"] <= rec.iso(env.clock())
    env.note("alpha", "a6", minutes=4, agent="late")
    assert (await env.surface.agent_history("alpha"))["agents"] == expected  # cached 15 s
    env.surface.invalidate()  # a space lifecycle change forgets it at once
    assert (await env.surface.agent_history("alpha"))["agents"][("label", "late")][0] == 1
    assert await env.surface.agent_history("missing") is None
    env.index.ready = False
    assert await env.surface.agent_history("alpha") is None  # warming: unknown, never empty


async def test_agent_history_decodes_packed_history_off_the_event_loop(monkeypatch):
    """#2159 R1-F1, R2-F1: the loop takes references; every packed block, the edge hours'
    included, is decoded in a worker."""
    import threading
    from live_mem.core.analytics import index as index_module
    env = Env()
    for day in range(1, 4):
        env.note("alpha", f"old-{day}", minutes=-day * 24 * 60, agent="legacy-label")
        env.note("alpha", f"id-{day}", minutes=-day * 24 * 60, agent="named", agent_id=agent_uuid(1))
    # The current and the previous hour, packed into the same block as the older days.
    env.note("alpha", "now", minutes=2, agent="legacy-label")
    env.note("alpha", "previous", minutes=-40, agent="named", agent_id=agent_uuid(1))
    await env.flush()
    await env.index.pack()
    assert all(not part.tail for part in env.index._entries.values())  # every hour is in a packed block
    loop_thread = threading.get_ident()
    decoded = []
    original = index_module._unpack_block

    def spy(kind, blob):
        decoded.append((kind, threading.get_ident() == loop_thread))
        return original(kind, blob)
    monkeypatch.setattr(index_module, "_unpack_block", spy)
    history = await env.surface.agent_history("alpha")
    assert history["complete"] is True
    assert history["agents"][("label", "legacy-label")] == (4, env.at(minutes=2).timestamp(), "legacy-label")
    assert history["agents"][("agent", agent_uuid(1))] == (4, env.at(minutes=-40).timestamp(), "named")
    assert decoded and not any(on_loop for _kind, on_loop in decoded), decoded


async def test_agent_history_is_unknown_without_short_and_incomplete_after_a_loss():
    """#2159 R1-F3: history that cannot be established never stands for totals."""
    uncollected = Env(collects={"service"})
    uncollected.note("alpha", "a1", minutes=-5, agent="x")
    await uncollected.flush()
    assert await uncollected.surface.agent_history("alpha") is None
    env = Env()
    env.note("alpha", "a1", minutes=-5, agent="x")
    await env.flush()
    assert (await env.surface.agent_history("alpha"))["complete"] is True
    env.writer._drop("alpha", env.clock())
    await env.flush()
    env.clock.advance(minutes=15)  # the segment that carries the loss is sealed
    await env.flush()
    env.surface.invalidate()
    lost = await env.surface.agent_history("alpha")
    assert lost["complete"] is False and lost["agents"][("label", "x")][0] == 1


# ── states, coverage and overlay ──────────────────────────────────────
async def test_warming_disabled_and_invalid_arguments():
    env = Env()
    env.index.ready = False
    assert (await env.surface.summary(ADMIN))["reason"] == "index_warming"
    off = ReadSurface(None, None, catalog_inventory(env.storage), enabled=False)
    assert (await off.summary(ADMIN))["status"] == "disabled"
    env.index.ready = True
    for kwargs in ({"window": "1y"}, {"families": "short,bogus"}, {"space_ids": "../x"},
                   {"space_ids": ",".join(f"s{i}" for i in range(101))}, {"rank_by": "x"},
                   {"compare": "true"}):
        assert (await env.surface.summary(ADMIN, **kwargs))["code"] == "invalid_argument", kwargs
    for kwargs in ({"limit": 0}, {"from_": "2026-10-12T00:00:00+00:00"},
                   {"from_": "2026-10-01T00:00:00+00:00", "to": "2026-11-12T00:00:00+00:00"},
                   {"min_duration_s": 5, "max_duration_s": 1}, {"origin": "cron"}):
        assert (await env.surface.operations(ADMIN, **kwargs))["code"] == "invalid_argument", kwargs


async def test_buffered_record_with_a_known_generation_is_served_and_pending():
    env = await populated()
    env.note("alpha", "late-buffered", minutes=0)
    s = await env.summary(reader("alpha"))
    assert s["kpis"]["notes_received"]["value"] == 4
    assert s["coverage"]["pending_records"] == 1
    assert s["home_activity"]["totals"]["notes_received"] == 4
    assert s["home_activity"]["coverage"]["pending_records"] == 1


async def test_comparison_needs_coverage_of_both_windows():
    env = await populated()
    tile = (await env.summary())["kpis"]["notes_received"]
    assert tile["previous"] is None and tile["previous_reason"] == "collection_too_recent"
    no = (await env.summary(compare=False))["kpis"]["notes_received"]
    assert no["previous_reason"] == "compare_disabled"


async def test_previous_writer_active_operation_becomes_unknown_after_restart():
    env = Env()
    env.op("alpha", "c9", "running")
    env.op("alpha", "doc", "running", family="long_document")
    await env.flush()
    env.clock.advance(seconds=60)
    restarted, _ = make_writer(env.storage, env.clock, collects=ALL)
    index = AnalyticsIndex()
    await index.warm(env.storage, restarted.registry.cache, env.clock)
    restarted.index = index
    surface = ReadSurface(restarted, index, catalog_inventory(env.storage, clock=env.clock), clock=env.clock)
    page = await surface.operations(ADMIN)
    states = {r["op_id"]: (r["state"], r["reason"]) for r in page["rows"]}
    assert states == {"c9": ("unknown", "process_restarted"), "doc": ("running", None)}


async def test_warm_up_twice_counts_every_record_once():
    env = await populated()
    index = AnalyticsIndex()
    await index.warm(env.storage, env.registry.cache, env.clock)
    await index.warm(env.storage, env.registry.cache, env.clock)
    index.ingest_formed([], [])
    surface = ReadSurface(env.writer, index, catalog_inventory(env.storage, clock=env.clock), clock=env.clock)
    s = await surface.summary(ADMIN, window="24h")
    assert s["kpis"]["notes_received"]["value"] == 4
    assert s["kpis"]["consolidations_executed"]["value"] == 3
    assert s["home_activity"]["totals"]["notes_received"] == 4
    assert s["home_activity"]["agents"]["unknown_notes"] == 4


@pytest.mark.filterwarnings("ignore::pytest.PytestWarning")
def test_revision_recorded_after_as_of_falls_back_to_the_previous_one():
    base = dict(space="alpha", gen="a" * 32, family="consolidation", op="c1",
                writer="b" * 32, kind="operation")
    first = OpRow({**base, "rev": 1, "state": "running", "recorded_at": rec.iso(T0)})
    second = OpRow({**base, "rev": 2, "state": "succeeded",
                    "recorded_at": rec.iso(T0 + timedelta(minutes=5))})
    part = {}
    from live_mem.core.analytics.index import merge_operation

    merge_operation(part, second)
    merge_operation(part, first)  # out of order: becomes the previous revision
    row = part[("consolidation", "c1")]
    assert effective(row, (T0 + timedelta(minutes=6)).timestamp()).state == "succeeded"
    assert effective(row, (T0 + timedelta(minutes=1)).timestamp()).state == "running"
    # Recorded in the same millisecond as the read: not yet visible.
    assert effective(row, (T0 + timedelta(minutes=5)).timestamp()).state == "running"
    assert effective(row, (T0 - timedelta(minutes=1)).timestamp()) is None


# ── operations pagination ─────────────────────────────────────────────
async def pages(env, token=ADMIN, **kw):
    rows, cursor, seen = [], "", 0
    while True:
        page = await env.surface.operations(token, cursor=cursor, **kw)
        assert page["status"] == "ok", page
        rows.extend(page["rows"])
        cursor = page["next_cursor"]
        seen += 1
        if cursor is None:
            return rows, seen


async def test_pages_never_skip_or_repeat_equal_times_and_shared_job_ids():
    env = Env()
    for space in ("alpha", "beta"):
        for op in ("job-1", "job-2", "job-3"):
            env.op(space, op, "succeeded", family="long_document", minutes=-10)
    await env.flush()
    rows, seen = await pages(env, limit=2)
    keys = [(r["space_id"], r["op_id"]) for r in rows]
    assert seen == 3 and len(keys) == 6 and len(set(keys)) == 6
    assert keys == sorted(keys)  # equal times: identity order


async def test_a_revision_between_pages_cannot_move_a_row_across_the_cursor():
    env = Env()
    env.op("alpha", "old", "succeeded", minutes=-50)
    env.op("alpha", "mid", "running", minutes=-40)
    env.op("alpha", "new", "succeeded", minutes=-30)
    await env.flush()
    # An active row sorts at its latest recorded time: newest first.
    first = await env.surface.operations(ADMIN, limit=1)
    assert [(r["op_id"], r["state"]) for r in first["rows"]] == [("mid", "running")]
    env.op("alpha", "mid", "succeeded", rev=2, minutes=-1)  # would now sort second
    await env.flush()
    second = await env.surface.operations(ADMIN, limit=1, cursor=first["next_cursor"])
    third = await env.surface.operations(ADMIN, limit=5, cursor=second["next_cursor"])
    assert [r["op_id"] for r in second["rows"] + third["rows"]] == ["new", "old"]
    assert third["next_cursor"] is None
    fresh = await env.surface.operations(ADMIN, limit=5)
    assert [(r["op_id"], r["state"]) for r in fresh["rows"]][:2] == [("mid", "succeeded"), ("new", "succeeded")]


async def test_cursor_is_refused_with_other_filters_audience_generation_or_forgery(monkeypatch, scoped_caller):
    env = Env()
    for op in ("a", "b", "c"):
        env.op("alpha", op, "succeeded")
    await env.flush()
    first = await env.surface.operations(ADMIN, space_ids="alpha", limit=1)
    cursor = first["next_cursor"]
    assert (await env.surface.operations(ADMIN, space_ids="alpha", limit=1, cursor=cursor))["status"] == "ok"
    assert (await env.surface.operations(ADMIN, space_ids="alpha", limit=2, cursor=cursor))["status"] == "ok"
    assert (await env.surface.operations(ADMIN, space_ids="alpha", origin="gc", cursor=cursor))["code"] == "cursor_invalid"
    assert (await env.surface.operations(scoped_caller, space_ids="alpha", limit=1, cursor=cursor))["code"] == "cursor_invalid"
    body, mac = cursor.split(".")
    forged = body[:-2] + ("AA" if body[-2:] != "AA" else "BB") + "." + mac
    assert (await env.surface.operations(ADMIN, space_ids="alpha", limit=1, cursor=forged))["code"] == "cursor_invalid"
    monkeypatch.setattr(analytics, "_writer", env.writer)
    monkeypatch.setattr(analytics, "_read", env.surface)
    analytics.close_generation("alpha")
    assert (await env.surface.operations(ADMIN, space_ids="alpha", limit=1, cursor=cursor))["code"] == "cursor_invalid"


async def test_page_stays_under_the_response_cap():
    env = Env()
    big = {f"m{i:02d}": 10**15 + i for i in range(30)}
    for i in range(100):
        env.op("alpha", f"op-{i:03d}-" + "x" * 100, "succeeded", minutes=-i - 1, measures=big)
    await env.flush()
    page = await env.surface.operations(ADMIN, limit=100)
    assert len(json.dumps(page).encode()) <= aggregate.MAX_RESPONSE_BYTES
    assert 0 < len(page["rows"]) < 100 and page["next_cursor"] is not None
    rows, _ = await pages(env, limit=100)
    assert len({r["op_id"] for r in rows}) == 100


async def test_operations_rows_are_filtered_by_authorization():
    env = await populated()
    rows, _ = await pages(env, reader("beta"))
    assert {r["space_id"] for r in rows} == {"beta"}


# ── operator per-space outcomes (#2194) ──────────────────────────────
async def test_space_outcomes_count_per_space_and_return_no_content(monkeypatch):
    """The operator read gets counts, finish times and closed codes, never content.

    Gap vs the hand-counted summary test: that one aggregates over the caller's
    authorized set; this one counts per space for an explicit operator list and
    proves that no SHORT, MID or LONG content, and no free label, is read or returned.
    """
    secret = "SENTINEL-CONTENT-2194"
    env = await populated()
    env.op("alpha", "c4", "failed", minutes=-20, error="batch_llm_failed", requested_by=secret + "-agent")
    env.op("alpha", "c5", "partial", minutes=-10, error="partial_consolidation")
    env.op("beta", "k2", "failed", family="compaction", minutes=-15, error="compaction_failed")
    env.op("beta", "dest-2:job-2", "failed", family="long_document", minutes=-5, error="ingest_failed",
           destination=secret + "-destination")
    env.note("alpha", "secret-note", agent=secret + "-label")
    await env.flush()
    # Content each tier would hold; nothing below may read or return it.
    env.storage.objects.update({
        "alpha/live/note.md": secret + " short note body",
        "alpha/bank/activeContext.md": secret + " mid bank file",
        "alpha/long/document.md": secret + " long document",
    })
    await env.surface._inventory.spaces()  # the catalog double reads metadata; production uses OP2
    reads = []
    get = env.storage.get

    async def spy(key):
        reads.append(key)
        return await get(key)

    monkeypatch.setattr(env.storage, "get", spy)
    result = await env.surface.space_outcomes(["alpha", "beta", "gamma", "unknown-space"], window="24h")
    assert result["status"] == "partial"  # "unknown-space" has no verified history
    assert all(key.startswith("_system/analytics/") for key in reads), reads
    assert secret not in json.dumps(result)
    alpha, beta = result["spaces"]["alpha"], result["spaces"]["beta"]
    # The writer started inside the 24 h window: counted history is a lower bound, never "complete".
    assert alpha["consolidation"] == {
        "succeeded": 1, "failed": 2, "partial": 1, "last_failure_at": rec.iso(env.at(minutes=-20)),
        "last_activity_at": rec.iso(env.at(minutes=-10)), "last_outcome": "partial",
        "last_failure_category": "batch_llm_failed", "complete": False}
    assert alpha["ingestion"]["succeeded"] == 1 and alpha["ingestion"]["failed"] == 0
    assert alpha["ingestion"]["last_failure_at"] is None
    assert beta["compaction"] == {
        "succeeded": 1, "failed": 1, "partial": 0, "last_failure_at": rec.iso(env.at(minutes=-15)),
        "last_activity_at": rec.iso(env.at(minutes=-15)), "last_outcome": "failed",
        "last_failure_category": "compaction_failed", "complete": False}
    assert beta["ingestion"]["failed"] == 1 and beta["ingestion"]["last_failure_category"] == "ingest_failed"
    # Collected with no operation is an observed zero; unknown history is null, never zero.
    assert result["spaces"]["gamma"]["consolidation"]["succeeded"] == 0
    assert all(group == {"succeeded": None, "failed": None, "partial": None, "last_failure_at": None,
                         "last_failure_category": None, "complete": False}
               for group in result["spaces"]["unknown-space"].values())
    assert set(result["spaces"]) == {"alpha", "beta", "gamma", "unknown-space"}

    # A stored error that is not a closed code is never returned as such.
    original = aggregate.resolve

    def with_free_text(view, req):
        record = dict(space="alpha", gen=req.partitions["alpha"], family="consolidation", op="c6", rev=2,
                      state="failed", recorded_at=rec.iso(env.at(minutes=-1)), writer="0" * 32,
                      finished_at=rec.iso(env.at(minutes=-1)), error="Traceback in alpha/bank/" + secret,
                      reason=secret, requested_by=secret, destination=secret)
        return original(view, req) + [OpRow(record)]

    monkeypatch.setattr(aggregate, "resolve", with_free_text)
    env.clock.advance(seconds=aggregate_cache_seconds())
    later = await env.surface.space_outcomes(["alpha"], window="24h")
    assert later["spaces"]["alpha"]["consolidation"]["last_failure_category"] == "unclassified"
    assert later["spaces"]["alpha"]["consolidation"]["failed"] == 3
    assert secret not in json.dumps(later)


async def test_space_outcomes_are_null_when_a_family_is_not_collected():
    env = await populated(collects={"short", "consolidation", "service"})
    result = await env.surface.space_outcomes(["alpha"], window="7d")
    alpha = result["spaces"]["alpha"]
    assert alpha["consolidation"]["succeeded"] == 1 and alpha["consolidation"]["failed"] == 1
    for group in ("compaction", "ingestion"):
        assert alpha[group]["succeeded"] is None and alpha[group]["failed"] is None
        assert alpha[group]["complete"] is False
    assert (await env.surface.space_outcomes(["alpha"], window="1h"))["code"] == "invalid_argument"
    assert (await env.surface.space_outcomes(["../alpha"]))["code"] == "invalid_argument"


async def test_space_outcomes_without_a_generation_are_zero_unless_jobs_cannot_be_bound(monkeypatch):
    from live_mem.core.analytics import durable_activity
    env = await populated()
    # "gamma" never produced a record, so it has no generation: observed zero.
    quiet = (await env.surface.space_outcomes(["gamma"], window="7d"))["spaces"]["gamma"]
    assert {group: cell["succeeded"] for group, cell in quiet.items()} == {
        "consolidation": 0, "compaction": 0, "ingestion": 0}
    # With the authority's job history, an unbound space's consolidation and
    # compaction jobs cannot be attributed: unknown, never zero (as in the summary).
    monkeypatch.setattr(durable_activity, "authority", lambda: object())

    async def no_jobs(store, generations, *, start, cutoff):
        return durable_activity.Projection([])

    monkeypatch.setattr(durable_activity, "read", no_jobs)
    env.clock.advance(seconds=aggregate_cache_seconds())
    result = await env.surface.space_outcomes(["alpha", "gamma"], window="7d")
    assert result["status"] == "partial"
    gamma = result["spaces"]["gamma"]
    assert gamma["consolidation"]["succeeded"] is None and gamma["compaction"]["failed"] is None
    assert gamma["ingestion"]["succeeded"] == 0
    assert result["spaces"]["alpha"]["consolidation"]["succeeded"] == 1


async def test_space_outcomes_with_an_unknown_outcome_are_never_complete():
    """#2229 R1-F1: an operation whose outcome is unknown may hide a failure.

    The writer covers the whole window, so counted history is complete until an
    operation of the group ends ``unknown`` (Graph lost the job, or the process
    restarted): that space's group then reports ``complete: false``.
    """
    env = Env()
    await env.flush()
    env.clock.advance(hours=25)  # the 24 h window is now entirely collected
    now = 25 * 60  # Env.op times are minutes from T0
    env.op("alpha", "c1", "succeeded", minutes=now - 30)
    env.op("beta", "c1", "succeeded", minutes=now - 30)
    await env.flush()
    covered = (await env.surface.space_outcomes(["alpha", "beta"], window="24h"))["spaces"]
    assert covered["alpha"]["ingestion"]["complete"] is True
    assert covered["alpha"]["consolidation"] == {
        "succeeded": 1, "failed": 0, "partial": 0, "last_failure_at": None,
        "last_activity_at": rec.iso(env.at(minutes=now - 30)), "last_outcome": "succeeded",
        "last_failure_category": None, "complete": True}
    # Graph lost the job: no finish time, and the outcome cannot be known.
    env.op("alpha", "dest-1:job-9", "unknown", family="long_document", minutes=now - 60, reason="graph_history_lost",
           times={"finished_at": None})
    # A consolidation still running when its process stopped, finished long before the window.
    env.op("beta", "c2", "unknown", minutes=now - 26 * 60, reason="process_restarted")
    await env.flush()
    env.clock.advance(seconds=aggregate_cache_seconds())
    later = (await env.surface.space_outcomes(["alpha", "beta"], window="24h"))["spaces"]
    assert later["alpha"]["ingestion"]["complete"] is False
    assert later["alpha"]["ingestion"]["succeeded"] == 0  # counts stay, only completeness changes
    assert later["alpha"]["consolidation"]["complete"] is True
    assert later["beta"]["consolidation"]["complete"] is True  # its unknown ended before the window
    assert later["beta"]["ingestion"]["complete"] is True


def aggregate_cache_seconds():
    from live_mem.core.analytics.read import CACHE_SECONDS
    return CACHE_SECONDS + 1


# ── tool registration ────────────────────────────────────────────────
async def test_tools_are_read_only_and_require_authentication(monkeypatch):
    from mcp.server.mcpserver import MCPServer

    from live_mem.auth.context import current_token_info
    from live_mem.tools import register_all_tools

    env = await populated()
    mcp = MCPServer("t")
    register_all_tools(mcp)
    tools = mcp._tool_manager._tools
    monkeypatch.setattr(analytics, "_read", env.surface)
    for name in ("space_activity_summary", "space_activity_operations"):
        assert tools[name].annotations.read_only_hint is True
        token = current_token_info.set(None)
        try:
            assert (await tools[name].fn())["message"] == "Authentication required"
        finally:
            current_token_info.reset(token)
    token = current_token_info.set(reader("alpha"))
    try:
        result = await tools["space_activity_summary"].fn(window="24h")
    finally:
        current_token_info.reset(token)
    assert result["scope"]["spaces_count"] == 1 and "service" not in result



async def test_backlog_uses_latest_snapshot_and_unavailable_groups_stay_missing():
    env = Env()
    gauges = dict(short_pending=3, short_bytes=300, oldest_pending_at=rec.iso(env.at(hours=-2)),
                  mid_files=4, mid_bytes=4000, short_available=True, mid_available=True,
                  archive_available=False, archive_pending=None)
    env.writer.emit(rec.snapshot, as_of=env.at(hours=-30), space="alpha",
                    gauges={**gauges, "mid_bytes": 1000})
    env.writer.emit(rec.snapshot, as_of=env.at(minutes=-5), space="alpha", gauges=gauges)
    env.writer.emit(rec.snapshot, as_of=env.at(minutes=-5), space="beta",
                    gauges={"short_available": False, "short_pending": None, "mid_available": True,
                            "mid_files": 1, "mid_bytes": 10})
    env.writer.emit(rec.snapshot, as_of=env.at(minutes=-5), destination="dest-1",
                    gauges={"documents": 2, "entities": 9, "relations": 4})
    env.writer.observe_http("/mcp", 200, 12.0)
    await env.flush()
    s = await env.summary()
    b = s["backlog"]
    assert b["short_pending"] == {"value": 3, "reporting": 1, "missing": 2}
    assert b["mid_bytes"]["value"] == 4010 and b["archive_pending"]["value"] is None
    alpha = next(r for r in b["sizes"] if r["space_id"] == "alpha")
    assert alpha["mid_bytes_change"] == 3000
    assert s["long"]["destinations"] == [
        {"destination": "dest-1", "as_of": rec.iso(env.at(minutes=-5)),
         "documents": 2, "entities": 9, "relations": 4}
    ]
    assert s["service"]["paths"]["/mcp"]["requests"] == 1
    assert s["service"]["paths"]["/mcp"]["latency_ms_p95_bucket"] == 25
    scoped = await env.summary(reader("alpha"))
    assert scoped["backlog"]["mid_bytes"]["value"] == 4000 and "destinations" not in scoped["long"]


async def test_comparison_counts_the_previous_window_exactly_to_its_end():
    from live_mem.core.analytics.store import SegmentInfo, segment_key

    env = Env()
    gen = await env.registry.for_write("alpha")
    past = "c" * 32
    start = datetime(2026, 10, 10, tzinfo=timezone.utc)
    bounds = [(start, start + timedelta(days=1)), (start + timedelta(days=1), start + timedelta(days=2)),
              (start + timedelta(days=2), T0)]
    segments = [SegmentInfo(segment_key(s.date(), past, i), past, i, s, e, {}) for i, (s, e) in enumerate(bounds)]

    def stored(record, at):
        record = rec.finalize(record, writer=past, gen=gen if "space" in record else None)
        record["recorded_at"] = rec.iso(at)
        return record

    records = [stored(rec.lifecycle(event="writer_started", at=start, collects=ALL), start)]
    for minute, key in ((-1440 + 3, "inside"), (-1440 + 30, "after-previous-end"), (-1, "current")):
        moment = env.at(minutes=minute)
        records.append(stored(rec.admission(space="alpha", note_key=key, admitted_at=moment,
                                            size=1, category="todo"), moment))
    env.index.ingest_formed(segments, records)
    env.clock.advance(seconds=301)
    tile = (await env.summary(space_ids="alpha"))["kpis"]["notes_received"]
    # Previous window ends at as_of - 24 h (10:05:01): the 10:30 note is outside.
    assert tile["value"] == 1 and tile["previous"] == 1, tile


async def test_overlay_dedup_uses_the_snapshot_not_later_ingestion():
    env = await populated(identities=True)
    env.note("alpha", "buffered", minutes=-30,
             agent_id="00000000-0000-4000-8000-000000000002")
    view = env.index.view([("alpha", env.registry._memory["alpha"][0])], admin=True)
    buffer = env.writer.buffered()
    before = tuple(row for fold in view.admissions[("alpha", env.registry._memory["alpha"][0])].values()
                   for row in fold.agent_counts)
    await env.flush()  # the buffered admission is now in the live index
    aggregate.overlay(view, buffer, env.writer.writer_id, {"alpha": env.registry._memory["alpha"][0]})
    assert sum(f.count for f in view.admissions[("alpha", env.registry._memory["alpha"][0])].values()) == 4
    assert sum(row[1] for row in before) == 1
    assert sum(row[1] for fold in view.admissions[("alpha", env.registry._memory["alpha"][0])].values()
               for row in fold.agent_counts) == 2


async def test_cursor_expires_with_the_replaced_revisions_it_relies_on():
    env = Env()
    for op in ("a", "b"):
        env.op("alpha", op, "succeeded")
    await env.flush()
    cursor = (await env.surface.operations(ADMIN, limit=1))["next_cursor"]
    env.clock.advance(minutes=61)
    env.index.evict(env.clock.now)
    assert all(r[HISTORY] == () for part in env.index._ops.values() for r in part.values())
    assert (await env.surface.operations(ADMIN, limit=1, cursor=cursor))["code"] == "cursor_invalid"


# ── round 1 regressions (PR #857, review 5506078699) ──────────────────
async def test_r1_f1_two_revisions_after_the_cursor_keep_the_row():
    env = Env()
    env.op("alpha", "x", "queued", rev=0)  # recorded at T0, still queued
    env.clock.advance(minutes=2)
    env.op("alpha", "a", "succeeded", times={"finished_at": T0 + timedelta(minutes=1)})
    await env.flush()
    first = await env.surface.operations(ADMIN, limit=1)
    assert [r["op_id"] for r in first["rows"]] == ["a"]
    env.op("alpha", "x", "running", rev=1)
    env.clock.advance(seconds=1)
    env.op("alpha", "x", "succeeded", rev=2)
    await env.flush()
    second = await env.surface.operations(ADMIN, limit=5, cursor=first["next_cursor"])
    assert [(r["op_id"], r["state"]) for r in second["rows"]] == [("x", "queued")]


async def test_r1_f2_admissions_at_or_after_as_of_are_never_counted():
    env = await populated()
    env.note("alpha", "future", minutes=7)  # admitted after the read's cutoff
    await env.flush()
    env.clock.now = T0 + timedelta(minutes=6, seconds=1)
    s = await env.summary(space_ids="alpha", families="short")
    assert s["families"]["short"]["notes_received"] == 3
    assert s["families"]["short"]["bytes_received"] == 300
    assert s["home_activity"]["totals"]["notes_received"] == 3


async def test_r1_f2_cutoff_is_taken_after_scope_resolution():
    env = await populated()
    original = env.storage.list_prefixes

    async def slow(prefix, **kw):
        env.clock.advance(minutes=2)
        return await original(prefix, **kw)

    env.storage.list_prefixes = slow
    before = env.clock.now
    s = await env.summary()
    assert rec.parse_time(s["as_of"]) >= before + timedelta(minutes=2)


async def test_r1_f3_flag_only_unavailable_sample_hides_older_values():
    env = Env()
    env.writer.emit(rec.snapshot, as_of=env.at(hours=-2), space="alpha",
                    gauges={"short_available": True, "short_pending": 9, "short_bytes": 90})
    env.writer.emit(rec.snapshot, as_of=env.at(minutes=-5), space="alpha",
                    gauges={"short_available": False})
    await env.flush()
    b = (await env.summary())["backlog"]
    assert b["short_pending"]["value"] is None and b["short_bytes"]["value"] is None


async def test_r1_f4_page_budget_counts_degraded_coverage_metadata():
    from live_mem.core.analytics.store import SegmentInfo, segment_key

    env = Env()
    past = "e" * 32
    segments, start = [], T0 - timedelta(days=6)
    for i in range(200):  # intermittent collection: many short gaps
        s = start + timedelta(minutes=40 * i)
        segments.append(SegmentInfo(segment_key(s.date(), past, i), past, i, s, s + timedelta(minutes=20), {}))
    env.index.ingest_formed(segments, [])
    big = {f"m{i:02d}": 10**15 + i for i in range(30)}
    for i in range(100):
        env.op("alpha", f"op-{i:03d}-" + "é" * 100, "succeeded", minutes=-i - 1, measures=big)
    await env.flush()
    page = await env.surface.operations(ADMIN, limit=100)
    assert page["coverage"]["gap_count"] > 100
    assert len(json.dumps(page).encode()) <= aggregate.MAX_RESPONSE_BYTES
    rows, _ = await pages(env, limit=100)
    assert len({r["op_id"] for r in rows}) == 100


# ── round 2 regression (PR #857, review 5506243119) ───────────────────
async def test_r2_f1_concentrated_edge_hour_stays_linear():
    import time

    env = Env()
    gen = await env.registry.for_write("alpha")
    writer = "f" * 32
    records = []
    for i in range(20000):  # one space, one hour, all inside the edge hour
        moment = T0 + timedelta(milliseconds=i * 100)
        record = rec.finalize(rec.admission(space="alpha", note_key=f"n{i}", admitted_at=moment,
                                            size=10, category="todo", agent=f"a{i % 3}"),
                              writer=writer, gen=gen)
        record["recorded_at"] = rec.iso(moment)
        records.append(record)
    started = time.perf_counter()
    env.index.ingest_formed([], records)
    ingest = time.perf_counter() - started
    env.clock.now = T0 + timedelta(minutes=30)  # cutoff inside the hour
    started = time.perf_counter()
    s = await env.summary(space_ids="alpha")
    read = time.perf_counter() - started
    assert s["kpis"]["notes_received"]["value"] == 18000  # strictly before 10:30
    assert s["families"]["short"]["active_agents"] == 3
    # The quadratic reconstruction took about 4 s for 10,000 admissions.
    assert ingest < 4.0 and read < 4.0, (ingest, read)


# ── round 3 regressions (PR #857, review 5506360331) ──────────────────
async def _concentrated(env, count, *, agent):
    from live_mem.core.analytics.store import DayLoad

    gen = await env.registry.for_write("alpha")
    load = DayLoad(T0.date())
    for i in range(count):
        moment = T0 + timedelta(microseconds=i * 40000)
        record = rec.finalize(rec.admission(space="alpha", note_key=f"n{i}", admitted_at=moment,
                                            size=1, category="todo", agent=agent(i)),
                              writer="f" * 32, gen=gen)
        record["recorded_at"] = rec.iso(moment)
        load.records[record["id"]] = record
    # A sealed day stores records by hashed id: arrival order is random.
    load.records = dict(sorted(load.records.items()))
    return load


async def test_r3_f1_hashed_id_order_ingestion_stays_linear():
    import time

    env = Env()
    load = await _concentrated(env, 80000, agent=lambda i: f"a{i % 3}")
    started = time.perf_counter()
    await env.index.ingest_day(load)
    ingest = time.perf_counter() - started
    env.clock.now = T0 + timedelta(minutes=30)
    started = time.perf_counter()
    s = await env.summary(space_ids="alpha", families="short")
    read = time.perf_counter() - started
    assert s["families"]["short"]["notes_received"] == 45000  # 40 ms apart, before 10:30
    assert s["families"]["short"]["active_agents"] == 3
    assert ingest < 6.0 and read < 4.0, (ingest, read)
    # Append-only: entries keep arrival order, nothing is shifted per insert.
    partition = next(iter(env.index._entries))
    (entries,) = env.index._entries[partition].values()
    arrival = [round((rec.parse_time(r["admitted_at"]).timestamp() % 3600) * 1000)
               for r in load.records.values()]
    assert [e[0] for e in entries] == arrival != sorted(arrival)


async def test_r3_f1_distinct_agent_labels_are_bounded_and_never_undercounted():
    import time

    env = Env()
    load = await _concentrated(env, 20000, agent=lambda i: f"agent-{i}")
    started = time.perf_counter()
    await env.index.ingest_day(load)
    ingest = time.perf_counter() - started
    env.clock.now = T0 + timedelta(minutes=30)
    started = time.perf_counter()
    s = await env.summary(space_ids="alpha", families="short")
    read = time.perf_counter() - started
    assert s["families"]["short"]["notes_received"] == 20000
    assert s["families"]["short"]["active_agents"] is None  # over the per-hour bound
    assert ingest < 4.0 and read < 4.0, (ingest, read)
    (fold,) = next(iter(env.index._admissions.values())).values()
    assert type(fold.agents) is frozenset and fold.agents_overflow
    from live_mem.core.analytics.index import MAX_AGENTS_PER_HOUR
    assert len(fold.agents) == MAX_AGENTS_PER_HOUR
    assert s["home_activity"]["agents"]["reason"] == "agent_overflow"
    assert s["home_activity"]["agents"]["rows"] is None
    assert s["home_activity"]["agents"]["others"] is None


# ── round 8 regressions (PR #857, review 5515884983) ──────────────────
async def test_r8_f1_retained_destinations_never_exceed_the_summary_cap():
    env = Env()
    for i in range(4000):
        env.writer.emit(rec.snapshot, as_of=env.at(minutes=-5), destination=f"dest-{i:04d}",
                        gauges={"documents": i, "entities": i, "relations": i})
    await env.flush()
    s = await env.summary()
    assert len(json.dumps(s).encode()) <= aggregate.MAX_RESPONSE_BYTES
    destinations = s["long"]["destinations"]
    assert len(destinations) == aggregate.DESTINATION_LIMIT
    assert destinations[0]["destination"] == "dest-3999"  # largest graphs first
    assert s["long"]["destinations_omitted"] == 4000 - aggregate.DESTINATION_LIMIT


def test_r8_f1_fit_enforces_the_final_size_with_explicit_errors():
    response = {
        "status": "ok", "errors": [],
        "heatmap": {"spaces": [], "cells": [], "omitted": 0},
        "ranking": {"rows": [], "others": {"spaces": 0, "value": 0}},
        "long": {"destinations": [{"destination": "x" * 100}] * 10, "destinations_omitted": 0},
        "families": {"short": {"categories": {f"c{i}": "y" * 200 for i in range(400)}}},
        "home_activity": {"histogram": ["x" * 70000]},
        "document_indexing": {"values": ["x" * 70000]},
        "consolidation_activity": {"buckets": ["x" * 70000]},
    }
    fitted = aggregate.fit(response)
    assert aggregate.response_size(fitted) <= aggregate.MAX_RESPONSE_BYTES
    assert fitted["status"] == "partial" and fitted["families"] is None
    assert {"section": "families", "code": "response_too_large"} in fitted["errors"]
    assert fitted["home_activity"] is None
    assert {"section": "home_activity", "code": "response_too_large"} in fitted["errors"]
    assert fitted["document_indexing"] is None
    assert {"section": "document_indexing", "code": "response_too_large"} in fitted["errors"]
    assert fitted["consolidation_activity"] is None
    assert {"section": "consolidation_activity", "code": "response_too_large"} in fitted["errors"]
    assert "long.destinations" in fitted["truncated_sections"]
    assert fitted["long"]["destinations_omitted"] == 10


# ── round 9 regressions (PR #857, review 5515990624) ──────────────────
async def _unverifiable_inventory(env, count):
    for i in range(count):
        space = f"u{i:04d}" + "x" * 59  # valid 64-character ids
        make_space(env.storage, space)
        env.storage.fail_get.add(f"{space}/_meta.json")


async def test_r9_f1_unverified_inventory_keeps_both_responses_under_the_cap():
    env = await populated()
    await _unverifiable_inventory(env, 1200)
    s = await env.summary()
    assert aggregate.response_size(s) <= aggregate.MAX_RESPONSE_BYTES
    assert s["status"] == "partial"
    assert len(s["coverage"]["history_unverified"]) == aggregate.UNVERIFIED_LIMIT
    assert s["coverage"]["history_unverified_count"] == 1200
    assert s["kpis"]["notes_received"]["value"] == 4  # verified spaces still served
    page = await env.surface.operations(ADMIN)
    assert aggregate.response_size(page) <= aggregate.MAX_RESPONSE_BYTES
    assert page["coverage"]["history_unverified_count"] == 1200 and page["rows"]


def test_r9_f1_oversized_protected_metadata_becomes_a_bounded_error():
    response = {
        "status": "ok", "as_of": "2026-10-12T10:00:00.000+00:00", "errors": [],
        "scope": {"spaces_count": 3, "denied_spaces": ["a"]},
        "coverage": {"gaps": [{"from": "x" * 500}] * 400},
        "families": {"short": {}},
    }
    fitted = aggregate.fit(response)
    assert fitted["status"] == "error" and fitted["code"] == "response_too_large"
    assert fitted["scope"] == {"spaces_count": 3, "denied_count": 1}
    assert aggregate.response_size(fitted) < 1024


async def test_r9_f1_operations_never_return_an_empty_page_to_fit(monkeypatch):
    env = await populated()
    monkeypatch.setattr(aggregate, "MAX_RESPONSE_BYTES", 2048)  # metadata alone exceeds it
    page = await env.surface.operations(ADMIN)
    assert page["status"] == "error" and page["code"] == "response_too_large"
    assert "rows" not in page and aggregate.response_size(page) <= 2048


# ── one-hour window in one-minute buckets (#2158) ─────────────────────
def _stamp(hour, minute, second=0, ms=0):
    return datetime(2026, 10, 12, hour, minute, second, ms * 1000, tzinfo=timezone.utc)


def _admit(env, key, when, *, agent="agent-a", agent_id=None, space="alpha", category="decision"):
    assert env.writer.emit(rec.admission, space=space, note_key=key, admitted_at=when, size=10,
                           agent=agent, category=category, agent_id=agent_id)


async def _fine(env, now, **kw):
    env.clock.now = now
    return await env.summary(**{"window": "1h", "space_ids": "alpha", **kw})


async def test_one_hour_window_has_sixty_minute_buckets_exact_edges_and_unknown_minutes():
    env = Env()  # the writer starts collecting at 10:00:00
    # Window at 10:05:30.250: 09:06:00 (inclusive) to as_of (exclusive), across the 09/10 hour change.
    edges = {"before-start": _stamp(9, 5, 59, 999), "first": _stamp(9, 6), "same-minute": _stamp(9, 6, 59, 999),
             "hour-change": _stamp(10, 0), "last": _stamp(10, 5, 30, 249), "at-as-of": _stamp(10, 5, 30, 250)}
    for key, when in edges.items():
        _admit(env, key, when)
    await env.flush()  # sealed; the clock is now 10:05:01
    _admit(env, "buffered", _stamp(10, 5, 10))  # unflushed: the overlay must serve the current minute
    s = await _fine(env, _stamp(10, 5, 30, 250))
    window = s["window"]
    assert (window["name"], window["bucket"], window["from"], window["to"]) == (
        "1h", "minute", "2026-10-12T09:06:00.000+00:00", "2026-10-12T10:05:30.250+00:00")
    assert len(window["buckets"]) == 60 and window["buckets"][59] == "2026-10-12T10:05:00.000+00:00"
    short = s["series"]["short"]
    assert len(short) == 60
    # 'first' and 'same-minute' share bucket 0; 'hour-change' opens bucket 54; the minute of as_of holds 'last'
    # and the unflushed note; 'before-start' and 'at-as-of' are outside the window.
    assert (short[0], short[54], short[59]) == (2, 1, 2)
    assert sum(n or 0 for n in short) == 5 == s["families"]["short"]["notes_received"]
    # Collection began at 10:00: an empty minute before it is unknown, never zero; after it, an observed zero.
    assert short[1] is None and short[53] is None and short[55] == 0 and short[58] == 0
    assert s["coverage"]["pending_records"] == 1
    assert s["home_activity"]["histogram"] == short and s["home_activity"]["totals"]["notes_received"] == 5
    assert len(s["home_activity"]["coverage"]["buckets"]) == 60 and s["home_activity"]["limits"]["buckets"] == 60
    # Existing windows keep their shape: no per-agent section, same bucket names.
    day = await env.summary(window="24h", space_ids="alpha")
    assert "agent_activity" not in day and day["window"]["bucket"] == "hour"


async def test_one_hour_window_consolidations_and_notes_processed_per_minute():
    env = Env()
    env.op("alpha", "c1", "succeeded", minutes=3, measures={"notes_processed": 7, "notes_total": 7})
    env.op("alpha", "c2", "failed", minutes=3, run=10, measures={"notes_processed": 0})
    env.op("beta", "other", "succeeded", minutes=3, measures={"notes_processed": 99})
    env.op("alpha", "old", "succeeded", minutes=-30, measures={"notes_processed": 50})  # before collection
    await env.flush()
    s = await _fine(env, _stamp(10, 5, 30))
    done = s["series"]["consolidation"]
    assert len(done) == 60 and done[57] == 2 and done[24] == 1 and sum(n or 0 for n in done) == 3
    assert done[56] == 0 and done[0] is None  # observed zero after the writer started, unknown before it
    buckets = s["consolidation_activity"]["buckets"]
    assert len(buckets) == 60
    assert (buckets[57]["operations"], buckets[57]["notes_processed"], buckets[57]["notes_reported"]) == (2, 7, 2)
    assert all(b["notes_processed"] is None and b["notes_reported"] == 0 for i, b in enumerate(buckets) if i not in (57, 24))


async def test_one_hour_window_notes_by_agent_are_exact_bounded_and_unidentified_notes_are_counted():
    env = Env()
    one, two = agent_uuid(1), agent_uuid(2)
    for key, when, who in (("a", _stamp(9, 6, 10), one), ("b", _stamp(10, 1), one), ("c", _stamp(10, 1, 40), one),
                           ("d", _stamp(10, 2), two), ("e", _stamp(10, 1, 50), two)):
        _admit(env, key, when, agent=f"name-{who[-1]}", agent_id=who)
    _admit(env, "legacy", _stamp(10, 2), agent="label-only")  # no stable identity
    await env.flush()
    _admit(env, "unflushed", _stamp(10, 5, 5), agent="name-1", agent_id=one)
    s = await _fine(env, _stamp(10, 5, 30))
    section = s["agent_activity"]
    assert section["collected"] is True and section["bucket"] == "minute" and len(section["agents"]) == 2
    first, second = section["agents"]  # most notes first
    assert (first["agent_id"], first["display_name"], first["total"]) == (one, "name-1", 4)
    assert (first["notes"][0], first["notes"][55], first["notes"][59]) == (1, 2, 1)
    assert first["notes"][1] is None  # before collection started: unknown, not zero
    assert (second["agent_id"], second["total"]) == (two, 2) and second["notes"][55:57] == [1, 1]
    assert second["notes"][58] == 0
    assert section["unidentified_notes"] == 1 and section["omitted_agents"] == 0
    # Scoped like every other section: another space's agent never appears.
    other = await _fine(env, _stamp(10, 5, 30), space_ids="beta")
    assert other["agent_activity"]["agents"] == []


async def test_renamed_agent_is_shown_by_its_current_name_in_every_agent_row(monkeypatch):
    """#3382: notes under "MCP client", a rename to ``claude-alex``, then more notes.

    The stored labels keep their deterministic first-label fallback ("MCP client" sorts first); the name
    read now for this caller replaces them in ``agents.rows`` and ``agent_activity.agents``, with or without
    a note written after the rename. Nothing else changes.
    """
    from live_mem.core import consolidation_identity
    env = Env()
    alex, other = agent_uuid(1), agent_uuid(2)
    for key, minute in (("m1", 1), ("m2", 2), ("m3", 3)):
        _admit(env, key, _stamp(10, minute), agent="MCP client", agent_id=alex)
    _admit(env, "o1", _stamp(10, 2), agent="other-agent", agent_id=other)
    await env.flush()
    answer, calls = [None], []

    async def current_names(info):
        calls.append(info)
        return answer[0]

    monkeypatch.setattr(consolidation_identity, "current_agent_names", current_names)

    def names(summary):
        return ([(r["agent_id"], r["display_name"]) for r in summary["home_activity"]["agents"]["rows"]],
                [(r["agent_id"], r["display_name"]) for r in summary["agent_activity"]["agents"]])

    def without_names(value):
        # The whole answer but the names: counts, order, remainders and coverage fields.
        if isinstance(value, dict):
            return {k: without_names(v) for k, v in value.items() if k != "display_name"}
        return [without_names(v) for v in value] if isinstance(value, list) else value

    async def summary(second=30):
        # Same minute and cache quantum unless told: only what the store says can make two answers differ.
        before = len(calls)
        result = await _fine(env, _stamp(10, 5, second))
        assert len(calls) == before + 1  # one authority read per answer, whatever the agents and notes
        assert result["errors"] == []
        return result

    # No current name (caller outside the store): the stored label, as before.
    stored = await summary()
    assert names(stored) == ([(alex, "MCP client"), (other, "other-agent")],) * 2
    # Renamed, no note since: the current name everywhere, the other agent keeps its label.
    answer[0] = {alex: "claude-alex"}
    renamed = await summary()
    assert names(renamed) == ([(alex, "claude-alex"), (other, "other-agent")],) * 2
    assert without_names(renamed) == without_names(stored)
    # More notes under the new name, read in the next cache quantum: "MCP client" still sorts first among
    # the stored labels.
    for key, minute in (("n1", 4), ("n2", 4)):
        _admit(env, key, _stamp(10, minute), agent="claude-alex", agent_id=alex)
    later = await summary(50)
    assert names(later) == ([(alex, "claude-alex"), (other, "other-agent")],) * 2
    assert later["home_activity"]["agents"]["rows"][0]["notes"] == 5
    assert later["agent_activity"]["agents"][0]["total"] == 5
    # The store cannot be read: stored labels, deterministic first label, no section error.
    answer[0] = None
    unread = await summary(50)
    assert names(unread) == ([(alex, "MCP client"), (other, "other-agent")],) * 2
    assert without_names(unread) == without_names(later)
    # Only the SHORT sections name agents: a read without them asks the store for nothing.
    before = len(calls)
    await _fine(env, _stamp(10, 5, 50), families="consolidation")
    assert len(calls) == before


async def test_one_hour_window_per_agent_series_is_bounded():
    env = Env()
    for i in range(40):  # 40 identified agents; the busiest 32 are kept, the rest are counted
        for n in range(i + 1):
            _admit(env, f"n{i}-{n}", _stamp(10, 2, n % 50), agent=f"agent-{i}", agent_id=agent_uuid(i))
    await env.flush()
    s = await _fine(env, _stamp(10, 5, 30))
    section = s["agent_activity"]
    assert len(section["agents"]) == aggregate.AGENT_SERIES_LIMIT == 32 and section["omitted_agents"] == 8
    assert [a["total"] for a in section["agents"]] == list(range(40, 8, -1))
    assert section["agents"][0]["agent_id"] == agent_uuid(39)
    assert aggregate.response_size(s) < aggregate.MAX_RESPONSE_BYTES


async def test_one_hour_window_uncollected_short_is_null_and_family_filter_is_honoured():
    env = Env(collects={"consolidation"})
    s = await _fine(env, _stamp(10, 5, 30))
    assert s["series"]["short"] is None and s["agent_activity"] == {"collected": False, "reason": "not_collected"}
    filtered = await _fine(env, _stamp(10, 5, 30), families="consolidation")
    assert filtered["agent_activity"] == {"collected": False, "reason": "filtered_out"}


async def test_one_hour_window_ending_exactly_on_the_hour():
    env = Env()
    _admit(env, "in", _stamp(10, 59, 59, 999))
    _admit(env, "early", _stamp(10, 0, 59, 999))  # before the 10:01 start
    _admit(env, "late", _stamp(11, 0))
    await env.flush()
    s = await _fine(env, _stamp(11, 0))  # as_of on the hour: the window is 10:01 to 11:00, the next hour is empty
    assert s["window"]["from"] == "2026-10-12T10:01:00.000+00:00"
    assert s["series"]["short"][58] == 1 and sum(n or 0 for n in s["series"]["short"]) == 1
    s = await _fine(env, _stamp(11, 1))
    assert s["window"]["from"] == "2026-10-12T10:02:00.000+00:00"
    assert s["series"]["short"][57] == 1 and s["series"]["short"][58] == 1


async def test_one_hour_window_result_is_cached_for_fifteen_seconds_only():
    env = Env()
    _admit(env, "before", _stamp(10, 2))  # the space has a known generation, so a later note is served unflushed
    await env.flush()
    first = await _fine(env, _stamp(10, 10, 1))
    _admit(env, "after", _stamp(10, 10, 5))
    cached = await _fine(env, _stamp(10, 10, 10))
    assert cached["as_of"] == first["as_of"] and cached["series"]["short"][59] == 0
    fresh = await _fine(env, _stamp(10, 10, 16))
    assert fresh["series"]["short"][59] == 1  # the current minute is at most one cache period old


async def test_one_hour_window_is_refused_by_the_operations_tool_and_unknown_windows_still_are():
    env = Env()
    for window in ("1h", "2h", "60m"):
        assert (await env.surface.operations(ADMIN, window=window))["code"] == "invalid_argument"
    refused = await env.surface.summary(ADMIN, window="2h")
    assert refused["code"] == "invalid_argument" and "1h" in refused["message"]


async def test_one_hour_window_comparison_counts_the_previous_hour_exactly_at_both_ends():
    from live_mem.core.analytics.store import SegmentInfo, segment_key

    env = Env()
    gen = await env.registry.for_write("alpha")
    past = "c" * 32
    start = datetime(2026, 10, 10, tzinfo=timezone.utc)
    bounds = [(start, start + timedelta(days=1)), (start + timedelta(days=1), start + timedelta(days=2)),
              (start + timedelta(days=2), T0)]
    segments = [SegmentInfo(segment_key(s.date(), past, i), past, i, s, e, {}) for i, (s, e) in enumerate(bounds)]

    def stored(record, at):
        record = rec.finalize(record, writer=past, gen=gen if "space" in record else None)
        record["recorded_at"] = rec.iso(at)
        return record

    records = [stored(rec.lifecycle(event="writer_started", at=start, collects=ALL), start)]
    # As of 10:30:30 the window is 09:31:00 to 10:30:30 and the previous one is 08:31:00 to 09:30:30, whose start is
    # in hour 08, two hours before as_of: only its own edge entries can count it exactly.
    for key, when in (("p-before", _stamp(8, 30, 59, 999)), ("p-first", _stamp(8, 31)), ("p-mid", _stamp(9, 0)),
                      ("p-last", _stamp(9, 30, 29, 999)), ("p-at-end", _stamp(9, 30, 30)),
                      ("c-before", _stamp(9, 30, 59, 999)), ("c-first", _stamp(9, 31))):
        records.append(stored(rec.admission(space="alpha", note_key=key, admitted_at=when, size=1, category="todo"), when))
    env.index.ingest_formed(segments, records)
    _admit(env, "c-buffered", _stamp(10, 30, 29))
    s = await _fine(env, _stamp(10, 30, 30))
    tile = s["kpis"]["notes_received"]
    # Current: c-first and the unflushed note. Previous: p-first, p-mid and p-last; the notes one millisecond
    # outside either window (p-before, p-at-end, c-before) count in neither.
    assert tile["value"] == 2 and tile["previous"] == 3, tile


# ── work usage of the last hour: tokens and MID files written (#2170) ──
def _use(env, at, counts, space="alpha"):
    env.clock.now = at
    env.writer.usage.add(space, counts)


async def test_work_usage_counts_tokens_and_mid_files_per_minute_and_unknown_is_never_zero():
    env = Env()  # collection starts at 10:00
    await env.registry.for_write("alpha")
    await env.registry.for_write("beta")
    _use(env, _stamp(10, 2, 10), (100, 20, 0, 0))
    _use(env, _stamp(10, 2, 40), (5, 5, 0, 1))
    _use(env, _stamp(10, 3, 30), (0, 0, 0, 2))
    _use(env, _stamp(10, 4, 10), (40, 4, 0, 0))
    _use(env, _stamp(10, 4, 20), (0, 0, 1, 0))  # a model call without usage
    _use(env, _stamp(10, 4, 20), (999, 999, 0, 9), space="beta")  # another space
    s = await _fine(env, _stamp(10, 5, 30))  # unflushed: served from the writer buffer
    work = s["work_usage"]
    assert work["collected"] is True and work["bucket"] == "minute" and work["buckets"] == 60
    assert work["sources"] == ["consolidation", "compaction", "synthesis", "document_answers"]
    assert work["not_counted"] == ["document_indexing"]
    assert (work["tokens"][56], work["prompt_tokens"][56], work["completion_tokens"][56]) == (130, 105, 25)
    assert (work["tokens"][57], work["mid_files_written"][56], work["mid_files_written"][57]) == (0, 1, 2)
    # An unmeasured call leaves the minute's tokens unknown; its file count stays known.
    assert work["tokens"][58] is None and work["prompt_tokens"][58] is None and work["mid_files_written"][58] == 0
    assert work["tokens"][55] == 0 and work["mid_files_written"][54] == 0  # observed zero after the start
    assert work["tokens"][53] is None and work["mid_files_written"][0] is None  # before collection: unknown
    await env.flush()
    flushed = (await _fine(env, _stamp(10, 5, 30)))["work_usage"]
    assert flushed["tokens"] == work["tokens"] and flushed["mid_files_written"] == work["mid_files_written"]
    both = (await _fine(env, _stamp(10, 5, 30), space_ids="alpha,beta"))["work_usage"]
    assert both["tokens"][58] is None and both["mid_files_written"][58] == 9


async def test_work_usage_block_sample_is_cumulative_and_never_collides_with_a_space_sample():
    env = Env()
    await env.registry.for_write("alpha")
    _use(env, _stamp(10, 5, 0), (1, 1, 0, 0))
    # A backlog sample emitted at the usage sample's own as_of is moved off it.
    assert env.writer.emit(rec.snapshot, space="alpha", as_of=_stamp(10, 5), sample="space",
                           gauges={"mid_files": 3})
    _use(env, _stamp(10, 6, 0), (2, 2, 0, 1))
    usage = [r for r in env.writer._buffer if r.get("sample") == rec.USAGE_SAMPLE]
    assert len({r["_ident"] for r in usage}) == 1  # one block, re-emitted with the same identity
    assert usage[-1]["prompt_tokens_0"] == 1 and usage[-1]["prompt_tokens_1"] == 2
    space = [r for r in env.writer._buffer if r.get("sample") == "space"]
    assert space[0]["as_of"] != usage[0]["as_of"]
    s = await _fine(env, _stamp(10, 7, 0))
    assert s["work_usage"]["tokens"][57:59] == [2, 4] and s["work_usage"]["mid_files_written"][58] == 1
    # The backlog section ignores usage samples: the space's MID files are still read.
    day = await env.summary(window="24h", space_ids="alpha")
    assert day["backlog"]["mid_files"]["value"] == 3


async def test_work_usage_updates_in_one_millisecond_are_all_kept():
    env = Env()
    await env.registry.for_write("alpha")
    for counts in ((0, 0, 0, 1), (0, 0, 0, 1), (7, 3, 0, 1), (0, 0, 1, 0)):
        _use(env, _stamp(10, 2, 10), counts)  # the clock does not move
    usage = [r for r in env.writer._buffer if r.get("sample") == rec.USAGE_SAMPLE]
    assert len({r["recorded_at"] for r in usage}) == len(usage) == 4
    for read in ("buffer", "flushed"):
        if read == "flushed":
            await env.flush()
        work = (await _fine(env, _stamp(10, 5, 30)))["work_usage"]
        # The last cumulative update wins: 3 files, and the unmeasured call keeps the tokens unknown.
        assert work["mid_files_written"][56] == 3 and work["tokens"][56] is None, read
        assert work["prompt_tokens"][56] is None, read


async def test_work_usage_updates_in_one_millisecond_stay_in_their_minute_and_block():
    env = Env()
    await env.registry.for_write("alpha")
    last_of_minute = _stamp(10, 2, 59) + timedelta(milliseconds=999)
    for counts in ((0, 0, 0, 1, 0), (0, 0, 0, 0, 1), (0, 0, 0, 1, 0)):
        _use(env, last_of_minute, counts)  # an uncertain write between two written files
    last_of_block = _stamp(10, 4, 59) + timedelta(milliseconds=999)
    for _ in range(3):
        _use(env, last_of_block, (1, 0, 0, 1, 0))
    for read in ("buffer", "flushed"):
        if read == "flushed":
            await env.flush()
        work = (await _fine(env, _stamp(10, 5, 30)))["work_usage"]
        assert work["mid_files_written"][56] is None, read  # 10:02 holds the uncertain write
        assert work["mid_files_written"][57] == 0, read  # 10:03 stays exact
        assert (work["mid_files_written"][58], work["tokens"][58]) == (3, 3), read  # 10:04, its own block
        assert (work["mid_files_written"][59], work["tokens"][59]) == (0, 0), read  # 10:05


async def test_work_usage_files_of_a_minute_with_an_uncertain_write_are_unknown():
    env = Env()
    await env.registry.for_write("alpha")
    _use(env, _stamp(10, 2, 10), (5, 1, 0, 2, 0))
    _use(env, _stamp(10, 2, 20), (0, 0, 0, 0, 1))  # a write that raised and may have persisted
    _use(env, _stamp(10, 3, 10), (0, 0, 0, 1, 0))
    work = (await _fine(env, _stamp(10, 5, 30)))["work_usage"]
    assert work["mid_files_written"][56] is None and work["tokens"][56] == 6  # tokens stay known
    assert work["mid_files_written"][57] == 1


async def test_work_usage_survives_a_writer_restart_without_replacing_the_previous_block():
    env = Env()
    await env.registry.for_write("alpha")
    _use(env, _stamp(10, 6, 10), (10, 0, 0, 1))
    env.clock.now = _stamp(10, 1, 59)
    await env.flush()  # 10:07:00
    restarted, registry = make_writer(env.storage, env.clock, collects=ALL)
    await registry.for_write("alpha")
    index = AnalyticsIndex()
    await index.warm(env.storage, restarted.registry.cache, env.clock)
    restarted.index = index
    restarted.usage.add("alpha", (5, 0, 0, 2))  # same five-minute block, another writer
    surface = ReadSurface(restarted, index, catalog_inventory(env.storage, clock=env.clock), clock=env.clock)
    env.clock.now = _stamp(10, 8, 0)
    s = await surface.summary(ADMIN, window="1h", space_ids="alpha")
    work = s["work_usage"]
    assert work["tokens"][59 - 2] == 10 and work["mid_files_written"][57] == 1  # the previous writer's 10:06
    assert work["mid_files_written"][58] == 2  # the restarted writer's 10:07


async def test_work_usage_not_collected_by_an_older_writer_is_stated_not_zero():
    env = Env(collects=ALL - {"work_usage"})
    s = await _fine(env, _stamp(10, 5, 30))
    assert s["work_usage"] == {"collected": False, "reason": "not_collected",
                               "sources": ["consolidation", "compaction", "synthesis", "document_answers"],
                               "not_counted": ["document_indexing"]}
    day = await env.summary(window="24h", space_ids="alpha")
    assert "work_usage" not in day  # minute buckets only


async def test_work_usage_from_worker_jobs_and_their_unknown_spans(monkeypatch):
    from live_mem.core.analytics import durable_activity

    env = Env()
    await env.registry.for_write("alpha")
    minute = int(_stamp(10, 2).timestamp() // 60)
    seen = {}

    async def read(store, generations, *, start, cutoff):
        seen["window"] = (start, cutoff)
        return durable_activity.Projection(
            [], (), usage=(("alpha", minute, 300, 30, 0, 2, 0), ("alpha", minute + 1, 7, 0, 1, 0, 0),
                           ("beta", minute, 9, 9, 0, 9, 0)),
            usage_unknown=(("alpha", _stamp(10, 4, 20), _stamp(10, 5, 30)),))

    monkeypatch.setattr(durable_activity, "authority", lambda: object())
    monkeypatch.setattr(durable_activity, "read", read)
    _use(env, _stamp(10, 2, 30), (1, 0, 0, 1))  # server work in the same minute adds up
    s = await _fine(env, _stamp(10, 5, 30), families="short")  # read whatever the family filter
    work = s["work_usage"]
    assert seen and (work["tokens"][56], work["mid_files_written"][56]) == (331, 3)
    assert work["tokens"][57] is None and work["mid_files_written"][57] == 0  # an unmeasured worker call
    assert work["tokens"][58] is None and work["mid_files_written"][58] is None  # after the last report
    assert work["tokens"][59] is None and work["tokens"][55] == 0

    async def unavailable(*args, **kwargs):
        raise RuntimeError("authority down")

    monkeypatch.setattr(durable_activity, "read", unavailable)
    down = (await _fine(env, _stamp(10, 7, 30)))["work_usage"]
    assert all(v is None for v in down["tokens"]) and all(v is None for v in down["mid_files_written"])



async def test_work_usage_is_unknown_while_only_an_older_writer_collected():
    env = Env(collects=ALL - {"work_usage"})  # an older server ran from 10:00
    await env.registry.for_write("alpha")
    env.clock.now = _stamp(10, 1, 59)
    await env.flush()  # 10:07:00
    env.clock.now = _stamp(10, 7, 0)
    upgraded, registry = make_writer(env.storage, env.clock, collects=ALL)
    await registry.for_write("alpha")
    index = AnalyticsIndex()
    await index.warm(env.storage, upgraded.registry.cache, env.clock)
    upgraded.index = index
    upgraded.usage.add("alpha", (3, 1, 0, 1))
    surface = ReadSurface(upgraded, index, catalog_inventory(env.storage, clock=env.clock), clock=env.clock)
    env.clock.now = _stamp(10, 8, 30)
    work = (await surface.summary(ADMIN, window="1h", space_ids="alpha"))["work_usage"]
    # The space existed from 10:00, but nothing counted its work before the upgrade at 10:07.
    assert work["tokens"][54:58] == [None] * 4 and work["mid_files_written"][57] is None
    assert work["tokens"][58] == 4 and work["mid_files_written"][58] == 1


async def test_work_usage_keeps_counting_when_the_generation_becomes_known_within_a_block():
    env = Env()
    await env.registry.for_write("alpha")  # collection of the space started at 10:00
    env.registry._memory.pop("alpha")  # as after a restart: this process has not resolved it yet
    assert env.registry.binding("alpha")[1] is None
    _use(env, _stamp(10, 2, 10), (100, 10, 0, 1))
    await env.registry.for_write("alpha")  # resolved in the same five-minute block
    _use(env, _stamp(10, 2, 40), (5, 5, 0, 1))
    env.clock.now = _stamp(10, 3, 0)
    await env.flush()
    work = (await _fine(env, _stamp(10, 8, 30)))["work_usage"]
    assert (work["tokens"][53], work["mid_files_written"][53]) == (120, 2)  # 10:02, nothing lost


# ── agent reads of SHORT, MID and LONG in the last hour (#2171) ──────
SHORT, MID, LONG = 0, 1, 2


def _read(env, at, tier, space="alpha", times=1):
    env.clock.now = at
    for _ in range(times):
        env.writer.usage.count_read(space, tier)


def _reads_samples(env):
    return [r for r in env.writer._buffer if r.get("sample") == rec.READS_SAMPLE]


def _spy(target, calls):
    """Record every public call made on ``target`` (storage or spool)."""
    for name in dir(target):
        attr = getattr(target, name)
        if name.startswith("_") or not callable(attr):
            continue

        def call(*args, _name=name, _attr=attr, **kwargs):
            calls.append(_name)
            return _attr(*args, **kwargs)

        setattr(target, name, call)


async def test_memory_reads_count_each_tier_per_minute_and_unknown_is_never_zero():
    env = Env()  # collection starts at 10:00
    await env.registry.for_write("alpha")
    await env.registry.for_write("beta")
    _read(env, _stamp(10, 2, 10), SHORT, times=3)
    _read(env, _stamp(10, 2, 40), MID)
    _read(env, _stamp(10, 3, 30), LONG, times=2)
    _read(env, _stamp(10, 4, 20), SHORT, space="beta", times=9)  # another space
    s = await _fine(env, _stamp(10, 5, 30))  # unflushed: emitted by the read itself
    reads = s["memory_reads"]
    assert reads["collected"] is True and reads["bucket"] == "minute" and reads["buckets"] == 60
    assert reads["tiers"] == ["short", "mid", "long"] and reads["not_counted"] == ["portal"]
    assert (reads["reads"][56], reads["short"][56], reads["mid"][56], reads["long"][56]) == (4, 3, 1, 0)
    assert (reads["reads"][57], reads["long"][57]) == (2, 2)
    assert reads["reads"][58] == 0 and reads["reads"][59] == 0  # observed zero after the start
    assert reads["reads"][53] is None and reads["short"][0] is None  # before collection: unknown
    await env.flush()
    flushed = (await _fine(env, _stamp(10, 5, 30)))["memory_reads"]
    assert flushed == reads
    both = (await _fine(env, _stamp(10, 5, 30), space_ids="alpha,beta"))["memory_reads"]
    assert both["reads"][58] == 9 and both["reads"][56] == 4
    # The other sections never see the reads sample.
    assert s["work_usage"]["tokens"][56] == 0
    day = await env.summary(window="24h", space_ids="alpha")
    assert "memory_reads" not in day  # minute buckets only


async def test_memory_reads_are_counted_in_memory_without_any_storage_call():
    env = Env()
    await env.registry.for_write("alpha")
    calls = []
    _spy(env.storage, calls)
    _spy(env.writer._spool, calls)
    submitted = env.writer.submitted
    _read(env, _stamp(10, 2, 10), MID, times=5000)
    # No storage or spool call, no record built: the read path only increments a row.
    assert calls == [] and env.writer.submitted == submitted and _reads_samples(env) == []
    assert env.writer.usage.pending is True
    await env.writer.flush_if_due()  # one take: one cumulative sample for the 5000 reads
    assert env.writer.usage.pending is False and env.writer.submitted == submitted + 1
    reads = (await _fine(env, _stamp(10, 5, 30)))["memory_reads"]
    assert reads["mid"][56] == 5000


async def test_memory_read_counted_while_a_take_resolves_is_in_that_take(monkeypatch):
    env = Env()
    await env.registry.for_write("alpha")
    resolve = env.writer._resolve

    async def resolving():
        gens = await resolve()
        _read(env, _stamp(10, 2, 10), SHORT)  # a read lands during the take's await
        return gens

    monkeypatch.setattr(env.writer, "_resolve", resolving)
    _read(env, _stamp(10, 2, 0), SHORT)
    await env.writer.flush_if_due()
    # The take froze its interval after the read: it carries it, nothing is left behind.
    assert env.writer.usage.pending is False and not _reads_samples(env)
    durable = [r for r in env.writer._open_raw if r.get("sample") == rec.READS_SAMPLE]
    assert durable and durable[-1]["short_2"] == 2


async def test_memory_reads_in_one_millisecond_are_all_kept_across_emissions():
    env = Env()
    await env.registry.for_write("alpha")
    at = _stamp(10, 2, 10)
    _read(env, at, SHORT, times=2)
    first = (await _fine(env, at))["memory_reads"]  # the read surface emits at this millisecond
    _read(env, at, SHORT, times=3)  # the clock does not move
    env.writer.usage.flush()
    _read(env, at, LONG)
    env.writer.usage.flush()
    samples = _reads_samples(env)
    assert len({r["recorded_at"] for r in samples}) == len(samples) == 3
    assert len({r["_ident"] for r in samples}) == 1  # one block, re-emitted with the same identity
    assert first["reads"][59] is not None
    for read in ("buffer", "flushed"):
        if read == "flushed":
            await env.flush()
        reads = (await _fine(env, _stamp(10, 5, 30)))["memory_reads"]
        assert (reads["short"][56], reads["long"][56], reads["reads"][56]) == (5, 1, 6), read


async def test_memory_reads_stay_in_their_minute_and_block_at_the_boundaries():
    env = Env()
    await env.registry.for_write("alpha")
    _read(env, _stamp(10, 2, 59, 999), SHORT)
    _read(env, _stamp(10, 3), SHORT, times=2)
    _read(env, _stamp(10, 4, 59, 999), MID, times=3)
    # A new block without any flush in between: the previous block's counts are emitted first.
    _read(env, _stamp(10, 5), LONG, times=4)
    assert [r["block_at"] for r in _reads_samples(env)] == [rec.iso(_stamp(10, 0))]
    for read in ("buffer", "flushed"):
        if read == "flushed":
            await env.flush()
        reads = (await _fine(env, _stamp(10, 5, 30)))["memory_reads"]
        assert reads["reads"][55:] == [0, 1, 2, 3, 4], read  # 10:01 to 10:05


async def test_concurrent_memory_reads_and_writer_flushes_lose_nothing():
    import asyncio

    env = Env()
    await env.registry.for_write("alpha")
    env.clock.now = _stamp(10, 2, 10)

    async def agent(tier):
        for _ in range(200):
            env.writer.usage.count_read("alpha", tier)
            await asyncio.sleep(0)

    async def writer():
        for _ in range(50):
            await env.writer.flush_if_due()
            await asyncio.sleep(0)

    await asyncio.gather(agent(SHORT), agent(MID), agent(LONG), agent(SHORT), writer())
    reads = (await _fine(env, _stamp(10, 5, 30)))["memory_reads"]
    assert (reads["short"][56], reads["mid"][56], reads["long"][56]) == (400, 200, 200)
    await env.flush()
    assert (await _fine(env, _stamp(10, 5, 30)))["memory_reads"]["reads"][56] == 800


async def test_memory_reads_survive_a_writer_restart_without_replacing_the_previous_block():
    env = Env()
    await env.registry.for_write("alpha")
    _read(env, _stamp(10, 6, 10), SHORT, times=2)
    env.writer.usage.add("alpha", (1, 0, 0, 0))  # work usage of the same block
    env.clock.now = _stamp(10, 1, 59)
    await env.flush()  # 10:07:00
    restarted, registry = make_writer(env.storage, env.clock, collects=ALL)
    await registry.for_write("alpha")
    index = AnalyticsIndex()
    await index.warm(env.storage, restarted.registry.cache, env.clock)
    restarted.index = index
    restarted.usage.count_read("alpha", MID)  # same five-minute block, another writer
    restarted.usage.add("alpha", (2, 0, 0, 0))
    surface = ReadSurface(restarted, index, catalog_inventory(env.storage, clock=env.clock), clock=env.clock)
    env.clock.now = _stamp(10, 8, 0)
    s = await surface.summary(ADMIN, window="1h", space_ids="alpha")
    reads = s["memory_reads"]
    assert reads["short"][57] == 2 and reads["mid"][58] == 1  # the previous writer's 10:06, the restarted 10:07
    assert s["work_usage"]["tokens"][57] == 1 and s["work_usage"]["tokens"][58] == 2
    held = [r["as_of"] for r in restarted._buffer if r.get("sample") in (rec.READS_SAMPLE, rec.USAGE_SAMPLE)]
    assert len(set(held)) == 2  # the two samples of the block never share an as_of


async def test_memory_reads_counted_before_the_generation_is_known_are_kept(monkeypatch):
    """Review round 1, finding 1: a cold generation after a restart never hides deferred reads."""
    env = Env()
    for space in ("alpha", "beta", "gamma"):
        await env.registry.for_write(space)  # collection of the spaces started at 10:00
        env.registry._memory.pop(space)  # as after a restart: not resolved by this process yet
    _read(env, _stamp(10, 2, 10), SHORT, times=3)  # cold until the take resolves it
    _read(env, _stamp(10, 2, 20), MID, space="beta", times=2)
    assert env.writer.registry.binding("beta")[1] is None
    await env.registry.for_write("beta")  # warmed between the count and the flush
    live = (await _fine(env, _stamp(10, 2, 50), space_ids="beta"))["memory_reads"]
    assert live["mid"][59] == 2  # the live view binds them to the generation now known
    resolve = env.writer._resolve
    landed = []

    async def resolving():
        gens = await resolve()
        if not landed:  # a read of a still cold space lands during the take's await
            landed.append(1)
            _read(env, _stamp(10, 2, 30), LONG, space="gamma")
        return gens

    monkeypatch.setattr(env.writer, "_resolve", resolving)
    env.clock.now = _stamp(10, 3, 0)
    await env.flush()
    assert env.writer.usage.pending is False
    durable = [r for r in rec_records(env) if r.get("sample") == rec.READS_SAMPLE]
    assert durable and all(r["gen"] is not None for r in durable)
    reads = (await _fine(env, _stamp(10, 8, 30), space_ids="alpha,beta,gamma"))["memory_reads"]
    assert (reads["short"][53], reads["mid"][53], reads["long"][53]) == (3, 2, 1)  # 10:02, nothing lost


async def test_memory_reads_whose_generation_lookup_fails_make_the_window_unknown(monkeypatch):
    """Review round 2, finding F1: a failed lookup never turns deferred reads into a zero."""
    env = Env()
    await env.registry.for_write("alpha")
    await env.registry.for_write("beta")
    env.registry._memory.pop("alpha")  # cold, as after a restart
    _read(env, _stamp(10, 2, 10), SHORT, times=3)
    _read(env, _stamp(10, 2, 20), SHORT, space="beta")  # bound: unaffected
    lookup = env.writer._registry.for_write
    failing = {"alpha"}

    async def transient(space):
        return None if space in failing else await lookup(space)  # metadata unreadable

    monkeypatch.setattr(env.writer._registry, "for_write", transient)
    env.clock.now = _stamp(10, 3, 0)
    await env.flush()
    failing.clear()  # storage recovers; the block rolls over without another read
    _read(env, _stamp(10, 6, 10), MID)
    env.clock.now = _stamp(10, 7, 0)
    await env.flush()
    alpha = (await _fine(env, _stamp(10, 8, 30)))["memory_reads"]
    assert alpha["reads"][53] is None and alpha["short"][53] is None  # unknown, never 0
    beta = (await _fine(env, _stamp(10, 8, 30), space_ids="beta"))["memory_reads"]
    assert beta["short"][53] == 1


async def test_memory_reads_of_an_evicted_block_counted_again_are_summed(monkeypatch):
    """Review round 1, finding 2: eviction never lets a later sample replace earlier counts."""
    from live_mem.core.analytics import writer as writer_module

    monkeypatch.setattr(writer_module, "USAGE_MAX_BLOCKS", 2)
    env = Env()
    for space in ("alpha", "beta", "gamma"):
        await env.registry.for_write(space)
    _read(env, _stamp(10, 2, 10), SHORT, times=3)
    env.writer.usage.add("alpha", (7, 0, 0, 0))  # work usage of the same block
    _read(env, _stamp(10, 2, 20), SHORT, space="beta")  # alpha's blocks are evicted
    _read(env, _stamp(10, 2, 30), SHORT, space="gamma")
    _read(env, _stamp(10, 2, 40), SHORT)  # alpha again, same block
    env.writer.usage.add("alpha", (5, 0, 0, 0))
    _read(env, _stamp(10, 2, 50), SHORT, space="beta")
    s = await _fine(env, _stamp(10, 5, 30), space_ids="alpha")
    assert s["memory_reads"]["short"][56] == 4 and s["work_usage"]["tokens"][56] == 12
    env.clock.now = _stamp(10, 3, 30)
    await env.flush()
    s = await _fine(env, _stamp(10, 8, 30), space_ids="alpha,beta,gamma")
    assert s["memory_reads"]["short"][53] == 7  # alpha 3 + 1, beta 2, gamma 1
    assert (await _fine(env, _stamp(10, 8, 30)))["work_usage"]["tokens"][53] == 12
    _read(env, _stamp(10, 5, 10), SHORT)  # the next block: nothing older stays held in memory
    assert env.writer.usage._retired == {}


async def test_memory_reads_pending_at_stop_are_written_and_a_later_read_is_a_drop():
    env = Env()
    await env.registry.for_write("alpha")
    _read(env, _stamp(10, 2, 10), LONG, times=3)
    await env.writer.stop()
    assert env.writer.usage.pending is False
    stored = [r for r in rec_records(env) if r.get("sample") == rec.READS_SAMPLE]
    assert stored and stored[-1]["long_2"] == 3  # exported by the final take, not dropped
    dropped = env.writer.dropped
    env.writer.usage.count_read("alpha", SHORT)
    assert env.writer.dropped == dropped + 1 and env.writer.usage.pending is False


async def test_memory_read_that_cannot_be_counted_makes_the_window_unknown(monkeypatch):
    env = Env()
    await env.registry.for_write("alpha")
    _read(env, _stamp(10, 2, 10), SHORT)

    def broken(space):
        raise RuntimeError("binding unavailable")

    monkeypatch.setattr(env.writer.registry, "binding", broken)
    _read(env, _stamp(10, 3, 10), SHORT)  # never raises to the read
    monkeypatch.undo()
    for read in ("buffer", "flushed"):  # before and after the drop is committed
        if read == "flushed":
            await env.flush()
        reads = (await _fine(env, _stamp(10, 5, 30)))["memory_reads"]
        assert all(v is None for v in reads["reads"]), read  # a lost read is never a short count


async def test_memory_reads_not_collected_by_an_older_writer_is_stated_not_zero():
    env = Env(collects=ALL - {"memory_reads"})
    s = await _fine(env, _stamp(10, 5, 30))
    assert s["memory_reads"] == {"collected": False, "reason": "not_collected",
                                 "tiers": ["short", "mid", "long"], "not_counted": ["portal"]}


async def test_an_older_reader_reads_the_history_with_reads_samples(monkeypatch):
    from live_mem.core.analytics import index as index_module, persistent

    env = Env()
    await env.registry.for_write("alpha")
    _read(env, _stamp(10, 5), SHORT, times=2)
    _use(env, _stamp(10, 5), (1, 1, 0, 0))
    assert env.writer.emit(rec.snapshot, space="alpha", as_of=_stamp(10, 5), sample="space",
                           gauges={"mid_files": 3})
    env.clock.now = _stamp(10, 6)
    await env.flush()
    for stored in rec_records(env):
        rec.parse_stored_record(stored)  # the envelope an older reader validates
    # An older reader knows neither the domain nor the sample code.
    older = rec.COLLECTION_DOMAINS - {"memory_reads"}
    monkeypatch.setattr(index_module, "COLLECTION_DOMAINS", older)
    monkeypatch.setattr(persistent, "COLLECTION_DOMAINS", older)
    monkeypatch.setattr(aggregate, "memory_reads_section", lambda *a: {"collected": False})
    index = AnalyticsIndex()
    await index.warm(env.storage, env.writer.registry.cache, env.clock)
    surface = ReadSurface(env.writer, index, catalog_inventory(env.storage, clock=env.clock), clock=env.clock)
    env.clock.now = _stamp(10, 7)
    s = await surface.summary(ADMIN, window="1h", space_ids="alpha")
    assert s["status"] in ("ok", "partial") and not s["errors"]
    assert s["work_usage"]["tokens"][57] == 2  # 10:05: the reads sample never replaced the usage block
    day = await surface.summary(ADMIN, window="24h", space_ids="alpha")
    assert day["backlog"]["mid_files"]["value"] == 3  # nor the space sample


def rec_records(env):
    from tests.analytics_history_support import records_of

    return records_of(env.storage)
