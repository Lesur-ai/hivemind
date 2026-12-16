"""Hourly bounded space gauges. Sampling never runs in a business request/lock."""
from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone

from . import records as rec
from ..memory_inventory import user_memory_file

INTERVAL_SECONDS = 3600
SPACE_TIMEOUT_SECONDS = 30
PAGE_ROWS = 1000
MAX_PENDING_RECORD_BYTES = 1024 * 1024
_NOTE_TIME = re.compile(r'^([0-9]{8}T[0-9]{6})_')
GAUGES = ('short_pending', 'short_bytes', 'oldest_pending_at', 'mid_files', 'mid_bytes',
          'archive_pending', 'archive_oldest_at', 'archive_blocked', 'archive_retrying')


def _oldest_note(rows):
    times = []
    for row in rows:
        match = _NOTE_TIME.match(row['Key'].rsplit('/', 1)[-1])
        if match is None:
            return None
        try:
            times.append(datetime.strptime(match[1], '%Y%m%dT%H%M%S').replace(tzinfo=timezone.utc))
        except ValueError:
            return None
    return rec.iso(min(times)) if times else None


def _files(rows, prefix, *, short=False, memory=False):
    if type(rows) is not list or len(rows) > 1000:
        raise ValueError("inventory_bound")
    out = []
    seen = set()
    for row in rows:
        key, size = row.get('Key'), row.get('Size')
        if type(key) is not str or not key.startswith(prefix) or key in seen:
            raise ValueError('inventory_invalid')
        seen.add(key)
        if key.endswith('.keep') or ((short or memory) and not user_memory_file(key, prefix)):
            continue
        if type(size) is not int or size < 0:
            raise ValueError('inventory_size_unavailable')
        out.append(row)
    return out


async def _pages(storage, prefix):
    """Listing pages of at most PAGE_ROWS rows in key order; never refuses for the total size (#3752)."""
    after = ''
    while True:
        rows = await asyncio.wait_for(
            storage.list_objects(prefix, max_keys=PAGE_ROWS, start_after=after) if after
            else storage.list_objects(prefix, max_keys=PAGE_ROWS), SPACE_TIMEOUT_SECONDS)
        if type(rows) is not list or len(rows) > PAGE_ROWS:
            raise ValueError("inventory_bound")
        keys = [row.get('Key') if isinstance(row, dict) else None for row in rows]
        if (any(type(key) is not str for key in keys) or any(a >= b for a, b in zip(keys, keys[1:]))
                or (keys and after and keys[0] <= after)):
            raise ValueError('inventory_invalid')  # overlapping, unordered or non-advancing pages
        yield rows
        if len(rows) < PAGE_ROWS:
            return
        after = keys[-1]


class SpaceSampler:
    def __init__(self, writer):
        self.writer = writer
        # Only the current set of spaces is retained, not historical incarnations.
        self.previous = {}

    async def gauges(self, space):
        storage = self.writer._storage
        gauges = {key: None for key in GAUGES}
        from ..core_catalog import get_core_catalog
        catalog = get_core_catalog()
        async def direct_core():
            result = {key: None for key in GAUGES[:5]}
            from ..memory_inventory import sample_tombstones
            consumed = (await asyncio.wait_for(sample_tombstones(storage, space), SPACE_TIMEOUT_SECONDS)
                        if catalog else set())
            for kind, prefix in [('short', f'{space}/live/'), ('mid', f'{space}/bank/')]:
                try:
                    files = size = 0
                    oldest, dated = None, True
                    async for page in _pages(storage, prefix):
                        rows = _files(page, prefix, memory=True)
                        if kind == 'short':
                            rows = [row for row in rows if row['Key'].rsplit('/', 1)[-1][:-3] not in consumed]
                            first = _oldest_note(rows) if rows else None
                            dated = dated and (first is not None or not rows)
                            oldest = min(filter(None, (oldest, first)), default=None)
                        files += len(rows)
                        size += sum(r['Size'] for r in rows)
                    if kind == 'short':
                        result.update(short_pending=files, short_bytes=size,
                                      oldest_pending_at=oldest if dated else None)
                    else:
                        result.update(mid_files=files, mid_bytes=size)
                    result[kind + '_available'] = True
                except asyncio.CancelledError:
                    raise
                except Exception:
                    result[kind + '_available'] = False
            return result
        try:
            if catalog is None:
                gauges.update(await direct_core())
            else:
                measured = await asyncio.wait_for(catalog.core_gauges(space), SPACE_TIMEOUT_SECONDS)
                if not measured['short_available'] or not measured['mid_available']:
                    # Hourly collection may make a bounded canonical observation
                    # while cold/stale; it never rebuilds or publishes a catalog.
                    measured = await asyncio.wait_for(
                        catalog.sample_current(space, direct_core), SPACE_TIMEOUT_SECONDS)
                gauges.update(measured or dict(short_available=False, mid_available=False))
        except asyncio.CancelledError:
            raise
        except Exception:
            gauges.update(short_available=False, mid_available=False)
        try:
            from ..mid_archive import pending_prefix, validate_record
            prefix = pending_prefix(space)
            blocked = retrying = pending = 0
            oldest = None
            async for page in _pages(storage, prefix):
                for row in _files(page, prefix):
                    if row['Size'] > MAX_PENDING_RECORD_BYTES:
                        raise ValueError('archive_record_bound')
                    record = validate_record(await asyncio.wait_for(
                        storage.get_json(row['Key']), SPACE_TIMEOUT_SECONDS), space, row['Key'])
                    created = rec.parse_time(record['created_at'])
                    oldest = created if oldest is None else min(oldest, created)
                    pending += 1
                    if record['error']:
                        blocked += 1
                    if record['failures'] > 0:
                        retrying += 1
            gauges.update(archive_available=True, archive_pending=pending, archive_blocked=blocked,
                          archive_retrying=retrying,
                          archive_oldest_at=rec.iso(oldest) if oldest is not None else None)
        except asyncio.CancelledError:
            raise
        except Exception:
            gauges['archive_available'] = False
        return gauges

    async def sample(self):
        writer, registry = self.writer, self.writer.registry
        inventory = getattr(writer, 'inventory', None)
        if inventory is None:
            raise ValueError('space_inventory_unavailable')
        # The shared catalog inventory (OP5): Analytics owns no root scan.
        spaces = await asyncio.wait_for(inventory.spaces(), SPACE_TIMEOUT_SECONDS)
        current = set()
        for space in sorted(spaces):
            if not rec.SPACE_ID_RE.fullmatch(space):
                continue
            current.add(space)
            epoch = registry.lifecycle_epoch(space)
            try:
                gen = await asyncio.wait_for(registry.for_write(space), SPACE_TIMEOUT_SECONDS)
            except asyncio.CancelledError:
                raise
            except Exception:
                continue
            if gen is None:
                continue
            try:
                # Bound individual reads; a healthy archive backlog may take longer in total.
                gauges = await self.gauges(space)
            except asyncio.CancelledError:
                raise
            except Exception:
                gauges = {key: None for key in GAUGES}
                gauges.update(short_available=False, mid_available=False, archive_available=False)
            if registry.lifecycle_epoch(space) != epoch:
                continue  # a deleted/restored incarnation cannot inherit this sample
            at = writer._now()
            prior = self.previous.get(space)
            if prior is None or prior[0] != gen or prior[1] != gauges or at - prior[2] >= timedelta(days=1):
                if writer.emit(rec.snapshot, as_of=at, space=space, gauges=gauges):
                    self.previous[space] = (gen, gauges, at)
        self.previous = {k: v for k, v in self.previous.items() if k in current}
