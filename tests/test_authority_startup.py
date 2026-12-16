"""Authority startup audit and loader ordering on the shared fake."""
import asyncio
import json
import pytest

from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.protocol import Audit

DEPLOYMENT = '00000000-0000-4000-8000-000000000001'
EVENT = '00000000-0000-0000-0000-000000000101'
AT = '2026-11-02T20:00:00.000000Z'


async def test_startup_rejects_auth_mode_mismatch_before_audit():
    from hivemind_authority.install import bootstrap
    from hivemind_authority.startup import StartupError, start_authority
    store = FakeAuthority(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id='00000000-0000-0000-0000-000000000002',
              user_id='00000000-0000-0000-0000-000000000003', owner_email='owner@example.org', now=AT,
              audit=Audit('00000000-0000-0000-0000-000000000100', AT, 'system', DEPLOYMENT,
                          'system', DEPLOYMENT, 'install', 'deployment', DEPLOYMENT, 'success'), auth_mode='off')
    with pytest.raises(StartupError, match='^startup_identity$'):
        await start_authority(store, None, None, deployment_id=EVENT, image_digest='sha256:' + 'a' * 64,
                              now=AT, event_id=EVENT, storage_mode='sqlite', worker=True)
    with pytest.raises(StartupError, match='^auth_mode_mismatch$'):
        await start_authority(store, None, None, deployment_id=DEPLOYMENT, image_digest='sha256:' + 'a' * 64,
                              now=AT, event_id=EVENT, storage_mode='sqlite', auth_mode='on')
    assert store._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 1


async def test_store_mode_admission_and_deferred_effect_use_durable_epoch(monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    from hivemind_authority.install import bootstrap
    from live_mem.core import local_mode, auth_runtime
    deployment = '00000000-0000-4000-8000-000000000001'
    store = FakeAuthority(deployment)
    event = Audit('00000000-0000-0000-0000-000000000100', AT, 'system', deployment,
                  'system', deployment, 'install', 'deployment', deployment, 'success')
    bootstrap(store, deployment_id=deployment, tenant_id='00000000-0000-0000-0000-000000000002',
              user_id='00000000-0000-0000-0000-000000000003', owner_email='owner@example.org', now=AT,
              audit=event)
    monkeypatch.setattr(local_mode, '_state', None)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: SimpleNamespace(authority=store, _store_only=True))
    assert local_mode.admit_store_mode(store, 'on').epoch == 0
    assert await local_mode.job_hold(None) is None
    transition = replace(event, event_id=EVENT, action='authority.auth_mode')
    store.transact(None, 1, transition, lambda tx: tx.set_auth_mode('off'))
    assert await local_mode.job_hold(None) == 'mode_changed'
    with pytest.raises(local_mode.LocalModeStartupError, match='^auth_mode_mismatch'):
        local_mode.admit_store_mode(store, 'on')
    state = local_mode.admit_store_mode(store, 'off')
    assert state.epoch == 1 and state.origin_instance_id == store.read(None, lambda q: q.instance_id)
    assert state.origin_instance_id != deployment
    await local_mode.prove_local_effect(1)
    caller = local_mode.admit_caller([b'local-agent'])
    assert await local_mode.job_hold(caller.submission()) is None
    fresh = FakeAuthority(deployment)
    bootstrap(fresh, deployment_id=deployment, tenant_id='00000000-0000-0000-0000-000000000002',
              user_id='00000000-0000-0000-0000-000000000003', owner_email='owner@example.org', now=AT,
              audit=event, auth_mode='off')
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: SimpleNamespace(authority=fresh, _store_only=True))
    assert local_mode.admit_store_mode(fresh, 'off').epoch == 1
    assert await local_mode.job_hold(local_mode.admit_caller([b'local-agent']).submission()) is None


async def test_server_mode_guard_uses_store_without_object_journal(tmp_path, monkeypatch):
    from live_mem import server
    from live_mem.config import Settings
    from live_mem.core import local_mode, storage
    from hivemind_authority.sqlite import SQLiteAuthority
    from hivemind_authority.install import bootstrap
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id='00000000-0000-0000-0000-000000000002',
              user_id='00000000-0000-0000-0000-000000000003', owner_email='owner@example.org', now=AT,
              audit=Audit(EVENT, AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                          'install', 'deployment', DEPLOYMENT, 'success'))
    store.close()
    monkeypatch.setattr(server, 'settings', Settings.model_construct(authority_backend='sqlite',
                                                                      authority_store_path=str(path), hivemind_auth='on'))
    monkeypatch.setattr(local_mode, '_state', None)
    monkeypatch.setattr(storage, 'get_storage', lambda: (_ for _ in ()).throw(AssertionError('journal accessed')))
    await server._assert_local_mode_admissible()
    assert local_mode.current_mode_state().mode == 'on'


class NoopJobs:
    def start(self):
        pass

    async def stop(self):
        pass

    async def close(self):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', ['_system/audit/', '_system/audit-namespaces/recovery-1/'])
async def test_startup_audits_image_then_loads_without_touching_legacy_storage(prefix):
    from hivemind_authority.startup import start_authority
    store = FakeAuthority(DEPLOYMENT)
    if prefix != '_system/audit/':
        binding_event = Audit('00000000-0000-0000-0000-000000000100', AT, 'system', DEPLOYMENT,
                              'system', DEPLOYMENT, 'authority.restore', 'deployment', DEPLOYMENT, 'success')
        store.transact(None, 0, binding_event, lambda tx: tx.put('audit_bindings',
            dict(binding_id='current', prefix=prefix, restored_at=AT)))
    class Storage:
        async def read_exact_bytes(self, key, *, max_bytes):
            raise AssertionError('fresh store must not read legacy source or archive')
    class Loader:
        def load(self):
            assert store.verify_audit()
            return ('snapshot', store.store_version)
    result = await start_authority(store, Storage(), Loader(), deployment_id=DEPLOYMENT,
                                   image_digest='sha256:' + 'a' * 64, now=AT, event_id=EVENT,
                                   storage_mode='sqlite', audit_prefix=prefix)
    expected_version = 0 if prefix == '_system/audit/' else 1
    assert result.snapshot == ('snapshot', expected_version) and result.probe is None and store.store_version == expected_version
    row = store._db.execute("SELECT action,detail FROM audit_events WHERE action='startup'").fetchone()
    assert row['action'] == 'startup' and json.loads(row['detail']) == {
        'image_digest': 'sha256:' + 'a' * 64, 'reason': prefix}


async def test_startup_rejects_wrong_prefix_after_recovery_before_audit():
    from hivemind_authority.startup import StartupError, start_authority
    store = FakeAuthority(DEPLOYMENT)
    prefix = '_system/audit-namespaces/recovery-1/'
    audit = Audit(EVENT, AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'authority.restore', 'deployment', DEPLOYMENT, 'success')
    store.transact(None, 0, audit, lambda tx: tx.put('audit_bindings',
        dict(binding_id='current', prefix=prefix, restored_at=AT)))
    class Loader:
        def load(self):
            return 'loaded'
    with pytest.raises(StartupError, match='^startup_audit_prefix$'):
        await start_authority(store, None, Loader(), deployment_id=DEPLOYMENT,
                              image_digest='sha256:' + 'a' * 64, now=AT,
                              event_id='00000000-0000-0000-0000-000000000102', storage_mode='sqlite')
    assert store._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 1
    result = await start_authority(store, None, Loader(), deployment_id=DEPLOYMENT,
                                   image_digest='sha256:' + 'a' * 64, now=AT,
                                   event_id='00000000-0000-0000-0000-000000000103', storage_mode='sqlite',
                                   audit_prefix=prefix)
    assert result.snapshot == 'loaded'


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['fake', 'sqlite'])
async def test_fresh_store_start_uses_real_loader_without_legacy_storage(backend, tmp_path):
    from hivemind_authority.install import bootstrap
    from hivemind_authority.loader import SnapshotLoader
    from hivemind_authority.startup import start_authority
    if backend == 'sqlite':
        from hivemind_authority.sqlite import SQLiteAuthority
        store = SQLiteAuthority(tmp_path / 'authority.sqlite', DEPLOYMENT)
    else:
        store = FakeAuthority(DEPLOYMENT)
    tenant = '00000000-0000-0000-0000-000000000002'
    owner = '00000000-0000-0000-0000-000000000003'
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=tenant, user_id=owner,
              owner_email='owner@example.org', now=AT,
              audit=Audit('00000000-0000-0000-0000-000000000100', AT, 'system', DEPLOYMENT,
                          'system', DEPLOYMENT, 'install', 'deployment', DEPLOYMENT, 'success'))
    if backend == 'sqlite':
        from hivemind_authority.schema import open_sqlite
        store.close()
        store = open_sqlite(tmp_path / 'authority.sqlite', supported_version=AUTHORITY_SCHEMA_VERSION)
    class NoLegacyStorage:
        def __getattr__(self, name):
            raise AssertionError('fresh startup accessed legacy storage')
    result = await start_authority(store, NoLegacyStorage(), SnapshotLoader(store), deployment_id=DEPLOYMENT,
                                   image_digest='sha256:' + 'a' * 64, now=AT, event_id=EVENT,
                                   storage_mode='sqlite')
    assert result.snapshot.store_version == 1
    assert result.snapshot.tables['users'][0]['user_id'] == owner
    assert result.snapshot.tables['users'][0]['status'] == 'pending'
    assert result.snapshot.tables['legacy_imports'] == () and store.verify_audit()


