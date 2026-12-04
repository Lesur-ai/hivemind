# -*- coding: utf-8 -*-
"""Hourly summary worker: schedule, claims, provider calls, maintenance (#1456).

One worker per process, owned by the analytics lifecycle. Only completed UTC
hours inside a 24 h lookback are ever considered (no backfill). Durable
arbitration relies on the single Core lease and on create-once objects (#1827):
a revision fixes the source set, an attempt claim precedes every provider request
(at most two per revision across restarts), and the first outcome wins where the
provider honors ``If-None-Match``. Every await that could
cross a space lifecycle event is followed by a generation re-check before a
claim or a publication.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import uuid
from collections import Counter
from datetime import datetime, timedelta

from ..analytics.records import iso, parse_time, utc_now
from . import records as rec
from .capture import Capture, Source, capture_hour
from .prompt import OutputRejected, RESPONSE_SCHEMA, build_messages, validate
from .query import Unverifiable, resolve_sources
from .store import load_hour, create

logger = logging.getLogger("live_mem.hourly")

CYCLE_SECONDS = 300
SETTLE = timedelta(minutes=10)
LOOKBACK = timedelta(hours=24)
# Late sources are observed at two bounded checkpoints after the hour end:
# the first may accept the one revision, the last only counts (or uses a
# revision still unused). Arrivals after the lookback are never observed.
LATE_CHECKPOINTS = (timedelta(hours=6), timedelta(hours=23))
LATE_CHECK = LATE_CHECKPOINTS[0]
QUEUE_LIMIT = 256
REQUEST_TIMEOUT_SECONDS = 60
LEASE = timedelta(seconds=REQUEST_TIMEOUT_SECONDS + 120)
OUTPUT_TOKENS = 512
DAILY_REQUESTS = 32
DAILY_TOKENS = 200_000
PAUSE_BASE = timedelta(minutes=5)
PAUSE_MAX = timedelta(minutes=60)
MAINTENANCE_HOUR = 2
MAX_PREFIXES = 10_000
MAX_PURGE_OBJECTS = 5_000
MAX_SOURCE_PURGE_CHECKS = 200

# Transient provider conditions pause the whole worker; configuration-level
# ones pause longer. Either way the attempt is consumed and capped.
TRANSIENT = frozenset({"rate_limited", "timeout", "unavailable"})
CONFIGURATION = frozenset({"auth", "quota_exhausted", "unsupported"})
REVISION_TERMINAL = frozenset({"content_rejected", "invalid_request"})


def candidate_hours(now: datetime) -> list[datetime]:
    """Completed hours with ``H+1h+settle <= now`` and ``H+1h > now-24h``, oldest first."""

    hours, hour = [], rec.floor_hour(now - LOOKBACK)
    while hour + timedelta(hours=1) + SETTLE <= now:
        if hour + timedelta(hours=1) > now - LOOKBACK:
            hours.append(hour)
        hour += timedelta(hours=1)
    return hours


def due_checkpoint(now: datetime, hour: datetime) -> int:
    """0 before the first late checkpoint, then 1, then 2 after the last."""

    end = hour + timedelta(hours=1)
    return sum(1 for offset in LATE_CHECKPOINTS if now >= end + offset)


class HourlyWorker:
    def __init__(self, storage, registry, inventory, *, retention_days: int, trash_days,
                 enabled: bool = True, concurrency: int = 1, clock=utc_now, provider=None):
        self._storage = storage
        self._registry = registry
        self._inventory = inventory
        self._retention = retention_days
        self._trash_days = trash_days
        self._enabled = enabled
        self._gate = asyncio.Semaphore(concurrency)
        self._clock = clock
        self._provider_factory = provider or _configured_provider
        self._writer = secrets.token_hex(16)
        # (space, hour) -> (gen, lifecycle epoch, last checkpoint done)
        self._memory: dict[tuple[str, datetime], tuple[str, int, int]] = {}
        self._cursor = 0
        self._budget: dict[tuple[str, str], list[int]] = {}
        self._paused_until: datetime | None = None
        self._pauses = 0
        self._maintained: str | None = None
        self.counters: Counter = Counter()
        self.state = "starting" if enabled else "maintenance_only"

    # ── observability ────────────────────────────────────────────────────

    def status(self) -> dict:
        """Closed counters and state; never content, keys or provider text."""

        return {
            "state": self.state,
            "enabled": self._enabled,
            "paused_until": iso(self._paused_until) if self._paused_until else None,
            "last_maintenance_day": self._maintained,
            "counters": dict(sorted(self.counters.items())),
        }

    # ── loop ─────────────────────────────────────────────────────────────

    async def run(self) -> None:
        while True:
            try:
                await self.cycle()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.counters["cycle_failed"] += 1
                logger.warning("hourly: cycle failed (%s)", type(exc).__name__)
            await asyncio.sleep(CYCLE_SECONDS)

    async def cycle(self) -> None:
        now = self._clock()
        self.counters["cycles"] += 1
        if now.hour >= MAINTENANCE_HOUR and self._maintained != now.strftime("%Y%m%d"):
            await self.maintain(now)
            self._maintained = now.strftime("%Y%m%d")
        if not self._enabled:
            return
        if self._paused_until is not None and now < self._paused_until:
            self.state = "paused"
            return
        if self._provider() is None:
            self.state = "no_provider"
            return
        self.state = "running"
        self._forget(now)
        spaces = await self._inventory.spaces()
        hours = candidate_hours(now)
        pending = [(s, h) for s in sorted(spaces) if spaces[s] is not None
                   for h in hours if not self._done(s, h, now)]
        # Fair bound: settled work is excluded first, then the window rotates
        # across cycles so every eligible space-hour is reached.
        start = self._cursor % len(pending) if pending else 0
        jobs = (pending[start:] + pending[:start])[:QUEUE_LIMIT]
        self._cursor = start + len(jobs)
        self.counters["scheduled"] += len(jobs)
        self.counters["queue_overflow"] += len(pending) - len(jobs)
        await asyncio.gather(*(self._job(space_id, hour) for space_id, hour in jobs))

    async def _job(self, space_id: str, hour: datetime) -> None:
        async with self._gate:
            if self._paused_until is not None and self._clock() < self._paused_until:
                return
            try:
                await self.process(space_id, hour)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self.counters["hour_failed"] += 1
                logger.warning("hourly: hour skipped (%s)", type(exc).__name__)

    def _done(self, space_id: str, hour: datetime, now: datetime) -> bool:
        """Memory-only (no I/O): the hour finished its due checkpoint in this incarnation."""

        remembered = self._memory.get((space_id, hour))
        if remembered is None:
            return False
        epoch, gen = self._registry.binding(space_id)
        return (remembered[0] == gen and remembered[1] == epoch
                and remembered[2] >= due_checkpoint(now, hour))

    def _remember(self, space_id: str, hour: datetime, gen: str, epoch: int, done: int) -> None:
        self._memory[(space_id, hour)] = (gen, epoch, done)

    def _forget(self, now: datetime) -> None:
        """Bound process memory to the lookback and the current budget day."""

        oldest = rec.floor_hour(now - LOOKBACK)
        self._memory = {k: v for k, v in self._memory.items() if k[1] >= oldest}
        today = now.strftime("%Y%m%d")
        self._budget = {k: v for k, v in self._budget.items() if k[1] == today}

    def _provider(self):
        try:
            return self._provider_factory()
        except Exception:
            return None

    # ── one space-hour ───────────────────────────────────────────────────

    async def _current(self, space_id: str, gen: str, epoch: int) -> bool:
        if self._registry.lifecycle_epoch(space_id) != epoch:
            return False
        return await self._registry.for_write(space_id) == gen

    async def process(self, space_id: str, hour: datetime) -> None:
        now = self._clock()
        gen = await self._registry.for_write(space_id)
        if gen is None:
            self.counters["generation_unavailable"] += 1
            return
        epoch = self._registry.lifecycle_epoch(space_id)
        due = due_checkpoint(now, hour)
        remembered = self._memory.get((space_id, hour))
        if remembered is not None and remembered[:2] == (gen, epoch) and remembered[2] >= due:
            return
        state = await load_hour(self._storage, space_id, gen, hour)
        if state.invalid:
            # Never regenerate over an unreadable object: create-once keeps it.
            self.counters["hour_objects_invalid"] += state.invalid
        capture: Capture | None = None
        rev = state.latest()
        if rev is None:
            capture = await capture_hour(self._storage, space_id, hour)
            if not capture.sources:
                self.counters["empty_hours"] += 1
                self._remember(space_id, hour, gen, epoch, due)
                return
            if not await self._current(space_id, gen, epoch):
                return
            revision = await self._accept(space_id, gen, hour, 0, capture, now)
            if revision is None:
                return
            state.revisions[0], rev = revision, 0
        revision = state.revisions[rev]
        if rev not in state.outcomes:
            await self._attempt(space_id, gen, hour, rev, revision, state, capture, epoch)
            return
        if due == 0:
            self._remember(space_id, hour, gen, epoch, 0)
            return
        if capture is None:
            capture = await capture_hour(self._storage, space_id, hour)
        new = capture.seen - set(revision["seen"])
        same_sources = rec.source_set_digest([s.ref for s in capture.sources]) == revision["source_set"]
        if new and capture.sources:
            # A revision only when the summarized sources change; additions
            # beyond the source bound are counted, never regenerated.
            if rev + 1 < rec.MAX_REVISIONS and not same_sources:
                if await self._current(space_id, gen, epoch):
                    await self._accept(space_id, gen, hour, rev + 1, capture, now)
                    self.counters["late_revisions"] += 1
                return
            if due not in state.late and await self._current(space_id, gen, epoch):
                document = self._doc("late", space_id, gen, hour, rev=rev, checkpoint=due, count=len(new),
                                     observed_at=iso(now))
                await create(self._storage, rec.late_key(space_id, gen, hour, due), document,
                             kind="late", space_id=space_id, gen=gen, hour=hour)
                self.counters["late_sources_unsummarized"] += len(new)
        self._remember(space_id, hour, gen, epoch, due)

    @staticmethod
    def _doc(kind: str, space_id: str, gen: str, hour: datetime, **fields) -> dict:
        return {"v": rec.SCHEMA_VERSION, "kind": kind, "space": space_id, "gen": gen,
                "hour": iso(hour), **fields}

    async def _accept(self, space_id, gen, hour, rev, capture: Capture, now) -> dict | None:
        refs = [source.ref for source in capture.sources]
        document = self._doc(
            "revision", space_id, gen, hour, rev=rev, prompt=rec.PROMPT_VERSION,
            source_set=rec.source_set_digest(refs), sources=refs, seen=sorted(capture.seen),
            coverage=capture.coverage(), captured_at=iso(now))
        created, stored = await create(self._storage, rec.revision_key(space_id, gen, hour, rev),
                                       document, kind="revision", space_id=space_id, gen=gen,
                                       hour=hour, rev=rev)
        self.counters["revisions_accepted" if created else "revisions_adopted"] += 1
        return stored

    def _bodies(self, revision: dict, capture: Capture | None) -> list | None:
        if capture is None:
            return None
        by_identity = {(s.ref["key"], s.ref["sha256"]): s for s in capture.sources}
        bodies = [by_identity.get((r["key"], r["sha256"])) for r in revision["sources"]]
        if any(b is None for b in bodies):
            return None
        return [Source(dict(r), b.body, b.truncated) for r, b in zip(revision["sources"], bodies)]

    def _budget_ok(self, space_id: str, now: datetime) -> bool:
        spent = self._budget.setdefault((space_id, now.strftime("%Y%m%d")), [0, 0])
        return spent[0] < DAILY_REQUESTS and spent[1] < DAILY_TOKENS

    def _pause(self, now: datetime, *, long: bool = False) -> None:
        self._pauses += 1
        delay = PAUSE_MAX if long else min(PAUSE_BASE * 2 ** (self._pauses - 1), PAUSE_MAX)
        self._paused_until = now + delay
        self.state = "paused"

    async def _finish(self, space_id, gen, hour, rev, revision, epoch, *, attempts, **fields) -> None:
        if not await self._current(space_id, gen, epoch):
            self.counters["publication_abandoned"] += 1
            return
        document = self._doc("outcome", space_id, gen, hour, rev=rev, attempts=attempts,
                             source_set=revision["source_set"], finished_at=iso(self._clock()),
                             **fields)
        created, _ = await create(self._storage, rec.outcome_key(space_id, gen, hour, rev), document,
                                  kind="outcome", space_id=space_id, gen=gen, hour=hour, rev=rev)
        self.counters[f"outcome_{fields['status']}" if created else "outcome_adopted"] += 1

    async def _attempt(self, space_id, gen, hour, rev, revision, state, capture, epoch) -> None:
        now = self._clock()
        previous = max((n for (r, n) in state.attempts if r == rev), default=0)
        if previous:
            if now < parse_time(state.attempts[(rev, previous)]["lease_until"]):
                self.counters["claim_leased"] += 1
                return
            if previous >= rec.MAX_ATTEMPTS:
                await self._finish(space_id, gen, hour, rev, revision, epoch, attempts=previous,
                                   status="failed", category="attempts_exhausted")
                return
        if not self._budget_ok(space_id, now):
            self.counters["budget_exhausted"] += 1
            return
        provider = self._provider()
        if provider is None:
            self.state = "no_provider"
            return
        sources = self._bodies(revision, capture)
        if sources is None:
            sources = self._bodies(revision, await capture_hour(self._storage, space_id, hour))
        if sources is None:
            await self._finish(space_id, gen, hour, rev, revision, epoch, attempts=previous,
                               status="failed", category="source_unavailable")
            return
        attempt = previous + 1
        claim = self._doc("attempt", space_id, gen, hour, rev=rev, attempt=attempt,
                          claimed_at=iso(now), lease_until=iso(now + LEASE), writer=self._writer)
        if not await self._current(space_id, gen, epoch):
            return
        won, _ = await create(self._storage, rec.attempt_key(space_id, gen, hour, rev, attempt), claim,
                              kind="attempt", space_id=space_id, gen=gen, hour=hour, rev=rev)
        if not won:
            self.counters["claim_lost"] += 1
            return
        await self._call(space_id, gen, hour, rev, revision, sources, attempt, provider, epoch)

    async def _call(self, space_id, gen, hour, rev, revision, sources, attempt, provider, epoch):
        from hivemind_inference.errors import InferenceError
        from hivemind_inference.records import ChatMessage, ChatRequest

        nonce = uuid.uuid4().hex
        messages = build_messages(sources, hour, nonce)
        profile = provider.profile
        budget = min(OUTPUT_TOKENS, profile.max_output_tokens)
        estimate = sum(len(m["content"]) for m in messages) // 4
        if estimate + budget >= profile.context_window:
            await self._finish(space_id, gen, hour, rev, revision, epoch, attempts=attempt,
                               status="failed", category="invalid_request")
            return
        spent = self._budget.setdefault((space_id, self._clock().strftime("%Y%m%d")), [0, 0])
        spent[0] += 1
        self.counters["provider_requests"] += 1
        request = ChatRequest(
            messages=tuple(ChatMessage(role=m["role"], content=m["content"]) for m in messages),
            timeout_seconds=REQUEST_TIMEOUT_SECONDS, max_output_tokens=budget,
            correlation_id=nonce, response_schema_json=RESPONSE_SCHEMA)
        from ..analytics.activity import observe_usage
        try:
            result = await provider.complete(request)
        except BaseException as error:
            # Its cost is unknown, so its minute reports no tokens (#2170).
            observe_usage(space=space_id, failed=True)
            if not isinstance(error, InferenceError):
                raise
            spent[1] += estimate
            self.counters[f"provider_{error.category}"] += 1
            category = error.category
            if category in TRANSIENT or category in CONFIGURATION:
                self._pause(self._clock(), long=category in CONFIGURATION)
            if category in REVISION_TERMINAL or attempt >= rec.MAX_ATTEMPTS:
                await self._finish(space_id, gen, hour, rev, revision, epoch, attempts=attempt,
                                   status="failed", category=category)
            return
        observe_usage(result, space=space_id)
        usage = {"input_tokens": result.input_tokens, "output_tokens": result.output_tokens}
        spent[1] += result.total_tokens if result.total_tokens is not None else estimate + budget
        self._pauses = 0
        try:
            if result.finish_reason != "stop":
                raise OutputRejected("finish_not_stop")
            title, sentences = validate(result.text, sources, nonce)
        except OutputRejected as rejection:
            self.counters["output_rejected"] += 1
            logger.warning("hourly: output rejected (%s)", rejection)
            if attempt >= rec.MAX_ATTEMPTS:
                await self._finish(space_id, gen, hour, rev, revision, epoch, attempts=attempt,
                                   status="failed", category="invalid_output")
            return
        cited = sorted({i for s in sentences for i in s["sources"]})
        contributors = sorted({sources[i].ref["agent"] for i in cited if sources[i].ref["agent"]})
        await self._finish(space_id, gen, hour, rev, revision, epoch, attempts=attempt,
                           status="summary", title=title, sentences=sentences,
                           contributors=contributors, usage=usage, prompt=rec.PROMPT_VERSION,
                           model=result.configured_model)

    # ── daily maintenance ────────────────────────────────────────────────

    async def maintain(self, now: datetime) -> None:
        """Delete only on positive evidence: closed/superseded generation, age,
        or a source proven missing or expired after the lookback."""

        try:
            spaces = await self._storage.list_prefixes(rec.HOURS_PREFIX, max_prefixes=MAX_PREFIXES)
        except Exception as exc:
            self.counters["maintenance_skipped"] += 1
            logger.warning("hourly: maintenance listing failed (%s)", type(exc).__name__)
            return
        cutoff = (rec.floor_hour(now) - timedelta(days=self._retention)).strftime("%Y%m%d")
        checks = 0
        # Rotate the starting space daily so the bounded source checks reach
        # every space over successive runs.
        spaces = sorted(spaces)
        start = now.toordinal() % len(spaces) if spaces else 0
        for space_dir in spaces[start:] + spaces[:start]:
            space_id = space_dir[len(rec.HOURS_PREFIX):].rstrip("/")
            try:
                gens = await self._storage.list_prefixes(space_dir, max_prefixes=MAX_PREFIXES)
                open_gen, conclusive = await self._registry.open_generation(space_id)
                for gen_dir in sorted(gens):
                    gen = gen_dir[len(space_dir):].rstrip("/")
                    if conclusive and gen != open_gen:
                        await self._purge(gen_dir, "generation")
                        continue
                    days = await self._storage.list_prefixes(gen_dir, max_prefixes=MAX_PREFIXES)
                    for day_dir in sorted(days):
                        day = day_dir[len(gen_dir):].rstrip("/")
                        if len(day) == 8 and day.isdigit() and day < cutoff:
                            await self._purge(day_dir, "retention")
                        elif gen == open_gen and checks < MAX_SOURCE_PURGE_CHECKS:
                            checks += await self._purge_lost_sources(space_id, gen, day_dir, now)
            except Exception as exc:
                self.counters["maintenance_skipped"] += 1
                logger.warning("hourly: space maintenance skipped (%s)", type(exc).__name__)

    async def _purge(self, prefix: str, reason: str) -> None:
        rows = await self._storage.list_objects(prefix, max_keys=MAX_PURGE_OBJECTS)
        for row in rows:
            await self._storage.delete(row["Key"])
        self.counters[f"purged_{reason}"] += len(rows)

    async def _purge_lost_sources(self, space_id, gen, day_dir, now) -> int:
        from .query import load_day

        day = day_dir.rstrip("/").rsplit("/", 1)[-1]
        checks = 0
        for hour, slot in sorted((await load_day(self._storage, space_id, gen, day)).items()):
            if hour + timedelta(hours=1) > now - LOOKBACK - LATE_CHECK:
                continue  # still schedulable: never race the worker
            for document in slot["revisions"].values():
                checks += 1
                try:
                    states = await resolve_sources(self._storage, space_id, hour, document["sources"],
                                                   now=now, trash_days=self._trash_days())
                except Unverifiable:
                    continue
                if any(s in ("missing", "expired") for s in states):
                    await self._purge(rec.hour_prefix(space_id, gen, hour), "source")
                    break
        return checks


def _configured_provider():
    from ..inference_runtime import get_inference_runtime

    runtime = get_inference_runtime()
    if runtime.config.chat is None:
        return None
    return runtime.chat_provider()
