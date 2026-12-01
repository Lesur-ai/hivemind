# -*- coding: utf-8 -*-
"""Coverage and operation resolution over loaded days (contract §6.5, §7.2).

Coverage is the union of durable segment intervals plus, for the live writer,
the interval it has accepted but not yet made durable. Missing collection is
reported as gaps with a cause, never turned into zero activity.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from .records import (
    ACTIVE_STATES,
    IN_PROCESS_FAMILIES,
    iso,
    operation_identity,
    parse_time,
    revision_key,
)
from .store import day_start


S_KEY, S_WRITER, S_SEQ, S_START, S_END, S_DROPPED, S_PART, S_PARTS = range(8)


def compact_segment(info):
    """Lossless immutable RAM header; raw loaders still return SegmentInfo."""
    if type(info) is tuple:
        return info
    return (info.key, info.writer, info.seq, info.start, info.end,
            tuple(sorted(info.dropped_by_space.items())), info.part, info.parts)


@dataclass(frozen=True)
class LiveWriter:
    """The in-process writer's not-yet-durable state at read time."""

    writer: str
    started_at: datetime
    durable_end: datetime
    pending_records: int


@dataclass
class Coverage:
    start: datetime
    end: datetime
    ratio: float | None
    complete: bool
    collection_started_at: datetime | None
    gaps: list = field(default_factory=list)
    space_gaps: list = field(default_factory=list)
    dropped_records: dict = field(default_factory=dict)
    pending_records: int = 0


def _merge(intervals):
    merged = []
    for start, end in sorted(intervals):
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def _subtract(intervals, removed):
    result = []
    for start, end in intervals:
        pieces = [(start, end)]
        for r_start, r_end in removed:
            next_pieces = []
            for p_start, p_end in pieces:
                if r_end <= p_start or r_start >= p_end:
                    next_pieces.append((p_start, p_end))
                    continue
                if p_start < r_start:
                    next_pieces.append((p_start, r_start))
                if r_end < p_end:
                    next_pieces.append((r_end, p_end))
            pieces = next_pieces
        result.extend(pieces)
    return result


def _clip(intervals, start, end):
    return [(max(s, start), min(e, end)) for s, e in intervals if e > start and s < end]


def complete_segments(days) -> list:
    """Segments whose interval is fully proven: every part of it was read.

    A flush interval may be written as several parts; one part alone never
    proves that the records of the missing parts were persisted.
    """

    groups: dict = {}
    for d in days:
        for s in d.segments:
            info = compact_segment(s)
            key = (info[S_WRITER], info[S_START], info[S_END], info[S_PARTS])
            members = groups.get(key)
            if members is None:
                groups[key] = s if info[S_PARTS] == 1 else [s]
            elif isinstance(members, list):
                members.append(s)
            else:
                groups[key] = [members, s]
    complete = []
    for (_, _, _, parts), members in groups.items():
        if isinstance(members, list):
            if {compact_segment(m)[S_PART] for m in members} == set(range(parts)):
                complete.extend(members)
        elif compact_segment(members)[S_PART] == 0:
            complete.append(members)

    return complete


def compute_coverage(
    days,
    start: datetime,
    end: datetime,
    *,
    live: LiveWriter | None = None,
    collection_started_at: datetime | None = None,
    retained_from: datetime | None = None,
    proven: list | None = None,
) -> Coverage:
    """Coverage of ``[start, end)`` from loaded days.

    ``collection_started_at`` should be the earliest retained collection time
    when the caller knows it; otherwise the earliest loaded interval is used.
    Gaps before ``retained_from`` (the oldest retained day) are reported as
    ``retention_expired``. ``proven`` may reuse complete-group validation of
    these same headers, filtered only by whole writer/start-day groups.
    """

    proven = complete_segments(days) if proven is None else proven
    durable = [(s[S_START], s[S_END]) for s in map(compact_segment, proven)]
    unreadable = [
        (day_start(d.day), day_start(d.day) + timedelta(days=1)) for d in days if d.unreadable
    ]
    intervals = list(durable)
    if live is not None:
        intervals.append((live.durable_end, end))
    covered = _merge(_subtract(_clip(_merge(intervals), start, end), _merge(unreadable)))
    if collection_started_at is None:
        candidates = [s for s, _ in durable] + ([live.started_at] if live else [])
        collection_started_at = min(candidates) if candidates else None

    raw_gaps = []
    for g_start, g_end in _subtract([(start, end)], covered):
        if retained_from is not None and g_start < retained_from < g_end:
            raw_gaps += [(g_start, retained_from), (retained_from, g_end)]
        else:
            raw_gaps.append((g_start, g_end))
    gaps = []
    for g_start, g_end in raw_gaps:
        if retained_from is not None and g_end <= retained_from:
            cause = "retention_expired"
        elif any(g_start < u_end and g_end > u_start for u_start, u_end in unreadable):
            cause = "source_unreachable"
        elif collection_started_at is None or g_end <= collection_started_at:
            cause = "collection_not_started"
        else:
            cause = "process_down"
        gaps.append({"from": iso(g_start), "to": iso(g_end), "cause": cause})

    space_gaps, dropped = [], {}
    for d in days:
        for s in map(compact_segment, d.segments):
            if not s[S_DROPPED] or s[S_END] <= start or s[S_START] >= end:
                continue
            for scope, count in s[S_DROPPED]:
                dropped[scope] = dropped.get(scope, 0) + count
                space_gaps.append(
                    {
                        "scope": scope,
                        "from": iso(max(s[S_START], start)),
                        "to": iso(min(s[S_END], end)),
                        "cause": "buffer_dropped",
                    }
                )

    total = (end - start).total_seconds()
    covered_seconds = sum((e - s).total_seconds() for s, e in covered)
    ratio = round(covered_seconds / total, 6) if total > 0 else None
    return Coverage(
        start=start,
        end=end,
        ratio=ratio,
        complete=not gaps and not space_gaps,
        collection_started_at=collection_started_at,
        gaps=gaps,
        space_gaps=space_gaps,
        dropped_records=dropped,
        pending_records=live.pending_records if live else 0,
    )


def writer_coverage_ends(days) -> dict:
    """Last durable coverage end of every writer seen in ``days``."""

    ends = {}
    for s in map(compact_segment, complete_segments(days)):
        if s[S_WRITER] not in ends or s[S_END] > ends[s[S_WRITER]]:
            ends[s[S_WRITER]] = s[S_END]
    return ends


def resolve_operations(records, *, writer_ends: dict, live_writer: str | None) -> dict:
    """Winning revision per operation identity, with restart classification.

    An in-process operation (consolidation, compaction) whose winning revision
    is still active and was recorded by a writer that is no longer live becomes
    ``unknown`` (``process_restarted``) at that writer's last durable coverage
    end. LONG operations live outside the process and keep their revision.
    """

    winners = {}
    for record in records:
        if record.get("kind") != "operation":
            continue
        identity = operation_identity(record)
        current = winners.get(identity)
        if current is None or revision_key(record) > revision_key(current):
            winners[identity] = record
    for identity, record in winners.items():
        if (
            record["state"] in ACTIVE_STATES
            and record["family"] in IN_PROCESS_FAMILIES
            and record["writer"] != live_writer
        ):
            end = writer_ends.get(record["writer"]) or parse_time(record["recorded_at"])
            winners[identity] = {
                **record,
                "state": "unknown",
                "reason": "process_restarted",
                "finished_at": iso(end),
            }
    return winners
