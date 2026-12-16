"""Fresh store bootstrap: owner and tenant are one atomic authority change."""
from dataclasses import replace
import json

import pytest

from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.protocol import Audit, StoreError
from tests.test_authority_store import authority_factory
from tests.test_embedded_secret import emulated_supported_fs  # noqa: F401  (fixture)

DEPLOYMENT = '00000000-0000-0000-0000-000000000001'
TENANT = '00000000-0000-0000-0000-000000000002'
USER = '00000000-0000-0000-0000-000000000003'
AT = '2026-11-02T20:00:00.000000Z'


@pytest.fixture(autouse=True)
def isolated_internal_secret(monkeypatch):
    monkeypatch.setattr('live_mem.core.embedded_secret.resolve_embedded_token',
                        lambda settings, *, generate: 'synthetic-cli-internal-secret')


def audit():
    return Audit('00000000-0000-0000-0000-000000000101', AT, 'system', DEPLOYMENT,
                 'system', DEPLOYMENT, 'install', 'deployment', DEPLOYMENT, 'success')


@pytest.mark.parametrize('backend', ['fake', 'sqlite'])
@pytest.mark.parametrize('mode', ['on', 'off'])
def test_bootstrap_binds_auth_mode_and_audits_offline_transition(backend, mode, tmp_path):
    from hivemind_authority.install import bootstrap
    if backend == 'sqlite':
        from hivemind_authority.sqlite import SQLiteAuthority
        store = SQLiteAuthority(tmp_path / 'authority.sqlite', DEPLOYMENT)
    else:
        store = FakeAuthority(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode=mode)
    assert store.read(None, lambda q: q.auth_mode) == mode
    initial_epoch = 1 if mode == 'off' else 0
    assert store.read(None, lambda q: q.auth_mode_epoch) == initial_epoch
    with pytest.raises(StoreError):
        store.transact(None, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102'),
                       lambda tx: tx.set_auth_mode('off' if mode == 'on' else 'on'))
    transition = replace(audit(), event_id='00000000-0000-0000-0000-000000000103', action='authority.auth_mode')
    with pytest.raises(StoreError):
        store.transact(None, 1, transition, lambda tx: tx.set_auth_mode(mode))
    store.transact(None, 1, transition, lambda tx: tx.set_auth_mode('off' if mode == 'on' else 'on'))
    assert store.read(None, lambda q: q.auth_mode_epoch) == initial_epoch + 1
    assert store.verify_audit()
    image = store.snapshot()
    restored = FakeAuthority(DEPLOYMENT) if backend == 'fake' else SQLiteAuthority(tmp_path / 'restored.sqlite', DEPLOYMENT)
    restored.restore(image)
    assert restored.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch)) == ('off' if mode == 'on' else 'on', initial_epoch + 1)
    assert restored.verify_audit()
    if backend == 'fake':
        restored._db.execute('UPDATE deployment SET auth_mode=?', (mode,))
    else:
        with restored._session(True):
            restored._db.execute('UPDATE deployment SET auth_mode=?', (mode,))
    with pytest.raises(StoreError, match='^audit$'):
        restored.verify_audit()


def test_offline_auth_mode_cli_requires_stopped_confirmation(tmp_path, capsys, monkeypatch):
    import json
    from live_mem.core.maintenance_cli import authority_main
    from live_mem.auth_install_cli import main as install
    from live_mem.core import storage as storage_module
    class EmptyStorage:
        async def list_exact_page(self, prefix, *, start_after, max_keys):
            return (), False
        async def close_exact_io(self):
            pass
    monkeypatch.setattr(storage_module, 'get_storage', lambda: EmptyStorage())
    path = tmp_path / 'authority.sqlite'
    assert install(['--store-path', str(path), '--owner-email', 'owner@example.org']) == 0
    capsys.readouterr()
    with pytest.raises(SystemExit):
        authority_main(['auth-mode', '--store-path', str(path), '--mode', 'off'])
    authority_main(['auth-mode', '--store-path', str(path), '--mode', 'off', '--confirm-core-stopped'])
    assert json.loads(capsys.readouterr().out)['status'] == 'ok'
    from hivemind_authority.schema import open_sqlite
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    assert store.read(None, lambda q: q.auth_mode) == 'off' and store.verify_audit()
    store.close()


def test_bootstrap_internal_secret_is_hashed_and_transport_only():
    from hashlib import sha256
    from hivemind_authority.install import bootstrap
    from live_mem.core.auth_policy import RuntimeRefusal, store_admit, store_internal_admit, store_internal_operator, store_system_operator
    secret = 'local-internal-secret-for-test'
    digest = 'sha256:' + sha256(secret.encode()).hexdigest()
    store = FakeAuthority(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), internal_secret=secret)
    identity = store.read(None, lambda q: store_internal_admit(q, digest, AT))
    assert identity.mode == 'internal'
    with pytest.raises(RuntimeRefusal):
        store.read(None, lambda q: store_admit(q, 'credential', digest, AT))
    assert secret.encode() not in store.snapshot().data
    credential = store.read(None, lambda q: q.resolve('credential', digest))
    grant = store.read(None, lambda q: q.get('agent_operator_grants', (credential['principal_id'],)))
    assert grant['origin'] == 'install' and grant['revoked_at'] is None
    assert not store.read(None, lambda q: store_system_operator(q, TENANT, credential['principal_id']))
    assert store.read(None, lambda q: store_internal_operator(q, digest, AT))
    revoked = dict(credential) | {'revoked_at': AT}
    store.transact(TENANT, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102', action='revoke'),
                   lambda tx: tx.put('credentials', revoked))
    with pytest.raises(RuntimeRefusal):
        store.read(None, lambda q: store_internal_admit(q, digest, AT))
    with pytest.raises(RuntimeRefusal):
        store.read(None, lambda q: store_internal_operator(q, digest, AT))


