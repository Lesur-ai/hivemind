"""Controlled-clock proof for Core's snapshot and audit-export schedule."""
import pytest
import asyncio


@pytest.mark.parametrize('interval', [0, -1, float('nan'), float('inf'), True])
def test_invalid_intervals_are_refused(interval):
    from hivemind_authority.housekeeping import Housekeeping
    with pytest.raises(ValueError, match='^housekeeping_interval$'):
        Housekeeping(None, None, snapshot_interval=interval)


@pytest.mark.asyncio
async def test_daily_snapshot_and_hourly_export_retry_independently(caplog):
    from hivemind_authority.housekeeping import Housekeeping
    now = [0.0]
    calls = []
    failure = [True]
    async def snapshot():
        calls.append(('snapshot', now[0]))
        if failure[0]:
            failure[0] = False
            raise RuntimeError('sensitive backend details')
    async def export():
        calls.append(('export', now[0]))
    jobs = Housekeeping(snapshot, export, clock=lambda: now[0])
    await jobs.tick()
    assert calls == [('snapshot', 0), ('export', 0)]
    assert 'code=unexpected_error' in caplog.text and 'sensitive backend details' not in caplog.text
    now[0] = 59
    await jobs.tick()
    assert len(calls) == 2
    now[0] = 60
    await jobs.tick()
    assert calls[-1] == ('snapshot', 60)
    now[0] = 3600
    await jobs.tick()
    assert calls[-1] == ('export', 3600)
    now[0] = 86460
    await jobs.tick()
    assert calls[-2:] == [('snapshot', 86460), ('export', 86460)]


@pytest.mark.asyncio
async def test_authority_jobs_schedule_retention_and_export_on_shutdown(monkeypatch):
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from hivemind_authority.housekeeping import AuthorityJobs
    now, calls = [0.0], []
    mesh_calls = []
    mesh_failures = []
    async def mesh():
        mesh_calls.append(now[0])
        if mesh_failures:
            mesh_failures.pop()
            raise RuntimeError('mesh_recovery_failed')
    deployment = '00000000-0000-0000-0000-000000000001'
    async def snapshot(store, storage, *, now):
        calls.append(('snapshot', now))
    async def receipt_prune(store, now):
        calls.append(('receipts', now))
    monkeypatch.setattr('hivemind_authority.housekeeping.prune_command_receipts', receipt_prune)
    class Exporter:
        async def export(self, *, now=None, shutdown=False):
            calls.append(('shutdown-export' if shutdown else 'export', now))
        async def prune(self, audit, *, now=None, retention_days):
            assert audit.action == 'audit.prune' and audit.target_id == deployment
            calls.append(('prune', retention_days))
    wall = lambda: datetime(2026, 11, 2, 20, tzinfo=timezone.utc)
    jobs = AuthorityJobs(SimpleNamespace(deployment_id=deployment), None, exporter=Exporter(),
                         snapshot=snapshot, clock=lambda: now[0], wall=wall, mesh_reconcile=mesh)
    await jobs.reconcile()
    assert mesh_calls == [0]
    await jobs.schedule.tick()
    assert [entry[0] for entry in calls] == ['snapshot', 'export', 'prune', 'receipts']
    assert calls[-2] == ('prune', 90)
    assert mesh_calls == [0]  # Startup completion is not immediately replayed.
    now[0] = 3600
    await jobs.schedule.tick()
    assert calls[-1][0] == 'export'
    now[0] = 86400
    await jobs.schedule.tick()
    assert [entry[0] for entry in calls[-4:]] == ['snapshot', 'export', 'prune', 'receipts']
    assert mesh_calls == [0, 86400]
    mesh_failures.append(True)
    now[0] = 172800
    await jobs.reconcile()
    assert mesh_calls == [0, 86400, 172800]
    now[0] += 59
    await jobs.reconcile()
    assert mesh_calls == [0, 86400, 172800]
    now[0] += 1
    await jobs.reconcile()
    assert mesh_calls == [0, 86400, 172800, 172860]
    await jobs.close()
    assert calls[-1][0] == 'shutdown-export'


