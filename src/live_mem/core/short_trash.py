"""Recoverable trash for SHORT notes consumed by consolidation (#1211).

Each consumed note is copied, byte-exact, into one immutable JSON object under
``SPACE/trash/`` and read back before its active ``live/`` object is removed.
Entries stay restorable for one global retention window, measured from their
recorded entry time. The trash is local space data: never a model input, never
Project Mesh, protocol, commit or recovery truth, and never a secure-erasure
mechanism (backups, the consolidation journal and S3 versions keep their own
copies under their own retention).
"""
from __future__ import annotations

from .core_catalog import catalog_mutation
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import logging
import re

logger = logging.getLogger("live_mem.short_trash")

VERSION = 1
# Same bound as the conditional create primitive; a note is at most 100k chars.
ENTRY_BYTES = 1024 * 1024
DISPOSITIONS = ("integrated", "discarded")
DISCARD_REASONS = ("already_in_bank", "superseded", "obsolete", "no_bank_value")
# The retention pass lists the trash one exact page at a time, to the end (#3759).
PURGE_PAGE_KEYS = 1000

_ID = re.compile(r"([0-9]{8}T[0-9]{6})-([a-f0-9]{64})")
_STAMP = re.compile(r"[0-9]{8}T[0-9]{6}")
_UNKNOWN_STAMP = "00000000T000000"


class TrashError(ValueError):
    """Closed, content-free diagnostic code."""


def prefix(space_id: str) -> str:
    return f"{space_id}/trash/"


def entry_id(source_key: str, content: str) -> str:
    """Pure function of the source identity and exact bytes: retries converge."""
    filename = source_key.rsplit("/", 1)[-1]
    stamp = filename[:15] if _STAMP.fullmatch(filename[:15]) else _UNKNOWN_STAMP
    digest = sha256(source_key.encode("utf-8") + b"\0" + content.encode("utf-8")).hexdigest()
    return f"{stamp}-{digest}"


def entry_key(space_id: str, identifier: str) -> str:
    if type(identifier) is not str or _ID.fullmatch(identifier) is None:
        raise TrashError("trash_entry_id")
    return f"{prefix(space_id)}{identifier}.json"


def trash_key(key: object, space_id: str) -> bool:
    """True only for one direct ``SPACE/trash/T-H.json`` child."""
    if type(key) is not str or not key.startswith(prefix(space_id)):
        return False
    rest = key[len(prefix(space_id)):]
    return rest.endswith(".json") and _ID.fullmatch(rest[:-5]) is not None


def identifier_of(key: str, space_id: str) -> str:
    if not trash_key(key, space_id):
        raise TrashError("trash_entry_id")
    return key[len(prefix(space_id)):-5]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _timestamp(value: object) -> datetime:
    try:
        if type(value) is not str:
            raise ValueError
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise TrashError("trash_document") from None


def retention_days() -> int:
    from ..config import get_settings
    return get_settings().short_trash_retention_days


def expires_at(document: dict, days: int | None = None) -> datetime:
    return _timestamp(document["trashed_at"]) + timedelta(days=retention_days() if days is None else days)


def is_expired(document: dict, now: datetime | None = None, days: int | None = None) -> bool:
    return (now or _now()) >= expires_at(document, days)


def build(space_id: str, source_key: str, content: str, *, disposition: str,
          reason: str | None, trashed_at: datetime | None = None) -> dict:
    if disposition not in DISPOSITIONS or (reason is not None and reason not in DISCARD_REASONS):
        raise TrashError("trash_document")
    document = {
        "version": VERSION,
        "entry_id": entry_id(source_key, content),
        "space_id": space_id,
        "source_key": source_key,
        "source_sha256": sha256(content.encode("utf-8")).hexdigest(),
        "content": content,
        "trashed_at": (trashed_at or _now()).isoformat().replace("+00:00", "Z"),
        "disposition": disposition,
    }
    if reason is not None:
        document["reason"] = reason
    return document


