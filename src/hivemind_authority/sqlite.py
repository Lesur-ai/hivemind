"""SQLite authority: STRICT schema, WAL readers and durable serialized writers."""
from contextlib import closing, contextmanager
from hashlib import sha256
from importlib.resources import files
from pathlib import Path
from types import MappingProxyType
from threading import RLock
from weakref import finalize
import fcntl
import os
import sqlite3

from .audit import encode
from .protocol import AUTHORITY_SCHEMA_VERSION, StoreError
from .repository import Repository


DDL = files('hivemind_authority').joinpath('ddl/sqlite.sql').read_text()


def schema(db):
    return sha256(encode([tuple(r) for r in db.execute('SELECT name,sql FROM sqlite_master ORDER BY name')])).hexdigest()


def metadata(db):
    columns, keys = {}, {}
    for (table,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('deployment','audit_events')"):
        fields = db.execute(f'PRAGMA table_info({table})').fetchall()
        columns[table] = {r['name']: int if r['type'] == 'INTEGER' else str for r in fields}
        keys[table] = tuple(r['name'] for r in sorted(fields, key=lambda r: r['pk']) if r['pk'])
    return columns, keys


def reference(ddl=DDL):
    with closing(sqlite3.connect(':memory:')) as db:
        db.row_factory = sqlite3.Row
        db.executescript(ddl)
        return schema(db), metadata(db)


class SQLiteAuthority(Repository):
    dialect = 'sqlite'

    def __init__(self, path, deployment_id, *, verification_checkpoint=None, _migration_version=None):
        from .schema import schema_ddl
        self.path = Path(path).absolute()
        self._keeper_gate, self._keeper, self._closed = RLock(), None, False
        version = AUTHORITY_SCHEMA_VERSION if _migration_version is None else _migration_version
        ddl = schema_ddl(DDL, version)
        expected, (columns, keys) = reference(ddl)
        self._setup(deployment_id, columns, keys, version)
        if verification_checkpoint is not None:
            self._checkpoint_path = Path(verification_checkpoint).absolute()
        self._schema = expected
        if _migration_version is not None:
            # Refuse a damaged source before even switching its journal mode.
            from .snapshot import _view
            with closing(sqlite3.connect(self.path.as_uri() + '?mode=ro', uri=True)) as db:
                db.row_factory = sqlite3.Row
                db.execute('BEGIN')
                if schema(db) != expected:
                    raise StoreError('schema_mismatch')
                with _view(self, db):
                    self._migration_tip = self.store_version, self._verify_current(full=True)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._file_lock(True, initializing=True), self._maintenance():
            fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
            os.close(fd)
            with self._open() as db:
                tables = db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                if not tables:
                    if _migration_version is not None:
                        raise StoreError('schema_mismatch')
                    db.executescript('BEGIN IMMEDIATE;\n' + DDL)
                    db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,?,?,0)', (deployment_id, version))
                    db.commit()
                if schema(db) != expected:
                    raise StoreError('schema_mismatch')
                if (db.execute('PRAGMA quick_check').fetchone()[0] != 'ok'
                        or db.execute('PRAGMA foreign_key_check').fetchone()):
                    raise StoreError('audit')
                db.execute('PRAGMA journal_mode=WAL')
        try:
            self._resume_keeper()
            if _migration_version is None:
                self.verify_audit()
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _release_keeper(db, fd):
        try:
            db.close()
        finally:
            os.close(fd)

    def _resume_keeper(self):
        fd = os.open(str(self.path)+'.lock',os.O_CREAT | os.O_RDWR,0o600)
        db = None
        try:
            fcntl.flock(fd,fcntl.LOCK_SH)
            db = self._connect()
            db.execute('SELECT singleton FROM deployment').fetchone()
            self._observer = db
            self._observer_generation = object()
            self._keeper = finalize(self,self._release_keeper,db,fd)
        except BaseException:
            if db is not None:
                db.close()
            os.close(fd)
            raise

    def _suspend_keeper(self):
        self._observer = None
        if self._keeper is not None:
            self._keeper()
            self._keeper = None

    def snapshot_token(self):
        """Observe every external commit without opening a fresh connection.

        The keeper never writes: even this instance's transactions use other
        connections, so SQLite's data_version sees their commits too. Its
        maintenance lease prevents replacement underneath this observation.
        """
        with self._keeper_gate:
            if self._closed or self._observer is None:
                raise StoreError('conflict')
            try:
                return (self._observer_generation,
                        self._observer.execute('PRAGMA data_version').fetchone()[0])
            except sqlite3.Error:
                raise StoreError('audit') from None

    @contextmanager
    def _file_lock(self, exclusive=False, *, initializing=False):
        fd = os.open(str(self.path) + ('.init.lock' if initializing else '.lock'), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
                fcntl.flock(fd,mode | (fcntl.LOCK_NB if exclusive and not initializing else 0))
            except BlockingIOError:
                raise StoreError('conflict') from None
            yield
        finally:
            os.close(fd)

    @contextmanager
    def _maintenance(self, exclusive=False):
        if not exclusive:
            with self._file_lock():
                yield
            return
        with self._keeper_gate:
            self._suspend_keeper()
            try:
                with self._file_lock(True):
                    yield
            finally:
                if not self._closed:
                    self._resume_keeper()

    def _connect(self):
        if self._closed:
            raise StoreError('conflict')
        db = sqlite3.connect(self.path, isolation_level=None, timeout=5, check_same_thread=False)
        db.row_factory = sqlite3.Row
        try:
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA synchronous=FULL')
            return db
        except BaseException:
            db.close()
            raise

    @contextmanager
    def _open(self):
        db = self._connect()
        try:
            yield db
        finally:
            db.close()

    def _immutable_rows(self, sql, params):
        cursor = self._db.execute(sql,params)
        columns = tuple(r[0] for r in cursor.description)
        cursor.row_factory = lambda c,values: MappingProxyType(dict(zip(columns,values)))
        return tuple(cursor)

    @contextmanager
    def _connection(self, write=False):
        with self._maintenance(), self._open() as db:
            try:
                db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                if not write:
                    db.execute('PRAGMA query_only=ON')
                yield db
                db.commit()
            except sqlite3.Error as exc:
                db.rollback()
                code = 'conflict' if exc.sqlite_errorcode in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) else 'constraint'
                raise StoreError(code) from None
            except BaseException:
                db.rollback()
                raise

    @contextmanager
    def _export_lock(self):
        fd = os.open(str(self.path) + '.export.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StoreError('conflict') from None
            yield
        finally:
            os.close(fd)

    def close(self):
        """Release the idle WAL connection and its maintenance lease; reject new calls."""
        with self._keeper_gate:
            self._closed = True
            self._suspend_keeper()
