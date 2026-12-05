# -*- coding: utf-8 -*-
"""Request orchestration of ``space_activity_summary`` and
``space_activity_operations`` (contract §7, §8, ADR-0032).

Per request: validate closed arguments, recompute the authorized space set
from the fresh token and the shared inventory, verify each space's generation,
then aggregate a snapshot of the derived index off the event loop. Filtering
precedes every aggregation and cache key. Nothing here writes storage.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import dataclasses
import hashlib
import hmac
import json
import secrets
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from . import aggregate
from . import durable_activity
from . import records as rec
from .index import CURSOR_TTL
from .records import SPACE_ID_RE, truncate_ms, utc_now
from .store import day_start

WINDOWS = {
    # #2158: the last hour minute by minute. Its start is a whole minute, not a whole hour.
    "1h": (timedelta(minutes=1), 60, timedelta(hours=1)),
    "24h": (timedelta(hours=1), 24, timedelta(hours=24)),
    "7d": (timedelta(days=1), 7, timedelta(days=7)),
    "30d": (timedelta(days=1), 30, timedelta(days=30)),
}
# ``space_activity_operations`` keeps its windows: the minute window is a summary view only.
OPERATION_WINDOWS = ("24h", "7d", "30d")
RANK_BY = ("operations", "notes_received", "notes_processed")
ORIGINS = ("automatic", "gc", "manual")
# Also the cache of the one-hour window (#2158): a 15 s quantum delays the current minute by at most 15 s,
# below the 30 s the Overview waits between reads, and still bounds the work of many viewers of one space.
CACHE_SECONDS = 15
CACHE_ENTRIES = 64
MAX_SPACE_IDS = 100
MAX_RANGE = timedelta(days=31)
VERIFY_CONCURRENCY = 8


class ReadError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _error(code: str, message: str) -> dict:
    return {"status": "error", "code": code, "message": message}


def _csv(value, allowed, name: str):
    """Normalized subset of a closed set; ``None`` when the argument is empty."""

    if value is None:
        return None
    if type(value) is not str or len(value) > 4096:
        raise ReadError("invalid_argument", f"{name} must be a comma-separated string")
    items = [v.strip() for v in value.split(",") if v.strip()]
    if not items:
        return None
    if any(v not in allowed for v in items):
        raise ReadError("invalid_argument", f"{name} contains an unsupported value")
    return tuple(sorted(set(items)))


def _space_ids(value):
    if type(value) is not str or len(value) > 8192:
        raise ReadError("invalid_argument", "space_ids must be a comma-separated string")
    items = sorted({v.strip() for v in value.split(",") if v.strip()})
    if len(items) > MAX_SPACE_IDS:
        raise ReadError("invalid_argument", f"space_ids accepts at most {MAX_SPACE_IDS} identifiers")
    if any(not SPACE_ID_RE.fullmatch(v) for v in items):
        raise ReadError("invalid_argument", "space_ids contains a malformed identifier")
    return items


def window_bounds(name: str, as_of: datetime):
    step, count, length = WINDOWS[name]
    if name == "1h":
        start = as_of.replace(second=0, microsecond=0) - timedelta(minutes=59)
    elif name == "24h":
        start = as_of.replace(minute=0, second=0, microsecond=0) - timedelta(hours=23)
    else:
        start = day_start(as_of.date()) - timedelta(days=count - 1)
    return start, as_of, step, count, length


def edge_hours(name: str, start: datetime, end: datetime, length: timedelta) -> set:
    """Hours whose per-admission entries a window needs, to the millisecond.

    A window end falls inside an hour and is cut exactly there (§3.10). The one-hour window also starts, and
    its previous window starts and ends, inside an hour: those hours join the set (#2158). Other windows start
    on a whole hour, so their start needs no entries.
    """

    moments = [end, end - length]
    if name == "1h":
        moments += [start, start - length]
    return {int(t.timestamp() // 3600) for t in moments}


def _has_read(token_info) -> bool:
    from ...auth.context import is_local, is_managed

    if is_managed(token_info):
        # #1257: rights are per space; ``_scope`` keeps only readable ones.
        return True
    if is_local(token_info):
        # LOCAL-5 (#1666): profile L reads every common space; ``_scope`` drops sealed ones.
        return True
    permissions = token_info.get("permissions") if isinstance(token_info, dict) else None
    return isinstance(permissions, (list, tuple)) and bool(
        {"read", "write", "manage", "admin"} & set(p for p in permissions if type(p) is str)
    )


class ReadSurface:
    def __init__(self, writer, index, inventory, *, enabled: bool = True, clock=utc_now):
        self._writer = writer
        self._index = index
        self._inventory = inventory
        self._enabled = enabled
        self._clock = clock
        self._key = secrets.token_bytes(32)
        self._cache: OrderedDict = OrderedDict()
        self._epoch = 0

    def invalidate(self) -> None:
        """Lifecycle hook: forget cached results and the space inventory."""

        self._cache.clear()
        self._epoch += 1
        self._inventory.invalidate()

    # ── state, scope and generations ──────────────────────────────────
    def _projection_epoch(self) -> int:
        return getattr(self._index, "projection_epoch", 0)

    def _unavailable(self, as_of: datetime, *, projection_epoch: int | None = None):
        if not self._enabled:
            return {"status": "disabled", "as_of": rec.iso(as_of)}
        if self._writer is None:
            return {"status": "unavailable", "reason": "not_started", "as_of": rec.iso(as_of)}
        if getattr(self._index, "unavailable", None):
            return {"status": "unavailable", "reason": "index_unavailable", "as_of": rec.iso(as_of)}
        if not self._index.ready or (projection_epoch is not None and projection_epoch != self._projection_epoch()):
            return {"status": "unavailable", "reason": "index_warming", "as_of": rec.iso(as_of)}
        return None

    def _buffer_hours(self) -> set:
        hours = set()
        for raw in self._writer.buffered():
            admitted = raw.get("admitted_at") if raw.get("kind") == "admission" else None
            try:
                hours.add(int(rec.parse_time(admitted).timestamp() // 3600) if type(admitted) is str
                          else int(admitted.timestamp() // 3600))
            except Exception:
                continue
        return hours

    async def _prepare(self, partitions, admin, edge_hours=()):
        """Load the persisted state a view needs; ``None`` when unavailable.

        Every await happens here, before the caller takes its ``as_of``.
        """
        from .persistent import IndexUnavailable

        try:
            return await self._index.prepare(list(partitions.items()), admin=admin,
                                             edge_hours=edge_hours, extra_hours=self._buffer_hours(),
                                             now=self._clock())
        except IndexUnavailable:
            return None

    async def _scope(self, token_info, requested):
        spaces = await self._inventory.spaces()
        return (*self._effective_scope(token_info, requested, spaces), spaces)

    @staticmethod
    def _effective_scope(token_info, requested, spaces):
        from ...auth.context import _evaluate_access, is_local, listable_space_ids, current_credential

        token_info = current_credential(token_info)
        if token_info is None or not _has_read(token_info):
            return False, [], list(requested)
        # ``listable_space_ids`` is ``None`` for a local caller too, but the
        # instance sections (service, destinations, health) stay administrator
        # figures: profile L is never the admin audience (LOCAL-5, #1666).
        admin = listable_space_ids(token_info) is None and not is_local(token_info)
        allowed = [s for s in sorted(spaces) if _evaluate_access(token_info, s) is None]
        if requested:
            authorized = [s for s in requested if s in spaces and _evaluate_access(token_info, s) is None]
            denied = [s for s in requested if s not in authorized]
        else:
            authorized, denied = allowed, []
        return admin, authorized, denied

    @staticmethod
    def _audience(token_info):
        """Separate session/credential identities without retaining secrets.

        Effective data authority is additionally bound by the authorized
        generation set and the admin/scoped audience, recomputed per read.
        """
        fields = ("type", "mode", "credential_id", "agent_id", "token_hash",
                  "association_revision", "capability_id", "client_name")
        raw = json.dumps({k: token_info.get(k) for k in fields}, sort_keys=True)
        return hashlib.sha256(raw.encode()).digest()

    async def _generations(self, authorized, spaces):
        registry = self._writer.registry
        gate = asyncio.Semaphore(VERIFY_CONCURRENCY)

        async def verify(space):
            async with gate:
                return space, await registry.verified_generation(space, spaces.get(space))

        found = await asyncio.gather(*(verify(s) for s in authorized))
        generations = {s: gen for s, (gen, why) in found if why == "ok"}
        states = tuple(sorted((s, gen.gen if gen else why) for s, (gen, why) in found))
        unverified = [s for s, (_, why) in found if why == "unverified"]
        return generations, states, unverified

    def _live(self):
        writer = self._writer
        # Deferred memory reads join the buffer before it is snapshotted, right
        # after the caller took its ``as_of`` (#2171).
        meter = getattr(writer, "usage", None)
        if meter is not None:
            meter.flush()
        return writer.live_state(), frozenset(writer.collects), writer.buffered(), dict(writer.pending_by_space())

    def _unflushed_drops(self) -> dict:
        """Drops not yet committed, per scope: taken with the buffer snapshot (#2171)."""

        counts = {}
        for (_day, scope), count in list(getattr(self._writer, "_drops", {}).items()):
            counts[scope] = counts.get(scope, 0) + count
        return counts

    def _retained_from(self, as_of: datetime) -> datetime:
        return day_start(self._index.cutoff_day(as_of))

    async def _maintenance(self, store, generations, start, as_of):
        if store is None or not generations:
            return durable_activity.Projection([]), False
        try:
            projection = await durable_activity.read(store, generations,
                start=max(start, self._retained_from(as_of)), cutoff=as_of)
            return projection, False
        except Exception:
            # An unavailable source cannot certify zero operations.
            return durable_activity.Projection([]), True

    @staticmethod
    def _maintenance_source(families, authorized, generations, unverified):
        if not durable_activity.FAMILIES.intersection(families):
            return None
        store = durable_activity.authority()
        if store is not None:
            # Until a generation is verified there is no safe binding for
            # authority rows. Treat its maintenance history as incomplete.
            unverified[:] = sorted(set(unverified) | (set(authorized) - generations.keys()))
        return store

    # ── space_activity_summary ────────────────────────────────────────
    @staticmethod
    async def _agent_names(token_info, families):
        """Agent UUID bytes -> the current name this caller may see (#3382), or ``None``.

        Only the SHORT sections (Home and the per-minute agent activity) name agents, so a read without
        ``short`` asks the authority store for nothing.
        """
        if "short" not in families:
            return None
        from uuid import UUID
        from ..consolidation_identity import current_agent_names

        current = await current_agent_names(token_info)
        if current is None:
            return None
        names = {}
        for agent_id, name in current.items():
            try:
                if type(name) is str and name:
                    names[UUID(agent_id).bytes] = name
            except (ValueError, TypeError, AttributeError):
                continue  # not an identity an admission can carry
        return names

    async def summary(self, token_info, *, window="7d", space_ids="", families="",
                      outcomes="", rank_by="operations", compare=True) -> dict:
        if not _has_read(token_info):
            return _error("permission_denied", "The 'read' permission is required for this operation")
        try:
            if window not in WINDOWS:
                raise ReadError("invalid_argument", "window must be one of 1h, 24h, 7d, 30d")
            if rank_by not in RANK_BY:
                raise ReadError("invalid_argument", "rank_by must be operations, notes_received or notes_processed")
            if type(compare) is not bool:
                raise ReadError("invalid_argument", "compare must be a boolean")
            requested = _space_ids(space_ids)
            fams = _csv(families, aggregate.FAMILIES, "families") or aggregate.FAMILIES
            outs = _csv(outcomes, aggregate.OUTCOMES, "outcomes")
        except ReadError as exc:
            return _error(exc.code, exc.message)
        as_of = truncate_ms(self._clock())
        unavailable = self._unavailable(as_of)
        if unavailable is not None:
            return unavailable
        projection_epoch = self._projection_epoch()
        try:
            epoch = self._epoch
            admin, authorized, denied, spaces = await self._scope(token_info, requested)
        except Exception:
            return {"status": "unavailable", "reason": "inventory_unavailable", "as_of": rec.iso(as_of)}
        generations, states, unverified = await self._generations(authorized, spaces)
        partitions = {s: gen.gen for s, gen in generations.items()}
        # The one-hour window's work usage (#2170) needs the worker's job reports whatever the families.
        usage_families = (*fams, "consolidation") if window == "1h" else fams
        maintenance_source = self._maintenance_source(usage_families, authorized, generations, unverified)
        expected_scope = (admin, authorized, denied)
        # Read on every call and before the scope is checked again: an agent's name
        # must not outlive a rename or the right to see it in a cached answer.
        names = await self._agent_names(token_info, fams)

        def still_authorized():
            return (epoch == self._epoch
                    and self._effective_scope(token_info, requested, spaces) == expected_scope)

        if not still_authorized():
            return {"status": "unavailable", "reason": "scope_changed", "as_of": rec.iso(as_of)}
        unavailable = self._unavailable(as_of, projection_epoch=projection_epoch)
        if unavailable is not None:
            return unavailable
        filters = {
            "window": window,
            "space_ids": requested or None,
            "families": list(fams),
            "outcomes": list(outs) if outs else None,
            "rank_by": rank_by,
            "compare": compare,
        }
        key = (
            self._audience(token_info),
            "admin" if admin else "scoped",
            projection_epoch,
            states,
            json.dumps(filters, sort_keys=True),
            int(as_of.timestamp() // CACHE_SECONDS),
            hashlib.sha256(repr(None if names is None else sorted(names.items())).encode()).digest(),
        )
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return copy.deepcopy(cached)

        # Persisted state is loaded and pinned first; the cutoff is then taken
        # with the snapshot, after every await: nothing accepted after it can
        # be in the view (decision 1, §3.2).
        length = WINDOWS[window][2]
        for _attempt in range(2):
            moment = truncate_ms(self._clock())
            handle = await self._prepare(partitions, admin, edge_hours(
                window, window_bounds(window, moment)[0], moment, length))
            if handle is None:
                return {"status": "unavailable", "reason": "index_unavailable", "as_of": rec.iso(moment)}
            try:
                if not still_authorized():
                    return {"status": "unavailable", "reason": "scope_changed", "as_of": rec.iso(moment)}
                as_of = truncate_ms(self._clock())
                start, end, step, count, length = window_bounds(window, as_of)
                live, collects, buffer, pending = self._live()
                live_dropped = self._unflushed_drops()
                edges = edge_hours(window, start, end, length)
                try:
                    view = handle.view(as_of=as_of, edge_hours=edges)
                    break
                except LookupError:
                    continue  # an hour or commit outran the preparation: prepare again
            finally:
                handle.release()
        else:
            return {"status": "unavailable", "reason": "index_warming", "as_of": rec.iso(moment)}
        maintenance, maintenance_unavailable = await self._maintenance(
            maintenance_source, generations, start - length if compare else start, as_of)
        maintenance_unavailable |= maintenance_source is not None and bool(authorized) and not generations
        maintenance_gaps = tuple(gap for gap in maintenance.gaps if gap.family in fams)
        req = aggregate.Request(
            as_of=as_of, start=start, end=end, step=step, length=length, window=window,
            buckets=count, families=fams,
            outcomes=frozenset(outs) if outs else frozenset(aggregate.OUTCOMES),
            rank_by=rank_by, compare=compare, admin=admin, partitions=partitions,
            spaces=authorized, retained_from=self._retained_from(as_of), live=live,
            live_collects=collects, pending=pending, buffer=buffer,
            maintenance=maintenance.rows, maintenance_unavailable=maintenance_unavailable,
            maintenance_gaps=maintenance_gaps,
            maintenance_unverified=bool(maintenance_source is not None and unverified),
            service_state={"last_seal_at": rec.iso(self._writer.last_maintenance_at)
                           if self._writer.last_maintenance_at else None},
            usage=maintenance.usage, usage_unknown=maintenance.usage_unknown,
            usage_starts={s: gen.started_at for s, gen in generations.items()},
            live_dropped=live_dropped, agent_names=names,
        )
        body = await asyncio.to_thread(aggregate.summary, view, req, unverified=unverified)
        if not still_authorized():
            return {"status": "unavailable", "reason": "scope_changed", "as_of": rec.iso(as_of)}
        unavailable = self._unavailable(as_of, projection_epoch=projection_epoch)
        if unavailable is not None:
            return unavailable
        response = {
            "status": "partial" if (body["errors"] or unverified or maintenance_unavailable
                                     or any(gap.end > start and gap.start < end for gap in maintenance_gaps)) else "ok",
            "as_of": rec.iso(as_of),
            "window": {
                "name": window,
                "from": rec.iso(start),
                "to": rec.iso(end),
                "bucket": ("minute" if step == timedelta(minutes=1)
                           else "hour" if step == timedelta(hours=1) else "day"),
                "buckets": [rec.iso(start + i * step) for i in range(count)],
                "timezone": "UTC",
            },
            "filters": filters,
            "scope": {"spaces_count": len(authorized), "denied_spaces": denied},
            **body,
        }
        response = aggregate.fit(response)
        if not maintenance_unavailable:
            self._cache[key] = response
        while len(self._cache) > CACHE_ENTRIES:
            self._cache.popitem(last=False)
        return copy.deepcopy(response)

    # ── operator per-space outcomes (#2194) ───────────────────────────
    async def space_outcomes(self, space_ids, *, window="7d") -> dict:
        """Outcome counters of each listed space, for the operator read.

        The caller has already authorized ``space_ids`` (a deployment operator's
        selected tenant): this takes no token and applies no grant. It returns
        counts, finish times and closed failure codes only
        (:func:`aggregate.space_outcomes`). The cache key carries no audience
        because nothing in the result depends on who asks. Nothing is written.
        """
        if window not in OPERATION_WINDOWS:
            return _error("invalid_argument", "window must be one of 24h, 7d, 30d")
        requested = sorted(set(space_ids))
        if any(type(s) is not str or not SPACE_ID_RE.fullmatch(s) for s in requested):
            return _error("invalid_argument", "space_ids contains a malformed identifier")
        as_of = truncate_ms(self._clock())
        unavailable = self._unavailable(as_of)
        if unavailable is not None:
            return unavailable
        projection_epoch = self._projection_epoch()
        try:
            epoch = self._epoch
            spaces = await self._inventory.spaces()
        except Exception:
            return {"status": "unavailable", "reason": "inventory_unavailable", "as_of": rec.iso(as_of)}
        # A space the catalog does not know cannot be verified: its counters stay null.
        authorized = [s for s in requested if s in spaces]
        generations, states, unverified = await self._generations(authorized, spaces)
        unknown = sorted(set(unverified) | (set(requested) - set(authorized)))
        partitions = {s: gen.gen for s, gen in generations.items()}
        families = tuple(f for group in aggregate.OUTCOME_GROUPS.values() for f in group)
        # As in ``summary``: with an authority source, a space without a verified
        # generation has no safe binding for its jobs, so only its maintenance
        # history is unknown. Without one, an absent generation means no record yet.
        maintenance_unknown = list(unverified)
        maintenance_source = self._maintenance_source(families, authorized, generations, maintenance_unknown)
        unavailable = self._unavailable(as_of, projection_epoch=projection_epoch)
        if unavailable is not None:
            return unavailable
        key = ("operator-outcomes", projection_epoch, tuple(requested), states, window,
               int(as_of.timestamp() // CACHE_SECONDS))
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return copy.deepcopy(cached)
        # Same snapshot discipline as ``summary``: load, then take the cutoff after every await.
        for _attempt in range(2):
            moment = truncate_ms(self._clock())
            handle = await self._prepare(partitions, False, edge_hours(
                window, window_bounds(window, moment)[0], moment, WINDOWS[window][2]))
            if handle is None:
                return {"status": "unavailable", "reason": "index_unavailable", "as_of": rec.iso(moment)}
            try:
                if epoch != self._epoch:
                    return {"status": "unavailable", "reason": "scope_changed", "as_of": rec.iso(moment)}
                as_of = truncate_ms(self._clock())
                start, end, step, count, length = window_bounds(window, as_of)
                live, collects, buffer, pending = self._live()
                live_dropped = self._unflushed_drops()
                try:
                    view = handle.view(as_of=as_of, edge_hours=edge_hours(window, start, end, length))
                    break
                except LookupError:
                    continue
            finally:
                handle.release()
        else:
            return {"status": "unavailable", "reason": "index_warming", "as_of": rec.iso(moment)}
        maintenance, maintenance_unavailable = await self._maintenance(maintenance_source, generations, start, as_of)
        maintenance_unavailable |= maintenance_source is not None and bool(authorized) and not generations
        req = aggregate.Request(
            as_of=as_of, start=start, end=end, step=step, length=length, window=window,
            buckets=count, families=families, outcomes=frozenset(aggregate.OUTCOMES),
            rank_by="operations", compare=False, admin=False, partitions=partitions,
            spaces=requested, retained_from=self._retained_from(as_of), live=live,
            live_collects=collects, pending=pending, buffer=buffer,
            maintenance=maintenance.rows, maintenance_unavailable=maintenance_unavailable,
            maintenance_gaps=maintenance.gaps,
            maintenance_unverified=bool(maintenance_source is not None and maintenance_unknown),
            live_dropped=live_dropped,
        )
        body = await asyncio.to_thread(aggregate.space_outcomes, view, req, unknown=unknown,
                                       maintenance_unknown=maintenance_unknown if maintenance_source else ())
        if epoch != self._epoch:
            return {"status": "unavailable", "reason": "scope_changed", "as_of": rec.iso(as_of)}
        unavailable = self._unavailable(as_of, projection_epoch=projection_epoch)
        if unavailable is not None:
            return unavailable
        response = {
            "status": "partial" if unknown or maintenance_unavailable or (
                maintenance_source is not None and maintenance_unknown) else "ok",
            "as_of": rec.iso(as_of),
            "window": {"name": window, "from": rec.iso(start), "to": rec.iso(end), "timezone": "UTC"},
            "spaces": body,
        }
        if not maintenance_unavailable:
            self._cache[key] = response
        while len(self._cache) > CACHE_ENTRIES:
            self._cache.popitem(last=False)
        return copy.deepcopy(response)

    # ── space_info agents (#2159) ─────────────────────────────────────
    async def agent_history(self, space_id: str):
        """Notes per agent of one space over the retained window, or ``None``.

        The caller (``space_info``) has already authorized ``space_id``. Only
        the space's verified generation is read, from its hourly admission
        folds; the event loop takes the snapshot only (as the summary does)
        and the folds are decoded and summed in a worker thread. ``complete``
        counts SHORT history from ``from``: the retained window's start, or
        the later start of SHORT collection. It is false unless that span is
        collected without gap, dropped record or unverified generation, and
        each hour's notes are attributed: counts are then withheld by the
        caller, never presented as totals. Buffered records are counted, as in
        the summary.
        Cached like the summary; ``space_changed`` clears the cache.
        """
        from ..space_agents import fold_history

        as_of = truncate_ms(self._clock())
        if self._unavailable(as_of) is not None:
            return None
        projection_epoch = self._projection_epoch()
        key = ("agents", projection_epoch, space_id, int(as_of.timestamp() // CACHE_SECONDS))
        cached = self._cache.get(key)
        if cached is not None:
            self._cache.move_to_end(key)
            return copy.deepcopy(cached)
        epoch = self._epoch
        spaces = await self._inventory.spaces()
        if space_id not in spaces:
            return None
        generations, _states, unverified = await self._generations([space_id], spaces)
        gen = generations.get(space_id)
        if gen is None:
            return None
        partitions = {space_id: gen.gen}
        part = (space_id, gen.gen)

        def edges(moment):
            # The partial hours of the window, and the last two hours for exact last-note times.
            hour = int(moment.timestamp() // 3600)
            first = int(self._retained_from(moment).timestamp() // 3600)
            return {hour, hour - 1, first} | self._buffer_hours()

        handle = await self._prepare(partitions, False, edges(as_of))
        if handle is None:
            return None
        try:
            as_of = truncate_ms(self._clock())
            live, collects, buffer, pending = self._live()
            exact_hours = edges(as_of)
            # No edge hour here: their packed entries are decoded in the worker, never on the loop.
            view = handle.view(as_of=as_of, edge_hours=())
            history = handle.entries_snapshot(part)
        except LookupError:
            return None
        finally:
            handle.release()
        retained = self._retained_from(as_of)
        req = aggregate.Request(
            as_of=as_of, start=retained, end=as_of, step=timedelta(days=1), length=as_of - retained,
            window="custom", buckets=1, families=("short",), outcomes=frozenset(aggregate.OUTCOMES),
            rank_by="operations", compare=False, admin=False, partitions=partitions, spaces=[space_id],
            retained_from=retained, live=live, live_collects=collects, pending=pending, buffer=buffer,
        )

        def compute():
            # The edge hours' entries: the committed snapshot, decoded here, then any fresh delta
            # record the view already holds; buffered records join them in the overlay, as in the summary.
            own = view.entries.setdefault(part, {})
            for hour in exact_hours:
                own[hour] = [*(history.get(hour) or ()), *own.get(hour, ())]
            aggregate.overlay(view, req.buffer, req.live.writer if req.live else "", req.partitions)
            started = aggregate.Coverages(view, req).started("short")
            if started is None or started >= as_of:
                return None
            # Nothing was collected before SHORT collection started: count from there.
            since = max(retained, started)
            span = dataclasses.replace(req, start=since, length=as_of - since)
            coverage = aggregate.coverage_section(aggregate.Coverages(view, span), span, unverified)
            agents, exact = fold_history(aggregate.admissions_in(view, req, retained, as_of),
                                         view.entries.get(part, {}), history, exact_hours,
                                         retained.timestamp(), as_of.timestamp())
            return since, coverage, agents, exact

        computed = await asyncio.to_thread(compute)
        if (epoch != self._epoch or computed is None
                or self._unavailable(as_of, projection_epoch=projection_epoch) is not None):
            return None
        since, coverage, agents, exact = computed
        short = coverage["families"]["short"]
        if not short["collected"]:
            return None
        complete = (exact and short["complete"] and not coverage["dropped_records"]
                    and not coverage["history_unverified_count"])
        payload = {"from": rec.iso(since), "complete": complete, "agents": agents}
        self._cache[key] = payload
        while len(self._cache) > CACHE_ENTRIES:
            self._cache.popitem(last=False)
        return copy.deepcopy(payload)

    # ── space_activity_operations ─────────────────────────────────────
    def _encode(self, payload: dict) -> str:
        raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        mac = hmac.new(self._key, raw, hashlib.sha256).digest()[:16]
        return (base64.urlsafe_b64encode(raw).rstrip(b"=") + b"." +
                base64.urlsafe_b64encode(mac).rstrip(b"=")).decode("ascii")

    def _decode(self, cursor) -> dict:
        try:
            if type(cursor) is not str or len(cursor) > 2048:
                raise ValueError
            body, mac = cursor.split(".")
            raw = base64.urlsafe_b64decode(body + "=" * (-len(body) % 4))
            given = base64.urlsafe_b64decode(mac + "=" * (-len(mac) % 4))
            if not hmac.compare_digest(given, hmac.new(self._key, raw, hashlib.sha256).digest()[:16]):
                raise ValueError
            payload = json.loads(raw)
            key = payload["k"]
            if (
                payload.get("v") != 1
                or type(key) is not list
                or len(key) != 4
                or type(key[0]) not in (int, float)
                or not all(type(k) is str for k in key[1:])
            ):
                raise ValueError
            payload["as_of"] = rec.parse_time(payload["a"])
            # Replaced revisions are kept only this long (index.CURSOR_TTL).
            if self._clock() - payload["as_of"] > CURSOR_TTL:
                raise ValueError
            return payload
        except Exception:
            raise ReadError("cursor_invalid", "The cursor is invalid or no longer applies") from None

    @staticmethod
    def _digest(audience, filters, states, as_of) -> str:
        raw = json.dumps([audience, filters, states, rec.iso(as_of)], sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    async def operations(self, token_info, *, window="", from_="", to="", space_ids="",
                         families="", outcomes="", origin="", min_duration_s=None,
                         max_duration_s=None, limit=50, cursor="") -> dict:
        if not _has_read(token_info):
            return _error("permission_denied", "The 'read' permission is required for this operation")
        try:
            if window and window not in OPERATION_WINDOWS:
                raise ReadError("invalid_argument", "window must be one of 24h, 7d, 30d")
            if bool(from_) != bool(to):
                raise ReadError("invalid_argument", "from and to must be given together")
            if from_ and window:
                raise ReadError("invalid_argument", "give either window or from/to")
            span = None
            if from_:
                span = rec.parse_time(from_), rec.parse_time(to)
                if not span[0] < span[1] or span[1] - span[0] > MAX_RANGE:
                    raise ReadError("invalid_argument", "from must precede to by at most 31 days")
            requested = _space_ids(space_ids)
            fams = _csv(families, aggregate.OP_FAMILIES, "families") or aggregate.OP_FAMILIES
            outs = _csv(outcomes, aggregate.OUTCOMES, "outcomes") or aggregate.OUTCOMES
            origins = _csv(origin, ORIGINS, "origin")
            durations = []
            for name, value in (("min_duration_s", min_duration_s), ("max_duration_s", max_duration_s)):
                if value is not None and (type(value) not in (int, float) or not 0 <= value < 10**9):
                    raise ReadError("invalid_argument", f"{name} must be a non-negative number")
                durations.append(None if value is None else float(value))
            if None not in durations and durations[0] > durations[1]:
                raise ReadError("invalid_argument", "min_duration_s exceeds max_duration_s")
            if type(limit) is not int or not 1 <= limit <= 100:
                raise ReadError("invalid_argument", "limit must be between 1 and 100")
            payload = self._decode(cursor) if cursor else None
        except ReadError as exc:
            return _error(exc.code, exc.message)
        except rec.RecordError:
            return _error("invalid_argument", "from and to must be ISO 8601 UTC times")

        as_of = payload["as_of"] if payload else truncate_ms(self._clock())
        unavailable = self._unavailable(as_of)
        if unavailable is not None:
            return unavailable
        projection_epoch = self._projection_epoch()
        epoch = self._epoch
        try:
            admin, authorized, denied, spaces = await self._scope(token_info, requested)
        except Exception:
            return {"status": "unavailable", "reason": "inventory_unavailable", "as_of": rec.iso(as_of)}
        generations, states, unverified = await self._generations(authorized, spaces)
        partitions = {s: gen.gen for s, gen in generations.items()}
        maintenance_source = self._maintenance_source(fams, authorized, generations, unverified)
        expected_scope = (admin, authorized, denied)

        def still_authorized():
            # Same rule as the summary: a revocation or lifecycle event during
            # any await withholds the page (no rows from an outdated scope).
            return (epoch == self._epoch
                    and self._effective_scope(token_info, requested, spaces) == expected_scope)

        if not still_authorized():
            return {"status": "unavailable", "reason": "scope_changed", "as_of": rec.iso(as_of)}
        audience = "admin" if admin else "scoped"
        handle = await self._prepare(partitions, admin)
        if handle is None:
            return {"status": "unavailable", "reason": "index_unavailable", "as_of": rec.iso(as_of)}
        if not still_authorized():
            handle.release()
            return {"status": "unavailable", "reason": "scope_changed", "as_of": rec.iso(as_of)}
        if payload is None:
            # A first page's cutoff is taken with the snapshot, after every await.
            as_of = truncate_ms(self._clock())
        filters = {
            "window": window or (None if span else "7d"),
            "from": from_ or None,
            "to": to or None,
            "space_ids": requested or None,
            "families": list(fams),
            "outcomes": list(outs),
            "origin": list(origins) if origins else None,
            "min_duration_s": durations[0],
            "max_duration_s": durations[1],
            "limit": limit,
        }
        # The page size is not a filter: it may change between pages.
        digest = self._digest(
            audience, {k: v for k, v in filters.items() if k != "limit"}, states, as_of
        )
        if payload is not None and not hmac.compare_digest(payload.get("d", ""), digest):
            handle.release()
            return _error("cursor_invalid", "The cursor is invalid or no longer applies")
        if span:
            start, end = span[0], min(span[1], as_of)
        else:
            start, end, *_ = window_bounds(filters["window"], as_of)
        live, collects, buffer, _pending = self._live()
        try:
            view = handle.view(as_of=as_of)
        except LookupError:
            return {"status": "unavailable", "reason": "index_warming", "as_of": rec.iso(as_of)}
        finally:
            handle.release()
        after = None
        if payload:
            k = payload["k"]
            after = (-float(k[0]), k[1], k[2], k[3])
        maintenance, maintenance_unavailable = await self._maintenance(maintenance_source, generations, start, as_of)
        maintenance_unavailable |= maintenance_source is not None and bool(authorized) and not generations
        maintenance_gaps = tuple(gap for gap in maintenance.gaps if gap.family in fams)
        page_req = aggregate.PageRequest(
            as_of=as_of, start=start, end=max(start, end), partitions=partitions,
            families=fams, outcomes=frozenset(outs), origins=frozenset(origins) if origins else None,
            min_duration=durations[0], max_duration=durations[1], limit=limit, after=after,
            live=live, buffer=buffer, maintenance=maintenance.rows,
        )
        cov_req = aggregate.Request(
            as_of=as_of, start=start, end=max(start, end), step=timedelta(days=1),
            length=end - start, window=filters["window"] or "custom", buckets=1,
            families=aggregate.FAMILIES, outcomes=frozenset(outs), rank_by="operations",
            compare=False, admin=admin, partitions=partitions, spaces=authorized,
            retained_from=self._retained_from(as_of), live=live, live_collects=collects,
            pending=_pending, maintenance_unavailable=maintenance_unavailable,
            maintenance_gaps=maintenance_gaps,
            maintenance_unverified=bool(maintenance_source is not None and unverified),
        )

        def compute():
            page, more = aggregate.operations(view, page_req)
            coverage = aggregate.coverage_section(aggregate.Coverages(view, cov_req), cov_req, unverified)
            return page, more, coverage

        page, more, coverage = await asyncio.to_thread(compute)
        if not still_authorized():
            return {"status": "unavailable", "reason": "scope_changed", "as_of": rec.iso(as_of)}
        unavailable = self._unavailable(as_of, projection_epoch=projection_epoch)
        if unavailable is not None:
            return unavailable
        response = {
            "status": "partial" if (unverified or maintenance_unavailable
                                     or any(gap.end > start and gap.start < end for gap in maintenance_gaps)) else "ok",
            "as_of": rec.iso(as_of),
            "filters": filters,
            "scope": {"spaces_count": len(authorized), "denied_spaces": denied},
            "coverage": coverage,
            "rows": [row for _, row in page],
            "next_cursor": None,
        }

        def cursor_after(key):
            return self._encode({
                "v": 1, "a": rec.iso(as_of), "d": digest,
                "k": [-key[0], key[1], key[2], key[3]],
            })

        # The whole serialized response stays under the cap: rows are dropped
        # from the end and the cursor resumes after the last row kept. The
        # metadata is bounded (ids, gaps and unverified spaces ≤ 100 each);
        # if it still did not fit, a bounded error envelope is returned.
        while True:
            if (more or len(response["rows"]) < len(page)) and response["rows"]:
                response["next_cursor"] = cursor_after(page[len(response["rows"]) - 1][0])
            if aggregate.response_size(response) <= aggregate.MAX_RESPONSE_BYTES:
                return response
            if len(response["rows"]) <= 1:
                # Never an empty page that would end pagination silently.
                return aggregate.too_large(response)
            response["rows"].pop()
