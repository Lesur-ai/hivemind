# -*- coding: utf-8 -*-
"""Space-existence inventory of every Analytics reader (§8, §9.3, OP5 #1491).

Analytics owns no root or metadata scan: this is a paged view of the Core
space catalog (OP2), which reads only the operational store. A fresh or
retained catalog row supplies the space's ``created_at``; a row without a
usable observation supplies ``None`` so its history is reported unverified,
never silently dropped. A space the catalog has not published yet is absent.
At most every 60 s, shared by every caller; lifecycle hooks invalidate it and
a refresh that overlapped an invalidation is returned but never cached.
Authorization is not decided here: callers intersect this set with the fresh
token's allowlist on every request, and generations are verified per read.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

from .records import SPACE_ID_RE, utc_now

TTL = timedelta(seconds=60)
PAGE = 100
MAX_PAGES = 1000


def _core_catalog():
    from ..core_catalog import get_core_catalog

    return get_core_catalog()


class SpaceInventory:
    def __init__(self, catalog=_core_catalog, *, clock=utc_now):
        # ``catalog`` returns the running catalog (or ``None`` before start).
        self._catalog = catalog
        self._clock = clock
        self._spaces: dict[str, str | None] | None = None
        self._at = None
        self._epoch = 0
        self._refresh: asyncio.Future | None = None
        self._refresh_epoch = -1

    def invalidate(self) -> None:
        self._epoch += 1
        self._spaces = None

    async def spaces(self) -> dict[str, str | None]:
        """``space_id → created_at`` (``None`` when the catalog has no usable value)."""

        if self._spaces is not None and self._clock() - self._at < TTL:
            return self._spaces
        if self._refresh is None or self._refresh.done() or self._refresh_epoch != self._epoch:
            self._refresh_epoch = self._epoch
            self._refresh = asyncio.ensure_future(self._load(self._epoch))
        return dict(await asyncio.shield(self._refresh))

    async def _load(self, epoch: int) -> dict[str, str | None]:
        started = self._clock()
        catalog = self._catalog()
        if catalog is None:
            raise RuntimeError("space_catalog_unavailable")
        spaces, after = {}, ""
        for _ in range(MAX_PAGES):
            page = await catalog.query(after=after, limit=PAGE)
            for row in page.rows:
                if not SPACE_ID_RE.fullmatch(row.space_id):
                    continue
                created = row.metadata.get("created_at") if row.freshness in ("fresh", "stale") else None
                spaces[row.space_id] = created if type(created) is str and created else None
            if not page.after:
                break
            after = page.after
        else:
            # A truncated inventory could hide spaces: never certify it.
            raise RuntimeError("space_inventory_bound")
        if epoch == self._epoch:
            self._spaces, self._at = spaces, started
        return spaces