@pytest.mark.asyncio
async def test_authority_jobs_shutdown_drains_and_exports_once_under_cancellation():
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from hivemind_authority.housekeeping import AuthorityJobs
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []
    async def snapshot(store, storage, *, now):
        entered.set()
        await release.wait()
        calls.append('snapshot-complete')
    class Exporter:
        async def export(self, *, now=None, shutdown=False):
            if shutdown:
                calls.append('shutdown-export')
        async def prune(self, audit, *, now=None, retention_days):
            pass
    jobs = AuthorityJobs(SimpleNamespace(deployment_id='00000000-0000-0000-0000-000000000001'),
                         None, exporter=Exporter(), snapshot=snapshot,
                         wall=lambda: datetime(2026, 11, 2, 20, tzinfo=timezone.utc))
    jobs.start()
    await entered.wait()
    closing = asyncio.create_task(jobs.close())
    await asyncio.sleep(0)
    closing.cancel()
    await asyncio.sleep(0)
    assert not closing.done() and calls == []
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await closing
    await jobs.close()
    assert calls == ['snapshot-complete', 'shutdown-export']


@pytest.mark.asyncio
async def test_authority_jobs_attempts_shutdown_export_after_scheduler_failure():
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from hivemind_authority.housekeeping import AuthorityJobs
    calls = []
    class Exporter:
        async def export(self, *, now=None, shutdown=False):
            if shutdown:
                calls.append('shutdown-export')
    async def crash(stop):
        raise RuntimeError('scheduler failed')
    jobs = AuthorityJobs(SimpleNamespace(deployment_id='00000000-0000-0000-0000-000000000001'),
                         None, exporter=Exporter(), snapshot=None,
                         wall=lambda: datetime(2026, 11, 2, 20, tzinfo=timezone.utc))
    jobs.schedule.run = crash
    jobs.start()
    with pytest.raises(RuntimeError, match='^scheduler failed$'):
        await jobs.close()
    assert calls == ['shutdown-export']


@pytest.mark.asyncio
async def test_run_keeps_export_progressing_while_snapshot_is_busy():
    from hivemind_authority.housekeeping import Housekeeping
    busy, release, exported, stop = (asyncio.Event() for _ in range(4))
    async def snapshot():
        busy.set()
        await release.wait()
    count = [0]
    async def export():
        count[0] += 1
        if count[0] == 2:
            exported.set()
    task = asyncio.create_task(Housekeeping(snapshot, export, export_interval=0.01).run(stop))
    try:
        await asyncio.wait_for(busy.wait(), timeout=1)
        await asyncio.wait_for(exported.wait(), timeout=1)
        stop.set()
        release.set()
        await asyncio.wait_for(task, timeout=1)
    finally:
        if not task.done():
            task.cancel()


@pytest.mark.asyncio
async def test_cancelled_scheduler_waits_for_the_inflight_snapshot():
    from hivemind_authority.housekeeping import Housekeeping
    entered, release, stop, finished = (asyncio.Event() for _ in range(4))
    async def snapshot():
        entered.set()
        await release.wait()
        finished.set()
    async def export():
        pass
    task = asyncio.create_task(Housekeeping(snapshot, export).run(stop))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert stop.is_set() and finished.is_set()


@pytest.mark.asyncio
async def test_cancelled_manual_tick_waits_for_its_inflight_snapshot():
    from hivemind_authority.housekeeping import Housekeeping
    entered, release, finished = (asyncio.Event() for _ in range(3))
    async def snapshot():
        entered.set()
        await release.wait()
        finished.set()
    async def export():
        pass
    task = asyncio.create_task(Housekeeping(snapshot, export).tick())
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()