async def test_store_runtime_constructs_and_closes_without_legacy_installation(tmp_path, monkeypatch):
    from live_mem.config import Settings
    from live_mem.core.auth_runtime import AuthRuntime, make_authority_context
    from hivemind_authority.install import bootstrap
    from hivemind_authority.sqlite import SQLiteAuthority
    tenant = '00000000-0000-0000-0000-000000000002'
    owner = '00000000-0000-0000-0000-000000000003'
    store = SQLiteAuthority(tmp_path / 'authority.sqlite', DEPLOYMENT)
    secret = 'internal-secret-for-runtime-test'
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=tenant, user_id=owner,
              owner_email='owner@example.org', now=AT,
              audit=Audit('00000000-0000-0000-0000-000000000100', AT, 'system', DEPLOYMENT,
                          'system', DEPLOYMENT, 'install', 'deployment', DEPLOYMENT, 'success'),
              internal_secret=secret)
    calls = []
    class Storage:
        def __getattr__(self, name):
            raise AssertionError('unexpected legacy storage operation: ' + name)
        async def close_exact_io(self):
            calls.append('storage-close')
    class Jobs(NoopJobs):
        async def reconcile(self):
            assert runtime.state == 'starting'
            calls.append('mesh-reconcile')
        def start(self):
            calls.append('jobs-start')
        async def stop(self):
            calls.append('jobs-stop')
        async def close(self):
            calls.append('jobs-close')
    storage = Storage()
    from live_mem.core.auth_private_stores import create_private_stores
    create_private_stores(tmp_path, DEPLOYMENT).close()
    settings = Settings.model_construct(authority_store_path=str(tmp_path / 'authority.sqlite'))
    runtime = AuthRuntime(settings, storage, None, lambda: AT, authority=store)
    context = make_authority_context(store, storage, image_digest='sha256:' + 'a' * 64,
                                     storage_mode='sqlite', jobs_factory=lambda *args, **kwargs: Jobs())
    await runtime.start(authority_context=context)
    assert runtime.state == 'ready' and not hasattr(runtime, 'installed')
    assert calls.index('mesh-reconcile') < calls.index('jobs-start')
    assert not runtime.oidc_connections and not runtime.oidc_secrets
    assert runtime._initial_authority_snapshot.tables['users'][0]['user_id'] == owner
    assert (await runtime.authenticate(secret, internal=True)).mode == 'internal'
    with pytest.raises(RuntimeError):
        await runtime.authenticate('wrong-secret', internal=True)
    from live_mem import server
    from live_mem.core import auth_runtime, embedded_secret, tokens
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    monkeypatch.setattr(embedded_secret, 'resolve_embedded_token', lambda settings, *, generate: secret)
    def forbid_legacy():
        raise AssertionError('legacy token registry used')
    monkeypatch.setattr(tokens, 'get_token_service', forbid_legacy)
    async with server._lifespan(None):
        assert server._consumed_embedded['token'] == secret
    await runtime.close()
    assert calls == ['mesh-reconcile', 'jobs-start', 'jobs-stop', 'jobs-close', 'storage-close']
    assert runtime.state == 'closed'


@pytest.mark.asyncio
async def test_real_runtime_schedules_its_common_spaces_reconciler(tmp_path, monkeypatch):
    from live_mem.config import Settings
    from live_mem.core.auth_private_stores import create_private_stores
    from live_mem.core.auth_runtime import AuthRuntime, make_authority_context
    from hivemind_authority.install import bootstrap
    from hivemind_authority.sqlite import SQLiteAuthority
    from hivemind_authority.housekeeping import AuthorityJobs
    store = SQLiteAuthority(tmp_path / 'authority.sqlite', DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id='00000000-0000-0000-0000-000000000002',
              user_id='00000000-0000-0000-0000-000000000003', owner_email='owner@example.org', now=AT,
              audit=Audit('00000000-0000-0000-0000-000000000100', AT, 'system', DEPLOYMENT,
                          'system', DEPLOYMENT, 'install', 'deployment', DEPLOYMENT, 'success'))
    create_private_stores(tmp_path, DEPLOYMENT).close()
    class Storage:
        async def close_exact_io(self): pass
    runtime = AuthRuntime(Settings.model_construct(authority_store_path=str(tmp_path / 'authority.sqlite')),
                          Storage(), None, lambda: AT, authority=store)
    from live_mem.core.auth_gc_store import NativeGC as StoreNativeGC
    assert isinstance(runtime.gc, StoreNativeGC)
    context = make_authority_context(store, runtime.storage, image_digest='sha256:' + 'a' * 64,
                                     storage_mode='sqlite')
    jobs = context.jobs
    assert isinstance(jobs, AuthorityJobs)
    calls = []
    monkeypatch.setattr(jobs, 'start', lambda: None)
    async def close(): pass
    monkeypatch.setattr(jobs, 'close', close)
    monkeypatch.setattr(runtime.native.spaces, 'pending_reconciliations', lambda: [('tenant', 'space')])
    async def reconcile(tenant, space, deployment):
        calls.append((tenant, space, deployment))
    monkeypatch.setattr(runtime.native.spaces, 'reconcile', reconcile)
    async def noop(): pass
    jobs.schedule._jobs = tuple((name, action if name == 'reconcile' else noop, interval)
                                for name, action, interval in jobs.schedule._jobs)
    await runtime.start(authority_context=context)
    try:
        assert jobs.reconciler is runtime.native.spaces
        await jobs.schedule.tick()
        assert calls == [('tenant', 'space', DEPLOYMENT)]
    finally:
        await runtime.close()


async def test_serving_factory_starts_store_without_reading_legacy_registry(tmp_path, monkeypatch):
    from live_mem.config import Settings
    # Bind these modules before patching storage so later tests do not retain the fake accessor.
    from live_mem.core import auth_runtime, engines, live, locks, storage
    from hivemind_authority.install import bootstrap
    from hivemind_authority.sqlite import SQLiteAuthority
    tenant = '00000000-0000-0000-0000-000000000002'
    owner = '00000000-0000-0000-0000-000000000003'
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=tenant, user_id=owner,
              owner_email='owner@example.org', now=AT,
              audit=Audit('00000000-0000-0000-0000-000000000100', AT, 'system', DEPLOYMENT,
                          'system', DEPLOYMENT, 'install', 'deployment', DEPLOYMENT, 'success'))
    store.close()
    from live_mem.core.auth_private_stores import create_private_stores
    create_private_stores(tmp_path, DEPLOYMENT).close()
    settings = Settings.model_construct(hivemind_auth='on', storage_backend='sqlite',
        authority_backend='sqlite', authority_store_path=str(path), authority_image_digest='sha256:' + 'a' * 64)
    class Storage:
        async def close_exact_io(self):
            pass
        def __getattr__(self, name):
            raise AssertionError('unexpected legacy storage operation: ' + name)
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr(storage, 'get_storage', lambda: Storage())
    monkeypatch.setattr(locks, 'get_lock_manager', lambda: None)
    async def forbidden(*args, **kwargs):
        raise AssertionError('legacy registry read')
    monkeypatch.setattr(auth_runtime, 'read_store', forbidden)
    original = auth_runtime.make_authority_context
    monkeypatch.setattr(auth_runtime, 'make_authority_context', lambda *args, **kwargs:
                        original(*args, **kwargs, jobs_factory=lambda *a, **kw: NoopJobs()))
    await auth_runtime.start_auth_runtime()
    try:
        runtime = auth_runtime.get_auth_runtime()
        assert runtime.state == 'ready' and runtime.authority.deployment_id == DEPLOYMENT
        assert not hasattr(runtime, 'installed') and runtime._initial_authority_snapshot.tables['users'][0]['user_id'] == owner
    finally:
        await auth_runtime.close_auth_runtime()


@pytest.mark.asyncio
async def test_startup_refuses_missing_image_digest_before_writing():
    from hivemind_authority.startup import StartupError, start_authority
    store = FakeAuthority(DEPLOYMENT)
    with pytest.raises(StartupError, match='^startup_image_digest$'):
        await start_authority(store, None, None, deployment_id=DEPLOYMENT,
                              image_digest='', now=AT, event_id=EVENT, storage_mode='sqlite')
    assert store._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 0


@pytest.mark.asyncio
async def test_startup_refuses_incomplete_import_before_audit_or_loading():
    from hivemind_authority.import_v2 import ImportError
    from hivemind_authority.startup import start_authority
    store = FakeAuthority(DEPLOYMENT)
    audit = Audit(EVENT, AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'import_v2', 'deployment', DEPLOYMENT, 'success')
    store.transact(None, 0, audit, lambda tx: tx.put('legacy_imports',
        dict(import_id='1.6', source_sha256='b' * 64, imported_at=AT, archived_at=None, activated_at=None)))
    class Storage:
        async def read_exact_bytes(self, key, *, max_bytes):
            assert key == '_system/archive/tokens-1.6.json'
            return None
    class Loader:
        def load(self):
            raise AssertionError('must not load a partially archived import')
    with pytest.raises(ImportError, match='^import_archive_incomplete$'):
        await start_authority(store, Storage(), Loader(), deployment_id=DEPLOYMENT,
                              image_digest='sha256:' + 'a' * 64, now=AT,
                              event_id='00000000-0000-0000-0000-000000000102', storage_mode='sqlite')
    assert store._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('reason', ['storage_readback_unqualified', 'storage_list_unqualified',
    'storage_replace_unqualified', 'storage_delete_readback_unqualified'])
async def test_startup_retains_degraded_probe_result_without_losing_snapshot(reason):
    from live_mem.core.storage_probe import ProbeResult
    from hivemind_authority.startup import start_authority
    store = FakeAuthority(DEPLOYMENT)
    class Probe:
        async def establish(self):
            return ProbeResult(False, reason, '_system/storage-probes/test/')
    class Loader:
        def load(self):
            return 'loaded'
    result = await start_authority(store, None, Loader(), deployment_id=DEPLOYMENT,
                                   image_digest='sha256:' + 'a' * 64, now=AT,
                                   event_id=EVENT, probe=Probe(), storage_mode='s3')
    assert result.snapshot == 'loaded'
    assert not result.probe.qualified and result.probe.reason == reason


@pytest.mark.asyncio
async def test_s3_startup_requires_the_process_local_probe():
    from hivemind_authority.startup import StartupError, start_authority
    store = FakeAuthority(DEPLOYMENT)
    with pytest.raises(StartupError, match='^startup_probe_required$'):
        await start_authority(store, None, None, deployment_id=DEPLOYMENT,
                              image_digest='sha256:' + 'a' * 64, now=AT,
                              event_id=EVENT, storage_mode='s3')
    assert store._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('retired', [False, True])
