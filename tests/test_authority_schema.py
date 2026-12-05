"""Read-only schema preflight; real migrations still require the backend."""
import os
import sqlite3
from uuid import uuid4

import pytest

from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION

DEPLOYMENT = '00000000-0000-0000-0000-000000000001'


def test_configured_store_opens_existing_sqlite_without_creating_missing(tmp_path):
    from types import SimpleNamespace
    from hivemind_authority.schema import SchemaError, open_configured
    from hivemind_authority.sqlite import SQLiteAuthority
    path = tmp_path / 'authority.sqlite'
    settings = SimpleNamespace(authority_backend='sqlite', authority_store_path=str(path),
                               authority_postgres_dsn_file=None, authority_postgres_schema='hivemind_authority')
    with pytest.raises(SchemaError, match='^authority_schema_unavailable$'):
        open_configured(settings)
    assert not path.exists()
    original = SQLiteAuthority(path, DEPLOYMENT)
    original.close()
    opened = open_configured(settings)
    assert opened.deployment_id == DEPLOYMENT and opened.store_version == 0
    # #3433: only this Core path gets a verification checkpoint, beside the store.
    assert opened._checkpoint_path == tmp_path / 'authority.sqlite.verified.json'
    opened.close()
    assert SQLiteAuthority(path, DEPLOYMENT)._checkpoint_path is None


@pytest.mark.parametrize('backend,store_path,schema_name', [
    ('sqlite', 'relative/authority.sqlite', 'authority'), ('sqlite', '', 'authority'),
    ('postgres', None, 'authority'), ('postgres', '/data/authority.sqlite', 'Bad-Schema'), ('other', '/data/a', 'a')])
def test_checkpoint_path_is_absent_without_a_safe_location(backend, store_path, schema_name):
    from types import SimpleNamespace
    from hivemind_authority.schema import checkpoint_path
    settings = SimpleNamespace(authority_backend=backend, authority_store_path=store_path,
                               authority_postgres_schema=schema_name)
    assert checkpoint_path(settings) is None