@pytest.mark.asyncio
async def test_snapshot_manifest_round_trip_rejects_corruption_and_populated_restore():
    import hashlib
    import json
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.install import bootstrap
    from hivemind_authority.protocol import Audit, StoreError
    from hivemind_authority.snapshot_remote import publish, restore, SnapshotError
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    user = '00000000-0000-0000-0000-000000000003'
    now = '2026-11-02T20:00:00.000000Z'
    class Storage:
        def __init__(self):
            self.objects = {}
            self.snapshot_reads = []
        async def publish_authority_snapshot(self, key, data):
            assert key not in self.objects
            self.objects[key] = data
            return hashlib.sha256(data).hexdigest()
        async def read_exact_bytes(self, key, *, max_bytes):
            return self.objects.get(key)
        async def read_authority_snapshot(self, key, *, size, sha256, max_bytes):
            self.snapshot_reads.append(key)
            value = self.objects[key]
            if len(value) != size or size > max_bytes or hashlib.sha256(value).hexdigest() != sha256:
                raise SnapshotError('snapshot_integrity')
            return value
    storage, source = Storage(), FakeAuthority(deployment)
    bootstrap(source, deployment_id=deployment, tenant_id=tenant, user_id=user, owner_email='owner@example.org',
              now=now, audit=Audit('00000000-0000-0000-0000-000000000004', now, 'system', deployment,
                                   'system', deployment, 'install', 'deployment', deployment, 'success'))
    async def capture_fake():
        return source.snapshot()
    async def verify_fake(snapshot):
        staged = FakeAuthority(deployment)
        staged.restore(snapshot)
        return bool(staged.verify_audit())
    async def reject_fake(snapshot):
        return False
    manifest = await publish(source, storage, now=now, capture=capture_fake)
    target = FakeAuthority(deployment)
    with pytest.raises(SnapshotError, match='^snapshot_verification$'):
        await restore(target, storage, manifest, max_bytes=2 * 1024 * 1024, verify=reject_fake)
    assert target.store_version == 0
    await restore(target, storage, manifest, max_bytes=2 * 1024 * 1024, verify=verify_fake)
    assert target.verify_audit() == source.verify_audit()
    reads = list(storage.snapshot_reads)
    with pytest.raises(SnapshotError, match='^snapshot_manifest$'):
        await restore(FakeAuthority(deployment), storage, manifest, max_bytes=1, verify=verify_fake)
    assert storage.snapshot_reads == reads
    raw = storage.objects[manifest]
    tampered = json.loads(raw)
    tampered['objects'][0]['key'] = '_system/authority/snapshots/foreign.sqlite'
    storage.objects[manifest] = json.dumps(tampered, sort_keys=True, separators=(',', ':')).encode()
    with pytest.raises(SnapshotError, match='^snapshot_manifest$'):
        await restore(FakeAuthority(deployment), storage, manifest, max_bytes=2 * 1024 * 1024, verify=verify_fake)
    assert storage.snapshot_reads == reads
    storage.objects[manifest] = raw
    with pytest.raises(StoreError, match='^snapshot$'):
        await restore(target, storage, manifest, max_bytes=2 * 1024 * 1024, verify=verify_fake)
    data_key = next(k for k in storage.objects if k.endswith('.sqlite'))
    storage.objects[data_key] += b'corrupt'
    with pytest.raises(SnapshotError):
        await restore(FakeAuthority(deployment), storage, manifest, max_bytes=2 * 1024 * 1024, verify=verify_fake)

    # #1726's PostgreSQL snapshot is a canonical envelope containing pg_dump
    # and a restore projection; publish the actual SQL separately, too.
    import base64
    from types import SimpleNamespace
    from hivemind_authority.protocol import Snapshot
    sql = b'-- synthetic postgres dump\n'
    payload = json.dumps(dict(dump=base64.b64encode(sql).decode(), dump_sha256=hashlib.sha256(sql).hexdigest(),
                              rows={}, deployment={}), sort_keys=True, separators=(',', ':')).encode()
    postgres = Snapshot(deployment, 1, 7, 'postgres', payload)
    remote = Storage()
    pg_manifest = await publish(SimpleNamespace(deployment_id=deployment, snapshot=lambda: postgres), remote, now=now)
    assert next(value for key, value in remote.objects.items() if key.endswith('.sql')) == sql
    restored = []
    pg_target = SimpleNamespace(deployment_id=deployment, restore=restored.append)
    async def verify_postgres_fixture(snapshot):
        return snapshot == postgres
    await restore(pg_target, remote, pg_manifest, max_bytes=2 * 1024 * 1024, verify=verify_postgres_fixture)
    assert restored == [postgres]
    sql_key = next(key for key in remote.objects if key.endswith('.sql'))
    remote.objects[sql_key] = b'not the captured dump'
    with pytest.raises(SnapshotError):
        await restore(pg_target, remote, pg_manifest, max_bytes=2 * 1024 * 1024, verify=verify_postgres_fixture)
    assert restored == [postgres]


@pytest.mark.asyncio
async def test_cancelled_snapshot_capture_drains_without_blocking_event_loop():
    import threading
    from types import SimpleNamespace
    from hivemind_authority.protocol import Snapshot
    from hivemind_authority.snapshot_remote import publish
    entered, release = threading.Event(), threading.Event()
    deployment = '00000000-0000-0000-0000-000000000001'
    def capture():
        entered.set()
        assert release.wait(5)
        return Snapshot(deployment, 1, 0, 'sqlite', b'snapshot')
    task = asyncio.create_task(publish(SimpleNamespace(deployment_id=deployment, snapshot=capture), None,
                                       now='2026-11-02T20:00:00.000000Z'))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.asyncio
