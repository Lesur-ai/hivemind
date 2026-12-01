# -*- coding: utf-8 -*-
"""Analytics record schema v1 (PORTAL_ANALYTICS_V170.md §6.2, ADR-0032).

Records are derived, instance-local and non-authoritative. Builders validate
on the write side so no free text, note body, prompt, raw error or secret can
be stored: labels are bounded, errors are closed codes and family measures are
numbers, booleans or UTC times only. Parsing on the read side fails closed for
a whole object on an unknown version or kind and ignores unknown fields.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from datetime import datetime, timedelta, timezone

SCHEMA_VERSION = 1
PREFIX = "_system/analytics/v1/"

KINDS = frozenset({"admission", "operation", "snapshot", "service", "lifecycle"})
OPERATION_FAMILIES = frozenset(
    {"consolidation", "compaction", "long_document", "long_archive"}
)
# Their queues never survive a process stop (§6.5).
IN_PROCESS_FAMILIES = frozenset({"consolidation", "compaction"})
TERMINAL_STATES = frozenset(
    {"succeeded", "partial", "failed", "cancelled", "no_action", "skipped", "unknown"}
)
ACTIVE_STATES = frozenset({"queued", "running", "blocked"})
ORIGINS = frozenset({"manual", "automatic", "gc"})
CHANNELS = frozenset({"mcp", "portal"})
LIFECYCLE_EVENTS = frozenset({"writer_started", "writer_active", "writer_stopped"})
# What a writer collects, recorded on ``writer_started`` and on the first flush
# of every UTC day (``writer_active``), so a family a writer did not collect is
# a coverage gap, never observed zero (§3.12). A writer that recorded none
# collected nothing. Each emitter lot adds its domains to COLLECTED_DOMAINS.
COLLECTION_DOMAINS = frozenset(
    {
        "short", "consolidation", "compaction", "long_document", "long_archive",
        "space_snapshot", "destination_snapshot", "service", "work_usage",
        "memory_reads",
    }
)
# STATS-2 (#695) and STATS-3 (#696) emitters are integrated on 1.7.0.
COLLECTED_DOMAINS = COLLECTION_DOMAINS
# Model tokens and MID file writes of a space's own work, per minute (#2170). A
# space snapshot with this sample code, cumulative per writer, space and block:
# ``block_at`` plus the non-zero counters of each minute of the block. Readers
# that do not know the code keep it as an unrelated space sample.
USAGE_SAMPLE = "work_usage"
USAGE_BLOCK_MINUTES = 5
# ``mid_files_uncertain``: MID writes whose outcome is unknown (the write raised
# or was cancelled and may have persisted): that minute's file count is unknown.
USAGE_COUNTERS = ("prompt_tokens", "completion_tokens", "unmeasured_calls", "mid_files_written",
                  "mid_files_uncertain")
# Successful agent reads of SHORT, MID and LONG per space and minute (#2171): a
# space snapshot with this sample code, cumulative per writer, space and block
# like ``work_usage``: ``block_at`` plus the non-zero ``<tier>_<minute>`` counts.
READS_SAMPLE = "memory_reads"
READ_TIERS = ("short", "mid", "long")
CATEGORIES = frozenset(
    {"observation", "decision", "todo", "insight", "question", "progress", "issue"}
)
DEPENDENCY_STATUSES = frozenset({"ok", "warning", "error"})
# HTTP latency histogram upper edges in ms (§4.7); one more bin holds +inf.
LATENCY_EDGES_MS = (5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000)
# Drop counts of records that belong to no space (service, lifecycle).
INSTANCE_SCOPE = "_instance"

SPACE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$", re.ASCII)
CODE_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$", re.ASCII)
WRITER_RE = re.compile(r"^[0-9a-f]{32}$", re.ASCII)
GEN_RE = re.compile(r"^[0-9a-f]{32}$", re.ASCII)
RECORD_ID_RE = re.compile(r"^[0-9a-f]{32}$", re.ASCII)

_COMMON_FIELDS = frozenset({"v", "kind", "id", "recorded_at", "writer", "space", "gen"})
_OPERATION_FIELDS = frozenset(
    {
        "family", "op", "rev", "state", "origin", "channel", "requested_by",
        "parent", "queued_at", "started_at", "finished_at", "error", "reason",
        "attempts", "destination",
    }
)
_MAX_MEASURES = 32
_MAX_LABEL = 128


class RecordError(ValueError):
    """A record or analytics object violates schema v1."""


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def iso(value: datetime) -> str:
    if type(value) is not datetime or value.tzinfo is None:
        raise RecordError("time_not_aware")
    return value.astimezone(timezone.utc).isoformat(timespec="milliseconds")


_ZERO_UTC_OFFSET = timedelta(0)


def parse_time(value: object) -> datetime:
    if type(value) is not str or not 10 <= len(value) <= 40:
        raise RecordError("time_malformed")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise RecordError("time_malformed") from None
    if parsed.tzinfo is None or parsed.utcoffset() != _ZERO_UTC_OFFSET:
        raise RecordError("time_not_utc")
    return parsed


def truncate_ms(value: datetime) -> datetime:
    """The stored precision of every analytics time."""

    return value.replace(microsecond=value.microsecond - value.microsecond % 1000)


def next_midnight(value: datetime) -> datetime:
    day = value.astimezone(timezone.utc).date()
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc) + timedelta(days=1)


def record_id(*parts: object) -> str:
    raw = json.dumps(list(parts), separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()[:32]


def finalize(record: dict, *, writer: str, gen: str | None) -> dict:
    """Bind writer and generation, then derive the deterministic id (§6.5).

    Observation identities hash ``(kind, space, gen, ...)`` and exclude the
    writer, so a replayed observation deduplicates; service and lifecycle
    records describe one process and include the writer. The private identity
    input (for an admission, the note object key digest) is never stored.
    """

    result = {k: v for k, v in record.items() if k not in ("_ident", "_bind")}
    result["writer"] = writer
    kind = result["kind"]
    if "space" in result:
        result["gen"] = gen
        result["id"] = record_id(kind, result["space"], gen, *record["_ident"])
    elif kind in ("service", "lifecycle"):
        result["id"] = record_id(kind, writer, *record["_ident"])
    else:
        result["id"] = record_id(kind, None, None, *record["_ident"])
    return result


_LABEL_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")


def _label(value: object, *, optional: bool = True) -> str | None:
    if value is None and optional:
        return None
    if (
        type(value) is not str
        or not 1 <= len(value) <= _MAX_LABEL
        or _LABEL_CONTROL_RE.search(value)
    ):
        raise RecordError("label_invalid")
    return value


def _code(value: object, *, optional: bool = True) -> str | None:
    if value is None and optional:
        return None
    if type(value) is not str or not CODE_RE.fullmatch(value):
        raise RecordError("code_invalid")
    return value


def _closed(value: object, allowed: frozenset, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    if type(value) is not str or value not in allowed:
        raise RecordError("value_not_allowed")
    return value


def _count(value: object, *, optional: bool = True) -> int | None:
    if value is None and optional:
        return None
    if type(value) is not int or value < 0:
        raise RecordError("count_invalid")
    return value


def _time(value: object, *, optional: bool = True) -> str | None:
    if value is None and optional:
        return None
    if type(value) is datetime:
        return iso(value)
    parse_time(value)
    return value


def _space(value: object) -> str:
    if type(value) is not str or not SPACE_ID_RE.fullmatch(value):
        raise RecordError("space_invalid")
    return value


def _measures(values: object, reserved: frozenset) -> dict:
    """Numbers, booleans and ``*_at`` UTC times only; never free text."""

    if values is None:
        return {}
    if type(values) is not dict or len(values) > _MAX_MEASURES:
        raise RecordError("measures_invalid")
    result = {}
    for key, value in values.items():
        if type(key) is not str or not CODE_RE.fullmatch(key) or key in reserved:
            raise RecordError("measure_name_invalid")
        if key.endswith("_at"):
            result[key] = _time(value)
        elif value is None or type(value) in (bool, int):
            result[key] = value
        elif type(value) is float and math.isfinite(value):
            result[key] = value
        else:
            raise RecordError("measure_value_invalid")
    return result


_UNSET_LABEL = object()


def admission(
    *, space: str, note_key: str, admitted_at, size: int, agent=None, category: str,
    agent_id: str | None = None, agent_display_name=_UNSET_LABEL,
) -> dict:
    """One SHORT admission; ``note_key`` only feeds the id and is not stored."""

    if type(note_key) is not str or not note_key:
        raise RecordError("note_key_invalid")
    if agent_display_name is _UNSET_LABEL:
        agent_display_name = agent if agent != agent_id else None
    return {
        "v": SCHEMA_VERSION,
        "kind": "admission",
        "space": _space(space),
        "admitted_at": _time(admitted_at, optional=False),
        "bytes": _count(size, optional=False),
        "agent": _label(agent),
        "agent_id": stable_agent_id(agent_id),
        "agent_display_name": _label(agent_display_name),
        "category": _closed(category, CATEGORIES),
        "_ident": (hashlib.sha256(note_key.encode("utf-8")).hexdigest(),),
    }


def stable_agent_id(value):
    """Optional canonical agent UUID; display labels never supply identity.

    Unknown/malformed extensions in older history are treated as unknown by
    readers. Builders reject malformed newly supplied identities.
    """
    if value is None:
        return None
    if type(value) is not str or not _AGENT_UUID_RE.fullmatch(value):
        raise RecordError("agent_id_invalid")
    return value


_AGENT_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def operation(
    *,
    space: str,
    family: str,
    op: str,
    rev: int,
    state: str,
    origin=None,
    channel=None,
    requested_by=None,
    parent=None,
    queued_at=None,
    started_at=None,
    finished_at=None,
    error=None,
    reason=None,
    attempts=None,
    destination=None,
    measures=None,
) -> dict:
    """One revision of an operation; the latest revision wins (§6.5)."""

    record = {
        "v": SCHEMA_VERSION,
        "kind": "operation",
        "space": _space(space),
        "family": _closed(family, OPERATION_FAMILIES),
        "op": _label(op, optional=False),
        "rev": _count(rev, optional=False),
        "state": _closed(state, TERMINAL_STATES | ACTIVE_STATES),
        "origin": _closed(origin, ORIGINS, optional=True),
        "channel": _closed(channel, CHANNELS, optional=True),
        "requested_by": _label(requested_by),
        "parent": _label(parent),
        "queued_at": _time(queued_at),
        "started_at": _time(started_at),
        "finished_at": _time(finished_at),
        "error": _code(error),
        "reason": _code(reason),
        "attempts": _count(attempts),
        "destination": _label(destination),
    }
    record.update(_measures(measures, _COMMON_FIELDS | _OPERATION_FIELDS))
    record["_ident"] = (record["family"], record["op"], record["rev"])
    return record


def snapshot(*, as_of, space=None, destination=None, gauges=None, sample=None) -> dict:
    """A gauge sample of a space or of one LONG destination, never summed."""

    if (space is None) == (destination is None):
        raise RecordError("snapshot_scope_invalid")
    record = {"v": SCHEMA_VERSION, "kind": "snapshot", "as_of": _time(as_of, optional=False)}
    if space is not None:
        record["space"] = _space(space)
        ident = (record["as_of"],)
    else:
        record["destination"] = _label(destination, optional=False)
        ident = (record["destination"], record["as_of"])
    if sample is not None:
        record["sample"] = _code(sample, optional=False)
        ident = (record["sample"], *ident)
    record.update(_measures(gauges, _COMMON_FIELDS | {"as_of", "destination", "sample"}))
    record["_ident"] = ident
    return record


def service_interval(*, start, end, paths: dict) -> dict:
    """Per-process HTTP deltas of one flush interval; never cross-process."""

    if type(paths) is not dict or len(paths) > 64:
        raise RecordError("paths_invalid")
    clean = {}
    for bucket, stats in paths.items():
        _label(bucket, optional=False)
        if type(stats) is not dict:
            raise RecordError("paths_invalid")
        hist = stats.get("latency_hist")
        if (
            type(hist) is not list
            or len(hist) != len(LATENCY_EDGES_MS) + 1
            or any(type(n) is not int or n < 0 for n in hist)
        ):
            raise RecordError("histogram_invalid")
        latency = stats.get("latency_ms_sum")
        if type(latency) not in (int, float) or not math.isfinite(latency) or latency < 0:
            raise RecordError("latency_invalid")
        clean[bucket] = {
            "requests": _count(stats.get("requests"), optional=False),
            "errors_4xx": _count(stats.get("errors_4xx"), optional=False),
            "errors_5xx": _count(stats.get("errors_5xx"), optional=False),
            "latency_ms_sum": round(float(latency), 3),
            "latency_hist": list(hist),
        }
    record = {
        "v": SCHEMA_VERSION,
        "kind": "service",
        "from": _time(start, optional=False),
        "to": _time(end, optional=False),
        "paths": clean,
    }
    record["_ident"] = ("http", record["from"], record["to"])
    return record


def health_sample(*, at, dependencies: dict) -> dict:
    """Hourly dependency statuses equivalent to ``GET /health`` (§4.7)."""

    if type(dependencies) is not dict or not 1 <= len(dependencies) <= 8:
        raise RecordError("dependencies_invalid")
    clean = {_code(k, optional=False): _closed(v, DEPENDENCY_STATUSES) for k, v in dependencies.items()}
    record = {
        "v": SCHEMA_VERSION,
        "kind": "service",
        "from": _time(at, optional=False),
        "to": _time(at, optional=False),
        "dependencies": clean,
    }
    record["_ident"] = ("health", record["from"])
    return record


def lifecycle(*, event: str, at, collects=None) -> dict:
    record = {
        "v": SCHEMA_VERSION,
        "kind": "lifecycle",
        "event": _closed(event, LIFECYCLE_EVENTS),
        "at": _time(at, optional=False),
    }
    if collects is not None:
        if record["event"] == "writer_stopped" or not isinstance(collects, (set, frozenset, list, tuple)):
            raise RecordError("collects_invalid")
        record["collects"] = sorted({_closed(d, COLLECTION_DOMAINS) for d in collects})
    record["_ident"] = (record["event"], record["at"])
    return record


def parse_stored_record(value: object) -> dict:
    """Validate the common envelope of one stored record (read side)."""

    if type(value) is not dict:
        raise RecordError("record_not_object")
    version = value.get("v")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise RecordError("unknown_version")
    if value.get("kind") not in KINDS:
        raise RecordError("unknown_kind")
    if type(value.get("id")) is not str or not RECORD_ID_RE.fullmatch(value["id"]):
        raise RecordError("id_invalid")
    if type(value.get("writer")) is not str or not WRITER_RE.fullmatch(value["writer"]):
        raise RecordError("writer_invalid")
    parse_time(value.get("recorded_at"))
    if "space" in value:
        _space(value["space"])
        gen = value.get("gen")
        if gen is not None and (type(gen) is not str or not GEN_RE.fullmatch(gen)):
            raise RecordError("gen_invalid")
    if value["kind"] == "snapshot" and "sample" in value:
        _code(value["sample"], optional=False)
    if value["kind"] == "operation":
        _closed(value.get("family"), OPERATION_FAMILIES)
        _label(value.get("op"), optional=False)
        _count(value.get("rev"), optional=False)
        _closed(value.get("state"), TERMINAL_STATES | ACTIVE_STATES)
    return value


def revision_key(record: dict) -> tuple:
    """Order of revisions: terminal over active, then ``rev``, then time."""

    return (
        record["state"] in TERMINAL_STATES,
        record["rev"],
        parse_time(record["recorded_at"]),
    )


def operation_identity(record: dict) -> tuple:
    return (record.get("space"), record.get("gen"), record["family"], record["op"])