async def test_s3_startup_rejects_an_invalid_probe_result(retired):
    from live_mem.core.storage_probe import ProbeResult
    from hivemind_authority.startup import StartupError, start_authority
    store = FakeAuthority(DEPLOYMENT)
    class Probe:
        async def establish(self):
            # #1827: a provider-refusal code the witness no longer produces is not a valid result.
            return ProbeResult(False, 'storage_create_only_unqualified', '_system/storage-probes/test/') if retired else None
    class Loader:
        def load(self):
            return 'loaded'
    with pytest.raises(StartupError, match='^startup_probe_invalid$'):
        await start_authority(store, None, Loader(), deployment_id=DEPLOYMENT,
                              image_digest='sha256:' + 'a' * 64, now=AT,
                              event_id=EVENT, storage_mode='s3', probe=Probe())


@pytest.mark.asyncio
async def test_s3_startup_probe_never_lists_the_retired_auth_journal():
    from hivemind_authority.startup import start_authority
    from live_mem.core.storage_probe import StorageProbe
    from tests.test_storage_probe import ExactStorage
    store, storage = FakeAuthority(DEPLOYMENT), ExactStorage()
    class Loader:
        def load(self):
            return 'loaded'
    result = await start_authority(store, storage, Loader(), deployment_id=DEPLOYMENT,
                                   image_digest='sha256:' + 'a' * 64, now=AT, event_id=EVENT,
                                   storage_mode='s3', probe=StorageProbe(storage))
    assert result.probe.qualified and result.snapshot == 'loaded'
    listings = [key for operation, key in storage.calls if operation == 'list']
    assert listings and all(key.startswith('_system/storage-probes/') for key in listings)
    assert not any(key.startswith('_system/auth-journal/') for key in listings)


@pytest.mark.asyncio
async def test_assembled_store_context_uses_loader_probe_and_owned_jobs():
    from types import SimpleNamespace
    from live_mem.core.auth_runtime import AuthRuntime, make_authority_context
    from tests.test_storage_probe import ExactStorage
    store, storage, calls = FakeAuthority(DEPLOYMENT), ExactStorage(), []
    class Jobs(NoopJobs):
        def start(self):
            calls.append('started')
    def jobs_factory(actual_store, actual_storage, *, audit_prefix):
        assert actual_store is store and actual_storage is storage
        assert audit_prefix == '_system/audit/'
        return Jobs()
    context = make_authority_context(store, storage, image_digest='sha256:' + 'a' * 64,
                                     storage_mode='s3', jobs_factory=jobs_factory)
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.storage, runtime.clock = store, storage, lambda: AT
    runtime.state, runtime.native_route_ready, runtime.mid = 'cold', False, SimpleNamespace(ready=False)
    await runtime.start(authority_context=context)
    assert runtime.state == 'ready' and runtime.mid.ready and calls == ['started']
    assert runtime._initial_authority_snapshot.store_version == 0
    assert runtime._initial_authority_snapshot.tables['legacy_imports'] == ()
    assert not any(key.startswith('_system/auth-journal/') for operation, key in storage.calls if operation == 'list')


@pytest.mark.parametrize(('digest', 'mode'), [('', 's3'), ('sha256:' + 'a' * 64, 'unknown')])
def test_context_builder_rejects_invalid_configuration_before_jobs(digest, mode):
    from live_mem.core.auth_runtime import make_authority_context
    def unexpected(*args, **kwargs):
        raise AssertionError('jobs must not be constructed')
    with pytest.raises(RuntimeError, match='^auth_runtime_authority$'):
        make_authority_context(object(), object(), image_digest=digest, storage_mode=mode, jobs_factory=unexpected)


def test_context_builder_rejects_overlapping_audit_prefix_before_jobs():
    from live_mem.core.auth_runtime import make_authority_context
    def unexpected(*args, **kwargs):
        raise AssertionError('jobs must not be constructed')
    with pytest.raises(RuntimeError, match='^auth_runtime_authority$'):
        make_authority_context(object(), object(), image_digest='sha256:' + 'a' * 64,
                               storage_mode='sqlite', audit_prefix='_system/audit/overlap/', jobs_factory=unexpected)


@pytest.mark.asyncio
async def test_runtime_store_start_loads_without_legacy_journal_and_degrades_mid():
    from types import SimpleNamespace
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    from live_mem.core.storage_probe import ProbeResult
    store = FakeAuthority(DEPLOYMENT)
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.storage, runtime.clock = store, None, lambda: AT
    runtime.state, runtime.native_route_ready = 'cold', False
    runtime.mid = SimpleNamespace(ready=False)
    class Loader:
        def load(self):
            return 'initial-snapshot'
    class Probe:
        async def establish(self):
            return ProbeResult(False, 'storage_delete_readback_unqualified', '_system/storage-probes/test/')
    context = AuthorityStartContext(Loader(), 'sha256:' + 'a' * 64, 's3', Probe(), NoopJobs())
    await runtime.start(authority_context=context)
    assert runtime.state == 'ready' and runtime.native_route_ready
    assert not runtime.mid.ready and runtime.storage_delete_reason == 'storage_delete_readback_unqualified'
    assert runtime._initial_authority_snapshot == 'initial-snapshot'
    assert store.verify_audit() and store.store_version == 0
    with pytest.raises(RuntimeError, match='^auth_runtime_state$'):
        await runtime.start(authority_context=context)
    assert store._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 1


@pytest.mark.asyncio
async def test_runtime_store_start_quarantines_on_loader_failure():
    from types import SimpleNamespace
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.storage, runtime.clock = FakeAuthority(DEPLOYMENT), None, lambda: AT
    runtime.state, runtime.native_route_ready = 'cold', False
    runtime.storage_delete_qualified = True
    runtime.mid = SimpleNamespace(ready=False)
    class Loader:
        def load(self):
            raise RuntimeError('unavailable')
    with pytest.raises(RuntimeError, match='unavailable'):
        await runtime.start(authority_context=AuthorityStartContext(Loader(), 'sha256:' + 'a' * 64, 'sqlite', jobs=NoopJobs()))
    assert runtime.state == 'quarantine' and not runtime.native_route_ready and not runtime.storage_delete_qualified


@pytest.mark.asyncio
async def test_runtime_retains_probe_when_store_start_is_cancelled():
    from types import SimpleNamespace
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.storage, runtime.clock = FakeAuthority(DEPLOYMENT), None, lambda: AT
    runtime.state, runtime.native_route_ready = 'cold', False
    runtime.mid = SimpleNamespace(ready=False)
    entered = asyncio.Event()
    class Loader:
        def load(self):
            return 'loaded'
    class Probe:
        async def establish(self):
            entered.set()
            await asyncio.Event().wait()
    probe = Probe()
    task = asyncio.create_task(runtime.start(authority_context=AuthorityStartContext(
        Loader(), 'sha256:' + 'a' * 64, 's3', probe, NoopJobs())))
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime._authority_probe is probe
    assert runtime.state == 'quarantine' and not runtime.native_route_ready and not runtime.mid.ready


@pytest.mark.asyncio
async def test_concurrent_store_starts_do_not_duplicate_the_startup_audit():
    from types import SimpleNamespace
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    from live_mem.core.storage_probe import ProbeResult
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.storage, runtime.clock = FakeAuthority(DEPLOYMENT), None, lambda: AT
    runtime.state, runtime.native_route_ready = 'cold', False
    runtime.mid = SimpleNamespace(ready=False)
    entered, release = asyncio.Event(), asyncio.Event()
    class Loader:
        def load(self):
            return 'loaded'
    class Probe:
        async def establish(self):
            entered.set()
            await release.wait()
            return ProbeResult(True, None, '_system/storage-probes/test/')
    context = AuthorityStartContext(Loader(), 'sha256:' + 'a' * 64, 's3', Probe(), NoopJobs())
    first = asyncio.create_task(runtime.start(authority_context=context))
    await entered.wait()
    try:
        with pytest.raises(RuntimeError, match='^auth_runtime_state$'):
            await asyncio.wait_for(runtime.start(authority_context=context), timeout=0.2)
        with pytest.raises(RuntimeError, match='^auth_runtime_state$'):
            await runtime.start()
    finally:
        release.set()
        await first
    assert runtime.state == 'ready'
    assert runtime.authority._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 1


@pytest.mark.asyncio
async def test_store_runtime_without_start_context_fails_closed():
    from live_mem.core.auth_runtime import AuthRuntime
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.state = FakeAuthority(DEPLOYMENT), 'cold'
    with pytest.raises(RuntimeError, match='^auth_runtime_authority$'):
        await runtime.start()


@pytest.mark.asyncio
async def test_store_runtime_refuses_start_without_housekeeping():
    from types import SimpleNamespace
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.storage, runtime.clock = FakeAuthority(DEPLOYMENT), None, lambda: AT
    runtime.state, runtime.native_route_ready, runtime.mid = 'cold', False, SimpleNamespace(ready=False)
    class Loader:
        def load(self):
            return 'loaded'
    with pytest.raises(RuntimeError, match='^auth_runtime_jobs$'):
        await runtime.start(authority_context=AuthorityStartContext(Loader(), 'sha256:' + 'a' * 64, 'sqlite'))
    assert runtime.state == 'quarantine' and not runtime.native_route_ready
    assert runtime.authority._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 0


