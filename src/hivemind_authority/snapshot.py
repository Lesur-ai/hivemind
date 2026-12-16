"""Standalone VACUUM/pg_dump snapshots; validate completely before empty-store adoption."""
from base64 import b64decode, b64encode
from contextlib import closing, contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
import errno
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
from tempfile import mkdtemp
import time
from uuid import UUID

from .audit import ANCHOR_COLUMNS, AUDIT_COLUMNS, encode
from .protocol import Snapshot, StoreError
from .sqlite import schema


@contextmanager
def _view(store, db):
    if store._context.get() is not None:
        raise StoreError('conflict')
    token = store._context.set((db, {}, None, set()))
    try:
        yield
    finally:
        store._context.reset(token)


def _verify_capture(store, migration_tip, *, full=False):
    if migration_tip is None:
        store._verify_current(full=full)
    elif migration_tip != getattr(store, '_migration_tip', None) or store._audit_tip() != migration_tip:
        # Only the offline upgrade has already replayed the stopped store at this exact tip.
        raise StoreError('conflict')


def _sqlite_validate(store, path, *, full=False, migration_tip=None):
    db = sqlite3.connect(Path(path).as_uri() + '?mode=ro&immutable=1', uri=True, isolation_level=None)
    db.row_factory = sqlite3.Row
    try:
        db.execute('PRAGMA trusted_schema=OFF')
        if (schema(db) != store._schema or db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok'
                or db.execute('PRAGMA foreign_key_check').fetchone()):
            raise StoreError('snapshot')
        with _view(store, db):
            _verify_capture(store, migration_tip, full=full)
            return store.store_version
    finally:
        db.close()


# Not '.authority-restore-': the maintenance restore stages whole stores under it, unlocked.
SCRATCH_PREFIX = '.authority-scratch-'
# Folders TemporaryDirectory named before the prefix: an older process holds no
# lock in them, so only one untouched for an hour, holding nothing but its image, goes.
_LEGACY_NAME = re.compile(r'tmp[a-z0-9_]{8}')
_LEGACY_FILES = frozenset({'snapshot.sqlite', 'snapshot.sqlite-wal', 'snapshot.sqlite-shm',
                           'snapshot.sqlite-journal', 'restore.sqlite'})
LEGACY_AGE = 3600


def _stale(folder, now):
    if folder.name.startswith(SCRATCH_PREFIX):
        # Its owner holds this lock until it ends; the kernel drops it at a hard kill.
        try:
            fd = os.open(folder / '.lock', os.O_RDWR)
        except FileNotFoundError:
            return True  # Its owner died before taking the lock: no live owner lacks it.
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            return False
        finally:
            os.close(fd)
    if not _LEGACY_NAME.fullmatch(folder.name):
        return False
    entries = list(folder.iterdir())
    if not entries or any(e.is_symlink() or e.name not in _LEGACY_FILES or not e.is_file() for e in entries):
        return False
    return now - max(p.lstat().st_mtime for p in (folder, *entries)) > LEGACY_AGE


