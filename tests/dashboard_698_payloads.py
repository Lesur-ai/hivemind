"""Deterministic analytics payloads for the statistical Dashboard (#698).

The browser tests of the Dashboard consume real answers of the delivered read
surface (#697): a seeded 53-day workload is recorded through the real writer,
index and aggregator, then ``space_activity_summary`` and
``space_activity_operations`` are read for an administrator and a scoped
caller. Nothing here is a production measure: the data are synthetic fixtures
and carry no content of any space.

Regenerate the committed file with::

    uv run --no-sync python -m tests.dashboard_698_payloads

``tests/test_dashboard_698_payloads.py`` fails when the committed file drifts
from this generator or from the live response shapes.
"""

from __future__ import annotations

import asyncio
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

from live_mem.core.analytics import records as rec
from live_mem.core.analytics.index import AnalyticsIndex
from live_mem.core.analytics.read import ReadSurface
from tests.analytics_history_support import Clock, MemorySpool, make_space, catalog_inventory, make_writer
from tests.test_analytics_read import ADMIN, Storage, reader

OUTPUT = Path(__file__).parent / "e2e" / "fixtures" / "dashboard-698-payloads.json"
NOW = datetime(2026, 10, 12, 10, 5, 1, tzinfo=timezone.utc)
START = datetime(2026, 8, 20, 0, 0, 0, tzinfo=timezone.utc)
STEP = timedelta(minutes=15)
OUTAGE = (datetime(2026, 10, 8, 2, 0, tzinfo=timezone.utc), datetime(2026, 10, 8, 5, 30, tzinfo=timezone.utc))
SPACES = {
    "billing-api": 9, "acme-webapp": 6, "docs-portal": 4, "mobile-app": 4, "design-system": 3,
    "infra": 2, "research": 2, "support-bot": 3, "data-lake": 2, "ops-lesur": 3, "qa-lab": 1, "legal": 1,
}
SCOPED = ("billing-api", "docs-portal", "infra")
AGENTS = ("claude-code", "codex-cli", "review-bot", "ops-agent")
CATEGORIES = ("decision", "progress", "observation", "todo", "issue")


def _times(rng: random.Random):
    """Business events of every space over the workload, sorted by time."""

    events = []
    day = START
    while day < NOW:
        weekend = day.weekday() >= 5
        for space, weight in SPACES.items():
            volume = max(0, int(rng.gauss(weight * (0.4 if weekend else 1.0), weight * 0.35)))
            for i in range(volume * 6):
                at = day + timedelta(minutes=rng.randrange(7 * 60, 21 * 60))
                if at < NOW - timedelta(minutes=10):
                    events.append((at, "note", space, f"{space}-{int(at.timestamp())}-{i}"))
            for i in range(volume):
                started = day + timedelta(minutes=rng.randrange(8 * 60, 22 * 60), seconds=rng.randrange(60))
                events.append((started, "consolidation", space, f"c-{space}-{int(started.timestamp())}"))
            if rng.random() < 0.18 * weight / 4:
                at = day + timedelta(minutes=rng.randrange(6 * 60, 20 * 60))
                events.append((at, "document", space, f"d-{space}-{int(at.timestamp())}"))
            if rng.random() < 0.2:
                at = day + timedelta(minutes=rng.randrange(6 * 60, 20 * 60))
                events.append((at, "archive", space, f"a-{space}-{int(at.timestamp())}"))
            if rng.random() < 0.05:
                at = day + timedelta(minutes=rng.randrange(6 * 60, 20 * 60))
                events.append((at, "manual_compaction", space, f"compact_{space}_{int(at.timestamp())}"))
        day += timedelta(days=1)
    events.sort(key=lambda event: (event[0], event[2], event[1]))
    return events