def test_configured_postgres_requires_private_nonsymlink_dsn(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from hivemind_authority import schema
    secret = tmp_path / 'dsn'
    secret.write_text('synthetic-test-dsn')
    secret.chmod(0o600)
    settings = SimpleNamespace(authority_backend='postgres', authority_postgres_dsn_file=str(secret),
                               authority_postgres_schema='authority')
    observed = []
    marker = object()
    def open_postgres(dsn, selected, *, supported_version, verification_checkpoint):
        observed.append((dsn, selected, supported_version, verification_checkpoint))
        return marker
    monkeypatch.setattr(schema, 'open_postgres', open_postgres)
    assert schema.open_configured(settings) is marker
    assert observed == [('synthetic-test-dsn', 'authority', AUTHORITY_SCHEMA_VERSION, None)]
    # #3433: Core's data volume, named by AUTHORITY_STORE_PATH, holds the checkpoint.
    settings.authority_store_path = str(tmp_path / 'authority.sqlite')
    assert schema.open_configured(settings) is marker
    assert observed.pop() == ('synthetic-test-dsn', 'authority', AUTHORITY_SCHEMA_VERSION,
                              tmp_path / 'authority-postgres-authority.verified.json')
    secret.chmod(0o644)
    with pytest.raises(schema.SchemaError, match='^authority_schema_input$'):
        schema.open_configured(settings)
    secret.chmod(0o600)
    link = tmp_path / 'link'
    link.symlink_to(secret)
    settings.authority_postgres_dsn_file = str(link)
    with pytest.raises(schema.SchemaError, match='^authority_schema_input$'):
        schema.open_configured(settings)
    assert len(observed) == 1


def test_registered_synthetic_schema_migration_is_explicit_atomic_and_audited(tmp_path, monkeypatch, capsys):
    import json
    from contextlib import contextmanager
    from hivemind_authority.audit import AUDIT_COLUMNS, AuditOperations, verify_chain
    from hivemind_authority import schema
    from live_mem.core.maintenance_cli import authority_main
    path = tmp_path / 'synthetic.sqlite'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE deployment (singleton INTEGER PRIMARY KEY, deployment_id TEXT, schema_version INTEGER, '
                   'store_version INTEGER, audit_anchor_seq INTEGER DEFAULT 0, audit_anchor_hash TEXT DEFAULT "")')
        db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,?,1,0)', (DEPLOYMENT,))
        db.execute('CREATE TABLE audit_events (' + ','.join(name + (' INTEGER' if name == 'seq' else ' TEXT') for name in AUDIT_COLUMNS) + ')')
    class Synthetic(AuditOperations):
        def __init__(self, target, deployment):
            self._db = sqlite3.connect(target)
            self._db.row_factory = sqlite3.Row
            self._deployment_id, self._pending = deployment, {}
        @property
        def store_version(self):
            return self._db.execute('SELECT store_version FROM deployment').fetchone()[0]
        @contextmanager
        def _session(self, write=False):
            try:
                self._db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
                yield self._db
                self._db.commit()
            except BaseException:
                self._db.rollback()
                raise
        def verify_audit(self):
            return verify_chain(self._deployment_id, (dict(row) for row in self._db.execute('SELECT * FROM audit_events ORDER BY seq')))[0]
        _verify_current = verify_audit
        def close(self):
            self._db.close()
    def migrate(db):
        db.execute('CREATE TABLE added_by_v2 (value TEXT)')
        db.execute('UPDATE deployment SET schema_version=2 WHERE singleton=1')
    def verify(db):
        return db.execute("SELECT 1 FROM sqlite_master WHERE name='added_by_v2'").fetchone() is not None
    def snapshot(store, directory):
        directory.mkdir()
        with sqlite3.connect(directory / 'before.sqlite') as destination:
            store._db.backup(destination)
    def failing(db):
        migrate(db)
        raise RuntimeError('synthetic interrupted migration')
    monkeypatch.setattr(schema, 'SQLITE_MIGRATIONS', {})
    with pytest.raises(schema.SchemaError, match='^authority_schema_migration_required$'):
        schema.migrate_sqlite(path, 2, at='2026-11-03T00:00:00.000000Z',
                              event_id='00000000-0000-4000-8000-000000000101', snapshot_directory=tmp_path / 'none')
    assert not (tmp_path / 'none').exists()
    monkeypatch.setattr(schema, 'SQLITE_MIGRATIONS', {(1, 2): schema.SQLiteMigration(Synthetic, failing, verify, snapshot)})
    with pytest.raises(RuntimeError):
        schema.migrate_sqlite(path, 2, at='2026-11-03T00:00:00.000000Z',
                              event_id='00000000-0000-4000-8000-000000000101', snapshot_directory=tmp_path / 'failed')
    assert schema.inspect_sqlite(path, supported_version=1).schema_version == 1
    with sqlite3.connect(path) as db:
        assert db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 0
        assert db.execute("SELECT 1 FROM sqlite_master WHERE name='added_by_v2'").fetchone() is None
    monkeypatch.setattr(schema, 'SQLITE_MIGRATIONS', {(1, 2): schema.SQLiteMigration(Synthetic, migrate, verify, snapshot)})
    with pytest.raises(schema.SchemaError, match='^authority_schema_migration_required$'):
        schema.inspect_sqlite(path, supported_version=2)
    authority_main(['migrate', '--store-path', str(path), '--to-version', '2', '--confirm-core-stopped',
                    '--output-directory', str(tmp_path / 'snapshot')])
    assert json.loads(capsys.readouterr().out)['status'] == 'ok'
    assert schema.inspect_sqlite(path, supported_version=2).schema_version == 2
    assert schema.inspect_sqlite(tmp_path / 'snapshot' / 'before.sqlite', supported_version=1).schema_version == 1
    with pytest.raises(schema.SchemaError, match='^authority_schema_newer$'):
        schema.inspect_sqlite(path, supported_version=1)
    with sqlite3.connect(path) as db:
        row = db.execute('SELECT action,detail FROM audit_events').fetchone()
        assert row[0] == 'authority.migrate' and json.loads(row[1]) == {'from_version': 1, 'to_version': 2}
        db.row_factory = sqlite3.Row
        assert verify_chain(DEPLOYMENT, (dict(row) for row in db.execute('SELECT * FROM audit_events')))[1] == 1
    with pytest.raises(SystemExit) as refusal:
        authority_main(['migrate', '--postgres-dsn-file', str(tmp_path / 'missing-dsn'), '--to-version', '2',
                        '--confirm-core-stopped', '--output-directory', str(tmp_path / 'pg-snapshot')])
    assert refusal.value.code != 0
    assert 'maintenance_refused' in capsys.readouterr().err
    assert not (tmp_path / 'pg-snapshot').exists()


