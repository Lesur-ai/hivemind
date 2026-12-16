"""The agents of one space for ``space_info`` (#2159, EPIC #2154).

Derived and read-only. Two sources are merged:

* SHORT: the flat ``live/*.md`` keys ``get_info`` already lists. A note key is
  immutable, so its author and time are parsed once and kept per space while
  the key is listed; only keys never seen are read, at most
  ``MAX_NEW_READS`` per call, so a large backlog completes over a few polls.
  A space with more notes than the cache holds is not scanned at all (counts
  unknown) rather than reread on every poll. This gives the exact number of
  notes each agent has waiting and their newest time.
* Seen: every agent this process has written to or parsed from the space's
  SHORT, kept after its notes leave SHORT (#2243): its newest name and exact
  last note time, per space incarnation (``created_at``), so a consolidation
  that empties SHORT never removes an agent that wrote minutes earlier, even
  before any roster read. The SHORT write path hands each stored note over
  (``note_written``) and the next roster read attributes it. An incarnation is
  the space's ``created_at`` and ``catalog_incarnation`` (a restore renews the
  latter); an effective delete, restore or import forgets the space's agents
  (``forget``, from the analytics lifecycle hooks and the restore paths, never
  from a lifecycle attempt that changed nothing; a roster read that spans one
  takes no agent, ``lifecycle``), and a note older than the incarnation's
  ``created_at`` never joins it.
  Process memory only, bounded by ``SEEN_AGENTS``; nothing is read or
  written for it.
* History: the hourly analytics admissions of the space's verified generation
  since the retention window's start, or the later start of SHORT collection
  (``ReadSurface.agent_history``), for agents whose
  notes are already consolidated. Without complete history the totals are
  unknown (``None``).

Nothing here identifies the person behind an agent: ``space_info`` adds that
per caller through ``consolidation_identity`` (the same visibility rule as the
consolidation lanes).
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import secrets
import time
from collections import OrderedDict
from datetime import datetime, timezone
from typing import NamedTuple

MAX_AGENTS = 100          # rows in one page; ``total`` keeps the exact count, ``next_cursor`` reaches the rest (#3780)
MAX_NEW_READS = 5000      # SHORT notes read for the first time in one call
CACHE_KEYS = 50_000       # parsed note keys kept by the process, all spaces together
READ_CONCURRENCY = 16
SEEN_AGENTS = 10_000      # agents remembered after their notes left SHORT, all spaces together
_SCOPE_LABEL = re.compile(r"^(?:Agent|Local actor):\s+(.+)$")


class NoteRef(NamedTuple):
    """Who wrote one SHORT note and when (epoch seconds, ``None`` if unknown)."""

    kind: str           # 'agent' (AUTH17 id), 'local' (local actor id), 'label', 'unknown'
    ident: str | None
    name: str
    at: float | None
    # A publication or receipt note, which consolidation defers until its
    # record settles: whether a job takes it now is not known here.
    deferrable: bool = False


# space -> {note key: NoteRef} for the keys it listed last; least recently read first.
_spaces: OrderedDict[str, dict] = OrderedDict()
# (space, created_at, catalog_incarnation) -> {(kind, ident): (name, last, named_at)}; least recently read first.
_seen: OrderedDict[tuple[str, str], dict] = OrderedDict()
# space -> {(kind, ident): (name, last, named_at)} written since its last roster read.
_written: OrderedDict[str, dict] = OrderedDict()
# space -> effective lifecycle changes seen (``forget``); a roster read that began
# before one never takes the agents handed over after it.
_lifecycles: dict[str, int] = {}
# space -> the scan in progress; concurrent polls of a space wait for it rather than start over.
_scans: dict[str, list] = {}  # space -> [lock, callers]


class AgentsCursorError(ValueError):
    """The cursor is not one this server issued, or its page order has expired."""


def _order(entry) -> tuple:
    """The roster order: most recent first, agents without a known time last, then name."""
    return ((0, -entry["last"]) if entry["last"] is not None else (1, 0), entry["name"], entry["ident"] or "")


# A paged read keeps the order of its first page so that agents who write between
# two pages are neither skipped nor repeated:
# id -> (space, taken at, [(kind, ident)], lifecycle, incarnation, catalog).
# It belongs to one space lifecycle and incarnation: a continuation read under another
# is refused, never answered from an obsolete roster (#3846).
# Process memory only, small and short lived; an expired order is refused, never guessed.
SNAPSHOTS = 64
SNAPSHOT_SECONDS = 600
_snapshots: OrderedDict[str, tuple] = OrderedDict()


def _identity(generation: int, incarnation, catalog) -> tuple:
    return (generation, incarnation if type(incarnation) is str else "", catalog if type(catalog) is str else "")


def _keep_order(space_id: str, keys: list, identity: tuple) -> str:
    now = time.monotonic()
    for stale in [i for i, held in _snapshots.items() if now - held[1] > SNAPSHOT_SECONDS]:
        _snapshots.pop(stale, None)
    identifier = secrets.token_urlsafe(12)
    _snapshots[identifier] = (space_id, now, keys, *identity)
    while len(_snapshots) > SNAPSHOTS:
        _snapshots.popitem(last=False)
    return identifier


def encode_cursor(identifier: str, offset: int) -> str:
    raw = json.dumps({"v": 2, "s": identifier, "o": offset}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def decode_cursor(cursor: str) -> tuple[str, int]:
    """The ``(order id, offset)`` a cursor stands for; anything else is refused."""
    try:
        if type(cursor) is not str or not 1 <= len(cursor) <= 128 or not re.fullmatch(r"[A-Za-z0-9_-]+", cursor):
            raise ValueError
        value = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        if (type(value) is not dict or set(value) != {"v", "s", "o"} or value["v"] != 2
                or type(value["s"]) is not str or re.fullmatch(r"[A-Za-z0-9_-]{8,32}", value["s"]) is None
                or type(value["o"]) is not int or not 0 < value["o"] <= 10_000_000):
            raise ValueError
    except (ValueError, TypeError):
        raise AgentsCursorError("invalid_cursor") from None
    return value["s"], value["o"]


def _ordered_keys(space_id: str, identifier: str, identity: tuple) -> list:
    held = _snapshots.get(identifier)
    if (held is None or held[0] != space_id or time.monotonic() - held[1] > SNAPSHOT_SECONDS
            or held[3:] != identity or identity[0] != lifecycle(space_id)):
        raise AgentsCursorError("invalid_cursor")
    _snapshots.move_to_end(identifier)
    return held[2]


def _seconds(value) -> float | None:
    if type(value) is not str or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _iso(seconds: float | None) -> str | None:
    if seconds is None:
        return None
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_ref(key: str, content) -> NoteRef:
    """The author of one note, as ``live_read`` and the consolidator key it."""
    from .live import _parse_note
    from .publication import note_marker as publication_marker
    from .short_event import note_marker as receipt_marker

    try:
        note = _parse_note(key, content) if isinstance(content, str) else None
    except Exception:
        note = None  # malformed authorship: counted as waiting, never attributed
    if note is None:
        return NoteRef("unknown", None, "", None)
    try:
        deferrable = publication_marker(content) is not None or receipt_marker(content) is not None
    except Exception:
        deferrable = True
    label = note.get("agent") or ""
    at = _seconds(note.get("timestamp"))
    if note.get("agent_id"):
        return NoteRef("agent", note["agent_id"], label or note["agent_id"], at, deferrable)
    if note.get("local_actor_id"):
        return NoteRef("local", note["local_actor_id"], label or note.get("declared_agent") or "", at, deferrable)
    if label:
        return NoteRef("label", label, label, at, deferrable)
    return NoteRef("unknown", None, "", at, deferrable)


def _history_key(ident):
    from uuid import UUID

    if isinstance(ident, (bytes, bytearray)) and len(ident) == 16:
        return ("agent", str(UUID(bytes=bytes(ident))))
    if type(ident) is str and ident:
        return ("label", ident)
    return None


def fold_history(folds, edges, history, exact_hours, start: float, end: float) -> tuple[dict, bool]:
    """``({(kind, ident): (notes, last time, name)}, counts exact)``.

    ``folds`` yields the hourly ``(space, hour, AdmissionFold)`` of the window
    (``aggregate.admissions_in``): identified agents carry exact counts per
    hour. Notes without identity are attributed to their label from the
    hour's admission entries, read only for hours that hold such notes:
    ``edges`` for ``exact_hours`` (the view's own entries, delta and buffered
    records included), else the committed ``history`` snapshot, decoded here
    once per block, plus any fresh record the view holds. An hour whose
    agents overflowed, or whose unidentified notes cannot be attributed,
    makes the counts inexact. Times are to the hour, except in
    ``exact_hours``, whose entries give each agent's last note to the
    millisecond. Runs off the event loop.
    """
    out: dict[tuple, list] = {}
    exact = True

    def add(key, notes, at, name):
        row = out.setdefault(key, [0, at, name])
        row[0] += notes
        if at >= row[1]:
            row[1] = at
            row[2] = name or row[2]
        elif row[2] is None:
            row[2] = name

    def entries(hour):
        if hour in exact_hours:
            return edges.get(hour)
        try:
            committed = history.get(hour) if history is not None else None
        except Exception:
            committed = None
        fresh = edges.get(hour)
        if committed is None and fresh is None:
            return None
        return [*(committed or ()), *(fresh or ())]

    for _space, hour, fold in folds:
        base = hour * 3600
        if fold.agents_overflow:
            exact = False
            continue
        for ident, notes, label in fold.agent_counts:
            key = _history_key(ident)
            if key is not None:
                add(key, notes, base, label)
        if not fold.unknown_agents:
            continue
        listed = entries(hour)
        if listed is None:
            exact = False
            continue
        found = 0
        for offset, _size, _category, agent, agent_id, _display in list(listed):
            at = base + offset / 1000
            if agent_id is None and start <= at < end:
                found += 1
                if type(agent) is str and agent:
                    add(("label", agent), 1, base, agent)  # an anonymous note is nobody's
        if found != fold.unknown_agents:
            exact = False  # entries that do not match the hour's fold
    for hour in exact_hours:
        base = hour * 3600
        for offset, _size, _category, agent, agent_id, display in list(edges.get(hour, ())):
            at = base + offset / 1000
            key = _history_key(agent_id if agent_id is not None else agent)
            if key is None or key not in out or at < start or at >= end:
                continue
            row = out[key]
            if at >= row[1]:
                row[1] = at
                if type(display) is str and display:
                    row[2] = display
    return {key: tuple(row) for key, row in out.items()}, exact


def short_keys(space_id: str, objects) -> list[str]:
    """Flat SHORT note keys, the set a consolidation can take."""
    prefix = f"{space_id}/live/"
    keys = []
    for obj in objects:
        key = obj.get("Key") if isinstance(obj, dict) else None
        if (type(key) is str and key.startswith(prefix) and key.endswith(".md")
                and "/" not in key[len(prefix):]):
            keys.append(key)
    return keys


async def short_refs(storage, space_id: str, keys: list[str]) -> tuple[list[NoteRef], bool]:
    """Authors of the listed notes; ``False`` when some are not read yet.

    What a space has read is kept while its keys stay listed, so a backlog
    larger than ``MAX_NEW_READS`` completes over successive calls. Spaces are
    evicted whole, least recently read first, to keep ``CACHE_KEYS``; a space
    that alone exceeds it is never read (``[], False``).
    """
    if len(keys) > CACHE_KEYS:
        _spaces.pop(space_id, None)
        return [], False
    scan = _scans.get(space_id)
    if scan is None:
        scan = _scans[space_id] = [asyncio.Lock(), 0]
    scan[1] += 1  # callers using this lock, the waiting ones included
    try:
        async with scan[0]:
            return await _scan(storage, space_id, keys)
    finally:
        scan[1] -= 1
        if not scan[1] and _scans.get(space_id) is scan:
            del _scans[space_id]


async def _scan(storage, space_id: str, keys: list[str]) -> tuple[list[NoteRef], bool]:
    # Callers hold the space's scan lock: progress is read and stored by one scan at a time.
    known = _spaces.pop(space_id, {})
    current = {key: known[key] for key in keys if key in known}
    missing = [key for key in keys if key not in current]
    gate = asyncio.Semaphore(READ_CONCURRENCY)

    async def read(key):
        async with gate:
            try:
                return key, parse_ref(key, await storage.get(key))
            except Exception:
                return key, None  # a vanished or unreadable note is retried on the next call

    for key, ref in await asyncio.gather(*(read(key) for key in missing[:MAX_NEW_READS])):
        if ref is not None:
            current[key] = ref
    _spaces[space_id] = current
    held = sum(len(refs) for refs in _spaces.values())
    while held > CACHE_KEYS and len(_spaces) > 1:
        _space, evicted = _spaces.popitem(last=False)
        held -= len(evicted)
    refs = [current[key] for key in keys if key in current]
    return refs, len(refs) == len(keys)


def scope_of(job) -> tuple[bool, str | None] | None:
    """``(True, key)`` for a consolidation of one agent, ``(True, None)`` for
    every agent, ``None`` for work that takes no SHORT notes."""
    if not isinstance(job, dict) or job.get("kind") not in (None, "consolidation"):
        return None
    if job.get("scope") == "all_agents":
        return True, None
    agent = job.get("agent")
    if type(agent) is str and agent.strip():
        return True, agent
    label = job.get("scope_label")
    match = _SCOPE_LABEL.match(label) if type(label) is str else None
    return True, match.group(1) if match else None


def in_scope(ref: NoteRef, key: str | None) -> bool:
    # A note carrying a stable identity is matched on it only; a label only
    # selects notes that carry no identity (the consolidator's own rule).
    return key is None or (ref.ident == key if ref.kind in ("agent", "local", "label") else False)


def _queue_counts(lane, refs: list[NoteRef]) -> list[dict]:
    """The SHORT notes each queued consolidation would take, when exactly known.

    ``None`` when it is not: a running job that takes SHORT notes (a
    consolidation whose scope overlaps, or garbage collection) captured a
    selection this reader cannot see, and a publication or receipt note in the
    scope may still be deferred by the consolidator.
    """
    if not isinstance(lane, dict):
        return []
    running = lane.get("running_job")
    run_scope = scope_of(running)
    every = isinstance(running, dict) and running.get("kind") == "gc"
    counts = []
    for job in lane.get("queued_jobs") or ():
        scope = scope_of(job)
        if scope is None or not isinstance(job, dict) or type(job.get("job_id")) is not str:
            continue
        overlaps = every or (run_scope is not None and (
            run_scope[1] is None or scope[1] is None or run_scope[1] == scope[1]))
        mine = [ref for ref in refs if in_scope(ref, scope[1])]
        known = not overlaps and not any(ref.deferrable for ref in mine)
        counts.append({"job_id": job["job_id"], "notes_waiting": len(mine) if known else None})
    return counts


def _fold(seen: dict, key, name, last, named_at) -> None:
    """Keep one agent's newest time and the name of its newest note."""
    known = seen.get(key)
    if known is None:
        seen[key] = (name, last, named_at)
        return
    old_name, old_last, old_named = known
    if old_last is not None and (last is None or old_last > last):
        last = old_last
    if named_at is None or (old_named is not None and old_named > named_at):
        name, named_at = old_name, old_named
    seen[key] = (name, last, named_at)


