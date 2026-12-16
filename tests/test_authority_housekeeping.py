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


# #3433. Search recorded before adding these (rg 'audit_lock|verify|overlap'
# tests/test_authority_housekeeping.py tests/test_authority_startup.py): no
# test covered audit jobs running together or a verification job, so these
# are new; they reuse the AuthorityJobs stubs of the schedule test above.
@pytest.mark.asyncio
async def test_audit_jobs_never_overlap_while_snapshot_runs_beside_them():
    from hivemind_authority.housekeeping import Housekeeping
    active, peak, order, release = [0], [0], [], asyncio.Event()
    def audit_job(name):
        async def action():
            active[0] += 1
            peak[0] = max(peak[0], active[0])
            order.append(name)
            try:
                await asyncio.sleep(0)
                if name == 'export':
                    await release.wait()
            finally:
                active[0] -= 1
        return action
    snapshotted = asyncio.Event()
    async def snapshot():
        snapshotted.set()
    jobs = Housekeeping(snapshot, audit_job('export'), prune=audit_job('prune'), verify=audit_job('verify'))
    tick = asyncio.create_task(jobs.tick())
    # The snapshot is not an audit job: it completes while the export holds the lock.
    await asyncio.wait_for(snapshotted.wait(), timeout=1)
    assert order == ['export']
    release.set()
    await asyncio.wait_for(tick, timeout=1)
    assert peak[0] == 1 and order == ['export', 'prune', 'verify']


def _verification_jobs(monkeypatch, now, verify, store=None):
    from types import SimpleNamespace
    from hivemind_authority.housekeeping import AuthorityJobs
    async def snapshot(store, storage, *, now):
        pass
    async def receipt_prune(store, now):
        pass
    monkeypatch.setattr('hivemind_authority.housekeeping.prune_command_receipts', receipt_prune)
    class Exporter:
        async def export(self, *, now=None, shutdown=False):
            pass
        async def prune(self, audit, *, now=None, retention_days):
            pass
    async def mesh():
        pass
    store = store or SimpleNamespace(deployment_id='00000000-0000-0000-0000-000000000001')
    return AuthorityJobs(store, None,
                         exporter=Exporter(), snapshot=snapshot, clock=lambda: now[0], mesh_reconcile=mesh,
                         full_verification=verify)


@pytest.mark.asyncio
async def test_daily_full_verification_runs_when_due_and_its_failures_stay_visible(monkeypatch, caplog):
    from datetime import timedelta
    from hivemind_authority import checkpoint
    from hivemind_authority.protocol import StoreError
    now, runs, ages, failures = [0.0], [], [None], []
    monkeypatch.setattr(checkpoint, 'age', lambda store: ages[0])
    async def verify():
        runs.append(now[0])
        if failures:
            raise StoreError(failures.pop())
    jobs = _verification_jobs(monkeypatch, now, verify)
    await jobs.schedule.tick()
    assert runs == [0]  # No usable checkpoint: due at once.
    ages[0], now[0] = timedelta(hours=19, minutes=59), 900.0
    await jobs.schedule.tick()
    assert runs == [0]
    ages[0], now[0], failures[:] = timedelta(hours=20), 1800.0, ['audit']
    await jobs.schedule.tick()
    assert runs == [0, 1800] and 'authority verify failed code=audit; retry scheduled' in caplog.text
    now[0] = 1800 + 899
    await jobs.schedule.tick()
    assert runs == [0, 1800]
    now[0], failures[:] = 2700.0, ['verification_timeout']
    await jobs.schedule.tick()
    assert runs[-1] == 2700 and 'authority verify failed code=verification_timeout' in caplog.text
    await jobs.close()


@pytest.mark.asyncio
async def test_stopping_core_cancels_the_running_full_verification(monkeypatch):
    from hivemind_authority import checkpoint
    monkeypatch.setattr(checkpoint, 'age', lambda store: None)
    started, cancelled = asyncio.Event(), []
    async def verify():
        started.set()
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise
    jobs = _verification_jobs(monkeypatch, [0.0], verify)
    task = asyncio.create_task(jobs._verify())
    await asyncio.wait_for(started.wait(), timeout=1)
    jobs._stop.set()
    await asyncio.wait_for(task, timeout=1)
    assert cancelled == [True]