@contextmanager
def _scratch(store, kind):
    """A private folder beside the store that a later call removes if its owner was killed.

    Captures of one store run in several processes at once (Core, the worker, the
    maintenance CLI): the store's maintenance lock is shared, so it orders none of
    them. Each owner holds an exclusive lock on its folder's lock file instead; the
    sweep and the creation run under one lock, so no folder is swept before its owner
    locks it.
    """
    parent = store.path.parent
    # One lock per directory, not per store: the sweep covers every store beside this one.
    guard = os.open(parent / (SCRATCH_PREFIX.rstrip('-') + '.lock'), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(guard, fcntl.LOCK_EX)
        now = time.time()
        for entry in parent.iterdir():
            try:
                if entry.is_dir() and not entry.is_symlink() and _stale(entry, now):
                    shutil.rmtree(entry)
            except OSError:
                continue
        folder = Path(mkdtemp(prefix=f'{SCRATCH_PREFIX}{kind}-', dir=parent))
        held = os.open(folder / '.lock', os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(held, fcntl.LOCK_EX)
    finally:
        os.close(guard)
    try:
        yield folder
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        os.close(held)


def _require_space(db, folder):
    """Refuse an image the filesystem cannot hold: VACUUM INTO writes only the pages in use."""
    pages, unused, size = (db.execute(f'PRAGMA {name}').fetchone()[0]
                           for name in ('page_count', 'freelist_count', 'page_size'))
    if shutil.disk_usage(folder).free < (pages - unused) * size:
        raise StoreError('snapshot_disk_full')


def capture(store, *, _migration_tip=None):
    if store._context.get() is not None:
        raise StoreError('conflict')
    if store.dialect == 'sqlite':
        try:
            with _scratch(store, 'snapshot') as folder, store._maintenance(), store._open() as db:
                _require_space(db, folder)
                path = folder / 'snapshot.sqlite'
                db.execute('VACUUM INTO ?', (str(path),))
                # VACUUM increments the physical schema cookie even for an identical schema.
                # This detached, unopened image has no prepared statements to invalidate.
                with closing(sqlite3.connect(path, isolation_level=None)) as image:
                    image.execute('PRAGMA schema_version=1')
                    image.execute('PRAGMA journal_mode=WAL')
                version = _sqlite_validate(store, path, migration_tip=_migration_tip)
                data = path.read_bytes()
        except sqlite3.Error as error:
            # Errors sqlite3 raises itself (a closed database) carry no SQLite code.
            if (getattr(error, 'sqlite_errorcode', None) or 0) & 0xff == sqlite3.SQLITE_FULL:
                raise StoreError('snapshot_disk_full') from None
            raise
        except OSError as error:
            if error.errno == errno.ENOSPC:
                raise StoreError('snapshot_disk_full') from None
            raise
    else:
        with store._session() as db:
            _verify_capture(store, _migration_tip)
            version = store.store_version
            exported = db.execute('SELECT pg_export_snapshot()').fetchone()[0]
            from psycopg.conninfo import conninfo_to_dict
            env = dict(os.environ)
            options = {r.keyword.decode(): r.envvar.decode() for r in store._driver.pq.Conninfo.get_defaults() if r.envvar}
            for k,v in conninfo_to_dict(store._dsn).items():
                if k in options:
                    env[options[k]] = v
            try:
                result = subprocess.run([*store.pg_dump, '--schema='+store.schema, '--snapshot='+exported,
                    '--no-owner', '--no-privileges'], env=env, capture_output=True, timeout=60)
            except (OSError, subprocess.TimeoutExpired):
                raise StoreError('snapshot') from None
            if result.returncode or result.stderr:
                raise StoreError('snapshot')
            tables = {t: [dict(r) for r in db.execute(f'SELECT * FROM {t} ORDER BY ' +
                (','.join(store._keys[t]) if t in store._keys else 'seq'))]
                for t in (*store._columns, 'audit_events')}
            # The SQL archive and value-only restore projection share one MVCC snapshot.
            data = encode(dict(dump=b64encode(result.stdout).decode(), dump_sha256=sha256(result.stdout).hexdigest(), rows=tables,
                               deployment=dict(db.execute('SELECT * FROM deployment').fetchone())))
    return Snapshot(store._deployment_id, store.schema_version, version, store.dialect, data)


def restore(store, snapshot):
    if store._context.get() is not None:
        raise StoreError('conflict')
    if (type(snapshot) is not Snapshot or snapshot.deployment_id != store._deployment_id
            or type(snapshot.schema_version) is not int or snapshot.schema_version != store.schema_version
            or type(snapshot.store_version) is not int or snapshot.store_version < 0
            or snapshot.format != store.dialect or type(snapshot.data) is not bytes):
        raise StoreError('snapshot')
    try:
        if store.dialect == 'sqlite':
            with _scratch(store, 'restore') as folder:
                staged = folder / 'restore.sqlite'
                with staged.open('xb') as stream:
                    os.chmod(staged, 0o600)
                    stream.write(snapshot.data)
                    stream.flush()
                    os.fsync(stream.fileno())
                # #3433: a restored image is always verified in full, never from a checkpoint.
                if _sqlite_validate(store, staged, full=True) != snapshot.store_version:
                    raise StoreError('snapshot')
                # All repository connections participate: no old inode/WAL can survive adoption.
                with store._maintenance(exclusive=True):
                    with store._open() as db:
                        db.execute('BEGIN IMMEDIATE')
                        with _view(store, db):
                            store._empty()
                        db.commit()
                        if tuple(db.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()) != (0,0,0):
                            raise StoreError('snapshot')
                    os.replace(staged, store.path)
                    fd = os.open(store.path.parent, os.O_RDONLY)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
        else:
            payload = json.loads(snapshot.data)
            if (set(payload) != {'dump','dump_sha256','rows','deployment'} or encode(payload) != snapshot.data
                    or sha256(b64decode(payload['dump'], validate=True)).hexdigest() != payload['dump_sha256']
                    or set(payload['rows']) != set(store._columns) | {'audit_events'}):
                raise StoreError('snapshot')
            header = payload['deployment']
            if (set(header) != {'singleton','deployment_id','instance_id','default_tenant_id','auth_mode','auth_mode_epoch','schema_version','store_version',*ANCHOR_COLUMNS}
                    or type(header['instance_id']) is not str
                    or header['auth_mode'] not in ('on', 'off')
                    or type(header['auth_mode_epoch']) is not int or header['auth_mode_epoch'] < 0
                    or header['singleton'] != 1 or header['deployment_id'] != snapshot.deployment_id
                    or header['default_tenant_id'] is not None and type(header['default_tenant_id']) is not str
                    or header['schema_version'] != snapshot.schema_version or header['store_version'] != snapshot.store_version):
                raise StoreError('snapshot')
            with store._session(True) as db:
                store._empty()
                db.execute('SET CONSTRAINTS ALL DEFERRED')
                deferred = []
                for t, columns in [*store._columns.items(), ('audit_events', dict.fromkeys(AUDIT_COLUMNS))]:
                    for original in payload['rows'][t]:
                        row = dict(original)
                        if set(row) != set(columns):
                            raise StoreError('snapshot')
                        if t != 'audit_events' and any(v is not None and type(v) is not columns[k] for k,v in row.items()):
                            raise StoreError('snapshot')
                        fields = ('parent_session_id',) if t == 'browser_sessions' else (
                            ('family_id','parent_id','replacement_id') if t == 'oauth_grants' else ())
                        for field in fields:
                            row[field] = None
                        if fields:
                            deferred.append((t, original, fields))
                        db.execute(f'INSERT INTO {t} ({",".join(columns)}) VALUES ({",".join("?" for _ in columns)})',
                                   tuple(row[k] for k in columns))
                for t, row, fields in deferred:
                    db.execute(f'UPDATE {t} SET '+','.join(f'{k}=?' for k in fields)+' WHERE '+
                        ' AND '.join(f'{k}=?' for k in store._keys[t]),
                        tuple(row[k] for k in (*fields,*store._keys[t])))
                db.execute('UPDATE deployment SET '+','.join(f'{k}=?' for k in ('store_version','instance_id','default_tenant_id','auth_mode','auth_mode_epoch',*ANCHOR_COLUMNS))+' WHERE singleton=1',
                           tuple(header[k] for k in ('store_version','instance_id','default_tenant_id','auth_mode','auth_mode_epoch',*ANCHOR_COLUMNS)))
                store._verify_current(full=True)
    except (StoreError, sqlite3.Error, ValueError, TypeError, KeyError, OSError):
        raise StoreError('snapshot') from None


def write_snapshot(store, directory, *, now=None, _migration_tip=None):
    """Create an image plus SHA-256 manifest; no overwrite of a previous snapshot."""
    snap = store.snapshot() if _migration_tip is None else capture(store, _migration_tip=_migration_tip)
    utc = now or datetime.now(timezone.utc)
    if utc.tzinfo is None:
        raise StoreError('input')
    name = utc.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ') + f'-{snap.schema_version}-{snap.deployment_id}'
    path = Path(directory) / (name + ('.sqlite' if snap.format == 'sqlite' else '.pgsnapshot'))
    path.parent.mkdir(parents=True, exist_ok=True)
    header = asdict(snap)
    del header['data']
    manifest = encode(header | {'sha256': sha256(snap.data).hexdigest(), 'file': path.name})
    for target, data in ((path, snap.data), (path.with_suffix(path.suffix+'.manifest.json'), manifest)):
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return path


def read_snapshot(path):
    path = Path(path)
    try:
        local_manifest = path.with_suffix(path.suffix + '.manifest.json')
        if local_manifest.exists():
            header = json.loads(local_manifest.read_bytes())
            data = path.read_bytes()
            if header.pop('file') != path.name or header.pop('sha256') != sha256(data).hexdigest():
                raise StoreError('snapshot')
            return Snapshot(**header, data=data)
        # Scheduled objects and their manifest are downloaded into one private
        # directory. Bind the file to the original immutable object key and bytes.
        from .snapshot_remote import PREFIX, LIMIT, _encode, _sql
        import re
        raw = path.with_suffix('.manifest.json').read_bytes()
        header = json.loads(raw)
        if (len(raw) > LIMIT or _encode(header) != raw or type(header) is not dict
                or set(header) != {'version', 'deployment_id', 'schema_version', 'store_version', 'format', 'objects'}
                or type(header['version']) is not int or header['version'] != 1
                or type(header['schema_version']) is not int or header['schema_version'] < 1
                or type(header['store_version']) is not int or header['store_version'] < 0
                or str(UUID(header['deployment_id'])) != header['deployment_id']
                or header['format'] not in ('sqlite', 'postgres') or type(header['objects']) is not list):
            raise StoreError('snapshot')
        suffixes = ('.sqlite',) if header['format'] == 'sqlite' else ('.pgsnapshot', '.sql')
        if path.suffix != suffixes[0] or len(header['objects']) != len(suffixes):
            raise StoreError('snapshot')
        base = path.name.removesuffix(suffixes[0])
        if not re.fullmatch(r'\d{8}T\d{6}\.\d{6}Z-[0-9a-f-]{36}', base):
            raise StoreError('snapshot')
        artifacts = []
        for row, suffix in zip(header['objects'], suffixes):
            if (type(row) is not dict or set(row) != {'key', 'size', 'sha256'}
                    or row['key'] != PREFIX + base + suffix or type(row['size']) is not int
                    or row['size'] < 1 or type(row['sha256']) is not str
                    or not re.fullmatch('[0-9a-f]{64}', row['sha256'])):
                raise StoreError('snapshot')
            data = (path.parent / (base + suffix)).read_bytes()
            if len(data) != row['size'] or sha256(data).hexdigest() != row['sha256']:
                raise StoreError('snapshot')
            artifacts.append(data)
        if header['format'] == 'postgres' and _sql(artifacts[0]) != artifacts[1]:
            raise StoreError('snapshot')
        return Snapshot(header['deployment_id'], header['schema_version'], header['store_version'],
                        header['format'], artifacts[0])
    except (OSError, ValueError, TypeError, KeyError):
        raise StoreError('snapshot') from None
