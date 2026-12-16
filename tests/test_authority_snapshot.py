"""Durable images, immutable loader and bounded local fixture latency."""
from contextlib import closing, nullcontext
from dataclasses import replace
from uuid import UUID

import pytest

from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION

from hivemind_authority.loader import SnapshotLoader
from hivemind_authority.protocol import StoreError
from hivemind_authority.snapshot import read_snapshot, write_snapshot
from hivemind_authority.sqlite import SQLiteAuthority
from tests.test_authority_store import authority_factory, store
from tests.test_authority_fake import DEPLOYMENT, TENANT, USER, AT, event, group


def test_durable_snapshot_roundtrip_manifest_and_reopen(store, authority_factory, tmp_path):
    # Search: the existing roundtrip covered policy tables but no operational
    # rows. Ensure they survive the physical snapshot while staying out of the
    # versioned policy snapshot.
    from hivemind_authority.jobs import JobRepository
    def seed(tx):
        tx.put('groups', group())
        tx.put('spaces', dict(space_id='team', tenant_id=TENANT, owner_user_id=None,
            kind='common', created_at=AT, status_changed_at=AT, retired_at=None, status='active'))
    store.transact(TENANT, 1, event(2), seed)
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, 'snapshot-job', 'team', 'consolidation', {}, AT)
    jobs.acquire_worker('snapshot-worker', AT, lease_seconds=30, quarantine_seconds=40)
    assert store.store_version == 2
    image = store.snapshot()
    other = authority_factory(DEPLOYMENT)
    other.restore(image)
    assert JobRepository(other).get(TENANT, 'snapshot-job')['state'] == 'queued'
    assert other.read(None, lambda q: q.get('worker_lease', (1,)))['worker_id'] == 'snapshot-worker'
    assert 'jobs' not in SnapshotLoader(other).load().tables
    if store.dialect == 'sqlite':
        assert other.path.read_bytes() == image.data
        assert other.snapshot().data == image.data
        reopened = SQLiteAuthority(other.path, DEPLOYMENT)
        assert reopened.verify_audit() == store.verify_audit()
    assert SnapshotLoader(other).load().tables == SnapshotLoader(store).load().tables
    path = write_snapshot(store,tmp_path/'snapshots')
    assert f'-{AUTHORITY_SCHEMA_VERSION}-{DEPLOYMENT}' in path.name
    assert read_snapshot(path).store_version == 2
    path.write_bytes(b'corrupted')
    with pytest.raises(StoreError, match='^snapshot$'):
        read_snapshot(path)
    empty = authority_factory(DEPLOYMENT)
    for changed in (replace(image,schema_version=image.schema_version+1),replace(image,deployment_id=str(UUID(int=999))),replace(image,data=b'broken')):
        with pytest.raises(StoreError, match='^snapshot$'):
            empty.restore(changed)
        assert empty.store_version == 0
    empty.append_audit(event(99))
    with pytest.raises(StoreError, match='^snapshot$'):
        empty.restore(image)
    assert empty.store_version == 0  # Audit-only populated store also refuses restore.


def test_loader_reuses_only_unchanged_versions_and_is_immutable(store):
    loader = SnapshotLoader(store)
    first = loader.load()
    store.append_audit(event(2))
    assert loader.load() is first
    store.transact(TENANT, 1, event(3), lambda tx: tx.put('groups',group()))
    second = loader.load()
    assert second is not first and second.store_version == 2
    assert first.tables['groups'] == ()
    assert second.tables['groups'] == (group(),)
    with pytest.raises(TypeError):
        second.tables['groups'][0]['name'] = 'changed'
    with pytest.raises(TypeError):
        second.tables['groups'] = ()


@pytest.mark.parametrize('damage', ['none', 'corrupt', 'diverged'])
async def test_restore_staging_reports_export_tip_ahead_without_mutating_target(store, authority_factory, damage):
    from hivemind_authority.export import AuditExporter, verify_store_and_exports
    from hivemind_authority.snapshot_remote import SnapshotError, verify_staged
    from tests.test_authority_audit import Sink
    snapshot = store.snapshot()
    if damage == 'diverged':
        source = authority_factory(DEPLOYMENT)
        source.append_audit(event(77))
        source.append_audit(event(78))
    else:
        store.append_audit(event(2))
        source = store
    sink = Sink()
    await AuditExporter(source, sink).export(shutdown=True)
    if damage == 'corrupt':
        key = next(key for key in sink.objects if key.endswith('.ndjson'))
        sink.objects[key] = sink.objects[key].replace(b'"action":"test"', b'"action":"fake"', 1)
    staging = authority_factory(DEPLOYMENT)
    target = authority_factory(DEPLOYMENT)
    if damage != 'none':
        with pytest.raises(StoreError, match='^audit$'):
            await verify_staged(snapshot, staging, sink)
    else:
        with pytest.raises(SnapshotError, match='^audit_tip_ahead$') as raised:
            await verify_staged(snapshot, staging, sink)
        assert (raised.value.export_tip, raised.value.snapshot_tip) == (2, 1)
        with pytest.raises(StoreError, match='^audit$'):
            await verify_store_and_exports(staging, sink)
    assert target.store_version == 0 and target.verify_audit() == DEPLOYMENT


