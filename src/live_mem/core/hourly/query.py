# -*- coding: utf-8 -*-
"""Internal read adapter of hourly summaries (#1456).

Python-only seam: it grants nothing, and only ``feed`` (FEED #1457) reaches
it from a tool, after deciding access. Every read re-verifies the space generation
and resolves every source now; summary text is returned only when every source
is still available under its existing SHORT/trash policy. It never calls
inference and never writes.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timedelta

from .. import short_trash
from ..analytics.records import RecordError, iso, utc_now
from . import records as rec
from .capture import LIST_LIMIT

logger = logging.getLogger("live_mem.hourly")

MAX_DAY_OBJECTS = 24 * 16
MAX_SPACES = 100
MAX_LIMIT = 50
MAX_DAYS = 7


class Unverifiable(Exception):
    """Source availability could not be established; nothing is decided."""


async def resolve_sources(storage, space_id: str, hour: datetime, sources: list, *,
                          now: datetime, trash_days: int) -> list[str]:
    """Current availability of each source: ``live``, ``consolidated``,
    ``missing`` (deleted or changed) or ``expired`` (trash retention passed).

    One bounded listing of the hour's ``live/`` and ``trash/`` prefixes, plus
    one GET per live source of the recorded size to compare its SHA-256. A
    trash entry key embeds the digest of the source key and bytes, so its
    presence is identity. It is treated as expired once ``stamp + retention``
    has passed, which can only hide a source earlier than the trash does.
    """

    stamp = rec.hour_stamp(hour)
    try:
        live = await storage.list_objects(f"{space_id}/live/{stamp}", max_keys=LIST_LIMIT + 1)
        trash = await storage.list_objects(short_trash.prefix(space_id) + stamp,
                                           max_keys=LIST_LIMIT + 1)
    except Exception as exc:
        raise Unverifiable(type(exc).__name__) from None
    if len(live) > LIST_LIMIT or len(trash) > LIST_LIMIT:
        raise Unverifiable("listing_limit")
    sizes = {row.get("Key"): row.get("Size") for row in live if isinstance(row, dict)}
    trashed = {row.get("Key") for row in trash if isinstance(row, dict)}
    result = []
    for source in sources:
        if source["key"] in sizes:
            size = sizes[source["key"]]
            if type(size) is not int:
                raise Unverifiable("listing_metadata")
            if size != source["bytes"]:
                result.append("missing")
                continue
            # Same size is not identity: compare the recorded digest.
            try:
                raw = await storage.get(source["key"])
            except Exception as exc:
                raise Unverifiable(type(exc).__name__) from None
            if raw is None:
                raise Unverifiable("source_vanished")
            same = hashlib.sha256(raw.encode("utf-8")).hexdigest() == source["sha256"]
            result.append("live" if same else "missing")
        elif short_trash.entry_key(space_id, source["trash"]) in trashed:
            written = datetime.strptime(source["stamp"], "%Y%m%dT%H%M%S").replace(tzinfo=hour.tzinfo)
            result.append("expired" if now >= written + timedelta(days=trash_days) else "consolidated")
        else:
            result.append("missing")
    return result


async def load_day(storage, space_id: str, gen: str, day: str) -> dict:
    """``hour -> {"revisions", "outcomes", "late"}`` for one UTC day (attempts skipped)."""

    prefix = rec.day_prefix(space_id, gen, day)
    rows = await storage.list_objects(prefix, max_keys=MAX_DAY_OBJECTS + 1)
    if len(rows) > MAX_DAY_OBJECTS:
        raise RecordError("day_inventory_limit")
    hours: dict = {}
    for row in rows:
        key = row.get("Key") if isinstance(row, dict) else None
        if type(key) is not str or not key.startswith(prefix):
            continue
        rest = key[len(prefix):]
        cut = rest.find("/")
        name = rest[cut + 1:] if cut >= 0 else ""
        if "-att-" in name or not name.endswith(".json"):
            continue
        try:
            hour = rec.parse_hour_dir(f"{day}/{rest[:cut]}/")
            if name in ("late-1.json", "late-2.json"):
                kind, rev = "late", None
            else:
                parts = name.removesuffix(".json").split("-")
                kind = "outcome" if parts[-1] == "out" else "revision"
                rev = int(parts[1])
            text = await storage.get(key)
            if text is None:
                continue
            document = rec.parse(text, kind=kind, space_id=space_id, gen=gen, hour=hour, rev=rev)
        except (RecordError, ValueError, IndexError):
            continue
        slot = hours.setdefault(hour, {"revisions": {}, "outcomes": {}, "late": {}})
        if kind == "late":
            if name != f"late-{document['checkpoint']}.json":
                continue
            slot["late"][document["checkpoint"]] = document
        else:
            slot["revisions" if kind == "revision" else "outcomes"][rev] = document
    return hours


def entry_ref(space_id: str, gen: str, hour: datetime, rev: int, source_set: str) -> str:
    """Opaque identity of one served revision (create-once), hence of its source order."""

    raw = f"{space_id}\0{gen}\0{iso(hour)}\0{rev}\0{source_set}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def _entry(space_id: str, hour: datetime, slot: dict, gen: str) -> dict | None:
    served = [r for r in sorted(slot["outcomes"], reverse=True) if r in slot["revisions"]]
    pending = [r for r in slot["revisions"] if r not in slot["outcomes"]]
    if not served and not pending:
        return None
    rev = served[0] if served else max(pending)
    revision = slot["revisions"][rev]
    start, end = rec.hour_bounds(hour)
    coverage = dict(revision["coverage"])
    # Each checkpoint counts against the served revision, so the latest one is current.
    late = [d for c, d in sorted(slot["late"].items()) if d["rev"] == rev]
    coverage["late_unsummarized"] = late[-1]["count"] if late else 0
    coverage["revision_pending"] = any(r > rev for r in pending)
    coverage["partial"] = bool(coverage["omitted"] or coverage["unreadable"] or coverage["late_unsummarized"])
    entry = {
        "space_id": space_id,
        "interval": {"from": start, "to": end},
        "ref": entry_ref(space_id, gen, hour, rev, revision["source_set"]),
        "revision": rev,
        "prompt_version": revision["prompt"],
        "coverage": coverage,
        "sources": [dict(source) for source in revision["sources"]],
    }
    outcome = slot["outcomes"].get(rev)
    if outcome is not None and (outcome["source_set"] != revision["source_set"] or any(
            i >= len(revision["sources"]) for s in outcome.get("sentences", ()) for i in s["sources"])):
        return None  # an outcome never binds to another revision's sources
    if outcome is None:
        entry["status"] = "pending"
    elif outcome["status"] == "failed":
        entry.update(status="failed", failure=outcome["category"], generated_at=outcome["finished_at"])
    else:
        entry.update(status="ok", generated_at=outcome["finished_at"], _outcome=outcome)
    return entry


class HourlySummaryReader:
    """Recent derived summaries of explicitly named spaces (no authorization)."""

    def __init__(self, storage, registry, *, retention_days: int, trash_days, clock=utc_now):
        self._storage = storage
        self._registry = registry
        self._retention = retention_days
        self._trash_days = trash_days
        self._clock = clock

    async def _generation(self, space_id: str) -> str | None:
        try:
            meta = await self._storage.get_json(f"{space_id}/_meta.json")
        except Exception:
            return None
        created_at = meta.get("created_at") if isinstance(meta, dict) else None
        gen, reason = await self._registry.verified(space_id, created_at)
        return gen if reason == "ok" else None

    async def generation(self, space_id: str) -> str | None:
        """The verified current generation of a space, or ``None``."""

        return await self._generation(space_id)

    async def _resolve(self, space_id: str, hour: datetime, entry: dict, now: datetime) -> dict:
        """Current source availability; summary text only when every source is available."""

        try:
            availability = await resolve_sources(
                self._storage, space_id, hour, entry["sources"], now=now,
                trash_days=self._trash_days())
        except Unverifiable:
            availability = None
        outcome = entry.pop("_outcome", None)
        if availability is None:
            entry["status"] = "unverifiable" if entry["status"] == "ok" else entry["status"]
        else:
            for source, state in zip(entry["sources"], availability):
                source["availability"] = state
            if entry["status"] == "ok" and any(s in ("missing", "expired") for s in availability):
                entry["status"] = ("source_unavailable" if "missing" in availability
                                   else "provenance_expired")
        if entry["status"] == "ok":
            entry.update(title=outcome["title"],
                         sentences=[dict(s) for s in outcome["sentences"]],
                         contributors=list(outcome["contributors"]))
        return entry

    async def hour_entry(self, space_id: str, hour: datetime, *, admit=None) -> dict | None:
        """The served entry of one completed hour, resolved now, or ``None``.

        Same checks as :meth:`recent`: verified generation before and after
        the reads, ``admit`` before any source is resolved. ``FEED #1457``
        uses it to expand the sources of one listed entry.
        """

        now = self._clock()
        if (type(space_id) is not str or hour != rec.floor_hour(hour)
                or hour + timedelta(hours=1) > now
                or hour < rec.floor_hour(now) - timedelta(days=self._retention)):
            return None
        gen = await self._generation(space_id)
        if gen is None:
            return None
        try:
            hours = await load_day(self._storage, space_id, gen, hour.strftime("%Y%m%d"))
        except Exception as exc:
            logger.warning("hourly: day listing failed (%s)", type(exc).__name__)
            return None
        slot = hours.get(hour)
        entry = _entry(space_id, hour, slot, gen) if slot is not None else None
        if entry is None or (admit is not None and not admit(space_id, entry["sources"])):
            return None
        entry = await self._resolve(space_id, hour, entry, now)
        return entry if await self._generation(space_id) == gen else None

    async def recent(self, space_ids: list[str], *, limit: int = 10, days: int = 2,
                     admit=None) -> dict:
        """Newest completed hours first, ties by space id; at most ``limit``.

        ``unverified`` lists requested spaces whose generation could not be
        verified; they contribute nothing. ``admit(space_id, sources)`` is the
        caller's authorization of an entry's lineage (FEED #1457); it runs
        before selection, so an inadmissible entry never takes a slot.
        """

        if (type(space_ids) is not list or len(space_ids) > MAX_SPACES
                or type(limit) is not int or not 1 <= limit <= MAX_LIMIT
                or type(days) is not int or not 1 <= days <= MAX_DAYS):
            raise ValueError("hourly_query_invalid")
        now = self._clock()
        cutoff = rec.floor_hour(now) - timedelta(days=self._retention)
        generations, unverified, candidates = {}, [], []
        for space_id in sorted(set(space_ids)):
            gen = await self._generation(space_id) if type(space_id) is str else None
            if gen is None:
                unverified.append(space_id)
                continue
            generations[space_id] = gen
            for offset in range(days):
                day = (now - timedelta(days=offset)).strftime("%Y%m%d")
                try:
                    hours = await load_day(self._storage, space_id, gen, day)
                except Exception as exc:
                    logger.warning("hourly: day listing failed (%s)", type(exc).__name__)
                    unverified.append(space_id)
                    break
                for hour, slot in hours.items():
                    if hour < cutoff or hour + timedelta(hours=1) > now:
                        continue
                    entry = _entry(space_id, hour, slot, gen)
                    if entry is not None and (admit is None or admit(space_id, entry["sources"])):
                        candidates.append((hour, space_id, entry))
        candidates.sort(key=lambda c: (-c[0].timestamp(), c[1]))
        entries = []
        for hour, space_id, entry in candidates[:limit]:
            entries.append(await self._resolve(space_id, hour, entry, now))
        # Revalidate after every awaited read: a delete, restore or import in
        # between hides that space's entries instead of serving them.
        for space_id, gen in generations.items():
            if await self._generation(space_id) != gen:
                entries = [e for e in entries if e["space_id"] != space_id]
                unverified.append(space_id)
        return {"as_of": iso(now), "entries": entries, "unverified": sorted(set(unverified))}