def make_v1(path):
    from hivemind_authority.schema import schema_v1_ddl
    from hivemind_authority.sqlite import DDL, SQLiteAuthority
    with sqlite3.connect(path) as db:
        db.executescript(schema_v1_ddl(DDL))
        db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,?,1,0)',
                   (DEPLOYMENT,))
    return SQLiteAuthority(path, DEPLOYMENT, _migration_version=1)


def test_sqlite_v2_upgrade_preserves_authority_and_chain(tmp_path):
    from hivemind_authority.protocol import Audit
    from hivemind_authority.schema import SchemaError, migrate_sqlite, open_sqlite
    from hivemind_authority.snapshot import read_snapshot
    from hivemind_authority.sqlite import SQLiteAuthority
    at = '2026-11-03T00:00:00.000000Z'
    tenant = dict(tenant_id='tenant', name='Existing', status='active')
    event = '00000000-0000-4000-8000-000000000102'
    path = tmp_path / 'authority.sqlite'
    store = make_v1(path)
    store.transact(None, 0, Audit(event, at, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                                 'setup', 'deployment', DEPLOYMENT, 'success'),
                   lambda q: q.put('tenants', tenant))
    tail = store.verify_audit()
    store.close()

    with pytest.raises(SchemaError, match='^authority_schema_migration_required$'):
        open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    migration_event = '00000000-0000-4000-8000-000000000103'
    snapshots = tmp_path / 'before'
    assert migrate_sqlite(path, 2, at=at, event_id=migration_event, snapshot_directory=snapshots) == (1, 2)
    before = read_snapshot(next(snapshots.glob('*.sqlite')))
    assert (before.schema_version, before.store_version) == (1, 1)
    with pytest.raises(SchemaError, match='^authority_schema_newer$'):
        open_sqlite(path, supported_version=1)
    assert migrate_sqlite(path, 3, at=at, event_id=str(uuid4()), snapshot_directory=snapshots) == (2, 3)
    assert migrate_sqlite(path, 4, at=at, event_id=str(uuid4()), snapshot_directory=snapshots) == (3, 4)
    assert migrate_sqlite(path, 5, at=at, event_id=str(uuid4()), snapshot_directory=snapshots) == (4, 5)

    current = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    restored = SQLiteAuthority(tmp_path / 'restored.sqlite', DEPLOYMENT)
    try:
        assert current.store_version == 5
        assert current.read(None, lambda q: q.get('tenants', ('tenant',))) == tenant
        assert current.read('tenant', lambda q: q.scan('claude_tenant_trust')) == ()
        assert current.read('tenant', lambda q: q.scan('claude_provisioned_users')) == ()
        assert current.read('tenant', lambda q: q.scan('claude_tenant_domains')) == ()
        assert current.read(None, lambda q: q.audit_event(migration_event))['prev_hash'] == tail
        restored.restore(current.snapshot())
        assert restored.verify_audit() == current.verify_audit()
    finally:
        restored.close()
        current.close()


