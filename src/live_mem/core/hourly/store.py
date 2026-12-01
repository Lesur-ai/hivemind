# -*- coding: utf-8 -*-
"""Create-once access to one hour directory (#1456).

Writers are arbitrated by the single Core under its lease (#1827): on a
provider honoring ``If-None-Match: *`` the first object also wins against any
other writer and later writers adopt it; on a provider ignoring it the last write
wins and an unreadable object may be replaced. Only the daily maintenance deletes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from ..analytics.records import RecordError
from . import records as rec

MAX_HOUR_OBJECTS = 16


@dataclass
class HourState:
    revisions: dict = field(default_factory=dict)  # rev -> document
    attempts: dict = field(default_factory=dict)  # (rev, n) -> document
    outcomes: dict = field(default_factory=dict)  # rev -> document
    late: dict = field(default_factory=dict)  # checkpoint -> document
    invalid: int = 0

    def latest(self) -> int | None:
        return max(self.revisions) if self.revisions else None


def _scope(key: str, prefix: str) -> tuple[str, int | None, int | None]:
    name = key[len(prefix):]
    if name in ("late-1.json", "late-2.json"):
        return "late", None, int(name[5])
    parts = name.removesuffix(".json").split("-")
    try:
        if len(parts) == 2 and parts[0] == "rev":
            return "revision", int(parts[1]), None
        if len(parts) == 3 and parts[0] == "rev" and parts[2] == "out":
            return "outcome", int(parts[1]), None
        if len(parts) == 4 and parts[0] == "rev" and parts[2] == "att":
            return "attempt", int(parts[1]), int(parts[3])
    except ValueError:
        pass
    raise RecordError("hour_object_unknown")


async def load_hour(storage, space_id: str, gen: str, hour: datetime) -> HourState:
    """Validated objects of one hour; raises when the listing is unusable."""

    prefix = rec.hour_prefix(space_id, gen, hour)
    rows = await storage.list_objects(prefix, max_keys=MAX_HOUR_OBJECTS + 1)
    if len(rows) > MAX_HOUR_OBJECTS:
        raise RecordError("hour_inventory_limit")
    state = HourState()
    for row in sorted(rows, key=lambda r: r.get("Key", "") if isinstance(r, dict) else ""):
        key = row.get("Key") if isinstance(row, dict) else None
        try:
            if type(key) is not str or not key.startswith(prefix):
                raise RecordError("hour_object_unknown")
            kind, rev, attempt = _scope(key, prefix)
            text = await storage.get(key)
            if text is None:
                continue
            document = rec.parse(text, kind=kind, space_id=space_id, gen=gen, hour=hour, rev=rev)
        except RecordError:
            state.invalid += 1
            continue
        if kind == "revision":
            state.revisions[rev] = document
        elif kind == "outcome":
            state.outcomes[rev] = document
        elif kind == "attempt":
            if document["attempt"] != attempt:
                state.invalid += 1
                continue
            state.attempts[(rev, attempt)] = document
        elif document["checkpoint"] == attempt:
            state.late[attempt] = document
        else:
            state.invalid += 1
    return state


async def create(storage, key: str, document: dict, *, kind: str, space_id: str, gen: str,
                 hour: datetime, rev: int | None = None) -> tuple[bool, dict | None]:
    """``(created, stored)``: whether this call won and the verified stored object.

    ``stored`` is ``None`` when the winner cannot be read back or validated;
    callers then make no provider call and publish nothing for this key.
    """

    created = await storage.put_create_once(key, rec.encode(document))
    text = await storage.get(key)
    try:
        stored = None if text is None else rec.parse(
            text, kind=kind, space_id=space_id, gen=gen, hour=hour, rev=rev)
    except RecordError:
        stored = None
    if created and stored != document:
        return False, stored
    return created, stored