@pytest.mark.parametrize('damage', ['none', 'old-chain', 'target-populated', 'create-race'])
async def test_seed_recovery_namespace_preserves_old_evidence(store, authority_factory, damage):
    from hivemind_authority.export import AuditExporter, verify_store_and_exports
    from hivemind_authority.snapshot_remote import seed_audit_namespace
    from tests.test_authority_audit import Sink
    old, new = Sink(), Sink()
    new.prefix = '_system/audit-namespaces/recovery-1/'
    await AuditExporter(store, old).export(shutdown=True)
    snapshot = store.snapshot()
    store.append_audit(event(2))
    await AuditExporter(store, old).export(shutdown=True)
    if damage == 'old-chain':
        key = next(key for key in old.objects if key.endswith('1-1.ndjson'))
        old.objects[key] = old.objects[key].replace(b'"action":"test"', b'"action":"fake"', 1)
    if damage == 'target-populated':
        new.objects[new.prefix + 'foreign'] = b'foreign'
    if damage == 'create-race':
        original = new.create
        async def raced(key, data):
            new.objects[key] = b'foreign'
            return await original(key, data)
        new.create = raced
    before, target_before = dict(old.objects), dict(new.objects)
    staging = authority_factory(DEPLOYMENT)
    staging.restore(snapshot)
    if damage != 'none':
        with pytest.raises(StoreError):
            await seed_audit_namespace(staging, old, new)
        if damage == 'create-race':
            assert list(new.objects.values()) == [b'foreign']
        else:
            assert new.objects == target_before
    else:
        assert await seed_audit_namespace(staging, old, new) == 1
        assert sorted(new.objects) == [new.prefix + '2026-11-02/1-1.ndjson', new.prefix + '_batches/1.json']
        assert await verify_store_and_exports(staging, new) == staging.verify_audit()
    assert old.objects == before


async def test_seed_recovery_reexports_snapshot_tail_when_old_batch_crosses_tip(store, authority_factory):
    from hivemind_authority.export import AuditExporter, _exports, verify_store_and_exports
    from hivemind_authority.snapshot_remote import seed_audit_namespace
    from tests.test_authority_audit import Sink
    snapshot = store.snapshot()
    store.append_audit(event(2))
    old, new = Sink(), Sink()
    new.prefix = '_system/audit-namespaces/recovery-1/'
    await AuditExporter(store, old).export(shutdown=True)  # One batch includes both events.
    before = dict(old.objects)
    staging = authority_factory(DEPLOYMENT)
    staging.restore(snapshot)
    assert await seed_audit_namespace(staging, old, new) == 1
    assert list(await _exports(new)) == [1]
    assert await verify_store_and_exports(staging, new) == staging.verify_audit()
    assert old.objects == before


