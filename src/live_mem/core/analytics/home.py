"""Bounded Home charts of confirmed admissions, independent of operations/LLMs.

Input is the existing authorized, generation-verified admission fold. Nothing
here reads SHORT, a directory, storage, or generated hourly prose.
"""
from . import records as rec
from .index import MAX_AGENTS_PER_HOUR
from uuid import UUID
import heapq

AGENT_LIMIT = 5
SPACE_LIMIT = 25
CATEGORY_LABELS = (
    ("observation", "Observation"), ("decision", "Decision"), ("todo", "To do"),
    ("insight", "Insight"), ("question", "Question"), ("progress", "Progress"),
    ("issue", "Issue"),
)
LIMITS = {
    "agents": AGENT_LIMIT, "agents_per_space_hour": MAX_AGENTS_PER_HOUR,
    "heatmap_spaces": SPACE_LIMIT, "buckets": 30, "categories": 7,
    "pagination": "none", "summary_bytes": 64 * 1024,
}


def build(total, req, cov, unverified):
    """All seven outputs share scope, event cutoff and SHORT coverage.

    Working cardinality: O(authorized spaces × buckets + distinct retained
    stable IDs in their contributing hours). Per-hour identity state is capped
    at 256 in the index; exact global ranking needs the union, never a union
    of local top fives. Response cardinality is fixed independently of scope.
    """
    whole = cov.get("short", req.start, req.end)
    authorized = set(req.spaces)
    gaps = [dict(g) for g in whole.gaps]
    gaps.extend({"from": g["from"], "to": g["to"], "cause": g["cause"]}
                for g in whole.space_gaps if g["scope"] in authorized)
    gaps.sort(key=lambda g: (g["from"], g["to"], g["cause"]))
    if not req.admin:
        gaps = [{**g, "cause": "collection_gap"} for g in gaps]
    pending = sum(n for space, n in req.pending.items() if space in authorized)
    dropped = sum(n for space, n in whole.dropped_records.items() if space in authorized)
    complete = whole.ratio == 1 and not gaps and not unverified and not dropped and not pending
    coverage = {
        "ratio": whole.ratio, "complete": complete,
        "collection_started_at": (rec.iso(cov.started("short"))
                                  if cov.started("short") else None),
        "retained_from": rec.iso(req.retained_from),
        "gaps": gaps[:100], "gap_count": len(gaps),
        "history_unverified_count": len(unverified),
        "pending_records": pending, "dropped_records": dropped,
    }
    result = {
        "status": "ok" if complete else "partial",
        "coverage": coverage, "limits": {**LIMITS, "buckets": max(LIMITS["buckets"], req.buckets)},
        "totals": {"notes_received": None, "contributing_agents": None, "active_spaces": None},
        "histogram": None, "agents": None, "heatmap": None, "categories": None,
        "unknown_category_notes": None,
    }
    if "short" not in req.families or not whole.ratio or (unverified and not req.partitions):
        result.update(status="unavailable", reason=("filtered_out" if "short" not in req.families
                                                  else "not_collected" if not whole.ratio
                                                  else "history_unverified"))
        return result

    hist = [0] * req.buckets
    spaces = {space: [counts.get(i, 0) for i in range(req.buckets)]
              for space, counts in total.space_buckets.items()}
    for counts in spaces.values():
        for bucket, count in enumerate(counts):
            hist[bucket] += count
    agents, labels, categories = total.agent_counts, total.agent_labels, total.categories
    unknown, overflow = total.unknown_agents, total.overflow

    # Project the same disjoint global gaps onto the at-most-30 buckets.
    # Recomputing coverage from every retained segment for each bucket would
    # multiply the existing read budget by 30 for identical evidence.
    intervals = [(rec.parse_time(g["from"]), rec.parse_time(g["to"])) for g in whole.gaps]
    space_intervals = [(rec.parse_time(g["from"]), rec.parse_time(g["to"]))
                       for g in whole.space_gaps if g["scope"] in authorized]
    bucket_coverage = []
    for i in range(req.buckets):
        start = req.start + i * req.step
        end = min(start + req.step, req.end)
        missing = sum((min(e, end) - max(s, start)).total_seconds()
                      for s, e in intervals if s < end and e > start)
        seconds = (end - start).total_seconds()
        ratio = round(1 - missing / seconds, 6) if seconds > 0 else None
        scoped_gaps = any(s < end and e > start for s, e in space_intervals)
        bucket_coverage.append({
            "ratio": ratio,
            "complete": ratio == 1 and not missing and not scoped_gaps
                        and not unverified and not pending and not dropped,
            "partial_window": end < start + req.step,
        })

    # Zero is observed only where collection ran. With no coverage, positive
    # observations remain useful lower bounds; empty cells remain unknown.
    def observed(counts):
        return [n if n or bucket_coverage[i]["ratio"] else None for i, n in enumerate(counts)]

    order = sorted(spaces, key=lambda s: (-sum(spaces[s]), s))
    shown, omitted = order[:SPACE_LIMIT], order[SPACE_LIMIT:]
    remainder = [sum(spaces[s][i] for s in omitted) for i in range(req.buckets)]
    ranking = {
        "population": "identified_contributors", "complete": complete and not unknown and not overflow,
        "available": not overflow, "unknown_notes": unknown,
        "rows": None, "others": None,
    }
    if overflow:
        ranking["reason"] = "agent_overflow"
        result["status"] = "partial"
    else:
        # The exact union can contain far more than 256 IDs across hours and
        # spaces. Keep all counts, but select only five instead of sorting it.
        ranked = heapq.nsmallest(AGENT_LIMIT, agents, key=lambda ident: (-agents[ident], ident))
        # The current name this caller may see (#3382), else the first label stored with the notes. ``total``
        # is shared by other sections of the read: names are applied here, never written into it.
        ranking["rows"] = [{"agent_id": str(UUID(bytes=ident)),
                            "display_name": req.agent_name(ident, labels.get(ident)),
                            "notes": agents[ident]} for ident in ranked]
        ranking["others"] = {"agents": len(agents) - len(ranked),
                             "notes": sum(agents.values()) - sum(agents[ident] for ident in ranked)}
        if unknown:
            ranking["reason"] = "unknown_authors"
        elif not complete:
            ranking["reason"] = "incomplete_history"
    result.update(
        totals={"notes_received": total.count,
                "contributing_agents": None if unknown or overflow else len(agents),
                "active_spaces": len(spaces)},
        histogram=observed(hist), agents=ranking,
        heatmap={"spaces": shown, "cells": [observed(spaces[s]) for s in shown],
                 "others": {"spaces": len(omitted), "counts": observed(remainder)},
                 "omitted": len(omitted)},
        categories=[{"category": code, "label": label, "notes": categories[code]}
                    for code, label in CATEGORY_LABELS],
        unknown_category_notes=total.count - sum(categories[c] for c, _ in CATEGORY_LABELS),
    )
    result["coverage"]["buckets"] = bucket_coverage
    result["coverage"]["agent_counts_complete"] = not overflow
    # An empty observed fragment cannot certify a zero for missing history.
    # Positive counts above are explicit observed lower bounds under coverage.
    for name, value in tuple(result["totals"].items()):
        if value == 0 and not complete:
            result["totals"][name] = None
            result["totals"][name + "_reason"] = "incomplete_history"
    if unknown or overflow:
        result["status"] = "partial"
        result["totals"]["contributing_agents_reason"] = ("agent_overflow" if overflow
                                                          else "unknown_authors")
    return result
