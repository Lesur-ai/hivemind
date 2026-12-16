"""Read-only schema preflight; real migrations still require the backend."""
import json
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
        def verify_audit(self, *, full=False):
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
        return directory / 'before.sqlite', (store.store_version, store.verify_audit())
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


CLIENT = '00000000-0000-4000-8000-0000000000c1'
CALLBACK = 'https://chatgpt.com/connector_platform_oauth_redirect'


def _put_v5_client(store, at):
    """Populate a schema 5 store with the client a hosted DCR profile names (#2655)."""
    from hivemind_authority.protocol import Audit
    try:
        store.transact('tenant', store.store_version, Audit(str(uuid4()), at, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                                                            'oauth_client_register', 'oauth_client', CLIENT, 'success'),
                       lambda q: q.put('oauth_clients', dict(client_id=CLIENT, tenant_id='tenant', protocol_client_id=CLIENT,
                           client_kind='web_public', registration_mode='static', redirect_uris=CALLBACK,
                           scope='hivemind:read', resource_uri='https://core.test/mcp', policy_sha256='a' * 64,
                           metadata_sha256=None, revision=1, status='active')))
    finally:
        store.close()


def _assert_v6_profile_table(current, at):
    """The migrated store keeps its client, starts with no profile, and admits only the audited profile write."""
    from hivemind_authority.protocol import Audit, StoreError
    assert current.read('tenant', lambda q: q.get('oauth_clients', (CLIENT,)))['status'] == 'active'
    assert current.read('tenant', lambda q: q.scan('oauth_dcr_profiles')) == ()
    clients = '[{"client_id":"%s","redirect_uri":"%s"}]' % (CLIENT, CALLBACK)
    row = dict(tenant_id='tenant', clients=clients, revision=1)
    unaudited = Audit(str(uuid4()), at, 'system', DEPLOYMENT, 'system', DEPLOYMENT, 'seed', 'tenant', 'tenant', 'success')
    with pytest.raises(StoreError):
        current.transact('tenant', current.store_version, unaudited, lambda q: q.put('oauth_dcr_profiles', row))
    audited = Audit(str(uuid4()), at, 'user', 'user', 'session', 'session', 'oauth_dcr_profile_set', 'tenant', 'tenant',
                    'success')
    current.transact('tenant', current.store_version, audited, lambda q: q.put('oauth_dcr_profiles', row))
    assert current.read('tenant', lambda q: q.get('oauth_dcr_profiles', ('tenant',))) == row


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
    # #2655: a populated schema 5 store (a static web_public client) gains the empty DCR profile table.
    _put_v5_client(SQLiteAuthority(path, DEPLOYMENT, _migration_version=5), at)
    assert migrate_sqlite(path, 6, at=at, event_id=str(uuid4()), snapshot_directory=snapshots) == (5, 6)
    # #3727: step 7 adds the space setting table; this store has no consent, so it writes no row.
    assert migrate_sqlite(path, 7, at=at, event_id=str(uuid4()), snapshot_directory=snapshots) == (6, 7)

    current = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    restored = SQLiteAuthority(tmp_path / 'restored.sqlite', DEPLOYMENT)
    try:
        assert current.store_version == 8
        assert current.read('tenant', lambda q: q.scan('space_auto_consolidation')) == ()
        _assert_v6_profile_table(current, at)
        assert current.read(None, lambda q: q.get('tenants', ('tenant',))) == tenant
        assert current.read('tenant', lambda q: q.scan('claude_tenant_trust')) == ()
        assert current.read('tenant', lambda q: q.scan('claude_provisioned_users')) == ()
        assert current.read('tenant', lambda q: q.scan('claude_tenant_domains')) == ()
        assert current.read(None, lambda q: q.audit_event(migration_event))['prev_hash'] == tail
        restored.restore(current.snapshot())
        assert restored.verify_audit() == current.verify_audit()
        assert restored.read('tenant', lambda q: q.scan('oauth_dcr_profiles')) == current.read(
            'tenant', lambda q: q.scan('oauth_dcr_profiles'))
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
        _put_v5_client(PostgresAuthority(dsn, DEPLOYMENT, schema=schema, _migration_version=5), at)
        assert migrate_postgres(dsn, schema, 6, at=at, event_id=str(uuid4()),
                                snapshot_directory=snapshots) == (5, 6)
        assert migrate_postgres(dsn, schema, 7, at=at, event_id=str(uuid4()),
                                snapshot_directory=snapshots) == (6, 7)  # #3727: no consent, no row
        current = open_postgres(dsn, schema, supported_version=AUTHORITY_SCHEMA_VERSION)
        restored = PostgresAuthority(dsn, DEPLOYMENT, schema=restored_schema)
        try:
            _assert_v6_profile_table(current, at)
            assert current.read(None, lambda q: q.get('tenants', ('tenant',))) == tenant
            assert current.read('tenant', lambda q: q.scan('claude_tenant_trust')) == ()
            assert current.read('tenant', lambda q: q.scan('claude_provisioned_users')) == ()
            assert current.read('tenant', lambda q: q.scan('claude_tenant_domains')) == ()
            assert current.read(None, lambda q: q.audit_event(migration_event))['prev_hash'] == tail
            restored.restore(current.snapshot())
            assert restored.verify_audit() == current.verify_audit()
            assert restored.read('tenant', lambda q: q.scan('oauth_dcr_profiles')) == current.read(
                'tenant', lambda q: q.scan('oauth_dcr_profiles'))
        finally:
            restored.close()
            current.close()
    finally:
        with connect(dsn) as db:
            db.execute(f'DROP SCHEMA IF EXISTS {schema} CASCADE')
            db.execute(f'DROP SCHEMA IF EXISTS {restored_schema} CASCADE')


