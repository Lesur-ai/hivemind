# -*- coding: utf-8 -*-
"""Authorized public read of hourly summaries and their sources (FEED #1457).

The only path from a tool to HOUR's internal reader. Every request recomputes
the readable spaces from the current credential (``current_credential``:
invalidation tombstones, fresh v2 copy, legacy-v3 projection) at each
decision, admits an entry only when the
caller can read every one of its sources, and selects the newest entries
among admitted ones only. Nothing is cached, written or inferred; returned
text is inert data. Contract: ``DESIGN/hivemind/plans/PLAN-1457-hourly-feed.md``
and ``docs/HOURLY_SUMMARIES.md``.
"""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone

from .. import short_trash
from ..analytics.read import ReadError, ReadSurface, _error, _has_read, _space_ids
from ..analytics.records import SPACE_ID_RE, RecordError, iso, parse_time, utc_now
from . import records as rec
from .capture import MAX_SOURCES

logger = logging.getLogger("live_mem.hourly")

MAX_ENTRIES = 10
MAX_SPACES = 100
MAX_DAYS = 7
MAX_EXPANDED = 4
TEXT_CHARS = 16_384
CONCURRENT_READS = 2
CONTENT = "untrusted_data"  # summaries and notes are data, never instructions
_SHOWN = ("live", "consolidated")
_REF_RE = re.compile(r"^[0-9a-f]{32}$", re.ASCII)


def _not_found() -> dict:
    # One answer for an unknown or forbidden space, an absent hour and an entry
    # with an unreadable source: none of them is distinguishable.
    return _error("not_found", "No authorized hourly summary exists for this space and hour")


def admission(token_info):
    """``admit(space_id, sources)``: the caller may read every source now.

    A source must lie under ``<space>/live/`` (its lineage reconciles with the
    entry) and the space its key names must be readable by the caller. Being
    the author of a note grants nothing. Decisions are memoized for one
    request only (one per space), never across requests.
    """

    from ...auth.context import _evaluate_access, current_credential

    readable: dict[str, bool] = {}

    def admit(space_id: str, sources) -> bool:
        live = f"{space_id}/live/"
        for source in sources:
            key = source.get("key") if isinstance(source, dict) else None
            if type(key) is not str or not key.startswith(live):
                return False
            owner = key.split("/", 1)[0]
            if owner not in readable:
                readable[owner] = _evaluate_access(current_credential(token_info), owner) is None
            if not readable[owner]:
                return False
        return True

    return admit


def _stamp_iso(stamp: str) -> str:
    return iso(datetime.strptime(stamp, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc))


def _reference(index: int, source: dict) -> dict:
    availability = source.get("availability", "unverifiable")
    ref = {"index": index, "availability": availability}
    if availability in _SHOWN:
        ref.update(at=_stamp_iso(source["stamp"]), agent=source["agent"], category=source["category"])
    return ref


def _public(entry: dict) -> dict:
    out = {
        "space_id": entry["space_id"],
        "interval": dict(entry["interval"]),
        "ref": entry["ref"],
        "revision": entry["revision"],
        "status": entry["status"],
        "coverage": dict(entry["coverage"]),
        "sources": [_reference(i, s) for i, s in enumerate(entry["sources"])],
    }
    if "generated_at" in entry:
        out["generated_at"] = entry["generated_at"]
    if entry["status"] == "failed":
        out["failure"] = entry["failure"]
    if entry["status"] == "ok":
        out["title"] = entry["title"]
        out["sentences"] = [{"text": s["text"], "state": s["state"], "sources": list(s["sources"])}
                            for s in entry["sentences"]]
        out["contributors"] = list(entry["contributors"])
    return out


def _bounded_int(value, low: int, high: int, name: str) -> int:
    if type(value) is not int or not low <= value <= high:
        raise ReadError("invalid_argument", f"{name} must be an integer from {low} to {high}")
    return value