async def test_seed_recovery_preserves_verified_prune_anchor(store, authority_factory):
    from datetime import datetime, timezone
    from hivemind_authority.export import AuditExporter, verify_store_and_exports
    from hivemind_authority.snapshot_remote import seed_audit_namespace
    from tests.test_authority_audit import Sink
    old, new = Sink(), Sink()
    new.prefix = '_system/audit-namespaces/recovery-1/'
    exporter = AuditExporter(store, old)
    await exporter.export(shutdown=True)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    await exporter.prune(event(99, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    snapshot = store.snapshot()
    store.append_audit(event(100, at_utc='2027-03-02T00:01:00.000000Z'))
    await exporter.export(shutdown=True)
    before = dict(old.objects)
    staging = authority_factory(DEPLOYMENT)
    staging.restore(snapshot)
    assert await seed_audit_namespace(staging, old, new) == 2
    assert any(key.startswith(new.prefix + '_anchors/') for key in new.objects)
    assert await verify_store_and_exports(staging, new) == staging.verify_audit()
    assert old.objects == before


async def test_recovery_image_contains_bound_prefix_and_one_audited_restore(store, authority_factory):
    from hivemind_authority.export import AuditExporter, verify_store_and_exports
    from hivemind_authority.snapshot_remote import prepare_recovery_snapshot
    from tests.test_authority_audit import Sink
    old, new = Sink(), Sink()
    new.prefix = '_system/audit-namespaces/recovery-1/'
    await AuditExporter(store, old).export(shutdown=True)
    image = store.snapshot()
    store.append_audit(event(2))
    await AuditExporter(store, old).export(shutdown=True)
    before = dict(old.objects)
    staging, target = authority_factory(DEPLOYMENT), authority_factory(DEPLOYMENT)
    result = await prepare_recovery_snapshot(image, staging, old, new, at=AT, event_id=str(UUID(int=799)))
    assert target.store_version == 0
    target.restore(result)
    assert target.read(None, lambda q: q.get('audit_bindings', ('current',)))['prefix'] == new.prefix
    from hivemind_authority.export import _events
    rows = _events(target)
    assert [r['action'] for r in rows].count('authority.restore') == 1
    assert new.prefix in rows[-1]['detail'] and '_system/audit/' in rows[-1]['detail']
    assert await verify_store_and_exports(target, new) == target.verify_audit()
    assert old.objects == before


async def test_maintenance_store_commands_export_verify_and_snapshot(store, tmp_path):
    from live_mem.core.maintenance_cli import store_maintenance
    from tests.test_authority_audit import Sink
    sink = Sink()
    assert await store_maintenance('verify-audit', store, sink) == store.verify_audit()
    written = await store_maintenance('export-audit', store, sink)
    assert len(written) == 1 and written[0].endswith('1-1.ndjson')
    assert await store_maintenance('verify-audit', store, sink) == store.verify_audit()
    path = await store_maintenance('snapshot', store, sink, directory=tmp_path)
    image = read_snapshot(path)
    assert image.deployment_id == DEPLOYMENT and image.store_version == store.store_version
    key = written[0]
    sink.objects[key] = b'tampered'
    with pytest.raises(StoreError, match='^audit$'):
        await store_maintenance('verify-audit', store, sink)


def test_maintenance_cli_snapshot_opens_guarded_sqlite(store, tmp_path, monkeypatch, capsys):
    import json
    from live_mem.core.maintenance_cli import authority_main
    from live_mem.core import storage as storage_module
    if store.dialect != 'sqlite':
        pytest.skip('CLI currently accepts a SQLite path')
    class EmptyStorage:
        closed = False
        async def list_exact_page(self, prefix, *, start_after, max_keys):
            assert prefix == '_system/audit/'
            return (), False
        async def close_exact_io(self):
            self.closed = True
    storage = EmptyStorage()
    monkeypatch.setattr(storage_module, 'get_storage', lambda: storage)
    authority_main(['snapshot', '--store-path', str(store.path), '--output-directory', str(tmp_path)])
    result = json.loads(capsys.readouterr().out)
    assert result['status'] == 'ok' and read_snapshot(result['result']).deployment_id == DEPLOYMENT
    assert storage.closed


def test_maintenance_cli_verifies_postgres_with_private_dsn_file(store, tmp_path, monkeypatch, capsys):
    import json
    import os
    from hivemind_authority import export
    from live_mem.core import maintenance_cli, storage as storage_module
    from tests.test_authority_audit import Sink
    if store.dialect != 'postgres':
        pytest.skip('PostgreSQL CLI case')
    dsn_file = tmp_path / 'dsn'
    dsn_file.write_text(os.environ['AUTHORITY_POSTGRES_DSN'])
    dsn_file.chmod(0o600)
    class Storage:
        async def close_exact_io(self):
            pass
    monkeypatch.setattr(storage_module, 'get_storage', lambda: Storage())
    monkeypatch.setattr(export, 'StorageAuditSink', lambda storage, *, prefix: Sink())
    maintenance_cli.authority_main(['verify-audit', '--postgres-dsn-file', str(dsn_file), '--postgres-schema', store.schema])
    assert json.loads(capsys.readouterr().out) == {'status': 'ok', 'result': store.verify_audit()}


@pytest.mark.parametrize('case', ['empty', 'populated', 'audit-ahead'])
async def test_maintenance_restore_checks_audit_and_empty_target(store, authority_factory, tmp_path, case):
    from hivemind_authority.export import AuditExporter
    from hivemind_authority.snapshot_remote import SnapshotError
    from live_mem.core.maintenance_cli import store_maintenance
    from tests.test_authority_audit import Sink
    source_path = write_snapshot(store, tmp_path / 'snapshots')
    sink = Sink()
    if case == 'audit-ahead':
        store.append_audit(event(2))
    await AuditExporter(store, sink).export(shutdown=True)
    target = authority_factory(DEPLOYMENT)
    staging = authority_factory(DEPLOYMENT) if store.dialect == 'postgres' else None
    if case == 'populated':
        target.append_audit(event(77))
    before = target.snapshot().data
    if case == 'empty':
        assert await store_maintenance('restore', target, sink, snapshot_path=source_path, staging=staging) == 'restored'
        assert target.verify_audit() == store.verify_audit()
        assert target.store_version == 1
    else:
        expected = SnapshotError if case == 'audit-ahead' else StoreError
        with pytest.raises(expected):
            await store_maintenance('restore', target, sink, snapshot_path=source_path, staging=staging)
        after = target.snapshot().data
        if store.dialect == 'sqlite':
            assert after == before
        else:
            import json
            before, after = json.loads(before), json.loads(after)
            assert after['deployment'] == before['deployment'] and after['rows'] == before['rows']


def test_maintenance_cli_restore_prints_both_audit_tips(store, authority_factory, tmp_path, monkeypatch, capsys):
    import asyncio
    from hivemind_authority import export
    from live_mem.core import maintenance_cli, storage as storage_module
    from tests.test_authority_audit import Sink
    if store.dialect != 'sqlite':
        pytest.skip('CLI currently accepts a SQLite path')
    snapshot_path = write_snapshot(store, tmp_path / 'snapshots')
    store.append_audit(event(2))
    sink = Sink()
    asyncio.run(export.AuditExporter(store, sink).export(shutdown=True))
    target = authority_factory(DEPLOYMENT)
    class Storage:
        async def close_exact_io(self):
            pass
    monkeypatch.setattr(storage_module, 'get_storage', lambda: Storage())
    monkeypatch.setattr(export, 'StorageAuditSink', lambda storage, *, prefix: sink)
    with pytest.raises(SystemExit) as raised:
        maintenance_cli.authority_main(['restore', '--store-path', str(target.path), '--snapshot', str(snapshot_path)])
    assert raised.value.code == 1
    assert 'audit_tip_ahead export_seq=2 snapshot_seq=1' in capsys.readouterr().err
    assert target.store_version == 0 and target.verify_audit() == DEPLOYMENT


@pytest.mark.parametrize('case', ['empty', 'populated', 'settings-fails'])
async def test_maintenance_seeded_restore_publishes_bound_settings(store, authority_factory, tmp_path, case, monkeypatch):
    import os
    from hivemind_authority.export import AuditExporter
    from live_mem.core.maintenance_cli import store_maintenance
    from tests.test_authority_audit import Sink
    snapshot_path = write_snapshot(store, tmp_path / 'snapshots')
    store.append_audit(event(2))
    old, new = Sink(), Sink()
    new.prefix = '_system/audit-namespaces/recovery-1/'
    await AuditExporter(store, old).export(shutdown=True)
    before = dict(old.objects)
    target = authority_factory(DEPLOYMENT)
    staging = authority_factory(DEPLOYMENT) if store.dialect == 'postgres' else None
    if case == 'populated':
        target.append_audit(event(77))
    settings = tmp_path / 'recovered.env'
    if case == 'populated':
        with pytest.raises(StoreError, match='^snapshot$'):
            await store_maintenance('restore', target, old, snapshot_path=snapshot_path,
                                    recovery_sink=new, settings_path=settings, staging=staging)
        assert not new.objects and not settings.exists()
    elif case == 'settings-fails':
        original = os.open
        def refuse(path, *args, **kwargs):
            if str(path) == str(settings):
                raise OSError('synthetic publication failure')
            return original(path, *args, **kwargs)
        monkeypatch.setattr(os, 'open', refuse)
        with pytest.raises(OSError):
            await store_maintenance('restore', target, old, snapshot_path=snapshot_path,
                                    recovery_sink=new, settings_path=settings, staging=staging)
        assert target.read(None, lambda q: q.get('audit_bindings', ('current',)))['prefix'] == new.prefix
        from hivemind_authority.startup import StartupError, start_authority
        with pytest.raises(StartupError, match='^startup_audit_prefix$'):
            await start_authority(target, None, None, deployment_id=DEPLOYMENT, image_digest='sha256:' + 'a' * 64,
                                  now=AT, event_id=str(UUID(int=998)), storage_mode='sqlite')
    else:
        assert await store_maintenance('restore', target, old, snapshot_path=snapshot_path,
                                       recovery_sink=new, settings_path=settings, staging=staging) == 'restored'
        assert settings.read_text() == 'AUTHORITY_AUDIT_PREFIX=' + new.prefix + '\n'
        assert target.read(None, lambda q: q.get('audit_bindings', ('current',)))['prefix'] == new.prefix
        from hivemind_authority.export import verify_store_and_exports
        assert await verify_store_and_exports(target, new) == target.verify_audit()
    assert old.objects == before


def _sqlite_grant_snapshot_scenario(
    tmp_path, checkpointed, *, grant_count=1, loader_count=1, measure_grant=nullcontext, measure_loader=nullcontext
):
    def seed(tx):
        tx.put('users',dict(origin='oidc', user_id=USER,status='active',email='u@example.org',email_normalized='u@example.org',created_at=AT,updated_at=AT))
        tx.put('tenants',dict(tenant_id=TENANT,name='t',status='active'))
        q = tx.scoped(TENANT)
        q.put('tenant_members',dict(tenant_id=TENANT,user_id=USER,role='manager'))
        for i in range(10000):
            q.put('groups',group(group_id=str(UUID(int=1000+i)),name=f'g{i}'))
    def checkpoint(store):
        import asyncio
        from datetime import datetime, timezone
        from hivemind_authority.export import AuditExporter
        from tests.test_authority_audit import Sink
        async def prune():
            exporter = AuditExporter(store,Sink())
            await exporter.export(shutdown=True)
            assert await exporter.prune(event(99,at_utc='2027-03-02T00:00:00.000000Z',action='audit.prune'),
                                        now=datetime(2027,3,2,tzinfo=timezone.utc)) == 1
        asyncio.run(prune())

    with closing(SQLiteAuthority(tmp_path/'latency.sqlite', DEPLOYMENT)) as store:
        store.transact(None, 0, event(), seed)
        if checkpointed:
            checkpoint(store)
        grants = []
        for index in range(grant_count):
            version = store.store_version
            audit = event(2 + index)
            grant = dict(
                grant_id=str(UUID(int=99 + index)), tenant_id=TENANT, subject_kind='user',
                subject_id=USER, scope_kind='group', scope_id=str(UUID(int=1000 + index)),
                level='read', created_by=USER, revoked_at=None,
            )
            with measure_grant():
                store.transact(TENANT, version, audit, lambda tx: tx.put('grants', grant))
            grants.append(grant)
            if index == 0:
                # Keep the loader fixture at 10,000 groups and one grant. Each
                # load uses a fresh loader, so none is served from its cache.
                for _ in range(loader_count):
                    with measure_loader():
                        snapshot = SnapshotLoader(store).load()
                    assert len(snapshot.tables['groups']) == 10000
                    assert snapshot.tables['grants'] == (grant,)
        if grant_count > 1:
            assert SnapshotLoader(store).load().tables['grants'] == tuple(grants)


@pytest.mark.parametrize('checkpointed',[False,True])
def test_sqlite_grant_and_ten_thousand_row_loader_latency(tmp_path, checkpointed):
    # Functional assertions remain covered; physical budgets are qualified by
    # tests/authority_latency.py on the documented uninstrumented OVH cohort.
    _sqlite_grant_snapshot_scenario(tmp_path, checkpointed)


def test_sqlite_restore_refuses_a_busy_old_wal_before_adoption(tmp_path, monkeypatch):
    from contextlib import contextmanager
    source = SQLiteAuthority(tmp_path/'source.sqlite',DEPLOYMENT)
    source.transact(None,0,event(),lambda tx:None)
    image = source.snapshot()
    target = SQLiteAuthority(tmp_path/'target.sqlite',DEPLOYMENT)
    original = target._open
    @contextmanager
    def bounded_open():
        with original() as db:
            db.execute('PRAGMA busy_timeout=1')
            yield db
    monkeypatch.setattr(target,'_open',bounded_open)
    # A raw old connection models a non-cooperating maintenance reader. Its
    # live WAL snapshot must never be attached to a replacement database inode.
    with target._open() as reader:
        # Leave a committed WAL frame while preserving logical emptiness.
        reader.execute('PRAGMA user_version=1')
        reader.execute('BEGIN')
        reader.execute('SELECT * FROM deployment').fetchone()
        with pytest.raises(StoreError,match='^snapshot$'):
            target.restore(image)
        assert target.store_version == 0
    target.restore(image)
    assert target.store_version == 1 and target.verify_audit() == source.verify_audit()


def test_sqlite_idle_connections_cannot_survive_restore_adoption(tmp_path):
    source = SQLiteAuthority(tmp_path/'source.sqlite',DEPLOYMENT)
    target = SQLiteAuthority(tmp_path/'target.sqlite',DEPLOYMENT)
    source.transact(None,0,event(),lambda tx:None)
    other = SQLiteAuthority(target.path,DEPLOYMENT)
    loader = SnapshotLoader(target)
    assert loader.load().store_version == 0
    try:
        with pytest.raises(StoreError,match='^snapshot$'):
            target.restore(source.snapshot())
        assert target.store_version == other.store_version == 0
        other.close()
        target.restore(source.snapshot())
        assert target.store_version == 1 and target.verify_audit() == source.verify_audit()
        assert loader.load().store_version == 1
        with pytest.raises(StoreError,match='^conflict$'):
            other.read(None,lambda q:q.store_version)
    finally:
        other.close()
        target.close()
        source.close()


def test_sqlite_concurrent_first_open_has_one_genesis(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    start = Barrier(2)
    def open_store():
        start.wait(timeout=5)
        return SQLiteAuthority(tmp_path/'concurrent.sqlite',DEPLOYMENT)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(open_store) for _ in range(2)]
        stores = [future.result(timeout=10) for future in futures]
    try:
        assert all(s.store_version == 0 and s.verify_audit() == DEPLOYMENT for s in stores)
        stores[0].transact(None,0,event(),lambda tx:None)
        assert stores[1].store_version == 1
        assert stores[1].verify_audit() == stores[0].verify_audit()
    finally:
        for s in stores:
            s.close()


def test_maintenance_cli_restore_creates_empty_target_and_refuses_populated(store, tmp_path, monkeypatch, capsys):
    import asyncio
    from hivemind_authority import export
    from live_mem.core import maintenance_cli, storage as storage_module
    from tests.test_authority_audit import Sink
    if store.dialect != 'sqlite':
        pytest.skip('SQLite missing-path restore')
    snapshot = write_snapshot(store, tmp_path / 'snapshots')
    sink = Sink()
    asyncio.run(export.AuditExporter(store, sink).export(shutdown=True))
    class Storage:
        async def close_exact_io(self):
            pass
    monkeypatch.setattr(storage_module, 'get_storage', lambda: Storage())
    monkeypatch.setattr(export, 'StorageAuditSink', lambda storage, *, prefix: sink)
    target = tmp_path / 'empty-target.sqlite'
    maintenance_cli.authority_main(['restore', '--store-path', str(target), '--snapshot', str(snapshot)])
    assert '"status": "ok"' in capsys.readouterr().out
    from hivemind_authority.schema import open_sqlite
    restored = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    assert restored.verify_audit() == store.verify_audit()
    restored.close()
    before = target.read_bytes()
    with pytest.raises(SystemExit) as raised:
        maintenance_cli.authority_main(['restore', '--store-path', str(target), '--snapshot', str(snapshot)])
    assert raised.value.code == 1 and target.read_bytes() == before
    link = tmp_path / 'link.sqlite'
    link.symlink_to(target)
    with pytest.raises(SystemExit):
        maintenance_cli.authority_main(['restore', '--store-path', str(link), '--snapshot', str(snapshot)])
    assert target.read_bytes() == before
    corrupt = tmp_path / 'corrupt.sqlite'
    corrupt.write_bytes(b'bad snapshot')
    absent = tmp_path / 'never-created.sqlite'
    with pytest.raises(SystemExit):
        maintenance_cli.authority_main(['restore', '--store-path', str(absent), '--snapshot', str(corrupt)])
    assert not absent.exists()


def test_scheduled_snapshot_download_cli_restore_and_start(store, tmp_path, monkeypatch, capsys):
    """A scheduled object set is directly usable by the documented CLI."""
    import asyncio
    import hashlib
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from hivemind_authority.export import StorageAuditSink
    from hivemind_authority.snapshot_remote import publish
    from hivemind_authority.startup import start_authority
    from live_mem.core import storage as storage_module
    from live_mem.core.maintenance_cli import authority_main
    if store.dialect != 'sqlite':
        pytest.skip('operator workflow supports SQLite')
    class Storage:
        def __init__(self): self.objects = {}
        async def publish_authority_snapshot(self, key, data):
            self.objects[key] = data
            return hashlib.sha256(data).hexdigest()
        async def read_exact_bytes(self, key, *, max_bytes): return self.objects.get(key)
        async def list_exact_objects(self, prefix, *, max_objects):
            return [SimpleNamespace(key=k) for k in self.objects if k.startswith(prefix)]
        async def list_exact_page(self, prefix, *, start_after, max_keys):
            rows = [SimpleNamespace(key=k) for k in sorted(self.objects) if k.startswith(prefix) and k > start_after]
            return rows[:max_keys], len(rows) > max_keys
        async def close_exact_io(self): pass
    storage = Storage()
    manifest_key = asyncio.run(publish(store, storage, now=AT))
    manifest = json.loads(storage.objects[manifest_key])
    download = tmp_path / 'download'
    download.mkdir()
    for key in [manifest_key, *(row['key'] for row in manifest['objects'])]:
        (download / Path(key).name).write_bytes(storage.objects[key])
    image_path = download / Path(manifest['objects'][0]['key']).name
    assert read_snapshot(image_path).deployment_id == DEPLOYMENT
    monkeypatch.setattr(storage_module, 'get_storage', lambda: storage)
    target_path = tmp_path / 'restored.sqlite'
    authority_main(['restore', '--store-path', str(target_path), '--snapshot', str(image_path)])
    assert json.loads(capsys.readouterr().out)['result'] == 'restored'
    authority_main(['verify-audit', '--store-path', str(target_path)])
    assert json.loads(capsys.readouterr().out)['status'] == 'ok'
    from hivemind_authority.schema import open_sqlite
    restored = open_sqlite(target_path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        result = asyncio.run(start_authority(restored, storage, SnapshotLoader(restored),
            deployment_id=DEPLOYMENT, image_digest='sha256:'+'a'*64, now=AT,
            event_id=str(UUID(int=900)), storage_mode='sqlite'))
        assert result.snapshot.store_version == store.store_version
    finally:
        restored.close()
    image_path.write_bytes(image_path.read_bytes() + b'corrupt')
    with pytest.raises(StoreError, match='^snapshot$'):
        read_snapshot(image_path)
def test_pre_worker_sqlite_snapshot_is_refused_without_modifying_target(tmp_path):
    """Pre-release schema-1 snapshots are explicitly incompatible after #1735."""
    import sqlite3
    from uuid import uuid4
    from hivemind_authority.protocol import Snapshot
    from hivemind_authority.schema import schema_v1_ddl
    from hivemind_authority.sqlite import DDL, SQLiteAuthority
    deployment = str(uuid4())
    ddl = schema_v1_ddl(DDL)
    start, end = ddl.index('CREATE TABLE worker_lease ('), ddl.index('CREATE TABLE audit_events (')
    old_jobs = ("CREATE TABLE jobs (\n"
        " job_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, kind TEXT NOT NULL, space_id TEXT NOT NULL,\n"
        " state TEXT NOT NULL CHECK(state IN ('queued','running','succeeded','failed')), lease_owner TEXT, lease_until TEXT,\n"
        " attempts INTEGER NOT NULL CHECK(attempts>=0), payload TEXT NOT NULL, FOREIGN KEY(tenant_id,space_id) REFERENCES spaces(tenant_id,space_id)\n"
        ") STRICT, WITHOUT ROWID;\n")
    old = tmp_path / 'pre-worker.sqlite'
    with sqlite3.connect(old) as db:
        db.executescript(ddl[:start] + old_jobs + ddl[end:])
        db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,?,1,0)', (deployment,))
    with pytest.raises(StoreError, match='^schema_mismatch$'):
        SQLiteAuthority(old, deployment)
    target = SQLiteAuthority(tmp_path / 'current.sqlite', deployment)
    try:
        with pytest.raises(StoreError, match='^snapshot$'):
            target.restore(Snapshot(deployment, 1, 0, 'sqlite', old.read_bytes()))
        assert target.store_version == 0 and target.verify_audit()
    finally:
        target.close()


def test_latency_qualification_never_claims_instrumented_clocks(monkeypatch):
    from tests import authority_timing as timing
    properties = {}
    monkeypatch.setattr(timing.Coverage, 'current', lambda: None)
    timing.qualify_latency(properties.__setitem__)
    assert properties['latency_qualification'] == 'plain clock'
    monkeypatch.setattr(timing.Coverage, 'current', lambda: object())
    with pytest.raises(pytest.skip.Exception, match='instrumented clock'):
        timing.qualify_latency(properties.__setitem__)
    assert properties['latency_qualification'].startswith('NOT RUN')
    # #3092: nine samples, one of which may reach the bound; a sample equal to
    # the bound counts as reaching it.
    assert timing.REFERENCE_SAMPLES == 9
    timing.assert_one_outlier_budget([75.] + [74.9]*8, 75, 'grant')
    with pytest.raises(AssertionError, match='^second-worst grant 75.000 ms must be below 75 ms: 2 of 9 samples'):
        timing.assert_one_outlier_budget([1.]*7 + [75., 900.], 75, 'grant')


def _scratch_folders(directory):
    return sorted(p.name for p in directory.iterdir() if p.name.startswith('.authority-scratch-') and p.is_dir())


def test_sqlite_capture_sweeps_scratch_a_killed_capture_left(tmp_path):
    # A capture killed mid-copy (os._exit on lease loss) left its image beside the
    # store; nothing removed it and the volume filled up. The next capture sweeps it.
    import os
    import subprocess
    import sys
    import time
    store = SQLiteAuthority(tmp_path/'authority.sqlite', DEPLOYMENT)
    try:
        store.transact(None, 0, event(), lambda tx: None)
        killed = subprocess.run([sys.executable, '-c', '\n'.join((
            'import os, sys',
            'from hivemind_authority.snapshot import _scratch',
            'from hivemind_authority.sqlite import SQLiteAuthority',
            f'store = SQLiteAuthority({str(tmp_path/"authority.sqlite")!r}, {DEPLOYMENT!r})',
            "with _scratch(store, 'snapshot') as folder:",
            "    (folder / 'snapshot.sqlite').write_bytes(b'partial image')",
            '    os._exit(70)'))], timeout=60)
        assert killed.returncode == 70 and len(_scratch_folders(tmp_path)) == 1
        unlocked = tmp_path/'.authority-scratch-snapshot-unlocked'
        unlocked.mkdir()  # Its owner died before taking the lock.
        legacy, fresh, foreign = tmp_path/'tmpabcd_123', tmp_path/'tmpfresh000', tmp_path/'tmpforeign0'
        for folder in (legacy, fresh, foreign):
            folder.mkdir()
            (folder/'snapshot.sqlite').write_bytes(b'legacy image')
        (foreign/'notes.txt').write_bytes(b'not an image')
        (tmp_path/'.authority-restore-cli').mkdir()  # The maintenance restore's own staging: never ours.
        old = time.time() - 7200
        for path in (legacy/'snapshot.sqlite', legacy, foreign/'snapshot.sqlite', foreign/'notes.txt', foreign):
            os.utime(path, (old, old))
        live = tmp_path/'.authority-scratch-snapshot-live'
        live.mkdir()
        held = os.open(live/'.lock', os.O_CREAT | os.O_RDWR, 0o600)
        try:
            import fcntl
            fcntl.flock(held, fcntl.LOCK_EX)
            assert store.snapshot().store_version == 1
            # Dead owners' folders and the hour-old legacy image go; a live capture,
            # a recent or foreign tmp folder and other staging stay.
            assert _scratch_folders(tmp_path) == ['.authority-scratch-snapshot-live']
            assert not legacy.exists() and fresh.exists() and foreign.exists()
            assert (tmp_path/'.authority-restore-cli').exists()
        finally:
            os.close(held)
        assert store.snapshot().store_version == 1
        assert _scratch_folders(tmp_path) == []
    finally:
        store.close()


def test_sqlite_capture_refuses_a_full_volume_without_leaving_scratch(tmp_path, monkeypatch):
    import sqlite3
    from collections import namedtuple
    from hivemind_authority import snapshot
    store = SQLiteAuthority(tmp_path/'authority.sqlite', DEPLOYMENT)
    try:
        store.transact(None, 0, event(), lambda tx: None)
        usage = namedtuple('usage', 'total used free')
        real = snapshot.shutil.disk_usage
        monkeypatch.setattr(snapshot.shutil, 'disk_usage', lambda path: usage(1 << 30, 1 << 30, 4096))
        with pytest.raises(StoreError, match='^snapshot_disk_full$'):
            store.snapshot()
        assert _scratch_folders(tmp_path) == []
        # VACUUM INTO writes only the pages in use: a store whose file grew and then
        # emptied is captured on a volume smaller than the file, never on less than its pages.
        with closing(sqlite3.connect(tmp_path/'authority.sqlite')) as raw:
            raw.execute('CREATE TABLE scratch_pages(payload BLOB)')
            raw.executemany('INSERT INTO scratch_pages VALUES (?)', [(bytes(4096),)] * 256)
            raw.commit()
            raw.execute('DROP TABLE scratch_pages')
            raw.commit()
            raw.execute('PRAGMA wal_checkpoint(TRUNCATE)')
            page_size, pages, unused = (raw.execute(f'PRAGMA {name}').fetchone()[0]
                                        for name in ('page_size', 'page_count', 'freelist_count'))
        used = (pages - unused) * page_size
        on_disk = sum(p.stat().st_size for p in tmp_path.glob('authority.sqlite*'))
        assert on_disk > used + 1024 * 1024
        monkeypatch.setattr(snapshot.shutil, 'disk_usage', lambda path: usage(1 << 30, 1 << 30, used - 1))
        with pytest.raises(StoreError, match='^snapshot_disk_full$'):
            store.snapshot()
        monkeypatch.setattr(snapshot.shutil, 'disk_usage', lambda path: usage(1 << 30, 1 << 30, used))
        assert store.snapshot().store_version == 1
        assert _scratch_folders(tmp_path) == []
        # Space that runs out during the copy is reported the same way.
        monkeypatch.setattr(snapshot.shutil, 'disk_usage', real)
        def full(*args, **kwargs):
            error = sqlite3.OperationalError('database or disk is full')
            error.sqlite_errorcode = sqlite3.SQLITE_FULL
            raise error
        monkeypatch.setattr(snapshot, '_sqlite_validate', full)
        with pytest.raises(StoreError, match='^snapshot_disk_full$'):
            store.snapshot()
        assert _scratch_folders(tmp_path) == []
        # An error sqlite3 raises itself carries no SQLite code: it surfaces unchanged.
        closed = sqlite3.ProgrammingError('Cannot operate on a closed database.')
        def misuse(*args, **kwargs):
            raise closed
        monkeypatch.setattr(snapshot, '_sqlite_validate', misuse)
        with pytest.raises(sqlite3.ProgrammingError) as raised:
            store.snapshot()
        assert raised.value is closed
        assert _scratch_folders(tmp_path) == []
        monkeypatch.undo()
        assert store.snapshot().store_version == 1
    finally:
        store.close()
