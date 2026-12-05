# -*- coding: utf-8 -*-
"""Pure aggregation of the analytics read surface (contract §3, §4, §7).

Everything here works on an :class:`~.index.IndexView` already restricted to
the caller's authorized spaces and verified generations: filtering precedes
every aggregation, ranking, matrix, distribution and comparison (§8). No I/O,
no shared mutable state: the functions run in a worker thread.

Missing is not zero (§3.12): a family whose collection did not run in the
window is ``null`` with ``reason: "not_collected"``; a measure no operation
reported is ``null``; a zero denominator yields a ``null`` ratio.
"""

from __future__ import annotations

import bisect
import heapq
import json
import math
import time
from uuid import UUID
from collections import Counter
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from functools import cached_property
from types import SimpleNamespace

from . import records as rec
from . import home
from .coverage import (Coverage, LiveWriter, complete_segments, compute_coverage, compact_segment,
                       S_WRITER, S_START, S_END, _merge)
from .durable_activity import FAMILIES as MAINTENANCE_FAMILIES
from .index import (
    HOUR, OpRow, at, effective, merge_admission, merge_operation, merge_snapshot, prefix_fold, ts,
    META, OP, REV, LAYOUT, HISTORY, M_SPACE, M_GEN, M_FAMILY, M_STATE, M_WRITER,
    M_ORIGIN, M_CHANNEL, M_REQUESTED_BY, M_PARENT, M_ERROR, M_REASON, M_ATTEMPTS,
    M_DESTINATION, T_RECORDED, T_QUEUED, T_STARTED, T_FINISHED,
    row_time, row_terminal, row_key, measure_get, row_measures, replace_row,
    PartitionView,
)
from .records import ACTIVE_STATES, IN_PROCESS_FAMILIES, TERMINAL_STATES
from .store import DayLoad

FAMILIES = ("short", "consolidation", "compaction", "long_document", "long_archive")
OP_FAMILIES = FAMILIES[1:]
OUTCOMES = tuple(sorted(TERMINAL_STATES)) + tuple(sorted(ACTIVE_STATES))
EXECUTED = ("succeeded", "partial", "failed")
DURATION_EDGES_S = (0, 30, 60, 120, 300, 600, 900, 1800, 3600)
COMPARE_COVERAGE = 0.95
RANK_LIMIT = 20
MATRIX_LIMIT = 25
GAP_LIMIT = 100
UNVERIFIED_LIMIT = 100
DESTINATION_LIMIT = 50
PATH_LIMIT = 64
# Per-agent minute series of the one-hour window (#2158): the busiest identified agents, the rest counted.
AGENT_SERIES_LIMIT = 32
DEPENDENCY_LIMIT = 16
MAX_RESPONSE_BYTES = 64 * 1024
GAUGE_GROUPS = {
    "short": ("short_pending", "short_bytes", "oldest_pending_at"),
    "mid": ("mid_files", "mid_bytes"),
    "archive": ("archive_pending", "archive_oldest_at", "archive_blocked", "archive_retrying"),
}
_OLDEST = {"oldest_pending_at", "archive_oldest_at"}


@dataclass
class Request:
    """Everything a computation needs, already authorized and normalized."""

    as_of: datetime
    start: datetime
    end: datetime
    step: timedelta
    length: timedelta
    window: str
    buckets: int
    families: tuple
    outcomes: frozenset
    rank_by: str
    compare: bool
    admin: bool
    partitions: dict  # space -> verified generation (served history)
    spaces: list  # authorized spaces, sorted
    retained_from: datetime
    live: LiveWriter | None
    live_collects: frozenset
    pending: dict  # scope -> pending records
    buffer: list = field(default_factory=list)
    service_state: dict = field(default_factory=dict)
    maintenance: list = field(default_factory=list)
    maintenance_unavailable: bool = False
    maintenance_gaps: tuple = ()
    maintenance_unverified: bool = False
    # #2170: worker job usage minutes, their unknown spans, and when each
    # space's generation started collecting (no usage is known before).
    usage: tuple = ()
    usage_unknown: tuple = ()
    usage_starts: dict = field(default_factory=dict)
    # #2171: drops the writer has not committed yet (scope -> count), taken
    # with the buffer: a read that could not be counted is never a short count.
    live_dropped: dict = field(default_factory=dict)
    # #3382: agent UUID bytes -> the agent's current name for this caller (``None``: none can be read). It
    # replaces the label stored with the notes in every agent row; an agent it lacks keeps that label.
    agent_names: dict | None = None

    def agent_name(self, ident, stored):
        """The current name of an agent of this answer, else the label stored with its notes."""
        return (self.agent_names or {}).get(ident) or stored

    @cached_property
    def start_s(self):
        return self.start.timestamp()

    @cached_property
    def end_s(self):
        return self.end.timestamp()

    @cached_property
    def step_s(self):
        return self.step.total_seconds()


# ── shared helpers ────────────────────────────────────────────────────
def ratio(numerator, denominator) -> dict:
    value = None if not denominator else round(numerator / denominator, 6)
    return {"value": value, "numerator": numerator, "denominator": denominator}


def quantiles(values: list) -> dict:
    """Exact nearest-rank quantiles (rank ``ceil(q·n)``) with ``n`` (§3.6)."""

    values = sorted(values)
    n = len(values)

    def rank(q):
        return round(values[max(0, math.ceil(q * n) - 1)], 3) if n else None

    return {"p50": rank(0.5), "p95": rank(0.95), "max": rank(1.0), "n": n}


def overlay(view, buffer: list, writer_id: str, partitions: dict) -> None:
    """Fold buffered records whose generation was known at append (decision 1).

    Works on the view's own copies; shared index values are only replaced.
    """

    seen = set()
    for raw in buffer:
        space = raw.get("space")
        bind = raw.get("_bind")
        gen = bind[1] if isinstance(bind, tuple) and len(bind) == 2 else None
        if space is None or gen is None or partitions.get(space) != gen:
            continue
        try:
            record = rec.finalize(raw, writer=writer_id, gen=gen)
        except Exception:
            continue
        partition, kind = (space, gen), record["kind"]
        if kind == "operation":
            row = OpRow(record)
            if row_time(row, T_RECORDED) is not None:
                merge_operation(view.ops.setdefault(partition, {}), row)
        elif kind == "admission":
            admitted = ts(record.get("admitted_at"))
            if admitted is None or record["id"] in seen or view.admission_seen(admitted, record["id"]):
                continue
            seen.add(record["id"])
            if merge_admission(
                view.admissions.setdefault(partition, {}),
                view.entries.setdefault(partition, {}),
                record,
            ) is not None:
                view.last_admitted[partition] = max(view.last_admitted.get(partition, 0.0), admitted)
        elif kind == "snapshot":
            merge_snapshot(view.snapshots.setdefault(partition, {}), record)
            if "archive_inventory_available" in record:
                target = view.sources.setdefault(partition, {}).setdefault("long_archive_backlog", {})
                merge_snapshot(target, record)


def _proven_segments(view):
    if not hasattr(view, "_proven_segments"):
        view._proven_segments = list(map(compact_segment,
            complete_segments([SimpleNamespace(segments=view.segments)])))
    return view._proven_segments


def resolve(view, req: Request) -> list:
    """Operation revisions visible at ``as_of`` with restart classification."""

    as_of = req.as_of.timestamp()
    live_id = req.live.writer if req.live else None
    ends = {}
    for s in _proven_segments(view):
        if s[S_WRITER] not in ends or s[S_END] > ends[s[S_WRITER]]:
            ends[s[S_WRITER]] = s[S_END]
    rows = []
    for position, (space, gen) in enumerate(req.partitions.items()):
        # A short worker wait grants the event-loop thread a scheduling turn.
        if position % 16 == 0:
            time.sleep(.001)
        for row in view.ops.get((space, gen), {}).values():
            row = effective(row, as_of)
            if row is None:
                continue
            if row[META][M_STATE] in ACTIVE_STATES and row[META][M_FAMILY] in IN_PROCESS_FAMILIES and row[META][M_WRITER] != live_id:
                end = ends.get(row[META][M_WRITER])
                row = replace_row(row, state='unknown', reason='process_restarted', finished=end.timestamp() if end else row_time(row, T_RECORDED))
            rows.append(row)
    return rows + req.maintenance


def sort_at(row: OpRow) -> float:
    return row_time(row, T_FINISHED) if row_terminal(row) and row_time(row, T_FINISHED) is not None else row_time(row, T_RECORDED)