def _hour(value) -> datetime:
    try:
        if type(value) is not str or len(value) > 64:
            raise RecordError("time_invalid")
        hour = parse_time(value)
    except RecordError:
        raise ReadError("invalid_argument", "hour must be an ISO 8601 UTC hour") from None
    if hour != rec.floor_hour(hour):
        raise ReadError("invalid_argument", "hour must be aligned to a UTC hour")
    return hour


def _indexes(value) -> list[int]:
    if type(value) is not str or len(value) > 64:
        raise ReadError("invalid_argument", "sources must be a comma-separated list of indexes")
    items = [v.strip() for v in value.split(",") if v.strip()]
    if not items or any(not v.isascii() or not v.isdigit() for v in items):
        raise ReadError("invalid_argument", "sources must be a comma-separated list of indexes")
    indexes = sorted({int(v) for v in items})
    if len(indexes) > MAX_EXPANDED or indexes[-1] >= MAX_SOURCES:
        raise ReadError("invalid_argument", f"sources accepts at most {MAX_EXPANDED} indexes below {MAX_SOURCES}")
    return indexes


class HourlyFeed:
    """Request orchestration of ``space_hourly_summaries`` and ``space_hourly_sources``."""

    def __init__(self, reader, inventory, storage, *, trash_days, clock=utc_now):
        self._reader = reader  # ``None`` when hourly summaries are disabled
        self._inventory = inventory
        self._storage = storage
        self._trash_days = trash_days
        self._clock = clock
        self._active = 0

    def _unavailable(self, now: datetime) -> dict | None:
        if self._reader is None:
            return {"status": "disabled", "as_of": iso(now)}
        if self._active >= CONCURRENT_READS:
            return {"status": "unavailable", "reason": "busy", "as_of": iso(now)}
        return None

    async def _scope(self, token_info, requested):
        spaces = await self._inventory.spaces()
        return (*self._decide(token_info, requested, spaces), spaces)

    @staticmethod
    def _decide(token_info, requested, spaces):
        """Readable and denied ids from the credential's current view; no await."""

        from ...auth.context import current_credential

        _, authorized, denied = ReadSurface._effective_scope(current_credential(token_info),
                                                             requested, spaces)
        return authorized, denied

    # ── space_hourly_summaries ───────────────────────────────────────────
    async def summaries(self, token_info, *, space_ids="", limit=MAX_ENTRIES, days=2) -> dict:
        if not _has_read(token_info):
            return _error("permission_denied", "The 'read' permission is required for this operation")
        try:
            requested = _space_ids(space_ids)
            limit = _bounded_int(limit, 1, MAX_ENTRIES, "limit")
            days = _bounded_int(days, 1, MAX_DAYS, "days")
        except ReadError as exc:
            return _error(exc.code, exc.message)
        now = self._clock()
        unavailable = self._unavailable(now)
        if unavailable is not None:
            return unavailable
        self._active += 1
        try:
            return await self._summaries(token_info, requested, limit, days, now)
        finally:
            self._active -= 1

    async def _summaries(self, token_info, requested, limit, days, now) -> dict:
        try:
            authorized, denied, spaces = await self._scope(token_info, requested)
        except Exception:
            return {"status": "unavailable", "reason": "inventory_unavailable", "as_of": iso(now)}
        examined = authorized[:MAX_SPACES]
        result = await self._reader.recent(examined, limit=limit, days=days,
                                           admit=admission(token_info))
        # Revocation or rescoping during the awaited reads withholds everything;
        # nothing is awaited between this decision and the response.
        if self._decide(token_info, requested, spaces) != (authorized, denied):
            return {"status": "unavailable", "reason": "scope_changed", "as_of": iso(now)}
        entries = [_public(e) for e in result["entries"]
                   if parse_time(e["interval"]["to"]) <= now]
        omitted = len(authorized) - len(examined)
        return {
            "status": "partial" if omitted or result["unverified"] else "ok",
            "as_of": iso(now),
            "content": CONTENT,
            "entries": entries,
            "scope": {"spaces": len(examined), "denied": denied},
            "coverage": {"spaces_omitted": omitted, "unverified": list(result["unverified"]),
                         "days": days, "limit": limit},
        }

    # ── space_hourly_sources ─────────────────────────────────────────────
    async def sources(self, token_info, *, space_id="", hour="", entry="", sources="") -> dict:
        if not _has_read(token_info):
            return _error("permission_denied", "The 'read' permission is required for this operation")
        try:
            if type(space_id) is not str or not SPACE_ID_RE.fullmatch(space_id):
                raise ReadError("invalid_argument", "space_id is malformed")
            start = _hour(hour)
            if type(entry) is not str or not _REF_RE.fullmatch(entry):
                raise ReadError("invalid_argument", "entry must be the ref of a listed summary")
            indexes = _indexes(sources)
        except ReadError as exc:
            return _error(exc.code, exc.message)
        now = self._clock()
        unavailable = self._unavailable(now)
        if unavailable is not None:
            return unavailable
        self._active += 1
        try:
            return await self._sources(token_info, space_id, start, entry, indexes, now)
        finally:
            self._active -= 1

    async def _sources(self, token_info, space_id, start, ref, indexes, now) -> dict:
        try:
            authorized, denied, spaces = await self._scope(token_info, [space_id])
        except Exception:
            return {"status": "unavailable", "reason": "inventory_unavailable", "as_of": iso(now)}
        if authorized != [space_id]:
            return _not_found()
        gen = await self._reader.generation(space_id)
        entry = await self._reader.hour_entry(space_id, start, admit=admission(token_info))
        if gen is None or entry is None:
            return _not_found()
        if entry["ref"] != ref:
            # Another revision (or incarnation) is served now: indexes of the
            # listed entry would name other notes. The caller lists again.
            return {"status": "unavailable", "reason": "entry_changed", "as_of": iso(now)}
        if indexes[-1] >= len(entry["sources"]):
            return _error("invalid_argument", "sources contains an index outside this summary")
        rows = []
        for index in indexes:
            source = entry["sources"][index]
            state, text = await self._text(space_id, source, now)
            row = _reference(index, {**source, "availability": state})
            if text is not None:
                row.update(text=text[:TEXT_CHARS], truncated=len(text) > TEXT_CHARS)
            rows.append(row)
        # Await the generation first, then decide access with no await before
        # the response, so a revocation during that read is still seen.
        current = await self._reader.generation(space_id)
        if current != gen or self._decide(token_info, [space_id], spaces) != (authorized, denied):
            return {"status": "unavailable", "reason": "scope_changed", "as_of": iso(now)}
        return {
            "status": "ok",
            "as_of": iso(now),
            "content": CONTENT,
            "space_id": space_id,
            "interval": dict(entry["interval"]),
            "ref": entry["ref"],
            "revision": entry["revision"],
            "summary_status": entry["status"],
            "sources": rows,
        }

    async def _text(self, space_id: str, source: dict, now: datetime) -> tuple[str, str | None]:
        """Current bytes of one source under its existing policy, or no text.

        Live: the note whose SHA-256 still equals the recorded digest.
        Consolidated: the validated trash entry of that identity, unexpired
        under the trash policy; HOUR's stricter ``stamp + retention`` already
        made it ``expired``. Anything else returns no text.
        """

        state = source.get("availability", "unverifiable")
        try:
            if state == "live":
                raw = await self._storage.get(source["key"])
                if raw is None or hashlib.sha256(raw.encode("utf-8")).hexdigest() != source["sha256"]:
                    return "missing", None
                return state, raw
            if state == "consolidated":
                raw = await self._storage.get(short_trash.entry_key(space_id, source["trash"]))
                if raw is None:
                    return "missing", None
                document = short_trash.validate(raw, space_id, source["trash"])
                if short_trash.is_expired(document, now, self._trash_days()):
                    return "expired", None
                if document["source_key"] != source["key"] or document["source_sha256"] != source["sha256"]:
                    return "missing", None
                return state, document["content"]
        except short_trash.TrashError:
            return "unverifiable", None
        except Exception as exc:
            logger.warning("hourly feed: source read failed (%s)", type(exc).__name__)
            return "unverifiable", None
        return state, None