@pytest.mark.asyncio
async def test_store_start_cannot_reenable_routes_after_shutdown_begins():
    from types import SimpleNamespace
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    from live_mem.core.storage_probe import ProbeResult
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.storage, runtime.clock = FakeAuthority(DEPLOYMENT), None, lambda: AT
    runtime.state, runtime.native_route_ready = 'cold', False
    runtime.mid = SimpleNamespace(ready=False)
    entered, release = asyncio.Event(), asyncio.Event()
    class Loader:
        def load(self):
            return 'loaded'
    class Probe:
        async def establish(self):
            entered.set()
            await release.wait()
            return ProbeResult(True, None, '_system/storage-probes/test/')
    task = asyncio.create_task(runtime.start(authority_context=AuthorityStartContext(
        Loader(), 'sha256:' + 'a' * 64, 's3', Probe(), NoopJobs())))
    await entered.wait()
    runtime.state = 'draining'
    release.set()
    with pytest.raises(RuntimeError, match='^auth_runtime_state$'):
        await task
    assert runtime.state == 'quarantine' and not runtime.native_route_ready and not runtime.mid.ready


@pytest.fixture
def neutral_store_runtime():
    from types import SimpleNamespace
    from live_mem.config import Settings
    class Storage:
        async def close_exact_io(self):
            pass
    return SimpleNamespace(settings=Settings.model_construct(), backend=SimpleNamespace(storage=Storage(), now=AT, objects={}))


@pytest.mark.asyncio
async def test_close_during_store_start_waits_for_probe_before_closing_storage(neutral_store_runtime, monkeypatch):
    import asyncio
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    from live_mem.core.locks import get_lock_manager
    from live_mem.core.storage_probe import ProbeResult
    f = neutral_store_runtime
    runtime = AuthRuntime(f.settings, f.backend.storage, get_lock_manager(), lambda: f.backend.now,
                          authority=FakeAuthority(DEPLOYMENT))
    entered, release = asyncio.Event(), asyncio.Event()
    closed = []
    original_close = runtime.storage.close_exact_io
    async def close_storage():
        closed.append(True)
        await original_close()
    monkeypatch.setattr(runtime.storage, 'close_exact_io', close_storage)
    class Loader:
        def load(self):
            return 'loaded'
    class Probe:
        async def establish(self):
            entered.set()
            await release.wait()
            return ProbeResult(True, None, '_system/storage-probes/test/')
        async def drain(self):
            assert release.is_set()
    starting = asyncio.create_task(runtime.start(authority_context=AuthorityStartContext(
        Loader(), 'sha256:' + 'a' * 64, 's3', Probe(), NoopJobs())))
    await entered.wait()
    closing = asyncio.create_task(runtime.close())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert runtime.state == 'draining' and not closing.done() and not closed
    release.set()
    with pytest.raises(RuntimeError, match='^auth_runtime_state$'):
        await starting
    await closing
    assert runtime.state == 'closed' and not runtime.native_route_ready and closed


@pytest.mark.asyncio
async def test_close_after_cancelled_start_drains_the_owned_probe(neutral_store_runtime, monkeypatch):
    import asyncio
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    from live_mem.core.locks import get_lock_manager
    from live_mem.core.storage_probe import StorageProbe
    from tests.test_storage_probe import ExactStorage
    f = neutral_store_runtime
    runtime = AuthRuntime(f.settings, f.backend.storage, get_lock_manager(), lambda: f.backend.now,
                          authority=FakeAuthority(DEPLOYMENT))
    entered, release = asyncio.Event(), asyncio.Event()
    closed = []
    original_close = runtime.storage.close_exact_io
    async def close_storage():
        closed.append(True)
        await original_close()
    monkeypatch.setattr(runtime.storage, 'close_exact_io', close_storage)
    class DelayedStorage(ExactStorage):
        async def list_exact_objects(self, prefix, *, max_objects):
            entered.set()
            await release.wait()
            return await super().list_exact_objects(prefix, max_objects=max_objects)
    class Loader:
        def load(self):
            return 'loaded'
    probe = StorageProbe(DelayedStorage())
    starting = asyncio.create_task(runtime.start(authority_context=AuthorityStartContext(
        Loader(), 'sha256:' + 'a' * 64, 's3', probe, NoopJobs())))
    await entered.wait()
    starting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await starting
    closing = asyncio.create_task(runtime.close())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert not closing.done() and not closed
    release.set()
    with pytest.raises(RuntimeError, match='^auth_runtime_state$'):
        await closing
    assert closed and runtime.state == 'quarantine'


@pytest.mark.asyncio
async def test_store_jobs_start_and_close_before_exact_storage(neutral_store_runtime, monkeypatch, tmp_path):
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.protocol import Audit
    from hivemind_authority.startup import AuthorityStartContext
    from live_mem.core.auth_runtime import AuthRuntime
    from live_mem.core.locks import get_lock_manager
    f = neutral_store_runtime
    runtime = AuthRuntime(f.settings, f.backend.storage, get_lock_manager(), lambda: f.backend.now,
                          authority=FakeAuthority(DEPLOYMENT))
    from live_mem.core.auth_private_stores import create_private_stores
    create_private_stores(tmp_path, DEPLOYMENT).close()
    runtime._authority_private_root = tmp_path
    calls = []
    class Loader:
        def load(self):
            return 'loaded'
    class Jobs:
        def start(self):
            calls.append('start')
        async def stop(self):
            calls.append('jobs-stop')
        async def close(self):
            actions = [row[0] for row in runtime.authority._db.execute('SELECT action FROM audit_events ORDER BY seq')]
            assert actions == ['startup', 'queue.shutdown']
            calls.append('jobs-close')
    from live_mem.core import consolidation_queue
    class Queue:
        async def close(self):
            deployment = runtime.authority.deployment_id
            runtime.authority.append_audit(Audit('00000000-0000-0000-0000-000000000099', f.backend.now,
                'system', deployment, 'system', deployment, 'queue.shutdown', 'deployment', deployment, 'success'))
            calls.append('queue-close')
    monkeypatch.setattr(consolidation_queue, '_queue_service', Queue())
    original_close = runtime.storage.close_exact_io
    async def close_storage():
        assert calls == ['start', 'jobs-stop', 'queue-close', 'jobs-close']
        calls.append('storage-close')
        await original_close()
    monkeypatch.setattr(runtime.storage, 'close_exact_io', close_storage)
    await runtime.start(authority_context=AuthorityStartContext(Loader(), 'sha256:' + 'a' * 64,
                                                                'sqlite', jobs=Jobs()))
    assert calls == ['start'] and runtime.state == 'ready'
    await runtime.close()
    assert runtime.state == 'closed'
    assert calls == ['start', 'jobs-stop', 'queue-close', 'jobs-close', 'storage-close']




@pytest.mark.asyncio
@pytest.mark.parametrize('schema_drift', [False, True])
async def test_create_app_refuses_missing_authority_store(neutral_store_runtime, tmp_path, monkeypatch, caplog, schema_drift):
    """Pilot bac1f093 replaces the retired v3-factory contract with a store guard."""
    from live_mem import server
    from live_mem.core import auth_runtime, engines, storage
    from hivemind_inference.asgi_lifespan import LifespanGuard
    from tests.test_asgi_lifespan_integration import _lifespan
    f = neutral_store_runtime
    path = tmp_path / 'missing-authority.sqlite'
    if schema_drift:
        import sqlite3
        from hivemind_authority.sqlite import SQLiteAuthority
        SQLiteAuthority(path, '00000000-0000-0000-0000-000000000001').close()
        with sqlite3.connect(path) as db:
            db.execute('CREATE INDEX unexpected_index ON users(email)')
    settings = f.settings.model_copy(update=dict(authority_backend='sqlite',
        admin_bootstrap_key='bootstrap-prepared-test-only-32chars', hivemind_mesh_enabled='false',
        authority_store_path=str(path),
        authority_image_digest='sha256:' + 'a' * 64))
    monkeypatch.setattr(server, 'settings', settings)
    async def unrelated():
        pass
    async def forbidden(*args, **kwargs):
        raise AssertionError('legacy registry accessed')
    monkeypatch.setattr(auth_runtime, 'read_store', forbidden)
    def forbidden_storage():
        raise AssertionError('storage accessed')
    monkeypatch.setattr(storage, 'get_storage', forbidden_storage)
    monkeypatch.setattr(engines, 'get_storage', forbidden_storage)
    for name in ('_validate_inference_startup', '_start_mid_archive_projection',
                 '_stop_mid_archive_projection', '_close_inference_runtime'):
        monkeypatch.setattr(server, name, unrelated)
    before = dict(f.backend.objects)
    app = server.create_app()
    assert isinstance(app, LifespanGuard)
    life = _lifespan(app)
    await life.startup()
    try:
        assert life.should_exit
        assert ('schema_mismatch' if schema_drift else 'authority_schema_unavailable') in caplog.text
        assert path.exists() == schema_drift
        assert f.backend.objects == before
    finally:
        await life.shutdown()
    assert auth_runtime.get_auth_runtime() is None


from tests.exact_storage_fixtures import backend, conditioned as neutral_conditioned