_V6_AT = '2026-12-14T00:00:00.000000Z'
_V6_LATER = '2026-12-14T01:00:00.000000Z'
_V6_RECREATED = '2026-12-14T02:00:00.000000Z'
_V6_USERS = {name: f'00000000-0000-4000-8000-0000000003{index:02d}' for index, name in enumerate(
    ('manager', 'removed', 'other'))}
# space -> (consent threshold, revocation cause or None, expected setting). #3721, Guillaume 2026-12-15:
# the value is a plain setting, present or absent; only an active consent with an explicit value
# keeps one. Every revoked row, an operator stop included, leaves none: no audit history is read.
# #3727: the same cases as main's step of #3721, here on a 1.7.2-shaped store at schema 6.
_V6_CONSENTS = {
    'active-n': (75, None, 75),
    'active-zero': (0, None, 0),
    'active-null': (None, None, None),
    'stopped': (40, 'operator', None),
    'removed': (40, 'member', None),
    'retired': (40, 'retirement', None),
    'recreated': (40, None, None),
    'unproven': (40, 'unknown', None),
}


class _V6:
    """One empty store at schema 6 (or ``version``) per backend, opened the way the offline migration opens it."""

    def __init__(self, backend, tmp_path, version=6):
        self.backend, self.tmp_path, self.version = backend, tmp_path, version
        self.dsn = os.environ.get('AUTHORITY_POSTGRES_DSN')
        if backend == 'postgres' and not self.dsn:
            pytest.skip('PostgreSQL16 service proof: set AUTHORITY_POSTGRES_DSN')
        self.schemas = []
        self.path, self.schema = self.empty('authority')

    def empty(self, name):
        version = self.version
        from importlib.resources import files
        from hivemind_authority.schema import schema_ddl
        if self.backend == 'sqlite':
            from hivemind_authority.sqlite import DDL
            path = self.tmp_path / (name + '.sqlite')
            with sqlite3.connect(path) as db:
                db.executescript(schema_ddl(DDL, version))
                db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,?,?,0)',
                           (DEPLOYMENT, version))
            return path, None
        from psycopg import connect
        schema = 'authority_test_' + uuid4().hex
        self.schemas.append(schema)
        with connect(self.dsn) as db:
            db.execute(f'CREATE SCHEMA {schema}')
            db.execute(f'SET LOCAL search_path TO {schema},pg_catalog')
            db.execute(schema_ddl(files('hivemind_authority').joinpath('ddl/postgres.sql').read_text(), version))
            db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,%s,%s,0)',
                       (DEPLOYMENT, version))
        return None, schema

    def open(self, version=None):
        version = self.version if version is None else version
        if self.backend == 'sqlite':
            from hivemind_authority.sqlite import SQLiteAuthority
            return SQLiteAuthority(self.path, DEPLOYMENT, _migration_version=version)
        from hivemind_authority.postgres import PostgresAuthority
        return PostgresAuthority(self.dsn, DEPLOYMENT, schema=self.schema, _migration_version=version)

    def current(self, version=7):
        from hivemind_authority.schema import open_postgres, open_sqlite
        if self.backend == 'sqlite':
            return open_sqlite(self.path, supported_version=version)
        return open_postgres(self.dsn, self.schema, supported_version=version)

    def migrate(self, directory, at='2026-11-03T00:00:00.000000Z', event_id=None, version=7):
        from hivemind_authority.schema import migrate_postgres, migrate_sqlite
        options = dict(at=at, event_id=event_id or str(uuid4()), snapshot_directory=self.tmp_path / directory)
        if self.backend == 'sqlite':
            return migrate_sqlite(self.path, version, **options)
        return migrate_postgres(self.dsn, self.schema, version, **options)

    def cli_options(self):
        if self.backend == 'sqlite':
            return ['--store-path', str(self.path)]
        dsn_file = self.tmp_path / 'dsn'
        dsn_file.touch(mode=0o600)
        dsn_file.write_text(self.dsn)
        return ['--postgres-dsn-file', str(dsn_file), '--postgres-schema', self.schema]

    def preflight(self, version=7):
        from hivemind_authority.schema import preflight_postgres, preflight_sqlite
        if self.backend == 'sqlite':
            return preflight_sqlite(self.path, version)
        return preflight_postgres(self.dsn, self.schema, version)

    def image(self):
        """Every row of every table and the deployment header: what a refused migration must not change."""
        if self.backend == 'sqlite':
            from hashlib import sha256
            return sha256(self.path.read_bytes()).hexdigest()
        from psycopg import connect
        with connect(self.dsn) as db:
            tables = [row[0] for row in db.execute(
                'SELECT table_name FROM information_schema.tables WHERE table_schema=%s ORDER BY table_name', (self.schema,))]
            return {table: db.execute(f'SELECT * FROM {self.schema}.{table} ORDER BY 1').fetchall() for table in tables}

    def close(self):
        if self.schemas:
            from psycopg import connect
            with connect(self.dsn) as db:
                for schema in self.schemas:
                    db.execute(f'DROP SCHEMA IF EXISTS {schema} CASCADE')


