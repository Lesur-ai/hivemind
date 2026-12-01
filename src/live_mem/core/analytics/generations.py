# -*- coding: utf-8 -*-
"""Analytics generations of a space id (contract §6.6).

A generation is one analytics lifecycle of a space id, bound to the
``created_at`` of its ``_meta.json``. A new generation starts only on positive
evidence: a successful read shows the object absent, bound to another
``created_at``, closed, or superseded by the disabled marker. Ambiguous
evidence never starts a generation and never serves history.
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
from dataclasses import dataclass, replace
from datetime import datetime, timedelta

from .records import GEN_RE, SCHEMA_VERSION, SPACE_ID_RE, RecordError, iso, parse_time, utc_now
from .store import DISABLED_KEY, GENERATION_PREFIX, MutableObjectCache

logger = logging.getLogger("live_mem.analytics")

WRITE_TTL_SECONDS = 300


class GenerationAmbiguous(Exception):
    """Generation evidence could not be read or verified."""


@dataclass(frozen=True)
class Generation:
    space_id: str
    gen: str
    created_at: str
    started_at: datetime
    closed_at: datetime | None
    # Identity of the disabled marker current when this generation started:
    # a later marker supersedes it, whatever the clocks say.
    marker: str | None = None


def generation_key(space_id: str) -> str:
    return f"{GENERATION_PREFIX}{space_id}.json"


def encode_generation(value: Generation) -> str:
    return json.dumps(
        {
            "v": SCHEMA_VERSION,
            "space_id": value.space_id,
            "gen": value.gen,
            "created_at": value.created_at,
            "started_at": iso(value.started_at),
            "closed_at": iso(value.closed_at) if value.closed_at else None,
            "marker": value.marker,
        },
        separators=(",", ":"),
    )


def parse_generation(text: str, space_id: str) -> Generation:
    try:
        data = json.loads(text)
        if type(data) is not dict:
            raise RecordError("generation_invalid")
        version = data.get("v")
        if type(version) is not int or version != SCHEMA_VERSION:
            raise RecordError("unknown_version")
        gen, created_at = data.get("gen"), data.get("created_at")
        if (
            data.get("space_id") != space_id
            or type(gen) is not str
            or not GEN_RE.fullmatch(gen)
            or type(created_at) is not str
            or not created_at
        ):
            raise RecordError("generation_invalid")
        closed, marker = data.get("closed_at"), data.get("marker")
        if marker is not None and (type(marker) is not str or not GEN_RE.fullmatch(marker)):
            raise RecordError("generation_invalid")
        return Generation(
            space_id,
            gen,
            created_at,
            parse_time(data.get("started_at")),
            None if closed is None else parse_time(closed),
            marker,
        )
    except (ValueError, RecordError) as exc:
        raise GenerationAmbiguous(str(exc)) from None


class GenerationRegistry:
    """Write-side resolution and read-side verification of generations."""

    def __init__(self, storage, cache: MutableObjectCache, *, clock=utc_now):
        self._storage = storage
        self._cache = cache
        self.cache = cache
        self._clock = clock
        self._memory: dict[str, tuple[str, datetime]] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        # Advanced by every lifecycle hook (delete, restore, Mesh import) so a
        # record appended before it can never be bound to a later incarnation.
        self._epochs: dict[str, int] = {}
        # space_delete hides the space at once (§6.6): while a close is pending
        # at epoch E, only a generation this process started at an epoch after
        # E (a restore or import) is current. Lifecycle order, never clocks.
        self._closing: dict[str, int] = {}
        self._started: dict[str, tuple[str, int]] = {}

    def _lock(self, space_id: str) -> asyncio.Lock:
        return self._locks.setdefault(space_id, asyncio.Lock())

    def _started_after(self, space_id: str, gen: str, epoch: int) -> bool:
        started = self._started.get(space_id)
        return started is not None and started[0] == gen and started[1] > epoch

    def _hidden_by_close(self, space_id: str, gen: str) -> bool:
        closing = self._closing.get(space_id)
        return closing is not None and not self._started_after(space_id, gen, closing)

    def binding(self, space_id: str) -> tuple[int, str | None]:
        """Append-time binding, from process memory only (no I/O).

        The lifecycle epoch and the generation known for the space right now.
        """

        remembered = self._memory.get(space_id)
        return self._epochs.get(space_id, 0), (remembered[0] if remembered else None)

    def lifecycle_epoch(self, space_id: str) -> int:
        return self._epochs.get(space_id, 0)

    def _remember(self, space_id: str, gen: str, epoch: int) -> None:
        """Remember a resolution only if no lifecycle event happened during it."""

        if self._epochs.get(space_id, 0) == epoch:
            self._memory[space_id] = (gen, self._clock())

    def invalidate(self, space_id: str) -> None:
        """A lifecycle event: forget the generation and advance the epoch."""

        self._memory.pop(space_id, None)
        self._epochs[space_id] = self._epochs.get(space_id, 0) + 1

    async def marker(self) -> str | None:
        """Identity of the current disabled marker, ``None`` if there is none.

        Raises when unverifiable. Each process started with analytics disabled
        writes a new random identity, so a generation started earlier is
        superseded by identity, never by comparing clocks.
        """

        try:
            text = await self._cache.read(DISABLED_KEY)
        except Exception as exc:
            raise GenerationAmbiguous("marker_unreadable") from exc
        if text is None:
            return None
        try:
            data = json.loads(text)
            if type(data) is not dict or type(data.get("v")) is not int or data["v"] != SCHEMA_VERSION:
                raise RecordError("unknown_version")
            parse_time(data.get("disabled_at"))
            marker = data.get("id")
            if type(marker) is not str or not GEN_RE.fullmatch(marker):
                raise RecordError("marker_invalid")
            return marker
        except (ValueError, RecordError):
            raise GenerationAmbiguous("marker_invalid") from None

    async def mark_disabled(self) -> None:
        """Record that this process runs with analytics disabled (§6.6)."""

        body = json.dumps(
            {"v": SCHEMA_VERSION, "id": secrets.token_hex(16), "disabled_at": iso(self._clock())},
            separators=(",", ":"),
        )
        await self._cache.write(DISABLED_KEY, body)

    async def read(self, space_id: str) -> Generation | None:
        try:
            text = await self._cache.read(generation_key(space_id))
        except GenerationAmbiguous:
            raise
        except Exception as exc:
            raise GenerationAmbiguous("generation_unreadable") from exc
        return None if text is None else parse_generation(text, space_id)

    @staticmethod
    def _current(value: Generation | None, created_at: str, marker: str | None) -> bool:
        return (
            value is not None
            and value.closed_at is None
            and value.created_at == created_at
            and value.marker == marker
        )

    async def verified(self, space_id: str, created_at: str) -> tuple[str | None, str]:
        generation, reason = await self.verified_generation(space_id, created_at)
        return generation.gen if generation is not None else None, reason

    async def verified_generation(self, space_id: str, created_at: str) -> tuple[Generation | None, str]:
        """Generation whose records may be served, with the reason otherwise.

        ``absent``: no generation exists yet; ``superseded``: the object is
        closed, rebound or older than the disabled marker; ``unverified``: the
        evidence could not be read or has an unknown version.
        """

        if type(created_at) is not str or not created_at:
            return None, "unverified"
        try:
            marker = await self.marker()
            value = await self.read(space_id)
        except GenerationAmbiguous:
            return None, "unverified"
        if value is None:
            return None, "absent"
        if not self._current(value, created_at, marker) or self._hidden_by_close(space_id, value.gen):
            return None, "superseded"
        return value, "ok"

    async def open_generation(self, space_id: str) -> tuple[str | None, bool]:
        """The open generation and whether the evidence is conclusive.

        Used by the purge: ``(gen, True)`` for an open current generation,
        ``(None, True)`` when a successful read shows it closed or superseded,
        ``(None, False)`` when the object is absent or unreadable (never a
        reason to delete anything).
        """

        try:
            marker = await self.marker()
            value = await self.read(space_id)
        except GenerationAmbiguous:
            return None, False
        if value is None:
            return None, False
        if (
            value.closed_at is None
            and value.marker == marker
            and not self._hidden_by_close(space_id, value.gen)
        ):
            return value.gen, True
        return None, True

    async def for_write(self, space_id: str) -> str | None:
        """Generation to stamp on a new record, or ``None`` (never served).

        Runs in the writer or in the bounded durable job binding at admission.
        """

        if type(space_id) is not str or not SPACE_ID_RE.fullmatch(space_id):
            return None
        epoch = self.lifecycle_epoch(space_id)
        now = self._clock()
        remembered = self._memory.get(space_id)
        if remembered and now - remembered[1] < timedelta(seconds=WRITE_TTL_SECONDS):
            return remembered[0]
        async with self._lock(space_id):
            try:
                meta = await self._storage.get_json(f"{space_id}/_meta.json")
            except Exception as exc:
                logger.warning("analytics: space metadata unreadable (%s)", type(exc).__name__)
                return None
            created_at = meta.get("created_at") if isinstance(meta, dict) else None
            if type(created_at) is not str or not created_at:
                self._memory.pop(space_id, None)
                return None
            try:
                marker = await self.marker()
                current = await self.read(space_id)
            except GenerationAmbiguous:
                return None
            if self._current(current, created_at, marker) and not self._hidden_by_close(
                space_id, current.gen
            ):
                self._remember(space_id, current.gen, epoch)
                return current.gen
            return await self._start(space_id, created_at, marker, epoch)

    async def start_new(self, space_id: str, created_at: str) -> str | None:
        """Unconditionally start a read-back generation (restore, Mesh import).

        ``None`` means it could not be established; the caller then refuses
        before any space mutation (``analytics_generation_unavailable``).
        """

        if type(space_id) is not str or not SPACE_ID_RE.fullmatch(space_id):
            return None
        if type(created_at) is not str or not created_at:
            return None
        # A restore or import is a lifecycle event before anything else: records
        # buffered earlier never join the incarnation it creates, and the
        # generation it starts is later than any pending close.
        self.invalidate(space_id)
        epoch = self.lifecycle_epoch(space_id)
        async with self._lock(space_id):
            try:
                marker = await self.marker()
            except GenerationAmbiguous:
                return None
            return await self._start(space_id, created_at, marker, epoch)

    def close_in_memory(self, space_id: str) -> None:
        """Hide the space's generation immediately; never awaits, never raises."""

        self.invalidate(space_id)
        self._closing[space_id] = self.lifecycle_epoch(space_id)

    async def close(self, space_id: str) -> bool:
        """Durably close the generation hidden by :meth:`close_in_memory`.

        The current generation is closed unless this process started it after
        the delete (a restore or import at a later lifecycle epoch).
        """

        async with self._lock(space_id):
            closing = self._closing.get(space_id)
            if closing is None:
                return True
            try:
                current = await self.read(space_id)
                if (
                    current is not None
                    and current.closed_at is None
                    and not self._started_after(space_id, current.gen, closing)
                ):
                    closed = replace(current, closed_at=parse_time(iso(self._clock())))
                    await self._cache.write(generation_key(space_id), encode_generation(closed))
                    if await self.read(space_id) != closed:
                        return False
            except Exception as exc:
                logger.warning("analytics: generation close failed (%s)", type(exc).__name__)
                return False
            if self._closing.get(space_id) == closing:
                del self._closing[space_id]
            return True

    async def _start(
        self, space_id: str, created_at: str, marker: str | None, epoch: int
    ) -> str | None:
        # The stored millisecond precision, so the read-back compares exactly.
        started = parse_time(iso(self._clock()))
        value = Generation(space_id, secrets.token_hex(16), created_at, started, None, marker)
        try:
            await self._cache.write(generation_key(space_id), encode_generation(value))
            stored = await self.read(space_id)
        except Exception as exc:
            logger.warning("analytics: generation write failed (%s)", type(exc).__name__)
            return None
        if stored != value:
            return None
        self._started[space_id] = (value.gen, epoch)
        self._remember(space_id, value.gen, epoch)
        return value.gen
