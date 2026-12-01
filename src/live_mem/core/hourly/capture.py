# -*- coding: utf-8 -*-
"""Bounded capture of one space-hour of SHORT sources (#1456).

A source is any note whose file name carries the hour's UTC stamp, read from
``SPACE/live/`` or, once consolidation consumed it, from the byte-exact copy in
``SPACE/trash/``. Both locations share the note key and bytes, so the identity
``(key, sha256)`` survives consolidation and trash restore. ``live/`` is listed
and read before ``trash/`` is listed, so a note consolidated during the capture
is always read. A trash restore racing the capture can be missed; the late
check then reports it. Nothing here writes; note text stays in memory for one
prompt only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256

from .. import short_trash
from .records import hour_stamp, identity

logger = logging.getLogger("live_mem.hourly")

LIST_LIMIT = 256  # keys per prefix and hour
READ_LIMIT = 128  # objects read per hour
MAX_SOURCES = 64
MAX_NOTE_BYTES = 128 * 1024
NOTE_PROMPT_CHARS = 1500
HOUR_PROMPT_CHARS = 48_000
_LIVE_SUFFIX = ".md"


@dataclass
class Source:
    ref: dict  # persisted lineage, never note text
    body: str = field(repr=False)  # prompt excerpt, memory only
    truncated: bool


@dataclass
class Capture:
    sources: list = field(default_factory=list)
    seen: set = field(default_factory=set)
    listed: int = 0
    omitted: int = 0
    unreadable: int = 0
    listing_complete: bool = True

    @property
    def truncated(self) -> int:
        return sum(1 for s in self.sources if s.truncated)

    def coverage(self) -> dict:
        return {"listed": self.listed, "captured": len(self.sources), "omitted": self.omitted,
                "unreadable": self.unreadable, "truncated": self.truncated}


def _lineage(key: str, content: str, stamp: str) -> tuple[dict, dict]:
    from ..live import _parse_note

    note = _parse_note(key, content) or {}
    digest = sha256(content.encode("utf-8")).hexdigest()
    ref = {
        "key": key,
        "sha256": digest,
        "trash": short_trash.entry_id(key, content),
        "bytes": len(content.encode("utf-8")),
        "stamp": stamp,
        "agent": str(note.get("agent", ""))[:256],
        "category": str(note.get("category", ""))[:256],
    }
    # Existing authorship lineage, for read-time reauthorization by FEED.
    for name, field_name in (("agent_id", "agent_id"), ("owner_kind", "owner_kind"),
                             ("owner_id", "owner_id"), ("origin", "origin_instance_id")):
        value = note.get(field_name)
        if type(value) is str and value:
            ref[name] = value[:256]
    return ref, note


def _stamp_of(key: str, base: str, hour_key: str) -> str | None:
    name = key[len(base):]
    if "/" in name or not name.endswith(_LIVE_SUFFIX) or not name.startswith(hour_key):
        return None
    stamp = name[:15]
    return stamp if len(stamp) == 15 and stamp[8] == "T" and stamp.replace("T", "").isdigit() else None


async def _read(storage, space_id: str, where: str, key: str) -> tuple[str, str] | None:
    raw = await storage.get(key)
    if raw is None:
        return None  # moved or deleted; the trash listing taken later decides
    if len(raw.encode("utf-8")) > MAX_NOTE_BYTES:
        raise short_trash.TrashError("note_too_large")
    if where == "trash":
        document = short_trash.validate(raw, space_id, short_trash.identifier_of(key, space_id))
        return document["source_key"], document["content"]
    return key, raw


async def capture_hour(storage, space_id: str, hour: datetime) -> Capture:
    """Sources of ``[hour, hour+1h)``; raises only when a listing fails.

    ``live/`` is listed and read before ``trash/`` is listed: consolidation
    verifies the trash copy before it removes the live object, so a note moved
    at any point of this capture is read from one of the two places.
    """

    hour_key = hour_stamp(hour)
    live_base = f"{space_id}/live/"
    capture = Capture()
    found: dict[str, tuple[dict, dict, str]] = {}
    reads = 0

    async def take(where: str, keys: list[str]) -> None:
        nonlocal reads
        for position, key in enumerate(keys):
            if reads >= READ_LIMIT:
                capture.omitted += len(keys) - position
                return
            reads += 1
            try:
                read = await _read(storage, space_id, where, key)
            except short_trash.TrashError:
                capture.unreadable += 1
                continue
            except Exception as exc:
                logger.warning("hourly: source read failed (%s)", type(exc).__name__)
                capture.unreadable += 1
                continue
            if read is None:
                continue
            source_key, content = read
            stamp = _stamp_of(source_key, live_base, hour_key)
            if stamp is None:
                continue
            ref, note = _lineage(source_key, content, stamp)
            found.setdefault(identity(source_key, ref["sha256"]), (ref, note, content))

    live_rows = await storage.list_objects(live_base + hour_key, max_keys=LIST_LIMIT + 1)
    live_keys = [row.get("Key") for row in live_rows[:LIST_LIMIT] if isinstance(row, dict)]
    live_keys = [k for k in live_keys if type(k) is str and _stamp_of(k, live_base, hour_key)]
    await take("live", live_keys)
    trash_rows = await storage.list_objects(short_trash.prefix(space_id) + hour_key,
                                            max_keys=LIST_LIMIT + 1)
    trash_keys = [row.get("Key") for row in trash_rows[:LIST_LIMIT] if isinstance(row, dict)]
    trash_keys = [k for k in trash_keys if short_trash.trash_key(k, space_id)]
    capture.listing_complete = len(live_rows) <= LIST_LIMIT and len(trash_rows) <= LIST_LIMIT
    capture.listed = len(live_keys) + len(trash_keys)
    await take("trash", trash_keys)
    capture.seen = set(found)
    used = 0
    for ident in sorted(found, key=lambda i: (found[i][0]["stamp"], found[i][0]["key"])):
        ref, note, content = found[ident]
        body = note.get("content", content)
        if type(body) is not str:
            body = content
        excerpt = body[:NOTE_PROMPT_CHARS]
        if len(capture.sources) >= MAX_SOURCES or used + len(excerpt) > HOUR_PROMPT_CHARS:
            capture.omitted += 1
            continue
        used += len(excerpt)
        capture.sources.append(Source(ref, excerpt, len(body) > NOTE_PROMPT_CHARS))
    return capture