@pytest.mark.parametrize('kind', ['system', 'owned'])
def test_store_managed_discovery_uses_store_identity_and_fails_closed(monkeypatch, kind):
    from types import SimpleNamespace
    from hashlib import sha256
    from hivemind_authority.install import bootstrap
    from live_mem.core import auth_runtime
    from live_mem.core.authority_reads import SnapshotQueries
    from hivemind_authority.loader import SnapshotLoader
    from live_mem.core.auth_policy import store_token_info
    from live_mem.auth.portal_access import portal_read_only_tool_allowed
    from live_mem.tools.exposure import managed_discovery_names
    store = FakeAuthority(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit())
    secret = 'synthetic-agent-bearer'
    agent, credential = '00000000-0000-4000-8000-000000000121', '00000000-0000-4000-8000-000000000122'
    def seed(q):
        q.put('agents', dict(agent_id=agent, tenant_id=TENANT, name='agent', revision=1, kind=kind, status='active',
                             owner_user_id=USER if kind == 'owned' else None))
        q.put('credentials', dict(credential_id=credential, tenant_id=TENANT, kind='agent', principal_kind='agent', principal_id=agent,
                                  secret_hash='sha256:' + sha256(secret.encode()).hexdigest(), not_after=None, revoked_at=None))
    store.transact(TENANT, 1, replace(audit(), event_id='00000000-0000-4000-8000-000000000123', action='fixture'), seed)
    loader = SnapshotLoader(store)
    runtime = SimpleNamespace(authority=store, state='ready', native_route_ready=True, clock=lambda: AT,
                              mid=SimpleNamespace(ready=False), native=SimpleNamespace(oauth=None))
    runtime.authority_reader = lambda: SnapshotQueries(loader.load())
    runtime._managed = lambda info: auth_runtime.AuthRuntime._managed(runtime, info)
    runtime.managed_operator = lambda info: auth_runtime.AuthRuntime.managed_operator(runtime, info)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    info = store_token_info(runtime.authority_reader(), secret, AT)
    assert 'system_about' in managed_discovery_names(info)
    # #3620/#3621: the gate admits long_push once the native route is ready, so
    # discovery advertises it under that same condition; its alias stays hidden.
    from live_mem.tools.exposure import registered_exposure_names
    names = managed_discovery_names(info)
    assert 'long_push' in names and 'graph_push' not in names
    assert list(names) == sorted(names, key=registered_exposure_names().index)
    runtime.native_route_ready = False
    assert managed_discovery_names(info) == ()
    runtime.native_route_ready = True
    assert portal_read_only_tool_allowed(info, 'system_about')
    assert not portal_read_only_tool_allowed(info, 'bank_write')
    assert ('space_personal' in managed_discovery_names(info)) == (kind == 'owned')
    runtime.mid.ready = True
    assert 'mid_consolidate' in managed_discovery_names(info)
    assert 'admin_gc_notes' not in managed_discovery_names(info)  # Store GC is #1759.
    if kind == 'system':
        store.transact(None, 2, replace(audit(), event_id='00000000-0000-4000-8000-000000000125', action='grant'),
                       lambda q: q.put('agent_operator_grants', dict(agent_id=agent, origin='import_1_6', created_by=None, revoked_at=None)))
        assert 'admin_gc_notes' in managed_discovery_names(info)
        store.transact(None, 3, replace(audit(), event_id='00000000-0000-4000-8000-000000000126', action='ungrant'),
                       lambda q: q.put('agent_operator_grants', dict(q.get('agent_operator_grants', (agent,))) | {'revoked_at': AT}))
        assert 'admin_gc_notes' not in managed_discovery_names(info)
    store.transact(TENANT, 4 if kind == 'system' else 2, replace(audit(), event_id='00000000-0000-4000-8000-000000000124', action='revoke'),
                   lambda q: q.put('credentials', dict(q.get('credentials', (credential,))) | {'revoked_at': AT}))
    assert managed_discovery_names(info) == ()
    assert not portal_read_only_tool_allowed(info, 'system_about')


@pytest.mark.parametrize('mode', ['on', 'off'])
def test_runtime_maintenance_guard_uses_snapshot_and_local_sealing(mode, monkeypatch):
    from types import SimpleNamespace
    from hivemind_authority.install import bootstrap
    from hivemind_authority.loader import SnapshotLoader
    from live_mem.core import auth_runtime, local_mode
    store = FakeAuthority(DEPLOYMENT)
    secret = 'synthetic-maintenance-secret'
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode=mode, internal_secret=secret)
    def add(tx):
        if mode == 'off':
            tx.put('users', dict(user_id=USER, status='pending', origin='install', email='owner@example.org',
                                 email_normalized='owner@example.org', created_at=AT, updated_at=AT))
            tx.scoped(TENANT).put('tenant_members', dict(tenant_id=TENANT, user_id=USER, role='manager'))
        q = tx.scoped(TENANT)
        for name, kind, owner in [('common', 'common', None), ('private', 'personal', USER)]:
            q.put('spaces', dict(space_id=name, tenant_id=TENANT, owner_user_id=owner, kind=kind,
                                 created_at=AT, retired_at=None, status='active', status_changed_at=AT))
    store.transact(None, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102',
                                      action='fixture.seed'), add)
    monkeypatch.setattr(local_mode, '_state', None)
    local_mode.admit_store_mode(store, mode)
    runtime = SimpleNamespace(_configured_auth_mode=mode)
    guard = lambda snapshot, space, kind: auth_runtime.AuthRuntime.maintenance_guard(runtime, snapshot, TENANT, space, kind)
    loader = SnapshotLoader(store)
    snapshot = loader.load()
    assert guard(snapshot, 'common', 'short') is None
    if mode == 'off':
        assert guard(snapshot, 'private', 'short') == 'space_unavailable'
        from dataclasses import replace as dataclass_replace
        from types import MappingProxyType
        altered = dataclass_replace(snapshot, deployment=MappingProxyType(dict(snapshot.deployment) | {'instance_id': TENANT}))
        assert guard(altered, 'common', 'short') == 'space_unavailable'
        altered = dataclass_replace(snapshot, deployment=MappingProxyType(dict(snapshot.deployment) | {'auth_mode_epoch': 2}))
        assert guard(altered, 'common', 'short') == 'space_unavailable'
        altered = dataclass_replace(snapshot, tables=MappingProxyType(dict(snapshot.tables) | {'spaces': tuple(
            MappingProxyType(dict(row) | {'mesh_bound': 1}) if row['space_id'] == 'common' else row
            for row in snapshot.tables['spaces'])}))
        assert guard(altered, 'common', 'short') == 'space_unavailable'
    assert guard(snapshot, 'common', 'unknown') == 'space_unavailable'


@pytest.mark.asyncio
@pytest.mark.parametrize('check', ['visibility', 'effect', 'job'])
@pytest.mark.parametrize('kind', ['personal', 'mesh'])
async def test_store_local_mode_never_exposes_personal_space(monkeypatch, check, kind):
    from types import SimpleNamespace
    from hivemind_authority.install import bootstrap
    from live_mem.core import auth_runtime, local_mode
    store = FakeAuthority(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode='off')
    personal = dict(space_id='private', tenant_id=TENANT, owner_user_id=USER if kind == 'personal' else None,
                    kind='personal' if kind == 'personal' else 'common',
                    created_at=AT, retired_at=None, status='active', status_changed_at=AT)
    def seed(tx):
        if kind == 'personal':
            tx.put('users', dict(user_id=USER, status='pending', origin='install', email='owner@example.org',
                                 email_normalized='owner@example.org', created_at=AT, updated_at=AT))
            tx.scoped(TENANT).put('tenant_members', dict(tenant_id=TENANT, user_id=USER, role='manager'))
        tx.scoped(TENANT).put('spaces', personal)
    store.transact(None, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102', action='fixture.seed'), seed)
    if kind == 'mesh':
        event = replace(audit(), event_id='00000000-0000-0000-0000-000000000104', action='authority.mesh_inventory')
        store.transact(TENANT, 2, event, lambda tx: tx.put('spaces', personal | {'mesh_bound': 1}))
    monkeypatch.setattr(local_mode, '_state', None)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: SimpleNamespace(authority=store, _store_only=True))
    local_mode.admit_store_mode(store, 'off')
    if check == 'visibility':
        assert not local_mode.space_visible('private')
    elif check == 'effect':
        with pytest.raises(local_mode.LocalModeError, match='^space_unavailable$'):
            await local_mode.prove_local_effect(1, 'private')
    else:
        with pytest.raises(local_mode.LocalModeError, match='^space_unavailable$'):
            await local_mode.prove_job_effect({'auth_mode': 'off', 'mode_epoch': 1}, 'private')


@pytest.mark.parametrize('unsafe', ['personal', 'multiple-tenants', 'mesh'])
def test_store_transition_to_local_refuses_unsafe_authority(unsafe, authority_factory):
    from hivemind_authority.install import bootstrap
    store = authority_factory(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode='on')
    def seed(tx):
        if unsafe == 'multiple-tenants':
            tx.put('tenants', dict(tenant_id='other', name='Other', status='active'))
        else:
            tx.scoped(TENANT).put('spaces', dict(space_id='private', tenant_id=TENANT,
                owner_user_id=USER if unsafe == 'personal' else None, kind='personal' if unsafe == 'personal' else 'common',
                created_at=AT, retired_at=None, status='active', status_changed_at=AT))
    store.transact(None, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102', action='fixture.seed'), seed)
    if unsafe == 'mesh':
        row = store.read(TENANT, lambda q: q.get('spaces', ('private',)))
        with pytest.raises(StoreError, match='^constraint$'):
            store.transact(TENANT, 2, replace(audit(), event_id='00000000-0000-0000-0000-000000000104', action='fixture.seed'),
                           lambda tx: tx.put('spaces', dict(row) | {'mesh_bound': 1}))
        store.transact(TENANT, 2, replace(audit(), event_id='00000000-0000-0000-0000-000000000104', action='authority.mesh_inventory'),
                       lambda tx: tx.put('spaces', dict(row) | {'mesh_bound': 1}))
        with pytest.raises(StoreError, match='^constraint$'):
            store.transact(TENANT, 3, replace(audit(), event_id='00000000-0000-0000-0000-000000000105', action='authority.mesh_inventory'),
                           lambda tx: tx.put('spaces', dict(row) | {'mesh_bound': 0}))
    transition = replace(audit(), event_id='00000000-0000-0000-0000-000000000103', action='authority.auth_mode')
    before = store.store_version
    with pytest.raises(StoreError, match='^auth_mode_off_unsafe$'):
        store.transact(None, before, transition, lambda tx: tx.set_auth_mode('off'))
    assert store.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch)) == ('on', 0)
    assert store.store_version == before and store.verify_audit()


@pytest.mark.asyncio
async def test_store_local_mode_allows_only_default_tenant_common_spaces(monkeypatch):
    from types import SimpleNamespace
    from hivemind_authority.install import bootstrap
    from live_mem.core import auth_runtime, local_mode
    store = FakeAuthority(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode='off')
    def seed(tx):
        tx.put('tenants', dict(tenant_id='other', name='Other', status='active'))
        for tenant, space in ((TENANT, 'common'), ('other', 'foreign')):
            tx.scoped(tenant).put('spaces', dict(space_id=space, tenant_id=tenant, owner_user_id=None,
                kind='common', created_at=AT, retired_at=None, status='active', status_changed_at=AT))
    store.transact(None, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102', action='fixture.seed'), seed)
    monkeypatch.setattr(local_mode, '_state', None)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: SimpleNamespace(authority=store, _store_only=True))
    local_mode.admit_store_mode(store, 'off')
    assert local_mode.space_visible('common')
    await local_mode.prove_local_effect(1, 'common')
    await local_mode.prove_job_effect({'auth_mode': 'off', 'mode_epoch': 1}, 'common')
    for space in ('foreign', 'missing'):
        assert not local_mode.space_visible(space)
        with pytest.raises(local_mode.LocalModeError, match='^space_unavailable$'):
            await local_mode.prove_local_effect(1, space)
        with pytest.raises(local_mode.LocalModeError, match='^space_unavailable$'):
            await local_mode.prove_job_effect({'auth_mode': 'off', 'mode_epoch': 1}, space)
    def unavailable(*args, **kwargs):
        raise StoreError('audit')
    monkeypatch.setattr(store, 'read', unavailable)
    assert not local_mode.space_visible('common')
    with pytest.raises(local_mode.LocalModeError, match='^mode_unverifiable$'):
        await local_mode.prove_local_effect(1, 'common')
    with pytest.raises(local_mode.LocalModeError, match='^mode_unverifiable$'):
        await local_mode.prove_job_effect({'auth_mode': 'off', 'mode_epoch': 1}, 'common')


@pytest.mark.asyncio
async def test_local_mode_uses_reopened_runtime_store_after_startup_preflight(monkeypatch, tmp_path):
    from types import SimpleNamespace
    from hivemind_authority.install import bootstrap
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core import auth_runtime, local_mode
    path = tmp_path / 'authority.sqlite'
    preflight = SQLiteAuthority(path, DEPLOYMENT)
    bootstrap(preflight, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode='off')
    preflight.transact(TENANT, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102', action='fixture.seed'),
        lambda tx: tx.put('spaces', dict(space_id='common', tenant_id=TENANT, owner_user_id=None, kind='common',
            created_at=AT, retired_at=None, status='active', status_changed_at=AT)))
    monkeypatch.setattr(local_mode, '_state', None)
    local_mode.admit_store_mode(preflight, 'off')
    preflight.close()
    store = SQLiteAuthority(path, DEPLOYMENT)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: SimpleNamespace(authority=store, _store_only=True))
    assert local_mode.space_visible('common')
    await local_mode.prove_local_effect(1, 'common')
    await local_mode.prove_job_effect({'auth_mode': 'off', 'mode_epoch': 1}, 'common')
    foreign = SQLiteAuthority(tmp_path / 'foreign.sqlite', DEPLOYMENT)
    bootstrap(foreign, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode='off')
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: SimpleNamespace(authority=foreign, _store_only=True))
    assert not local_mode.space_visible('common')
    with pytest.raises(local_mode.LocalModeError, match='^mode_changed$'):
        await local_mode.prove_local_effect(1, 'common')
    foreign.close()
    store.close()


def test_auth_mode_cli_reports_unsafe_transition_without_mutation(tmp_path, capsys, monkeypatch):
    from hivemind_authority.install import bootstrap
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.maintenance_cli import authority_main
    from live_mem.core import storage as storage_module
    class EmptyStorage:
        async def list_exact_page(self, prefix, *, start_after, max_keys):
            return (), False
        async def close_exact_io(self):
            pass
    monkeypatch.setattr(storage_module, 'get_storage', lambda: EmptyStorage())
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit())
    store.transact(TENANT, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102', action='fixture.seed'),
        lambda tx: tx.put('spaces', dict(space_id='private', tenant_id=TENANT, owner_user_id=USER, kind='personal',
            created_at=AT, retired_at=None, status='active', status_changed_at=AT)))
    store.close()
    with pytest.raises(SystemExit) as error:
        authority_main(['auth-mode', '--store-path', str(path), '--mode', 'off', '--confirm-core-stopped'])
    assert error.value.code == 1 and capsys.readouterr().err == 'auth_mode_off_unsafe\n'
    reopened = SQLiteAuthority(path, DEPLOYMENT)
    assert reopened.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch)) == ('on', 0)
    assert reopened.store_version == 2 and reopened.verify_audit()
    reopened.close()


def test_off_to_on_reports_and_audits_common_spaces_without_active_grants(tmp_path, capsys, authority_factory):
    import json
    from hashlib import sha256
    from hivemind_authority.audit import encode
    from hivemind_authority.install import bootstrap
    from live_mem.core.maintenance_cli import authority_main
    store = authority_factory(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode='off')
    def seed(tx):
        tx.put('users', dict(user_id=USER, status='pending', origin='install', email='owner@example.org',
                             email_normalized='owner@example.org', created_at=AT, updated_at=AT))
        tx.scoped(TENANT).put('tenant_members', dict(tenant_id=TENANT, user_id=USER, role='manager'))
        tx = tx.scoped(TENANT)
        for name in ('zeta', 'alpha', 'granted'):
            tx.put('spaces', dict(space_id=name, tenant_id=TENANT, owner_user_id=None, kind='common',
                created_at=AT, retired_at=None, status='active', status_changed_at=AT))
        tx.put('grants', dict(grant_id='00000000-0000-0000-0000-000000000009', tenant_id=TENANT,
            subject_kind='user', subject_id=USER, scope_kind='space', scope_id='granted', level='read',
            created_by=None, revoked_at=None))
        tx.put('grants', dict(grant_id='00000000-0000-0000-0000-000000000011', tenant_id=TENANT,
            subject_kind='user', subject_id=USER, scope_kind='space', scope_id='zeta', level='read',
            created_by=None, revoked_at=AT))
    store.transact(None, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102',
                                      action='fixture.seed'), seed)
    if authority_factory.dialect == 'sqlite':
        backend = ['--store-path', str(store.path)]
    else:
        import os
        dsn_file = tmp_path / 'dsn'
        dsn_file.write_text(os.environ['AUTHORITY_POSTGRES_DSN'])
        dsn_file.chmod(0o600)
        backend = ['--postgres-dsn-file', str(dsn_file), '--postgres-schema', store.schema]
    authority_main(['auth-mode', *backend, '--mode', 'on', '--confirm-core-stopped'])
    result = json.loads(capsys.readouterr().out)
    assert result['ungranted_spaces'] == ['alpha', 'zeta']
    with store._session():
        transition = store._db.execute("SELECT detail, at_utc FROM audit_events WHERE action='authority.auth_mode' ORDER BY seq DESC LIMIT 1").fetchone()
    detail = json.loads(transition[0])
    assert detail == {'ungranted_spaces_count': 2, 'ungranted_spaces_digest': sha256(encode(['alpha', 'zeta'])).hexdigest()}
    assert store.verify_audit() and len(store.read(TENANT, lambda q: q.scan('grants'))) == 2
    import asyncio
    from datetime import datetime, timedelta
    from hivemind_authority.export import AuditExporter
    from tests.test_authority_audit import Sink
    # #3279: the CLI stamps the transition with the real clock. Prune one day after it left the
    # default 90-day window, so that only the latest-transition pin keeps it, on any run date.
    pruned_at = datetime.fromisoformat(transition[1]) + timedelta(days=91)
    now = pruned_at.isoformat(timespec='microseconds').replace('+00:00', 'Z')
    async def checkpoint():
        exporter = AuditExporter(store, Sink())
        await exporter.export(shutdown=True)
        return await exporter.prune(replace(audit(), event_id='00000000-0000-0000-0000-000000000105',
            at_utc=now, action='audit.prune'), now=pruned_at)
    assert asyncio.run(checkpoint()).retained_receipts
    authority_main(['auth-mode', *backend, '--mode', 'on', '--confirm-core-stopped', '--resume-report'])
    assert json.loads(capsys.readouterr().out)['ungranted_spaces'] == ['alpha', 'zeta']
    store.transact(TENANT, store.store_version,
        replace(audit(), event_id='00000000-0000-0000-0000-000000000104', at_utc=now, action='fixture.grant'),
        lambda tx: tx.put('grants', dict(grant_id='00000000-0000-0000-0000-000000000010', tenant_id=TENANT,
            subject_kind='user', subject_id=USER, scope_kind='space', scope_id='alpha', level='read', created_by=None, revoked_at=None)))
    with pytest.raises(SystemExit):
        authority_main(['auth-mode', *backend, '--mode', 'on', '--confirm-core-stopped', '--resume-report'])
    capsys.readouterr()
    authority_main(['auth-mode', *backend, '--mode', 'on', '--confirm-core-stopped'])
    assert json.loads(capsys.readouterr().out)['changed'] is False


def test_off_to_on_inventory_drift_refuses_transition(tmp_path, monkeypatch, capsys):
    from hivemind_authority.install import bootstrap
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.maintenance_cli import authority_main
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), auth_mode='off')
    store.close()
    original = SQLiteAuthority.transact
    def race(self, scope, version, event, command):
        if event.action == 'authority.auth_mode':
            other = replace(audit(), event_id='00000000-0000-0000-0000-000000000103',
                            at_utc=event.at_utc, action='fixture.concurrent')
            original(self, TENANT, version, other, lambda tx: tx.put('spaces', dict(space_id='new', tenant_id=TENANT,
                owner_user_id=None, kind='common', created_at=event.at_utc, retired_at=None,
                status='active', status_changed_at=event.at_utc)))
        return original(self, scope, self.store_version, event, command)
    monkeypatch.setattr(SQLiteAuthority, 'transact', race)
    with pytest.raises(SystemExit):
        authority_main(['auth-mode', '--store-path', str(path), '--mode', 'on', '--confirm-core-stopped'])
    assert not capsys.readouterr().out
    reopened = SQLiteAuthority(path, DEPLOYMENT)
    assert reopened.read(None, lambda q: q.auth_mode) == 'off' and reopened.verify_audit()
    reopened.close()


@pytest.mark.parametrize('detail', [
    '{"ungranted_spaces_count":true,"ungranted_spaces_digest":"' + 'a' * 64 + '"}',
    '{"ungranted_spaces_count":1}',
    '{"ungranted_spaces_count":1,"ungranted_spaces_digest":"bad"}',
])
def test_ungranted_report_audit_rejects_malformed_details(detail):
    from hivemind_authority.audit import validate_audit
    with pytest.raises(StoreError, match='^input$'):
        validate_audit(replace(audit(), action='authority.auth_mode', detail=detail))
    valid = '{"ungranted_spaces_count":0,"ungranted_spaces_digest":"' + 'a' * 64 + '"}'
    with pytest.raises(StoreError, match='^input$'):
        validate_audit(replace(audit(), action='other', detail=valid))


# #2655: extends the case above to the two detail keys of the hosted DCR profile audit, admitted on its own action only.
@pytest.mark.parametrize(('action', 'detail', 'admitted'), [
    ('oauth_dcr_profile_set', '{"client_id":"00000000-0000-4000-8000-000000000050","dcr_op":"add"}', True),
    ('oauth_dcr_profile_set', '{"dcr_op":"off"}', True),
    ('oauth_dcr_profile_set', '{"dcr_op":"import"}', True),
    ('oauth_dcr_profile_set', '{"dcr_op":"replace"}', False),
    ('oauth_dcr_profile_set', '{"dcr_op":"remove"}', False),
    ('oauth_dcr_profile_set', '{"client_id":"00000000-0000-4000-8000-000000000050","dcr_op":"off"}', False),
    ('oauth_dcr_profile_set', '{"client_id":"not-a-uuid","dcr_op":"remove"}', False),
    ('oauth_dcr_profile_set', '{"client_id":"00000000-0000-4000-8000-000000000050"}', False),
    ('oauth_client_register', '{"dcr_op":"off"}', False),
])
def test_dcr_profile_audit_detail_is_closed_to_its_action(action, detail, admitted):
    from hivemind_authority.audit import validate_audit
    event = replace(audit(), action=action, detail=detail)
    if admitted:
        assert validate_audit(event)['detail'] == detail
    else:
        with pytest.raises(StoreError, match='^input$'):
            validate_audit(event)


@pytest.mark.parametrize('mesh_present,pending', [(False,False), (True,False), (False,True)])
def test_auth_mode_cli_reinventories_mesh_before_transition(tmp_path, capsys, monkeypatch, mesh_present, pending):
    from types import SimpleNamespace
    from hivemind_authority.install import bootstrap
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.maintenance_cli import authority_main
    from live_mem.core import storage as storage_module
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit())
    row = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common', created_at=AT,
               retired_at=None, status='active', status_changed_at=AT)
    store.transact(TENANT, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000102', action='fixture.seed'),
                   lambda tx: tx.put('spaces', row))
    pointer = None
    if not mesh_present:
        event = replace(audit(), event_id='00000000-0000-0000-0000-000000000103', action='authority.mesh_inventory')
        if pending:
            pointer = event.event_id
            event = replace(event, action='mesh.accept.admit', target_kind='space', target_id='team', outcome='admitted',
                detail=json.dumps(dict(space_id='team', space_incarnation=AT), sort_keys=True, separators=(',', ':')))
        store.transact(TENANT, 2, event, lambda tx: tx.put('spaces', row | {'mesh_bound': 1, 'mesh_transition_id': pointer}))
    store.close()
    class Storage:
        async def list_exact_page(self, prefix, *, start_after, max_keys):
            # Two keys per page: the Mesh key is on the last page of the walk (#3748).
            assert prefix == ''
            keys = [f'aaa{n}/live/note.md' for n in range(5)]
            keys += ['team/_hivemind/membership.json'] if mesh_present else []
            rows = [SimpleNamespace(key=key) for key in sorted(keys) if key > start_after]
            return rows[:2], len(rows) > 2
        async def close_exact_io(self):
            pass
    monkeypatch.setattr(storage_module, 'get_storage', lambda: Storage())
    args = ['auth-mode', '--store-path', str(path), '--mode', 'off', '--confirm-core-stopped']
    with pytest.raises(SystemExit) as error:
        authority_main(args)
    assert error.value.code == 1 and capsys.readouterr().err == 'auth_mode_off_unsafe\n'
    reopened = SQLiteAuthority(path, DEPLOYMENT)
    assert reopened.read(TENANT, lambda q: q.get('spaces', ('team',)))['mesh_bound'] == 1
    assert reopened.read(None, lambda q: q.auth_mode) == 'on'
    assert reopened.read(TENANT, lambda q: q.get('spaces', ('team',)))['mesh_transition_id'] == pointer
    assert reopened.verify_audit()
    reopened.close()




@pytest.mark.parametrize('backend', ['fake', 'sqlite'])
def test_bootstrap_creates_owner_tenant_and_operator_atomically(backend, tmp_path):
    from hivemind_authority.install import bootstrap
    if backend == 'sqlite':
        from hivemind_authority.sqlite import SQLiteAuthority
        store = SQLiteAuthority(tmp_path / 'authority.sqlite', DEPLOYMENT)
    else:
        store = FakeAuthority(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@Example.org', now=AT, audit=audit())
    user = store.read(None, lambda q: q.get('users', (USER,)))
    assert user['status'] == 'pending' and user['email_normalized'] == 'owner@example.org'
    assert store.read(None, lambda q: q.get('operator_grants', (USER,)))['revoked_at'] is None
    assert store.read(TENANT, lambda q: q.get('tenant_members', (TENANT, USER)))['role'] == 'manager'
    assert store.read(None, lambda q: q.default_tenant_id) == TENANT
    assert store.store_version == 1 and store.verify_audit()
    with pytest.raises(ValueError, match='^install_target_not_empty$'):
        bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
                  owner_email='owner@example.org', now=AT, audit=audit())


def test_failed_bootstrap_leaves_store_empty():
    from hivemind_authority.install import bootstrap
    store = FakeAuthority(DEPLOYMENT)
    with pytest.raises(StoreError, match='^input$'):
        bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
                  owner_email='owner@example.org', now=AT,
                  audit=replace(audit(), detail='{"password":"never-audit"}'))
    assert store.store_version == 0
    assert store.read(None, lambda q: q.scan('users')) == ()
    assert store.read(None, lambda q: q.scan('tenants')) == ()


def test_bootstrap_rejects_invalid_owner_and_mismatched_deployment():
    from hivemind_authority.install import InstallError, bootstrap
    store = FakeAuthority(DEPLOYMENT)
    with pytest.raises(InstallError, match='^install_input$'):
        bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
                  owner_email='not-an-email', now=AT, audit=audit())
    with pytest.raises(InstallError, match='^install_target_not_empty$'):
        bootstrap(FakeAuthority(TENANT), deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
                  owner_email='owner@example.org', now=AT, audit=audit())
    assert store.store_version == 0


@pytest.mark.parametrize('backend', ['fake', 'sqlite'])
def test_cli_publishes_complete_sqlite_image_once(tmp_path, capsys, backend):
    import json
    from live_mem import auth_install_cli
    from hivemind_authority.protocol import Snapshot
    target = tmp_path / 'authority.sqlite'
    if backend == 'sqlite':
        from hivemind_authority.sqlite import SQLiteAuthority
        factory = SQLiteAuthority
    else:
        factory = lambda path, deployment: FakeAuthority(deployment)
    assert auth_install_cli.main(['--store-path', str(target), '--owner-email', 'owner@example.org'],
                                 store_factory=factory) == 0
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'ok'
    assert target.stat().st_mode & 0o777 == 0o600
    if backend == 'sqlite':
        from hivemind_authority.schema import open_sqlite
        restored = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    else:
        restored = FakeAuthority(result['deployment_id'])
        restored.restore(Snapshot(result['deployment_id'], AUTHORITY_SCHEMA_VERSION, 1, 'sqlite', target.read_bytes()))
    assert restored.read(None, lambda q: q.get('users', (result['owner_id'],)))['status'] == 'pending'
    from live_mem.core.auth_browser import hashed
    from live_mem.core.auth_local_store import _ref
    from live_mem.core.auth_private_stores import open_private_stores
    challenge_id, token = result['local_setup'].split('.')
    challenge = restored.read(None, lambda q: q.get('local_challenges', (challenge_id,)))
    assert challenge['user_id'] == result['owner_id'] and challenge['operation'] == 'setup'
    assert challenge['secret_hash'] == hashed(token) and challenge['consumed_at'] is None
    stores = open_private_stores(tmp_path, result['deployment_id'])
    try:
        assert stores.local.resolve(_ref(stores.local, challenge_id), challenge_id) == b'{"version":1}'
    finally:
        stores.close()
    assert all(token.encode() not in item.read_bytes() for item in tmp_path.rglob('*') if item.is_file())
    # #1796: the zero-S3 install also binds Graph on the Core volume.
    graph_env = (tmp_path / 'graph' / 'graph.env').read_bytes()
    assert result['deployment_id'].encode() in graph_env and b'HIVEMIND_AUTH_TRANSPORT_TOKEN=' in graph_env
    original = target.read_bytes()
    assert auth_install_cli.main(['--store-path', str(target), '--owner-email', 'owner@example.org'],
                                 store_factory=factory) == 1
    assert target.read_bytes() == original


def test_core_volume_adopt_moves_legacy_credential_and_binds_graph(tmp_path, capsys, emulated_supported_fs, monkeypatch):
    """#1796: explicit, never-generating adoption onto the single Core volume."""
    import json
    import os
    from live_mem import auth_install_cli
    from live_mem.core.secret_fs import lock_name, temp_prefix
    from hivemind_authority.sqlite import SQLiteAuthority
    secret = 'lm_synthetic-legacy-credential'
    monkeypatch.delenv('LONG_EMBEDDED_TOKEN', raising=False)
    tmp_path.chmod(0o700)
    root, legacy = tmp_path / 'core', tmp_path / 'legacy'
    root.mkdir(0o700)
    legacy.mkdir(0o700)
    (legacy / 'long_embedded_token').write_text(secret + '\n')
    (legacy / 'long_embedded_token').chmod(0o600)
    # A non-default store filename (R2-F1): everything follows the given path.
    target = root / 'custom.sqlite'
    adopted = root / 'secrets' / 'long_embedded_token'
    monkeypatch.setenv('LONG_EMBEDDED_TOKEN_FILE', str(adopted))

    def adopt(source=legacy / 'long_embedded_token'):
        argv = ['core-volume', 'adopt', '--store-path', str(target)]
        code = auth_install_cli.main(argv + ([] if source is None else ['--legacy-secret', str(source)]))
        return code, json.loads(capsys.readouterr().out)

    # A store outside the credential's volume root is refused, not half-adopted.
    monkeypatch.setenv('LONG_EMBEDDED_TOKEN_FILE', str(tmp_path / 'secrets' / 'long_embedded_token'))
    assert adopt() == (1, {'refused': 'core_volume_layout'})
    assert not (root / 'secrets').exists()
    monkeypatch.setenv('LONG_EMBEDDED_TOKEN_FILE', str(adopted))
    # A missing legacy credential creates nothing and never generates one.
    assert adopt(legacy / 'absent') == (1, {'refused': 'core_volume_legacy_secret'})
    assert not (root / 'secrets').exists()
    # A killed earlier attempt left only a temporary: the retry cleans it and
    # publishes a single-link file (Core refuses any other link count).
    (root / 'secrets').mkdir(0o700)
    orphan = root / 'secrets' / (temp_prefix('long_embedded_token') + 'a' * 32)
    orphan.write_text(secret)
    orphan.chmod(0o600)
    # Before the store exists (1.6 upgrade): the credential only.
    assert adopt() == (0, {'status': 'ok', 'adopted': True, 'graph_binding': False})
    assert adopted.read_bytes() == secret.encode() and adopted.stat().st_mode & 0o777 == 0o600
    assert adopted.stat().st_nlink == 1
    assert sorted(os.listdir(root / 'secrets')) == sorted(['long_embedded_token', lock_name('long_embedded_token')])
    result = auth_install_cli.install(target, 'owner@example.org', SQLiteAuthority, internal_secret=secret)
    # Rerun is idempotent and derives Graph's binding from the store.
    assert adopt() == (0, {'status': 'ok', 'adopted': False, 'graph_binding': True})
    binding = (root / 'graph' / 'graph.env').read_bytes()
    assert binding == (f'HIVEMIND_AUTH_CORE_URL=http://hivemind:8002\nHIVEMIND_AUTH_DEPLOYMENT_ID='
                       f'{result["deployment_id"]}\nHIVEMIND_AUTH_TRANSPORT_TOKEN="{secret}"\n').encode()
    # A lost binding is republished without the retired volume.
    (root / 'graph' / 'graph.env').unlink()
    assert adopt(None) == (0, {'status': 'ok', 'adopted': False, 'graph_binding': True})
    assert (root / 'graph' / 'graph.env').read_bytes() == binding
    # A fileless deployment: Core uses LONG_EMBEDDED_TOKEN, so the binding does too.
    adopted.rename(root / 'secrets' / 'aside')
    (root / 'graph' / 'graph.env').unlink()
    monkeypatch.setenv('LONG_EMBEDDED_TOKEN', secret)
    assert adopt(legacy / 'absent') == (0, {'status': 'ok', 'adopted': False, 'graph_binding': True})
    assert (root / 'graph' / 'graph.env').read_bytes() == binding and not adopted.exists()
    # A credential the store does not admit is never bound.
    (root / 'graph' / 'graph.env').unlink()
    monkeypatch.setenv('LONG_EMBEDDED_TOKEN', 'lm_not-the-internal-credential')
    assert adopt(None) == (1, {'refused': 'core_volume_secret_mismatch'})
    assert not (root / 'graph' / 'graph.env').exists()
    monkeypatch.delenv('LONG_EMBEDDED_TOKEN')
    # A different credential already on the Core volume is never replaced.
    (root / 'secrets' / 'aside').rename(adopted)
    adopted.write_text('lm_newer-credential')
    assert adopt() == (1, {'refused': 'core_volume_secret_conflict'})
    assert adopted.read_text() == 'lm_newer-credential'


def test_cli_invalid_owner_never_publishes(tmp_path, capsys):
    from live_mem import auth_install_cli
    target = tmp_path / 'authority.sqlite'
    assert auth_install_cli.main(['--store-path', str(target), '--owner-email', 'bad'],
                                 store_factory=lambda path, deployment: FakeAuthority(deployment)) == 1
    assert not target.exists()
    assert 'install_input' in capsys.readouterr().out


def test_cli_rejects_existing_or_invalid_target_before_secret_generation(tmp_path, monkeypatch, capsys):
    from live_mem import auth_install_cli
    from live_mem.core import embedded_secret
    calls = []
    monkeypatch.setattr(embedded_secret, 'resolve_embedded_token', lambda *args, **kwargs: calls.append(True))
    target = tmp_path / 'existing.sqlite'
    target.write_bytes(b'preserve')
    assert auth_install_cli.main(['--store-path', str(target), '--owner-email', 'owner@example.org']) == 1
    assert target.read_bytes() == b'preserve' and not calls
    assert auth_install_cli.main(['--store-path', 'relative.sqlite', '--owner-email', 'owner@example.org']) == 1
    assert not calls
    assert auth_install_cli.main(['--store-path', str(tmp_path / 'new.sqlite'), '--owner-email', 'bad']) == 1
    assert not calls


def test_cli_preserves_published_image_when_directory_sync_is_uncertain(tmp_path, capsys, monkeypatch):
    import os
    from live_mem import auth_install_cli
    target = tmp_path / 'authority.sqlite'
    real_sync = os.fsync
    def fail_directory_sync(fd):
        if target.exists() and os.path.samestat(os.fstat(fd), os.stat(tmp_path)):
            raise OSError('test-only uncertain directory sync')
        real_sync(fd)
    monkeypatch.setattr(auth_install_cli.os, 'fsync', fail_directory_sync)
    assert auth_install_cli.main(['--store-path', str(target), '--owner-email', 'owner@example.org'],
                                 store_factory=lambda path, deployment: FakeAuthority(deployment)) == 1
    assert target.exists() and target.stat().st_size > 0
    assert 'install_publication_uncertain' in capsys.readouterr().out


def test_two_fresh_installers_never_replace_the_winner(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from live_mem.auth_install_cli import install
    target = tmp_path / 'authority.sqlite'
    def attempt():
        try:
            return install(target, 'owner@example.org', lambda path, deployment: FakeAuthority(deployment))
        except ValueError as error:
            return str(error)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    winners = [result for result in results if isinstance(result, dict)]
    assert len(winners) == 1 and results.count('install_target_exists') == 1
    from hivemind_authority.protocol import Snapshot
    winner = winners[0]
    restored = FakeAuthority(winner['deployment_id'])
    restored.restore(Snapshot(winner['deployment_id'], AUTHORITY_SCHEMA_VERSION, 1, 'sqlite', target.read_bytes()))
    assert restored.read(None, lambda q: q.get('users', (winner['owner_id'],))) is not None




@pytest.mark.parametrize('backend', ['fake', 'sqlite'])
def test_fresh_instance_identity_is_immutable_and_audited(backend, tmp_path):
    from hivemind_authority.install import bootstrap
    from uuid import UUID
    if backend == 'fake':
        store = FakeAuthority(DEPLOYMENT)
    else:
        from hivemind_authority.sqlite import SQLiteAuthority
        store = SQLiteAuthority(tmp_path / 'instance.sqlite', DEPLOYMENT)
    instance = '00000000-0000-4000-8000-000000000211'
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit(), instance_id=instance)
    assert store.read(None, lambda q: q.instance_id) == instance
    assert UUID(instance).version == 4 and instance != DEPLOYMENT
    with pytest.raises(StoreError):
        store.transact(None, 1, replace(audit(), event_id='00000000-0000-0000-0000-000000000212'),
                       lambda tx: tx.set_instance_id('00000000-0000-4000-8000-000000000213'))
    assert store.verify_audit()
    if backend == 'fake':
        store._db.execute('UPDATE deployment SET instance_id=?', ('00000000-0000-4000-8000-000000000213',))
    else:
        with store._session(True):
            store._db.execute('UPDATE deployment SET instance_id=?', ('00000000-0000-4000-8000-000000000213',))
    with pytest.raises(StoreError, match='^audit$'):
        store.verify_audit()










def test_installed_owner_first_verified_login_preserves_operator_grant(authority_factory):
    import json
    from hashlib import sha256
    from hivemind_authority.install import bootstrap
    from live_mem.core.auth_oidc_flows import store_begin_oidc_challenge, store_oidc_bound_signin
    from uuid import UUID
    def uid(n):
        return str(UUID(int=n))
    store = authority_factory(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=audit())
    def seed(tx):
        tx.put('oidc_connections', dict(connection_id=uid(5), issuer='https://id.example', client_id='client',
            secret_ref='sealed', allowed_email_domains='["example.org"]', status='active'))
    store.transact(None, store.store_version, replace(audit(), event_id=uid(40), action='seed'), seed)
    doc = {'state': 'state', 'browser': 'browser', 'nonce': 'nonce', 'verifier': 'verifier',
           'login_context': {'version': 4, 'profile': 'standard', 'session_seconds': 3600,
                             'absolute_seconds': 7200, 'confirmation_parent': None},
           'connection': {'issuer': 'https://id.example', 'oidc_connection_id': uid(5),
                          'client': {'client_id': 'client', 'redirect_uri': 'https://core.example/callback'}}}
    sealed = json.dumps(doc).encode()
    store_begin_oidc_challenge(store, AT, uid(44), uid(6), uid(5), 'state', 'browser', 'nonce', 'verifier',
        'secret-ref', sha256(sealed).hexdigest(), 'https://id.example', 'https://core.example/callback',
        '2026-11-02T20:05:00.000000Z', sealed_content=sealed)
    now = '2026-11-02T20:01:00.000000Z'
    claims = dict(issuer='https://id.example', subject='new-subject', email='owner@example.org',
                  email_verified=True, confirmed_at=1793649630)
    result = store_oidc_bound_signin(store, now, uid(45), 'state', 'browser', 'nonce', 'verifier',
        'https://core.example/callback', claims, 3600, absolute_seconds=7200, sealed_content=sealed,
        configured_profile='standard', pending_user_connections={USER: uid(5)}, total=1024, clock=lambda: now)
    assert result['user_id'] == USER
    user, grant = store.read(None, lambda q: (q.get('users', (USER,)), q.get('operator_grants', (USER,))))
    assert user['status'] == 'active' and user['origin'] == 'install' and grant['revoked_at'] is None
    assert store.verify_audit()


def test_offline_local_setup_replaces_undelivered_challenge(tmp_path, capsys):
    import json
    from live_mem.auth_install_cli import main
    from live_mem.core.auth_browser import hashed
    from hivemind_authority.schema import open_sqlite
    target = tmp_path / 'authority.sqlite'
    assert main(['--store-path', str(target), '--owner-email', 'owner@example.org']) == 0
    first = json.loads(capsys.readouterr().out)
    first_id, first_secret = first['local_setup'].split('.')
    store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    version = store.store_version
    store.close()
    frames = {p.relative_to(tmp_path) for p in (tmp_path / 'local').rglob('*')}
    assert main(['local', 'setup', '--store-path', str(target), '--user', 'missing@example.org']) == 1
    assert json.loads(capsys.readouterr().out) == {'refused': 'local_setup_refused'}
    from live_mem.core.auth_private_stores import open_private_stores
    held = open_private_stores(tmp_path, first['deployment_id'])
    try:
        assert main(['local', 'setup', '--store-path', str(target), '--user', 'owner@example.org']) == 1
        assert json.loads(capsys.readouterr().out) == {'refused': 'local_setup_refused'}
    finally:
        held.close()
    store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    assert store.store_version == version
    store.close()
    assert {p.relative_to(tmp_path) for p in (tmp_path / 'local').rglob('*')} == frames
    assert main(['local', 'setup', '--store-path', str(target), '--user', 'owner@example.org']) == 0
    second = json.loads(capsys.readouterr().out)
    second_id, second_secret = second['local_setup'].split('.')
    assert first_id != second_id and first_secret != second_secret
    store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        old, new = store.read(None, lambda q: (q.get('local_challenges', (first_id,)),
                                               q.get('local_challenges', (second_id,))))
        assert old['revoked_at'] is not None and new['revoked_at'] is None
        assert new['secret_hash'] == hashed(second_secret) and new['user_id'] == first['owner_id']
        assert store.verify_audit()
        # ADR-0038 (#2977): a key written before the rule, with another
        # local-part case than the operator types, is still selected.
        from hivemind_authority.protocol import Audit
        IMPORTED, at = '00000000-0000-4000-8000-000000002978', '2026-11-02T20:00:00.000000Z'
        def imported(tx):
            tx.put('users', dict(user_id=IMPORTED, status='pending', origin='import_1_6', email='Ops@example.org',
                                 email_normalized='Ops@example.org', created_at=at, updated_at=at))
            tx.scoped(first['tenant_id']).put('tenant_members', dict(tenant_id=first['tenant_id'], user_id=IMPORTED, role='member'))
        store.transact(None, store.store_version, Audit(
            '00000000-0000-4000-8000-000000002977', at, 'system', first['deployment_id'],
            'system', first['deployment_id'], 'seed', 'deployment', first['deployment_id'], 'success'), imported)
    finally:
        store.close()
    assert all(second_secret.encode() not in item.read_bytes() for item in tmp_path.rglob('*') if item.is_file())
    assert main(['local', 'setup', '--store-path', str(target), '--user', 'ops@example.org']) == 0
    assert json.loads(capsys.readouterr().out)['user_id'] == IMPORTED
    # A second live account differing only by case makes the address ambiguous.
    store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        def twin(tx):
            tx.put('users', dict(user_id='00000000-0000-4000-8000-000000002979', status='pending', origin='import_1_6',
                                 email='OPS@example.org', email_normalized='OPS@example.org', created_at=at, updated_at=at))
        store.transact(None, store.store_version, Audit('00000000-0000-4000-8000-000000002980', at, 'system',
            first['deployment_id'], 'system', first['deployment_id'], 'seed', 'deployment', first['deployment_id'], 'success'), twin)
    finally:
        store.close()
    # Review round 1, F1: each twin stays reachable by its exact stored spelling
    # so an operator can still sign in and resolve; any other spelling refuses.
    assert main(['local', 'setup', '--store-path', str(target), '--user', 'oPS@example.org']) == 1
    assert json.loads(capsys.readouterr().out) == {'refused': 'local_setup_refused'}
    assert main(['local', 'setup', '--store-path', str(target), '--user', 'OPS@example.org']) == 0
    assert json.loads(capsys.readouterr().out)['user_id'] == '00000000-0000-4000-8000-000000002979'


def test_lost_private_stores_require_acknowledgement_and_audited_reinit(tmp_path, capsys, monkeypatch):
    """Reinitialization is explicit, refuses intact stores, and revokes lost setup."""
    import json
    from hivemind_authority.schema import open_sqlite
    from live_mem.auth_install_cli import main
    from live_mem.core.auth_private_stores import open_private_stores

    path = tmp_path / 'authority.sqlite'
    assert main(['--store-path', str(path), '--owner-email', 'owner@example.org']) == 0
    installed = json.loads(capsys.readouterr().out)
    challenge = installed['local_setup'].split('.')[0]
    command = ['private-stores', 'reinit', '--store-path', str(path)]
    assert main(command + ['--acknowledge-loss']) == 1
    capsys.readouterr()
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    version = store.store_version
    store.close()
    for name in ('oidc', 'local'):
        (tmp_path / name).rename(tmp_path / ('retained-' + name))
    assert main(command) == 1
    capsys.readouterr()
    assert not (tmp_path / 'oidc').exists() and not (tmp_path / 'local').exists()
    with monkeypatch.context() as patch:
        def interrupted(*args):
            raise OSError('synthetic crash after audited retirement')
        patch.setattr('live_mem.core.auth_private_stores.create_private_stores', interrupted)
        assert main(command + ['--acknowledge-loss']) == 1
    capsys.readouterr()
    assert not (tmp_path / 'oidc').exists() and not (tmp_path / 'local').exists()
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert store.store_version == version + 1 and store.verify_audit()
        assert store.read(None, lambda q: q.get('local_challenges', (challenge,)))['revoked_at'] is not None
        # An unrelated audit-only record must not change the retry disposition.
        store.append_audit(replace(audit(), event_id='00000000-0000-4000-8000-000000009999',
                                   action='fixture.observation'))
    finally:
        store.close()
    # An interrupted creation may leave one directory; never adopt or erase it.
    partial = tmp_path / 'oidc'
    partial.mkdir(mode=0o700)
    (partial / 'evidence').write_text('retained')
    assert main(command + ['--acknowledge-loss']) == 1
    capsys.readouterr()
    assert (partial / 'evidence').read_text() == 'retained' and not (tmp_path / 'local').exists()
    partial.rename(tmp_path / 'partial-evidence')
    assert main(command + ['--acknowledge-loss']) == 0
    capsys.readouterr()
    stores = open_private_stores(tmp_path, installed['deployment_id'])
    stores.close()
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert store.store_version == version + 1 and store.verify_audit()
        assert store.read(None, lambda q: q.get('local_challenges', (challenge,)))['revoked_at'] is not None
        with store._session() as db:
            assert db.execute("SELECT count(*) FROM audit_events WHERE action='private_store_reinit'").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM audit_events WHERE action='private_store_reinit_complete'").fetchone()[0] == 1
    finally:
        store.close()
    # A second, genuine loss must get its own audit transaction. Simulate an
    # interruption after both replacement directories but before completion.
    for name in ('oidc', 'local'):
        (tmp_path / name).rename(tmp_path / ('second-lost-' + name))
    from hivemind_authority.sqlite import SQLiteAuthority
    append = SQLiteAuthority.append_audit
    def interrupted_completion(self, entry):
        if entry.action == 'private_store_reinit_complete':
            raise OSError('synthetic completion interruption')
        return append(self, entry)
    with monkeypatch.context() as patch:
        patch.setattr(SQLiteAuthority, 'append_audit', interrupted_completion)
        assert main(command + ['--acknowledge-loss']) == 1
    capsys.readouterr()
    assert all((tmp_path / name).is_dir() for name in ('oidc', 'local'))
    assert main(command + ['--acknowledge-loss']) == 1
    capsys.readouterr()
    for name in ('oidc', 'local'):
        (tmp_path / name).rename(tmp_path / ('second-partial-' + name))
    assert main(command + ['--acknowledge-loss']) == 0
    capsys.readouterr()
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert store.store_version == version + 2 and store.verify_audit()
        with store._session() as db:
            assert db.execute("SELECT count(*) FROM audit_events WHERE action='private_store_reinit'").fetchone()[0] == 2
            assert db.execute("SELECT count(*) FROM audit_events WHERE action='private_store_reinit_complete'").fetchone()[0] == 2
    finally:
        store.close()


def test_fresh_off_install_creates_owner_only_when_enabling_auth(tmp_path, capsys):
    import json
    from live_mem.auth_install_cli import install
    from live_mem.core.maintenance_cli import authority_main
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.sqlite import SQLiteAuthority
    path = tmp_path / 'authority.sqlite'
    result = install(path, None, SQLiteAuthority, auth_mode='off', internal_secret='synthetic-internal')
    assert 'owner_id' not in result and 'local_setup' not in result
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert store.read(None, lambda q: (q.auth_mode, q.scan('users'), q.scan('operator_grants'),
                                           q.scan('local_challenges'))) == ('off', (), (), ())
        agents, credentials, machine_grants = store.read(None, lambda q: (
            q.scoped(result['tenant_id']).scan('agents'), q.scoped(result['tenant_id']).scan('credentials'),
            q.scan('agent_operator_grants')))
        assert len(agents) == len(credentials) == len(machine_grants) == 1
        assert agents[0]['kind'] == 'system' and credentials[0]['kind'] == 'internal'
    finally:
        store.close()
    with pytest.raises(SystemExit):
        authority_main(['auth-mode', '--store-path', str(path), '--mode', 'on', '--confirm-core-stopped'])
    capsys.readouterr()
    authority_main(['auth-mode', '--store-path', str(path), '--mode', 'on', '--confirm-core-stopped',
                    '--owner-email', 'owner@example.org'])
    enabled = json.loads(capsys.readouterr().out)
    assert enabled['changed'] and enabled['local_setup'] and enabled['owner_id']
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        mode, users, grants, challenges = store.read(None, lambda q:
            (q.auth_mode, q.scan('users'), q.scan('operator_grants'), q.scan('local_challenges')))
        assert mode == 'on' and len(users) == len(grants) == len(challenges) == 1
        assert users[0]['user_id'] == enabled['owner_id'] and users[0]['status'] == 'pending'
        assert grants[0]['user_id'] == enabled['owner_id'] and challenges[0]['operation'] == 'setup'
        assert enabled['local_setup'] not in str(store.snapshot().data)
    finally:
        store.close()
