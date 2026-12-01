"""Local, durable bytes and metadata with transactional opaque revisions.

One installation, one host, private durable filesystem. Connections and cursors
never escape a call. DELETE/EXTRA deliberately avoids unpatched system WAL races.
No retries, history, migration, application permissions or protocol decisions.
"""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from hashlib import sha256
import json
import fcntl
import time
import os
from pathlib import Path
import sqlite3
import stat
import ctypes
import sys
import threading
from types import MappingProxyType
from uuid import UUID, uuid4

MAX_OBJECT_BYTES = 64 * 1024 * 1024
MAX_METADATA_BYTES = 65536
APPLICATION_ID = 0x484D4F31
VERSION = 1
IDENTITY_SQL = 'CREATE TABLE identity (singleton INTEGER PRIMARY KEY CHECK(singleton=1), deployment TEXT NOT NULL) STRICT'
OBJECTS_SQL = '''CREATE TABLE objects (key BLOB PRIMARY KEY, content BLOB NOT NULL,
 content_type TEXT NOT NULL, metadata TEXT NOT NULL, revision TEXT NOT NULL,
 modified TEXT NOT NULL, digest TEXT NOT NULL) STRICT, WITHOUT ROWID'''


class StoreError(RuntimeError):
    """A fixed diagnostic code; never includes paths, keys or payloads."""


class ConditionFailed(StoreError):
    pass


class ObjectMissing(StoreError):
    pass


@dataclass(frozen=True, slots=True, repr=False)
class ObjectValue:
    key: str
    content: bytes
    content_type: str
    metadata: object
    revision: str
    modified: datetime


@dataclass(frozen=True, slots=True, repr=False)
class ObjectHead:
    key: str
    size: int
    content_type: str
    metadata: object
    revision: str
    modified: datetime


@dataclass(frozen=True, slots=True)
class ObjectEntry:
    key: str
    size: int
    modified: datetime | None
    is_prefix: bool = False
    revision: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class ObjectRevision:
    """One listed object with the attributes of exactly that revision."""
    key: str
    size: int
    content_type: str
    metadata: object
    revision: str
    modified: datetime
    digest: str


def _key(value, *, empty=False):
    try:
        if type(value) is not str or (not value and not empty):
            raise ValueError
        raw = value.encode('utf-8')
        if len(raw) > 1024:
            raise ValueError
        return raw
    except (ValueError, UnicodeError):
        raise StoreError('store_key') from None


def _upper(raw):
    for i in range(len(raw) - 1, -1, -1):
        if raw[i] < 255:
            return raw[:i] + bytes([raw[i] + 1])
    return None


def _revision(value):
    if type(value) is not str or len(value) != 34 or value[0] != '"' or value[-1] != '"':
        raise StoreError('store_revision')
    try:
        if UUID(hex=value[1:-1]).hex != value[1:-1]:
            raise ValueError
    except ValueError:
        raise StoreError('store_revision') from None
    return value


# SQLite 3.40 makes quick_check and integrity_check report "NULL value in
# <table>.<column>" for a valid row of a WITHOUT ROWID table that declares a
# NOT NULL column outside the key before a key column. That is the shape of the
# authority's group_members: a store holding one member stopped opening (#2214).
# 3.40.1 was measured affected, 3.41.2 and later unaffected; the probe decides
# for every other build, whatever its version number.
_INTEGRITY_PROBE = (
    'CREATE TABLE probe (payload_a TEXT NOT NULL, key_a TEXT NOT NULL, payload_b TEXT NOT NULL,'
    ' key_b TEXT NOT NULL, PRIMARY KEY(key_a, key_b)) STRICT, WITHOUT ROWID',
    "INSERT INTO probe VALUES ('payload_a', 'key_a', 'payload_b', 'key_b')",
)


def runtime_info():
    if sqlite3.sqlite_version_info < (3, 41, 0):
        raise StoreError('store_runtime')
    connection = sqlite3.connect(':memory:')
    try:
        source = connection.execute('SELECT sqlite_source_id()').fetchone()[0]
        for statement in _INTEGRITY_PROBE:
            connection.execute(statement)
        if connection.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise StoreError('store_runtime')
    finally:
        connection.close()
    return {'version': sqlite3.sqlite_version, 'source_id': source}