@pytest.fixture
def neutral_factory(neutral_conditioned, tmp_path, monkeypatch):
    from types import SimpleNamespace
    import asyncio
    from datetime import datetime, timezone
    from live_mem.core import storage, locks, tokens, space
    from live_mem.config import get_settings
    from live_mem.core.operational import OperationalRuntime, initialize
    b = neutral_conditioned
    b.pages = None
    b.now = '2026-11-02T20:00:00.000000Z'
    b.lock = asyncio.Lock()
    operational = tmp_path / 'operational'
    # GitHub-hosted runners place tmp_path on overlayfs. This fixture owns the
    # directory and exercises authority admission, not overlay durability.
    from live_mem.core import operational as operational_module
    filesystem = operational_module._local_filesystem
    def fixture_filesystem(path):
        kind = filesystem(path)
        return 'local' if path == operational and kind == 'overlay' else kind
    monkeypatch.setattr(operational_module, '_local_filesystem', fixture_filesystem)
    from hivemind_storage import sqlite as sqlite_module
    sqlite_filesystem = sqlite_module._local_filesystem
    def fixture_sqlite_filesystem(path):
        kind = sqlite_filesystem(path)
        return 'local' if path == operational and kind == 'overlay' else kind
    monkeypatch.setattr(sqlite_module, '_local_filesystem', fixture_sqlite_filesystem)
    original = OperationalRuntime.start
    async def start(owner):
        if not operational.exists():
            operational.mkdir(mode=0o700)
            initialize(owner.settings)
        await original(owner)
    monkeypatch.setattr(OperationalRuntime, 'start', start)
    secret = 'lm_prepared_internal_test_only'
    settings = get_settings().model_copy(update={'admin_bootstrap_key':'bootstrap-prepared-test-only-32chars',
        'long_embedded_token':secret, 'hivemind_mesh_enabled':'false', 'operational_directory':str(operational)})
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr(storage, 'get_storage', lambda: b.storage)
    monkeypatch.setattr(tokens, 'get_storage', lambda: b.storage)
    monkeypatch.setattr(space, 'get_storage', lambda: b.storage)
    monkeypatch.setattr('live_mem.core.live.get_storage', lambda: b.storage)
    manager = locks.LockManager()
    manager._tokens_lock = b.lock
    monkeypatch.setattr(locks, 'get_lock_manager', lambda: manager)
    monkeypatch.setattr(tokens, 'get_lock_manager', lambda: SimpleNamespace(tokens=b.lock))
    def listing(**kw):
        entries = [{'Key':k, 'Size':len(v), 'ETag':b.etag, 'LastModified':datetime(2026, 1, 1, tzinfo=timezone.utc)}
                   for k,v in sorted(b.objects.items()) if k.startswith(kw['Prefix']) and k > kw.get('StartAfter', '')]
        if kw.get('Delimiter'):
            prefixes = sorted({k.split('/')[0]+'/' for k in b.objects if '/' in k})
            return {'IsTruncated':False, 'CommonPrefixes':[{'Prefix':p} for p in prefixes]}
        start = int(kw.get('ContinuationToken', 0)); end = start + kw.get('MaxKeys', 1000)
        result = {'IsTruncated':end < len(entries), 'Contents':entries[start:end]}
        if result['IsTruncated']: result['NextContinuationToken'] = str(end)
        return result
    b.listing = listing
    for client in b.clients: client.list_objects_v2 = listing
    return SimpleNamespace(backend=b, settings=settings, secret=secret)


async def run_store_admission(neutral_factory, tmp_path, monkeypatch, imported, *, carrier=None, expect_invalid_oauth=False,
                              mesh=None, dcr=False):
    from live_mem import server
    import hashlib
    from live_mem.core import auth_runtime
    from hivemind_authority.install import bootstrap
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    from tests.test_asgi_lifespan_integration import _lifespan
    from tests.test_authority_startup import NoopJobs
    from hivemind_inference import maintenance
    def forbid_factory_owner(*args, **kwargs):
        raise AssertionError('legacy maintenance owner constructed')
    monkeypatch.setattr(maintenance, 'factory_owner', forbid_factory_owner)
    f = neutral_factory
    deployment, tenant, owner = DEPLOYMENT, '00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000003'
    now = '2026-11-02T20:00:00.000000Z'
    path = tmp_path / 'authority.sqlite'
    bearer = 'synthetic-mcp-bearer'
    if imported == 'installer':
        from live_mem.auth_install_cli import install
        from hivemind_authority.schema import open_sqlite
        ids = install(path, 'owner@example.org', SQLiteAuthority, internal_secret=f.secret)
        deployment, tenant, owner = ids['deployment_id'], ids['tenant_id'], ids['owner_id']
        store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
        from uuid import uuid4
        from datetime import datetime, timezone, timedelta
        from live_mem.core.auth_browser import hashed
        from live_mem.core.auth_native import store_owned_agent, store_issue_credential
        now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
        expiry = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(timespec='microseconds').replace('+00:00', 'Z')
        agent, credential, grant, session = (str(uuid4()) for _ in range(4))
        if dcr:
            from pathlib import Path
            registration_client = str(uuid4())
            registration_redirect = 'https://connector.example/callback'
            oauth_file = Path(f.settings.auth_runtime_oauth_policy_file)
            oauth_policy = json.loads(oauth_file.read_text())
            oauth_policy['dcr'] = dict(tenant_id=tenant, clients=[dict(client_id=registration_client,
                                                                       redirect_uri=registration_redirect)])
            oauth_file.write_text(json.dumps(oauth_policy))
        def seed(tx):
            user = dict(tx.get('users', (owner,)))
            tx.put('users', user | {'status':'active', 'updated_at':now})
            q = tx.scoped(tenant)
            q.put('spaces', dict(space_id='team0', tenant_id=tenant, owner_user_id=None, kind='common',
                created_at=now, status_changed_at=now, retired_at=None, status='active'))
            q.put('grants', dict(grant_id=grant, tenant_id=tenant, subject_kind='user', subject_id=owner,
                scope_kind='space', scope_id='team0', level='manage', created_by=owner, revoked_at=None))
            q.put('browser_sessions', dict(session_id=session, tenant_id=tenant, user_id=owner,
                cookie_hash=hashed('cookie'), csrf_hash=hashed('csrf'), auth_profile='local', connection_id=None,
                subject=None, authentication_at=now, issued_at=now, expires_at=expiry, original_not_after=expiry,
                updated_at=now, revoked_at=None, parent_session_id=None))
            if dcr:
                q.put('oauth_clients', dict(client_id=registration_client, tenant_id=tenant, protocol_client_id=registration_client,
                    client_kind='web_public', registration_mode='static', redirect_uris=registration_redirect,
                    scope='hivemind:read', resource_uri='https://core.test/mcp', policy_sha256='a' * 64,
                    metadata_sha256=None, revision=1, status='active'))
        store.transact(None, store.store_version, Audit(str(uuid4()), now, 'system', deployment,
            'system', deployment, 'fixture', 'deployment', deployment, 'success'), seed)
        store_owned_agent(store, 'cookie', 'csrf', now, str(uuid4()), agent, 'agent0',
            ({'resource_kind':'space', 'resource_id':'team0', 'actions':['read','write']},))
        bearer = store_issue_credential(store, 'cookie', 'csrf', now, str(uuid4()), agent, credential, expiry)['secret']
    else:
        store = SQLiteAuthority(path, deployment)
    audit = Audit('00000000-0000-0000-0000-000000000101', now, 'system', deployment,
                  'system', deployment, 'import_v2' if imported is True else 'install', 'deployment', deployment, 'success')
    if imported is True:
        from dataclasses import replace
        from hivemind_authority.import_v2 import prepare, apply
        from live_mem.core.models import TokenInfo, TokensStore
        spaces = tuple(f'team{i}' for i in range(18))
        rows = [TokenInfo(hash='sha256:' + (hashlib.sha256(b'synthetic-mcp-bearer').hexdigest() if i == 0 else f'{i+1:064x}'), name=f'agent{i}', email=f'user{i % 30}@example.org',
                          permissions=['read', 'write'], space_ids=[spaces[i % len(spaces)]]) for i in range(100)]
        rows.append(TokenInfo(hash='sha256:' + hashlib.sha256(f.secret.encode()).hexdigest(), name='internal-long',
                              email='', permissions=['read', 'write'], space_ids=[]))
        data = TokensStore(tokens=rows).model_dump_json().encode()
        plan = prepare(data, deployment_id=deployment, tenant_id=tenant, spaces=spaces, now=now, internal_secret=f.secret)
        apply(store, plan, plan.review_sha256, audit)
        for index, (field, action) in enumerate((('archived_at', 'import_archive'), ('activated_at', 'import_activate')), 2):
            receipt = store.read(None, lambda q: dict(q.get('legacy_imports', ('1.6',))))
            store.transact(None, store.store_version,
                replace(audit, event_id=f'00000000-0000-4000-8000-{index:012d}', action=action),
                lambda tx, row=receipt, key=field: tx.put('legacy_imports', row | {key: now}))
        f.backend.objects['_system/archive/tokens-1.6.json'] = data
    elif imported is False:
        bootstrap(store, deployment_id=deployment, tenant_id=tenant, user_id=owner,
                  owner_email='owner@example.org', now=now, internal_secret=f.secret, audit=audit)
    if imported != 'installer':
        from live_mem.core.auth_private_stores import create_private_stores
        create_private_stores(tmp_path, deployment).close()
    if mesh is not None:
        from uuid import uuid4
        event_id = str(uuid4())
        detail = json.dumps(dict(space_id=mesh.space_id, space_incarnation=now, request_sha256='a'*64,
            mesh_owner=json.dumps(mesh.owner, sort_keys=True, separators=(',', ':'))), sort_keys=True, separators=(',', ':'))
        store.transact(None, store.store_version, Audit(event_id, now, 'system', deployment, 'system', deployment,
            'mesh.invitation.admit', 'space', mesh.space_id, 'admitted', detail),
            lambda q: q.scoped(tenant).put('spaces', dict(space_id=mesh.space_id, tenant_id=tenant,
                owner_user_id=None, kind='common', created_at=now, status_changed_at=now, retired_at=None,
                status='active', mesh_bound=1, mesh_transition_id=event_id)))
        f.backend.objects.update({key:value.encode() if isinstance(value, str) else value for key,value in mesh.objects.items()})
        def mesh_head(**kw):
            if kw['Key'] not in f.backend.objects:
                from botocore.exceptions import ClientError
                raise ClientError({'Error':{'Code':'404'}, 'ResponseMetadata':{'HTTPStatusCode':404}}, 'HeadObject')
            return {'ContentLength':len(f.backend.objects[kw['Key']])}
        for adapter in f.backend.clients:
            adapter.head_object = mesh_head
    store.close()
    settings = f.settings.model_copy(update=dict(authority_backend='sqlite', authority_store_path=str(path),
                                                  authority_image_digest='sha256:' + 'a' * 64))
    if mesh is not None:
        from live_mem.mesh import config as mesh_config, authority_store
        settings = settings.model_copy(update=dict(hivemind_mesh_enabled='true', long_embedded_token_file=str(tmp_path/'token')))
        monkeypatch.setattr(mesh_config, 'load_mesh_config', lambda _: mesh.config)
        monkeypatch.setattr(mesh_config, 'load_mesh_environment', lambda: {})
        recover = authority_store.recover_pending
        mesh.states = []
        async def observed_recovery(runtime, service, **kw):
            mesh.states.append(runtime.state)
            result = await recover(runtime, service, **kw)
            mesh.readiness = await service.inspect_source_eligibility(mesh.space_id)
            return result
        monkeypatch.setattr(authority_store, 'recover_pending', observed_recovery)
    monkeypatch.setattr(server, 'settings', settings)
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    original = auth_runtime.make_authority_context
    def jobs_factory(*args, **kw):
        if mesh is None:
            return NoopJobs()
        from hivemind_authority.housekeeping import AuthorityJobs
        class Exporter:
            async def export(self, **kw):
                pass
            async def prune(self, *args, **kw):
                pass
        async def snapshot(*args, **kw):
            pass
        return AuthorityJobs(*args, **kw, exporter=Exporter(), snapshot=snapshot)
    monkeypatch.setattr(auth_runtime, 'make_authority_context', lambda *args, **kw:
                        original(*args, **kw, jobs_factory=jobs_factory))
    async def forbidden(*args, **kwargs):
        raise AssertionError('legacy registry accessed')
    monkeypatch.setattr(auth_runtime, 'read_store', forbidden)
    async def unrelated():
        pass
    for name in ('_validate_inference_startup', '_start_mid_archive_projection',
                 '_stop_mid_archive_projection', '_close_inference_runtime'):
        monkeypatch.setattr(server, name, unrelated)
    observed = []
    from live_mem.core.storage import StorageService
    exact_listing = StorageService.list_exact_objects
    async def guarded_exact_list(self, prefix, **kwargs):
        observed.append(prefix)
        if prefix.startswith('_system/auth-journal/'):
            raise AssertionError('legacy auth journal listed')
        return await exact_listing(self, prefix, **kwargs)
    monkeypatch.setattr(StorageService, 'list_exact_objects', guarded_exact_list)
    original_listing = f.backend.listing
    def list_guard(**kw):
        observed.append(kw.get('Prefix', ''))
        if kw.get('Prefix', '').startswith('_system/auth-journal/'):
            raise AssertionError('legacy auth journal listed')
        return original_listing(**kw)
    for client in f.backend.clients:
        client.list_objects_v2 = list_guard
    app = server.create_app()
    life = _lifespan(app)
    from time import perf_counter
    started = perf_counter()
    await life.startup()
    try:
        if expect_invalid_oauth:
            assert life.should_exit and auth_runtime.get_auth_runtime() is None
            return
        assert not life.should_exit
        runtime = auth_runtime.get_auth_runtime()
        assert runtime.state == 'ready' and not hasattr(runtime, 'installed')
        if mesh is not None:
            assert mesh.states == ['starting']
            row = runtime.authority.read(tenant, lambda q: q.get('spaces', (mesh.space_id,)))
            assert row['mesh_bound'] == 1 and row['mesh_transition_id'] is None, mesh.readiness
            rows = runtime.authority.read(None, lambda q: [dict(r) for r in q.store._db.execute(
                "SELECT action,outcome,detail FROM audit_events WHERE action LIKE 'mesh.recovery.%'")])
            assert {(r['action'], r['outcome']) for r in rows} == {
                ('mesh.recovery.attempt', 'attempted'), ('mesh.recovery.reconcile', 'committed')}
            assert len(rows) == 2 and all(json.loads(r['detail'])['settles_event_id'] == event_id for r in rows)
        assert perf_counter() - started < 5
        if imported:
            assert len(runtime._initial_authority_snapshot.tables['agents']) == (101 if imported is True else 2)
            import httpx
            def response_message(response):
                if response.headers['content-type'].startswith('text/event-stream'):
                    return next(json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: '))
                return response.json()
            f.backend.objects['team0/_meta.json'] = json.dumps({'space_id':'team0', 'created_at':now}).encode()
            def head_object(**kw):
                if kw['Key'] not in f.backend.objects:
                    from botocore.exceptions import ClientError
                    raise ClientError({'Error': {'Code':'404'}, 'ResponseMetadata': {'HTTPStatusCode':404}}, 'HeadObject')
                return {'ContentLength':len(f.backend.objects[kw['Key']])}
            for adapter in f.backend.clients:
                adapter.head_object = head_object
            headers = {'Accept':'application/json, text/event-stream', 'Authorization':'Bearer ' + bearer}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://localhost') as client:
                if settings.auth_runtime_oauth_policy_file:
                    metadata = await client.get('/.well-known/oauth-authorization-server')
                    assert metadata.status_code == 200 and metadata.json()['issuer'] == 'https://core.test'
                    # #2295: grants a client document may declare never widen what Hivemind issues.
                    assert metadata.json()['grant_types_supported'] == ['authorization_code', 'refresh_token']
                    assert runtime.native.oauth is not None
                    clients = [('client', 'https://client.example/cb')]
                    if dcr:
                        assert metadata.json()['registration_endpoint'] == 'https://core.test/oauth/register'
                        registered = await client.post('https://core.test/oauth/register', json={
                            'redirect_uris': [registration_redirect], 'token_endpoint_auth_method': 'none',
                        })
                        assert registered.status_code == 201, registered.text
                        assert registered.json()['client_id'] == registration_client
                        clients.append((registered.json()['client_id'], registration_redirect))
                    else:
                        assert 'registration_endpoint' not in metadata.json()
                    refused = await client.post('https://core.test/oauth/token', data={'grant_type': 'authorization_code'})
                    assert refused.status_code == 400 and refused.json()['error'] == 'invalid_request'
                    from hivemind_identity.authority_values import ResourceCeilingValue
                    from live_mem.core.auth_oauth_values import code_verifier
                    from urllib.parse import parse_qs, urlsplit
                    policy = runtime.native.oauth.policy
                    def register(tx):
                        tx.scoped(tenant).put('oauth_clients', dict(client_id=str(uuid4()), tenant_id=tenant,
                            protocol_client_id='client', client_kind='native_public', registration_mode='static',
                            redirect_uris='https://client.example/cb', scope='hivemind:read hivemind:write',
                            resource_uri=policy.resource, policy_sha256=policy.sha256, metadata_sha256=None,
                            revision=1, status='active'))
                    stamp = runtime.clock()
                    runtime.authority.transact(None, runtime.authority.store_version,
                        Audit(str(uuid4()), stamp, 'system', deployment, 'system', deployment,
                              'fixture', 'deployment', deployment, 'success'), register)
                    for index, (client_id, callback) in enumerate(clients):
                        params = dict(response_type='code', client_id=client_id, redirect_uri=callback,
                                      code_challenge=code_verifier('x'*43), code_challenge_method='S256',
                                      resource=policy.resource, scope='hivemind:read')
                        consent = await runtime.native.oauth.consent(str(uuid4()), 'cookie', params,
                            {'new_agent_name': f'oauth-agent-{index}'}, (ResourceCeilingValue('space', 'team0', ('read',)),), csrf='csrf')
                        code = parse_qs(urlsplit(consent['redirect']).query)['code'][0]
                        exchanged = await client.post('https://core.test/oauth/token', data=dict(grant_type='authorization_code',
                            code=code, code_verifier='x'*43, client_id=client_id, redirect_uri=callback))
                        assert exchanged.status_code == 200, exchanged.text
                        oauth_bearer = exchanged.json()['access_token']
                        oauth_init = await client.post('/mcp', headers={'Accept':headers['Accept'], 'Authorization':'Bearer '+oauth_bearer},
                            json={'jsonrpc':'2.0', 'id':7, 'method':'initialize', 'params':{'protocolVersion':'2025-06-18',
                                  'capabilities':{}, 'clientInfo':{'name':'oauth-test', 'version':'1'}}})
                        assert oauth_init.status_code == 200, oauth_init.text
                before_denials = dict(f.backend.objects)
                for candidate in ((carrier,) if carrier else ('cookie', 'query')):
                    denied_headers = {'Accept':headers['Accept']}
                    url = '/mcp'
                    if candidate == 'cookie': denied_headers['Cookie'] = 'livemem_auth=' + bearer
                    else: url += '?token=' + bearer
                    denied = await client.post(url, headers=denied_headers, json={'jsonrpc':'2.0','id':1,'method':'initialize',
                        'params':{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'test','version':'1'}}})
                    assert denied.status_code == 401
                    assert f.backend.objects == before_denials
                # #3123: a managed token cannot open a Portal session. /api/login refuses it before reading the
                # body, whatever the body holds, and sets no cookie; the same token in a cookie still opens nothing.
                for body in ({'token': bearer}, {'token': 'not-a-token'}, None):
                    login = await client.post('/api/login', json=body) if body else await client.post(
                        '/api/login', content=b'{', headers={'Content-Type': 'application/json'})
                    assert login.status_code == 403, login.text
                    assert login.json()['error'] == 'portal_token_sign_in_unavailable'
                    assert 'set-cookie' not in login.headers
                portal_tool = await client.post('/api/tool', headers={'Cookie': 'livemem_auth=' + bearer},
                                                json={'tool': 'system_whoami', 'arguments': {}})
                assert portal_tool.status_code == 401
                assert f.backend.objects == before_denials
                if carrier:
                    return
                response = await client.post('/mcp', headers=headers, json={'jsonrpc':'2.0','id':1,'method':'initialize',
                    'params':{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'test','version':'1'}}})
                assert response.status_code == 200, response.text
                headers.update({'Mcp-Session-Id':response.headers['mcp-session-id'], 'Mcp-Protocol-Version':'2025-06-18'})
                await client.post('/mcp', headers=headers, json={'jsonrpc':'2.0','method':'notifications/initialized'})
                response = await client.post('/mcp', headers=headers, json={'jsonrpc':'2.0','id':2,'method':'tools/list','params':{}})
                listed = {tool['name'] for tool in response_message(response)['result']['tools']}
                from live_mem.tools.exposure import DISCOVERY_NAMES_BY_PERMISSION
                owned_tools = {'space_personal', 'publication_draft', 'publication_revise', 'publication_submit',
                    'publication_cancel', 'publication_apply', 'publication_get', 'publication_list',
                    'publication_review', 'publication_policy_get', 'publication_policy_set'}
                # #2500: receipted SHORT tools are not offered on the 1.7 line.
                # #3621: long_push, admitted at write behind the ready native route, is advertised too.
                assert listed == set(DISCOVERY_NAMES_BY_PERMISSION['read']) | {'short_note', 'long_push'} | owned_tools
                assert not {'short_note_once', 'short_note_receipt'} & listed
                response = await client.post('/mcp', headers=headers, json={'jsonrpc':'2.0','id':3,'method':'tools/call',
                    'params':{'name':'short_note','arguments':{'space_id':'team0','category':'observation','content':'vrai bearer → vraie note','tags':'vertical'}}})
                result = json.loads(response_message(response)['result']['content'][0]['text'])
                assert result['status'] == 'created', result
                key = 'team0/live/' + result['filename']
                puts = [kw for op, kw in f.backend.calls if op == 'put' and kw['Key'] == key]
                assert len(puts) == 1 and puts[0]['ContentType'] == 'text/plain; charset=utf-8'
                assert puts[0]['IfNoneMatch'] == '*'
                body = f.backend.objects[key].decode()
                assert body.endswith('vrai bearer → vraie note')
                from live_mem.core.auth_authorship import read_author
                author = read_author(body)
                assert author.agent_id == result['agent']
                assert author.owner_id == result['agent'] and author.agent == 'agent0'
                assert author.authorship_version == 2
                assert author.origin_instance_id == runtime._initial_authority_snapshot.deployment['instance_id']
                tail = runtime.authority.read(None, lambda q: q.audit_tail())
                written = runtime.authority.read(None, lambda q: q.audit_event(tail['event_id']))
                assert written['action'] == 'short.write' and written['outcome'] == 'committed'
                assert written['actor_id'] == result['agent'] and written['target_id'] == key
                assert json.loads(written['detail'])['content_sha256'] == hashlib.sha256(f.backend.objects[key]).hexdigest()
        assert (await runtime.authenticate(f.secret, internal=True)).mode == 'internal'
        assert not any(prefix.startswith('_system/auth-journal/') for prefix in observed)
    finally:
        await life.shutdown()
    assert auth_runtime.get_auth_runtime() is None
    if imported:
        from live_mem.core.storage import StorageService
        f.backend.storage = StorageService()
        for adapter in f.backend.clients:
            adapter.list_objects_v2 = list_guard
            adapter.head_object = head_object
        second_app = server.create_app()
        second = _lifespan(second_app)
        await second.startup()
        try:
            assert not second.should_exit
            from live_mem.core.auth_policy import store_admit
            restarted = auth_runtime.get_auth_runtime()
            identity = restarted.authority.read(None, lambda q: store_admit(
                q, 'credential', 'sha256:' + hashlib.sha256(bearer.encode()).hexdigest(), restarted.clock()))
            assert identity.principal_id == result['agent']
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=second_app), base_url='http://localhost') as client:
                response = await client.post('/mcp', headers={'Accept':'application/json, text/event-stream',
                    'Authorization':'Bearer ' + bearer}, json={'jsonrpc':'2.0','id':1,'method':'initialize',
                    'params':{'protocolVersion':'2025-06-18','capabilities':{},'clientInfo':{'name':'test','version':'1'}}})
                assert response.status_code == 200, response.text
            assert len([kw for op, kw in f.backend.calls if op == 'put' and kw['Key'] == key]) == 1
            assert not any(prefix.startswith('_system/auth-journal/') for prefix in observed)
        finally:
            await second.shutdown()
        assert auth_runtime.get_auth_runtime() is None