def _seed_v6_consents(store):
    """A store with 1.7.2-shaped consents (schema 5 or 6): one consent per case of #3721's migration."""
    from hivemind_authority.protocol import Audit

    def audit(action, target_kind='deployment', target=DEPLOYMENT, at=_V6_AT):
        return Audit(str(uuid4()), at, 'system', DEPLOYMENT, 'system', DEPLOYMENT, action, target_kind, target, 'success')

    def space(space_id, **extra):
        return dict(space_id=space_id, tenant_id='tenant', owner_user_id=None, kind='common', created_at=_V6_AT,
                    retired_at=None, status='active', status_changed_at=_V6_AT) | extra

    def seed(tx):
        tx.put('tenants', dict(tenant_id='tenant', name='tenant', status='active'))
        q = tx.scoped('tenant')
        for name, user in _V6_USERS.items():
            tx.put('users', dict(origin='oidc', user_id=user, status='active', email=f'{name}@example.org',
                                 email_normalized=f'{name}@example.org', created_at=_V6_AT, updated_at=_V6_AT))
            q.put('tenant_members', dict(tenant_id='tenant', user_id=user, role='member', revoked_at=None))
        for space_id, (threshold, _, _) in _V6_CONSENTS.items():
            q.put('spaces', space(space_id))
            q.put('consolidation_consents', dict(
                tenant_id='tenant', space_id=space_id, space_incarnation=_V6_AT,
                user_id=_V6_USERS['removed' if space_id == 'removed' else 'manager'],
                authorization_id=str(uuid4()), threshold=threshold, granted_at=_V6_AT, revoked_at=None))
    store.transact(None, store.store_version, audit('setup'), seed)

    def revoke(space_id, extra=None):
        def change(tx):
            q = tx.scoped('tenant')
            row = q.get('consolidation_consents', ('tenant', space_id, _V6_AT))
            q.put('consolidation_consents', dict(row) | {'revoked_at': _V6_LATER})
            if extra is not None:
                extra(q)
        return change

    def retire(q):
        q.put('spaces', dict(q.get('spaces', ('retired',))) | {
            'status': 'retired', 'retired_at': _V6_LATER, 'status_changed_at': _V6_LATER})

    def remove(q):
        q.put('tenant_members', dict(q.get('tenant_members', ('tenant', _V6_USERS['removed']))) | {'revoked_at': _V6_LATER})

    def recreate(q):
        # The space ID now names a later incarnation; the old consent stays with the old one.
        q.put('spaces', dict(q.get('spaces', ('recreated',))) | {'created_at': _V6_RECREATED,
                                                              'status_changed_at': _V6_RECREATED})

    for action, space_id, change in (
            ('automatic_policy_stop', 'stopped', revoke('stopped')),
            ('tenant_member_remove', 'removed', revoke('removed', remove)),
            ('space_retire', 'retired', revoke('retired', retire)),
            ('consent.revoke', 'unproven', revoke('unproven'))):
        store.transact(None, store.store_version, audit(action, 'space', space_id, _V6_LATER), change)
    store.transact(None, store.store_version, audit('space_recreate', 'space', 'recreated', _V6_RECREATED),
                   lambda tx: recreate(tx.scoped('tenant')))