def _local_filesystem(path):
    # Same descriptor-bound fstatfs approach as Core secret_fs. Darwin's
    # statfs64 layout is defined in sys/mount.h; unknown types fail closed.
    if sys.platform not in {'darwin', 'linux'} or ctypes.sizeof(ctypes.c_long) != 8:
        raise StoreError('store_filesystem')
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        buffer = ctypes.create_string_buffer(4096)
        function = getattr(ctypes.CDLL(None), 'fstatfs64' if sys.platform == 'darwin' else 'fstatfs')
        function.argtypes = [ctypes.c_int, ctypes.c_void_p]
        function.restype = ctypes.c_int
        if function(directory, ctypes.byref(buffer)) != 0:
            raise StoreError('store_filesystem')
        if sys.platform == 'darwin':
            flags = ctypes.c_uint32.from_buffer_copy(buffer.raw[64:68]).value
            label = buffer.raw[72:88].split(b'\0', 1)[0]
            supported = bool(flags & 0x1000) and label in {b'apfs', b'hfs'}
        else:
            kind = ctypes.c_long.from_buffer_copy(buffer.raw).value
            supported = kind in {0xEF53, 0x58465342, 0x9123683E, 0x2FC12FC1, 0x794C7630}
        if not supported:
            raise StoreError('store_filesystem')
        return 'overlay' if sys.platform == 'linux' and kind == 0x794C7630 else 'local'
    finally:
        os.close(directory)