# ── coverage ──────────────────────────────────────────────────────────
class Coverages:
    """Coverage of the process and of each collection domain, cached per window."""

    def __init__(self, view, req: Request):
        self.view, self.req = view, req
        self._cache = {}
        self._starts = {}
        self._gap_cache = {}
        self._all_writers = frozenset(s[S_WRITER] for s in map(compact_segment, view.segments))

    def _writers(self, domain):
        return self._all_writers if domain is None else frozenset(
            w for w, domains in self.view.collects.items() if domain in domains)

    def _domain_key(self, domain):
        return (self._writers(domain), bool(self.req.live and
                (domain is None or domain in self.req.live_collects)))

    def started(self, domain):
        key = self._domain_key(domain)
        if key not in self._starts:
            writers = self._writers(domain)
            candidates = [s[S_START] for s in _proven_segments(self.view) if s[S_WRITER] in writers]
            if self.req.live and (domain is None or domain in self.req.live_collects):
                candidates.append(self.req.live.started_at)
            self._starts[key] = min(candidates) if candidates else None
        return self._starts[key]

    def get(self, domain, start, end):
        if domain in MAINTENANCE_FAMILIES and self.req.maintenance_unavailable:
            return Coverage(start, end, 0.0, False, self.started(domain),
                            [{"from": rec.iso(start), "to": rec.iso(end), "cause": "source_unreachable"}])
        coverage = self._get(domain, start, end)
        if domain is None or domain in MAINTENANCE_FAMILIES:
            gaps = self._maintenance_gaps(domain, start, end)
            if gaps:
                coverage = replace(coverage, complete=False, space_gaps=[*coverage.space_gaps, *gaps])
        return coverage

    def _maintenance_gaps(self, domain, start, end):
        key = domain, start, end
        if key not in self._gap_cache:
            groups = {}
            for gap in self.req.maintenance_gaps:
                if (domain is None or gap.family == domain) and gap.start < end and gap.end > start:
                    groups.setdefault((gap.space, gap.cause), []).append((max(gap.start, start), min(gap.end, end)))
            self._gap_cache[key] = [
                {"scope": space, "from": rec.iso(left), "to": rec.iso(right), "cause": cause}
                for (space, cause), intervals in groups.items() for left, right in _merge(intervals)
            ]
        return self._gap_cache[key]

    def _get(self, domain, start, end):
        key = (self._domain_key(domain), start, end)
        if key not in self._cache:
            writers = self._writers(domain)
            first, last = (start - timedelta(days=1)).date(), end.date()
            days, day = [], first
            while day <= last:
                load = DayLoad(day)
                load.unreadable = list(self.view.unreadable.get(day, ()))
                days.append(load)
                day += timedelta(days=1)
            by_day = {d.day: d for d in days}
            for s in map(compact_segment, self.view.segments):
                load = by_day.get(s[S_START].date())
                if load is not None and (writers is None or s[S_WRITER] in writers):
                    load.segments.append(s)
            live = self.req.live
            if live is not None and domain is not None and domain not in self.req.live_collects:
                live = None
            self._cache[key] = compute_coverage(
                days, start, end, live=live,
                collection_started_at=self.started(domain),
                retained_from=self.req.retained_from,
                proven=[s for s in _proven_segments(self.view)
                        if s[S_START].date() in by_day and s[S_WRITER] in writers],
            )
        return self._cache[key]

    def collected(self, domain, start=None, end=None) -> bool:
        cov = self.get(domain, start or self.req.start, end or self.req.end)
        return bool(cov.ratio)

    def comparable(self, domains) -> tuple[bool, str | None]:
        req = self.req
        if not req.compare:
            return False, "compare_disabled"
        p_start, p_end = req.start - req.length, req.end - req.length
        for domain in domains:
            started = self.started(domain)
            if started is None or started > p_start:
                return False, "collection_too_recent"
            for s, e in ((req.start, req.end), (p_start, p_end)):
                cov = self.get(domain, s, e)
                if (cov.ratio is None or cov.ratio < COMPARE_COVERAGE
                        or domain in MAINTENANCE_FAMILIES
                        and (req.maintenance_unverified or self._maintenance_gaps(domain, s, e))):
                    return False, "insufficient_coverage"
        return True, None


def coverage_section(cov: Coverages, req: Request, unverified: list) -> dict:
    whole = cov.get(None, req.start, req.end)
    authorized = set(req.spaces)
    gaps = [dict(g) for g in whole.gaps]
    if req.maintenance_unavailable:
        gaps.append({"from": rec.iso(req.start), "to": rec.iso(req.end), "cause": "source_unreachable"})
    for g in whole.space_gaps:
        if g["scope"] in authorized:
            entry = {"from": g["from"], "to": g["to"], "cause": g["cause"]}
            if req.admin:
                entry["space_id"] = g["scope"]
            gaps.append(entry)
    gaps.sort(key=lambda g: (g["from"], g["to"]))
    if not req.admin:
        gaps = [{"from": g["from"], "to": g["to"], "cause": "collection_gap"} for g in gaps]
    dropped = sum(n for scope, n in whole.dropped_records.items() if scope in authorized)
    pending = sum(n for scope, n in req.pending.items() if scope in authorized)
    families = {}
    for family in FAMILIES:
        fam = cov.get(family, req.start, req.end)
        started = cov.started(family)
        # Only the caller's spaces' drops may mark a family incomplete.
        families[family] = {
            "ratio": fam.ratio,
            "complete": fam.ratio == 1 and not fam.gaps and not any(
                g["scope"] in authorized for g in fam.space_gaps
            ) and not (family in MAINTENANCE_FAMILIES and req.maintenance_unverified),
            "collected": bool(fam.ratio),
            "collection_started_at": rec.iso(started) if started else None,
        }
    started = cov.started(None)
    return {
        "ratio": whole.ratio,
        "collection_started_at": rec.iso(started) if started else None,
        "complete": whole.ratio == 1 and not gaps and not unverified,
        "retained_from": rec.iso(req.retained_from),
        "gaps": gaps[:GAP_LIMIT],
        "gap_count": len(gaps),
        # Bounded like gaps: the first ids and the exact total.
        "history_unverified": sorted(unverified)[:UNVERIFIED_LIMIT],
        "history_unverified_count": len(unverified),
        "dropped_records": dropped,
        "pending_records": pending,
        "families": families,
    }


# ── window measures ───────────────────────────────────────────────────
def _in(value, start: float, end: float) -> bool:
    return value is not None and start <= value < end