def _revisions(rng: random.Random, event):
    """Time-ordered ``(time, builder kwargs)`` revisions of one business event."""

    at, kind, space, ident = event
    out = []
    if kind == "note":
        out.append((at, rec.admission, dict(space=space, note_key=ident, admitted_at=at, size=rng.randrange(180, 2600),
                                            agent=rng.choice(AGENTS), category=rng.choice(CATEGORIES))))
        return out
    queued = at - timedelta(seconds=rng.randrange(2, 90))
    if kind == "consolidation":
        run = rng.lognormvariate(4.6, 0.9)
        roll = rng.random()
        state = ("succeeded" if roll < 0.86 else "partial" if roll < 0.91 else "failed" if roll < 0.96
                 else "cancelled" if roll < 0.98 else "no_action")
        total = rng.randrange(3, 60)
        done = 0 if state in ("failed", "cancelled", "no_action") else total - (rng.randrange(1, 4) if state == "partial" else 0)
        measures = {"notes_total": 0 if state == "no_action" else total, "notes_processed": done,
                    "notes_discarded_count": rng.randrange(0, 3) if done else 0,
                    "batches_total": max(1, total // 8), "batches_completed": max(0, done // 8)}
        if rng.random() < 0.7:
            measures.update(llm_prompt_tokens=done * 420, llm_completion_tokens=done * 95)
        finished = at + timedelta(seconds=run)
        common = dict(space=space, family="consolidation", op=ident, requested_by=rng.choice(AGENTS), channel="mcp")
        error = {"failed": "consolidation_failed", "partial": "consolidation_failed", "cancelled": "consolidation_cancelled"}.get(state)
        out += [(queued, rec.operation, dict(common, rev=0, state="queued", queued_at=queued)),
                (at, rec.operation, dict(common, rev=1, state="running", queued_at=queued, started_at=at)),
                (finished, rec.operation, dict(common, rev=2, state=state, queued_at=queued, started_at=at, finished_at=finished,
                                               error=error, attempts=1 + (state == "partial"), measures=measures))]
        if state in ("succeeded", "partial") and rng.random() < 0.45:
            before = rng.randrange(40_000, 400_000)
            ratio = rng.uniform(-0.04, 0.55)
            comp_state = "succeeded" if rng.random() < 0.9 else "partial"
            comp_at = finished + timedelta(seconds=2)
            comp_done = comp_at + timedelta(seconds=rng.randrange(8, 120))
            out += [(comp_at, rec.operation, dict(space=space, family="compaction", op=f"{ident}:compact", rev=1, state="running",
                                                  origin="automatic", parent=ident, queued_at=comp_at, started_at=comp_at)),
                    (comp_done, rec.operation, dict(space=space, family="compaction", op=f"{ident}:compact", rev=2, state=comp_state,
                                                    origin="automatic", parent=ident, queued_at=comp_at, started_at=comp_at,
                                                    finished_at=comp_done,
                                                    measures={"files_examined": rng.randrange(4, 30), "files_over_limit": rng.randrange(1, 6),
                                                              "files_compacted": rng.randrange(1, 5),
                                                              "compacted_bytes_before": before,
                                                              "compacted_bytes_after": int(before * (1 - ratio)),
                                                              "bank_bytes_before": before * 4, "bank_bytes_after": int(before * 4 * (1 - ratio / 3))}))]
        return out
    if kind == "manual_compaction":
        done = at + timedelta(seconds=rng.randrange(20, 400))
        before = rng.randrange(80_000, 600_000)
        return [(at, rec.operation, dict(space=space, family="compaction", op=ident, rev=1, state="running", origin="manual",
                                         requested_by="operator", channel="portal", queued_at=at, started_at=at)),
                (done, rec.operation, dict(space=space, family="compaction", op=ident, rev=2, state="succeeded", origin="manual",
                                           requested_by="operator", channel="portal", queued_at=at, started_at=at, finished_at=done,
                                           measures={"files_examined": 18, "files_over_limit": 3, "files_compacted": 3,
                                                     "compacted_bytes_before": before, "compacted_bytes_after": int(before * 0.62)}))]
    if kind == "document":
        run = rng.lognormvariate(4.2, 0.8)
        roll = rng.random()
        state = "succeeded" if roll < 0.82 else "failed" if roll < 0.9 else "skipped" if roll < 0.96 else "cancelled"
        finished = at + timedelta(seconds=run)
        dest = "dest-a1" if space in ("billing-api", "docs-portal", "infra") else "dest-b2"
        measures = {"documents_submitted": rng.randrange(1, 5), "bytes_submitted": rng.randrange(8_000, 900_000)}
        if state == "succeeded":
            measures.update(created_entities=rng.randrange(4, 140), created_relations=rng.randrange(2, 260))
        common = dict(space=space, family="long_document", op=f"{dest}:{ident}", destination=dest, channel="mcp")
        return [(queued, rec.operation, dict(common, rev=0, state="queued", queued_at=queued)),
                (finished, rec.operation, dict(common, rev=2, state=state, queued_at=queued, started_at=at, finished_at=finished,
                                               error="submission_refused" if state == "failed" else None, measures=measures))]
    if kind == "archive":
        run = rng.lognormvariate(4.8, 1.0)
        roll = rng.random()
        state = "succeeded" if roll < 0.8 else "failed" if roll < 0.9 else "unknown"
        finished = at + timedelta(seconds=run)
        common = dict(space=space, family="long_archive", op=ident, destination="dest-a1")
        return [(queued, rec.operation, dict(common, rev=0, state="queued", queued_at=queued)),
                (finished, rec.operation, dict(common, rev=2, state=state, queued_at=queued, started_at=at, finished_at=finished,
                                               error="projection_unavailable" if state == "failed" else "graph_history_lost" if state == "unknown" else None,
                                               attempts=1 + (state == "failed") * 2,
                                               measures={"documents": rng.randrange(1, 8), "bytes": rng.randrange(20_000, 700_000),
                                                         "failed_passes": 2 if state == "failed" else 0}))]
    raise AssertionError(kind)


def _snapshots(rng: random.Random, writer, at: datetime):
    for space, weight in SPACES.items():
        pending = rng.randrange(0, 12 + weight * 12)
        writer.emit(rec.snapshot, as_of=at, space=space, gauges=dict(
            short_pending=pending, short_bytes=pending * rng.randrange(300, 1400), oldest_pending_at=rec.iso(at - timedelta(hours=rng.randrange(1, 70))),
            mid_files=rng.randrange(6, 60), mid_bytes=rng.randrange(40_000, 2_400_000), short_available=True, mid_available=True,
            archive_available=True, archive_pending=rng.randrange(0, 3), archive_oldest_at=rec.iso(at - timedelta(hours=rng.randrange(1, 40))),
            archive_blocked=0, archive_retrying=rng.randrange(0, 2)))
    for destination, scale in (("dest-a1", 3), ("dest-b2", 1)):
        writer.emit(rec.snapshot, as_of=at, destination=destination, gauges=dict(
            documents=120 * scale + rng.randrange(0, 9), entities=4_100 * scale + rng.randrange(0, 90), relations=7_300 * scale + rng.randrange(0, 200)))


async def build() -> dict:
    rng = random.Random(698)
    storage, clock = Storage(), Clock(START)
    for space in SPACES:
        make_space(storage, space, created_at="2026-08-01T00:00:00+00:00")
    probes = {}

    async def ok():
        return {"status": "ok"}

    async def degraded():
        return {"status": "degraded"}

    from live_mem.core.analytics.generations import GenerationRegistry
    from live_mem.core.analytics.store import MutableObjectCache
    from live_mem.core.analytics.writer import AnalyticsWriter

    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    probes = {"s3": ok, "inference": degraded}
    index = AnalyticsIndex()
    index.ready = True

    spool = MemorySpool()  # one instance volume across simulated restarts

    def new_writer():
        writer = AnalyticsWriter(storage, registry, clock=clock, health_probes=probes, collects=rec.COLLECTION_DOMAINS,
                                 spool=spool)
        writer.index = index
        return writer

    writer = new_writer()

    pending = sorted((time, order, builder, fields) for order, (time, builder, fields) in enumerate(
        revision for event in _times(rng) for revision in _revisions(rng, event)
    ))
    # Active work at the end: two running consolidations, three queued, one manual compaction running.
    def active(space, ident, state, seconds, family="consolidation", **extra):
        started = NOW - timedelta(seconds=seconds)
        fields = dict(space=space, family=family, op=ident, rev=1 if state == "running" else 0, state=state,
                      queued_at=started - timedelta(seconds=20), channel="portal", requested_by="operator", **extra)
        if state == "running":
            fields["started_at"] = started
        return (started - timedelta(seconds=20), rec.operation, fields)

    tail = [active("billing-api", "c-billing-api-live", "running", 140), active("design-system", "c-design-system-live", "running", 45),
            active("acme-webapp", "c-acme-webapp-q1", "queued", 30), active("billing-api", "c-billing-api-q2", "queued", 25),
            active("docs-portal", "c-docs-portal-q3", "queued", 20),
            active("infra", "compact_infra_live", "running", 70, family="compaction", origin="manual")]
    pending = [(t, i, b, f) for i, (t, b, f) in enumerate(sorted(tail))] + pending
    pending.sort(key=lambda item: (item[0], item[1]))
    cursor = 0
    steps = int((NOW - START) / STEP)
    restarted = False

    def drain(now):
        nonlocal cursor
        while cursor < len(pending) and pending[cursor][0] <= now:
            time, _, builder, fields = pending[cursor]
            cursor += 1
            if not OUTAGE[0] <= time < OUTAGE[1]:
                writer.emit(builder, **fields)

    for step in range(steps + 1):
        now = min(NOW, START + step * STEP)
        clock.now = now
        if OUTAGE[0] <= now < OUTAGE[1]:
            continue
        if now >= OUTAGE[1] and not restarted:
            # The server was down: a new writer (a restart) leaves a real coverage gap.
            writer = new_writer()
            restarted = True
        drain(now)
        if now.minute == 0:
            await writer.sample_health()
            for path, share in (("/mcp", 40), ("/api/tool", 25), ("/health", 8), ("/static", 12)):
                for _ in range(share):
                    writer.observe_http(path, 500 if rng.random() < 0.004 else 404 if rng.random() < 0.01 else 200, rng.uniform(4, 380))
        if now.minute == 0 and (now.hour % 6 == 0 or now >= NOW - timedelta(hours=6)):
            _snapshots(rng, writer, now - timedelta(minutes=2))
        await writer.flush_if_due()
    # Visibility is strict (recorded before the read's as_of): the live tail is recorded just before NOW.
    clock.now = NOW - timedelta(seconds=1)
    drain(clock.now)
    await writer.flush_if_due()
    clock.now = NOW
    surface = ReadSurface(writer, index, catalog_inventory(storage, clock=clock), clock=clock)
    scoped = reader(*SCOPED)

    def summary(token, window, outcomes=""):
        return surface.summary(token, window=window, outcomes=outcomes)

    out = {"now": NOW.isoformat(), "spaces": sorted(SPACES), "scoped_spaces": list(SCOPED)}
    for window in ("24h", "7d", "30d"):
        out[f"summary_admin_{window}"] = await summary(ADMIN, window)
        out[f"summary_executed_{window}"] = await summary(ADMIN, window, "succeeded,partial,failed")
    single = await surface.summary(ADMIN, window="24h", space_ids="infra", outcomes="succeeded,partial,failed")
    out["summary_infra_24h"] = single
    out["summary_empty_7d"] = await surface.summary(reader(), window="7d", outcomes="succeeded,partial,failed")
    seven = await surface.summary(ADMIN, window="7d", space_ids="infra", outcomes="succeeded,partial,failed")
    out["summary_infra_7d"] = seven
    out["operations_infra_terminal_7d"] = await surface.operations(
        ADMIN, window="7d", space_ids="infra", families="consolidation",
        outcomes=",".join(sorted(rec.TERMINAL_STATES)), limit=100)
    out["summary_scoped_7d"] = await summary(scoped, "7d")
    page1 = await surface.operations(ADMIN, window="7d", limit=25)
    page2 = await surface.operations(ADMIN, window="7d", limit=25, cursor=page1["next_cursor"])
    out["operations_admin_7d_page1"] = page1
    out["operations_admin_7d_page2"] = page2
    out["operations_active"] = await surface.operations(
        ADMIN, window="24h", families="consolidation,compaction", outcomes="blocked,queued,running", limit=100)
    out["operations_scoped_7d_page1"] = await surface.operations(scoped, window="7d", limit=25)
    # The opaque cursors are process-keyed: fixtures name them, the UI never parses them.
    for key, name in (("operations_admin_7d_page1", "cursor-admin-7d-page-2"), ("operations_admin_7d_page2", "cursor-admin-7d-page-3"),
                      ("operations_scoped_7d_page1", "cursor-scoped-7d-page-2")):
        if out[key].get("next_cursor"):
            out[key]["next_cursor"] = name
    return out


def main() -> None:
    payloads = asyncio.run(build())
    OUTPUT.write_text(json.dumps(payloads, indent=1, sort_keys=True, default=str) + "\n", encoding="utf-8")
    print(f"wrote {OUTPUT} ({OUTPUT.stat().st_size} bytes)")


if __name__ == "__main__":
    main()