@pytest.mark.asyncio
@pytest.mark.parametrize('script,code', [
    ('print(\'{"status":"ok"}\')', None),
    ('import sys; print(\'{"status":"error","code":"audit"}\'); sys.exit(1)', 'audit'),
    ('import sys; print(\'{"status":"error","code":"/secret/path"}\'); sys.exit(1)', 'verification_failed'),
    ('print(\'{"status":"ok"}\'); raise SystemExit(3)', 'verification_failed'),
    ('print("ok")', 'verification_failed'),
    ('import time; time.sleep(30)', 'verification_timeout'),
])
async def test_full_verification_child_reports_only_fixed_codes(script, code):
    import sys
    from hivemind_authority.protocol import StoreError
    from live_mem.core.audit_verify import run_full_verification
    argv = (sys.executable, '-I', '-c', script)
    if code is None:
        assert await run_full_verification(argv=argv, timeout=30) is None
    else:
        with pytest.raises(StoreError) as raised:
            await run_full_verification(argv=argv, timeout=0.5 if code == 'verification_timeout' else 30)
        assert str(raised.value) == code


@pytest.mark.parametrize('error,code', [('audit', 'audit'), ('input', 'verification_failed'), (None, 'verification_failed')])
def test_full_verification_main_prints_one_fixed_status(monkeypatch, capsys, error, code):
    import json
    from live_mem.core import audit_verify
    from hivemind_authority.protocol import StoreError
    async def verify(settings):
        raise StoreError(error) if error else RuntimeError('/private/path and secret detail')
    monkeypatch.setattr(audit_verify, 'verify', verify)
    monkeypatch.setattr('live_mem.config.get_settings', lambda: None)
    with pytest.raises(SystemExit) as exited:
        audit_verify.main()
    assert exited.value.code == 1
    output = capsys.readouterr()
    assert json.loads(output.out) == {'status': 'error', 'code': code} and 'secret' not in output.out + output.err


@pytest.mark.asyncio
@pytest.mark.parametrize('code,kept', [('audit', False), ('verification_failed', True), ('verification_timeout', True), ('conflict', True)])
async def test_a_full_verification_that_finds_damage_removes_the_checkpoint(monkeypatch, tmp_path, code, kept):
    from types import SimpleNamespace
    from hivemind_authority.protocol import StoreError
    target = tmp_path / 'authority.sqlite.verified.json'
    target.write_text('{}')
    store = SimpleNamespace(deployment_id='00000000-0000-0000-0000-000000000001', _checkpoint_path=target)
    async def verify():
        raise StoreError(code)
    jobs = _verification_jobs(monkeypatch, [0.0], verify, store)
    with pytest.raises(StoreError, match=f'^{code}$'):
        await jobs._verify()
    # Damage makes every later pass verify in full and fail closed; an
    # inconclusive run leaves the checkpoint to its 23-hour expiry.
    assert target.exists() == kept


async def test_backlogged_prune_yields_between_batches_then_returns_to_daily():
    from hivemind_authority.housekeeping import Housekeeping
    now, calls = [0], []
    async def idle():
        pass
    async def prune():
        calls.append(now[0])
        return len(calls) == 1
    jobs = Housekeeping(idle, idle, prune=prune, clock=lambda: now[0])
    for now[0] in (0, 59, 60, 120, 86460):
        await jobs.tick()
    assert calls == [0, 60, 86460]


@pytest.mark.asyncio
async def test_snapshot_disk_full_and_unexpected_failures_say_what_failed(caplog):
    # A full volume has its own code; any other unexpected failure names its type, never its message.
    import sqlite3
    from hivemind_authority.housekeeping import Housekeeping
    from hivemind_authority.protocol import StoreError
    now = [0.0]
    failures = [StoreError('snapshot_disk_full'), sqlite3.OperationalError('database or disk is full: /secret/path')]
    async def snapshot():
        raise failures.pop(0)
    async def export():
        pass
    jobs = Housekeeping(snapshot, export, clock=lambda: now[0])
    await jobs.tick()
    assert 'authority snapshot failed code=snapshot_disk_full; retry scheduled' in caplog.text
    now[0] = 60
    await jobs.tick()
    assert 'authority snapshot failed code=unexpected_error type=OperationalError; retry scheduled' in caplog.text
    assert '/secret/path' not in caplog.text