def _trim(seen: dict) -> None:
    if len(seen) > SEEN_AGENTS:
        # One space alone over the bound keeps its most recent agents.
        newest = sorted(seen.items(), key=lambda item: item[1][1] if item[1][1] is not None else float("-inf"),
                        reverse=True)
        seen.clear()
        seen.update(newest[:SEEN_AGENTS])


def note_written(space_id: str, key: str, content) -> None:
    """The SHORT write path stored ``content`` under ``key`` (#2243). Never raises.

    The agent is remembered from the stored bytes, parsed as a roster read
    would parse them, so it stays listed even when a consolidation takes the
    note before any roster read.
    """
    try:
        ref = parse_ref(key, content)
        if ref.kind == "unknown":
            return
        pending = _written.pop(space_id, None) or {}
        _written[space_id] = pending
        _fold(pending, (ref.kind, ref.ident), ref.name, ref.at, ref.at or 0)
        _trim(pending)
        held = sum(len(agents) for agents in _written.values())
        while held > SEEN_AGENTS and len(_written) > 1:
            _space, evicted = _written.popitem(last=False)
            held -= len(evicted)
    except Exception:
        pass


def forget(space_id: str) -> None:
    """An effective delete, restore or import of the space: its agents go. Never raises."""
    try:
        _lifecycles[space_id] = _lifecycles.get(space_id, 0) + 1
        _written.pop(space_id, None)
        for key in [key for key in _seen if key[0] == space_id]:
            _seen.pop(key, None)
        for identifier in [i for i, held in _snapshots.items() if held[0] == space_id]:
            _snapshots.pop(identifier, None)
    except Exception:
        pass


