"""psycopg3 AsyncConnection backend, with a bridge for the A1 callback protocol.

Use aread/atransact from asyncio callers. All driver IO runs on the owned loop;
transaction callbacks run on the calling thread and use isolated transactions.
"""
import asyncio
from contextlib import contextmanager
from importlib.resources import files
import re
from threading import Condition, Thread
from uuid import uuid4

from .protocol import AUTHORITY_SCHEMA_VERSION, StoreError
from .repository import Repository
from .sqlite import reference


class _Row(dict):
    def __getitem__(self, key):
        return tuple(self.values())[key] if type(key) is int else super().__getitem__(key)

    def __iter__(self):
        return iter(self.values())


class _Result:
    def __init__(self, rows):
        self.rows = iter(rows)

    def fetchone(self):
        return next(self.rows, None)

    def fetchall(self):
        return list(self.rows)

    def __iter__(self):
        return self.rows


class _Connection:
    def __init__(self, store, raw):
        self.store, self.raw = store, raw

    def execute(self, sql, params=()):
        async def run():
            cursor = await self.raw.execute(sql.replace('?', '%s'), params or None, prepare=False)
            return _Result([_Row(r) for r in await cursor.fetchall()] if cursor.description else [])
        return self.store._wait(run())


class PostgresAuthority(Repository):
    dialect = 'postgres'

    def __init__(self, dsn, deployment_id, *, schema='hivemind_authority', pg_dump=('pg_dump',),
                 verification_checkpoint=None, _migration_version=None):
        import psycopg
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool
        if (type(schema) is not str or not re.fullmatch('[a-z][a-z0-9_]{0,62}', schema)
                or schema.startswith('pg_') or schema == 'information_schema'):
            raise StoreError('input')
        self._dsn, self.schema, self.pg_dump = dsn, schema, tuple(pg_dump)
        self._driver, self._row_factory = psycopg, dict_row
        from .schema import schema_ddl
        from .sqlite import DDL
        version = AUTHORITY_SCHEMA_VERSION if _migration_version is None else _migration_version
        _, (columns, keys) = reference(schema_ddl(DDL, version))
        self._setup(deployment_id, columns, keys, version)
        if verification_checkpoint is not None:
            from pathlib import Path
            self._checkpoint_path = Path(verification_checkpoint).absolute()
        self._lifecycle, self._inflight, self._closing, self._closed = Condition(), 0, False, False
        self._read_pool = AsyncConnectionPool(
            dsn, kwargs=dict(autocommit=True, row_factory=dict_row, connect_timeout=5),
            min_size=0, max_size=4, timeout=5, open=False,
            # Release failed growth promptly so a new read can reconnect on demand.
            reconnect_timeout=1,
            check=AsyncConnectionPool.check_connection, reset=self._reset_reader,
        )
        self._loop = asyncio.new_event_loop()
        self._thread = Thread(target=self._loop.run_forever, daemon=True)
        self._thread.start()
        try:
            self._wait(self._read_pool.open())
            if _migration_version is not None:
                # A stopped store must pass replay before even the temporary schema comparison.
                with self._session() as db:
                    row = db.execute('SELECT schema_version FROM deployment WHERE singleton=1').fetchone()
                    if not row or row[0] != version:
                        raise StoreError('schema_mismatch')
                    self._migration_tip = self.store_version, self._verify_current(full=True)
            self._initialize()
            if _migration_version is None:
                self.verify_audit()
        except BaseException:
            self.close()
            raise

    def _wait(self, coroutine):
        return asyncio.run_coroutine_threadsafe(coroutine, self._loop).result()

    @staticmethod
    async def _reset_reader(raw):
        # Clear session state before a connection serves a different callback.
        await raw.execute('DISCARD ALL', prepare=False)

    @contextmanager
    def _raw(self, *, pooled=False):
        with self._lifecycle:
            if self._closing:
                raise StoreError('conflict')
            self._inflight += 1
        try:
            with self._active_raw(pooled=pooled) as db:
                yield db
        finally:
            with self._lifecycle:
                self._inflight -= 1
                self._lifecycle.notify_all()

    @contextmanager
    def _active_raw(self, *, pooled):
        try:
            if pooled:
                raw = self._wait(self._read_pool.getconn())
            else:
                raw = self._wait(self._driver.AsyncConnection.connect(
                    self._dsn, autocommit=True, row_factory=self._row_factory, connect_timeout=5,
                ))
        except self._driver.Error:
            raise StoreError('conflict') from None
        try:
            yield _Connection(self, raw)
        except self._driver.Error as exc:
            code = 'conflict' if not exc.sqlstate or exc.sqlstate in ('40001','40P01','55P03') else 'constraint'
            raise StoreError(code) from None
        finally:
            if pooled:
                self._wait(self._read_pool.putconn(raw))
            else:
                self._wait(raw.close())

    def _initialize(self):
        from .schema import schema_ddl
        ddl = schema_ddl(files('hivemind_authority').joinpath('ddl/postgres.sql').read_text(), self.schema_version)
        with self._raw() as db:
            db.execute('BEGIN')
            try:
                # Also serializes concurrent first open before the deployment row exists.
                db.execute('SELECT pg_advisory_xact_lock(hashtext(?))', (self.schema,))
                db.execute(f'CREATE SCHEMA IF NOT EXISTS {self.schema}')
                db.execute(f'SET LOCAL search_path TO {self.schema},pg_catalog')
                if db.execute("SELECT to_regclass('deployment')").fetchone()[0] is None:
                    if self.schema_version != AUTHORITY_SCHEMA_VERSION:
                        raise StoreError('schema_mismatch')
                    db.execute(ddl)
                    db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,?,?,0)', (self._deployment_id, self.schema_version))
                # Compare all columns, defaults, constraints and triggers against pristine DDL.
                expected = 'authority_expected_' + uuid4().hex
                db.execute(f'CREATE SCHEMA {expected}')
                db.execute(f'SET LOCAL search_path TO {expected},pg_catalog')
                db.execute(ddl)
                if self._signature(db, self.schema) != self._signature(db, expected):
                    raise StoreError('schema_mismatch')
                db.execute(f'DROP SCHEMA {expected} CASCADE')
                db.execute('COMMIT')
            except BaseException:
                db.execute('ROLLBACK')
                raise

    @staticmethod
    def _signature(db, namespace):
        columns = db.execute("SELECT table_name,column_name,data_type,is_nullable,column_default,is_identity,collation_schema,collation_name "
            "FROM information_schema.columns WHERE table_schema=? ORDER BY table_name,ordinal_position", (namespace,)).fetchall()
        constraints = db.execute("SELECT c.relname,pg_get_constraintdef(k.oid) AS definition FROM pg_constraint k "
            "JOIN pg_class c ON c.oid=k.conrelid JOIN pg_namespace n ON n.oid=c.relnamespace "
            "WHERE n.nspname=? ORDER BY c.relname,pg_get_constraintdef(k.oid)", (namespace,)).fetchall()
        triggers = db.execute("SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid "
            "JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname=? AND NOT t.tgisinternal", (namespace,)).fetchone()[0]
        indexes = db.execute("SELECT indexname,indexdef FROM pg_indexes WHERE schemaname=? ORDER BY indexname", (namespace,)).fetchall()
        return str((columns, constraints, triggers, indexes)).replace(namespace + '.', '')

    @contextmanager
    def _connection(self, write=False):
        with self._raw(pooled=not write) as db:
            db.execute('BEGIN ISOLATION LEVEL READ COMMITTED' if write else 'BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY')
            try:
                db.execute(f'SET LOCAL search_path TO {self.schema},pg_catalog')
                db.execute("SET LOCAL lock_timeout='5s'")
                if write:
                    db.execute('SELECT singleton FROM deployment WHERE singleton=1 FOR UPDATE')
                yield db
                db.execute('COMMIT')
            except BaseException:
                db.execute('ROLLBACK')
                raise

    @contextmanager
    def _export_lock(self):
        with self._raw() as db:
            if not db.execute('SELECT pg_try_advisory_lock(hashtext(?))', (self.schema+'.export',)).fetchone()[0]:
                raise StoreError('conflict')
            try:
                yield
            finally:
                db.execute('SELECT pg_advisory_unlock(hashtext(?))', (self.schema+'.export',))

    def close(self):
        if self._context.get() is not None:
            raise StoreError('conflict')
        with self._lifecycle:
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                pass
            else:
                if self._inflight or self._closing and not self._closed:
                    raise StoreError('conflict')
            if self._closing:
                while not self._closed:
                    self._lifecycle.wait()
                return
            self._closing = True
            self._lifecycle.notify_all()
            while self._inflight:
                self._lifecycle.wait()
        try:
            try:
                self._wait(self._read_pool.close())
            finally:
                self._loop.call_soon_threadsafe(self._loop.stop)
                self._thread.join()
                self._loop.close()
        finally:
            with self._lifecycle:
                self._closed = True
                self._lifecycle.notify_all()

    async def aclose(self):
        task = asyncio.create_task(asyncio.to_thread(self.close))
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise
