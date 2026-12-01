# -*- coding: utf-8 -*-
"""Hourly space summaries: derived, instance-owned, non-authoritative (#1456).

Objects live under ``_system/hourly/v1/``, outside every space prefix and
shared space state; backup, restore, Mesh and ``space_delete`` never carry
them. Incarnation is the analytics generation of the space, so this feature
runs only with analytics. Inference is used only by the background worker;
the internal reader never calls it. No tool, route or Portal surface exposes
either (FEED #1457 owns authorization of a public read).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging

logger = logging.getLogger("live_mem.hourly")

_worker = None
_reader = None
_feed = None
_task: asyncio.Task | None = None


def get_reader():
    """The internal read adapter, or ``None`` when the feature is not running."""

    return _reader


def get_feed():
    """The authorized public read surface (FEED #1457), or ``None`` when stopped."""

    return _feed


def status() -> dict:
    worker = _worker
    return worker.status() if worker is not None else {"state": "stopped", "enabled": False}


async def start_hourly(storage, registry, inventory) -> None:
    """Started by ``start_analytics`` with its generation registry and inventory.

    With ``HOURLY_SUMMARIES_ENABLED=false`` or in local mode the worker only
    runs the daily retention/erasure maintenance and serves nothing.
    """

    global _worker, _reader, _feed, _task
    if _task is not None:
        return
    from ...config import get_settings
    from .. import short_trash
    from ..local_mode import local_mode_active
    from .feed import HourlyFeed
    from .query import HourlySummaryReader
    from .worker import HourlyWorker

    settings = get_settings()
    enabled = settings.hourly_summaries_enabled and not local_mode_active()
    retention = settings.hourly_summaries_retention_days
    _worker = HourlyWorker(storage, registry, inventory, retention_days=retention,
                           trash_days=short_trash.retention_days, enabled=enabled,
                           concurrency=settings.hourly_summaries_concurrency)
    _reader = HourlySummaryReader(storage, registry, retention_days=retention,
                                  trash_days=short_trash.retention_days) if enabled else None
    _feed = HourlyFeed(_reader, inventory, storage, trash_days=short_trash.retention_days)
    _task = asyncio.create_task(_worker.run(), name="hourly-summaries")


async def stop_hourly() -> None:
    global _worker, _reader, _feed, _task
    _feed = None
    _reader = None
    task, _task = _task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
    _worker = None