def build(refs: list[NoteRef], complete: bool, history: dict | None, lane, now: float,
          seen: dict | None = None, window: tuple | None = None) -> dict:
    """The ``space_info.agents`` block, without any person field.

    ``seen`` is the space's memory of agents already parsed from SHORT: it is
    updated with ``refs`` and its agents stay listed once their notes are
    gone, with their last note time and no note waiting.
    """
    rows: dict[tuple, dict] = {}

    def row(kind, ident, name):
        entry = rows.get((kind, ident))
        if entry is None:
            entry = rows[(kind, ident)] = {"kind": kind, "ident": ident, "name": name,
                                           "last": None, "total": None, "pending": 0, "named_at": None}
        return entry

    for ref in refs:
        if ref.kind == "unknown":
            continue
        entry = row(ref.kind, ref.ident, ref.name)
        entry["pending"] += 1
        if ref.at is not None and (entry["last"] is None or ref.at > entry["last"]):
            entry["last"] = ref.at
        # The newest note names the agent, as the Live feed shows it.
        if ref.name and (entry["named_at"] is None or (ref.at or 0) >= entry["named_at"]):
            entry["name"], entry["named_at"] = ref.name, ref.at or 0
    if seen is not None:
        for key, entry in rows.items():
            _fold(seen, key, entry["name"], entry["last"], entry["named_at"])
        _trim(seen)
        for (kind, ident), (name, last, named_at) in seen.items():
            entry = rows.get((kind, ident)) or row(kind, ident, name)
            # A newer note already consolidated wins over the older ones still waiting.
            if last is not None and (entry["last"] is None or last > entry["last"]):
                entry["last"] = last
            if named_at is not None and (entry["named_at"] is None or named_at > entry["named_at"]):
                entry["name"], entry["named_at"] = name, named_at
    counted = history is not None and history.get("complete") is True
    if history is not None:
        locals_by_name: dict[str, list] = {}
        for entry in rows.values():
            if entry["kind"] == "local":
                locals_by_name.setdefault(entry["name"], []).append(entry)
        for (kind, ident), (total, last, name) in history["agents"].items():
            if kind == "label" and len(locals_by_name.get(ident, ())) == 1:
                # Analytics keys a local actor by its declared name only.
                entry = locals_by_name[ident][0]
            else:
                entry = rows.get((kind, ident)) or row(kind, ident, name or ident)
            entry["total"] = None if total is None or entry.get("unknown") else (entry["total"] or 0) + total
            entry["unknown"] = entry.get("unknown") or total is None
            if last is not None and (entry["last"] is None or last > entry["last"]):
                entry["last"] = last
        for entry in rows.values():
            # Without complete history no total is known; with it, history lags SHORT by the
            # analytics buffer, so a total is never below what waits.
            entry["total"] = (None if not counted or entry.get("unknown")
                              else max(entry["total"] or 0, entry["pending"]))
    # Most recent first; agents without a known time last, then by name. A page is
    # MAX_AGENTS rows. ``window`` is ``(order, offset)``: the order kept by the
    # first page of a paged read and where this page starts in it; an agent that
    # left the roster since is skipped, one that appeared since waits for the
    # next read.
    if window is None:
        ordered = sorted(rows.values(), key=_order)
        order, offset = [(entry["kind"], entry["ident"]) for entry in ordered], 0
    else:
        order, offset = window
        ordered = [rows[key] for key in order if key in rows]
    page = [rows[key] for key in order[offset:offset + MAX_AGENTS] if key in rows]
    agents = []
    for entry in page:
        item = {"name": entry["name"]}
        if entry["kind"] == "agent":
            item["agent_id"] = entry["ident"]
        elif entry["kind"] == "local":
            item["local_actor_id"] = entry["ident"]
        item.update(last_note_at=_iso(entry["last"]), notes_total=entry["total"],
                    notes_pending=entry["pending"] if complete else None)
        agents.append(item)
    return {
        "status": "ok" if complete and counted else "partial",
        "as_of": _iso(now),
        "history_from": history["from"] if history is not None else None,
        "total": len(rows),
        "truncated": len(order) > offset + MAX_AGENTS,
        "next_cursor": "",
        "_order": order,
        "notes_pending": len(refs) if complete else None,
        "users_count": None,
        "agents": agents,
        "queue": _queue_counts(lane, refs) if complete else [],
    }