def test_postgres_v2_upgrade_preserves_authority_and_chain(tmp_path):
    from importlib.resources import files
    from hivemind_authority.postgres import PostgresAuthority
    from hivemind_authority.protocol import Audit
    from hivemind_authority.schema import SchemaError, migrate_postgres, open_postgres, schema_v1_ddl
    from hivemind_authority.snapshot import read_snapshot

    dsn = os.environ.get('AUTHORITY_POSTGRES_DSN')
    if not dsn:
        pytest.skip('PostgreSQL16 service proof: set AUTHORITY_POSTGRES_DSN')
    from psycopg import connect
    schema = 'authority_test_' + uuid4().hex
    restored_schema = schema + '_restore'
    ddl = files('hivemind_authority').joinpath('ddl/postgres.sql').read_text()
    at = '2026-11-03T00:00:00.000000Z'
    tenant = dict(tenant_id='tenant', name='Existing', status='active')
    with connect(dsn) as db:
        db.execute(f'CREATE SCHEMA {schema}')
        db.execute(f'SET LOCAL search_path TO {schema},pg_catalog')
        db.execute(schema_v1_ddl(ddl))
        db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,%s,1,0)',
                   (DEPLOYMENT,))
    try:
        old = PostgresAuthority(dsn, DEPLOYMENT, schema=schema, _migration_version=1)
        try:
            old.transact(None, 0, Audit(str(uuid4()), at, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                                       'setup', 'deployment', DEPLOYMENT, 'success'),
                         lambda q: q.put('tenants', tenant))
            tail = old.verify_audit()
        finally:
            old.close()
        migration_event = str(uuid4())
        snapshots = tmp_path / 'before'
        assert migrate_postgres(dsn, schema, 2, at=at, event_id=migration_event,
                                snapshot_directory=snapshots) == (1, 2)
        before = read_snapshot(next(snapshots.glob('*.pgsnapshot')))
        assert (before.schema_version, before.store_version) == (1, 1)
        with pytest.raises(SchemaError, match='^authority_schema_newer$'):
            open_postgres(dsn, schema, supported_version=1)
        assert migrate_postgres(dsn, schema, 3, at=at, event_id=str(uuid4()),
                                snapshot_directory=snapshots) == (2, 3)
        assert migrate_postgres(dsn, schema, 4, at=at, event_id=str(uuid4()),
                                snapshot_directory=snapshots) == (3, 4)
        assert migrate_postgres(dsn, schema, 5, at=at, event_id=str(uuid4()),
                                snapshot_directory=snapshots) == (4, 5)
        current = open_postgres(dsn, schema, supported_version=AUTHORITY_SCHEMA_VERSION)
        restored = PostgresAuthority(dsn, DEPLOYMENT, schema=restored_schema)
        try:
            assert current.read(None, lambda q: q.get('tenants', ('tenant',))) == tenant
            assert current.read('tenant', lambda q: q.scan('claude_tenant_trust')) == ()
            assert current.read('tenant', lambda q: q.scan('claude_provisioned_users')) == ()
            assert current.read('tenant', lambda q: q.scan('claude_tenant_domains')) == ()
            assert current.read(None, lambda q: q.audit_event(migration_event))['prev_hash'] == tail
            restored.restore(current.snapshot())
            assert restored.verify_audit() == current.verify_audit()
        finally:
            restored.close()
            current.close()
    finally:
        with connect(dsn) as db:
            db.execute(f'DROP SCHEMA IF EXISTS {schema} CASCADE')
            db.execute(f'DROP SCHEMA IF EXISTS {restored_schema} CASCADE')


def test_sqlite_preflight_refuses_newer_or_unmigrated_schema(tmp_path):
    from hivemind_authority.schema import SchemaError, inspect_sqlite
    path = tmp_path / 'authority.sqlite'
    make_v1(path).close()
    info = inspect_sqlite(path, supported_version=1)
    assert (info.deployment_id, info.schema_version) == (DEPLOYMENT, 1)
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA ignore_check_constraints=ON')
        db.execute('UPDATE deployment SET schema_version=2')
    newer_bytes = path.read_bytes()
    with pytest.raises(SchemaError, match='^authority_schema_newer$'):
        inspect_sqlite(path, supported_version=1)
    assert path.read_bytes() == newer_bytes
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA ignore_check_constraints=ON')
        db.execute('UPDATE deployment SET schema_version=0')
    with pytest.raises(SchemaError, match='^authority_schema_migration_required$'):
        inspect_sqlite(path, supported_version=1)


def test_sqlite_preflight_never_creates_or_accepts_corrupt_store(tmp_path):
    from hivemind_authority.schema import SchemaError, inspect_sqlite
    missing = tmp_path / 'missing.sqlite'
    with pytest.raises(SchemaError, match='^authority_schema_unavailable$'):
        inspect_sqlite(missing, supported_version=1)
    assert not missing.exists()
    corrupt = tmp_path / 'corrupt.sqlite'
    corrupt.write_bytes(b'not a database')
    with pytest.raises(SchemaError, match='^authority_schema_unavailable$'):
        inspect_sqlite(corrupt, supported_version=1)


