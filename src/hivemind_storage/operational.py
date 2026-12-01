"""Instance-local read models and durable export obligations (OP1).

No canonical business write, policy decision, remote I/O or automatic retry lives
here. Every cursor/result is materialized and bounded before releasing SQLite.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from functools import wraps
from hashlib import sha256
import json
import sqlite3
from uuid import uuid4

from .sqlite import SQLiteDatabase, StoreError, ConditionFailed, IDENTITY_SQL

APPLICATION_ID = 0x484D5031
SCHEMA_VERSION = 2
MAX_PAYLOAD = 65536
MAX_BATCH = 100
# Schema text is part of the compatibility contract, including constraints.
CATALOG_SQL = '''CREATE TABLE catalog (space_id TEXT PRIMARY KEY, incarnation TEXT NOT NULL,
 revision TEXT NOT NULL, name TEXT NOT NULL, owner TEXT NOT NULL) STRICT'''
PENDING_SQL = '''CREATE TABLE pending (event_id TEXT PRIMARY KEY, space_id TEXT NOT NULL,
 incarnation TEXT NOT NULL, source TEXT NOT NULL, source_revision TEXT NOT NULL,
 occurred_at TEXT NOT NULL, payload BLOB NOT NULL, digest TEXT NOT NULL,
 export_revision TEXT) STRICT'''
PENDING_INDEX_SQL = 'CREATE INDEX pending_export ON pending(export_revision, event_id)'
BINDINGS_SQL = '''CREATE TABLE source_bindings (space_id TEXT NOT NULL, source TEXT NOT NULL,
 epoch TEXT NOT NULL, PRIMARY KEY(space_id, source)) STRICT, WITHOUT ROWID'''
OBSERVATIONS_SQL = '''CREATE TABLE observations (space_id TEXT NOT NULL, incarnation TEXT NOT NULL,
 catalog_revision TEXT NOT NULL, source TEXT NOT NULL, source_epoch TEXT NOT NULL,
 metric TEXT NOT NULL, source_revision TEXT NOT NULL, sequence INTEGER NOT NULL CHECK(sequence>=0),
 observed_at TEXT NOT NULL, value INTEGER CHECK(value>=0), freshness TEXT NOT NULL,
 process_epoch TEXT NOT NULL, volatile INTEGER NOT NULL CHECK(volatile IN (0,1)),
 PRIMARY KEY(space_id, source, metric)) STRICT, WITHOUT ROWID'''
CHECKPOINT_SQL = '''CREATE TABLE checkpoints (name TEXT PRIMARY KEY, generation TEXT NOT NULL,
 revision TEXT NOT NULL, position TEXT NOT NULL, reset INTEGER NOT NULL CHECK(reset IN (0,1)),
 batch_digest TEXT NOT NULL) STRICT'''
PROJECTION_SQL = '''CREATE TABLE projections (name TEXT NOT NULL, key TEXT NOT NULL,
 source_revision TEXT NOT NULL, payload BLOB NOT NULL, digest TEXT NOT NULL,
 PRIMARY KEY(name, key)) STRICT, WITHOUT ROWID'''
V1 = {'identity': IDENTITY_SQL, 'catalog': CATALOG_SQL, 'pending': PENDING_SQL,
      'pending_export': PENDING_INDEX_SQL}
V2 = dict(V1, source_bindings=BINDINGS_SQL, observations=OBSERVATIONS_SQL,
          checkpoints=CHECKPOINT_SQL, projections=PROJECTION_SQL)


class PersistenceState(StrEnum):
    READY = 'ready'
    RECONCILING = 'reconciling'
    DEGRADED = 'degraded'


class Freshness(StrEnum):
    FRESH = 'fresh'
    STALE = 'stale'
    UNKNOWN = 'unknown'
    UNAVAILABLE = 'unavailable'


class CommitUnknown(StoreError):
    """COMMIT was entered; reconcile identity/readback before any replay."""


@dataclass(frozen=True, slots=True)
class StoreStatus:
    state: PersistenceState
    code: str
    instance_id: str
    process_epoch: str


@dataclass(frozen=True, slots=True, repr=False)
class CatalogRecord:
    space_id: str
    incarnation: str
    revision: str
    name: str
    owner: str


@dataclass(frozen=True, slots=True, repr=False)
class SourceBinding:
    space_id: str
    incarnation: str
    catalog_revision: str
    source: str
    epoch: str


@dataclass(frozen=True, slots=True, repr=False)
class Observation:
    binding: SourceBinding
    metric: str
    source_revision: str
    sequence: int
    observed_at: datetime
    value: int | None
    freshness: Freshness
    volatile: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class PendingEvent:
    event_id: str
    space_id: str
    incarnation: str
    source: str
    source_revision: str
    occurred_at: datetime
    payload: bytes


@dataclass(frozen=True, slots=True, repr=False)
class ExportedEvent:
    event: PendingEvent
    export_revision: str


@dataclass(frozen=True, slots=True)
class PendingStats:
    """Unexported spool size; acknowledged rows awaiting their prune."""
    rows: int
    bytes: int
    oldest: datetime | None
    exported_rows: int


@dataclass(frozen=True, slots=True)
class CaptureInfo:
    """OP7 validated image: identity, schema, bytes and spool counts."""
    instance_id: str
    schema_version: int
    size: int
    sha256: str
    pending_rows: int
    exported_rows: int


@dataclass(frozen=True, slots=True, repr=False)
class ProjectionCheckpoint:
    name: str
    generation: str
    revision: str
    position: str
    reset: bool = False


@dataclass(frozen=True, slots=True, repr=False)
class ProjectionRow:
    key: str
    source_revision: str
    payload: bytes


def _text(value, *, empty=False):
    try:
        if type(value) is not str or (not value and not empty) or len(value.encode('utf8')) > 1024:
            raise ValueError
    except (ValueError, UnicodeError):
        raise StoreError('operational_input') from None
    return value


def _stamp(value):
    if type(value) is not datetime or value.tzinfo != timezone.utc:
        raise StoreError('operational_input')
    return value.isoformat()


def _payload(value):
    if type(value) is not bytes or len(value) > MAX_PAYLOAD:
        raise StoreError('operational_limit')
    return value


def _limit(value):
    if type(value) is not int or not 1 <= value <= MAX_BATCH:
        raise StoreError('operational_limit')
    return value


def _event_values(value):
    if type(value) is not PendingEvent:
        raise StoreError('operational_input')
    return (*(_text(v) for v in (value.event_id, value.space_id, value.incarnation,
             value.source, value.source_revision)), _stamp(value.occurred_at),
            _payload(value.payload), sha256(value.payload).hexdigest())


def _catalog_values(value):
    if type(value) is not CatalogRecord:
        raise StoreError('operational_input')
    return (_text(value.space_id), _text(value.incarnation), _text(value.revision),
            _text(value.name, empty=True), _text(value.owner, empty=True))


def _binding_values(value):
    if type(value) is not SourceBinding:
        raise StoreError('operational_input')
    return tuple(_text(v) for v in (value.space_id, value.incarnation,
        value.catalog_revision, value.source, value.epoch))


def _checkpoint_values(value):
    if type(value) is not ProjectionCheckpoint:
        raise StoreError('operational_input')
    if type(value.reset) is not bool:
        raise StoreError('operational_input')
    return (*(_text(v) for v in (value.name, value.generation, value.revision, value.position)), int(value.reset))


def _retained(function):
    # Caller validation and retained-data validation have different health effects.
    @wraps(function)
    def decode(*args, **kwargs):
        try:
            return function(*args, **kwargs)
        except (ValueError, TypeError, OverflowError, StoreError):
            raise StoreError('store_corrupt') from None
    return decode


@_retained
def _catalog_row(row):
    value = CatalogRecord(*row)
    _catalog_values(value)
    return value


@_retained
def _source_epoch(row):
    return _text(row[0]) if row is not None else None


@_retained
def _checkpoint_row(row):
    if row is None:
        return None
    value = ProjectionCheckpoint(*row[:4], bool(row[4]))
    _checkpoint_values(value)
    if row[4] not in (0, 1) or len(row[5]) != 64 or any(v not in '0123456789abcdef' for v in row[5]):
        raise ValueError
    return value


@_retained
def _stats(rows, size, oldest, exported):
    if type(rows) is not int or type(size) is not int or type(exported) is not int or min(rows, size, exported) < 0:
        raise ValueError
    if oldest is not None:
        oldest = datetime.fromisoformat(oldest)
        _stamp(oldest)
    return PendingStats(rows, size, oldest, exported)


@_retained
def _projection_row(row):
    _text(row[0]); _text(row[1]); _payload(row[2])
    if sha256(row[2]).hexdigest() != row[3]:
        raise ValueError
    return ProjectionRow(*row[:3])


class OperationalStore(SQLiteDatabase):
    """Synchronous internal API; Core's owner supplies bounded owned async I/O."""

    def __init__(self, *args, **kwargs):
        self.process_epoch = str(uuid4())
        self._failure = ''
        super().__init__(*args, reuse_connection=True, **kwargs)

    @property
    def status(self) -> StoreStatus:
        failure = self._failure or ('store_closed' if self._closed else '')
        return StoreStatus(PersistenceState.DEGRADED if failure else PersistenceState.READY,
                           failure or 'validated', self.deployment_id, self.process_epoch)

    def _initialize(self, c):
        for sql in V1.values():
            c.execute(sql)
        c.execute('INSERT INTO identity VALUES (1, ?)', (self.deployment_id,))
        c.execute(f'PRAGMA application_id={APPLICATION_ID}')
        c.execute('PRAGMA user_version=1')
        self._migrate(c)

    def _migrate(self, c):
        for name, sql in V2.items():
            if name not in V1:
                c.execute(sql)
        c.execute(f'PRAGMA user_version={SCHEMA_VERSION}')

    def _verify(self, c):
        version = c.execute('PRAGMA user_version').fetchone()[0]
        if c.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID or version not in (1, 2):
            raise StoreError('store_schema')
        schema = dict(c.execute("SELECT name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"))
        if schema != (V1 if version == 1 else V2):
            raise StoreError('store_schema')
        if c.execute('SELECT singleton,deployment FROM identity').fetchall() != [(1, self.deployment_id)]:
            raise StoreError('store_deployment')
        if c.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise StoreError('store_corrupt')
        if version == 1:
            # Revalidate under the write lock: another process may have migrated.
            c.execute('BEGIN IMMEDIATE')
            if c.execute('PRAGMA user_version').fetchone()[0] == 1:
                self._migrate(c)
            c.commit()
            self._verify(c)
        # Validate non-rebuildable payloads before persistence can be called ready.
        try:
            for row in c.execute('SELECT event_id,space_id,incarnation,source,source_revision,occurred_at,payload,digest,export_revision FROM pending'):
                self._event(row[:8])
                if row[8] is not None:
                    _text(row[8])
            for row in c.execute('SELECT * FROM catalog'):
                _catalog_values(CatalogRecord(*row))
            for row in c.execute('SELECT space_id,source,epoch FROM source_bindings'):
                for v in row:
                    _text(v)
                if self._catalog(c, row[0]) is None:
                    raise ValueError
            if c.execute('SELECT 1 FROM observations GROUP BY space_id HAVING count(*)>? LIMIT 1', (MAX_BATCH,)).fetchone():
                raise ValueError
            for row in c.execute('SELECT * FROM observations'):
                self._observation(row)
                binding = SourceBinding(*row[:5])
                self._require_binding(c, binding)
                if c.execute('SELECT epoch FROM source_bindings WHERE space_id=? AND source=?', (row[0], row[3])).fetchone() != (row[4],):
                    raise ValueError
            for row in c.execute('SELECT name,generation,revision,position,reset,batch_digest FROM checkpoints'):
                _checkpoint_values(ProjectionCheckpoint(*row[:4], bool(row[4])))
                if len(row[5]) != 64 or any(v not in '0123456789abcdef' for v in row[5]):
                    raise ValueError
            for row in c.execute('SELECT name,key,source_revision,payload,digest FROM projections'):
                for v in row[:3]:
                    _text(v)
                _payload(row[3])
                if sha256(row[3]).hexdigest() != row[4]:
                    raise ValueError
        except (ValueError, TypeError, StoreError):
            raise StoreError('store_corrupt') from None

    @contextmanager
    def _connection(self, **kwargs):
        # Publish the mapped failure before another connection user can commit.
        with self._connection_lock:
            try:
                with super()._connection(**kwargs) as c:
                    yield c
            except (ValueError, TypeError, OverflowError):
                self._failure = 'store_corrupt'
                raise StoreError('store_corrupt') from None
            except StoreError as error:
                code = str(error)
                if code.startswith('store_') or isinstance(error, CommitUnknown):
                    self._latch_failure(code)
                raise

    def _latch_failure(self, code):
        # Prefer capacity over transient contention without masking any other
        # diagnostic that a successful allocation cannot resolve.
        if code == 'store_full' and self._failure not in ('', 'store_busy'):
            return
        if code == 'store_busy' and self._failure == 'store_full':
            return
        self._failure = code

    @staticmethod
    def _used_pages(c):
        return c.execute('PRAGMA page_count').fetchone()[0] - c.execute('PRAGMA freelist_count').fetchone()[0]

    @contextmanager
    def _transaction(self, *, admit_data=False):
        try:
            with self._write_connection() as c:
                c.execute('BEGIN IMMEDIATE')
                before = self._used_pages(c) if admit_data and self._failure == 'store_full' else None
                yield c
                allocated = before is not None and self._used_pages(c) > before
                try:
                    self._commit(c)
                except (sqlite3.Error, OSError, StoreError):
                    self._failure = 'operational_commit_unknown'
                    raise CommitUnknown('operational_commit_unknown') from None
                # In-place writes and export maintenance can still commit when
                # the store cannot allocate pages for new data.
                if allocated:
                    self._failure = ''
        except ConditionFailed:
            raise
        except StoreError as error:
            code = str(error)
            # Capacity errors have already been published under the connection
            # lock. Reapplying one here could hide a later successful commit.
            if code != 'store_full' and (code.startswith('store_') or isinstance(error, CommitUnknown)):
                with self._connection_lock:
                    self._latch_failure(code)
            raise

    def _commit(self, c):
        c.commit()

    @staticmethod
    def _catalog(c, space_id):
        row = c.execute('SELECT * FROM catalog WHERE space_id=?', (space_id,)).fetchone()
        if row is None:
            return None
        return _catalog_row(row)

    def catalog(self, space_id: str) -> CatalogRecord | None:
        with self._connection() as c:
            return self._catalog(c, _text(space_id))

    def catalog_page(self, *, after: str = '', limit: int = 100) -> tuple[CatalogRecord, ...]:
        with self._connection() as c:
            rows = tuple(_catalog_row(r) for r in c.execute(
                'SELECT * FROM catalog WHERE space_id>? ORDER BY space_id LIMIT ?',
                (_text(after, empty=True), _limit(limit))))
            return rows

    def put_catalog(self, value: CatalogRecord, *, expected: CatalogRecord | None) -> None:
        values = _catalog_values(value)
        if expected is not None:
            _catalog_values(expected)
        with self._transaction(admit_data=True) as c:
            old = self._catalog(c, value.space_id)
            if old == value:
                return
            if old != expected or (old is not None and old.revision == value.revision):
                raise ConditionFailed('operational_catalog_conflict')
            c.execute('INSERT OR REPLACE INTO catalog VALUES (?,?,?,?,?)', values)
            c.execute('DELETE FROM observations WHERE space_id=?', (value.space_id,))
            c.execute('DELETE FROM source_bindings WHERE space_id=?', (value.space_id,))

    def remove_catalog(self, space_id: str, *, expected: CatalogRecord) -> None:
        """CAS removal of a verified absent incarnation; retain pending history."""
        space_id = _text(space_id)
        _catalog_values(expected)
        with self._transaction() as c:
            old = self._catalog(c, space_id)
            if old is None:
                return
            if old != expected or expected.space_id != space_id:
                raise ConditionFailed('operational_catalog_conflict')
            c.execute('DELETE FROM observations WHERE space_id=?', (space_id,))
            c.execute('DELETE FROM source_bindings WHERE space_id=?', (space_id,))
            c.execute('DELETE FROM catalog WHERE space_id=?', (space_id,))

    def retire_source_observations(self, sources: tuple[str, ...]) -> bool:
        """Retire one space's obsolete source rows; false means none remain."""
        if type(sources) is not tuple or not 1 <= len(sources) <= MAX_BATCH:
            raise StoreError('operational_input')
        sources = tuple(_text(source) for source in sources)
        placeholders = ','.join('?' for _ in sources)
        with self._transaction() as c:
            selected = c.execute(f'SELECT space_id FROM source_bindings WHERE source IN ({placeholders}) '
                                 'ORDER BY space_id LIMIT 1', sources).fetchone()
            if selected is None:
                return False
            # OP1 caps observations at 100 per space. This short transaction
            # never purges an unbounded instance-wide namespace or pending data.
            scope = (selected[0], *sources)
            c.execute(f'DELETE FROM observations WHERE space_id=? AND source IN ({placeholders})', scope)
            c.execute(f'DELETE FROM source_bindings WHERE space_id=? AND source IN ({placeholders})', scope)
            return True

    @staticmethod
    def _require_binding(c, binding):
        record = OperationalStore._catalog(c, binding.space_id)
        if record is None or (record.incarnation, record.revision) != (binding.incarnation, binding.catalog_revision):
            raise ConditionFailed('operational_source_conflict')

    def bind_source(self, value: SourceBinding, *, expected_epoch: str | None) -> None:
        _binding_values(value)
        if expected_epoch is not None:
            _text(expected_epoch)
        with self._transaction(admit_data=True) as c:
            self._require_binding(c, value)
            row = c.execute('SELECT epoch FROM source_bindings WHERE space_id=? AND source=?',
                            (value.space_id, value.source)).fetchone()
            old = _source_epoch(row)
            if old == value.epoch:
                return
            if old != expected_epoch:
                raise ConditionFailed('operational_source_conflict')
            c.execute('INSERT OR REPLACE INTO source_bindings VALUES (?,?,?)',
                      (value.space_id, value.source, value.epoch))
            c.execute('DELETE FROM observations WHERE space_id=? AND source=?', (value.space_id, value.source))

    def source_epoch(self, space_id: str, source: str) -> str | None:
        """Current producer epoch of one source, or None. Additive OP3 read.

        A producer replacing its epoch needs the exact old one for the CAS in
        `bind_source`; rows alone cannot tell it when a binding has none yet.
        """
        with self._connection() as c:
            return _source_epoch(c.execute('SELECT epoch FROM source_bindings WHERE space_id=? AND source=?',
                                           (_text(space_id), _text(source))).fetchone())

    def put_observation(self, value: Observation) -> None:
        if type(value) is not Observation:
            raise StoreError('operational_input')
        binding = _binding_values(value.binding)
        if (type(value.sequence) is not int or not 0 <= value.sequence <= 2**63-1
                or (value.value is not None and (type(value.value) is not int or not 0 <= value.value <= 2**63-1))
                or type(value.freshness) is not Freshness or type(value.volatile) is not bool
                or (value.freshness in (Freshness.UNKNOWN, Freshness.UNAVAILABLE) and value.value is not None)):
            raise StoreError('operational_input')
        values = (*binding, _text(value.metric), _text(value.source_revision), value.sequence,
                  _stamp(value.observed_at), value.value, value.freshness.value, self.process_epoch, int(value.volatile))
        with self._transaction(admit_data=True) as c:
            self._require_binding(c, value.binding)
            epoch = c.execute('SELECT epoch FROM source_bindings WHERE space_id=? AND source=?',
                             (value.binding.space_id, value.binding.source)).fetchone()
            if _source_epoch(epoch) != value.binding.epoch:
                raise ConditionFailed('operational_source_conflict')
            old = c.execute('SELECT * FROM observations WHERE space_id=? AND source=? AND metric=?',
                (value.binding.space_id, value.binding.source, value.metric)).fetchone()
            if old is not None:
                self._observation(old)
                # Process identity is not part of immutable source replay identity.
                if old[:11] == values[:11] and old[12] == values[12]:
                    return
                if old[7] >= value.sequence:
                    raise ConditionFailed('operational_observation_conflict')
            if old is None and c.execute('SELECT count(*) FROM observations WHERE space_id=?', (value.binding.space_id,)).fetchone()[0] >= MAX_BATCH:
                raise StoreError('operational_limit')
            c.execute('INSERT OR REPLACE INTO observations VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)', values)

    @staticmethod
    @_retained
    def _observation(r):
        binding = SourceBinding(*r[:5])
        _binding_values(binding)
        _text(r[5]); _text(r[6]); _text(r[11])
        at = datetime.fromisoformat(r[8])
        _stamp(at)
        quality = Freshness(r[10])
        if (type(r[7]) is not int or r[7] < 0 or r[12] not in (0, 1)
                or (r[9] is not None and (type(r[9]) is not int or r[9] < 0))
                or (quality in (Freshness.UNKNOWN, Freshness.UNAVAILABLE) and r[9] is not None)):
            raise ValueError
        return Observation(binding, r[5], r[6], r[7], at, r[9], quality, bool(r[12]))

    def observations(self, space_id: str, *, now: datetime, max_age_seconds: int = 60) -> tuple[Observation, ...]:
        _text(space_id)
        _stamp(now)
        if type(max_age_seconds) is not int or not 0 <= max_age_seconds <= 86400:
            raise StoreError('operational_input')
        with self._connection() as c:
            rows = c.execute('SELECT * FROM observations WHERE space_id=? ORDER BY source,metric LIMIT 101', (space_id,)).fetchall()
            if len(rows) > MAX_BATCH:
                raise StoreError('store_corrupt')
            results = []
            for r in rows:
                value = self._observation(r)
                age = (now - value.observed_at).total_seconds()
                if value.freshness is Freshness.FRESH and (age < 0 or age > max_age_seconds or (value.volatile and r[11] != self.process_epoch)):
                    value = Observation(value.binding, value.metric, value.source_revision,
                        value.sequence, value.observed_at, value.value, Freshness.STALE, value.volatile)
                results.append(value)
            return tuple(results)

    @staticmethod
    def _event(row):
        try:
            value = PendingEvent(*row[:5], datetime.fromisoformat(row[5]), row[6])
            if _event_values(value) != row:
                raise ValueError
            return value
        except (ValueError, TypeError, StoreError):
            raise StoreError('store_corrupt') from None

    def _admit(self, c, values) -> bool:
        old = c.execute('SELECT * FROM pending WHERE event_id=?', (values[0],)).fetchone()
        if old is not None:
            self._event(old[:8])
            if old[8] is not None:
                _source_epoch((old[8],))
            if old[:8] != values:
                raise ConditionFailed('operational_event_conflict')
            return False
        c.execute('INSERT INTO pending VALUES (?,?,?,?,?,?,?,?,NULL)', values)
        return True

    def append_pending(self, value: PendingEvent) -> bool:
        values = _event_values(value)
        with self._transaction(admit_data=True) as c:
            return self._admit(c, values)

    def append_pending_batch(self, values: tuple[PendingEvent, ...]) -> tuple[bool, ...]:
        """All rows commit together; one conflict refuses the whole batch."""
        if type(values) is not tuple or not 1 <= len(values) <= MAX_BATCH:
            raise StoreError('operational_limit')
        encoded = tuple(_event_values(v) for v in values)
        if len({row[0] for row in encoded}) != len(encoded):
            raise StoreError('operational_input')
        with self._transaction(admit_data=True) as c:
            return tuple(self._admit(c, row) for row in encoded)

    def pending_stats(self) -> PendingStats:
        with self._connection() as c:
            rows, size, oldest = c.execute('SELECT count(*), coalesce(sum(length(payload)),0), min(occurred_at) '
                                           'FROM pending WHERE export_revision IS NULL').fetchone()
            exported = c.execute('SELECT count(*) FROM pending WHERE export_revision IS NOT NULL').fetchone()[0]
            return _stats(rows, size, oldest, exported)

    def exported(self, *, after: str = '', limit: int = 100) -> tuple[ExportedEvent, ...]:
        with self._connection() as c:
            rows = c.execute('SELECT event_id,space_id,incarnation,source,source_revision,occurred_at,payload,digest,export_revision '
                             'FROM pending WHERE export_revision IS NOT NULL AND event_id>? ORDER BY event_id LIMIT ?',
                             (_text(after, empty=True), _limit(limit))).fetchall()
            return tuple(ExportedEvent(self._event(r[:8]), _source_epoch((r[8],))) for r in rows)

    def prune_exported(self, values: tuple[PendingEvent, ...], *, export_revision: str) -> int:
        """Retire acknowledged rows only; an unexported row is never deleted."""
        if type(values) is not tuple or not 1 <= len(values) <= MAX_BATCH:
            raise StoreError('operational_limit')
        _text(export_revision)
        encoded = tuple(_event_values(v) for v in values)
        deleted = 0
        with self._transaction() as c:
            for row in encoded:
                old = c.execute('SELECT * FROM pending WHERE event_id=?', (row[0],)).fetchone()
                if old is None:
                    continue  # an earlier prune whose reply was lost
                self._event(old[:8])
                if old[:8] != row or old[8] != export_revision:
                    raise ConditionFailed('operational_export_conflict')
                c.execute('DELETE FROM pending WHERE event_id=? AND export_revision=?', (row[0], export_revision))
                deleted += 1
        return deleted

    def pending(self, *, after: str = '', limit: int = 100) -> tuple[PendingEvent, ...]:
        with self._connection() as c:
            rows = c.execute('SELECT event_id,space_id,incarnation,source,source_revision,occurred_at,payload,digest FROM pending WHERE export_revision IS NULL AND event_id>? ORDER BY event_id LIMIT ?',
                             (_text(after, empty=True), _limit(limit))).fetchall()
            return tuple(self._event(r) for r in rows)

    def acknowledge_export(self, values: tuple[PendingEvent, ...], *, export_revision: str) -> None:
        if type(values) is not tuple or not 1 <= len(values) <= MAX_BATCH:
            raise StoreError('operational_limit')
        _text(export_revision)
        encoded = tuple(_event_values(v) for v in values)
        with self._transaction() as c:
            for row in encoded:
                old = c.execute('SELECT * FROM pending WHERE event_id=?', (row[0],)).fetchone()
                if old is not None:
                    self._event(old[:8])
                    if old[8] is not None:
                        _source_epoch((old[8],))
                if old is None or old[:8] != row or old[8] not in (None, export_revision):
                    raise ConditionFailed('operational_export_conflict')
                c.execute('UPDATE pending SET export_revision=? WHERE event_id=?', (export_revision, row[0]))

    def checkpoint(self, name: str) -> ProjectionCheckpoint | None:
        with self._connection() as c:
            return self._checkpoint(c, _text(name))

    @staticmethod
    def _checkpoint(c, name):
        r = c.execute('SELECT name,generation,revision,position,reset,batch_digest FROM checkpoints WHERE name=?', (name,)).fetchone()
        return _checkpoint_row(r)

    def apply_projection(self, checkpoint: ProjectionCheckpoint, rows: tuple[ProjectionRow, ...], *, expected: ProjectionCheckpoint | None,
                         removed: tuple[str, ...] = ()) -> None:
        values = _checkpoint_values(checkpoint)
        if checkpoint.reset:
            raise StoreError('operational_input')
        if expected is not None:
            _checkpoint_values(expected)
        if type(rows) is not tuple or any(type(r) is not ProjectionRow for r in rows):
            raise StoreError('operational_input')
        if type(removed) is not tuple:
            raise StoreError('operational_input')
        if len(rows) + len(removed) > MAX_BATCH:
            raise StoreError('operational_limit')
        for row in rows:
            _text(row.key)
        for key in removed:
            _text(key)
        # OP5 (#1491): removals are part of the same atomic batch, never an
        # overlap with an upserted key whose final state would be ambiguous.
        if len({r.key for r in rows} | set(removed)) != len(rows) + len(removed):
            raise StoreError('operational_input')
        encoded = []
        for row in rows:
            if type(row) is not ProjectionRow or row.source_revision != checkpoint.revision:
                raise StoreError('operational_input')
            encoded.append((checkpoint.name, _text(row.key), _text(row.source_revision), _payload(row.payload), sha256(row.payload).hexdigest()))
        batch = [(r[1], r[2], r[4]) for r in encoded]
        if removed:
            # Existing callers keep their exact replay digest; removals extend it.
            batch.append(['removed', sorted(removed)])
        digest = sha256(json.dumps(batch, separators=(',', ':')).encode()).hexdigest()
        with self._transaction(admit_data=True) as c:
            old = self._checkpoint(c, checkpoint.name)
            if old == checkpoint:
                if c.execute('SELECT batch_digest FROM checkpoints WHERE name=?', (checkpoint.name,)).fetchone() != (digest,):
                    raise ConditionFailed('operational_checkpoint_conflict')
                return
            if old != expected or (old is not None and old.generation != checkpoint.generation):
                raise ConditionFailed('operational_checkpoint_conflict')
            c.executemany('INSERT OR REPLACE INTO projections VALUES (?,?,?,?,?)', encoded)
            c.executemany('DELETE FROM projections WHERE name=? AND key=?', [(checkpoint.name, k) for k in removed])
            c.execute('INSERT OR REPLACE INTO checkpoints VALUES (?,?,?,?,?,?)', (*values, digest))

    def projection_rows(self, name: str, *, after: str = '', limit: int = 100, before: str = '') -> tuple[ProjectionRow, ...]:
        """Rows with ``after < key`` and, when ``before`` is given, ``key < before``."""
        with self._connection() as c:
            if before:
                rows = c.execute('SELECT key,source_revision,payload,digest FROM projections WHERE name=? AND key>? AND key<? ORDER BY key LIMIT ?',
                                 (_text(name), _text(after, empty=True), _text(before), _limit(limit))).fetchall()
            else:
                rows = c.execute('SELECT key,source_revision,payload,digest FROM projections WHERE name=? AND key>? ORDER BY key LIMIT ?',
                                 (_text(name), _text(after, empty=True), _limit(limit))).fetchall()
            return tuple(_projection_row(r) for r in rows)

    def reset_projection(self, name: str, *, expected: ProjectionCheckpoint) -> ProjectionCheckpoint:
        _text(name)
        _checkpoint_values(expected)
        with self._transaction() as c:
            if self._checkpoint(c, name) != expected:
                raise ConditionFailed('operational_checkpoint_conflict')
            c.execute('DELETE FROM projections WHERE name=?', (name,))
            anchor = ProjectionCheckpoint(name, str(uuid4()), 'reset', 'reset', True)
            c.execute('UPDATE checkpoints SET generation=?,revision=?,position=?,reset=1,batch_digest=? WHERE name=?',
                      (anchor.generation, anchor.revision, anchor.position, sha256(b'').hexdigest(), name))
        return anchor

    def reset_catalog(self) -> None:
        with self._transaction() as c:
            c.execute('DELETE FROM observations')
            c.execute('DELETE FROM source_bindings')
            c.execute('DELETE FROM catalog')

    def reset_derived(self, *, keep: tuple[str, ...] = ()) -> int:
        """OP7: invalidate every rebuildable table in one transaction.

        Catalog, bindings, observations and the rows of every projection not
        named in ``keep`` are removed; their checkpoints become reset anchors
        with fresh generations, so a batch prepared before the reset can never
        commit. ``pending`` (unexported rows and acknowledged receipts) is the
        only durable copy of accepted events and is never read or written here.
        Returns the number of projections reset.
        """
        if type(keep) is not tuple or len(keep) > MAX_BATCH:
            raise StoreError('operational_input')
        keep = tuple(_text(name) for name in keep)
        placeholders = ','.join('?' for _ in keep) or "''"
        with self._transaction() as c:
            c.execute('DELETE FROM observations')
            c.execute('DELETE FROM source_bindings')
            c.execute('DELETE FROM catalog')
            names = [r[0] for r in c.execute(
                f'SELECT name FROM checkpoints WHERE name NOT IN ({placeholders}) ORDER BY name', keep)]
            # Rows without a checkpoint cannot be produced by apply_projection;
            # removing them by name keeps the reset complete even so.
            c.execute(f'DELETE FROM projections WHERE name NOT IN ({placeholders})', keep)
            empty = sha256(b'').hexdigest()
            for name in names:
                c.execute("UPDATE checkpoints SET generation=?,revision='reset',position='reset',reset=1,"
                          'batch_digest=? WHERE name=?', (str(uuid4()), empty, name))
            return len(names)

    def capture(self, target) -> CaptureInfo:
        """Write a consistent, validated image of this database to ``target``.

        ``target`` must be a new path in an existing private directory. The
        image comes from ``VACUUM INTO`` (one SQLite read transaction), never
        from copying the live file, and is reopened read-only with the full
        retained-row validator before its digest is reported. A refused image
        is left in place for the caller's staging cleanup, never adopted.
        """
        from pathlib import Path
        import os
        target = Path(target)
        if not target.is_absolute() or target.parent.resolve(strict=True) != target.parent:
            raise StoreError('operational_input')
        # VACUUM INTO accepts an existing empty file: create it private first so
        # the image is never readable by others, even transiently.
        try:
            os.close(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600))
        except FileExistsError:
            raise StoreError('operational_input') from None
        except OSError:
            raise StoreError('operational_snapshot') from None
        with self._connection() as c:
            version = c.execute('PRAGMA user_version').fetchone()[0]
            if version != SCHEMA_VERSION:
                raise StoreError('store_schema')
            c.execute('VACUUM INTO ?', (str(target),))
        try:
            fd = os.open(target, os.O_RDONLY | os.O_NOFOLLOW)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            raise StoreError('operational_snapshot') from None
        try:
            image = type(self)(target, deployment_id=self.deployment_id, readonly=True)
        except StoreError:
            raise StoreError('operational_snapshot') from None
        try:
            stats = image.pending_stats()
        finally:
            image.close()
        digest, size = sha256(), 0
        with open(target, 'rb') as stream:
            while chunk := stream.read(1024 * 1024):
                digest.update(chunk)
                size += len(chunk)
        return CaptureInfo(self.deployment_id, SCHEMA_VERSION, size, digest.hexdigest(),
                           stats.rows, stats.exported_rows)