def lifecycle(space_id: str) -> int:
    """The token a roster read takes before it reads the space's metadata."""
    return _lifecycles.get(space_id, 0)


def _space_memory(space_id: str, incarnation, catalog=None, read_from=None) -> dict | None:
    """The space's memory of agents; ``None`` (nothing kept) without a known incarnation,
    or for a read that began before the space's last effective lifecycle change."""
    if type(incarnation) is not str or not incarnation:
        return None
    if read_from is not None and read_from != lifecycle(space_id):
        return None
    key = (space_id, incarnation, catalog if type(catalog) is str else "")
    seen = _seen.pop(key, None)
    _seen[key] = seen = {} if seen is None else seen
    born = _seconds(incarnation)
    for agent, (name, last, named_at) in (_written.pop(space_id, None) or {}).items():
        # A note older than this incarnation was written to an earlier space with the same id.
        if born is not None and last is not None and last >= born:
            _fold(seen, agent, name, last, named_at)
    return seen


def _evict() -> None:
    """Keep ``SEEN_AGENTS``: spaces are forgotten whole, least recently read first."""
    held = sum(len(agents) for agents in _seen.values())
    while held > SEEN_AGENTS and len(_seen) > 1:
        _key, evicted = _seen.popitem(last=False)
        held -= len(evicted)