async def test_temporary_sqlite_staging_cleans_only_after_verification_drains(tmp_path, monkeypatch):
    from hivemind_authority.protocol import Snapshot
    from hivemind_authority import snapshot_remote
    deployment = '00000000-0000-0000-0000-000000000001'
    entered, release = asyncio.Event(), asyncio.Event()
    foreign = tmp_path / 'foreign.txt'
    foreign.write_text('keep')
    opened = []
    class Stage:
        def __init__(self, path, dep):
            assert dep == deployment
            self.path = path
            path.write_text('staging')
            opened.append(self)
        def close(self):
            assert release.is_set()
            opened.append('closed')
    async def verify(snapshot, stage, sink):
        entered.set()
        await release.wait()
        assert stage.path.exists()
        return True
    monkeypatch.setattr(snapshot_remote, 'verify_staged', verify)
    snapshot = Snapshot(deployment, 1, 0, 'sqlite', b'image')
    task = asyncio.create_task(snapshot_remote.verify_temporary_sqlite(
        snapshot, object(), directory=tmp_path, store_factory=Stage))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done() and opened[0].path.exists()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert opened[-1] == 'closed' and not opened[0].path.exists() and foreign.read_text() == 'keep'


@pytest.mark.asyncio
async def test_reconciler_runs_at_start_and_daily_with_independent_retry(monkeypatch):
    from types import SimpleNamespace
    from hivemind_authority.housekeeping import AuthorityJobs
    now, calls = [0.0], []
    class Reconciler:
        def pending_reconciliations(self):
            return [('tenant', 'preparing'), ('tenant', 'retiring')]
        async def reconcile(self, tenant, space, deployment):
            calls.append((now[0], tenant, space, deployment))
            if now[0] == 0 and space == 'preparing':
                raise RuntimeError('private details')
        async def reconcile_personal_defaults(self, exporter):
            defaults.append(now[0])
    class Exporter:
        async def export(self, **kwargs):
            pass
        async def prune(self, *args, **kwargs):
            pass
    async def noop(*args, **kwargs):
        pass
    monkeypatch.setattr('hivemind_authority.housekeeping.prune_command_receipts', noop)
    jobs = AuthorityJobs(SimpleNamespace(deployment_id='deployment'), None, exporter=Exporter(),
                         snapshot=noop, clock=lambda: now[0])
    jobs.reconciler = Reconciler()
    defaults = []
    await jobs.schedule.tick()
    assert [row[2] for row in calls] == ['preparing', 'retiring']
    now[0] = 59
    await jobs.schedule.tick()
    assert len(calls) == 2
    now[0] = 60
    await jobs.schedule.tick()
    assert [row[2] for row in calls[2:]] == ['preparing', 'retiring']
    now[0] += 86400
    await jobs.schedule.tick()
    assert [row[2] for row in calls[4:]] == ['preparing', 'retiring']
    assert defaults == [0, 60, 86460]



@pytest.mark.asyncio
async def test_operational_snapshot_is_one_more_job_with_independent_retry(caplog):
    # OP7 (#1493): same schedule, own due time; its failure never re-runs the
    # authority snapshot and only its fixed code is logged.
    from types import SimpleNamespace
    from datetime import datetime
    from hivemind_authority.housekeeping import AuthorityJobs, Housekeeping
    from hivemind_storage.sqlite import StoreError
    now, calls = [0.0], []
    async def snapshot():
        calls.append(('authority', now[0]))
    async def export():
        pass
    async def operational():
        calls.append(('operational', now[0]))
        if now[0] == 0:
            raise StoreError('operational_snapshot')
    jobs = Housekeeping(snapshot, export, clock=lambda: now[0], operational=operational)
    await jobs.tick()
    assert sorted(calls) == [('authority', 0), ('operational', 0)]
    assert 'authority operational failed code=operational_snapshot' in caplog.text
    now[0] = 60
    await jobs.tick()
    assert calls[2:] == [('operational', 60)]
    now[0] = 86400
    await jobs.tick()
    assert calls[3:] == [('authority', 86400)]
    now[0] = 86460
    await jobs.tick()
    assert calls[4:] == [('operational', 86460)]
    # AuthorityJobs adds the job only for Core's started runtime and passes an
    # aware wall clock; a worker or tool context gets the unchanged schedule.
    seen = []
    async def capture(*, now):
        seen.append(now)
    class Exporter:
        async def export(self, **kwargs):
            pass
    store = SimpleNamespace(deployment_id='d')
    with_job = AuthorityJobs(store, None, exporter=Exporter(), snapshot=snapshot, operational=capture)
    without = AuthorityJobs(store, None, exporter=Exporter(), snapshot=snapshot)
    assert [n for n, _, _ in with_job.schedule._jobs][-1] == 'operational'
    assert 'operational' not in [n for n, _, _ in without.schedule._jobs]
    await with_job._operational_snapshot()
    assert type(seen[0]) is datetime and seen[0].utcoffset().total_seconds() == 0