@pytest.mark.asyncio
@pytest.mark.parametrize('imported', [False, True])
async def test_create_app_starts_authority_store_without_legacy_registry(neutral_factory, tmp_path, monkeypatch, imported):
    await run_store_admission(neutral_factory, tmp_path, monkeypatch, imported)


@pytest.mark.asyncio
@pytest.mark.parametrize('dcr', [False, True], ids=['existing-policy', 'dcr-with-cimd'])
async def test_store_runtime_loads_oauth_policy_and_serves_real_http(neutral_factory, tmp_path, monkeypatch, dcr):
    # #3055: the documented defaults (90 days, 500 families, 16 per agent) start the server.
    policy = {'version': 1, 'issuer': 'https://core.test', 'code_lifetime_seconds': 60,
              'access_lifetime_seconds': 3600, 'family_lifetime_seconds': 7776000,
              'max_active_families': 500, 'max_active_families_per_agent': 16,
              'static_clients': True, 'cimd_documents': []}
    path = tmp_path / 'oauth.json'
    path.write_text(json.dumps(policy))
    neutral_factory.settings = neutral_factory.settings.model_copy(update={'auth_runtime_oauth_policy_file': str(path)})
    await run_store_admission(neutral_factory, tmp_path, monkeypatch, 'installer', dcr=dcr)


@pytest.mark.asyncio
@pytest.mark.parametrize('body, refusal', [
    ('{}', '(ControlError)'),
    # #3055: an expiry the stamp cannot hold refuses startup and names its reason.
    (json.dumps({'version': 1, 'issuer': 'https://core.test', 'code_lifetime_seconds': 60,
                 'access_lifetime_seconds': 3600, 'family_lifetime_seconds': 10 ** 15,
                 'max_active_families': 500, 'max_active_families_per_agent': 16,
                 'static_clients': True, 'cimd_documents': []}), '(OAuthFamilyLifetimeUnrepresentable)'),
])
async def test_store_runtime_refuses_invalid_oauth_policy(neutral_factory, tmp_path, monkeypatch, caplog, body, refusal):
    path = tmp_path / 'oauth-invalid.json'
    path.write_text(body)
    neutral_factory.settings = neutral_factory.settings.model_copy(update={'auth_runtime_oauth_policy_file': str(path)})
    await run_store_admission(neutral_factory, tmp_path, monkeypatch, 'installer', expect_invalid_oauth=True)
    assert any('resource startup failed ' + refusal in record.getMessage() for record in caplog.records)