async def space_agents(storage, space_id: str, objects, lane, *, now=None, incarnation=None,
                       catalog=None, read_from=None, after=None) -> dict:
    """Never raises: an unreadable roster is ``{"status": "unavailable"}``.

    ``incarnation`` is the space's ``created_at`` and ``catalog`` its
    ``catalog_incarnation``: agents are remembered for that space only, never
    for a space later recreated or restored under the same id. ``read_from`` is
    ``lifecycle(space_id)`` taken before the metadata was read: a read that
    spans a delete, restore or import neither remembers nor takes any agent.
    ``after`` is the ``(order id, offset)`` of a paged read (#3780); an order that
    was not issued for this space or has expired raises ``AgentsCursorError``
    (the only exception) before anything is read.
    """
    generation = lifecycle(space_id) if read_from is None else read_from
    identity = _identity(generation, incarnation, catalog)
    window = None if after is None else (_ordered_keys(space_id, after[0], identity), after[1])
    spanned = False
    try:
        moment = datetime.now(timezone.utc).timestamp() if now is None else now
        refs, complete = await short_refs(storage, space_id, short_keys(space_id, objects))
        history = None
        from . import analytics

        surface = analytics.read_surface()
        if surface is not None:
            try:
                history = await surface.agent_history(space_id)
            except Exception:
                history = None
        roster = build(refs, complete, history, lane, moment, _space_memory(space_id, incarnation, catalog, read_from), window)
        order = roster.pop("_order")
        # A delete, restore or import while this page was read: its order is obsolete (#3846).
        spanned = generation != lifecycle(space_id)
        if spanned:
            if after is None:
                roster["status"] = "partial"  # no cursor is issued: read the first page again
        elif roster["truncated"]:
            identifier = after[0] if after is not None else _keep_order(space_id, order, identity)
            roster["next_cursor"] = encode_cursor(identifier, (after[1] if after is not None else 0) + MAX_AGENTS)
        _evict()
    except Exception:
        return {"status": "unavailable"}
    if spanned and after is not None:
        raise AgentsCursorError("invalid_cursor")
    return roster
