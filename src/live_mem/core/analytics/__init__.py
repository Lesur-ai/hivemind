# -*- coding: utf-8 -*-
"""Portal analytics durable history (EPIC #692, STATS-1 #694, ADR-0032).

Derived, instance-local and non-authoritative: records live under
``_system/analytics/v1/``, outside every space prefix and shared space state,
and never decide commit, rollback, recovery, membership or deletion. The
process owns one writer, started and stopped by the ASGI lifespan.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

logger = logging.getLogger("live_mem.analytics")

_writer = None
_task: asyncio.Task | None = None
_marker_task: asyncio.Task | None = None
_observer_task: asyncio.Task | None = None
_index_task: asyncio.Task | None = None
_read = None
MARKER_RETRY_SECONDS = 60
INDEX_DRAIN_SECONDS = 5


def get_writer():
    """The live writer, or ``None`` when analytics is disabled or stopped."""

    return _writer


def read_surface():
    """The read surface of the two analytics tools (#697), or ``None``."""

    return _read


def _invalidate_reads() -> None:
    read = _read
    if read is not None:
        try:
            read.invalidate()
        except Exception as exc:
            logger.warning("analytics: read invalidation failed (%s)", type(exc).__name__)


def _forget_roster(space_id: str) -> None:
    """#2243: an effective delete, restore or import ends the agents the roster remembers.

    Only these lifecycle hooks call it, never ``space_changed``, which also runs
    after attempts that changed nothing (a create answered ``already_exists``).
    """

    try:
        from ..space_agents import forget
        forget(space_id)
    except Exception as exc:
        logger.warning("analytics: roster memory reset failed (%s)", type(exc).__name__)


def space_changed(space_id: str) -> None:
    """After create, delete or restore of a space: forget cached reads.

    Never raises and never blocks: the next read refreshes the inventory.
    """

    _invalidate_reads()


def emit(builder, /, **fields) -> bool:
    """Buffer one record built by ``records.<builder>``; never raises."""

    writer = _writer
    return writer.emit(builder, **fields) if writer is not None else False


def observe_http(bucket: str, status: int, elapsed_ms: float) -> None:
    """Called by ``MetricsMiddleware`` for every measured request; O(1)."""

    writer = _writer
    if writer is not None:
        writer.observe_http(bucket, status, elapsed_ms)


_background: set = set()
CLOSE_ATTEMPTS = 5
UNAVAILABLE_CODE = "analytics_generation_unavailable"


async def _close_durably(registry, space_id: str) -> None:
    for attempt in range(CLOSE_ATTEMPTS):
        if await registry.close(space_id):
            return
        await asyncio.sleep(2 ** attempt)
    logger.warning("analytics: generation close not confirmed; history stays hidden in memory")


def close_generation(space_id: str) -> None:
    """``space_delete`` hook (§6.6): best effort, never blocks the deletion.

    The generation is hidden immediately in process memory; the durable close
    runs in the background and is retried a bounded number of times.
    """

    _invalidate_reads()
    _forget_roster(space_id)
    writer = _writer
    if writer is None:
        return
    try:
        activity = getattr(writer, "long_activity", None)
        if activity is not None:
            activity.close_space(space_id)
    except Exception:
        pass  # An observer defect must never skip the generation boundary.
    try:
        writer.registry.close_in_memory(space_id)
        task = asyncio.get_running_loop().create_task(
            _close_durably(writer.registry, space_id), name="analytics-generation-close"
        )
        _background.add(task)
        task.add_done_callback(_background.discard)
    except Exception as exc:
        logger.warning("analytics: generation close not scheduled (%s)", type(exc).__name__)


async def require_new_generation(space_id: str, load_created_at) -> bool:
    """Lifecycle precondition of restore of an absent space and Mesh import.

    Called before the operation's first space mutation. ``load_created_at``
    returns the ``created_at`` the recreated space will carry. ``False`` means
    the new generation could not be written and read back: the caller refuses
    with ``analytics_generation_unavailable`` and mutates nothing. With
    analytics disabled there is nothing to protect (the disabled marker makes
    the next enabled process start new generations), so this returns ``True``.
    A space without a ``created_at`` can never be served, so it needs none.
    """

    _forget_roster(space_id)
    writer = _writer
    if writer is None:
        return True
    try:
        created_at = await load_created_at()
    except Exception as exc:
        logger.warning("analytics: created_at unreadable (%s)", type(exc).__name__)
        return False
    if type(created_at) is not str or not created_at:
        return True
    started = await writer.registry.start_new(space_id, created_at) is not None
    _invalidate_reads()
    return started


async def _mark_disabled_until_written(registry) -> None:
    while True:
        try:
            await registry.mark_disabled()
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "analytics: disabled marker write failed (%s); retrying", type(exc).__name__
            )
        await asyncio.sleep(MARKER_RETRY_SECONDS)