def test_open_guard_refuses_schema_drift_and_closes_backend(tmp_path):
    from contextlib import contextmanager
    from hivemind_authority.schema import SchemaError, open_sqlite
    path = tmp_path / 'authority.sqlite'
    make_v1(path).close()
    opened = []
    class Backend:
        def __init__(self, path, deployment):
            assert deployment == DEPLOYMENT
            self.db = sqlite3.connect(path)
            self.closed = False
            opened.append(self)
        @contextmanager
        def _session(self):
            yield self.db
        def close(self):
            self.closed = True
            self.db.close()
    store = open_sqlite(path, supported_version=1, store_factory=Backend)
    assert store is opened[0] and not store.closed
    store.close()
    def drift(path, deployment):
        backend = Backend(path, deployment)
        backend.db.execute('PRAGMA ignore_check_constraints=ON')
        backend.db.execute('UPDATE deployment SET schema_version=2')
        backend.db.commit()
        return backend
    with pytest.raises(SchemaError, match='^authority_schema_newer$'):
        open_sqlite(path, supported_version=1, store_factory=drift)
    assert opened[-1].closed
    before = len(opened)
    with pytest.raises(SchemaError, match='^authority_schema_newer$'):
        open_sqlite(path, supported_version=1, store_factory=Backend)
    assert len(opened) == before
    with sqlite3.connect(path) as db:
        db.execute('PRAGMA ignore_check_constraints=ON')
        db.execute('UPDATE deployment SET schema_version=1')
    def fail_during_drift(path, deployment):
        backend = drift(path, deployment)
        backend.close()
        raise ValueError('backend refused the changed image')
    with pytest.raises(SchemaError, match='^authority_schema_newer$'):
        open_sqlite(path, supported_version=1, store_factory=fail_during_drift)


def test_postgres_guard_is_read_only_and_rechecks_before_admission():
    from contextlib import contextmanager
    from hivemind_authority.schema import SchemaError, open_postgres
    version, statements, opened = [1], [], []
    class Result:
        def fetchall(self):
            return [(DEPLOYMENT, version[0])]
    class Connection:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def execute(self, sql):
            statements.append(sql)
            return Result()
    def connect(dsn, **kwargs):
        return Connection()
    class Backend:
        def __init__(self, dsn, deployment, *, schema):
            assert deployment == DEPLOYMENT and schema == 'authority_test'
            self.closed = False
            opened.append(self)
        @contextmanager
        def _session(self):
            yield Connection()
        def close(self):
            self.closed = True
    store = open_postgres('synthetic-dsn', 'authority_test', supported_version=1,
                          store_factory=Backend, connect=connect)
    assert store is opened[0] and statements[0] == 'SET TRANSACTION READ ONLY'
    assert all('CREATE' not in statement.upper() for statement in statements)
    store.close()
    def drift(dsn, deployment, *, schema):
        backend = Backend(dsn, deployment, schema=schema)
        version[0] = 2
        return backend
    with pytest.raises(SchemaError, match='^authority_schema_newer$'):
        open_postgres('synthetic-dsn', 'authority_test', supported_version=1,
                      store_factory=drift, connect=connect)
    assert opened[-1].closed
    before = len(opened)
    with pytest.raises(SchemaError, match='^authority_schema_newer$'):
        open_postgres('synthetic-dsn', 'authority_test', supported_version=1,
                      store_factory=Backend, connect=connect)
    assert len(opened) == before
    with pytest.raises(SchemaError, match='^authority_schema_input$'):
        open_postgres('synthetic-dsn', 'bad;drop schema public', supported_version=1,
                      store_factory=Backend, connect=connect)
    version[0] = 1
    def failed(dsn, deployment, *, schema):
        raise RuntimeError('sensitive backend diagnostic')
    with pytest.raises(SchemaError, match='^authority_schema_unavailable$'):
        open_postgres('synthetic-dsn', 'authority_test', supported_version=1,
                      store_factory=failed, connect=connect)
    class Broken(Backend):
        @contextmanager
        def _session(self):
            raise RuntimeError('sensitive backend diagnostic')
            yield
    with pytest.raises(SchemaError, match='^authority_schema_unavailable$'):
        open_postgres('synthetic-dsn', 'authority_test', supported_version=1,
                      store_factory=Broken, connect=connect)
    assert opened[-1].closed
    class CloseBroken(Broken):
        def close(self):
            raise RuntimeError('sensitive close diagnostic')
    with pytest.raises(SchemaError, match='^authority_schema_unavailable$'):
        open_postgres('synthetic-dsn', 'authority_test', supported_version=1,
                      store_factory=CloseBroken, connect=connect)
