# -*- coding: utf-8 -*-
"""Hourly summary objects under ``_system/hourly/v1/`` (#1456).

Every object is created once and never rewritten. An hour directory is bound
to one analytics generation of its space (``PORTAL_ANALYTICS_V170.md`` §6.6),
so a deleted, recreated or restored space never sees another incarnation's
summaries. Objects hold source references and lineage, never note text.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone

from ..analytics.records import GEN_RE, SPACE_ID_RE, RecordError, iso, parse_time

PREFIX = "_system/hourly/v1/"
HOURS_PREFIX = PREFIX + "h/"
SCHEMA_VERSION = 1
PROMPT_VERSION = "hour-v1"
MAX_REVISIONS = 2  # revision 0 and one late revision
MAX_ATTEMPTS = 2  # provider requests per revision, across processes
MAX_OBJECT_BYTES = 256 * 1024

STATES = ("proposed", "implemented", "tested", "blocked", "observed")
FAILURE_CODES = (
    "auth", "quota_exhausted", "rate_limited", "timeout", "unsupported",
    "invalid_request", "content_rejected", "invalid_response", "unavailable",
    "invalid_output", "attempts_exhausted", "source_unavailable",
)
_HOUR_DIR_RE = re.compile(r"^(\d{8})/(\d{2})/$", re.ASCII)
_STAMP_RE = re.compile(r"^\d{8}T\d{6}$", re.ASCII)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$", re.ASCII)
_TRASH_ID_RE = re.compile(r"^\d{8}T\d{6}-[0-9a-f]{64}$", re.ASCII)
_IDENTITY_RE = re.compile(r"^[0-9a-f]{16}$", re.ASCII)
_LABEL_MAX = 256


def floor_hour(value: datetime) -> datetime:
    value = value.astimezone(timezone.utc)
    return value.replace(minute=0, second=0, microsecond=0)


def hour_stamp(hour: datetime) -> str:
    """``YYYYMMDDTHH``: the SHORT and trash key prefix of the hour."""

    return hour.strftime("%Y%m%dT%H")


def space_prefix(space_id: str) -> str:
    return f"{HOURS_PREFIX}{space_id}/"


def generation_prefix(space_id: str, gen: str) -> str:
    return f"{space_prefix(space_id)}{gen}/"


def day_prefix(space_id: str, gen: str, day: str) -> str:
    return f"{generation_prefix(space_id, gen)}{day}/"


def hour_prefix(space_id: str, gen: str, hour: datetime) -> str:
    _check_scope(space_id, gen)
    if hour != floor_hour(hour):
        raise RecordError("hour_not_aligned")
    return f"{generation_prefix(space_id, gen)}{hour.strftime('%Y%m%d/%H')}/"


def revision_key(space_id: str, gen: str, hour: datetime, rev: int) -> str:
    return f"{hour_prefix(space_id, gen, hour)}rev-{_rev(rev)}.json"


def attempt_key(space_id: str, gen: str, hour: datetime, rev: int, attempt: int) -> str:
    if type(attempt) is not int or not 1 <= attempt <= MAX_ATTEMPTS:
        raise RecordError("attempt_invalid")
    return f"{hour_prefix(space_id, gen, hour)}rev-{_rev(rev)}-att-{attempt}.json"


def outcome_key(space_id: str, gen: str, hour: datetime, rev: int) -> str:
    return f"{hour_prefix(space_id, gen, hour)}rev-{_rev(rev)}-out.json"


def late_key(space_id: str, gen: str, hour: datetime, checkpoint: int) -> str:
    if type(checkpoint) is not int or checkpoint not in (1, 2):
        raise RecordError("checkpoint_invalid")
    return f"{hour_prefix(space_id, gen, hour)}late-{checkpoint}.json"


def parse_hour_dir(relative: str) -> datetime:
    """``YYYYMMDD/HH/`` below a generation prefix → aligned UTC hour."""

    match = _HOUR_DIR_RE.fullmatch(relative)
    if match is None:
        raise RecordError("hour_dir_invalid")
    try:
        return datetime.strptime(match.group(1) + match.group(2), "%Y%m%d%H").replace(
            tzinfo=timezone.utc
        )
    except ValueError:
        raise RecordError("hour_dir_invalid") from None


def _rev(rev: int) -> int:
    if type(rev) is not int or not 0 <= rev < MAX_REVISIONS:
        raise RecordError("revision_invalid")
    return rev


def _check_scope(space_id: object, gen: object) -> None:
    if type(space_id) is not str or not SPACE_ID_RE.fullmatch(space_id):
        raise RecordError("space_invalid")
    if type(gen) is not str or not GEN_RE.fullmatch(gen):
        raise RecordError("gen_invalid")


def identity(source_key: str, sha256: str) -> str:
    """Short stable digest of a source identity, used for late-source sets."""

    return hashlib.sha256(f"{source_key}\0{sha256}".encode("utf-8")).hexdigest()[:16]


def source_set_digest(sources: list[dict]) -> str:
    lines = sorted(f"{s['key']}\0{s['sha256']}" for s in sources)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def encode(document: dict) -> str:
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(text.encode("utf-8")) > MAX_OBJECT_BYTES:
        raise RecordError("object_too_large")
    return text


def _label(value: object, *, optional: bool = False) -> None:
    if optional and value is None:
        return
    if type(value) is not str or len(value) > _LABEL_MAX or any(ord(c) < 32 for c in value):
        raise RecordError("label_invalid")


def _int(value: object, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise RecordError("count_invalid")
    return value


def _check_source(source: object, space_id: str, hour: datetime) -> None:
    if type(source) is not dict:
        raise RecordError("source_invalid")
    allowed = {"key", "sha256", "trash", "bytes", "stamp", "agent", "category",
               "agent_id", "owner_kind", "owner_id", "origin"}
    if not set(source) <= allowed:
        raise RecordError("source_invalid")
    key, stamp = source.get("key"), source.get("stamp")
    live = f"{space_id}/live/"
    if (type(key) is not str or not key.startswith(live) or "/" in key[len(live):]
            or not key.endswith(".md") or type(stamp) is not str or not _STAMP_RE.fullmatch(stamp)
            or not key[len(live):].startswith(stamp) or not stamp.startswith(hour_stamp(hour))):
        raise RecordError("source_invalid")
    if type(source.get("sha256")) is not str or not _HEX64_RE.fullmatch(source["sha256"]):
        raise RecordError("source_invalid")
    if type(source.get("trash")) is not str or not _TRASH_ID_RE.fullmatch(source["trash"]):
        raise RecordError("source_invalid")
    _int(source.get("bytes"), 1)
    _label(source.get("agent"))
    _label(source.get("category"))
    for name in ("agent_id", "owner_kind", "owner_id", "origin"):
        _label(source.get(name), optional=True)


def parse(text: object, *, kind: str, space_id: str, gen: str, hour: datetime,
          rev: int | None = None) -> dict:
    """Validate one stored object against the key it was read from."""

    if type(text) is not str or len(text.encode("utf-8")) > MAX_OBJECT_BYTES:
        raise RecordError("object_invalid")
    try:
        document = json.loads(text)
    except ValueError:
        raise RecordError("object_not_json") from None
    if type(document) is not dict:
        raise RecordError("object_invalid")
    version = document.get("v")
    if type(version) is not int or version != SCHEMA_VERSION:
        raise RecordError("unknown_version")
    if (document.get("kind") != kind or document.get("space") != space_id
            or document.get("gen") != gen or document.get("hour") != iso(hour)):
        raise RecordError("object_scope_mismatch")
    if rev is not None and document.get("rev") != rev:
        raise RecordError("object_scope_mismatch")
    if kind == "revision":
        _check_revision(document, space_id, hour)
    elif kind == "attempt":
        _int(document.get("attempt"), 1)
        parse_time(document.get("claimed_at"))
        parse_time(document.get("lease_until"))
    elif kind == "outcome":
        _check_outcome(document)
    elif kind == "late":
        if document.get("checkpoint") not in (1, 2) or document.get("rev") not in range(MAX_REVISIONS):
            raise RecordError("checkpoint_invalid")
        _int(document.get("count"), 1)
        parse_time(document.get("observed_at"))
    else:
        raise RecordError("kind_invalid")
    return document


def _check_revision(document: dict, space_id: str, hour: datetime) -> None:
    sources, seen = document.get("sources"), document.get("seen")
    if type(document.get("prompt")) is not str or not 1 <= len(document["prompt"]) <= 32:
        raise RecordError("prompt_invalid")
    if type(sources) is not list or not sources:
        raise RecordError("revision_invalid")
    for source in sources:
        _check_source(source, space_id, hour)
    if source_set_digest(sources) != document.get("source_set"):
        raise RecordError("revision_digest_mismatch")
    if type(seen) is not list or any(type(i) is not str or not _IDENTITY_RE.fullmatch(i) for i in seen):
        raise RecordError("revision_invalid")
    if not {identity(s["key"], s["sha256"]) for s in sources} <= set(seen):
        raise RecordError("revision_invalid")
    coverage = document.get("coverage")
    if type(coverage) is not dict:
        raise RecordError("revision_invalid")
    for name in ("listed", "captured", "omitted", "unreadable", "truncated"):
        _int(coverage.get(name))
    parse_time(document.get("captured_at"))


def _check_outcome(document: dict) -> None:
    parse_time(document.get("finished_at"))
    _int(document.get("attempts"))
    if type(document.get("source_set")) is not str or not _HEX64_RE.fullmatch(document["source_set"]):
        raise RecordError("outcome_invalid")
    status = document.get("status")
    if status == "failed":
        if document.get("category") not in FAILURE_CODES:
            raise RecordError("outcome_invalid")
        return
    if status != "summary":
        raise RecordError("outcome_invalid")
    title, sentences = document.get("title"), document.get("sentences")
    _label(title)
    if type(sentences) is not list or not 1 <= len(sentences) <= 2:
        raise RecordError("outcome_invalid")
    for sentence in sentences:
        if (type(sentence) is not dict or set(sentence) != {"text", "state", "sources"}
                or type(sentence["text"]) is not str or sentence["state"] not in STATES
                or type(sentence["sources"]) is not list or not sentence["sources"]
                or any(type(i) is not int or i < 0 for i in sentence["sources"])):
            raise RecordError("outcome_invalid")
    contributors = document.get("contributors")
    if type(contributors) is not list or len(contributors) > 64:
        raise RecordError("outcome_invalid")
    for contributor in contributors:
        _label(contributor)
    usage = document.get("usage")
    if usage is not None and (type(usage) is not dict or any(
            v is not None and (type(v) is not int or v < 0) for v in usage.values())):
        raise RecordError("outcome_invalid")


def hour_bounds(hour: datetime) -> tuple[str, str]:
    return iso(hour), iso(hour + timedelta(hours=1))