@pytest.mark.asyncio
@pytest.mark.parametrize('initial_mode', ['on', 'off'])
async def test_fresh_install_first_local_login_uses_real_runtime(tmp_path, monkeypatch, capsys, initial_mode):
    import asyncio
    import json
    from contextlib import asynccontextmanager
    from datetime import datetime, timezone
    from types import SimpleNamespace
    import httpx
    import pyotp
    from hivemind_identity._directory_validation import utc
    from hivemind_authority.schema import open_sqlite
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem import auth_install_cli
    from live_mem.auth.browser import BrowserRouter
    from live_mem.config import Settings
    from live_mem.core import auth_runtime, hivemind, locks, reservation_guard
    from live_mem.core.auth_runtime import AuthRuntime, make_authority_context
    path = tmp_path / 'authority.sqlite'
    installed = auth_install_cli.install(path, 'owner@example.org', SQLiteAuthority,
                                         auth_mode=initial_mode, internal_secret='internal-test')
    if initial_mode == 'off':
        from live_mem.core.maintenance_cli import authority_main
        await asyncio.to_thread(authority_main, ['auth-mode', '--store-path', str(path), '--mode', 'on',
                                                '--confirm-core-stopped', '--owner-email', 'owner@example.org'])
        enabled = json.loads(capsys.readouterr().out)
        installed.update(owner_id=enabled['owner_id'], local_setup=enabled['local_setup'])
    store = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    class Storage:
        def __init__(self): self.objects = {}
        async def list_objects(self, prefix): return [{'Key': key} for key in self.objects if key.startswith(prefix)]
        async def get(self, key): return self.objects.get(key)
        async def get_json(self, key):
            body = self.objects.get(key)
            return None if body is None else json.loads(body)
        async def put_create_once(self, key, content, **kwargs):
            if key in self.objects: return False
            self.objects[key] = content
            return True
        async def exists(self, key): return key in self.objects
        async def list_exact_objects(self, prefix, *, max_objects):
            return [SimpleNamespace(key=key) for key in self.objects if key.startswith(prefix)]
        async def list_exact_page(self, prefix, *, start_after, max_keys):
            rows = [SimpleNamespace(key=k) for k in sorted(self.objects) if k.startswith(prefix) and k > start_after]
            return rows[:max_keys], len(rows) > max_keys
        async def read_exact_bytes(self, key, *, max_bytes):
            value = self.objects.get(key)
            return value.encode() if isinstance(value, str) else value
        def begin_conditional_put(self, key, data, **kwargs):
            async def put():
                assert key not in self.objects
                self.objects[key] = data
            return SimpleNamespace(wait_local=put)
        async def publish_authority_snapshot(self, key, data):
            import hashlib
            assert key not in self.objects
            self.objects[key] = data
            return hashlib.sha256(data).hexdigest()
        async def close_exact_io(self): pass
    @asynccontextmanager
    async def lifecycle(_): yield
    async def allowed(*args): pass
    async def mesh_status(*args): return 'not_a_space'
    monkeypatch.setattr(locks, 'get_lock_manager', lambda: SimpleNamespace(space_lifecycle=lifecycle))
    monkeypatch.setattr(reservation_guard, 'assert_direct_local_allowed', allowed)
    monkeypatch.setattr(reservation_guard, 'assert_space_not_reserved', allowed)
    monkeypatch.setattr(hivemind, 'hive_status_label', mesh_status)
    now = datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    settings = Settings.model_construct(authority_store_path=str(path))
    runtime = AuthRuntime(settings, Storage(), None, lambda: now, authority=store)
    context = make_authority_context(store, runtime.storage, image_digest='sha256:' + 'a' * 64,
                                     storage_mode='sqlite', jobs_factory=lambda *a, **kw: NoopJobs())
    await runtime.start(authority_context=context)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=BrowserRouter(None)),
                                     base_url='https://memory.example') as client:
            pending = await client.post('/api/auth17/browser/local/enroll', headers={'origin': 'https://memory.example'},
                json={'access': installed['local_setup'], 'password': 'A local first-owner password 1730'})
            assert pending.status_code == 200, pending.text
            csrf = client.cookies.get('__Host-hivemind_local_csrf')
            response = await client.post('/api/auth17/browser/local/finish',
                headers={'origin': 'https://memory.example', 'x-hivemind-csrf': csrf},
                json={'code': pyotp.TOTP(pending.json()['seed']).at(datetime.fromisoformat(now))})
            assert response.status_code == 200, response.text
            assert len(response.json()['recovery_codes']) == 8
            assert client.cookies.get('__Host-hivemind_session')
            replay = await client.post('/api/auth17/browser/local/enroll', headers={'origin': 'https://memory.example'},
                json={'access': installed['local_setup'], 'password': 'A local first-owner password 1730'})
            assert replay.status_code == 403
        await asyncio.gather(*tuple(runtime.native.human.tasks))
        user = store.read(None, lambda q: q.get('users', (installed['owner_id'],)))
        assert user['status'] == 'active'
        spaces = store.read(installed['tenant_id'], lambda q: q.scan('spaces'))
        personal = next(row for row in spaces if row['owner_user_id'] == installed['owner_id'])
        assert personal['status'] == 'active' and personal['space_id'] + '/_meta.json' in runtime.storage.objects
        from hivemind_authority.export import AuditExporter, StorageAuditSink
        from hivemind_authority.snapshot_remote import publish
        snapshot_storage = runtime.storage
        await AuditExporter(store, StorageAuditSink(snapshot_storage)).export(shutdown=True)
        snapshot_manifest = await publish(store, snapshot_storage, now=runtime.clock())
        image = store.snapshot()
    finally:
        await runtime.close()
    assert auth_install_cli.main(['local', 'setup', '--store-path', str(path), '--user', 'owner@example.org']) == 1
    assert json.loads(capsys.readouterr().out) == {'refused': 'local_setup_refused'}

    # A database snapshot alone cannot supply private credential keys. Restoring
    # the matching private volume enables the same deployed identity to start.
    import shutil
    recovery = tmp_path / 'empty-recovery'
    recovery.mkdir(mode=0o700)
    # Download the actual scheduled manifest and object, then recover through
    # the operator CLI before the real runtime reopens the recovered store.
    from pathlib import Path
    from live_mem.core import storage as storage_module
    from live_mem.core.maintenance_cli import authority_main
    manifest = json.loads(snapshot_storage.objects[snapshot_manifest])
    for key in [snapshot_manifest, *(row['key'] for row in manifest['objects'])]:
        (recovery / Path(key).name).write_bytes(snapshot_storage.objects[key])
    snapshot_path = recovery / Path(manifest['objects'][0]['key']).name
    monkeypatch.setattr(storage_module, 'get_storage', lambda: snapshot_storage)
    await asyncio.to_thread(authority_main, ['restore', '--store-path', str(recovery / 'authority.sqlite'),
                                            '--snapshot', str(snapshot_path)])
    assert json.loads(capsys.readouterr().out)['result'] == 'restored'
    await asyncio.to_thread(authority_main, ['verify-audit', '--store-path', str(recovery / 'authority.sqlite')])
    assert json.loads(capsys.readouterr().out)['status'] == 'ok'
    restored = open_sqlite(recovery / 'authority.sqlite', supported_version=AUTHORITY_SCHEMA_VERSION)
    recovered_settings = Settings.model_construct(authority_store_path=str(recovery / 'authority.sqlite'))
    missing = AuthRuntime(recovered_settings, Storage(), None, lambda: now, authority=restored)
    context = make_authority_context(restored, missing.storage, image_digest='sha256:' + 'a' * 64,
                                     storage_mode='sqlite', jobs_factory=lambda *a, **kw: NoopJobs())
    from live_mem.core.auth_private_stores import PrivateStoreError
    from live_mem.core.auth_policy import RuntimeRefusal
    before_failed_start = restored.read(None, lambda q: q.audit_tail())
    with pytest.raises(PrivateStoreError, match='^private_store_missing$'):
        await missing.start(authority_context=context)
    assert restored.read(None, lambda q: q.audit_tail()) == before_failed_start
    with pytest.raises(RuntimeRefusal, match='^auth_runtime_state$'):
        await missing.close()
    assert not (recovery / 'local').exists() and not (recovery / 'oidc').exists()
    shutil.copytree(tmp_path / 'local', recovery / 'local')
    shutil.copytree(tmp_path / 'oidc', recovery / 'oidc')
    restored = open_sqlite(recovery / 'authority.sqlite', supported_version=AUTHORITY_SCHEMA_VERSION)
    recovered = AuthRuntime(recovered_settings, Storage(), None, lambda: now, authority=restored)
    context = make_authority_context(restored, recovered.storage, image_digest='sha256:' + 'a' * 64,
                                     storage_mode='sqlite', jobs_factory=lambda *a, **kw: NoopJobs())
    try:
        await recovered.start(authority_context=context)
        assert recovered.state == 'ready' and recovered.native.human is not None
        assert restored.read(None, lambda q: q.get('local_credentials', (installed['owner_id'],))) is not None
        from datetime import timedelta
        later = (utc(now) + timedelta(seconds=60)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
        recovered.clock = lambda: later
        monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: recovered)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=BrowserRouter(None)),
                                     base_url='https://memory.example') as client:
            started = await client.post('/api/auth17/browser/local/start', headers={'origin': 'https://memory.example'},
                                        json={'email': 'owner@example.org', 'password': 'A local first-owner password 1730'})
            assert started.status_code == 200, started.text
            csrf = client.cookies.get('__Host-hivemind_local_csrf')
            finished = await client.post('/api/auth17/browser/local/finish',
                headers={'origin': 'https://memory.example', 'x-hivemind-csrf': csrf},
                json={'code': pyotp.TOTP(pending.json()['seed']).at(datetime.fromisoformat(later))})
            assert finished.status_code == 200, finished.text
            assert client.cookies.get('__Host-hivemind_session')
    finally:
        await recovered.close()
    # Loss recovery retires actual enrolled factors and browser sessions,
    # while retaining the user and allowing an offline setup again.
    for kind in ('oidc', 'local'):
        (tmp_path / kind).rename(tmp_path / ('lost-' + kind))
    assert auth_install_cli.main(['private-stores', 'reinit', '--store-path', str(path), '--acknowledge-loss']) == 0
    capsys.readouterr()
    retired = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert retired.read(None, lambda q: q.get('local_credentials', (installed['owner_id'],))) is None
        assert retired.read(None, lambda q: q.get('users', (installed['owner_id'],)))['status'] == 'active'
        sessions = retired.read(installed['tenant_id'], lambda q: q.scan('browser_sessions'))
        assert sessions and all(row['revoked_at'] is not None for row in sessions)
        assert retired.verify_audit()
    finally:
        retired.close()
    assert auth_install_cli.main(['local', 'setup', '--store-path', str(path), '--user', 'owner@example.org']) == 0
    assert json.loads(capsys.readouterr().out)['local_setup']


@pytest.mark.asyncio
async def test_durable_job_completes_in_fresh_worker_process(tmp_path):
    # Search: the SQLite reopen witness exercises JobWorker in one process;
    # this runs the real role startup and supervisor in a fresh process.
    import os
    import subprocess
    import sys
    from hivemind_authority.install import bootstrap
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.sqlite import SQLiteAuthority
    tenant, owner = '00000000-0000-0000-0000-000000000002', '00000000-0000-0000-0000-000000000003'
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=tenant, user_id=owner, owner_email='owner@example.org', now=AT,
              audit=Audit('00000000-0000-0000-0000-000000000100', AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                          'install', 'deployment', DEPLOYMENT, 'success'))
    store.transact(tenant, store.store_version, Audit(EVENT, AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
        'space.create', 'deployment', DEPLOYMENT, 'success'), lambda tx: tx.put('spaces', dict(
        space_id='team', tenant_id=tenant, owner_user_id=None, kind='common', created_at=AT,
        status_changed_at=AT, retired_at=None, status='active', mesh_bound=0)))
    JobRepository(store).enqueue(tenant, 'restart-process-job', 'team', 'consolidation', {}, AT)
    store.close()
    child = '''import asyncio, sys
from live_mem import config
from live_mem.core import storage, auth_runtime, auth_private_stores
from live_mem.config import Settings
from live_mem.worker import start_worker_runtime, run_worker
class Storage:
    def __getattr__(self, name): raise AssertionError('legacy storage touched: ' + name)
    async def close_exact_io(self): pass
    async def close_legacy_io(self): pass
settings = Settings.model_construct(hivemind_auth='on', authority_backend='sqlite', authority_store_path=sys.argv[1],
    authority_image_digest='sha256:' + 'a'*64, authority_audit_prefix='_system/audit/', storage_backend='sqlite')
config.get_settings = lambda: settings
storage.get_storage = lambda: Storage()
def forbid(*args): raise AssertionError('private API stores opened')
auth_private_stores.open_private_stores = forbid
async def main():
    runtime = await start_worker_runtime()
    async def handler(job): return {'status':'ok', 'notes_processed':1}
    try:
        assert await run_worker(runtime, owner='child-worker', once=True, handlers={'consolidation':handler}) == ['succeeded']
    finally:
        await auth_runtime.close_auth_runtime()
asyncio.run(main())
'''
    result = await asyncio.to_thread(subprocess.run, [sys.executable, '-c', child, str(path)], cwd=os.getcwd(),
                                     capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stderr
    reopened = SQLiteAuthority(path, DEPLOYMENT)
    try:
        status = JobRepository(reopened).status(tenant, 'restart-process-job')
        assert status['state'] == 'succeeded' and status['result']['notes_processed'] == 1
        assert reopened.verify_audit()
    finally:
        reopened.close()
