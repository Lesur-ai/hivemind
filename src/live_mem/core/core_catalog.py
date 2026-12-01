"""Core-owned derived space catalog. Queries perform operational DB I/O only.

One bounded background flight repairs missed notifications from canonical
evidence; business outcomes are never retried or rolled back by publication.
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import wraps
from hashlib import sha256
from inspect import signature
import json
import logging
import re
import time
from uuid import uuid4

from hivemind_authority.jobs import JobRepository
from hivemind_storage.operational import (
    CatalogRecord, ProjectionCheckpoint, ProjectionRow,
)

from .memory_inventory import user_memory_file

logger = logging.getLogger('live_mem.catalog')
_catalog = None
SPACE_ID = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')
METADATA = ('space_id', 'display_name', 'description', 'owner', 'owner_user_id', 'created_at',
            'last_consolidation', 'consolidation_count', 'total_notes_processed',
            'version', 'ontology_setup', 'catalog_incarnation', 'catalog_restore_origin', 'creator')
MAX_PAGES = 1000
SCAN_SECONDS = 30
REPAIR_INTERVAL_SECONDS = 300
BUSY_RETRY_SECONDS = 1


def get_core_catalog():
    return _catalog


def notify_space_lifecycle(space_id):
    """Wake catalog reconciliation for a lifecycle change proven by its writer."""
    catalog = get_core_catalog()
    if catalog is not None:
        catalog.invalidate(space_id, lifecycle=True)


def catalog_mutation(*, parameter='space_id', attribute=None, backup=False, key=False, lifecycle=False):
    """Invalidate around business boundaries, including interrupted outcomes.

    No inventory, storage write, publication wait or business retry on this path.
    An active scope can never be reverified by a concurrent background scan.
    Without a catalog in this process (the durable worker) this does nothing:
    Core follows those jobs from the store, see `CoreCatalog.observe_jobs`.
    """
    def decorate(function):
        bound_signature = signature(function)
        @wraps(function)
        async def run(*args, **kwargs):
            catalog = _catalog
            values = bound_signature.bind_partial(*args, **kwargs).arguments
            space = (getattr(args[0], attribute) if attribute else values.get(parameter))
            if key:
                space = getattr(space, 'key', space)
                space = space.split('/', 1)[0] if isinstance(space, str) else None
            if backup and isinstance(space, str):
                space = space.split('/', 1)[0]
            enabled = catalog is not None and type(space) is str and SPACE_ID.fullmatch(space)
            if enabled:
                catalog.invalidate(space, lifecycle=lifecycle)
                if lifecycle:
                    catalog.lifecycle_active[space] = catalog.lifecycle_active.get(space, 0) + 1
                catalog.active[space] = catalog.active.get(space, 0) + 1
            try:
                return await function(*args, **kwargs)
            finally:
                if enabled:
                    catalog.active[space] -= 1
                    if not catalog.active[space]:
                        catalog.active.pop(space)
                    if lifecycle:
                        catalog.lifecycle_active[space] -= 1
                        if not catalog.lifecycle_active[space]:
                            catalog.lifecycle_active.pop(space)
                    catalog.invalidate(space, lifecycle=lifecycle)
        return run
    return decorate


@dataclass(frozen=True)
class CatalogSpace:
    space_id: str
    incarnation: str | None
    revision: str | None
    metadata: dict
    short_count: int | None
    short_bytes: int | None
    mid_count: int | None
    mid_bytes: int | None
    freshness: str
    observed_at: str | None


@dataclass(frozen=True)
class CatalogPage:
    rows: tuple[CatalogSpace, ...]
    complete: bool
    after: str
    observed_at: str | None
    coverage_complete: bool | None = None
    lifecycle_gaps: tuple[str, ...] = ()


class CoreCatalog:
    def __init__(self, runtime, storage, *, page_size=100):
        if type(page_size) is not int or not 1 <= page_size <= 100:
            raise ValueError('catalog_page_size')
        self.runtime, self.storage, self.page_size = runtime, storage, page_size
        self.active = {}
        self.epochs = {}
        self.verified = {}
        self.dirty = {}  # coalesced FIFO, so a hot leading ID cannot starve others
        self.deferred = {}  # insertion order is monotonic retry-deadline order
        self.complete = False
        self._flight = asyncio.Lock()
        self._task = None
        self._wake = asyncio.Event()
        self._checkpoint = None
        self._loaded = False
        self._phase, self._position = 'root', ''
        self._seen = set()
        self._healthy = True
        self._gaps = set()
        self._token = runtime.reconciliation_token
        self._prefer_dirty = True
        self._coverage_at = None
        self._full_pass = True
        # OP3: producers whose observations OP1 retires with a record revision.
        self.listeners = []
        self.metadata_epochs = {}
        self.lifecycle_epochs = {}
        self.lifecycle_active = {}
        self.lifecycle_dirty = set()
        self.job_marks = {}  # the durable job state each reconciliation observed

    def _published(self, space):
        """Tell producers a record was replaced. Sync, I/O-free, never raises."""
        self.metadata_epochs[space] = self.metadata_epochs.get(space, 0) + 1
        for listener in tuple(self.listeners):
            try:
                listener(space)
            except Exception:
                logger.warning('catalog: observation producer notice failed')

    def invalidate(self, space, *, lifecycle=False):
        if lifecycle:
            self.lifecycle_epochs[space] = self.lifecycle_epochs.get(space, 0) + 1
            self.lifecycle_dirty.add(space)
        self.epochs[space] = self.epochs.get(space, 0) + 1
        self.verified.pop(space, None)
        self._gaps.add(space)
        self.dirty.setdefault(space, None)
        self.deferred.pop(space, None)
        self._wake.set()

    def observe_jobs(self, space, mark):
        """Core's notice of a job run by the worker, whose scopes cannot reach it.

        Sync and I/O-free. One signal per change: the mark is consumed, so a failing
        reconciliation falls back on the repair pass instead of retrying each sweep.
        A space without a mark has not been observed yet and needs no signal.
        """
        if self.job_marks.get(space, mark) != mark:
            del self.job_marks[space]
            self.invalidate(space)

    async def _worker_jobs(self, space):
        """The `active` scopes and locks are per process; durable jobs run elsewhere."""
        from ..config import get_settings
        from .auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        if (runtime is None or getattr(runtime, 'authority', None) is None
                or get_settings().hivemind_auth == 'off'):
            return None
        return await asyncio.to_thread(JobRepository(runtime.authority).space_activity, space, runtime.clock())

    def _defer(self, space):
        if space not in self.dirty:
            self.deferred.setdefault(space, time.monotonic() + BUSY_RETRY_SECONDS)
        self._wake.set()

    async def _db(self, method, *args, **kwargs):
        return await self.runtime.begin(method, *args, **kwargs).wait()

    async def _save(self, name, payload, *, position='state'):
        prior = await self._db('checkpoint', name)
        revision = uuid4().hex
        checkpoint = ProjectionCheckpoint(name, prior.generation if prior else uuid4().hex,
                                          revision, position)
        await self._db('apply_projection', checkpoint,
            (ProjectionRow('state', revision, json.dumps(payload, sort_keys=True,
                ensure_ascii=False).encode()),), expected=prior)
        return checkpoint

    async def _state(self, space):
        rows = await self._db('projection_rows', 'core.catalog.' + space, limit=1)
        return json.loads(rows[0].payload) if rows else None

    def _current(self, record, state):
        at = state.get('at') if state else None
        try:
            token = self.runtime.reconciliation_token
        except RuntimeError:
            return False
        return (self._healthy and self.runtime.status.state != 'degraded'
            and token == self._token and state is not None
            and self.verified.get(record.space_id) == record.revision
            and state.get('revision') == record.revision
            and state.get('incarnation') == record.incarnation and at is not None)

    async def core_gauges(self, space):
        """Analytics samples the same incarnation-bound observation, without LIST."""
        record = await self._db('catalog', space)
        state = await self._state(space) if record else None
        valid = record is not None and self._current(record, state)
        values = state if valid else {}
        return dict(short_available=valid, mid_available=valid,
            short_pending=values.get('short_count'), short_bytes=values.get('short_bytes'),
            mid_files=values.get('mid_count'), mid_bytes=values.get('mid_bytes'),
            oldest_pending_at=values.get('oldest_pending_at'))

    async def query(self, *, after='', limit=100):
        """Internal OP6 input. Caller must separately check current IAM/visibility.

        No canonical reads, root listing, lazy bootstrap or task launch here.
        Old-process/invalidated rows retain explicitly stale values and their
        source time. Totals/facets are not inferred from this page.
        """
        records = await self._db('catalog_page', after=after, limit=limit)
        rows = []
        for record in records:
            state = await self._state(record.space_id)
            at = state.get('at') if state else None
            valid = self._current(record, state)
            retained = (state is not None and state.get('revision') == record.revision
                and state.get('incarnation') == record.incarnation and at is not None)
            values = state if valid or retained else {}
            metadata = dict(values.get('metadata', {}))
            if metadata.get('catalog_restore_origin') is not None:
                from .models import backup_origin_view
                metadata['catalog_restore_origin'] = backup_origin_view(metadata['catalog_restore_origin'])
            rows.append(CatalogSpace(record.space_id, record.incarnation if valid or retained else None,
                record.revision if valid or retained else None, metadata,
                values.get('short_count'), values.get('short_bytes'), values.get('mid_count'),
                values.get('mid_bytes'), 'fresh' if valid else 'stale' if retained else 'unknown', at))
        try:
            generation_valid = self.runtime.reconciliation_token == self._token
        except RuntimeError:
            generation_valid = False
        return CatalogPage(tuple(rows), self.complete and self._healthy and not self._gaps
            and self.runtime.status.state != 'degraded'
            and generation_valid and all(row.freshness == 'fresh' for row in rows),
            records[-1].space_id if len(records) == limit else '',
            self._coverage_at.isoformat() if self._coverage_at else None,
            self.complete and self._healthy and self.runtime.status.state != 'degraded' and generation_valid,
            tuple(sorted(self.lifecycle_dirty)))

    async def _inventory(self, space):
        """Bounded exhaustive canonical observation, never a partial zero."""
        cursor, digest = '', ''
        counts = dict(short_count=0, short_bytes=0, mid_count=0, mid_bytes=0)
        staging = False
        tombstones = set()
        oldest, oldest_known = None, True
        for _ in range(MAX_PAGES):
            rows, more = await self.storage.list_exact_page(space + '/',
                start_after=cursor, max_keys=1000)
            if more and not rows:
                raise ValueError('catalog_inventory')
            for item in rows:
                if (not item.key.startswith(space + '/') or item.key <= cursor
                        or type(item.size) is not int or item.size < 0):
                    raise ValueError('catalog_inventory')
                cursor = item.key
                if item.key == space + '/_catalog_transition.json':
                    raise ValueError('catalog_interrupted_lifecycle')
                staging |= item.key.startswith(space + '/_hivemind/staging/')
                if item.key.startswith(space + '/_hivemind/tombstones/'):
                    from .hivemind.models import Tombstone
                    tombstone = Tombstone(**await self.storage.get_json(item.key))
                    if item.key != f'{space}/_hivemind/tombstones/{tombstone.note_id}.json':
                        raise ValueError('catalog_tombstone')
                    tombstones.add(tombstone.note_id)
                # Includes canonical critical state in source evidence, but no
                # raw content, secret, opaque object or staging in gauges.
                digest = sha256(json.dumps([digest, item.key, item.size,
                    item.etag, item.modified], separators=(',', ':')).encode()).hexdigest()
                for kind, directory in [('short', 'live'), ('mid', 'bank')]:
                    if user_memory_file(item.key, f'{space}/{directory}/'):
                        if kind == 'short' and item.key.rsplit('/', 1)[-1][:-3] in tombstones:
                            continue
                        counts[kind + '_count'] += 1
                        counts[kind + '_bytes'] += item.size
                        if kind == 'short':
                            try:
                                stamp = datetime.strptime(item.key.rsplit('/', 1)[-1].split('_', 1)[0],
                                    '%Y%m%dT%H%M%S').replace(tzinfo=timezone.utc)
                                oldest = min(oldest, stamp) if oldest else stamp
                            except ValueError:
                                oldest_known = False
            if not more:
                if staging:
                    raise ValueError('catalog_unsettled_mesh')
                counts['oldest_pending_at'] = oldest.isoformat() if oldest and oldest_known else None
                return digest, counts
        raise ValueError('catalog_inventory_bound')

    async def _confirm_space(self, space):
        from .space import SpaceService, _hive_status_label_failclosed
        state, _ = await SpaceService.inspect_committed_state(self.storage, space)
        label = await _hive_status_label_failclosed(self.storage, space)
        if state != 'committed' or label in ('unsafe', 'resync_required', 'not_a_space'):
            raise ValueError('catalog_unverified')
        if label.startswith('hivemind_'):
            # Reuse protocol readers solely as canonical evidence.
            # Parsing all critical records fails closed; this projection
            # never repairs a pointer, authorizes or replays a commit.
            from .hivemind.state import HivemindStateStore
            protocol = HivemindStateStore(storage=self.storage, space_id=space)
            await protocol.get_term()
            await protocol.get_token()
            pointer = await protocol.get_bank_version_pointer()
            version = pointer.bank_version if pointer else -1
            if version >= 0:
                commit = await protocol.get_commit(version)
                if commit is None or commit.commit_id != pointer.commit_id:
                    raise ValueError('catalog_unverified_commit')
            if await protocol.get_commit(version + 1) is not None:
                raise ValueError('catalog_unfinished_commit')

    async def sample_current(self, space, collect):
        """Bounded sampler observation, without projection rebuild or locks."""
        from .locks import get_lock_manager
        locks = get_lock_manager()
        epoch = self.epochs.get(space, 0)
        if (self.active.get(space) or locks.space_lifecycle(space).locked()
                or locks.consolidation(space).locked()):
            return None
        jobs = await self._worker_jobs(space)
        if jobs is not None and jobs.leased:
            return None
        before = await self.storage.read_exact_observation(f'{space}/_meta.json', max_bytes=65536)
        if before is None:
            return None
        await self._confirm_space(space)
        if (await self.storage.exists(f'{space}/_catalog_transition.json')
                or await self.storage.list_objects(f'{space}/_hivemind/staging/', max_pages=1)):
            return None
        result = await collect()
        await self._confirm_space(space)
        after = await self.storage.read_exact_observation(f'{space}/_meta.json', max_bytes=65536)
        settled = await self._worker_jobs(space)
        if (after != before or settled != jobs or self.epochs.get(space, 0) != epoch or self.active.get(space)
                or locks.space_lifecycle(space).locked() or locks.consolidation(space).locked()):
            return None
        return result

    async def reconcile_space(self, space):
        async with self._flight:
            await self._reconcile_space(space)

    async def _reconcile_space(self, space):
        """Worker-only canonical reconciliation. Failures retain unknown rows."""
        from .locks import get_lock_manager
        locks = get_lock_manager()
        if (self.active.get(space) or locks.space_lifecycle(space).locked()
                or locks.consolidation(space).locked()):
            self.verified.pop(space, None)
            self._gaps.add(space)
            self._defer(space)
            return
        epoch = self.epochs.get(space, 0)
        self.verified.pop(space, None)
        self._gaps.add(space)
        try:
            at = datetime.now(timezone.utc)  # observation start, not publication time
            old = await self._db('catalog', space)
            observed = await self.storage.read_exact_observation(f'{space}/_meta.json', max_bytes=65536)
            if observed is None:
                if (self.epochs.get(space, 0) != epoch or self.active.get(space)
                        or locks.space_lifecycle(space).locked()):
                    self._defer(space)
                    return
                if old is not None:
                    await self._db('remove_catalog', space, expected=old)
                    self._published(space)
                    await self._save('core.catalog.' + space, {'absent': True})
                elif space in self.lifecycle_dirty:
                    # Retire a provisional query row after canonical absence.
                    self._published(space)
                if not self.active.get(space) and self.epochs.get(space, 0) == epoch:
                    self._gaps.discard(space)
                    self.lifecycle_dirty.discard(space)
                    self.epochs.pop(space, None)
                    self.deferred.pop(space, None)
                    self.job_marks.pop(space, None)
                return
            # Keep unverifiable objects visible as a coverage gap, never
            # silently drop them or materialize their gauges as zero.
            if old is None:
                old = CatalogRecord(space, 'unverified', uuid4().hex, '', '')
                await self._db('put_catalog', old, expected=None)
            meta = json.loads(observed.content)
            from .models import SpaceMeta
            parsed = SpaceMeta(**meta)
            if parsed.space_id != space:
                raise ValueError('catalog_metadata')
            jobs = await self._worker_jobs(space)
            if jobs is not None and jobs.leased:
                # No deferred retry: the end of this job moves the mark, and a
                # lost notice is left to the repair pass like any other.
                self.job_marks[space] = jobs.mark
                return
            await self._confirm_space(space)
            first = await self._inventory(space)
            second = await self._inventory(space)
            final = await self.storage.read_exact_observation(f'{space}/_meta.json', max_bytes=65536)
            settled = await self._worker_jobs(space)
            if (first != second or final != observed or settled != jobs or self.epochs.get(space, 0) != epoch
                    or self.active.get(space) or locks.consolidation(space).locked()
                    or locks.space_lifecycle(space).locked()):
                self._defer(space)
                return
            identity = meta.get('catalog_incarnation')
            if not identity:
                if not parsed.created_at:
                    raise ValueError('catalog_legacy_identity')
                identity = 'legacy:' + sha256(parsed.created_at.encode()).hexdigest()
            if type(identity) is not str or not 1 <= len(identity.encode()) <= 1024:
                raise ValueError('catalog_identity')
            # Metadata and each producer have separate source revisions:
            # a new SHORT observation must not retire an OP3 binding.
            metadata = {key: meta[key] for key in METADATA if key in meta}
            if parsed.catalog_restore_origin is not None:
                from .models import backup_origin_view
                metadata['catalog_restore_origin'] = backup_origin_view(parsed.catalog_restore_origin)
            revision = sha256(json.dumps(metadata, sort_keys=True,
                separators=(',', ':'), ensure_ascii=False).encode()).hexdigest()
            record = CatalogRecord(space, identity, revision, space, parsed.owner)
            await self._db('put_catalog', record, expected=old)
            if old != record:
                self._published(space)  # OP1 retired this space's other-source rows
            payload = dict(revision=revision, incarnation=identity, at=at.isoformat(),
                source_revision=first[0],
                metadata=metadata, **first[1])
            await self._save('core.catalog.' + space, payload)
            if jobs is not None:
                self.job_marks[space] = jobs.mark
            if self.epochs.get(space, 0) == epoch and not self.active.get(space):
                self.verified[space] = revision
                self._gaps.discard(space)
                self.lifecycle_dirty.discard(space)
                self.deferred.pop(space, None)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning('catalog: canonical reconciliation unverified')

    async def _progress(self):
        self._checkpoint = await self._save('core.catalog.scan',
            dict(version=1, phase=self._phase, position=self._position),
            position=self._phase + ':' + sha256(self._position.encode()).hexdigest())

    async def _load_progress(self):
        checkpoint = await self._db('checkpoint', 'core.catalog.scan')
        if checkpoint is not None and not checkpoint.reset:
            rows = await self._db('projection_rows', 'core.catalog.scan', limit=1)
            try:
                progress = json.loads(rows[0].payload) if rows else None
                if (type(progress) is not dict or progress.get('version') != 1
                        or progress.get('phase') not in ('root', 'retained')
                        or type(progress.get('position')) is not str
                        or len(progress['position'].encode()) > 1024
                        or rows[0].source_revision != checkpoint.revision):
                    raise ValueError('catalog_scan_checkpoint')
            except (ValueError, TypeError, UnicodeError):
                # Only rebuildable, semantically invalid producer progress is
                # reset. OP1 schema/digest/DB failures still propagate closed.
                await self._db('reset_projection', 'core.catalog.scan', expected=checkpoint)
                self._token = self.runtime.reconciliation_token
                self.verified.clear()
                self.complete = False
                self._seen.clear()
                self._phase, self._position = 'root', ''
                logger.warning('catalog: invalid derived scan progress reset')
            else:
                self._phase, self._position = progress['phase'], progress['position']
        # A resumed tail cannot certify earlier root ranges that this process
        # has never visited (a missed creation may precede its saved cursor).
        self._full_pass = self._phase == 'root' and self._position == ''
        self._loaded = True

    async def reconcile_step(self, *, repair=True):
        """One root page/space or one retained-record check, single flight.

        Progress persists after each completed unit. Restart conservatively
        repeats its current unit; no business operation is replayed.
        """
        async with self._flight:
            token = self.runtime.reconciliation_token
            if token != self._token:
                self._token = token
                self.verified.clear()
                self.complete = False
                self._seen.clear()
                self._loaded = False
            if not self._loaded:
                await self._load_progress()
            if self.deferred:
                space, due = next(iter(self.deferred.items()))
                if due <= time.monotonic():
                    self.deferred.pop(space)
                    self.dirty.setdefault(space, None)
            if self.dirty and (self._prefer_dirty or not repair):
                self._prefer_dirty = False
                space = next(iter(self.dirty))
                self.dirty.pop(space)
                await self._bounded_space(space)
                return False
            self._prefer_dirty = True
            if not repair:
                return False
            if self._phase == 'root':
                rows, more = await self.storage.list_exact_page('', start_after=self._position,
                    max_keys=self.page_size)
                for row in rows:
                    candidate = row.key.split('/', 1)[0]
                    if '/' in row.key:
                        if SPACE_ID.fullmatch(candidate):
                            await self._bounded_space(candidate)
                            self._seen.add(candidate)
                        # Exact UTF-8 range of a top-level prefix ends before
                        # id+'0'; includes id+'0/' on the next root page.
                        self._position = candidate + '0'
                        await self._progress()
                        return False
                if more:
                    self._position = rows[-1].key
                else:
                    self._phase, self._position = 'retained', ''
            else:
                records = await self._db('catalog_page', after=self._position, limit=1)
                if records:
                    record = records[0]
                    # Also revisit skipped earlier-root rows after restart, and
                    # records omitted by a missed delete notification.
                    if record.space_id not in self._seen:
                        await self._bounded_space(record.space_id)
                    self._position = record.space_id
                else:
                    self._phase, self._position = 'root', ''
                    self._seen.clear()
                    if not self._full_pass:
                        self._full_pass = True
                        await self._progress()
                        return False
                    self.complete = True
                    self._coverage_at = datetime.now(timezone.utc)
                    await self._progress()
                    if not self._gaps:
                        self.runtime.mark_reconciled(token=self._token)
                    return True
            await self._progress()
            return False

    async def _bounded_space(self, space):
        try:
            await asyncio.wait_for(self._reconcile_space(space), SCAN_SECONDS)
        except TimeoutError:
            self.verified.pop(space, None)
            self._gaps.add(space)
            logger.warning('catalog: space reconciliation budget exhausted')

    async def start(self):
        global _catalog
        while await self._db('retire_source_observations', ('core.short', 'core.mid')):
            await asyncio.sleep(0)  # committed removals are resumable retirement progress
        _catalog = self
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name='core-catalog')

    async def _run(self):
        repairing, pass_started, next_repair = True, time.monotonic(), 0.0
        while True:
            # Consume before work, never after an await that can invalidate.
            self._wake.clear()
            try:
                now = time.monotonic()
                retry_at = next(iter(self.deferred.values()), float('inf'))
                if not repairing and now >= next_repair:
                    repairing, pass_started = True, now
                if repairing or self.dirty or retry_at <= now:
                    complete = await self.reconcile_step(repair=repairing)
                    self._healthy = True
                    if complete:
                        repairing = False
                        duration = time.monotonic() - pass_started
                        cadence = max(REPAIR_INTERVAL_SECONDS, duration * 4,
                                      len(self.verified) * .5)
                        next_repair = time.monotonic() + cadence
                    await asyncio.sleep(0)
                    continue
                if self.dirty or self._wake.is_set():
                    continue
                try:
                    await asyncio.wait_for(self._wake.wait(), max(.01, min(next_repair, retry_at) - now))
                except TimeoutError:
                    pass
            except asyncio.CancelledError:
                raise
            except Exception:
                self._healthy = False
                self.complete = False
                logger.warning('catalog: reconciliation coverage unavailable')
                await asyncio.sleep(1)

    async def close(self):
        global _catalog
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        if _catalog is self:
            _catalog = None