def _private(info, *, directory=False):
    if (info.st_uid != os.getuid() or info.st_mode & 0o077
            or not info.st_mode & stat.S_IWUSR
            or (not directory and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
            or (directory and not stat.S_ISDIR(info.st_mode))):
        raise StoreError('store_permissions')


def check_write(key, size, content_type, metadata):
    """Every constraint a write applies to one object, without its content.

    ``SQLiteObjectStore._put`` calls it, so a caller that must refuse before any
    effect (a complete-archive import, #2914) proves exactly what the write will
    accept. Returns the raw key and the encoded metadata.
    """
    raw = _key(key)
    if type(size) is not int or not 0 <= size <= MAX_OBJECT_BYTES:
        raise StoreError('store_limit')
    if type(content_type) is not str or not 1 <= len(content_type) <= 1024:
        raise StoreError('store_content_type')
    return raw, SQLiteObjectStore._metadata({} if metadata is None else metadata)


class SQLiteDatabase:
    """Private LS1 filesystem, connection, durability and drain ownership."""

    def __init__(self, path, *, deployment_id, create=False, busy_timeout_ms=2000, readonly=False,
                 exclusive_create=False, reuse_connection=False):
        try:
            if type(deployment_id) is not str or str(UUID(deployment_id)) != deployment_id:
                raise ValueError
        except (ValueError, AttributeError):
            raise StoreError('store_deployment') from None
        if (type(create) is not bool or type(readonly) is not bool or type(exclusive_create) is not bool
                or type(reuse_connection) is not bool
                or (exclusive_create and not create) or (create and readonly)
                or type(busy_timeout_ms) is not int or not 1 <= busy_timeout_ms <= 10000):
            raise StoreError('store_configuration')
        # A read-only handle (#1434 local backup) opens an existing database with
        # `mode=ro` and skips the writable-media probe: it never writes a byte.
        self.readonly = readonly
        # OP3's process-owned operational store runs on one serialized worker.
        # Other SQLite stores keep the short-lived connection behavior.
        self._reuse_connection = reuse_connection
        self._shared_connection = None
        self._connection_lock = threading.RLock()
        self.runtime = runtime_info()
        self.path = Path(path)
        if not self.path.is_absolute() or self.path.name in {'', '.', '..', ':memory:'}:
            raise StoreError('store_path')
        try:
            if self.path.parent.resolve(strict=True) != self.path.parent:
                raise StoreError('store_path')
            _private(self.path.parent.stat(), directory=True)
            filesystem = _local_filesystem(self.path.parent)
            self._directory_identity = self.path.parent.stat()
            fresh = False
            try:
                self._identity = self.path.lstat()
            except FileNotFoundError:
                if not create:
                    raise StoreError('store_open') from None
                if filesystem == 'overlay':
                    raise StoreError('store_filesystem')
                # Only create/close a descriptor for a genuinely new file. Never
                # open/close a live database outside SQLite: close() can release
                # POSIX locks held by another SQLite connection in this process.
                try:
                    fd = os.open(self.path, os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT | os.O_EXCL, 0o600)
                except FileExistsError:
                    if exclusive_create:
                        raise StoreError('store_exists') from None
                    self._identity = self.path.lstat()
                else:
                    try:
                        self._identity = os.fstat(fd)
                    finally:
                        os.close(fd)
                    fresh = True
            else:
                if exclusive_create:
                    raise StoreError('store_exists')
            _private(self._identity)
            for suffix in ('-journal', '-wal', '-shm'):
                side = Path(str(self.path) + suffix)
                if side.exists() or side.is_symlink():
                    _private(side.lstat())
            self.deployment_id = deployment_id
            self.busy_timeout_ms = busy_timeout_ms
            self._gate = threading.Condition()
            self._active = 0
            self._closed = False
            self._pid = os.getpid()
            with self._connection() as c:
                if fresh:
                    if c.execute('PRAGMA journal_mode=DELETE').fetchone()[0] != 'delete':
                        raise StoreError('store_durability')
                    c.execute('BEGIN IMMEDIATE')
                    self._initialize(c)
                    c.commit()
                    directory = os.open(self.path.parent, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        os.fsync(directory)
                    finally:
                        os.close(directory)
                self._verify(c)
                if not readonly:
                    # A real write transaction probes writable media, also on restart.
                    c.execute('BEGIN IMMEDIATE')
                    c.execute('UPDATE identity SET deployment=deployment WHERE singleton=1')
                    c.commit()
        except StoreError:
            self._discard_shared_connection()
            raise
        except PermissionError:
            self._discard_shared_connection()
            raise StoreError('store_permissions') from None
        except (OSError, sqlite3.Error):
            self._discard_shared_connection()
            raise StoreError('store_open') from None

    def _discard_shared_connection(self):
        connection = self._shared_connection
        self._shared_connection = None
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error:
                pass

    def _initialize(self, c):
        raise NotImplementedError

    def _verify(self, c):
        raise NotImplementedError

    @contextmanager
    def _connection(self, *, deadline=None):
        guard = self._connection_lock if self._reuse_connection else nullcontext()
        c = None
        with guard:
            with self._gate:
                if self._closed or os.getpid() != self._pid:
                    raise StoreError('store_closed')
                self._active += 1
            try:
                info = self.path.lstat()
                parent = self.path.parent.stat()
                if ((info.st_dev, info.st_ino) != (self._identity.st_dev, self._identity.st_ino)
                        or (parent.st_dev, parent.st_ino) != (self._directory_identity.st_dev, self._directory_identity.st_ino)):
                    raise StoreError('store_path_changed')
                _private(info)
                _private(parent, directory=True)
                timeout_ms = self.busy_timeout_ms if deadline is None else int((deadline - time.monotonic()) * 1000)
                if timeout_ms < 1:
                    raise StoreError('store_busy')
                c = self._shared_connection if self._reuse_connection else None
                if c is None:
                    c = sqlite3.connect(self.path.as_uri() + ('?mode=ro' if self.readonly else '?mode=rw'), uri=True,
                        isolation_level=None, timeout=timeout_ms / 1000,
                        **({'check_same_thread': False} if self._reuse_connection else {}))
                    if self._reuse_connection:
                        self._shared_connection = c
                c.execute(f'PRAGMA busy_timeout={timeout_ms}')
                c.execute('PRAGMA synchronous=EXTRA')
                c.execute('PRAGMA fullfsync=ON')
                c.execute('PRAGMA mmap_size=0')
                c.execute('PRAGMA cache_size=-4096')
                if (c.execute('PRAGMA journal_mode').fetchone()[0] != 'delete'
                        or c.execute('PRAGMA synchronous').fetchone()[0] != 3
                        or c.execute('PRAGMA fullfsync').fetchone()[0] != 1):
                    raise StoreError('store_durability')
                try:
                    yield c
                except BaseException:
                    # A long-lived handle must not retain the failed caller's
                    # transaction; short-lived handles got this rollback from close().
                    if self._reuse_connection and c.in_transaction:
                        c.rollback()
                    raise
            except sqlite3.Error as error:
                code = getattr(error, 'sqlite_errorcode', 0) & 255
                label = {sqlite3.SQLITE_BUSY: 'busy', sqlite3.SQLITE_LOCKED: 'busy',
                    sqlite3.SQLITE_FULL: 'full', sqlite3.SQLITE_READONLY: 'readonly',
                    sqlite3.SQLITE_CORRUPT: 'corrupt', sqlite3.SQLITE_NOTADB: 'corrupt'}.get(code, 'io')
                raise StoreError('store_' + label) from None
            except OSError:
                raise StoreError('store_path') from None
            finally:
                try:
                    if c is not None and not self._reuse_connection:
                        c.close()  # Also rolls back any uncommitted transaction.
                finally:
                    with self._gate:
                        self._active -= 1
                        self._gate.notify_all()

    @contextmanager
    def _write_connection(self):
        if self.readonly:
            raise StoreError('store_readonly')
        # Local writer admission prevents SQLite's busy handler starving one
        # worker behind a stream of short durable transactions. This sibling
        # contains no data/index/protocol truth; the kernel releases it on crash.
        deadline = time.monotonic() + self.busy_timeout_ms / 1000
        descriptor = None
        try:
            descriptor = os.open(str(self.path) + '.writer-lock',
                os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
            _private(os.fstat(descriptor))
            while True:
                try:
                    fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise StoreError('store_busy') from None
                    time.sleep(.001)
            with self._connection(deadline=deadline) as c:
                remaining = max(1, int((deadline - time.monotonic()) * 1000))
                c.execute(f'PRAGMA busy_timeout={remaining}')
                yield c
        except OSError:
            raise StoreError('store_io') from None
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def close(self):
        with self._gate:
            self._closed = True
            while self._active:
                self._gate.wait()
        if self._reuse_connection:
            with self._connection_lock:
                self._discard_shared_connection()


class SQLiteObjectStore(SQLiteDatabase):
    """Opaque objects retain the unchanged LS1 on-disk schema and API."""

    def _initialize(self, c):
        c.execute(IDENTITY_SQL)
        c.execute(OBJECTS_SQL)
        c.execute('INSERT INTO identity VALUES (1, ?)', (self.deployment_id,))
        c.execute(f'PRAGMA application_id={APPLICATION_ID}')
        c.execute(f'PRAGMA user_version={VERSION}')

    def _verify(self, c):
        if (c.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID
                or c.execute('PRAGMA user_version').fetchone()[0] != VERSION):
            raise StoreError('store_schema')
        schema = dict(c.execute("SELECT name, sql FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'"))
        if schema != {'identity': IDENTITY_SQL, 'objects': OBJECTS_SQL}:
            raise StoreError('store_schema')
        if c.execute('SELECT singleton, deployment FROM identity').fetchall() != [(1, self.deployment_id)]:
            raise StoreError('store_deployment')
        if c.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
            raise StoreError('store_corrupt')

    def _head_value(self, key, row):
        size, content_type, metadata, revision, modified = row
        try:
            if (type(size) is not int or not 0 <= size <= MAX_OBJECT_BYTES
                    or type(metadata) is not str or len(metadata) > MAX_METADATA_BYTES
                    or type(content_type) is not str or not 1 <= len(content_type) <= 1024):
                raise ValueError
            _revision(revision)
            meta = json.loads(metadata)
            self._metadata(meta)
            stamp = datetime.fromisoformat(modified)
            if stamp.tzinfo != timezone.utc:
                raise ValueError
            return ObjectHead(key, size, content_type, MappingProxyType(meta), revision, stamp)
        except (ValueError, TypeError, StoreError):
            raise StoreError('store_corrupt') from None

    def _value(self, key, row):
        content, content_type, metadata, revision, modified, digest = row
        if type(content) is not bytes or len(content) > MAX_OBJECT_BYTES or sha256(content).hexdigest() != digest:
            raise StoreError('store_corrupt')
        head = self._head_value(key, (len(content), content_type, metadata, revision, modified))
        return ObjectValue(key, content, head.content_type, head.metadata, head.revision, head.modified)

    def head(self, key):
        raw = _key(key)
        with self._connection() as c:
            row = c.execute('SELECT length(content),content_type,metadata,revision,modified FROM objects WHERE key=?', (raw,)).fetchone()
            return None if row is None else self._head_value(key, row)

    @staticmethod
    def _metadata(value):
        if type(value) is not dict or any(type(k) is not str or type(v) is not str for k, v in value.items()):
            raise StoreError('store_metadata')
        encoded = json.dumps(value, ensure_ascii=True, sort_keys=True, separators=(',', ':'))
        if len(encoded) > MAX_METADATA_BYTES:
            raise StoreError('store_metadata')
        return encoded

    def get(self, key, *, max_bytes=MAX_OBJECT_BYTES):
        raw = _key(key)
        if type(max_bytes) is not int or not 0 <= max_bytes <= MAX_OBJECT_BYTES:
            raise StoreError('store_limit')
        with self._connection() as c:
            c.execute('BEGIN')
            size = c.execute('SELECT length(content) FROM objects WHERE key=?', (raw,)).fetchone()
            if size is None:
                return None
            if size[0] > max_bytes:
                raise StoreError('store_limit')
            row = c.execute('SELECT content,content_type,metadata,revision,modified,digest FROM objects WHERE key=?', (raw,)).fetchone()
            return self._value(key, row)

    def put(self, key, content, *, content_type='application/octet-stream', metadata=None, revision=None, absent=False):
        return self._put(key, content, content_type=content_type, metadata=metadata, revision=revision,
                         absent=absent, new_revision='"' + uuid4().hex + '"')

    def _restore_create(self, key, content, *, content_type, metadata, sealed_revision):
        """Create one sealed object in a fresh restore staging store, preserving its revision."""
        _revision(sealed_revision)
        return self._put(key, content, content_type=content_type, metadata=metadata, revision=None,
                         absent=True, new_revision=sealed_revision)

    def _put(self, key, content, *, content_type, metadata, revision, absent, new_revision):
        raw, encoded = check_write(key, len(content) if type(content) is bytes else -1, content_type, metadata)
        if type(absent) is not bool or (absent and revision is not None):
            raise StoreError('store_condition')
        if revision is not None:
            _revision(revision)
        values = (content, content_type, encoded,
            new_revision, datetime.now(timezone.utc).isoformat(), sha256(content).hexdigest())
        with self._write_connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if absent:
                changed = c.execute('INSERT INTO objects VALUES (?,?,?,?,?,?,?) ON CONFLICT(key) DO NOTHING', (raw, *values)).rowcount
            elif revision is not None:
                changed = c.execute('UPDATE objects SET content=?,content_type=?,metadata=?,revision=?,modified=?,digest=? WHERE key=? AND revision=?', (*values, raw, revision)).rowcount
            else:
                changed = c.execute('INSERT INTO objects VALUES (?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET content=excluded.content,content_type=excluded.content_type,metadata=excluded.metadata,revision=excluded.revision,modified=excluded.modified,digest=excluded.digest', (raw, *values)).rowcount
            if changed != 1:
                raise ConditionFailed('store_condition_failed')
            c.commit()
        return values[3]

    def delete(self, key, *, revision=None):
        raw = _key(key)
        if revision is not None:
            _revision(revision)
        with self._write_connection() as c:
            c.execute('BEGIN IMMEDIATE')
            changed = c.execute('DELETE FROM objects WHERE key=?' + (' AND revision=?' if revision is not None else ''),
                (raw, revision) if revision is not None else (raw,)).rowcount
            if revision is not None and changed != 1:
                raise ConditionFailed('store_condition_failed')
            c.commit()

    def copy(self, source, destination):
        src, dst = _key(source), _key(destination)
        revision = '"' + uuid4().hex + '"'
        with self._write_connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row = c.execute('SELECT content,content_type,metadata,revision,modified,digest FROM objects WHERE key=?', (src,)).fetchone()
            if row is None:
                raise ObjectMissing('store_missing')
            self._value(source, row)
            c.execute('INSERT INTO objects VALUES (?,?,?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET content=excluded.content,content_type=excluded.content_type,metadata=excluded.metadata,revision=excluded.revision,modified=excluded.modified,digest=excluded.digest',
                (dst, row[0], row[1], row[2], revision, datetime.now(timezone.utc).isoformat(), row[5]))
            c.commit()
        return revision

    def inventory_page(self, prefix='', *, after='', limit=1000):
        """Up to `limit` objects under `prefix` after `after`, byte-lexical order, one read transaction.

        Unlike `list_page` this returns each object's revision and stored SHA-256,
        so a consumer can bind later reads to the listed revision (#1434).
        """
        lower, start = _key(prefix, empty=True), _key(after, empty=True)
        end = _upper(lower)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise StoreError('store_inventory')
        query = 'SELECT key,length(content),content_type,metadata,revision,modified,digest FROM objects WHERE key>=? AND key>?'
        args = [lower, start]
        if end is not None:
            query += ' AND key<?'
            args.append(end)
        rows = []
        with self._connection() as c:
            c.execute('BEGIN')
            for raw, size, content_type, metadata, revision, modified, digest in c.execute(
                    query + ' ORDER BY key LIMIT ?', (*args, limit + 1)):
                try:
                    key = raw.decode('utf8')
                    _key(key)
                    if type(digest) is not str or len(digest) != 64:
                        raise ValueError
                except (ValueError, TypeError, AttributeError, UnicodeError, StoreError):
                    raise StoreError('store_corrupt') from None
                head = self._head_value(key, (size, content_type, metadata, revision, modified))
                rows.append(ObjectRevision(key, head.size, head.content_type, head.metadata, head.revision,
                                           head.modified, digest))
        return tuple(rows[:limit]), len(rows) > limit

    def read_range(self, key, *, offset, length, revision):
        """`length` bytes at `offset` of `key` only while its revision is `revision`; None otherwise."""
        raw = _key(key)
        _revision(revision)
        if (type(offset) is not int or type(length) is not int or offset < 0 or length < 0
                or offset + length > MAX_OBJECT_BYTES):
            raise StoreError('store_limit')
        with self._connection() as c:
            c.execute('BEGIN')
            row = c.execute('SELECT substr(content,?,?),length(content) FROM objects WHERE key=? AND revision=?',
                            (offset + 1, length, raw, revision)).fetchone()
        if row is None:
            return None
        data, size = row
        if type(data) is not bytes or offset + length > size or len(data) != length:
            raise StoreError('store_limit')
        return data

    def list_page(self, prefix='', *, limit=1000, after='', cursor=None, delimiter=''):
        lower = _key(prefix, empty=True)
        end = _upper(lower)
        start = _key(after, empty=True)
        delim = _key(delimiter, empty=True)
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise StoreError('store_inventory')
        binding = sha256(json.dumps([prefix, delimiter], ensure_ascii=True, separators=(',', ':')).encode('ascii')).hexdigest()
        inclusive = False
        if cursor is not None:
            try:
                if type(cursor) is not str or len(cursor) > 4096:
                    raise ValueError
                value = json.loads(cursor)
                if (type(value) is not list or len(value) != 4 or value[0] != binding
                        or type(value[2]) is not bool or value[3] != 2):
                    raise ValueError
                start = bytes.fromhex(value[1])
                if (len(start) > 1025 or start < lower or (end is not None and start > end)
                        or type(value[3]) is not int):
                    raise ValueError
                inclusive = value[2]
            except (ValueError, TypeError):
                raise StoreError('store_cursor') from None
        rows = []
        with self._connection() as c:
            c.execute('BEGIN')
            while len(rows) <= limit:
                query = 'SELECT key,length(content),modified,revision FROM objects WHERE key>=?'
                args = [lower]
                if end is not None:
                    query += ' AND key<?'; args.append(end)
                if start:
                    query += ' AND key' + ('>=?' if inclusive else '>?'); args.append(start)
                found = c.execute(query + ' ORDER BY key LIMIT 1', args).fetchone()
                if found is None:
                    break
                raw, size, modified, revision = found
                try:
                    key = raw.decode('utf8')
                    _key(key)
                    stamp = datetime.fromisoformat(modified)
                    if type(size) is not int or not 0 <= size <= MAX_OBJECT_BYTES or stamp.tzinfo != timezone.utc:
                        raise ValueError
                except (ValueError, TypeError, AttributeError, UnicodeError, StoreError):
                    raise StoreError('store_corrupt') from None
                position = raw.find(delim, len(lower)) if delim else -1
                if position >= 0:
                    group = raw[:position + len(delim)]
                    rows.append(ObjectEntry(group.decode('utf8'), 0, None, True))
                    start, inclusive = _upper(group), True
                    if start is None:
                        break
                else:
                    rows.append(ObjectEntry(key, size, stamp, revision=_revision(revision)))
                    start, inclusive = raw, False
                if len(rows) == limit:
                    next_position = (start, inclusive)
        if len(rows) <= limit:
            return tuple(rows), None
        start, inclusive = next_position
        return tuple(rows[:limit]), json.dumps([binding, start.hex(), inclusive, 2], separators=(',', ':'))