def encode(document: dict) -> str:
    raw = json.dumps(document, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    if len(raw.encode("utf-8")) > ENTRY_BYTES:
        raise TrashError("trash_capacity")
    return raw


def validate(raw: object, space_id: str, identifier: str) -> dict:
    """Parse one stored entry and bind it to its own key; never repairs."""
    try:
        if type(raw) is not str or len(raw.encode("utf-8")) > ENTRY_BYTES:
            raise TrashError("trash_document")
        document = json.loads(raw)
    except (ValueError, RecursionError):  # Lone surrogate, bad JSON, too deep (#3886).
        raise TrashError("trash_document") from None
    try:
        allowed = {"version", "entry_id", "space_id", "source_key", "source_sha256", "content",
                   "trashed_at", "disposition", "reason"}
        source_key, content = document["source_key"], document["content"]
        live = f"{space_id}/live/"
        if (type(document) is not dict or not set(document) <= allowed or document["version"] != VERSION
                or document["space_id"] != space_id or document["entry_id"] != identifier
                or type(source_key) is not str or type(content) is not str
                or not source_key.startswith(live) or "/" in source_key[len(live):]
                or not source_key.endswith(".md") or source_key[len(live):].startswith(".")
                or entry_id(source_key, content) != identifier
                or document["source_sha256"] != sha256(content.encode("utf-8")).hexdigest()
                or document["disposition"] not in DISPOSITIONS
                or document.get("reason", None) not in (None, *DISCARD_REASONS)):
            raise TrashError("trash_document")
        _timestamp(document["trashed_at"])
    except (KeyError, TypeError, AttributeError, UnicodeEncodeError):
        raise TrashError("trash_document") from None
    return document


def _release(storage, key: str) -> None:
    # Native facades keep a bounded observation cache; immutable trash entries
    # need no preimage after their own effect.
    release = getattr(storage, "release_journal_observation", None)
    if callable(release):
        release(key)


async def retain(storage, space_id: str, source_key: str, content: str, *,
                 disposition: str, reason: str | None, write_guard=None,
                 trashed_at: datetime | None = None) -> str:
    """Durably retain ``content`` for ``source_key``; raise unless verified.

    The caller removes the active source only after this returns. An existing
    entry is accepted only when it validates for the same key and exact bytes,
    which makes a retry after an ambiguous create or a crash converge.
    """
    document = build(space_id, source_key, content, disposition=disposition, reason=reason,
                     trashed_at=trashed_at)
    key = entry_key(space_id, document["entry_id"])
    raw = encode(document)
    if write_guard is not None:
        await write_guard([key])
    try:
        if not await storage.put_create_once(key, raw):
            existing = await storage.get(key)
            if existing is not None and is_expired(validate(existing, space_id, document["entry_id"])):
                # An earlier generation already lapsed (e.g. its source delete
                # failed long ago). Never authorize removal with a copy that is
                # no longer restorable: replace it, then verify the new one.
                if write_guard is not None:
                    await write_guard([key])
                await storage.delete(key)
                _release(storage, key)
                if not await storage.put_create_once(key, raw):
                    raise TrashError("trash_conflict")
        stored = await storage.get(key)
        if stored is None:
            raise TrashError("trash_readback")
        if validate(stored, space_id, document["entry_id"])["content"] != content:
            raise TrashError("trash_readback")
    finally:
        _release(storage, key)
    return key


async def purge(list_page, read, delete, space_id: str, *, now: datetime | None = None,
                days: int | None = None) -> dict:
    """Delete every valid entry proven expired, page by page to the end (#3759).

    ``list_page(prefix, start_after=, max_keys=)`` returns ``(rows, truncated)``
    in key order; ``read(key)`` returns the stored text or ``None``;
    ``delete(key, raw)`` removes exactly that observed entry through the
    caller's authorized path. Never deletes an unreadable, invalid or
    unexpired entry. One failed delete is counted and left for the next pass.
    """
    moment, days = now or _now(), retention_days() if days is None else days
    counts = {"deleted": 0, "invalid": 0, "kept": 0, "failed": 0}
    after = ""
    while True:
        rows, more = await list_page(prefix(space_id), start_after=after, max_keys=PURGE_PAGE_KEYS)
        for row in rows:
            key = row.key
            if not trash_key(key, space_id):
                continue
            try:
                raw = await read(key)
            except Exception:  # Unreadable (oversized, backend): kept, counted; later keys still run.
                counts["failed"] += 1
                continue
            if raw is None:
                continue
            try:
                document = validate(raw, space_id, identifier_of(key, space_id))
            except TrashError:
                counts["invalid"] += 1
                continue
            try:
                expired = is_expired(document, moment, days)
            except OverflowError:  # Unrepresentable expiry (#3886): kept, counted; later keys still run.
                counts["invalid"] += 1
                continue
            if not expired:
                counts["kept"] += 1
                continue
            try:
                await delete(key, raw)
            except Exception:  # Counted; the next pass retries (cancellation propagates).
                counts["failed"] += 1
                continue
            counts["deleted"] += 1
        if not more or not rows:
            break
        after = rows[-1].key
    if counts["invalid"]:
        logger.warning("SHORT trash retention kept %d invalid entr(y/ies) — space=%s", counts["invalid"], space_id)
    return counts


# ── Explicit discovery, reading and restoration ──────────────────────────
# Callers check space authority before and after these functions; they only
# shape bounded projections and never disclose backend error text.

LIST_SCAN_LIMIT = 200
LIST_SCAN_BYTES = 8 * 1024 * 1024
LIST_MAX = 50
PREVIEW_CHARS = 240
SELECT_MAX = 10
READ_RESPONSE_BYTES = 384 * 1024
RESTORE_CAVEAT = (
    "A restored note is pending SHORT again: MID is not rolled back and no "
    "consolidation is started. A later consolidation with the same model may "
    "omit the same information again; prefer a better-qualified model."
)


def _projection(document: dict, days: int) -> dict:
    from .live import _parse_note
    note = _parse_note(document["source_key"], document["content"]) or {}
    row = {
        "entry_id": document["entry_id"],
        "source_filename": document["source_key"].rsplit("/", 1)[-1],
        "agent": note.get("agent", ""),
        "category": note.get("category", ""),
        "tags": note.get("tags", []),
        "timestamp": note.get("timestamp", ""),
        "trashed_at": document["trashed_at"],
        "expires_at": expires_at(document, days).isoformat().replace("+00:00", "Z"),
        "disposition": document["disposition"],
        "size": len(document["content"].encode("utf-8")),
    }
    if "reason" in document:
        row["reason"] = document["reason"]
    return row, note.get("content", document["content"])


def _selection(entry_ids: object) -> list[str]:
    if type(entry_ids) is not str:
        raise TrashError("trash_entry_id")
    identifiers = [part.strip() for part in entry_ids.split(",") if part.strip()]
    if not 1 <= len(identifiers) <= SELECT_MAX or len(set(identifiers)) != len(identifiers):
        raise TrashError("trash_selection")
    for identifier in identifiers:
        if _ID.fullmatch(identifier) is None:
            raise TrashError("trash_entry_id")
    return identifiers


async def list_entries(storage, space_id: str, *, query: str = "", agent: str = "", category: str = "",
                       cursor: str = "", limit: int = 20, now: datetime | None = None) -> dict:
    """Newest-first bounded page of restorable entries, with short previews."""
    if (any(type(v) is not str or len(v) > 256 for v in (query, agent, category, cursor))
            or type(limit) is not int or not 1 <= limit <= LIST_MAX
            or (cursor and _ID.fullmatch(cursor) is None)):
        raise TrashError("trash_query")
    # Every entry is listed (keys only, a page of metadata at a time): the
    # newest entries are never dropped for the size of the trash (#3749).
    from .live import list_keys
    keys = sorted((key for key in await list_keys(storage, prefix(space_id)) if trash_key(key, space_id)),
                  reverse=True)
    if cursor:
        keys = [key for key in keys if identifier_of(key, space_id) < cursor]
    moment, days, needle = now or _now(), retention_days(), query.casefold()
    entries, scanned, read_bytes, expired, invalid = [], 0, 0, 0, 0
    exhausted = True
    for key in keys:
        if len(entries) >= limit or scanned >= LIST_SCAN_LIMIT or read_bytes >= LIST_SCAN_BYTES:
            exhausted = False
            break
        scanned += 1
        identifier = identifier_of(key, space_id)
        raw = await storage.get(key)
        if raw is None:
            continue
        read_bytes += len(raw.encode("utf-8"))
        try:
            document = validate(raw, space_id, identifier)
        except TrashError:
            invalid += 1
            continue
        if is_expired(document, moment, days):
            expired += 1
            continue
        row, body = _projection(document, days)
        if (agent and row["agent"] != agent) or (category and row["category"] != category):
            continue
        if needle and needle not in document["content"].casefold():
            continue
        row["preview"] = body[:PREVIEW_CHARS]
        row["preview_truncated"] = len(body) > PREVIEW_CHARS
        entries.append(row)
    last = identifier_of(keys[scanned - 1], space_id) if scanned else ""
    return {
        "status": "ok",
        "space_id": space_id,
        "entries": entries,
        "has_more": not exhausted,
        "next_cursor": last if not exhausted else "",
        "scanned": scanned,
        "expired_hidden": expired,
        "invalid_skipped": invalid,
        "inventory_complete": True,
        "retention_days": days,
    }


async def read_entries(storage, space_id: str, entry_ids: str, *, now: datetime | None = None) -> dict:
    """Exact original bytes of selected, unexpired entries (bounded response)."""
    moment, days = now or _now(), retention_days()
    results, budget = [], READ_RESPONSE_BYTES
    for identifier in _selection(entry_ids):
        raw = await storage.get(entry_key(space_id, identifier))
        if raw is None:
            results.append({"entry_id": identifier, "status": "not_found"})
            continue
        try:
            document = validate(raw, space_id, identifier)
        except TrashError:
            results.append({"entry_id": identifier, "status": "invalid"})
            continue
        if is_expired(document, moment, days):
            results.append({"entry_id": identifier, "status": "expired"})
            continue
        size = len(document["content"].encode("utf-8"))
        if size > budget:
            results.append({"entry_id": identifier, "status": "deferred",
                            "message": "Response budget reached; read this entry separately."})
            continue
        budget -= size
        row, _ = _projection(document, days)
        results.append({**row, "status": "ok", "raw": document["content"]})
    return {"status": "ok", "space_id": space_id, "entries": results, "retention_days": days}


@catalog_mutation()
async def restore_entries(storage, space_id: str, entry_ids: str, *, authorize, before_effect,
                          now: datetime | None = None) -> dict:
    """Return selected entries to active SHORT exactly once.

    The caller holds the per-space consolidation lock (which also serialises
    cleanup) and has proven write authority. ``authorize(note_agent)`` returns a
    closed refusal code or ``None``; ``before_effect(keys, note_agent)``
    re-proves the DirectLocal route and the same write/manage authority
    immediately before each mutation.
    """
    from .consolidation_journal import Journal
    from .short_capacity import ShortCapacityRefused
    identifiers = _selection(entry_ids)
    moment, days = now or _now(), retention_days()
    results = []
    for identifier in identifiers:
        key = entry_key(space_id, identifier)

        def outcome(status, **extra):
            results.append({"entry_id": identifier, "status": status, **extra})

        raw = await storage.get(key)
        if raw is None:
            outcome("not_found")
            continue
        try:
            document = validate(raw, space_id, identifier)
        except TrashError:
            outcome("invalid")
            continue
        if is_expired(document, moment, days):
            outcome("expired")
            continue
        row, _ = _projection(document, days)
        refusal = authorize(row["agent"])
        if refusal is not None:
            outcome("forbidden", code=refusal)
            continue
        source, content = document["source_key"], document["content"]
        try:
            journal = Journal(storage, space_id, lambda keys: before_effect(keys, row["agent"]))
            released = await journal.release_if_consumed(source)
        except Exception:
            outcome("failed")
            continue
        if not released:
            # The unfinished batch has not observed this source's consumption.
            outcome("pending_consolidation")
            continue
        # The note returns under its exact original key and bytes. The journal
        # gives a source set that reappears after a completed batch a new
        # generation, so the next consolidation infers it afresh (#1211).
        target = source
        active = await storage.get(target)
        if active is None:
            try:
                await before_effect([target], row["agent"])
                await storage.put_create_once(target, content, content_type="text/plain; charset=utf-8")
                active = await storage.get(target)
            except ShortCapacityRefused as error:
                outcome("failed", code=str(error))
                continue
            except Exception:
                # Ambiguous: the note may have landed. A retry resolves it
                # through the exact-bytes comparison on the same key.
                logger.warning("SHORT trash restore unverified — space=%s", space_id)
                outcome("failed")
                continue
            if active != content:
                outcome("failed" if active is None else "conflict")
                continue
            status = "restored"
        elif active == content:
            # An earlier restore landed, or the original's delete failed.
            status = "already_active"
        else:
            outcome("conflict")
            continue
        # The note is verified active; the entry is now redundant. A failed
        # removal is reported, and a retry resolves through ``already_active``.
        retained = False
        try:
            await before_effect([key], row["agent"])
            await storage.delete(key)
            retained = await storage.get(key) is not None
        except Exception:
            retained = True
        outcome(status, source_filename=row["source_filename"],
                **({"trash_entry_retained": True} if retained else {}))
    ok = all(r["status"] in ("restored", "already_active") for r in results)
    return {
        "status": "ok" if ok else "partial",
        "space_id": space_id,
        "results": results,
        "message": RESTORE_CAVEAT,
    }