@pytest.mark.parametrize('backend', ['sqlite', 'postgres'])
def test_schema_7_moves_each_consent_to_a_setting_or_to_inheritance(tmp_path, backend):
    # #3727 (the step of #3721): an active consent with 0 or N becomes the space's setting; every
    # other row (NULL, any revocation including an operator stop, a stale or retired incarnation)
    # leaves the space on the instance setting. Every consent row is deleted and the table is closed.
    # Search: no schema 6 to 7 case existed on this line; ported from main's
    # test_schema_13_moves_each_consent_to_a_setting_or_to_inheritance with the same cases.
    from hivemind_authority.protocol import Audit, StoreError
    from hivemind_authority.schema import SchemaError
    harness = _V6(backend, tmp_path)
    try:
        old = harness.open()
        try:
            _seed_v6_consents(old)
        finally:
            old.close()
        converted = sum(value is not None for _, _, value in _V6_CONSENTS.values())
        assert harness.preflight() == dict(automatic_consolidation=dict(converted=converted,
                                                                        dropped=len(_V6_CONSENTS) - converted))
        migration = str(uuid4())
        assert harness.migrate('before', at='2026-12-15T00:00:00.000000Z', event_id=migration) == (6, 7)
        current = harness.current()
        try:
            assert current.verify_audit(full=True)
            overrides = {row['space_id']: dict(row) for row in current.read('tenant', lambda q: q.scan('space_auto_consolidation'))}
            expected = {space: value for space, (_, _, value) in _V6_CONSENTS.items() if value is not None}
            assert {space: row['threshold'] for space, row in overrides.items()} == expected
            assert all(row['space_incarnation'] == _V6_AT and row['tenant_id'] == 'tenant' for row in overrides.values())
            assert current.read('tenant', lambda q: q.scan('consolidation_consents')) == ()
            event = current.read(None, lambda q: q.audit_event(migration))
            assert (event['action'], json.loads(event['detail'])) == (
                'authority.migrate', {'from_version': 6, 'to_version': 7, 'count': len(expected)})
            moved = json.loads(event['row_changes'])['rows']
            assert sorted({table for table, _, _, _ in moved}) == ['consolidation_consents', 'space_auto_consolidation']
            # The consent table is closed: nothing writes a consent again.
            row = dict(tenant_id='tenant', space_id='active-null', space_incarnation=_V6_AT, user_id=_V6_USERS['manager'],
                       authorization_id=str(uuid4()), threshold=None, granted_at=_V6_AT, revoked_at=None)
            with pytest.raises(StoreError, match='^constraint$'):
                current.transact(None, current.store_version, Audit(
                    str(uuid4()), '2026-12-15T00:00:01.000000Z', 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                    'consent', 'space', 'active-null', 'success'),
                    lambda tx: tx.scoped('tenant').put('consolidation_consents', row))
        finally:
            current.close()
        # The previous binary refuses a schema 7 store; the pre-migration snapshot is the rollback.
        with pytest.raises(SchemaError, match='^authority_schema_newer$'):
            harness.current(6)
    finally:
        harness.close()


@pytest.mark.parametrize('backend', ['sqlite', 'postgres'])
def test_upgrade_refuses_bad_inputs_and_corrupt_audit_before_snapshot(tmp_path, backend, capsys, monkeypatch):
    """#3920: step 7 preflight failures leave a schema 5 store unchanged."""
    from contextlib import closing
    from hivemind_authority import schema, snapshot
    from hivemind_authority.protocol import StoreError
    from hivemind_authority.schema import SchemaError
    from live_mem.core.maintenance_cli import authority_main
    harness = _V6(backend, tmp_path, version=5)
    directory = tmp_path / 'refused'

    def unexpected_snapshot(*args, **kwargs):
        pytest.fail('refusal must precede snapshot capture')
    monkeypatch.setattr(snapshot, 'write_snapshot', unexpected_snapshot)
    try:
        with closing(harness.open()) as old:
            _seed_v6_consents(old)
        before = harness.image()
        with pytest.raises(SystemExit) as missing:
            authority_main(['migrate', *harness.cli_options(), '--to-version', '7', '--output-directory', str(directory)])
        assert missing.value.code == 2 and '--confirm-core-stopped' in capsys.readouterr().err
        with pytest.raises(SchemaError, match='^authority_schema_(input|migration_required)$'):
            harness.migrate('refused', version=AUTHORITY_SCHEMA_VERSION + 1)
        # Step 7 has no domain conflict on this line. Simulate a refused consent preflight.
        def refused_preflight(*args, **kwargs):
            raise SchemaError('authority_schema_conflict')
        with monkeypatch.context() as broken:
            broken.setattr(schema, f'preflight_{backend}', refused_preflight)
            with pytest.raises(SchemaError, match='^authority_schema_conflict$'):
                harness.migrate('refused')
        assert harness.image() == before and not directory.exists()

        # Corrupt an old event, leaving the tail intact. A tail check alone would miss this.
        with closing(harness.open()) as old, old._session(True) as db:
            db.execute("UPDATE audit_events SET action='tampered' WHERE seq=2")
        damaged = harness.image()
        assert damaged != before
        with pytest.raises(StoreError, match='^audit$'):
            harness.migrate('refused')
        assert harness.image() == damaged and not directory.exists()
    finally:
        harness.close()


@pytest.mark.parametrize('backend', ['sqlite', 'postgres'])
def test_interrupted_upgrade_reports_last_commit_and_retries_from_it(tmp_path, backend, capsys, monkeypatch):
    """#3920: an error after appending step 7 rolls back its event and rows together, preserving step 6."""
    from contextlib import closing
    from hivemind_authority.audit import AuditOperations
    from hivemind_authority.snapshot import read_snapshot
    from live_mem.core.maintenance_cli import authority_main
    harness = _V6(backend, tmp_path, version=5)
    try:
        with closing(harness.open()) as old:
            _seed_v6_consents(old)
            before = old.read('tenant', lambda q: q.scan('consolidation_consents'))
            version = old.store_version
        directory = tmp_path / 'upgrade'
        command = ['migrate', *harness.cli_options(), '--to-version', '7', '--confirm-core-stopped',
                   '--output-directory', str(directory)]
        append = AuditOperations._append
        appended = []

        def interrupt(store, audit, before_version, after_version):
            append(store, audit, before_version, after_version)
            appended.append(json.loads(audit.detail)['to_version'])
            if appended[-1] == 7:
                raise RuntimeError('interrupted after the audit insert')
        with monkeypatch.context() as broken:
            broken.setattr(AuditOperations, '_append', interrupt)
            with pytest.raises(SystemExit) as failure:
                authority_main(command)
        assert failure.value.code == 1 and appended == [6, 7]
        snapshot, = (p for p in directory.iterdir() if not p.name.endswith('.manifest.json'))
        assert capsys.readouterr().err == f'authority_schema_migration_failed schema_version=6 snapshot={snapshot.name}\n'
        assert read_snapshot(snapshot).schema_version == 5
        with closing(harness.open(6)) as previous:
            assert previous.store_version == version + 1 and previous.verify_audit(full=True)
            assert previous.read('tenant', lambda q: q.scan('consolidation_consents')) == before

        authority_main(command)
        output = json.loads(capsys.readouterr().out)
        assert (output['status'], output['from_version'], output['to_version']) == ('ok', 6, 7)
        with closing(harness.current()) as current:
            assert current.store_version == version + 2 and current.verify_audit(full=True)
            settings = current.read('tenant', lambda q: q.scan('space_auto_consolidation'))
            assert {row['space_id']: row['threshold'] for row in settings} == {'active-n': 75, 'active-zero': 0}
    finally:
        harness.close()


def _authority_rows(store):
    """Include every column, the deployment header and the entire ordered chain, including hashes."""
    with store._session() as db:
        keys = store._keys | {'deployment': ('singleton',), 'audit_events': ('seq',)}
        return {table: [dict(row) for row in db.execute(f"SELECT * FROM {table} ORDER BY {','.join(pk)}")]
                for table, pk in keys.items()}


def _count_migration_passes(patch, harness):
    from hivemind_authority import snapshot
    from hivemind_authority.audit import AuditOperations
    seen = []
    verify, write, read = AuditOperations._verify_state, snapshot.write_snapshot, snapshot.read_snapshot

    def replay(store, **kwargs):
        seen.append(store.schema_version)
        return verify(store, **kwargs)

    def save(*args, **kwargs):
        seen.append('write')
        return write(*args, **kwargs)

    def load(path):
        seen.append('read')
        return read(path)

    patch.setattr(AuditOperations, '_verify_state', replay)
    patch.setattr(snapshot, 'write_snapshot', save)
    patch.setattr(snapshot, 'read_snapshot', load)
    if harness.backend == 'sqlite':
        connect = sqlite3.connect

        def traced(database, *args, **kwargs):
            db = connect(database, *args, **kwargs)
            if str(database) == str(harness.path):
                db.set_trace_callback(lambda sql: seen.append('integrity') if sql == 'PRAGMA integrity_check' else None)
            return db
        patch.setattr(sqlite3, 'connect', traced)
    return seen


@pytest.mark.parametrize('backend', ['sqlite', 'postgres'])
def test_one_upgrade_matches_individual_steps_with_constant_full_passes(tmp_path, monkeypatch, capsys, backend):
    """#3920: start both paths from the exact same populated 1.7.2 store."""
    from contextlib import closing
    from hivemind_authority.snapshot import read_snapshot
    from live_mem.core.maintenance_cli import authority_main

    target = AUTHORITY_SCHEMA_VERSION
    assert target == 7
    harness = _V6(backend, tmp_path, version=5)
    try:
        with closing(harness.open()) as old:
            _seed_v6_consents(old)
            original = _authority_rows(old)
        options = [*harness.cli_options(), '--to-version', str(target)]
        authority_main(['migrate-preflight', *options])
        preview = json.loads(capsys.readouterr().out)
        assert preview['migration_allowed'] and preview['automatic_consolidation'] == dict(converted=2, dropped=6)
        with monkeypatch.context() as patch:
            passes = _count_migration_passes(patch, harness)
            authority_main(['migrate', *options, '--confirm-core-stopped', '--output-directory', str(tmp_path / 'run')])
        output = json.loads(capsys.readouterr().out)
        assert (output['status'], output['from_version'], output['to_version']) == ('ok', 5, target)
        integrity = ['integrity'] if backend == 'sqlite' else []
        assert passes == [5, 'write', 'read', target, *integrity]
        with closing(harness.current()) as current:
            combined = _authority_rows(current)
            assert current.verify_audit(full=True)
        assert {r['space_id']: r['threshold'] for r in combined['space_auto_consolidation']} == {
            'active-zero': 0, 'active-n': 75}
        events = combined['audit_events'][len(original['audit_events']):]
        assert [row['action'] for row in events] == ['authority.migrate'] * (target - 5)
        assert len({row['event_id'] for row in events}) == len(events)
        for version, event in enumerate(events, 6):
            detail = json.loads(event['detail'])
            assert (detail['from_version'], detail['to_version']) == (version - 1, version)

        # Replay the separate commands with the same IDs and clocks so even the hash bytes must agree.
        backup, = [p for p in (tmp_path / 'run').iterdir() if not p.name.endswith('.manifest.json')]
        harness.path, harness.schema = harness.empty('reference')
        with closing(harness.open()) as restored:
            restored.restore(read_snapshot(backup))
            assert _authority_rows(restored) == original
        for version, event in enumerate(events, 6):
            with monkeypatch.context() as patch:
                passes = _count_migration_passes(patch, harness)
                assert harness.migrate('individual', at=event['at_utc'], event_id=event['event_id'],
                                       version=version) == (version - 1, version)
            assert passes == [version - 1, 'write', 'read', version, *integrity]
        with closing(harness.current()) as reference:
            assert _authority_rows(reference) == combined
    finally:
        harness.close()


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
