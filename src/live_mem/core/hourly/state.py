# -*- coding: utf-8 -*-
"""Effective state of the hourly summaries and the reason when they cannot run (#3742).

``hourly_effective_state`` is the one function every surface reads: the startup
warning, the Configuration view and the operator API. It changes no behaviour:
it only says what the process does.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("live_mem.hourly")


def hourly_effective_state(settings, *, local_mode: bool, chat_configured: bool | None = None):
    """``(state, reason)``: ``off``, ``running`` or ``blocked`` with its reason.

    ``chat_configured`` is ``None`` where the chat profile cannot be observed;
    the profile is then not judged.
    """

    if not settings.hourly_summaries_enabled:
        return "off", None
    if not settings.analytics_enabled:
        return "blocked", "analytics disabled"
    if local_mode:
        return "blocked", "local mode off"
    if chat_configured is False:
        return "blocked", "no chat profile"
    return "running", None


def warn_if_hourly_blocked(chat_configured: bool | None = None) -> None:
    """One startup warning when the switch is on and the state is blocked."""

    from ...config import get_settings
    from ..local_mode import local_mode_active

    state, reason = hourly_effective_state(
        get_settings(), local_mode=local_mode_active(), chat_configured=chat_configured)
    if state == "blocked":
        logger.warning("hourly summaries are switched on but blocked: %s", reason)