async def start_analytics() -> None:
    """Idempotent process startup; never an MCP-session lifecycle hook."""

    global _writer, _task, _marker_task, _observer_task, _index_task, _read
    if _task is not None or _marker_task is not None:
        return
    from ...config import get_settings
    from ..storage import get_storage
    from .generations import GenerationRegistry
    from .inventory import SpaceInventory
    from .read import ReadSurface
    from .records import utc_now
    from .store import MutableObjectCache
    from .writer import AnalyticsWriter

    from ..hourly.state import warn_if_hourly_blocked

    warn_if_hourly_blocked()  # #3742: once at startup, whichever way the process goes on
    storage = get_storage()
    registry = GenerationRegistry(storage, MutableObjectCache(storage))
    inventory = SpaceInventory()
    if not get_settings().analytics_enabled:
        # Nothing is collected; the marker makes the next enabled process
        # start a new generation for every space (§6.6).
        _read = ReadSurface(None, None, inventory, enabled=False)
        _marker_task = asyncio.create_task(
            _mark_disabled_until_written(registry), name="analytics-disabled-marker"
        )
        return
    retention = get_settings().analytics_retention_days
    # Durable intake lives in the process-owned operational store (OP4); it is
    # started first, and there is no RAM-only fallback.
    from ..operational import get_operational_runtime
    from .spool import Spool

    from .persistent import PersistentIndex

    runtime = get_operational_runtime()
    spool = Spool(runtime.begin)
    _writer = AnalyticsWriter(storage, registry, spool=spool, retention_days=retention)
    _writer.inventory = inventory
    # The read model persists in the same store (OP5): a restart reopens it
    # and replays only the history that changed.
    index = PersistentIndex(runtime.begin, retention_days=retention, registry=registry)
    _writer.index = index
    _read = ReadSurface(_writer, index, inventory)
    _task = asyncio.create_task(_writer.run(), name="analytics-writer")
    _observer_task = asyncio.create_task(_writer.long_activity.run(), name="analytics-long-observer")
    _index_task = asyncio.create_task(
        index.run(storage, registry.cache, utc_now), name="analytics-read-index"
    )
    # Hourly summaries (#1456) bind their incarnation to these generations.
    # Derived and optional: a defect there never stops analytics or startup.
    from ..hourly import start_hourly

    try:
        await start_hourly(storage, registry, inventory)
    except Exception as exc:
        logger.warning("analytics: hourly summaries not started (%s)", type(exc).__name__)


async def stop_analytics() -> None:
    global _writer, _task, _marker_task, _observer_task, _index_task, _read
    _read = None
    from ..hourly import stop_hourly

    await stop_hourly()
    observer, _observer_task = _observer_task, None
    task, _task = _task, None
    marker, _marker_task = _marker_task, None
    indexing, _index_task = _index_task, None
    for pending in (observer, task, marker):
        if pending is not None:
            pending.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await pending
    writer, _writer = _writer, None
    if writer is not None:
        await writer.stop()
        # Commit what the final flush indexed (bounded); anything left is
        # replayed from history or the spool by the next process.
        drain = getattr(writer.index, "drain", None)
        if drain is not None and getattr(writer.index, "ready", False):
            with contextlib.suppress(Exception):
                await asyncio.wait_for(drain(), INDEX_DRAIN_SECONDS)
    if indexing is not None:
        indexing.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await indexing
    for pending in list(_background):
        pending.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await pending