def admissions_in(view, req: Request, start: datetime, end: datetime):
    """``(space, hour, fold)`` of admissions in ``[start, end)``, exactly.

    An hour that the window only partly covers contributes the admissions inside
    it, to the millisecond: the hour containing ``end`` (the current window's
    ``as_of`` or a comparison window's end) and, for the one-hour window and its
    comparison window (#2158), the hour containing ``start``. Their entries are
    in the view because :func:`read.edge_hours` names them.
    """

    s, e = start.timestamp(), end.timestamp()
    memo = view.__dict__.setdefault("_prefix_memo", {})
    for space, gen in req.partitions.items():
        part = view.admissions.get((space, gen), {})
        items = (part.items_between(int(s // HOUR), math.ceil(e / HOUR))
                 if isinstance(part, PartitionView) else part.items())
        for hour, fold in items:
            begin = hour * HOUR
            if begin + HOUR <= s or begin >= e:
                continue
            if begin < s or begin + HOUR > e:
                low = max(0, round((s - begin) * 1000))
                high = min(HOUR * 1000, round((e - begin) * 1000))
                key = (space, gen, hour, low, high)
                if key not in memo:
                    entries = view.entries.get((space, gen), {}).get(hour)
                    if entries is None:
                        raise LookupError("edge hour not in the view")
                    memo[key] = prefix_fold(entries, high, low)
                fold = memo[key]
                if not fold.count:
                    continue
            yield space, hour, fold


def admission_totals(view, req, start, end):
    """Request-local primitive totals; never retain every decoded hour row."""
    cache = view.__dict__.setdefault("_admission_totals", {})
    key = (tuple(req.partitions.items()), start, end, req.step_s)
    if key not in cache:
        total = SimpleNamespace(count=0, size=0, categories=Counter(), agents=set(),
                                overflow=False, hours=Counter(), spaces=Counter(),
                                agent_counts=Counter(), agent_labels={}, unknown_agents=0,
                                space_buckets={})
        include_home = start == req.start and end == req.end and "short" in req.families
        start_s, step_s = start.timestamp(), req.step_s
        # A step under an hour cannot be read from hourly folds: its buckets come from the admission entries.
        fine = include_home and step_s < HOUR
        if fine:
            total.space_buckets = {space: dict(counts) for space, counts in minute_activity(view, req).spaces.items()}
        for space, hour, fold in admissions_in(view, req, start, end):
            total.count += fold.count
            total.size += fold.bytes
            for category, count in fold.categories:
                total.categories[category] += count
            total.agents.update(fold.agents)
            total.overflow = total.overflow or fold.agents_overflow
            total.hours[hour] += fold.count
            total.spaces[space] += fold.count
            if not include_home:
                continue
            if not fine:
                bucket = int((hour * HOUR - start_s) // step_s)
                counts = total.space_buckets.setdefault(space, {})
                counts[bucket] = counts.get(bucket, 0) + fold.count
            total.unknown_agents += fold.unknown_agents
            for ident, count, label in fold.agent_counts:
                total.agent_counts[ident] += count
                if label is not None:
                    total.agent_labels[ident] = min(total.agent_labels.get(ident, label), label)
        cache[key] = total
    return cache[key]


def minute_activity(view, req: Request) -> SimpleNamespace:
    """Admissions of the current window per bucket, from their millisecond entries (#2158).

    Used when the bucket is shorter than an hour, where hourly folds cannot place an admission. Exact in
    integer milliseconds: ``[start, as_of)``, a bucket being ``step`` long. Per-agent counts only for
    identified agents; the others are counted apart, never attributed to a label.
    """

    memo = view.__dict__.setdefault("_minute_activity", {})
    key = (tuple(req.partitions.items()), req.start, req.end, req.step_s)
    if key in memo:
        return memo[key]
    low, high, step = round(req.start_s * 1000), round(req.end_s * 1000), round(req.step_s * 1000)
    counts, spaces, agents, unidentified = [0] * req.buckets, {}, {}, 0
    for space, hour, _fold in admissions_in(view, req, req.start, req.end):
        entries = view.entries.get((space, req.partitions[space]), {}).get(hour)
        if entries is None:
            raise LookupError("hour not in the view")
        base = hour * HOUR * 1000
        per_space = spaces.setdefault(space, {})
        for offset, _size, _category, _agent, agent_id, display_name in entries:
            moment = base + offset
            if not low <= moment < high:
                continue
            bucket = (moment - low) // step
            counts[bucket] += 1
            per_space[bucket] = per_space.get(bucket, 0) + 1
            if agent_id is None:
                unidentified += 1
                continue
            row = agents.get(agent_id)
            if row is None:
                row = agents[agent_id] = [Counter(), None]
            row[0][bucket] += 1
            if type(display_name) is str and display_name:
                row[1] = display_name if row[1] is None else min(row[1], display_name)
    memo[key] = SimpleNamespace(counts=counts, spaces=spaces, agents=agents, unidentified=unidentified)
    return memo[key]


def bucket_ratios(cov: "Coverages", domain, req: Request) -> list:
    """Collected share of each bucket of the current window, from its global gaps once.

    ``None`` for a bucket that has no duration yet (``as_of`` on its first instant). A bucket with a
    zero ratio was not measured: its empty count is unknown, not zero.
    """

    whole = cov.get(domain, req.start, req.end)
    intervals = [(rec.parse_time(g["from"]), rec.parse_time(g["to"])) for g in whole.gaps]
    ratios = []
    for i in range(req.buckets):
        start = req.start + i * req.step
        end = min(start + req.step, req.end)
        seconds = (end - start).total_seconds()
        missing = sum((min(e, end) - max(s, start)).total_seconds() for s, e in intervals if s < end and e > start)
        ratios.append(round(1 - missing / seconds, 6) if seconds > 0 else None)
    return ratios


def measured(counts: list, ratios: list) -> list:
    """Counts with an empty bucket that was not measured turned to null."""

    return [n if n or ratio else None for n, ratio in zip(counts, ratios)]


def measure_sum(rows, name):
    values = []
    for row in rows:
        value = measure_get(row, name)
        if type(value) in (int, float):
            values.append(value)
    return {"sum": sum(values) if values else None, "reported": len(values), "of": len(rows)}


class _SummaryRows(list):
    """One immutable request snapshot; selections never cross requests."""

    def __init__(self, rows):
        super().__init__(rows)
        self.terminals = {}
        self.family_counts = {}
        self.by_family = {}
        self.active_states = {}
        for row in self:
            meta = row[META]
            family, state = meta[M_FAMILY], meta[M_STATE]
            self.by_family.setdefault(family, []).append(row)
            if state in ACTIVE_STATES:
                counts = self.active_states.setdefault(family, {})
                counts[state] = counts.get(state, 0) + 1


def _consolidation_work(row):
    # Legacy consolidation rows and durable GC that actually entered the
    # consolidator count; GC-only work remains in the operation-wide views.
    return row[META][M_ORIGIN] != "gc" or measure_get(row, "gc_consolidation") is not False


def terminal_rows(rows, family, start: datetime, end: datetime, *, consolidation_work=False):
    s, e = start.timestamp(), end.timestamp()
    cache = getattr(rows, "terminals", None)
    key = (family, s, e, consolidation_work)
    if cache is not None and key in cache:
        return cache[key]
    candidates = rows.by_family.get(family, ()) if isinstance(rows, _SummaryRows) else rows
    selected = [r for r in candidates if r[META][M_FAMILY] == family and row_terminal(r)
                and _in(row_time(r, T_FINISHED), s, e) and (not consolidation_work or _consolidation_work(r))]
    if cache is not None:
        cache[key] = selected
    return selected


def durations(rows):
    execution, wait, excluded_exec, excluded_wait = [], [], 0, 0
    for r in rows:
        if row_time(r, T_STARTED) is not None and row_time(r, T_FINISHED) is not None and row_time(r, T_FINISHED) >= row_time(r, T_STARTED):
            execution.append(row_time(r, T_FINISHED) - row_time(r, T_STARTED))
        else:
            excluded_exec += 1
        if row_time(r, T_QUEUED) is not None and row_time(r, T_STARTED) is not None and row_time(r, T_STARTED) >= row_time(r, T_QUEUED):
            wait.append(row_time(r, T_STARTED) - row_time(r, T_QUEUED))
        else:
            excluded_wait += 1
    return execution, wait, excluded_exec, excluded_wait


def histogram(values):
    counts = [0] * len(DURATION_EDGES_S)
    for v in values:
        counts[bisect.bisect_right(DURATION_EDGES_S, v) - 1] += 1
    return {"edges_s": list(DURATION_EDGES_S) + [None], "counts": counts}


def family_counts(rows, family, req, start, end, *, active=True):
    s, e = start.timestamp(), end.timestamp()
    cache = getattr(rows, "family_counts", None)
    key = (family, s, e, active)
    if cache is not None and key in cache:
        counts, terminal = cache[key]
        return deepcopy(counts), terminal
    candidates = rows.by_family.get(family, ()) if isinstance(rows, _SummaryRows) else rows
    if family == "consolidation":
        candidates = [r for r in candidates if _consolidation_work(r)]
    terminal = terminal_rows(rows, family, start, end, consolidation_work=family == "consolidation")
    outcomes = Counter(r[META][M_STATE] for r in terminal)
    executed = sum(outcomes[o] for o in EXECUTED)
    result = {
        "requested": sum(1 for r in candidates if r[META][M_FAMILY] == family and _in(row_time(r, T_QUEUED), s, e)),
        "outcomes": {o: outcomes.get(o, 0) for o in sorted(TERMINAL_STATES)},
        "executed": executed,
        "success_rate": ratio(outcomes.get("succeeded", 0), executed),
    }
    if active:
        states = (rows.active_states.get(family, {}) if isinstance(rows, _SummaryRows) and family != "consolidation" else
                  Counter(r[META][M_STATE] for r in candidates
                          if r[META][M_FAMILY] == family and r[META][M_STATE] in ACTIVE_STATES))
        result["active"] = {o: states.get(o, 0) for o in sorted(ACTIVE_STATES)}
    if cache is not None:
        cache[key] = (deepcopy(result), terminal)
    return result, terminal


# ── sections ──────────────────────────────────────────────────────────
def families_section(view, rows, req, cov):
    out = {}
    for family in req.families:
        if not cov.collected(family):
            out[family] = {"collected": False, "reason": "not_collected"}
            continue
        if family == "short":
            total = admission_totals(view, req, req.start, req.end)
            out[family] = {
                "collected": True,
                "notes_received": total.count,
                "bytes_received": total.size,
                "active_agents": None if total.overflow else len(total.agents),
                "categories": dict(sorted(total.categories.items())),
            }
            continue
        counts, terminal = family_counts(rows, family, req, req.start, req.end)
        section = {"collected": True, **counts}
        if family == "consolidation":
            executed = [r for r in terminal if r[META][M_STATE] in EXECUTED]
            processed = [
                measure_get(r, 'notes_processed') for r in executed
                if r[LAYOUT] and type(measure_get(r, 'notes_processed')) is int
                and measure_get(r, 'notes_processed') >= 1
            ]
            usage = [
                r for r in terminal
                if r[LAYOUT] and type(measure_get(r, 'llm_prompt_tokens')) is int
                and type(measure_get(r, 'llm_completion_tokens')) is int
            ]
            timed = [r for r in usage if row_time(r, T_STARTED) is not None and row_time(r, T_FINISHED) is not None and row_time(r, T_FINISHED) > row_time(r, T_STARTED)]
            seconds = sum(row_time(r, T_FINISHED) - row_time(r, T_STARTED) for r in timed)
            tokens = sum(measure_get(r, 'llm_completion_tokens') for r in timed)
            section.update(
                notes_total=measure_sum(terminal, "notes_total"),
                notes_processed=measure_sum(terminal, "notes_processed"),
                notes_discarded=measure_sum(terminal, "notes_discarded_count"),
                notes_per_consolidation=ratio(sum(processed), len(processed)),
                batches_completed=measure_sum(terminal, "batches_completed"),
                batches_total=measure_sum(terminal, "batches_total"),
                tokens={
                    "prompt": sum(measure_get(r, 'llm_prompt_tokens') for r in usage) if usage else None,
                    "completion": sum(measure_get(r, 'llm_completion_tokens') for r in usage) if usage else None,
                    "reported": len(usage),
                    "completion_per_second": round(tokens / seconds, 3) if seconds > 0 else None,
                },
            )
        out[family] = section
    return out


def kpis_section(view, rows, req, cov):
    p_start, p_end = req.start - req.length, req.end - req.length

    def window_values(start, end):
        values = {}
        values["notes_received"] = admission_totals(view, req, start, end).count
        cons = terminal_rows(rows, "consolidation", start, end, consolidation_work=True)
        executed = [r for r in cons if r[META][M_STATE] in EXECUTED]
        processed = [
            measure_get(r, 'notes_processed') for r in executed
            if r[LAYOUT] and type(measure_get(r, 'notes_processed')) is int
            and measure_get(r, 'notes_processed') >= 1
        ]
        values["notes_processed"] = measure_sum(cons, "notes_processed")["sum"]
        values["consolidations_executed"] = len(executed)
        values["npc"] = (sum(processed), len(processed))
        comp = terminal_rows(rows, "compaction", start, end)
        values["compactions_executed"] = sum(1 for r in comp if r[META][M_STATE] in EXECUTED)
        values["compactions_succeeded"] = sum(1 for r in comp if r[META][M_STATE] == "succeeded")
        values["long_terminal"] = len(terminal_rows(rows, "long_document", start, end)) + len(
            terminal_rows(rows, "long_archive", start, end)
        )
        selected = [f for f in OP_FAMILIES if f in req.families and cov.collected(f)]
        values["success_families"] = selected
        # This tile describes all executed operations in the selected families.
        ops = [r for f in selected for r in terminal_rows(rows, f, start, end)]
        values["succeeded"] = sum(1 for r in ops if r[META][M_STATE] == "succeeded")
        values["executed"] = sum(1 for r in ops if r[META][M_STATE] in EXECUTED)
        values["failed"] = sum(1 for r in ops if r[META][M_STATE] == "failed")
        return values

    current = window_values(req.start, req.end)
    previous_cache = {}

    def previous():
        if "v" not in previous_cache:
            previous_cache["v"] = window_values(p_start, p_end)
        return previous_cache["v"]

    if isinstance(rows, _SummaryRows):
        active = {family: sum(states.values()) for family, states in rows.active_states.items()}
        queued = {family: states.get("queued", 0) for family, states in rows.active_states.items()}
    else:
        active = Counter(r[META][M_FAMILY] for r in rows if r[META][M_STATE] in ACTIVE_STATES)
        queued = Counter(r[META][M_FAMILY] for r in rows if r[META][M_STATE] == "queued")
    active["consolidation"] = sum(1 for r in rows if r[META][M_FAMILY] == "consolidation"
                                  and r[META][M_STATE] in ACTIVE_STATES and _consolidation_work(r))

    def tile(name, families, unit, build):
        if not any(f in req.families for f in families):
            return {"value": None, "unit": unit, "reason": "filtered_out"}
        families = [f for f in families if f in req.families]
        if not all(cov.collected(f) for f in families):
            return {"value": None, "unit": unit, "reason": "not_collected"}
        result = {"unit": unit, **build(current)}
        ok, why = cov.comparable(families)
        result["previous"] = build(previous())["value"] if ok else None
        if not ok:
            result["previous_reason"] = why
        return result

    def npc(v):
        r = ratio(*v["npc"])
        return {"value": r["value"], "numerator": r["numerator"], "denominator": r["denominator"]}

    success_families = current["success_families"]
    return {
        "notes_received": tile(
            "notes_received", ["short"], "notes",
            lambda v: {"value": v["notes_received"], "processed": v["notes_processed"]},
        ),
        "consolidations_executed": tile(
            "consolidations_executed", ["consolidation"], "operations",
            lambda v: {"value": v["consolidations_executed"], "active": active.get("consolidation", 0)},
        ),
        "notes_per_consolidation": tile("notes_per_consolidation", ["consolidation"], "notes", npc),
        "compactions_executed": tile(
            "compactions_executed", ["compaction"], "operations",
            lambda v: {"value": v["compactions_executed"], "succeeded": v["compactions_succeeded"]},
        ),
        "long_ingestions": tile(
            "long_ingestions", ["long_document", "long_archive"], "operations",
            lambda v: {
                "value": v["long_terminal"],
                "active": active.get("long_document", 0) + active.get("long_archive", 0),
                "queued": queued.get("long_document", 0) + queued.get("long_archive", 0),
            },
        ),
        "success_rate": (
            tile(
                "success_rate", success_families, "ratio",
                lambda v: {**ratio(v["succeeded"], v["executed"]), "failures": v["failed"],
                           "families": success_families},
            )
            if success_families
            else {"value": None, "unit": "ratio", "reason": "not_collected"
                  if any(f in req.families for f in OP_FAMILIES) else "filtered_out"}
        ),
    }


def _bucket(value: float, req: Request) -> int | None:
    offset = value - req.start_s
    if offset < 0 or value >= req.end_s:
        return None
    return int(offset // req.step_s)


def _buckets(req: Request) -> int:
    return req.buckets


def filtered_terminal(rows, req, cov):
    families = [f for f in OP_FAMILIES if f in req.families and cov.collected(f)]
    out = []
    for family in families:
        out.extend(r for r in terminal_rows(rows, family, req.start, req.end) if r[META][M_STATE] in req.outcomes)
    return out


def series_section(view, rows, req, cov):
    n = _buckets(req)
    fine = req.step_s < HOUR
    out = {}
    if "short" in req.families:
        if cov.collected("short"):
            counts = [0] * n
            if fine:
                counts = list(minute_activity(view, req).counts)
            else:
                for hour, count in admission_totals(view, req, req.start, req.end).hours.items():
                    index = _bucket(hour * HOUR, req)
                    if index is not None:
                        counts[index] += count
            out["short"] = measured(counts, bucket_ratios(cov, "short", req)) if fine else counts
        else:
            out["short"] = None
    for family in OP_FAMILIES:
        if family not in req.families:
            continue
        if not cov.collected(family):
            out[family] = None
            continue
        counts = [0] * n
        for r in terminal_rows(rows, family, req.start, req.end, consolidation_work=family == "consolidation"):
            if r[META][M_STATE] in req.outcomes:
                index = _bucket(row_time(r, T_FINISHED), req)
                if index is not None:
                    counts[index] += 1
        out[family] = measured(counts, bucket_ratios(cov, family, req)) if fine else counts
    return out


def agent_activity_section(view, req, cov):
    """Notes per minute of each identified agent over the one-hour window (#2158).

    Bounded: at most :data:`AGENT_SERIES_LIMIT` agents, the busiest first (ties by agent id), the others
    counted in ``omitted_agents``. Notes that carry no stable identity are counted apart and never
    attributed to a label. A minute outside the collection is null, as in ``series.short``.
    """

    if "short" not in req.families:
        return {"collected": False, "reason": "filtered_out"}
    if not cov.collected("short"):
        return {"collected": False, "reason": "not_collected"}
    activity, ratios = minute_activity(view, req), bucket_ratios(cov, "short", req)
    ranked = sorted(((sum(row[0].values()), ident, row) for ident, row in activity.agents.items()),
                    key=lambda item: (-item[0], item[1]))
    shown = ranked[:AGENT_SERIES_LIMIT]
    return {
        "collected": True, "bucket": "minute", "buckets": req.buckets, "limit": AGENT_SERIES_LIMIT,
        "agents": [{"agent_id": str(UUID(bytes=ident)), "display_name": req.agent_name(ident, row[1]), "total": total,
                    "notes": measured([row[0].get(i, 0) for i in range(req.buckets)], ratios)}
                   for total, ident, row in shown],
        "omitted_agents": len(ranked) - len(shown),
        "unidentified_notes": activity.unidentified,
    }


WORK_SOURCES = ("consolidation", "compaction", "synthesis", "document_answers")
NOT_COUNTED = ("document_indexing",)


def work_usage_section(view, req, cov, unverified):
    """Model tokens and MID file writes of the spaces' own work, per minute (#2170).

    Sums the writer's ``work_usage`` samples (work in this process) and the
    worker's per-attempt job reports. A minute is ``null`` unless it is fully
    known: collected for its whole duration by a writer that counts work usage,
    after each space's collection start, outside every unknown span of a job,
    with every authorized history verified, the job source readable and no
    record dropped. Its tokens are also ``null`` when one of its model calls
    reported no usage, and its MID files when a write's outcome is unknown
    (it raised or was cancelled and may have persisted). Nothing is estimated; a known minute without work is 0.
    """

    base = {"sources": list(WORK_SOURCES), "not_counted": list(NOT_COUNTED)}
    if not cov.collected("work_usage"):
        return {"collected": False, "reason": "not_collected", **base}
    n, step = req.buckets, req.step_s
    counts = [[0] * len(rec.USAGE_COUNTERS) for _ in range(n)]
    known = [ratio == 1 for ratio in bucket_ratios(cov, "work_usage", req)]

    def index(moment):
        return int((moment - req.start_s) // step) if req.start_s <= moment < req.end_s else None

    def forget(left, right):
        for i in range(n):
            if left < req.start_s + (i + 1) * step and right > req.start_s + i * step:
                known[i] = False

    whole = cov.get("work_usage", req.start, req.end)
    scopes = set(req.partitions) | {rec.INSTANCE_SCOPE}
    if (unverified or req.maintenance_unavailable
            or any(count and scope in scopes for scope, count in whole.dropped_records.items())):
        known = [False] * n
    block = rec.USAGE_BLOCK_MINUTES * 60
    for space, gen in req.partitions.items():
        started = req.usage_starts.get(space)
        if started is not None:
            forget(req.start_s, started.timestamp())
        samples = view.snapshots.get((space, gen), {})
        for moment in samples:
            if not req.start_s - block <= moment < req.end_s:
                continue
            gauges = samples[moment][1]
            if gauges.get("sample") != rec.USAGE_SAMPLE:
                continue
            first = ts(gauges.get("block_at"))
            if first is None:
                forget(moment - block, moment + block)
                continue
            for minute in range(rec.USAGE_BLOCK_MINUTES):
                values = [gauges.get(f"{name}_{minute}", 0) for name in rec.USAGE_COUNTERS]
                at = first + minute * 60
                i = index(at)
                if i is None:
                    continue
                if any(type(v) is not int or v < 0 for v in values):
                    known[i] = False
                    continue
                counts[i] = [a + b for a, b in zip(counts[i], values)]
    for space, minute, *values in req.usage:
        if space in req.partitions and (i := index(minute * 60)) is not None:
            counts[i] = [a + b for a, b in zip(counts[i], values)]
    for space, left, right in req.usage_unknown:
        if space in req.partitions:
            forget(left.timestamp(), right.timestamp())
    tokens = [p + c if ok and not u else None for ok, (p, c, u, _f, _x) in zip(known, counts)]
    return {
        "collected": True, "bucket": "minute", "buckets": n, **base,
        "tokens": tokens,
        "prompt_tokens": [p if t is not None else None for t, (p, *_rest) in zip(tokens, counts)],
        "completion_tokens": [c if t is not None else None for t, (_p, c, *_rest) in zip(tokens, counts)],
        "mid_files_written": [f if ok and not x else None for ok, (_p, _c, _u, f, x) in zip(known, counts)],
    }


READ_NOT_COUNTED = ("portal",)


def memory_reads_section(view, req, cov, unverified):
    """Successful agent reads of SHORT, MID and LONG, per minute (#2171).

    Sums the writer's ``memory_reads`` samples. A minute is ``null`` unless it
    is fully known: the ``memory_reads`` domain collected for its whole duration
    after each space's collection start, every authorized history verified and
    no record dropped in scope (a read that could not be counted is a drop).
    Nothing is estimated; a known minute without reads is 0. Portal views are
    never counted.
    """

    base = {"tiers": list(rec.READ_TIERS), "not_counted": list(READ_NOT_COUNTED)}
    if not cov.collected("memory_reads"):
        return {"collected": False, "reason": "not_collected", **base}
    n, step = req.buckets, req.step_s
    counts = [[0] * len(rec.READ_TIERS) for _ in range(n)]
    known = [ratio == 1 for ratio in bucket_ratios(cov, "memory_reads", req)]

    def index(moment):
        return int((moment - req.start_s) // step) if req.start_s <= moment < req.end_s else None

    def forget(left, right):
        for i in range(n):
            if left < req.start_s + (i + 1) * step and right > req.start_s + i * step:
                known[i] = False

    whole = cov.get("memory_reads", req.start, req.end)
    scopes = set(req.partitions) | {rec.INSTANCE_SCOPE}
    if (unverified or any(count and scope in scopes for scope, count in whole.dropped_records.items())
            or any(count and scope in scopes for scope, count in req.live_dropped.items())):
        known = [False] * n
    block = rec.USAGE_BLOCK_MINUTES * 60
    for space, gen in req.partitions.items():
        started = req.usage_starts.get(space)
        if started is not None:
            forget(req.start_s, started.timestamp())
        samples = view.snapshots.get((space, gen), {})
        for moment in samples:
            if not req.start_s - block <= moment < req.end_s:
                continue
            gauges = samples[moment][1]
            if gauges.get("sample") != rec.READS_SAMPLE:
                continue
            first = ts(gauges.get("block_at"))
            if first is None:
                forget(moment - block, moment + block)
                continue
            for minute in range(rec.USAGE_BLOCK_MINUTES):
                values = [gauges.get(f"{tier}_{minute}", 0) for tier in rec.READ_TIERS]
                i = index(first + minute * 60)
                if i is None:
                    continue
                if any(type(v) is not int or v < 0 for v in values):
                    known[i] = False
                    continue
                counts[i] = [a + b for a, b in zip(counts[i], values)]
    tiers = {tier: [row[t] if ok else None for ok, row in zip(known, counts)]
             for t, tier in enumerate(rec.READ_TIERS)}
    return {
        "collected": True, "bucket": "minute", "buckets": n, **base,
        "reads": [sum(row) if ok else None for ok, row in zip(known, counts)],
        **tiers,
    }


def consolidation_activity_section(rows, req, cov):
    """Measured terminal consolidation work, aligned to the summary buckets."""
    if "consolidation" not in req.families:
        return {"collected": False, "reason": "filtered_out"}
    if not cov.collected("consolidation"):
        return {"collected": False, "reason": "not_collected"}
    buckets = [dict(operations=0, notes_processed=None, notes_reported=0,
                    prompt_tokens=None, completion_tokens=None, tokens_reported=0)
               for _ in range(_buckets(req))]
    for row in terminal_rows(rows, "consolidation", req.start, req.end, consolidation_work=True):
        index = _bucket(row_time(row, T_FINISHED), req)
        if index is None:
            continue
        bucket = buckets[index]
        bucket["operations"] += 1
        notes = measure_get(row, "notes_processed")
        if type(notes) in (int, float):
            bucket["notes_processed"] = (bucket["notes_processed"] or 0) + notes
            bucket["notes_reported"] += 1
        prompt, completion = measure_get(row, "llm_prompt_tokens"), measure_get(row, "llm_completion_tokens")
        if row[LAYOUT] and type(prompt) is int and type(completion) is int:
            bucket["prompt_tokens"] = (bucket["prompt_tokens"] or 0) + prompt
            bucket["completion_tokens"] = (bucket["completion_tokens"] or 0) + completion
            bucket["tokens_reported"] += 1
    return {"collected": True, "buckets": buckets}


def document_indexing_section(view, rows, req, cov, unverified):
    """Source-bound indexing events, never inventory or archive ACK counts.

    One pass over authorized effective operations, one over source samples;
    interval union is projected onto <=30 buckets without re-scanning segments.
    The old operation series deliberately retains its original semantics.
    """
    domains = ("long_document", "long_archive")
    n, start, end = req.buckets, req.start_s, req.end_s
    counts = [0] * n
    ambiguous = [0] * n
    provenance = {"source": "analytics_terminal_revisions", "deduplication": "destination_job",
                  "direct_events": 0, "archive_events": 0,
                  "ambiguous_documents": 0, "ambiguous_archives": 0}
    result = {"metric": "successful_document_indexing_events", "unit": "documents",
              "status": "unavailable", "total": None, "values": [None] * n,
              "provenance": provenance,
              "coverage": {"complete": False, "buckets": [],
                           "history_unverified_count": len(unverified)}}
    if not set(domains) <= set(req.families) or "succeeded" not in req.outcomes:
        result["reason"] = "filtered_out"
        return result
    if unverified and not req.partitions:
        result["reason"] = "history_unverified"
        return result
    if not req.spaces:
        result["reason"] = "no_visible_spaces"
        return result

    missing = []
    collected = False
    for domain in domains:
        whole = cov.get(domain, req.start, req.end)
        collected |= bool(whole.ratio)
        missing.extend((ts(g["from"]), ts(g["to"])) for g in whole.gaps)
        missing.extend((ts(g["from"]), ts(g["to"])) for g in whole.space_gaps
                       if g["scope"] in req.spaces)
    # A missing generation cannot prove an empty history. Pending observations
    # or drops have no reliable business timestamp: conservatively affect all
    # buckets rather than guessing which historical bucket lost an event.
    uncertain = bool(unverified or any(req.pending.get(s, 0) for s in req.spaces))
    if set(req.spaces) - req.partitions.keys():
        missing.append((start, end))
    for domain in domains:
        whole = cov.get(domain, req.start, req.end)
        uncertain |= any(whole.dropped_records.get(s, 0) for s in req.spaces)

    for partition in req.partitions.items():
        for domain in domains:
            # Direct rows are emitted at submission. Writer coverage proves
            # their absence; unresolved jobs below already make their whole
            # interval uncertain. A direct source True is only emitted while
            # polling a job, so requiring it for idle time invents a gap.
            if domain == "long_document":
                continue
            samples = view.sources.get(partition, {}).get("long_archive_backlog", {})
            position, available = start, False
            for moment, (recorded, gauges) in sorted(samples.items()):
                if moment >= end or recorded >= req.as_of.timestamp():
                    continue
                if moment > position and not available:
                    missing.append((position, moment))
                if moment >= start:
                    position = moment
                available = gauges.get("archive_inventory_available") is True
            if not available:
                missing.append((position, end))

    def mark_unknown(row, kind):
        # Archive projection can acknowledge documents indexed on earlier days;
        # only its queued..finished interval is bounded, never one guessed day.
        a = row_time(row, T_QUEUED)
        b = row_time(row, T_FINISHED)
        if row[META][M_STATE] in ACTIVE_STATES:
            b = None  # a later poll may back-date completion into this interval
        if kind == "ambiguous_documents" and row[META][M_STATE] == "succeeded" and b is not None:
            a = b
        elif a is not None and b is not None and a > b:
            a = None
        a = start if a is None else max(start, a)
        b = end if b is None else min(end, b + .001)
        if a >= b:
            return
        provenance[kind] += 1
        for i in range(n):
            left = start + i * req.step_s
            right = min(left + req.step_s, end)
            if a < right and b > left:
                ambiguous[i] += 1

    jobs = {}
    for row in rows:
        family, state = row[META][M_FAMILY], row[META][M_STATE]
        if family == "long_archive":
            documents = measure_get(row, "documents")
            # Empty succeeded captures prove zero. Nonempty ACKs do not
            # distinguish a new extraction, skipped work, or an earlier ACK.
            if not (state == "succeeded" and type(documents) is int and documents == 0):
                mark_unknown(row, "ambiguous_archives")
            continue
        if family != "long_document":
            continue
        if state in ACTIVE_STATES or state in ("unknown", "partial"):
            mark_unknown(row, "ambiguous_documents")
        if state != "succeeded":
            continue
        finished = row_time(row, T_FINISHED)
        destination, op = row[META][M_DESTINATION], row[OP]
        submitted = measure_get(row, "documents_submitted")
        if (type(destination) is not str or not destination or not op.startswith(destination + ":")
                or not op[len(destination) + 1:] or op[len(destination) + 1:].startswith("submission_")
                or finished is None
                or (submitted is not None and (type(submitted) is not int or submitted != 1))):
            mark_unknown(row, "ambiguous_documents")
            continue
        jobs.setdefault((destination, op), []).append(row)

    for copies in jobs.values():
        moments = {row_time(r, T_FINISHED) for r in copies}
        if len(moments) != 1:
            for row in copies:
                mark_unknown(row, "ambiguous_documents")
            continue
        i = _bucket(next(iter(moments)), req)
        if i is not None:
            counts[i] += 1
    provenance["direct_events"] = sum(counts)
    if provenance["ambiguous_archives"]:
        provenance["archive_events"] = None

    # Clip and merge once; the intersection of writer and source evidence is
    # conservative across all authorized spaces and both indexing families.
    missing = _merge((max(start, a), min(end, b)) for a, b in missing if a < end and b > start)
    covered = 0.0
    for i in range(n):
        a = start + i * req.step_s
        b = min(a + req.step_s, end)
        seconds = max(0, b - a)
        lost = sum(max(0, min(b, y) - max(a, x)) for x, y in missing)
        ratio = round(max(0, seconds - lost) / seconds, 6) if seconds else None
        complete = bool(seconds and not lost and not uncertain and not ambiguous[i])
        covered += max(0, seconds - lost)
        result["coverage"]["buckets"].append({
            "ratio": ratio, "complete": complete, "ambiguous_operations": ambiguous[i],
            "partial_window": b < a + req.step_s,
        })
        result["values"][i] = counts[i] if counts[i] or complete else None
    complete = all(b["complete"] for b in result["coverage"]["buckets"])
    result["coverage"].update(complete=complete,
        ratio=round(covered / (end - start), 6) if end > start else None)
    result["total"] = sum(counts) if sum(counts) or complete else None
    result["status"] = "ok" if complete else "partial"
    if not collected and not sum(counts):
        result.update(status="unavailable", reason="not_collected")
    elif not complete:
        result["reason"] = "incomplete_history"
    return result


def space_values(view, rows, req, cov):
    """The ranking measure per authorized space (value > 0 only)."""

    values = Counter()
    if req.rank_by == "notes_received":
        if "short" in req.families and cov.collected("short"):
            values.update(admission_totals(view, req, req.start, req.end).spaces)
    elif req.rank_by == "notes_processed":
        if "consolidation" in req.families and cov.collected("consolidation"):
            for r in terminal_rows(rows, "consolidation", req.start, req.end, consolidation_work=True):
                if r[META][M_STATE] in req.outcomes and r[LAYOUT] and type(measure_get(r, 'notes_processed')) is int:
                    values[r[META][M_SPACE]] += measure_get(r, 'notes_processed')
    else:
        for r in filtered_terminal(rows, req, cov):
            values[r[META][M_SPACE]] += 1
    return {s: v for s, v in values.items() if v > 0}


def last_activity(view, rows, req):
    last = {}
    as_of = req.as_of.timestamp()
    for (space, _), moment in view.last_admitted.items():
        last[space] = max(last.get(space, 0.0), moment)
    for r in rows:
        if row_terminal(r) and row_time(r, T_FINISHED) is not None and row_time(r, T_FINISHED) <= as_of:
            last[r[META][M_SPACE]] = max(last.get(r[META][M_SPACE], 0.0), row_time(r, T_FINISHED))
    return last


def ranking_section(view, rows, req, cov):
    values = space_values(view, rows, req, cov)
    ordered = sorted(values.items(), key=lambda kv: (-kv[1], kv[0]))
    last = last_activity(view, rows, req)
    top, rest = ordered[:RANK_LIMIT], ordered[RANK_LIMIT:]
    return {
        "rank_by": req.rank_by,
        "rows": [{"space_id": s, "value": v, "last_activity_at": at(last.get(s))} for s, v in top],
        "others": {"spaces": len(rest), "value": sum(v for _, v in rest)},
    }


def heatmap_section(view, rows, req, cov):
    values = space_values(view, rows, req, cov)
    ordered = [s for s, _ in sorted(values.items(), key=lambda kv: (-kv[1], kv[0]))]
    chosen = ordered[:MATRIX_LIMIT]
    index = {s: i for i, s in enumerate(chosen)}
    cells = [[0] * _buckets(req) for _ in chosen]
    for r in filtered_terminal(rows, req, cov):
        row = index.get(r[META][M_SPACE])
        bucket = _bucket(row_time(r, T_FINISHED), req)
        if row is not None and bucket is not None:
            cells[row][bucket] += 1
    return {
        "measure": "operations",
        "ranked_by": req.rank_by,
        "spaces": chosen,
        "cells": cells,
        "omitted": len(ordered) - len(chosen),
    }


def distributions_section(rows, req, cov):
    out = {}
    for family in OP_FAMILIES:
        if family not in req.families:
            continue
        if not cov.collected(family):
            out[family] = None
            continue
        terminal = [r for r in terminal_rows(rows, family, req.start, req.end,
                                             consolidation_work=family == "consolidation")
                    if r[META][M_STATE] in req.outcomes]
        execution, wait, excluded_exec, excluded_wait = durations(terminal)
        out[family] = {
            "execution_s": {**quantiles(execution), "excluded": excluded_exec},
            "wait_s": {**quantiles(wait), "excluded": excluded_wait},
            "histogram": histogram(execution),
        }
    return out


def compaction_section(rows, req, cov):
    if "compaction" not in req.families:
        return None
    if not cov.collected("compaction"):
        return {"collected": False, "reason": "not_collected"}
    terminal = terminal_rows(rows, "compaction", req.start, req.end)
    by_origin = {}
    for origin in ("automatic", "manual"):
        subset = [r for r in terminal if r[META][M_ORIGIN] == origin]
        outcomes = Counter(r[META][M_STATE] for r in subset)
        by_origin[origin] = {
            "outcomes": {o: outcomes.get(o, 0) for o in sorted(TERMINAL_STATES)},
            "executed": sum(outcomes[o] for o in EXECUTED),
        }
    executed = [r for r in terminal if r[META][M_STATE] in EXECUTED]
    gained = [
        r for r in terminal
        if r[META][M_STATE] == "succeeded" and r[LAYOUT]
        and type(measure_get(r, 'compacted_bytes_before')) is int
        and type(measure_get(r, 'compacted_bytes_after')) is int
    ]
    before = sum(measure_get(r, 'compacted_bytes_before') for r in gained)
    after = sum(measure_get(r, 'compacted_bytes_after') for r in gained)
    per_space = Counter()
    per_space_n = Counter()
    for r in gained:
        per_space[r[META][M_SPACE]] += measure_get(r, 'compacted_bytes_before') - measure_get(r, 'compacted_bytes_after')
        per_space_n[r[META][M_SPACE]] += 1
    banked = [
        r for r in terminal
        if r[LAYOUT] and type(measure_get(r, 'bank_bytes_before')) is int
        and type(measure_get(r, 'bank_bytes_after')) is int
    ]
    return {
        "collected": True,
        "by_origin": by_origin,
        "needed": len(executed) + sum(1 for r in terminal if r[META][M_STATE] == "cancelled"),
        "files_examined": measure_sum(terminal, "files_examined"),
        "files_over_limit": measure_sum(terminal, "files_over_limit"),
        "files_compacted": measure_sum(terminal, "files_compacted"),
        "gain": {
            "bytes_before": before if gained else None,
            "bytes_after": after if gained else None,
            "gain_bytes": before - after if gained else None,
            "ratio": round((before - after) / before, 6) if before else None,
            "n": len(gained),
        },
        "bank_bytes": {
            "before": sum(measure_get(r, 'bank_bytes_before') for r in banked) if banked else None,
            "after": sum(measure_get(r, 'bank_bytes_after') for r in banked) if banked else None,
            "n": len(banked),
        },
        "gains_by_space": [
            {"space_id": s, "gain_bytes": g, "n": per_space_n[s]}
            for s, g in sorted(per_space.items(), key=lambda kv: (-kv[1], kv[0]))[:RANK_LIMIT]
        ],
    }


def _long_family(rows, family, req, cov):
    if family not in req.families:
        return None
    if not cov.collected(family):
        return {"collected": False, "reason": "not_collected"}
    counts, terminal = family_counts(rows, family, req, req.start, req.end)
    execution, _, excluded, _ = durations(terminal)
    section = {"collected": True, **counts, "execution_s": {**quantiles(execution), "excluded": excluded}}
    # Creations count once per distinct (destination, job) across spaces (§4.4).
    distinct, shared = {}, Counter()
    for r in terminal:
        key = (r[META][M_DESTINATION], r[OP])
        shared[key] += 1
        if r[LAYOUT] and key not in distinct:
            distinct[key] = r
    for name in ("created_entities", "created_relations"):
        values = [measure_get(m, name) for m in distinct.values() if type(measure_get(m, name)) is int]
        section[name] = {"sum": sum(values) if values else None, "reported": len(values)}
    section["shared_job_operations"] = sum(n for n in shared.values() if n > 1)
    if family == "long_document":
        section["documents"] = measure_sum(terminal, "documents_submitted")
        section["bytes"] = measure_sum(terminal, "bytes_submitted")
    else:
        section["documents"] = measure_sum(terminal, "documents")
        section["bytes"] = measure_sum(terminal, "bytes")
        attempts = [r[META][M_ATTEMPTS] for r in terminal if r[META][M_ATTEMPTS] is not None]
        section["attempts"] = {"sum": sum(attempts) if attempts else None, "reported": len(attempts)}
        section["failed_passes"] = measure_sum(terminal, "failed_passes")
        section["errors"] = dict(sorted(Counter(r[META][M_ERROR] for r in terminal if r[META][M_ERROR]).items()))
        delays = [row_time(r, T_FINISHED) - row_time(r, T_QUEUED) for r in terminal
                  if r[META][M_STATE] == "succeeded" and row_time(r, T_QUEUED) is not None and row_time(r, T_FINISHED) is not None
                  and row_time(r, T_FINISHED) >= row_time(r, T_QUEUED)]
        section["projection_delay_s"] = {
            **quantiles(delays),
            "excluded": sum(1 for r in terminal if r[META][M_STATE] == "succeeded") - len(delays),
        }
    return section


def long_section(view, rows, req, cov):
    out = {
        "documents": _long_family(rows, "long_document", req, cov),
        "archives": _long_family(rows, "long_archive", req, cov),
    }
    if req.admin:
        as_of = req.as_of.timestamp()
        destinations = []
        for dest, samples in sorted(view.destinations.items()):
            eligible = [a for a in samples if a < as_of]
            if eligible:
                latest = max(eligible)
                gauges = samples[latest][1]
                destinations.append({
                    "destination": dest,
                    "as_of": at(latest),
                    **{k: gauges.get(k) for k in ("documents", "entities", "relations")},
                })
        # Bounded: the largest graphs first, the rest counted, never silent.
        destinations.sort(key=lambda d: (-(d["entities"] if type(d["entities"]) is int else -1),
                                         d["destination"]))
        out["destinations"] = destinations[:DESTINATION_LIMIT]
        out["destinations_omitted"] = max(0, len(destinations) - DESTINATION_LIMIT)
    return out


def _gauge(samples: dict, name: str, group: str, limit: float, moments=None):
    """Latest value of ``name`` at or before ``limit``; ``None`` if unknown."""

    if hasattr(samples, "fields") and name not in samples.fields:
        return None
    for moment in moments if moments is not None else sorted(samples, reverse=True):
        if moment >= limit:
            continue
        gauges = samples[moment][1]
        # A sample declaring its group unavailable ends the search, even when
        # it carries no value: an older value is never reported as current.
        if gauges.get(f"{group}_available") is False:
            return None
        if name in gauges:
            value = gauges[name]
            if name in _OLDEST:
                return ts(value)
            return value if type(value) in (int, float) else None
    return None


def backlog_section(view, req, cov):
    if not cov.collected("space_snapshot"):
        return {"collected": False, "reason": "not_collected"}
    as_of, start = req.as_of.timestamp(), req.start.timestamp()
    totals, reporting = {}, Counter()
    sizes = []
    for space, gen in req.partitions.items():
        samples = view.snapshots.get((space, gen), {})
        moments = sorted(samples, reverse=True)
        current = {}
        for group, names in GAUGE_GROUPS.items():
            for name in names:
                value = _gauge(samples, name, group, as_of, moments)
                current[name] = value
                if value is None:
                    continue
                reporting[name] += 1
                if name in _OLDEST:
                    totals[name] = min(totals.get(name, value), value)
                else:
                    totals[name] = totals.get(name, 0) + value
        row = {"space_id": space}
        for name in ("short_bytes", "mid_bytes", "mid_files"):
            group = "short" if name.startswith("short") else "mid"
            then = _gauge(samples, name, group, start, moments)
            row[name] = current[name]
            row[f"{name}_change"] = (
                current[name] - then if current[name] is not None and then is not None else None
            )
        if current["short_bytes"] is not None or current["mid_bytes"] is not None:
            sizes.append(row)
    sizes.sort(key=lambda r: (-((r["short_bytes"] or 0) + (r["mid_bytes"] or 0)), r["space_id"]))
    served = len(req.partitions)
    result = {"collected": True, "spaces": served}
    for names in GAUGE_GROUPS.values():
        for name in names:
            value = totals.get(name)
            result[name] = {
                "value": at(value) if name in _OLDEST and value is not None else value,
                "reporting": reporting.get(name, 0),
                "missing": len(req.spaces) - reporting.get(name, 0),
            }
    result["sizes"] = sizes[:RANK_LIMIT]
    return result


def service_section(view, req, cov):
    s, e = req.start.timestamp(), req.end.timestamp()
    if not cov.collected("service"):
        return {"collected": False, "reason": "not_collected"}
    paths = {}
    for start, end, _, by_path in view.service:
        if not (s <= start < e):
            continue
        for bucket, stats in by_path.items():
            acc = paths.setdefault(bucket, {
                "requests": 0, "errors_4xx": 0, "errors_5xx": 0,
                "latency_ms_sum": 0.0, "latency_hist": [0] * (len(rec.LATENCY_EDGES_MS) + 1),
            })
            for name in ("requests", "errors_4xx", "errors_5xx"):
                acc[name] += stats.get(name, 0)
            acc["latency_ms_sum"] += stats.get("latency_ms_sum", 0.0)
            for i, n in enumerate(stats.get("latency_hist", [])[: len(acc["latency_hist"])]):
                acc["latency_hist"][i] += n

    def p95(hist):
        total = sum(hist)
        if not total:
            return None
        target, running = math.ceil(0.95 * total), 0
        for i, n in enumerate(hist):
            running += n
            if running >= target:
                return rec.LATENCY_EDGES_MS[i] if i < len(rec.LATENCY_EDGES_MS) else None
        return None

    busiest = sorted(paths.items(), key=lambda kv: (-kv[1]["requests"], kv[0]))
    paths_omitted = max(0, len(busiest) - PATH_LIMIT)
    rows = {}
    for bucket, acc in sorted(busiest[:PATH_LIMIT]):
        rows[bucket] = {
            "requests": acc["requests"],
            "errors_4xx": acc["errors_4xx"],
            "errors_5xx": acc["errors_5xx"],
            "latency_ms_avg": round(acc["latency_ms_sum"] / acc["requests"], 3) if acc["requests"] else None,
            "latency_ms_p95_bucket": p95(acc["latency_hist"]),
        }
    deps, latest = {}, {}
    for moment, dependencies in view.health:
        if not (s <= moment < e):
            continue
        for name, status in dependencies.items():
            deps.setdefault(name, Counter())[status] += 1
            if name not in latest or moment > latest[name][0]:
                latest[name] = (moment, status)
    starts = sorted(v for v in view.starts.values() if s <= v < e)
    state = req.service_state
    return {
        "collected": True,
        "paths": rows,
        "paths_omitted": paths_omitted,
        "process": {
            "writer_starts": len(starts),
            "uptime_s": round(req.as_of.timestamp() - req.live.started_at.timestamp(), 3) if req.live else None,
        },
        "dependencies": {
            name: {"latest": latest[name][1], "latest_at": at(latest[name][0]), "samples": dict(c)}
            for name, c in sorted(deps.items())[:DEPENDENCY_LIMIT]
        },
        "dependencies_omitted": max(0, len(deps) - DEPENDENCY_LIMIT),
        "freshness": {
            "last_durable_at": rec.iso(req.live.durable_end) if req.live else None,
            "last_seal_at": state.get("last_seal_at"),
            "last_snapshot_at": at(max(
                (a for samples in view.snapshots.values() for a in samples), default=None
            )),
        },
        "dropped_instance_records": cov.get(None, req.start, req.end).dropped_records.get(
            rec.INSTANCE_SCOPE, 0
        ),
        "pending_instance_records": req.pending.get(rec.INSTANCE_SCOPE, 0),
    }


SECTIONS = ("kpis", "families", "series", "ranking", "heatmap", "distributions",
            "compaction", "long", "backlog", "home_activity", "consolidation_activity")


# ── per-space outcomes for the operator read (#2194) ──────────────────
# The operator view names three kinds of work; ingestion is LONG's document
# and MID-archive projection work together.
OUTCOME_GROUPS = {
    "consolidation": ("consolidation",),
    "compaction": ("compaction",),
    "ingestion": ("long_document", "long_archive"),
}
UNCLASSIFIED = "unclassified"


def failure_category(code) -> str:
    """A failure's closed machine code, never free text.

    Builders only store codes, but a stored record is not re-validated on
    read: anything that is not a code is reported as ``unclassified`` so an
    error text, path or excerpt can never reach the operator view.
    """

    return code if type(code) is str and rec.CODE_RE.fullmatch(code) else UNCLASSIFIED


def space_outcomes(view, req: Request, *, unknown, maintenance_unknown=()) -> dict:
    """Succeeded, failed and partial counts per space and outcome group.

    Only states, finish times and the closed error code of each operation are
    read: labels (requester, destination, operation id), reasons and measures
    never leave this function. Missing is not zero: a group whose collection
    did not run over the window, or a space whose history cannot be verified
    (``unknown``; ``maintenance_unknown`` for its consolidation and compaction
    jobs only), gets ``null`` counters; ``complete`` is false when the counted
    history may have gaps. A space with no generation yet has no record: zero.
    """

    overlay(view, req.buffer, req.live.writer if req.live else "", req.partitions)
    cov = Coverages(view, req)
    collected, whole, gapped = {}, {}, {}
    for group, families in OUTCOME_GROUPS.items():
        collected[group] = all(cov.collected(family) for family in families)
        coverages = [cov.get(family, req.start, req.end) for family in families]
        # A process-wide gap affects every space; a dropped record or a
        # maintenance gap only the space it names.
        whole[group] = not any(c.gaps for c in coverages)
        gapped[group] = {gap["scope"] for c in coverages for gap in c.space_gaps} | {
            scope for scope, count in req.live_dropped.items() if count}
    group_of = {family: group for group, families in OUTCOME_GROUPS.items() for family in families}
    unknown, maintenance_unknown = set(unknown), set(maintenance_unknown)
    counted = {space: {group: {"succeeded": 0, "failed": 0, "partial": 0, "last": None}
                       for group in OUTCOME_GROUPS} for space in req.spaces}
    s, e = req.start_s, req.end_s
    for row in resolve(view, req):
        meta = row[META]
        group = group_of.get(meta[M_FAMILY])
        target = counted.get(meta[M_SPACE])
        state = meta[M_STATE]
        if (group is None or target is None
                or meta[M_FAMILY] == "consolidation" and not _consolidation_work(row)):
            continue
        if state == "unknown":
            # The outcome is lost (Graph history, process restart, expired
            # observation): it may be a failure. If it could have ended inside
            # the window, this space's counts for the group are not complete.
            finished = row_time(row, T_FINISHED)
            began = min(t for t in (row_time(row, T_QUEUED), row_time(row, T_STARTED),
                                    row_time(row, T_RECORDED)) if t is not None)
            if began < e and (finished is None or finished >= s):
                gapped[group].add(meta[M_SPACE])
            continue
        if state not in ("succeeded", "failed", "partial") or not _in(row_time(row, T_FINISHED), s, e):
            continue
        cell = target[group]
        cell[state] += 1
        finished = row_time(row, T_FINISHED)
        if cell.get('latest') is None or finished > cell['latest'][0]:
            cell['latest'] = (finished, state)
        if state == "failed" and (cell["last"] is None or finished > cell["last"][0]):
            cell["last"] = (finished, failure_category(meta[M_ERROR]))
    result = {}
    for space in req.spaces:
        groups = {}
        for group in OUTCOME_GROUPS:
            cell = counted[space][group]
            known = collected[group] and space not in unknown and not (
                space in maintenance_unknown and MAINTENANCE_FAMILIES.intersection(OUTCOME_GROUPS[group]))
            last = cell["last"] if known else None
            groups[group] = {
                "succeeded": cell["succeeded"] if known else None,
                "failed": cell["failed"] if known else None,
                "partial": cell["partial"] if known else None,
                "last_failure_at": rec.iso(datetime.fromtimestamp(last[0], timezone.utc)) if last else None,
                **({"last_activity_at": rec.iso(datetime.fromtimestamp(cell['latest'][0], timezone.utc)),
                    "last_outcome": cell['latest'][1]} if known and cell.get('latest') else {}),
                "last_failure_category": last[1] if last else None,
                "complete": known and whole[group] and space not in gapped[group],
            }
        result[space] = groups
    return result


def summary(view, req: Request, *, unverified: list) -> dict:
    """Every §7.2 section; a failing section is reported, the others stay."""

    overlay(view, req.buffer, req.live.writer if req.live else "", req.partitions)
    rows = _SummaryRows(resolve(view, req))
    cov = Coverages(view, req)
    builders = {
        "home_activity": lambda: home.build(admission_totals(view, req, req.start, req.end),
                                            req, cov, unverified),
        "kpis": lambda: kpis_section(view, rows, req, cov),
        "families": lambda: families_section(view, rows, req, cov),
        "series": lambda: series_section(view, rows, req, cov),
        "consolidation_activity": lambda: consolidation_activity_section(rows, req, cov),
        "document_indexing": lambda: document_indexing_section(view, rows, req, cov, unverified),
        "ranking": lambda: ranking_section(view, rows, req, cov),
        "heatmap": lambda: heatmap_section(view, rows, req, cov),
        "distributions": lambda: distributions_section(rows, req, cov),
        "compaction": lambda: compaction_section(rows, req, cov),
        "long": lambda: long_section(view, rows, req, cov),
        "backlog": lambda: backlog_section(view, req, cov),
    }
    if req.step_s < HOUR:
        builders["agent_activity"] = lambda: agent_activity_section(view, req, cov)
        builders["work_usage"] = lambda: work_usage_section(view, req, cov, unverified)
        builders["memory_reads"] = lambda: memory_reads_section(view, req, cov, unverified)
    if req.admin:
        builders["service"] = lambda: service_section(view, req, cov)
    result, errors = {"coverage": coverage_section(cov, req, unverified)}, []
    for name, build in builders.items():
        time.sleep(.001)
        try:
            result[name] = build()
        except Exception:
            result[name] = None
            errors.append({"section": name, "code": "section_failed"})
    if not req.admin:
        result["restricted_sections"] = ["service", "long.destinations"]
    result["errors"] = errors
    return result


def response_size(response: dict) -> int:
    """Serialized size with spaced separators and ASCII escapes: the largest
    common JSON encoding of the response, so any transport stays under it."""

    return len(json.dumps(response).encode("utf-8"))


# Lists trimmed from the end, in order, after the matrix and the ranking:
# (section, key, omission counter or None).
_TRIMMABLE = (
    ("long", "destinations", "destinations_omitted"),
    ("backlog", "sizes", None),
    ("compaction", "gains_by_space", None),
)
# Sections that may be replaced by an explicit error, largest first, if
# trimming is not enough. Scope, coverage and KPIs are always kept.
_DROPPABLE = ("service", "long", "backlog", "compaction", "distributions", "heatmap",
              "ranking", "series", "families", "home_activity", "document_indexing", "consolidation_activity",
              "agent_activity", "work_usage", "memory_reads")


def fit(response: dict) -> dict:
    """Keep the whole summary under 64 KiB, never silently.

    The matrix, then the ranking, then the other bounded lists are trimmed and
    named in ``truncated_sections``. If the response is still too large, whole
    sections are replaced by ``null`` with ``code: "response_too_large"`` in
    ``errors`` (status ``partial``), largest first. The final serialized size
    is checked after every step, metadata included.
    """

    truncated = []

    def size():
        return response_size(response)

    def mark(name):
        if name not in truncated:
            truncated.append(name)

    response["truncated_sections"] = truncated
    heat, rank = response.get("heatmap"), response.get("ranking")
    while size() > MAX_RESPONSE_BYTES and heat and heat["spaces"]:
        heat["spaces"].pop()
        heat["cells"].pop()
        heat["omitted"] += 1
        mark("heatmap")
    while size() > MAX_RESPONSE_BYTES and rank and rank["rows"]:
        row = rank["rows"].pop()
        rank["others"]["spaces"] += 1
        rank["others"]["value"] += row["value"]
        mark("ranking")
    for section, key, counter in _TRIMMABLE:
        holder = response.get(section)
        items = holder.get(key) if isinstance(holder, dict) else None
        while size() > MAX_RESPONSE_BYTES and items:
            items.pop()
            if counter:
                holder[counter] = holder.get(counter, 0) + 1
            mark(f"{section}.{key}")
    while size() > MAX_RESPONSE_BYTES:
        present = [name for name in _DROPPABLE if response.get(name) is not None]
        if not present:
            break
        largest = max(present, key=lambda name: response_size({name: response[name]}))
        response[largest] = None
        response.setdefault("errors", []).append(
            {"section": largest, "code": "response_too_large"}
        )
        response["status"] = "partial"
    return response if size() <= MAX_RESPONSE_BYTES else too_large(response)


def too_large(response: dict) -> dict:
    """A bounded error envelope when even the protected metadata exceeds the cap.

    Every list in that metadata is bounded (ids ≤ 100, gaps ≤ 100, buckets
    ≤ 30), so this is defence in depth: never an oversized or cut response.
    """

    scope = response.get("scope") if isinstance(response.get("scope"), dict) else {}
    denied = scope.get("denied_spaces")
    return {
        "status": "error",
        "code": "response_too_large",
        "message": "The analytics response exceeds its size limit; narrow space_ids or the window",
        "as_of": response.get("as_of"),
        "scope": {
            "spaces_count": scope.get("spaces_count"),
            "denied_count": len(denied) if isinstance(denied, list) else None,
        },
    }


# ── operations page (§7.3) ────────────────────────────────────────────
@dataclass
class PageRequest:
    as_of: datetime
    start: datetime
    end: datetime
    partitions: dict
    families: tuple
    outcomes: frozenset
    origins: frozenset | None
    min_duration: float | None
    max_duration: float | None
    limit: int
    after: tuple | None  # (sort_at, space, family, op) of the last row returned
    live: LiveWriter | None
    buffer: list = field(default_factory=list)
    maintenance: list = field(default_factory=list)


def _row(r: OpRow) -> dict:
    duration = row_time(r, T_FINISHED) - row_time(r, T_STARTED) if row_time(r, T_STARTED) is not None and row_time(r, T_FINISHED) is not None and row_time(r, T_FINISHED) >= row_time(r, T_STARTED) else None
    wait = row_time(r, T_STARTED) - row_time(r, T_QUEUED) if row_time(r, T_QUEUED) is not None and row_time(r, T_STARTED) is not None and row_time(r, T_STARTED) >= row_time(r, T_QUEUED) else None
    return {
        "family": r[META][M_FAMILY],
        "op_id": r[OP],
        "parent_op_id": r[META][M_PARENT],
        "space_id": r[META][M_SPACE],
        "origin": r[META][M_ORIGIN],
        "channel": r[META][M_CHANNEL],
        "requested_by": r[META][M_REQUESTED_BY],
        "state": r[META][M_STATE],
        "error": r[META][M_ERROR],
        "reason": r[META][M_REASON],
        "queued_at": at(row_time(r, T_QUEUED)),
        "started_at": at(row_time(r, T_STARTED)),
        "finished_at": at(row_time(r, T_FINISHED)),
        "duration_s": round(duration, 3) if duration is not None else None,
        "wait_s": round(wait, 3) if wait is not None else None,
        "attempts": r[META][M_ATTEMPTS],
        "measures": row_measures(r) if r[LAYOUT] else {},
    }


def page_key(r: OpRow) -> tuple:
    return (-sort_at(r), r[META][M_SPACE], r[META][M_FAMILY], r[OP])


def operations(view, req: PageRequest) -> tuple[list, bool]:
    """``(page key, row)`` pairs after the cursor key, newest first, and
    whether more rows follow."""

    resolve_req = SimpleNamespace(as_of=req.as_of, live=req.live, partitions=req.partitions,
                                  maintenance=req.maintenance)
    overlay(view, req.buffer, req.live.writer if req.live else "", req.partitions)
    rows = resolve(view, resolve_req)
    s, e = req.start.timestamp(), req.end.timestamp()

    def keep(r):
        if r[META][M_FAMILY] not in req.families or r[META][M_STATE] not in req.outcomes:
            return False
        if req.origins is not None and r[META][M_ORIGIN] not in req.origins:
            return False
        if not _in(sort_at(r), s, e):
            return False
        if req.min_duration is not None or req.max_duration is not None:
            if row_time(r, T_STARTED) is None or row_time(r, T_FINISHED) is None or row_time(r, T_FINISHED) < row_time(r, T_STARTED):
                return False
            duration = row_time(r, T_FINISHED) - row_time(r, T_STARTED)
            if req.min_duration is not None and duration < req.min_duration:
                return False
            if req.max_duration is not None and duration > req.max_duration:
                return False
        return req.after is None or page_key(r) > req.after

    chosen = heapq.nsmallest(req.limit + 1, (r for r in rows if keep(r)), key=page_key)
    return [(page_key(r), _row(r)) for r in chosen[: req.limit]], len(chosen) > req.limit
