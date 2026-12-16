"""The unchanged A1 public contract cases run on each production backend."""
import os
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import pytest

from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION

from hivemind_authority.protocol import StoreError
from hivemind_authority.sqlite import SQLiteAuthority
from tests import test_authority_fake as contract

# Keep A1 test bodies/assertions byte-for-byte; fake-only white-box cases stay in A1.
for _name in dir(contract):
    if _name.startswith('test_') and not _name.startswith('test_fake_'):
        globals()[_name] = getattr(contract, _name)
store = contract.store


@pytest.fixture(params=['sqlite', 'postgres'])
def authority_factory(request, tmp_path):
    opened = []
    if request.param == 'postgres' and not os.environ.get('AUTHORITY_POSTGRES_DSN'):
        pytest.skip('PostgreSQL16 service proof: set AUTHORITY_POSTGRES_DSN')
    def factory(deployment):
        if request.param == 'sqlite':
            result = SQLiteAuthority(tmp_path / (uuid4().hex+'.sqlite'), deployment)
        else:
            from hivemind_authority.postgres import PostgresAuthority
            result = PostgresAuthority(os.environ['AUTHORITY_POSTGRES_DSN'], deployment,
                schema='authority_test_'+uuid4().hex,
                pg_dump=(os.environ.get('AUTHORITY_PG_DUMP', 'pg_dump'),))
        opened.append(result)
        return result
    factory.dialect = request.param
    yield factory
    for result in opened:
        result.close()


def test_native_consolidation_keeps_selection_and_budget_across_two_takeovers(store):
    """Extend the lease/budget witnesses with the newly admitted native recovery."""
    import json
    from hivemind_authority.jobs import JobRepository
    c = contract
    store.transact(c.TENANT, 1, c.event(1880), lambda tx: tx.put('spaces', dict(
        space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
        created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')))
    jobs, job_id = JobRepository(store), str(uuid4())
    # Claiming a lease never grants these rights; the native handler must
    # reconstruct and revalidate the captured identity before reading objects.
    jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation',
                 {'identity': {'space_id': 'team'}, 'selected': '', 'requested_by': 'reader'}, c.AT)
    worker = jobs.acquire_worker('first', c.AT, lease_seconds=60, quarantine_seconds=40)
    first = jobs.claim(c.TENANT, 'first', c.AT, lease_seconds=10, worker_term=worker['term'])
    budget = dict(selection='a' * 64, units=1, transient_retries=3)
    jobs.inference_budget(c.TENANT, job_id, 'first', 1, c.AT, 'start', budget)
    jobs.inference_budget(c.TENANT, job_id, 'first', 1, c.AT, 'call', 1)
    selection = dict(sources=[['team/live/original.md', 'b' * 64]],
                     rules_sha256='c' * 64, batch_size=1, budget_plan=budget)
    checkpoint = jobs.consolidation_checkpoint(c.TENANT, job_id, 'first', 1, c.AT,
                                               'selection', selection)
    assert checkpoint['selection'] == selection
    for term, now in [(2, '2026-11-02T20:00:11.000000Z'),
                      (3, '2026-11-02T20:00:22.000000Z')]:
        row = jobs.claim(c.TENANT, 'first', now, lease_seconds=10, worker_term=worker['term'])
        assert row['job_id'] == job_id and row['lease_term'] == term
        body = json.loads(row['payload'])
        assert body['continuation'] == checkpoint
        assert body['inference_budget']['calls'] == 1
        before = jobs.get(c.TENANT, job_id)
        with pytest.raises(StoreError, match='^conflict$'):
            jobs.consolidation_checkpoint(c.TENANT, job_id, 'first', 1, now, 'selection', selection)
        changed = dict(selection, sources=[['team/live/different.md', 'd' * 64]])
        with pytest.raises(StoreError, match='^constraint$'):
            jobs.consolidation_checkpoint(c.TENANT, job_id, 'first', term, now,
                                         'selection', changed)
        assert jobs.get(c.TENANT, job_id) == before
        erased = dict(before)
        payload = json.loads(erased['payload'])
        payload.pop('continuation')
        erased['payload'] = json.dumps(payload)
        with pytest.raises(StoreError, match='^constraint$'):
            store.operational_transact(c.event(1880 + term),
                lambda tx: tx.scoped(c.TENANT).put('jobs', erased))
        assert jobs.get(c.TENANT, job_id) == before
    assert first['attempts'] == 1
    assert store.verify_audit()


@pytest.mark.parametrize('fault', ['unexpected_index', 'missing_target_index', 'collation', 'missing_user_display_name'])
def test_open_refuses_unexpected_index_as_schema_mismatch(authority_factory, fault):
    from hivemind_authority.schema import SchemaError, open_postgres, open_sqlite
    store = authority_factory(contract.DEPLOYMENT)
    if store.dialect == 'sqlite':
        if fault == 'collation': pytest.skip('PostgreSQL collation contract')
        import sqlite3
        with sqlite3.connect(store.path) as db:
            if fault == 'missing_user_display_name':
                db.execute('ALTER TABLE users DROP COLUMN display_name')
            else:
                db.execute('DROP INDEX audit_events_target_at_utc_idx' if fault == 'missing_target_index'
                           else 'CREATE INDEX unexpected_index ON users(email)')
        reopen = lambda: open_sqlite(store.path, supported_version=AUTHORITY_SCHEMA_VERSION)
    else:
        with store._raw() as db:
            if fault == 'collation':
                db.execute(f'ALTER TABLE {store.schema}.audit_events ALTER COLUMN target_id TYPE TEXT COLLATE "default"')
            elif fault == 'missing_target_index':
                db.execute(f'DROP INDEX {store.schema}.audit_events_target_at_utc_idx')
            elif fault == 'missing_user_display_name':
                db.execute(f'ALTER TABLE {store.schema}.users DROP COLUMN display_name')
            else:
                db.execute(f'CREATE INDEX unexpected_index ON {store.schema}.users(email)')
        reopen = lambda: open_postgres(store._dsn, store.schema, supported_version=AUTHORITY_SCHEMA_VERSION)
    with pytest.raises(SchemaError, match='^schema_mismatch$'):
        reopen()
    if fault == 'missing_user_display_name':
        # A pre-release store missing the field must remain untouched.
        if store.dialect == 'sqlite':
            with sqlite3.connect(store.path) as db:
                assert 'display_name' not in {row[1] for row in db.execute('PRAGMA table_info(users)')}
        else:
            with store._raw() as db:
                assert db.execute("SELECT 1 FROM information_schema.columns WHERE table_schema=? "
                    "AND table_name='users' AND column_name='display_name'", (store.schema,)).fetchone() is None
        return
    if store.dialect == 'sqlite':
        with sqlite3.connect(store.path) as db:
            assert bool(db.execute("SELECT 1 FROM sqlite_master WHERE name=?",
                ('audit_events_target_at_utc_idx' if fault == 'missing_target_index' else 'unexpected_index',)).fetchone()) is not (fault == 'missing_target_index')
    else:
        with store._raw() as db:
            if fault == 'collation':
                assert db.execute("SELECT collation_name FROM information_schema.columns WHERE table_schema=? "
                    "AND table_name='audit_events' AND column_name='target_id'", (store.schema,)).fetchone()[0] is None
            else:
                assert bool(db.execute("SELECT 1 FROM pg_indexes WHERE schemaname=? AND indexname=?",
                    (store.schema, 'audit_events_target_at_utc_idx' if fault == 'missing_target_index' else 'unexpected_index')).fetchone()) is not (fault == 'missing_target_index')


def test_bootstrap_auth_mode_survives_snapshot_and_rejects_tampering(authority_factory):
    from dataclasses import replace
    from hivemind_authority.install import bootstrap
    store = authority_factory(contract.DEPLOYMENT)
    install = contract.event(action='install')
    bootstrap(store, deployment_id=contract.DEPLOYMENT, tenant_id=contract.TENANT, user_id=contract.USER,
              owner_email='owner@example.org', now=contract.AT, audit=install, auth_mode='off')
    instance = store.read(None, lambda q: q.instance_id)
    assert instance and instance != contract.DEPLOYMENT
    from hivemind_authority.loader import SnapshotLoader
    deployment = SnapshotLoader(store).load().deployment
    assert deployment['instance_id'] == instance and deployment['auth_mode'] == 'off'
    assert deployment['auth_mode_epoch'] == 1
    with pytest.raises(TypeError):
        deployment['instance_id'] = contract.DEPLOYMENT
    transition = replace(contract.event(2), action='authority.auth_mode')
    store.transact(None, 1, transition, lambda tx: tx.set_auth_mode('on'))
    image = store.snapshot()
    restored = authority_factory(contract.DEPLOYMENT)
    restored.restore(image)
    assert restored.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch)) == ('on', 2) and restored.verify_audit()
    assert restored.read(None, lambda q: q.instance_id) == instance
    with restored._session(True):
        restored._db.execute("UPDATE deployment SET auth_mode='off'")
    with pytest.raises(StoreError, match='^audit$'):
        restored.verify_audit()






def test_writer_failure_and_missing_audit_are_atomic(store, monkeypatch):
    original = store._append
    before = store.verify_audit()
    monkeypatch.setattr(store, '_append', lambda *args: None)
    with pytest.raises(StoreError, match='^audit$'):
        store.transact(contract.TENANT, 1, contract.event(2), lambda tx: tx.put('groups', contract.group()))
    assert store.store_version == 1
    assert store.read(contract.TENANT, lambda q: q.scan('groups')) == ()
    monkeypatch.setattr(store, '_append', original)
    assert store.verify_audit() == before
    store.transact(contract.TENANT, 1, contract.event(2), lambda tx: tx.put('groups', contract.group()))
    with store._session():
        assert store._db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 2


def test_mvcc_readers_and_two_writers_compare_version(store):
    entered, release = Event(), Event()
    def waiting(tx):
        tx.put('groups', contract.group())
        entered.set()
        assert release.wait(5)
    with ThreadPoolExecutor(3) as pool:
        first = pool.submit(store.transact, contract.TENANT, 1, contract.event(2), waiting)
        assert entered.wait(5)
        try:
            reader = pool.submit(store.read, contract.TENANT, lambda q: (q.store_version, q.scan('groups')))
            assert reader.result(timeout=1) == (1, ())
            second = pool.submit(store.transact, contract.TENANT, 1, contract.event(3), lambda tx: None)
        finally:
            release.set()
        first.result(timeout=5)
        with pytest.raises(StoreError, match='^conflict$'):
            second.result(timeout=5)
    assert store.store_version == 2
    assert store.read(contract.TENANT, lambda q: q.scan('groups')) == (contract.group(),)
    assert store.verify_audit()


@pytest.mark.parametrize('kinds', [('consolidation', 'consolidation'), ('consolidation', 'gc')])
def test_durable_jobs_two_workers_race_for_same_space(store, kinds):
    from threading import Barrier
    from hivemind_authority.jobs import JobRepository
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(840), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    for kind in kinds:
        jobs.enqueue(c.TENANT, str(uuid4()), 'team', kind, {}, c.AT)
    start = Barrier(2)
    def claim(owner):
        start.wait(timeout=5)
        return JobRepository(store).claim(c.TENANT, owner, c.AT, lease_seconds=10)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(claim, ('worker-a', 'worker-b')))
    assert sum(result is not None for result in results) == 1
    assert sorted(row['state'] for row in store.read(c.TENANT, lambda q: q.scan('jobs'))) == ['queued', 'running']
    assert store.verify_audit()


def test_only_one_concurrent_reservation_gets_the_last_inference_call(store):
    # Reuse the race fixture above: claim exclusion does not prove the last
    # shared call is reserved atomically across two store callbacks.
    from threading import Barrier
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.inference_budget import BudgetError
    c = contract
    store.transact(c.TENANT, 1, c.event(1840), lambda tx: tx.put('spaces', dict(
        space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
        created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')))
    jobs, job_id = JobRepository(store), str(uuid4())
    jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation', {}, c.AT)
    jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=10)
    jobs.inference_budget(c.TENANT, job_id, 'worker', 1, c.AT, 'start',
                          {'selection': 'c' * 64, 'units': 1, 'transient_retries': 3})
    for _ in range(4):
        jobs.inference_budget(c.TENANT, job_id, 'worker', 1, c.AT, 'call', 1)
    start = Barrier(2)
    def reserve(_):
        start.wait(timeout=5)
        try:
            JobRepository(store).inference_budget(c.TENANT, job_id, 'worker', 1, c.AT, 'call', 1)
            return 'reserved'
        except BudgetError as error:
            return str(error)
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(reserve, range(2)))
    assert sorted(results) == ['batch_budget_exhausted', 'reserved']
    assert jobs.status(c.TENANT, job_id)['inference_budget']['calls'] == 5
    assert store.verify_audit()


def test_space_activity_mark_moves_with_possible_effects_not_with_liveness(store):
    # Search: `rg space_activity tests` was empty and the claim/lease cases above pin
    # the row itself. The gap is what a process that does not run the job can see.
    from hivemind_authority.jobs import JobRepository
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(841), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(uuid4())
    look = lambda now=c.AT: jobs.space_activity('team', now)
    idle = look()
    assert idle == (False, 0, False, ((), ())) and jobs.space_activity('unknown-space', c.AT) == idle
    jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation', {}, c.AT)
    queued = look()
    assert queued[:3] == (False, 1, False)
    term = jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=10)['lease_term']
    running = look()
    assert running[:3] == (True, 0, True)
    jobs.heartbeat(c.TENANT, job_id, 'worker', term, c.AT, lease_seconds=10)
    jobs.progress(c.TENANT, job_id, 'worker', term, c.AT, {'phase': 'batch_done'})
    assert look() == running
    expired = look(JobRepository._plus(c.AT, 11))
    assert expired[:3] == (True, 0, False)
    jobs.fail(c.TENANT, job_id, 'worker', term, c.AT, 'worker_failed')  # requeued, not terminal
    retried = look()
    assert retried[:3] == (False, 1, False)
    term = jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=10)['lease_term']
    rerun = look()
    jobs.succeed(c.TENANT, job_id, 'worker', term, c.AT)
    done = look()
    assert done[:3] == (False, 0, False)
    marks = [value.mark for value in (idle, queued, running, expired, retried, rerun, done)]
    assert len(set(marks)) == len(marks)


def test_operational_heartbeat_races_policy_write_without_lost_version(store):
    # Search: test_mvcc_readers_and_two_writers_compare_version covers two
    # policy writers; the unversioned worker transaction is a new writer class.
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.loader import SnapshotLoader
    c = contract
    jobs = JobRepository(store)
    jobs.acquire_worker('worker', c.AT, lease_seconds=30, quarantine_seconds=40)
    loader = SnapshotLoader(store)
    first = loader.load()
    start = __import__('threading').Barrier(2)
    def heartbeat():
        start.wait(timeout=5)
        for _ in range(20):
            jobs.heartbeat_worker('worker', 1, c.AT, lease_seconds=30)
    def policy_write():
        start.wait(timeout=5)
        store.transact(c.TENANT, 1, c.event(844), lambda tx: tx.put('groups', c.group()))
    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(heartbeat), pool.submit(policy_write)]
        for future in futures:
            future.result(timeout=20)
    current = loader.load()
    assert current is not first and current.store_version == store.store_version == 2
    assert current.tables['groups'] == (c.group(),)
    assert store.verify_audit()


@pytest.mark.parametrize('damage', ['lease', 'payload', 'work', 'clock', 'progress-count', 'progress-content', 'budget-count', 'budget-version'])
def test_corrupt_operational_job_fails_closed(store, damage):
    # Search: test_chain_corruption verifies policy/audit bytes, but operational
    # jobs no longer contribute row digests and need their own structural guard.
    from hivemind_authority.jobs import JobRepository
    c = contract
    store.transact(c.TENANT, 1, c.event(845), lambda tx: tx.put('spaces', dict(
        space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
        created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')))
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'corrupt-job', 'team', 'consolidation', {}, c.AT)
    jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=10)
    with store._session(True):
        if damage == 'lease':
            store._db.execute("UPDATE jobs SET lease_owner=NULL WHERE job_id=?", ('corrupt-job',))
        elif damage == 'payload':
            store._db.execute("UPDATE jobs SET payload='not-json' WHERE job_id=?", ('corrupt-job',))
        else:
            import json
            body = json.loads(store._db.execute("SELECT payload FROM jobs WHERE job_id=?", ('corrupt-job',)).fetchone()[0])
            if damage == 'progress-count':
                body['progress'] = {'phase': 'running', 'notes_done': True}
            elif damage == 'progress-content':
                body['progress'] = {'phase': 'running', 'private_content': 'must never be exposed'}
            elif damage == 'work':
                body['work'] = 'invalid'
            elif damage == 'budget-count':
                body['inference_budget']['calls'] = True
            elif damage == 'budget-version':
                body['inference_budget']['version'] = 2
            else:
                body['last_seen_at'] = '2026-11-02T19:59:59.000000Z'
            store._db.execute('UPDATE jobs SET payload=? WHERE job_id=?', (json.dumps(body), 'corrupt-job'))
    with pytest.raises(StoreError, match='^audit$'):
        store.verify_audit()


def test_durable_job_survives_sqlite_close_and_reopen(tmp_path):
    from hivemind_authority.jobs import JobRepository
    c = contract
    path = tmp_path / 'jobs.sqlite'
    store = SQLiteAuthority(path, c.DEPLOYMENT)
    def seed(tx):
        tx.put('tenants', dict(tenant_id=c.TENANT, name='team', status='active'))
        tx.scoped(c.TENANT).put('spaces', dict(space_id='team', tenant_id=c.TENANT,
            owner_user_id=None, kind='common', created_at=c.AT, status_changed_at=c.AT,
            retired_at=None, status='active'))
    store.transact(None, 0, c.event(), seed)
    job_id = str(uuid4())
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation', {}, c.AT)
    jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=10)
    plan = {'selection': 'b' * 64, 'units': 1, 'transient_retries': 3}
    jobs.inference_budget(c.TENANT, job_id, 'worker', 1, c.AT, 'start', plan)
    jobs.inference_budget(c.TENANT, job_id, 'worker', 1, c.AT, 'call', 1)
    jobs.inference_budget(c.TENANT, job_id, 'worker', 1, c.AT, 'wait', 60)
    jobs.fail(c.TENANT, job_id, 'worker', 1, c.AT, 'provider_unavailable')
    store.close()
    reopened = SQLiteAuthority(path, c.DEPLOYMENT)
    try:
        jobs = JobRepository(reopened)
        claimed = jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=10)
        assert claimed['job_id'] == job_id
        assert claimed['lease_term'] == 2 and claimed['attempts'] == 2
        budget = jobs.inference_budget(c.TENANT, job_id, 'worker', 2, c.AT, 'start', plan)
        assert budget['calls'] == 1 and budget['wait_seconds'] == 60
        assert jobs.inference_budget(c.TENANT, job_id, 'worker', 2, c.AT, 'call', 1)['calls'] == 2
        assert jobs.succeed(c.TENANT, job_id, 'worker', claimed['lease_term'], c.AT)['state'] == 'succeeded'
        assert reopened.verify_audit()
    finally:
        reopened.close()


def test_group_member_survives_sqlite_close_and_open_sqlite(tmp_path):
    # #2214: SQLite 3.40 reported this valid row as a NOT NULL violation in the
    # startup integrity check, so a store with one group member stopped opening.
    # Distinct from the reopen above: startup path (open_sqlite) and the only
    # table whose NOT NULL column outside the key precedes its key columns.
    from hivemind_authority.schema import open_sqlite
    c = contract
    path = tmp_path / 'groups.sqlite'
    store = SQLiteAuthority(path, c.DEPLOYMENT)
    member = dict(tenant_id=c.TENANT, group_id=c.group()['group_id'], member_kind='user', member_id=c.USER)
    def seed(tx):
        tx.put('users', dict(origin='oidc', user_id=c.USER, status='active', email='u@example.org',
            email_normalized='u@example.org', created_at=c.AT, updated_at=c.AT))
        tx.put('tenants', dict(tenant_id=c.TENANT, name='team', status='active'))
        scoped = tx.scoped(c.TENANT)
        scoped.put('tenant_members', dict(tenant_id=c.TENANT, user_id=c.USER, role='member'))
        scoped.put('groups', c.group())
        scoped.put('group_members', member)
    store.transact(None, 0, c.event(), seed)
    store.close()
    reopened = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    try:
        assert [dict(row) for row in reopened.read(c.TENANT, lambda q: q.scan('group_members'))] == [member]
        assert reopened.verify_audit()
    finally:
        reopened.close()


async def test_worker_consumes_persisted_job_after_sqlite_restart(tmp_path):
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.job_fence import CURRENT_JOB_FENCE
    from live_mem.worker import JobWorker
    c = contract
    path = tmp_path / 'worker.sqlite'
    store = SQLiteAuthority(path, c.DEPLOYMENT)
    def seed(tx):
        tx.put('tenants', dict(tenant_id=c.TENANT, name='team', status='active'))
        tx.scoped(c.TENANT).put('spaces', dict(space_id='team', tenant_id=c.TENANT,
            owner_user_id=None, kind='common', created_at=c.AT, status_changed_at=c.AT,
            retired_at=None, status='active'))
    store.transact(None, 0, c.event(), seed)
    job_id = str(uuid4())
    JobRepository(store).enqueue(c.TENANT, job_id, 'team', 'consolidation', {'agent': 'a'}, c.AT)
    store.close()
    reopened = SQLiteAuthority(path, c.DEPLOYMENT)
    seen = []
    async def handle(job):
        seen.append((job['job_id'], job['lease_term'], CURRENT_JOB_FENCE.get()))
        return {'status': 'ok', 'notes_processed': 3, 'content': 'private model output'}
    try:
        worker = JobWorker(JobRepository(reopened), {'consolidation': handle}, owner='worker', clock=lambda: c.AT)
        assert await worker.run_once(c.TENANT) == 'succeeded'
        assert seen == [(job_id, 1, (job_id, 1))]
        status = JobRepository(reopened).status(c.TENANT, job_id)
        assert status['state'] == 'succeeded'
        assert status['result'] == {'status': 'ok', 'notes_processed': 3}
        assert 'private model output' not in JobRepository(reopened).get(c.TENANT, job_id)['payload']
        assert await worker.run_once(c.TENANT) == 'idle'
    finally:
        reopened.close()



@pytest.mark.parametrize('analytics', [True, False])
async def test_worker_reports_the_job_usage_minutes_as_final(tmp_path, monkeypatch, analytics):
    """#2170: model calls and MID writes of a job attempt land on its row, never in result."""
    import json
    from types import SimpleNamespace
    from hivemind_authority.jobs import JobRepository
    from datetime import datetime
    import live_mem.config as config
    from live_mem.core.analytics.activity import observe_usage
    from live_mem.worker import JobWorker
    c = contract
    settings = config.get_settings().model_copy(update={'analytics_enabled': analytics})
    monkeypatch.setattr(config, 'get_settings', lambda: settings)
    store = SQLiteAuthority(tmp_path / 'usage.sqlite', c.DEPLOYMENT)
    def seed(tx):
        tx.put('tenants', dict(tenant_id=c.TENANT, name='team', status='active'))
        tx.scoped(c.TENANT).put('spaces', dict(space_id='team', tenant_id=c.TENANT,
            owner_user_id=None, kind='common', created_at=c.AT, status_changed_at=c.AT,
            retired_at=None, status='active'))
    store.transact(None, 0, c.event(), seed)
    JobRepository(store).enqueue(c.TENANT, 'job', 'team', 'consolidation', {}, c.AT,
                                 analytics_generation='1' * 32)
    async def handle(job):
        observe_usage(SimpleNamespace(input_tokens=120, output_tokens=30))
        observe_usage(space='team', files=2)
        observe_usage(failed=True)
        return {'status': 'ok', 'notes_processed': 1}
    try:
        worker = JobWorker(JobRepository(store), {'consolidation': handle}, owner='worker', clock=lambda: c.AT)
        assert await worker.run_once(c.TENANT) == 'succeeded'
        row = JobRepository(store).get(c.TENANT, 'job')
        body = json.loads(row['payload'])
        assert body['result'] == {'status': 'ok', 'notes_processed': 1}
        if not analytics:
            assert 'usage' not in body  # nothing is claimed when analytics is off
            return
        minute = int(datetime.fromisoformat(c.AT).timestamp() // 60)
        assert body['usage'] == {'1': {'through': c.AT, 'final': True, 'minutes': [[minute, 120, 30, 1, 2, 0]]}}
    finally:
        store.close()


async def test_worker_retries_then_retains_sanitized_dead_letter(tmp_path):
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import JobWorker
    c = contract
    store = SQLiteAuthority(tmp_path / 'worker-failure.sqlite', c.DEPLOYMENT)
    def seed(tx):
        tx.put('tenants', dict(tenant_id=c.TENANT, name='team', status='active'))
        tx.scoped(c.TENANT).put('spaces', dict(space_id='team', tenant_id=c.TENANT,
            owner_user_id=None, kind='common', created_at=c.AT, status_changed_at=c.AT,
            retired_at=None, status='active'))
    store.transact(None, 0, c.event(), seed)
    jobs, job_id, seen = JobRepository(store), str(uuid4()), []
    jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation', {}, c.AT)
    async def fail(job):
        seen.append(job['lease_term'])
        raise RuntimeError('sensitive provider details')
    try:
        worker = JobWorker(jobs, {'consolidation': fail}, owner='worker', clock=lambda: c.AT)
        assert [await worker.run_once(c.TENANT) for _ in range(3)] == ['failed'] * 3
        assert await worker.run_once(c.TENANT) == 'idle'
        row = jobs.get(c.TENANT, job_id)
        assert row['state'] == 'dead_letter' and row['attempts'] == 3
        assert 'worker_failed' in row['payload'] and 'sensitive provider details' not in row['payload']
        assert seen == [1, 2, 3] and store.verify_audit()
    finally:
        store.close()


async def test_worker_continues_after_handler_cancels_itself(tmp_path):
    import asyncio
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import JobWorker
    c = contract
    store = SQLiteAuthority(tmp_path / 'worker-cancel.sqlite', c.DEPLOYMENT)
    def seed(tx):
        tx.put('tenants', dict(tenant_id=c.TENANT, name='team', status='active'))
        tx.scoped(c.TENANT).put('spaces', dict(space_id='team', tenant_id=c.TENANT,
            owner_user_id=None, kind='common', created_at=c.AT, status_changed_at=c.AT,
            retired_at=None, status='active'))
    store.transact(None, 0, c.event(), seed)
    jobs, job_id = JobRepository(store), str(uuid4())
    jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation', {}, c.AT, analytics_generation='1' * 32)
    async def cancel(_job):
        raise asyncio.CancelledError
    try:
        worker = JobWorker(jobs, {'consolidation': cancel}, owner='worker', clock=lambda: c.AT)
        assert await worker.run_once(c.TENANT) == 'failed'
        assert jobs.get(c.TENANT, job_id)['state'] == 'queued'
        # A handler cancellation is still retried; the final job is distinct
        # from a terminal exception, without changing the public job status.
        for _ in range(2):
            assert await worker.run_once(c.TENANT) == 'failed'
        assert jobs.get(c.TENANT, job_id)['state'] == 'dead_letter'
        from datetime import timedelta
        from live_mem.core.analytics import durable_activity, records
        from live_mem.core.analytics.generations import Generation
        start = records.parse_time(c.AT)
        projection = await durable_activity.read(store, {'team': Generation('team', '1' * 32, c.AT, start, None)},
                                                 start=start, cutoff=start + timedelta(seconds=1))
        (observed,) = projection.rows
        assert observed.state == 'cancelled' and observed.error == 'worker_failed'
        assert store.verify_audit()
    finally:
        store.close()


async def test_worker_never_invokes_handler_before_pending_effect_settles(store):
    from dataclasses import replace
    import json
    from uuid import UUID, uuid5
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import JobWorker
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(890), lambda tx: tx.put('spaces', space))
    jobs, job_id, seen = JobRepository(store), str(uuid4()), []
    jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation', {}, c.AT)
    jobs.claim(c.TENANT, 'old', c.AT, lease_seconds=10)
    committed_id = str(uuid4())
    attempted = c.event(891, action='mid.write', outcome='attempted',
                        detail=json.dumps({'settles_event_id': committed_id}, separators=(',', ':')))
    attempted = replace(attempted, event_id=str(uuid5(UUID(committed_id), 'attempted')))
    store.append_audit(attempted, fence=(job_id, 1))
    async def handle(job):
        seen.append(job['job_id'])
    now = '2026-11-02T20:00:11.000000Z'
    worker = JobWorker(jobs, {'consolidation': handle}, owner='new', clock=lambda: now)
    assert await worker.run_once(c.TENANT) == 'idle'
    assert not seen
    row = jobs.get(c.TENANT, job_id)
    assert row['state'] == 'running' and row['lease_term'] == 1 and row['attempts'] == 1
    committed = replace(attempted, event_id=committed_id, outcome='committed', at_utc=now,
                        detail=json.dumps({k: v for k, v in json.loads(attempted.detail).items()
                                           if k != 'settles_event_id'}, sort_keys=True, separators=(',', ':')))
    store.append_audit(committed)  # Legacy two-field fence has no worker identity.
    later = '2026-11-02T20:01:12.000000Z'
    restarted = JobWorker(JobRepository(store), {'consolidation': handle}, owner='later', clock=lambda: later)
    assert await restarted.run_once(c.TENANT) == 'idle'
    assert seen == [] and jobs.status(c.TENANT, job_id)['state'] == 'dead_letter'
    assert jobs.status(c.TENANT, job_id)['error_code'] == 'lease_expired'
    assert jobs.get(c.TENANT, job_id)['lease_term'] == 1
    assert store.verify_audit()


def test_worker_clock_skew_defers_only_the_consolidation_whose_lease_is_still_live(store):
    from hivemind_authority.jobs import JobRepository
    c = contract
    def seed(tx):
        for space in ('team', 'other'):
            tx.put('spaces', dict(space_id=space, tenant_id=c.TENANT, owner_user_id=None, kind='common',
                created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active'))
    store.transact(c.TENANT, 1, c.event(1880), seed)
    raw = '2026-11-02T20:00:09.000000Z'
    ahead = '2026-11-02T20:00:11.000000Z'
    jobs = JobRepository(store, clock=lambda: raw)
    jobs.enqueue(c.TENANT, 'live-lease', 'team', 'consolidation', {}, c.AT)
    assert jobs.claim(c.TENANT, 'old', c.AT, lease_seconds=10)['job_id'] == 'live-lease'
    jobs.enqueue(c.TENANT, 'independent', 'other', 'consolidation', {}, c.AT)
    store.append_audit(c.event(1881, at_utc=ahead))
    assert jobs.claim(c.TENANT, 'new', raw, lease_seconds=30)['job_id'] == 'independent'
    assert jobs.status(c.TENANT, 'live-lease')['state'] == 'running'
    assert jobs.claim(c.TENANT, 'new', ahead, lease_seconds=30) is None
    assert jobs.status(c.TENANT, 'live-lease')['error_code'] == 'lease_expired'
    assert store.verify_audit()


async def test_worker_cancels_handler_after_lease_is_reclaimed(store):
    import asyncio
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import JobWorker
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(892), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(uuid4())
    jobs.enqueue(c.TENANT, job_id, 'team', 'compaction', {}, c.AT)
    started, cancelled = asyncio.Event(), asyncio.Event()
    async def handler(_job):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.set()
    clock = [c.AT]
    worker = JobWorker(jobs, {'compaction': handler}, owner='old', clock=lambda: clock[0], lease_seconds=3)
    task = asyncio.create_task(worker.run_once(c.TENANT))
    try:
        await asyncio.wait_for(started.wait(), 3)
        clock[0] = '2026-11-02T20:00:04.000000Z'
        newer = await asyncio.to_thread(jobs.claim, c.TENANT, 'new', clock[0], lease_seconds=10)
        assert newer['job_id'] == job_id and newer['lease_term'] == 2
        assert await asyncio.wait_for(task, 4) == 'lease_lost'
        assert cancelled.is_set()
        row = jobs.get(c.TENANT, job_id)
        assert row['state'] == 'running' and row['lease_owner'] == 'new'
        assert store.verify_audit()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_worker_shutdown_cancellation_preserves_running_job(store):
    import asyncio
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import JobWorker
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(893), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(uuid4())
    jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation', {}, c.AT)
    started, stopped = asyncio.Event(), asyncio.Event()
    async def handler(_job):
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    worker = JobWorker(jobs, {'consolidation': handler}, owner='worker', clock=lambda: c.AT)
    task = asyncio.create_task(worker.run_once(c.TENANT))
    try:
        await asyncio.wait_for(started.wait(), 3)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert stopped.is_set()
        assert jobs.get(c.TENANT, job_id)['state'] == 'running'
        assert store.verify_audit()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


def test_job_takeover_serializes_against_attempted_effect(store):
    from dataclasses import replace
    import json
    from threading import Barrier
    from uuid import UUID, uuid5
    from hivemind_authority.jobs import JobRepository
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(880), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(uuid4())
    jobs.enqueue(c.TENANT, job_id, 'team', 'compaction', {}, c.AT)
    jobs.claim(c.TENANT, 'old', c.AT, lease_seconds=10)
    committed_id = str(uuid4())
    attempted = c.event(881, action='mid.write', outcome='attempted',
                        detail=json.dumps({'settles_event_id': committed_id}, separators=(',', ':')))
    attempted = replace(attempted, event_id=str(uuid5(UUID(committed_id), 'attempted')))
    start = Barrier(2)
    def append():
        start.wait(timeout=5)
        try:
            store.append_audit(attempted, fence=(job_id, 1))
            return True
        except StoreError as error:
            assert str(error) == 'lease_lost'
            return False
    def takeover():
        start.wait(timeout=5)
        return jobs.claim(c.TENANT, 'new', '2026-11-02T20:00:11.000000Z', lease_seconds=10)
    with ThreadPoolExecutor(2) as pool:
        old, new = pool.submit(append), pool.submit(takeover)
        appended, claimed = old.result(timeout=10), new.result(timeout=10)
    if appended:
        assert claimed is None
        assert jobs.get(c.TENANT, job_id)['lease_term'] == 1
    else:
        assert claimed['lease_term'] == 2 and claimed['recovery_required'] is False
    row = store.read(None, lambda q: q.audit_event(attempted.event_id))
    assert (row is not None) is appended
    assert store.verify_audit()


async def test_async_facade_keeps_event_loop_responsive(store):
    import asyncio
    started, release = Event(), Event()
    def command(tx):
        started.set()
        assert release.wait(5)
        tx.put('groups', contract.group())
    task = asyncio.create_task(store.atransact(contract.TENANT, 1, contract.event(2), command))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert (await store.aread(contract.TENANT, lambda q: q.scan('groups'))) == (contract.group(),)
    assert store.store_version == 2


def test_polymorphic_grant_target_cannot_be_deleted(store):
    def seed(tx):
        tx.put('groups',contract.group())
        tx.put('grants',dict(grant_id=str(uuid4()),tenant_id=contract.TENANT,subject_kind='user',subject_id=contract.USER,
            scope_kind='group',scope_id=contract.group()['group_id'],level='read',created_by=None,revoked_at=None))
    store.transact(contract.TENANT,1,contract.event(2),seed)
    with pytest.raises(StoreError,match='^constraint$'):
        store.transact(contract.TENANT,2,contract.event(3),lambda tx: tx.delete('groups',(contract.group()['group_id'],)))
    assert store.store_version == 2
    assert store.verify_audit()


def test_put_requires_mapping_but_preserves_immutable_mapping_inputs(store):
    from types import MappingProxyType
    for invalid in (None, [], 'row', 1):
        with pytest.raises(StoreError,match='^input$'):
            store.transact(contract.TENANT,1,contract.event(2),lambda tx: tx.put('groups',invalid))
    store.transact(contract.TENANT,1,contract.event(2),lambda tx: tx.put('groups',MappingProxyType(contract.group())))
    assert store.store_version == 2


def exercise_wave1_records(s, factory):
    """One contract body reused by both SQL backends and the disk-free fake."""
    from dataclasses import replace
    from uuid import UUID
    c = contract
    def write(scope, action, *, at=c.AT):
        return s.transact(scope,s.store_version,replace(c.event(1000+s.store_version),at_utc=at),action)
    system,connection,challenge,session = [str(UUID(int=i)) for i in range(200,204)]
    operator = dict(agent_id=system,origin='import_1_6',created_by=None,revoked_at=None)
    with pytest.raises(StoreError,match='^constraint$'):
        write(None,lambda tx: tx.put('agent_operator_grants',operator | {'agent_id':c.AGENT}))
    def imported(tx):
        tx.scoped(c.TENANT).put('agents',dict(agent_id=system,tenant_id=c.TENANT,name='imported',kind='system',status='active',owner_user_id=None, revision=1))
        tx.put('agent_operator_grants',operator)
    write(None,imported)
    assert s.read(None,lambda q:q.get('agent_operator_grants',(system,))) == operator
    with pytest.raises(StoreError,match='^scope$'):
        s.read(c.TENANT,lambda q:q.scan('agent_operator_grants'))
    with pytest.raises(StoreError,match='^constraint$'):
        write(c.TENANT,lambda tx:tx.put('agents',dict(agent_id=system,tenant_id=c.TENANT,name='imported',kind='owned',status='active',owner_user_id=c.USER, revision=2)))
    record = dict(challenge_id=challenge,connection_id=connection,state_hash='state-digest',nonce_hash='n'*64,
        browser_hash='b'*64,code_verifier_hash='S256-challenge',sealed_ref='secrets/challenge',sealed_sha256='a'*64,
        issuer='https://issuer.example',redirect_uri='https://core.example/callback',created_at=c.AT,
        expires_at='2026-11-02T21:00:00.000000Z',consumed_at=None,revoked_at=None,resulting_session_id=None)
    def begin(tx):
        tx.put('oidc_connections',dict(connection_id=connection,issuer=record['issuer'],client_id='test',secret_ref='vault/idp',allowed_email_domains='["example.org"]',status='active'))
        tx.put('oidc_challenges',record)
    write(None,begin)
    assert s.read(None,lambda q:q.resolve('oidc_challenge','state-digest')) == record
    with pytest.raises(StoreError,match='^scope$'):
        s.read(c.TENANT,lambda q:q.resolve('oidc_challenge','state-digest'))
    browser = dict(session_id=session,tenant_id=None,user_id=c.USER,cookie_hash='challenge-cookie',csrf_hash='csrf',
        auth_profile='local', connection_id=None,subject=None,authentication_at=c.AT,issued_at=c.AT,expires_at=record['expires_at'],
        original_not_after=record['expires_at'],updated_at=c.AT,revoked_at=None,parent_session_id=None)
    consumed = record | dict(consumed_at='2026-11-02T20:00:01.000000Z',resulting_session_id=session)
    with pytest.raises(StoreError,match='^constraint$'):
        write(None,lambda tx:tx.put('oidc_challenges',consumed))
    prior = browser | dict(session_id=str(UUID(int=209)),cookie_hash='prior-cookie')
    write(None,lambda tx:tx.put('browser_sessions',prior))
    with pytest.raises(StoreError,match='^constraint$'):
        write(None,lambda tx:tx.put('oidc_challenges',consumed | {'resulting_session_id':prior['session_id']}))
    def consume(tx):
        tx.put('browser_sessions',browser)
        tx.put('oidc_challenges',consumed)
    write(None,consume,at=consumed["consumed_at"])
    with pytest.raises(StoreError,match='^constraint$'):
        write(None,lambda tx:tx.put('oidc_challenges',consumed | {'sealed_ref':'changed'}))
    extra = browser | dict(session_id=str(UUID(int=204)),cookie_hash='duplicate-cookie')
    def duplicate(tx):
        tx.put('browser_sessions',extra)
        tx.put('oidc_challenges',consumed | {'resulting_session_id':extra['session_id']})
    with pytest.raises(StoreError,match='^constraint$'):
        write(None,duplicate)
    assert s.read(None,lambda q:q.get('browser_sessions',(extra['session_id'],))) is None
    expired = record | dict(challenge_id=str(UUID(int=205)),state_hash='expired-state')
    write(None,lambda tx:tx.put('oidc_challenges',expired))
    def expired_callback(tx):
        tx.put('browser_sessions',extra)
        tx.put('oidc_challenges',expired | dict(consumed_at=record['expires_at'],resulting_session_id=extra['session_id']))
    with pytest.raises(StoreError,match='^constraint$'):
        write(None,expired_callback)
    later = '2026-11-02T22:00:00.000000Z'
    with pytest.raises(StoreError,match='^constraint$'):
        write(None,lambda tx:tx.delete('oidc_challenges',(expired['challenge_id'],)),at=later)
    def backdated(tx):
        tx.put('browser_sessions',extra)
        tx.put('oidc_challenges',expired | dict(consumed_at=consumed['consumed_at'],resulting_session_id=extra['session_id']))
    with pytest.raises(StoreError,match='^constraint$'):
        write(None,backdated,at=later)
    write(None,lambda tx:tx.put('oidc_challenges',expired | {'revoked_at':later}),at=later)
    def recreate(tx):
        tx.delete('oidc_challenges',(expired['challenge_id'],))
        tx.put('oidc_challenges',expired | {'challenge_id':recreated_id})
    for recreated_id in (expired['challenge_id'],str(UUID(int=206))):
        with pytest.raises(StoreError,match='^constraint$'):
            write(None,recreate,at=later)
    write(None,lambda tx:tx.delete('oidc_challenges',(expired['challenge_id'],)),at=later)
    # #3721: the 1.7 consent table is closed at schema 9; the space override replaces it.
    consent = dict(tenant_id=c.TENANT,space_id='consent-space',space_incarnation=c.AT,user_id=c.USER,
        authorization_id=str(UUID(int=210)),threshold=None,granted_at=c.AT,revoked_at=None)
    space = dict(space_id=consent['space_id'],tenant_id=c.TENANT,owner_user_id=None,kind='common',created_at=c.AT,status_changed_at=c.AT,retired_at=None, status='active')
    write(c.TENANT,lambda tx:tx.put('spaces',space))
    with pytest.raises(StoreError,match='^constraint$'):
        write(c.TENANT,lambda tx:tx.put('consolidation_consents',consent))
    with pytest.raises(StoreError,match='^input$'):
        write(c.TENANT,lambda tx:tx.put('spaces',space,expected_authorization_id=consent['authorization_id']))
    def override_write(action, change, *, actor='user', at=c.AT, target=consent['space_id']):
        audit = replace(c.event(1000+s.store_version),at_utc=at,action=action,target_kind='space',target_id=target,
                        actor_kind=actor,actor_id=c.USER if actor == 'user' else c.DEPLOYMENT,
                        credential_kind='session' if actor == 'user' else 'system',
                        credential_id=str(UUID(int=219)) if actor == 'user' else c.DEPLOYMENT)
        return s.transact(c.TENANT,s.store_version,audit,change)
    override = dict(tenant_id=c.TENANT,space_id=consent['space_id'],space_incarnation=c.AT,threshold=5,updated_at=c.AT)
    put = lambda row: lambda tx: tx.put('space_auto_consolidation',row)
    # Only a manager's configuration or an operator's stop (0 only) writes it, as a user, at the command's time.
    for action, row, actor in (('setup',override,'user'),('automatic_policy_configure',override,'system'),
                               ('automatic_policy_stop',override,'user'),
                               ('automatic_policy_configure',override | {'updated_at':later},'user'),
                               ('automatic_policy_configure',override | {'space_incarnation':later},'user')):
        with pytest.raises(StoreError,match='^constraint$'):
            override_write(action,put(row),actor=actor)
    for row in (override | {'threshold':-1},override | {'threshold':2**53},override | {'threshold':True}):
        with pytest.raises(StoreError):
            override_write('automatic_policy_configure',put(row))
    with pytest.raises(StoreError,match='^constraint$'):
        override_write('automatic_policy_configure',put(override | {'space_id':'missing-space'}),target='missing-space')
    override_write('automatic_policy_configure',put(override))
    override_write('automatic_policy_stop',put(override | {'threshold':0}))
    assert s.read(c.TENANT,lambda q:q.get('space_auto_consolidation',(c.TENANT,consent['space_id'])))['threshold'] == 0
    # `default` deletes it, and only a manager's configuration does.
    remove = lambda tx: tx.delete('space_auto_consolidation',(c.TENANT,consent['space_id']))
    for action in ('automatic_policy_stop','space_retire'):
        with pytest.raises(StoreError,match='^constraint$'):
            override_write(action,remove)
    override_write('automatic_policy_configure',remove)
    assert s.read(c.TENANT,lambda q:q.scan('space_auto_consolidation')) == ()
    # A retired space takes no override; a stale row stays inert for its later incarnation.
    override_write('automatic_policy_configure',put(override))
    write(c.TENANT,lambda tx:tx.put('spaces',space | {'status':'retired','retired_at':later,'status_changed_at':later}),at=later)
    with pytest.raises(StoreError,match='^constraint$'):
        override_write('automatic_policy_configure',put(override | {'updated_at':later}),at=later)
    assert s.read(c.TENANT,lambda q:q.scan('space_auto_consolidation'))[0]['space_incarnation'] == c.AT
    assert s.verify_audit()
    from hivemind_authority.loader import SnapshotLoader
    restored = factory(c.DEPLOYMENT)
    restored.restore(s.snapshot())
    assert restored.verify_audit() == s.verify_audit()
    assert SnapshotLoader(restored).load().tables == SnapshotLoader(s).load().tables


def test_wave1_durable_records(store, authority_factory):
    exercise_wave1_records(store,authority_factory)


def test_postgres_read_connections_reset_between_transactions(store):
    if store.dialect != 'postgres':
        pytest.skip('Postgres read connection pool')
    def check_and_mark_reader(q):
        db = store._db
        assert q.store_version == store.store_version
        assert db.execute("SHOW transaction_read_only").fetchone()[0] == 'on'
        assert db.execute("SHOW application_name").fetchone()[0] != 'authority-test-reader'
        db.execute("SET application_name TO 'authority-test-reader'")
        return db.execute('SELECT pg_backend_pid()').fetchone()[0]

    pids = [store.read(None, check_and_mark_reader) for _ in range(12)]
    assert len(set(pids)) < len(pids)


def test_postgres_reader_recovers_after_refused_connections(store, monkeypatch):
    if store.dialect != 'postgres':
        pytest.skip('Postgres read connection pool')

    def reader(q):
        return q.store_version, store._db.execute('SELECT pg_backend_pid()').fetchone()[0]

    version, backend = store.read(None, reader)
    pool = store._read_pool
    connection_class = pool.connection_class
    gave_up = Event()

    class RefusedConnection(connection_class):
        @classmethod
        async def connect(cls, *args, **kwargs):
            raise store._driver.OperationalError('connection refused during restart')

    async def reconnect_failed():
        gave_up.set()

    with monkeypatch.context() as outage:
        # Kill only this reader, then refuse its replacements without stopping the shared test DB.
        outage.setattr(pool, 'connection_class', RefusedConnection)
        outage.setattr(pool, 'reconnect_failed', reconnect_failed)
        with store._raw() as db:
            assert db.execute('SELECT pg_terminate_backend(?, 2000)', (backend,)).fetchone()[0]
        with ThreadPoolExecutor(max_workers=1) as executor:
            read = executor.submit(store.read, None, reader)
            assert gave_up.wait(4), 'failed reconnect still occupies the reader pool'
            with pytest.raises(StoreError, match='^conflict$'):
                read.result(timeout=6)

    recovered_version, recovered_backend = store.read(None, reader)
    assert recovered_version == version
    assert recovered_backend != backend


def test_postgres_close_drains_active_transaction_and_refuses_new_calls(store):
    if store.dialect != 'postgres':
        pytest.skip('Postgres owns a driver loop; SQLite connections are operation-scoped')
    started, release = Event(), Event()
    def command(tx):
        started.set()
        assert release.wait(5)
        tx.put('groups',contract.group())
    with ThreadPoolExecutor(max_workers=2) as pool:
        work = pool.submit(store.transact,contract.TENANT,1,contract.event(2),command)
        assert started.wait(5)
        closing = pool.submit(store.close)
        try:
            with store._lifecycle:
                assert store._lifecycle.wait_for(lambda:store._closing,timeout=2)
            assert not closing.done()
            with pytest.raises(StoreError,match='^conflict$'):
                store.read(None,lambda q:q.store_version)
        finally:
            release.set()
        work.result(timeout=5)
        closing.result(timeout=5)
    assert not store._thread.is_alive()
    with pytest.raises(StoreError,match='^conflict$'):
        store.read(None,lambda q:q.store_version)


def test_postgres_unknown_commit_requires_reread_before_retry(store, monkeypatch):
    if store.dialect != 'postgres':
        pytest.skip('Postgres transport failure boundary')
    from hivemind_authority.postgres import _Connection
    original, raised = _Connection.execute, []
    def lost_reply(connection, sql, params=()):
        result = original(connection,sql,params)
        if sql == 'COMMIT' and not raised:
            raised.append(True)
            raise store._driver.OperationalError('lost commit reply')
        return result
    monkeypatch.setattr(_Connection,'execute',lost_reply)
    with pytest.raises(StoreError,match='^conflict$'):
        store.transact(contract.TENANT,1,contract.event(2),lambda tx:tx.put('groups',contract.group()))
    assert store.store_version == 2  # It committed: refusal must never imply safe blind replay.
    assert store.read(contract.TENANT,lambda q:q.scan('groups')) == (contract.group(),)
    assert store.verify_audit()


def test_worker_deployment_lease_race_has_exactly_one_winner(store):
    from threading import Barrier
    from hivemind_authority.jobs import JobRepository
    start = Barrier(2)
    def acquire(owner):
        start.wait(timeout=5)
        try:
            return JobRepository(store).acquire_worker(owner, contract.AT, lease_seconds=60, quarantine_seconds=40)
        except StoreError as error:
            assert str(error) == 'worker_already_active'
            return None
    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(acquire, ('worker-a', 'worker-b')))
    assert sum(result is not None for result in results) == 1
    assert store.verify_audit()


def test_worker_deployment_lease_races_between_processes(store):
    import json
    from queue import Queue
    import subprocess
    import sys
    from threading import Thread
    from hivemind_authority.jobs import JobRepository

    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(1860), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    for name in ('first', 'second'):
        jobs.enqueue(c.TENANT, name, 'team', 'consolidation', {}, c.AT)
    child = r'''import json, os, sys
from hivemind_authority.jobs import JobRepository
from hivemind_authority.protocol import StoreError
if sys.argv[1] == 'sqlite':
    from hivemind_authority.sqlite import SQLiteAuthority
    store = SQLiteAuthority(sys.argv[2], sys.argv[3])
else:
    from hivemind_authority.postgres import PostgresAuthority
    store = PostgresAuthority(os.environ['AUTHORITY_POSTGRES_DSN'], sys.argv[3], schema=sys.argv[2])
jobs = JobRepository(store)
print('ready', flush=True)
sys.stdin.readline()
try:
    lease = jobs.acquire_worker(sys.argv[4], sys.argv[6], lease_seconds=60, quarantine_seconds=40)
    row = jobs.claim(sys.argv[5], sys.argv[4], sys.argv[6], lease_seconds=60, worker_term=lease['term'])
    print(json.dumps({'owner': sys.argv[4], 'job': None if row is None else row['job_id'], 'term': lease['term'],
                      'attempts': None if row is None else row['attempts']}), flush=True)
except StoreError as error:
    print(json.dumps({'owner': sys.argv[4], 'error': str(error)}), flush=True)
finally:
    store.close()
'''
    location = str(store.path) if store.dialect == 'sqlite' else store.schema
    def race(now):
        workers = [subprocess.Popen([sys.executable, '-c', child, store.dialect, location, c.DEPLOYMENT,
                                     owner, c.TENANT, now], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                   for owner in ('worker-a', 'worker-b')]
        try:
            ready = Queue()
            for worker in workers:
                Thread(target=lambda process=worker: ready.put(process.stdout.readline().strip()),
                       daemon=True).start()
            assert [ready.get(timeout=20) for _ in workers] == ['ready', 'ready']
            for worker in workers:
                worker.stdin.write('\n')
                worker.stdin.flush()
            results = []
            for worker in workers:
                stdout, _ = worker.communicate(timeout=20)
                assert worker.returncode == 0, 'worker subprocess failed'
                results.append(json.loads(stdout))
        finally:
            for worker in workers:
                if worker.poll() is None:
                    worker.kill()
                    worker.communicate(timeout=5)
        assert sum('job' in result for result in results) == 1
        assert [result['error'] for result in results if 'error' in result] == ['worker_already_active']
        return next(result for result in results if 'job' in result)

    first = race(c.AT)
    from datetime import datetime, timedelta
    later = (datetime.fromisoformat(c.AT) + timedelta(seconds=120)).isoformat(timespec='microseconds').replace('+00:00', 'Z')
    reclaimed = race(later)  # Beyond both the expired lease and the takeover quarantine.
    assert (first['term'], first['attempts']) == (1, 1)
    assert (reclaimed['job'], reclaimed['term'], reclaimed['attempts']) == (None, 2, None)
    assert jobs.status(c.TENANT, first['job'])['error_code'] == 'lease_expired'
    assert jobs.status(c.TENANT, first['job'])['attempts'] == 1
    assert jobs.status(c.TENANT, 'second')['state'] == 'queued'
    assert store.verify_audit()


async def test_worker_supervisor_stops_process_when_global_lease_is_lost(store):
    import asyncio
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import WorkerSupervisor
    class LeaseLostExit(Exception):
        pass
    entered, stopped = asyncio.Event(), asyncio.Event()
    async def serve():
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()
    async def reconcile():
        pass
    clock = [contract.AT]
    worker = WorkerSupervisor(JobRepository(store), owner='old', clock=lambda: clock[0],
                              lease_seconds=3, quarantine_seconds=40,
                              fail_stop=lambda: (_ for _ in ()).throw(LeaseLostExit()))
    task = asyncio.create_task(worker.run(serve, reconcile))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        clock[0] = '2026-11-02T20:00:04.000000Z'
        JobRepository(store).acquire_worker('new', clock[0], lease_seconds=3, quarantine_seconds=40)
        with pytest.raises(LeaseLostExit):
            await asyncio.wait_for(task, 4)
        assert stopped.is_set()
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def test_worker_supervisor_refuses_second_process_before_running_handler(store):
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import WorkerSupervisor
    jobs = JobRepository(store)
    jobs.acquire_worker('first', contract.AT, lease_seconds=60, quarantine_seconds=40)
    called = []
    async def serve():
        called.append('serve')
    async def reconcile():
        called.append('reconcile')
    worker = WorkerSupervisor(jobs, owner='second', clock=lambda: contract.AT,
                              lease_seconds=60, quarantine_seconds=40)
    with pytest.raises(StoreError, match='^worker_already_active$'):
        await worker.run(serve, reconcile)
    assert called == []


async def test_worker_supervisor_waits_for_quarantine_before_reconciling(store):
    import asyncio
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import WorkerSupervisor
    jobs = JobRepository(store)
    jobs.acquire_worker('old', contract.AT, lease_seconds=3, quarantine_seconds=40)
    clock = ['2026-11-02T20:00:04.000000Z']
    seen = []
    async def reconcile():
        seen.append('reconcile')
    async def serve():
        seen.append('serve')
    worker = WorkerSupervisor(jobs, owner='new', clock=lambda: clock[0],
                              lease_seconds=60, quarantine_seconds=40)
    task = asyncio.create_task(worker.run(serve, reconcile))
    try:
        async def wait_for_claim():
            while True:
                row = await asyncio.to_thread(store.read, None, lambda q: q.get('worker_lease', (1,)))
                if row['worker_id'] == 'new':
                    return row
                await asyncio.sleep(0.01)
        row = await asyncio.wait_for(wait_for_claim(), 3)
        assert row['not_before'] == '2026-11-02T20:00:43.000000Z'
        assert not seen
        clock[0] = row['not_before']
        await asyncio.wait_for(task, 3)
        assert seen == ['reconcile', 'serve']
    finally:
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize('evidence', [True, False, 'mismatch', 'unavailable'])
@pytest.mark.parametrize('target', ['team/bank/note.md', '_backups/team/2026-11-03T12-00-00/bank/note.md'])
@pytest.mark.parametrize('operation', ['put', 'delete'])
@pytest.mark.parametrize('uncertain', [False, True])
async def test_worker_takeover_reconciles_persisted_attempt_without_replay(store, evidence, target, operation, uncertain):
    # Search: extend this existing takeover witness; it previously covered PUT
    # only and could not catch a false refusal of an already applied DELETE.
    import json
    from dataclasses import replace
    from hashlib import sha256
    from uuid import UUID, uuid5
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.job_recovery import recover_worker_effects
    from live_mem.core.job_fence import CURRENT_WORKER_FENCE
    from live_mem.worker import JobWorker
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(970), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'job-a', 'team', 'consolidation', {}, c.AT)
    jobs.acquire_worker('old', c.AT, lease_seconds=10, quarantine_seconds=40)
    jobs.claim(c.TENANT, 'old', c.AT, lease_seconds=10)
    parent = str(UUID(int=971))
    detail = dict(settles_event_id=parent, content_sha256=sha256(b'body').hexdigest(),
                  content_bytes=4, effect=operation, job_id='job-a', job_term=1,
                  worker_id='old', worker_term=1)
    attempt = replace(c.event(972, action='mid.write', outcome='attempted', detail=json.dumps(detail)),
                      event_id=str(uuid5(UUID(parent), 'attempted')), target_id=target,
                      detail=json.dumps(detail | {'space_id': 'team', 'object_key': target},
                                        sort_keys=True, separators=(',', ':')))
    store.append_audit(attempt, fence=('job-a', 1, 'old', 1))
    if uncertain:
        store.append_audit(replace(attempt, event_id=str(uuid5(UUID(parent), 'uncertain')), outcome='uncertain'),
                           fence=('job-a', 1, 'old', 1))
    jobs.acquire_worker('new', '2026-11-02T20:00:11.000000Z', lease_seconds=100, quarantine_seconds=40)
    clock = lambda: '2026-11-02T20:00:51.000000Z'
    handled = []
    async def handler(job):
        handled.append((job['job_id'], job['lease_term']))
    async def dispatch():
        token = CURRENT_WORKER_FENCE.set((jobs, 'new', 2, clock, pytest.fail))
        try:
            worker = JobWorker(jobs, {'consolidation': handler}, owner='new', clock=clock, lease_seconds=30)
            return await worker.run_once(c.TENANT)
        finally:
            CURRENT_WORKER_FENCE.reset(token)
    class Objects:
        async def read_exact_bytes(self, key, *, max_bytes):
            assert key == target
            if evidence == 'unavailable':
                raise RuntimeError('storage unavailable')
            if evidence == 'mismatch':
                return b'other'
            return b'body' if evidence else None
    if operation == 'delete':
        await recover_worker_effects(jobs, Objects(), owner='new', term=2, clock=clock)
        assert store.read(None, lambda q: q.audit_event(parent)) is None
        assert store.read(None, lambda q: q.audit_event(str(uuid5(UUID(parent), 'takeover')))) is None
        assert store.read(None, lambda q: q.audit_count(None, 'team', '1970-01-01T00:00:00.000000Z',
            outcomes=('attempted', 'uncertain'), unsettled_only=True)[0]) == 1
        assert await dispatch() == 'idle' and handled == []
        assert jobs.get(c.TENANT, 'job-a')['state'] == 'running'
        assert store.verify_audit()
        return
    if evidence == 'unavailable':
        with pytest.raises(RuntimeError, match='storage unavailable'):
            await recover_worker_effects(jobs, Objects(), owner='new', term=2, clock=clock)
        assert store.read(None, lambda q: q.audit_event(str(uuid5(UUID(parent), 'takeover')))) is None
        assert store.read(None, lambda q: q.audit_count(None, 'team', '1970-01-01T00:00:00.000000Z',
            outcomes=('attempted', 'uncertain'), unsettled_only=True)[0]) == 1
        return
    await recover_worker_effects(jobs, Objects(), owner='new', term=2, clock=clock)
    await recover_worker_effects(jobs, Objects(), owner='new', term=2, clock=clock)
    matched = evidence is True
    result_id = parent if matched else str(uuid5(UUID(parent), 'takeover'))
    result = store.read(None, lambda q: q.audit_event(result_id))
    assert result['outcome'] == ('committed' if matched else 'refused')
    if not matched:
        assert json.loads(result['detail'])['reason'] == 'takeover'
    assert store.read(None, lambda q: q.audit_count(None, 'team', '1970-01-01T00:00:00.000000Z',
        outcomes=('attempted', 'uncertain'), unsettled_only=True)[0]) == 0
    from hivemind_authority.export import unsettled_scopes
    assert store.read(None, lambda q: unsettled_scopes(q.store, {'team'})) == 0
    assert await dispatch() == 'idle'
    assert handled == []
    assert jobs.status(c.TENANT, 'job-a')['state'] == 'dead_letter'
    assert jobs.status(c.TENANT, 'job-a')['error_code'] == 'lease_expired'
    assert jobs.get(c.TENANT, 'job-a')['lease_term'] == 1
    assert store.verify_audit()


@pytest.mark.parametrize('takeover', ['before_claim', 'after_claim'])
async def test_worker_does_not_start_handler_after_global_lease_takeover(store, takeover):
    # Search: extend the existing after-claim witness to the race between the
    # global lease check and the claim transaction itself.
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.job_fence import CURRENT_WORKER_FENCE
    from live_mem.worker import JobWorker
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(975), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'job-fenced', 'team', 'consolidation', {}, c.AT)
    jobs.acquire_worker('old', c.AT, lease_seconds=3, quarantine_seconds=40)
    clock = [c.AT]
    original = jobs.claim
    def claim_then_takeover(*args, **kwargs):
        if takeover == 'after_claim':
            row = original(*args, **kwargs)
        clock[0] = '2026-11-02T20:00:04.000000Z'
        jobs.acquire_worker('new', clock[0], lease_seconds=60, quarantine_seconds=40)
        return original(*args, **kwargs) if takeover == 'before_claim' else row
    jobs.claim = claim_then_takeover
    called = []
    async def handler(_job):
        called.append(True)
    def fail_stop():
        raise RuntimeError('worker stopped')
    token = CURRENT_WORKER_FENCE.set((jobs, 'old', 1, lambda: clock[0], fail_stop))
    try:
        worker = JobWorker(jobs, {'consolidation': handler}, owner='old', clock=lambda: clock[0], lease_seconds=30)
        with pytest.raises(RuntimeError, match='worker stopped'):
            await worker.run_once(c.TENANT)
    finally:
        CURRENT_WORKER_FENCE.reset(token)
    assert called == []
    assert jobs.get(c.TENANT, 'job-fenced')['state'] == ('queued' if takeover == 'before_claim' else 'running')


def test_worker_running_index_removed_refuses_postgres_reopen(store):
    if store.dialect != 'postgres':
        pytest.skip('PostgreSQL schema signature witness')
    from hivemind_authority.postgres import PostgresAuthority
    with store._session(True):
        store._db.execute('DROP INDEX jobs_one_running_per_space')
    with pytest.raises(StoreError, match='^schema_mismatch$'):
        PostgresAuthority(store._dsn, store._deployment_id, schema=store.schema, pg_dump=store.pg_dump)


def test_durable_enqueue_coalesces_matching_jobs_atomically(store):
    from threading import Barrier
    from hivemind_authority.jobs import JobRepository
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(976), lambda tx: tx.put('spaces', space))
    start = Barrier(2)
    def enqueue(job_id):
        start.wait(timeout=5)
        return JobRepository(store).enqueue(c.TENANT, job_id, 'team', 'consolidation',
                                            {'selected': 'agent'}, c.AT, coalesce=True)
    with ThreadPoolExecutor(2) as pool:
        rows = list(pool.map(enqueue, ('job-a', 'job-b')))
    assert rows[0]['job_id'] == rows[1]['job_id']
    assert len(store.read(c.TENANT, lambda q: q.jobs_for_space('team'))) == 1
    assert store.store_version == 2 and store.verify_audit()


async def test_worker_does_not_leapfrog_unsupported_job_in_same_space(store):
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import JobWorker
    c = contract
    def seed(tx):
        for name in ('team', 'other'):
            tx.put('spaces', dict(space_id=name, tenant_id=c.TENANT, owner_user_id=None, kind='common',
                created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active'))
    store.transact(c.TENANT, 1, c.event(977), seed)
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'graph-first', 'team', 'graph_ingest', {}, c.AT)
    jobs.enqueue(c.TENANT, 'team-second', 'team', 'consolidation', {}, c.AT)
    jobs.enqueue(c.TENANT, 'other-first', 'other', 'consolidation', {}, c.AT)
    seen = []
    async def handler(row):
        seen.append(row['job_id'])
    worker = JobWorker(jobs, {'consolidation': handler}, owner='worker', clock=lambda: c.AT)
    assert await worker.run_once(c.TENANT) == 'succeeded'
    assert seen == ['other-first']
    assert await worker.run_once(c.TENANT) == 'idle'
    assert jobs.get(c.TENANT, 'graph-first')['state'] == 'queued'
    assert jobs.get(c.TENANT, 'team-second')['state'] == 'queued'


async def test_worker_bootstrap_verifies_once_and_refuses_a_broken_chain(authority_factory, tmp_path, monkeypatch):
    from unittest.mock import AsyncMock
    from hivemind_authority import audit, schema
    from hivemind_authority.install import bootstrap
    from live_mem import config, worker
    from live_mem.core import auth_runtime, local_mode, reservation_guard, storage

    c = contract
    store = authority_factory(c.DEPLOYMENT)
    bootstrap(store, deployment_id=c.DEPLOYMENT, tenant_id=c.TENANT, user_id=c.USER,
              owner_email='owner@example.org', now=c.AT, audit=c.event(action='install'))
    settings = config.Settings.model_construct(
        hivemind_auth='on', storage_backend='sqlite', authority_backend=store.dialect,
        authority_store_path=str(getattr(store, 'path', tmp_path / 'authority.sqlite')),
        authority_image_digest='sha256:' + 'a' * 64, authority_audit_prefix='_system/audit/')
    if store.dialect == 'postgres':
        dsn = tmp_path / 'dsn'
        dsn.touch(mode=0o600)
        dsn.write_text(store._dsn)
        settings.authority_postgres_dsn_file = str(dsn)
        settings.authority_postgres_schema = store.schema
    monkeypatch.setattr(config, 'get_settings', lambda: settings)
    monkeypatch.setattr(storage, 'get_storage', AsyncMock)
    monkeypatch.setattr(local_mode, '_state', None)
    passes, rows = [], audit.audit_rows_after

    def counted(db, after):
        passes.append(after)
        return rows(db, after)
    monkeypatch.setattr(audit, 'audit_rows_after', counted)

    # Cold open verifies the install. A restart verifies just the suffix after that checkpoint.
    for start in (0, 1):
        passes.clear()
        await worker.start_worker_runtime()
        try:
            assert passes == [start]
        finally:
            await auth_runtime.close_auth_runtime()
            reservation_guard.clear_reservation_checker()
            reservation_guard.clear_direct_local_checker()

    with monkeypatch.context() as wrong:
        wrong.setattr(schema, 'AUTHORITY_SCHEMA_VERSION', AUTHORITY_SCHEMA_VERSION - 1)
        with pytest.raises(schema.SchemaError, match='^authority_schema_newer$'):
            await worker.start_worker_runtime()
    with monkeypatch.context() as wrong:
        wrong.setattr(settings, 'hivemind_auth', 'off')
        with pytest.raises(local_mode.LocalModeStartupError, match='^auth_mode_mismatch$'):
            await worker.start_worker_runtime()
    from hivemind_authority.startup import StartupError
    with monkeypatch.context() as wrong:
        wrong.setattr(settings, 'authority_audit_prefix', '_system/audit-namespaces/recovery-1/')
        with pytest.raises(StartupError, match='^startup_audit_prefix$'):
            await worker.start_worker_runtime()

    # Damage a non-tail event after the checkpoint. Neither Core nor the worker may append.
    with store._session(True) as db:
        db.execute("UPDATE audit_events SET detail='{}' WHERE seq=2")
    with pytest.raises(schema.SchemaError, match='^authority_schema_unavailable$'):
        schema.open_configured(settings)
    with pytest.raises(schema.SchemaError, match='^authority_schema_unavailable$'):
        await worker.start_worker_runtime()
    with store._session() as db:
        assert db.execute('SELECT count(*) FROM audit_events').fetchone()[0] == 3


async def test_worker_bootstrap_avoids_api_private_stores_and_housekeeping(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace
    from live_mem import config
    from live_mem.core import auth_runtime, local_mode, locks, reservation_guard, storage
    from live_mem.worker import start_worker_runtime
    calls = []
    # Mesh now verifies authority-side provenance even when physical storage
    # has no marker; this fixture represents an empty authority inventory.
    authority = SimpleNamespace(close=lambda: calls.append('authority.close'),
                                read=lambda _scope, callback: callback(SimpleNamespace(scan=lambda _table: ())))
    schema = ModuleType('hivemind_authority.schema')
    schema.open_configured = lambda _settings: authority
    monkeypatch.setitem(sys.modules, 'hivemind_authority.schema', schema)
    settings = SimpleNamespace(hivemind_auth='on', authority_image_digest='sha256:' + 'a' * 64,
                               storage_backend='sqlite', authority_audit_prefix='_system/audit/')
    monkeypatch.setattr(config, 'get_settings', lambda: settings)
    class Objects:
        value = None
        async def get(self, _key): return self.value
    objects = Objects()
    monkeypatch.setattr(storage, 'get_storage', lambda: objects)
    monkeypatch.setattr(reservation_guard, '_checker', None)
    monkeypatch.setattr(reservation_guard, '_direct_local_checker', None)
    monkeypatch.setattr(locks, 'get_lock_manager', lambda: 'locks')
    def admit(store, mode, *, worker):
        assert worker is True
        calls.append(('mode', store, mode))
    monkeypatch.setattr(local_mode, 'admit_store_mode', admit)
    class Runtime:
        def __init__(self, _settings, _storage, _locks, _clock, *, authority):
            self.authority = authority
            self._authority_private_root = '/private'
            self._oidc_connections_file = '/private/connections.toml'
        async def start(self, *, authority_context, worker):
            assert worker is True
            assert self._authority_private_root is None and self._oidc_connections_file is None
            authority_context.jobs.start()
            calls.append('started')
        async def close(self):
            calls.append('closed')
    def context(store, object_store, *, image_digest, storage_mode, audit_prefix, jobs_factory):
        assert (store, object_store, storage_mode) == (authority, objects, 'sqlite')
        return SimpleNamespace(jobs=jobs_factory(store, object_store, audit_prefix=audit_prefix))
    monkeypatch.setattr(auth_runtime, 'AuthRuntime', Runtime)
    monkeypatch.setattr(auth_runtime, 'make_authority_context', context, raising=False)
    monkeypatch.setattr(auth_runtime, '_runtime', None)
    from live_mem import worker as worker_module
    from hivemind_authority.protocol import canonical_utc
    async def check_oauth(runtime, store, clock):
        # #2919: the started worker compares its own OAuth policy with the store.
        assert runtime is auth_runtime.get_auth_runtime() and store is authority and canonical_utc(clock())
        calls.append('oauth-checked')
    monkeypatch.setattr(worker_module, '_check_oauth_policy', check_oauth)
    runtime = await start_worker_runtime()
    assert runtime is auth_runtime.get_auth_runtime()
    assert calls == [('mode', authority, 'on'), 'started', 'oauth-checked']
    # Search: existing worker startup test lacked API-installed route guards.
    await reservation_guard.assert_space_not_reserved('team')
    await reservation_guard.assert_direct_local_allowed('team')
    objects.value = 'present but invalid'
    with pytest.raises(reservation_guard.SpaceReservedError):
        await reservation_guard.assert_space_not_reserved('team')
    with pytest.raises(reservation_guard.DirectLocalProvenanceError):
        await reservation_guard.assert_direct_local_allowed('team')
    await auth_runtime.close_auth_runtime()
    assert calls[-1] == 'closed'
    reservation_guard.clear_reservation_checker()
    reservation_guard.clear_direct_local_checker()
    async def fail_start(self, *, authority_context, worker):
        raise RuntimeError('startup failed')
    monkeypatch.setattr(Runtime, 'start', fail_start)
    with pytest.raises(RuntimeError, match='^startup failed$'):
        await start_worker_runtime()
    assert not reservation_guard.has_reservation_checker()
    assert not reservation_guard.has_direct_local_checker()
    assert auth_runtime.get_auth_runtime() is None


async def test_worker_local_mode_idles_without_opening_authority(monkeypatch):
    # The separate managed worker must not contend for a deployment lease
    # when LOCAL-2 retains its in-process consolidation queue.
    import asyncio
    from types import SimpleNamespace
    from live_mem import config, worker
    monkeypatch.setattr(config, 'get_settings', lambda: SimpleNamespace(hivemind_auth='off'))
    async def forbidden():
        pytest.fail('local mode opened worker authority')
    monkeypatch.setattr(worker, 'start_worker_runtime', forbidden)
    task = asyncio.create_task(worker.run_entrypoint())
    await asyncio.sleep(0)
    assert not task.done()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


@pytest.mark.parametrize('history', [3, 30])
def test_job_claim_does_not_materialize_the_tenant_job_table(store, monkeypatch, history):
    from dataclasses import replace
    from uuid import UUID, uuid5
    from hivemind_authority import audit
    from hivemind_authority import repository
    from hivemind_authority.jobs import JobRepository
    c = contract
    space = dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
                 created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')
    store.transact(c.TENANT, 1, c.event(978), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'bounded-claim', 'team', 'consolidation', {}, c.AT)
    original = repository._Queries.scan
    def bounded(query, table):
        if table == 'jobs':
            pytest.fail('claim materialized every tenant job')
        return original(query, table)
    monkeypatch.setattr(repository._Queries, 'scan', bounded)
    # #3441: even a cold claim must not replay settled writes under the lock.
    for i in range(history):
        done = c.event(2000 + i, action='mid.write', outcome='committed')
        store.append_audit(replace(done, outcome='attempted',
            event_id=str(uuid5(UUID(done.event_id), 'attempted')),
            detail=c.event(action='mid.write', detail='{"settles_event_id":"' + done.event_id + '"}').detail))
        store.append_audit(done)
    entries = audit._memory_audit_entries
    checks = set()
    def bounded_effects(db, *args, **kwargs):
        if kwargs.get('unsettled_only') and store._transaction_audit is not None:
            checks.add(store._transaction_audit.action)
            cursor = kwargs.get('cursor')
            assert cursor and cursor[0] >= 2 * history + 3 and not cursor[1]
        return entries(db, *args, **kwargs)
    monkeypatch.setattr(audit, '_memory_audit_entries', bounded_effects)
    assert jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=30)['job_id'] == 'bounded-claim'
    jobs.progress(c.TENANT, 'bounded-claim', 'worker', 1, c.AT, {'phase': 'planned'})
    done = c.event(2100, action='mid.write', outcome='committed')
    attempt = c.event(action='mid.write', outcome='attempted',
        event_id=str(uuid5(UUID(done.event_id), 'attempted')),
        detail='{"settles_event_id":"' + done.event_id + '"}')
    store.append_audit(attempt, fence=('bounded-claim', 1))
    store.append_audit(done, fence=('bounded-claim', 1))
    jobs.fail(c.TENANT, 'bounded-claim', 'worker', 1, c.AT, 'provider_unavailable')
    assert jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=30)['job_id'] == 'bounded-claim'
    jobs.succeed(c.TENANT, 'bounded-claim', 'worker', 2, c.AT)
    name = str(uuid4())
    jobs.enqueue(c.TENANT, name, 'team', 'consolidation', dict(
        identity={'space_id': 'team'}, selected='', requested_by='reader'), c.AT)
    worker = jobs.acquire_worker('worker', c.AT, lease_seconds=60, quarantine_seconds=40)
    assert jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=30, worker_term=worker['term'])
    params = (c.TENANT, name, 'worker', 1, c.AT)
    budget = dict(selection='a'*64, units=1, transient_retries=3)
    jobs.inference_budget(*params, 'start', budget)
    jobs.consolidation_checkpoint(*params, 'selection', dict(
        sources=[['team/live/original.md', 'b'*64]], rules_sha256='c'*64, batch_size=1, budget_plan=budget))
    jobs.heartbeat(*params, lease_seconds=30)
    jobs.record_consolidation_result(*params, {'status': 'ok', 'notes_processed': 1})
    jobs.hold(*params, {'cause': 'effect_unsettled', 'phase': 'settlement'})
    # Exercise the actual Mesh admission count, without binding this fixture.
    def admission(tx):
        assert tx.audit_count(None, 'team', '1970-01-01T00:00:00.000000Z',
            outcomes=('attempted', 'uncertain'), unsettled_only=True) == (0, 0)
        raise StoreError('conflict')
    with pytest.raises(StoreError, match='^conflict$'):
        store.transact(None, store.store_version, c.event(2101, action='mesh.prepare-source.admit'), admission)
    assert {'job.claim', 'job.progress', 'job.succeed', 'job.fail', 'job.hold', 'job.inference_budget',
            'job.continuation', 'job.consolidated', 'mid.write', 'mesh.prepare-source.admit'} <= checks
    assert 'job.heartbeat' not in checks


async def test_durable_maintenance_projection_survives_reclaim_and_keeps_outcomes(store):
    """Same authority read on both SQL backends, with no worker-local cache."""
    from datetime import timedelta
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.analytics import durable_activity, records
    from live_mem.core.analytics.generations import Generation

    c = contract
    for tenant, space in ((c.TENANT, 'team'), (c.OTHER, 'hidden')):
        store.transact(tenant, store.store_version, c.event(900 if space == 'team' else 901),
            lambda tx: tx.put('spaces', dict(space_id=space, tenant_id=tenant, owner_user_id=None,
                kind='common', created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')))
    jobs = JobRepository(store)
    start = records.parse_time(c.AT)
    now = start

    def tick(seconds=1):
        nonlocal now
        now += timedelta(seconds=seconds)
        return now.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    jobs.enqueue(c.OTHER, 'excluded', 'hidden', 'consolidation', {}, tick(), analytics_generation='1' * 32)
    jobs.enqueue(c.TENANT, 'takeover', 'team', 'compaction', {'requested_by': 'private label'}, tick(),
                 analytics_generation='1' * 32)
    cutoff_queued = now + timedelta(milliseconds=1)
    first = jobs.claim(c.TENANT, 'first', tick(), lease_seconds=10)
    cutoff_running = now + timedelta(milliseconds=1)
    row = dict(jobs.get(c.TENANT, 'takeover'))
    import json
    body = json.loads(row['payload'])
    row['payload'] = json.dumps(body | {'analytics_generation': '2' * 32})
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(c.TENANT, store.store_version, c.event(902, at_utc=tick()),
                       lambda tx: tx.put('jobs', row))
    second = jobs.claim(c.TENANT, 'second', tick(11), lease_seconds=10)
    assert second['job_id'] == first['job_id'] and second['lease_term'] > first['lease_term']
    with pytest.raises(StoreError, match='^conflict$'):
        jobs.succeed(c.TENANT, 'takeover', 'first', first['lease_term'], tick(), {})
    jobs.succeed(c.TENANT, 'takeover', 'second', second['lease_term'], tick(),
                 {'status': 'ok', 'files_over_limit': 1},
                 activity={'files_compacted': 1, 'compacted_bytes_before': 80, 'private': 'never export'})

    for job_id, result in (('failed', None), ('partial', {'status': 'partial'}),
                           ('recovery', {'status': 'partial', 'recovery_required': True})):
        jobs.enqueue(c.TENANT, job_id, 'team', 'consolidation', {'requested_by': 'automatic'}, tick(),
                     analytics_generation='1' * 32)
        for _ in range(3 if result is None else 1):
            running = jobs.claim(c.TENANT, 'worker', tick(), lease_seconds=10)
            jobs.fail(c.TENANT, job_id, 'worker', running['lease_term'], tick(),
                      'worker_failed' if result is None else 'consolidation_partial', result=result)

    jobs.enqueue(c.TENANT, 'interrupted', 'team', 'consolidation', {'requested_by': 'automatic'}, tick(),
                 analytics_generation='1' * 32)
    assert jobs.claim(c.TENANT, 'worker', tick(), lease_seconds=10)['job_id'] == 'interrupted'
    assert jobs.claim(c.TENANT, 'replacement', tick(11), lease_seconds=10) is None

    generation = Generation('team', '1' * 32, c.AT, start, None)
    async def project(cutoff, binding=generation):
        projection = await durable_activity.read(store, {'team': binding}, start=start, cutoff=cutoff)
        assert not projection.gaps
        return {row.op: row for row in projection.rows}

    queued = await project(cutoff_queued)
    assert list(queued) == ['takeover'] and queued['takeover'].state == 'queued'
    running = await project(cutoff_running)
    assert list(running) == ['takeover'] and running['takeover'].state == 'running'
    terminal = await project(now + timedelta(seconds=1))
    assert {op: (row.state, row.reason) for op, row in terminal.items()} == {
        'takeover': ('succeeded', None), 'failed': ('failed', None), 'partial': ('partial', None),
        'recovery': ('partial', 'recovery_required'),
        'interrupted': ('cancelled', None),
    }
    assert terminal['takeover'].measures['job_attempts'] == 2
    assert terminal['takeover'].measures['files_compacted'] == 1
    assert terminal['takeover'].requested_by is None and 'private' not in terminal['takeover'].measures
    assert terminal['takeover'].started == running['takeover'].started
    assert terminal['failed'].origin == 'automatic'
    assert terminal['failed'].error == 'worker_failed'
    assert terminal['interrupted'].error == 'lease_expired'
    assert await project(now + timedelta(seconds=2), Generation('team', '2' * 32, c.AT, start, None)) == {}  # same timestamps, different generation
    with pytest.raises(StoreError, match='^scope$'):
        await project(now + timedelta(seconds=2), Generation('team', '2' * 32, tick(), start, None))
    jobs.enqueue(c.TENANT, 'unbound', 'team', 'consolidation', {}, tick())
    admitted = now
    running = jobs.claim(c.TENANT, 'worker', tick(), lease_seconds=10)
    jobs.succeed(c.TENANT, 'unbound', 'worker', running['lease_term'], tick(), {})
    cutoff = now + timedelta(hours=1)
    hidden = Generation('hidden', '2' * 32, c.AT, admitted, None)
    projection = await durable_activity.read(store, {'team': generation, 'hidden': hidden}, start=start, cutoff=cutoff)
    assert {row.op for row in projection.rows} == set(terminal)
    gap, = [gap for gap in projection.gaps if gap.space == 'team']
    assert gap == ('team', 'consolidation', admitted, now + timedelta(milliseconds=1), 'maintenance_unbound')
    assert {(gap.space, gap.family, gap.start, gap.end, gap.cause) for gap in projection.gaps if gap.space == 'hidden'} == {
        ('hidden', family, start, admitted, 'collection_not_started') for family in ('consolidation', 'compaction')
    }


async def test_durable_maintenance_projection_reads_job_usage_and_its_unknown_spans(store):
    """#2170: per-attempt usage minutes beside, never inside, progress and result."""
    import json
    from datetime import timedelta
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.analytics import durable_activity, records
    from live_mem.core.analytics.generations import Generation

    c = contract
    store.transact(c.TENANT, store.store_version, c.event(910),
        lambda tx: tx.put('spaces', dict(space_id='team', tenant_id=c.TENANT, owner_user_id=None,
            kind='common', created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')))
    jobs = JobRepository(store)
    start = records.parse_time(c.AT)
    now = start

    def tick(seconds=1):
        nonlocal now
        now += timedelta(seconds=seconds)
        return now.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    def minute(at):
        return int(records.parse_time(at).timestamp() // 60)

    def usage(through, final, *rows):
        return {'through': through, 'final': final, 'minutes': [list(r) for r in rows]}

    # A job retried once: each attempt reports its own minutes, the last one final.
    jobs.enqueue(c.TENANT, 'retried', 'team', 'consolidation', {}, tick(), analytics_generation='1' * 32)
    first = jobs.claim(c.TENANT, 'w1', tick(), lease_seconds=120)
    beat = tick(60)
    jobs.heartbeat(c.TENANT, 'retried', 'w1', first['lease_term'], beat, lease_seconds=120,
                   usage=usage(beat, False, (minute(beat), 100, 10, 0, 1, 0)))
    failed = tick()
    jobs.fail(c.TENANT, 'retried', 'w1', first['lease_term'], failed, 'worker_failed',
              usage=usage(failed, True, (minute(beat), 100, 10, 0, 1, 0)))
    second = jobs.claim(c.TENANT, 'w2', tick(), lease_seconds=120)
    # Invalid telemetry never fails the lease renewal: it is dropped.
    jobs.heartbeat(c.TENANT, 'retried', 'w2', second['lease_term'], tick(), lease_seconds=120,
                   usage={'through': 'not a time', 'final': True, 'minutes': []})
    done = tick(60)
    jobs.succeed(c.TENANT, 'retried', 'w2', second['lease_term'], done, {'status': 'ok', 'notes_total': 1},
                 usage=usage(done, True, (minute(done), 7, 3, 1, 2, 1)))
    row = jobs.get(c.TENANT, 'retried')
    body = json.loads(row['payload'])
    assert set(body['usage']) == {str(first['lease_term']), str(second['lease_term'])}
    assert 'usage' not in (body.get('progress') or {}) and 'usage' not in (body.get('result') or {})
    assert JobRepository.project(row)['state'] == 'succeeded'  # an older reader's projection is unchanged
    # A crashed worker: the minutes after its last report are unknown, never zero.
    jobs.enqueue(c.TENANT, 'crashed', 'team', 'consolidation', {}, tick(), analytics_generation='1' * 32)
    third = jobs.claim(c.TENANT, 'w3', tick(), lease_seconds=60)
    beat = tick(30)
    jobs.heartbeat(c.TENANT, 'crashed', 'w3', third['lease_term'], beat, lease_seconds=60,
                   usage=usage(beat, False, (minute(beat), 50, 5, 0, 0, 0)))
    crashed_through = records.parse_time(beat)
    assert jobs.claim(c.TENANT, 'w5', tick(200), lease_seconds=60) is None  # dead-lettered by the takeover
    crashed_end = records.parse_time(JobRepository.project(jobs.get(c.TENANT, 'crashed'))['finished_at'])
    # An attempt that never reported (an older worker, then an upgraded one): the whole job is unknown.
    jobs.enqueue(c.TENANT, 'mixed', 'team', 'consolidation', {}, tick(), analytics_generation='1' * 32)
    attempt = jobs.claim(c.TENANT, 'w7', tick(), lease_seconds=120)
    mixed_started = now
    jobs.fail(c.TENANT, 'mixed', 'w7', attempt['lease_term'], tick(), 'worker_failed')
    attempt = jobs.claim(c.TENANT, 'w8', tick(), lease_seconds=120)
    mixed_done = tick()
    jobs.succeed(c.TENANT, 'mixed', 'w8', attempt['lease_term'], mixed_done, {'status': 'ok'},
                 usage=usage(mixed_done, True, (minute(mixed_done), 5, 5, 0, 0, 0)))
    # An older worker's job reports nothing: its whole run is unknown.
    jobs.enqueue(c.TENANT, 'older', 'team', 'consolidation', {}, tick(), analytics_generation='1' * 32)
    fourth = jobs.claim(c.TENANT, 'w4', tick(), lease_seconds=120)
    older_started = now
    jobs.succeed(c.TENANT, 'older', 'w4', fourth['lease_term'], tick(), {'status': 'ok'})
    older_finished = now
    # A running job: its tail after the last report is unknown up to the cutoff.
    jobs.enqueue(c.TENANT, 'running', 'team', 'compaction', {}, tick(), analytics_generation='1' * 32)
    running = jobs.claim(c.TENANT, 'w6', tick(), lease_seconds=600)
    beat = tick(20)
    jobs.heartbeat(c.TENANT, 'running', 'w6', running['lease_term'], beat, lease_seconds=600,
                   usage=usage(beat, False, (minute(beat), 4, 4, 0, 0, 0)))
    running_through = records.parse_time(beat)
    cutoff = now + timedelta(seconds=30)

    projection = await durable_activity.read(store, {'team': Generation('team', '1' * 32, c.AT, start, None)},
                                             start=start, cutoff=cutoff)
    team = sorted(entry[1:] for entry in projection.usage)
    assert team == sorted([(minute(c.AT) + 1, 100, 10, 0, 1, 0), (minute(done), 7, 3, 1, 2, 1),
                           (int(crashed_through.timestamp() // 60), 50, 5, 0, 0, 0),
                           (int(running_through.timestamp() // 60), 4, 4, 0, 0, 0)])
    unknown = {(a, b) for space, a, b in projection.usage_unknown if space == 'team'}
    assert unknown == {(crashed_through, crashed_end), (running_through, cutoff),
                       (older_started, older_finished), (mixed_started, records.parse_time(mixed_done))}



T_USAGE = '2026-11-02T20:01:02.000000Z'
M_USAGE = 29894161  # the epoch minute of T_USAGE


@pytest.mark.parametrize('usage', [
    None, [], {'through': T_USAGE, 'final': True},
    {'through': '2026-11-02T20:01:02Z', 'final': True, 'minutes': []},  # not canonical
    {'through': T_USAGE, 'final': 1, 'minutes': []},
    {'through': T_USAGE, 'final': True, 'minutes': [[M_USAGE, -1, 0, 0, 0, 0]]},
    {'through': T_USAGE, 'final': True, 'minutes': [[M_USAGE, 1.5, 0, 0, 0, 0]]},
    {'through': T_USAGE, 'final': True, 'minutes': [[M_USAGE, True, 0, 0, 0, 0]]},
    {'through': T_USAGE, 'final': True, 'minutes': [[M_USAGE, 1, 0, 0, 0]]},  # five values: the uncertain writes are missing
    {'through': T_USAGE, 'final': True, 'minutes': [[M_USAGE + 1, 1, 0, 0, 0, 0]]},  # after through
    {'through': T_USAGE, 'final': True, 'minutes': [[M_USAGE, 1, 0, 0, 0, 0], [M_USAGE, 1, 0, 0, 0, 0]]},
    {'through': T_USAGE, 'final': True, 'minutes': [[M_USAGE - n, 1, 0, 0, 0, 0] for n in range(721, 0, -1)]},
    {'through': T_USAGE, 'final': True, 'minutes': [[M_USAGE, 1, 0, 0, 0, 0]], 'from_minute': M_USAGE - 1},
])
def test_job_usage_sanitizer_drops_invalid_reports(usage):
    from hivemind_authority.jobs import JobRepository
    assert JobRepository.safe_usage(usage) is None


def test_job_usage_sanitizer_bounds_and_reporter_truncation():
    from datetime import datetime, timedelta
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.analytics.activity import JobUsage
    assert M_USAGE == int(datetime.fromisoformat(T_USAGE).timestamp() // 60)
    later = '2026-11-02T20:02:00.000000Z'
    assert JobRepository.safe_usage({'through': later, 'final': False, 'minutes': []}, through_limit=T_USAGE) is None
    clock = [datetime.fromisoformat(T_USAGE) - timedelta(minutes=730)]
    usage = JobUsage(lambda: clock[0])
    for _ in range(731):
        usage.add((1, 2, 0, 1, 0))
        clock[0] += timedelta(minutes=1)
    report = usage.report(T_USAGE, final=True)
    assert len(report['minutes']) == 720 and report['from_minute'] == M_USAGE - 719
    assert JobRepository.safe_usage(report) == report  # truncated: its first minute is stated


# Search: the usage sanitizer cases above are the closest pure witnesses; the
# stop diagnostic (CONS-1) is a new function with its own closed vocabulary.
@pytest.mark.parametrize('value', [
    None, 'provider_auth', ['provider_auth'], {},
    {'cause': 'provider_auth'},  # a cause without its phase
    {'phase': 'generation'},
    {'cause': 'private provider text', 'phase': 'generation'},
    {'cause': 'provider_auth', 'phase': 'private phase'},
    {'cause': 'PROVIDER_AUTH', 'phase': 'generation'},
    {'cause': ['provider_auth'], 'phase': 'generation'},
    {'cause': 'provider_auth', 'phase': 'generation', 'message': 'private provider text'},
    {'cause': 'provider_auth', 'phase': 'generation', 'retryable': True},
    {'cause': 'provider_auth', 'phase': 'generation', 'attempts': {}},
    {'cause': 'provider_auth', 'phase': 'generation', 'attempts': {'generation': True}},
    {'cause': 'provider_auth', 'phase': 'generation', 'attempts': {'generation': 1.0}},
    {'cause': 'provider_auth', 'phase': 'generation', 'attempts': {'generation': -1}},
    {'cause': 'provider_auth', 'phase': 'generation', 'attempts': {'generation': 2**63}},
    {'cause': 'provider_auth', 'phase': 'generation', 'attempts': {'private': 1}},
    {'cause': 'provider_auth', 'phase': 'generation', 'attempts': [1]},
    {'cause': 'provider_auth', 'phase': 'generation', 'acquired': {'notes': '3'}},
    {'cause': 'provider_auth', 'phase': 'generation', 'remaining': {'notes': 1, 'files': 1}},
])
def test_job_diagnostic_sanitizer_drops_anything_outside_the_closed_form(value):
    from hivemind_authority.job_diagnostics import safe_diagnostic, stops_retries
    assert safe_diagnostic(value) is None
    assert stops_retries(value) is False  # an unreadable cause never ends a job early


def test_job_diagnostic_sanitizer_bounds_and_derives_the_category():
    import json
    from hivemind_authority.job_diagnostics import (
        ATTEMPTS, CAUSES, PHASES, WORK, diagnostic, safe_diagnostic, stops_retries)
    assert set(CAUSES.values()) == {'transient', 'permanent', 'intervention', 'unknown'}
    # The deterministic set is reviewed as a whole: growing it changes retries.
    assert {cause for cause, category in CAUSES.items() if category == 'permanent'} == {
        'provider_auth', 'provider_quota_exhausted', 'provider_unsupported', 'provider_invalid_request',
        'provider_unconfigured', 'context_window_exhausted', 'metadata_invalid', 'capacity_exceeded',
        'journal_selection_required', 'batch_budget_invalid', 'batch_budget_exhausted',
        # #2919: a worker process without an OAuth policy refuses every OAuth job the same way.
        'oauth_policy_missing',
        # #2925: a revocation is never cleared, a revision only grows, a grant family's end only passes.
        'authorization_revoked', 'authorization_expired'}
    for cause, category in CAUSES.items():
        for declared in ('transient', 'permanent', 'intervention', 'unknown', 'private'):
            safe = safe_diagnostic({'cause': cause, 'category': declared, 'phase': 'generation'})
            assert safe == {'cause': cause, 'category': category, 'phase': 'generation'}
        assert stops_retries({'cause': cause, 'phase': 'generation'}) is (category == 'permanent')
    widest = {'cause': max(CAUSES, key=len), 'phase': max(PHASES, key=len),
              'attempts': dict.fromkeys(ATTEMPTS, 2**63 - 1), 'acquired': dict.fromkeys(WORK, 2**63 - 1),
              'remaining': dict.fromkeys(WORK, 2**63 - 1)}
    safe = safe_diagnostic(widest)
    assert safe == widest | {'category': CAUSES[widest['cause']]}
    assert len(json.dumps(safe, separators=(',', ':'))) < 512
    # The builder omits unobserved counters instead of inventing zeros.
    assert diagnostic('metadata_invalid', 'preflight', acquired={'notes': 0}, attempts=None) == {
        'cause': 'metadata_invalid', 'category': 'permanent', 'phase': 'preflight', 'acquired': {'notes': 0}}
    assert diagnostic('private provider text', 'preflight') is None


def _seed_worker_spaces(store, spaces):
    c = contract
    def seed(tx):
        for space, tenant in spaces.items():
            tx.scoped(tenant).put('spaces', dict(space_id=space, tenant_id=tenant,
                owner_user_id=None, kind='common', created_at=c.AT, status_changed_at=c.AT,
                retired_at=None, status='active'))
    store.transact(None, store.store_version, c.event(999), seed)


async def test_durable_worker_dispatches_independent_space_lanes(store, monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace
    from hivemind_authority.jobs import JobRepository
    from live_mem.config import get_settings
    from live_mem.core.analytics.activity import observe_job
    from live_mem.worker import run_worker

    monkeypatch.setattr(get_settings(), 'analytics_enabled', True)
    c = contract
    spaces = {'alpha': c.TENANT, 'beta': c.TENANT, 'gamma': c.TENANT,
              'delta': c.OTHER, 'epsilon': c.OTHER, 'blocked': c.TENANT}
    _seed_worker_spaces(store, spaces)
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'unsupported', 'blocked', 'unsupported', {}, c.AT)
    jobs.enqueue(c.TENANT, 'blocked-successor', 'blocked', 'compaction', {}, c.AT)
    first = ('alpha', 'beta', 'gamma', 'delta')
    for space in first:
        jobs.enqueue(spaces[space], space, space, 'consolidation', {}, c.AT)
    jobs.enqueue(c.TENANT, 'alpha-next', 'alpha', 'compaction', {}, c.AT)

    observations = {job: {'notes_processed': count} for count, job in enumerate(first, 1)}
    observations.update({'epsilon': {'files_compacted': 5}, 'alpha-next': {'files_compacted': 6}})
    job_tenants = spaces | {'alpha-next': c.TENANT}
    entered = asyncio.Queue()
    release = {job: asyncio.Event() for job in (*first, 'epsilon', 'alpha-next')}
    cleanup, finish_cleanup = asyncio.Event(), asyncio.Event()
    stop = asyncio.Event()
    async def handle(row):
        job = row['job_id']
        observe_job(observations[job])
        await entered.put(job)
        try:
            await release[job].wait()
        finally:
            if job == 'alpha':
                cleanup.set()
                await finish_cleanup.wait()
        return {'status': 'ok'}

    runtime = SimpleNamespace(authority=store, storage=object(), clock=lambda: c.AT)
    task = asyncio.create_task(run_worker(runtime, owner='worker', stop=stop,
        handlers={'consolidation': handle, 'compaction': handle}))
    try:
        assert {await asyncio.wait_for(entered.get(), 3) for _ in first} == set(first)
        assert all(jobs.get(spaces[s], s)['state'] == 'running' for s in first)
        release['alpha'].set()
        await asyncio.wait_for(cleanup.wait(), 2)
        jobs.enqueue(c.OTHER, 'epsilon', 'epsilon', 'compaction', {}, c.AT)
        assert await asyncio.wait_for(entered.get(), 3) == 'epsilon'
        assert jobs.get(c.TENANT, 'alpha-next')['state'] == 'queued'
        assert jobs.get(c.TENANT, 'blocked-successor')['state'] == 'queued'
        finish_cleanup.set()
        assert await asyncio.wait_for(entered.get(), 3) == 'alpha-next'
        stop.set()
        for event in release.values():
            event.set()
        assert await asyncio.wait_for(task, 3) == []
        assert jobs.get(c.TENANT, 'alpha-next')['state'] == 'succeeded'
        for job, expected in observations.items():
            row = jobs.get(job_tenants[job], job)
            assert json.loads(row['payload'])['activity'] == expected
        assert store.verify_audit()
    finally:
        finish_cleanup.set()
        for event in release.values():
            event.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_durable_worker_expired_job_keeps_space_until_cancel_cleanup(store, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from hivemind_authority.jobs import JobRepository
    from live_mem import worker
    from live_mem.core.job_fence import CURRENT_JOB_FENCE, CURRENT_WORKER_FENCE, effect_attempt, run_worker_effect

    c = contract
    _seed_worker_spaces(store, {'slow': c.TENANT, 'free': c.OTHER})
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'expired', 'slow', 'consolidation', {}, c.AT)
    jobs.enqueue(c.TENANT, 'successor', 'slow', 'compaction', {}, c.AT)
    clock = [c.AT]
    class ShortJobLease(worker.JobWorker):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, lease_seconds=3, **kwargs)
    monkeypatch.setattr(worker, 'JobWorker', ShortJobLease)

    claims = []
    claim = JobRepository.claim
    def observe_claim(repo, *args, candidate=None, **kwargs):
        claims.append(candidate)
        return claim(repo, *args, candidate=candidate, **kwargs)
    monkeypatch.setattr(JobRepository, 'claim', observe_claim)
    entered = asyncio.Queue()
    cleanup, finish_cleanup, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def handle(row):
        await entered.put(row['job_id'])
        if row['job_id'] == 'expired':
            try:
                await asyncio.Future()
            finally:
                cleanup.set()
                await finish_cleanup.wait()
        return {'status': 'ok'}

    runtime = SimpleNamespace(authority=store, storage=object(), clock=lambda: clock[0])
    task = asyncio.create_task(worker.run_worker(runtime, owner='worker', stop=stop,
        handlers={'consolidation': handle, 'compaction': handle}))
    try:
        assert await asyncio.wait_for(entered.get(), 3) == 'expired'
        clock[0] = '2026-11-02T20:00:04.000000Z'
        await asyncio.wait_for(cleanup.wait(), 3)
        old = jobs.get(c.TENANT, 'expired')
        def unexpected():
            pytest.fail('expired job submitted an effect or fail-stopped the deployment')
        job_fence = CURRENT_JOB_FENCE.set(('expired', old['lease_term']))
        worker_fence = CURRENT_WORKER_FENCE.set((jobs, 'worker', 1, runtime.clock, unexpected))
        try:
            with effect_attempt(str(uuid4())), pytest.raises(StoreError, match='^job_lease_lost$'):
                run_worker_effect(unexpected, 'slow/bank/page.md', b'body', 'put')
        finally:
            CURRENT_WORKER_FENCE.reset(worker_fence)
            CURRENT_JOB_FENCE.reset(job_fence)
        jobs.enqueue(c.OTHER, 'unrelated', 'free', 'compaction', {}, clock[0])
        assert await asyncio.wait_for(entered.get(), 3) == 'unrelated'
        assert [candidate for candidate in claims if candidate[1] == 'slow'] == [('expired', 'slow')]
        assert jobs.get(c.TENANT, 'expired')['state'] == 'running'
        assert jobs.get(c.TENANT, 'successor')['state'] == 'queued'
        finish_cleanup.set()
        assert await asyncio.wait_for(entered.get(), 3) == 'successor'
        stop.set()
        await asyncio.wait_for(task, 3)
        original = jobs.get(c.TENANT, 'expired')
        assert (original['state'], original['attempts']) == ('dead_letter', 1)
        assert jobs.get(c.TENANT, 'successor')['state'] == 'succeeded'
    finally:
        finish_cleanup.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize('interruption', ['shutdown', 'cancellation', 'deployment-lease-loss'])
async def test_durable_worker_drains_claim_without_starting_handler(store, monkeypatch, interruption):
    import asyncio
    from types import SimpleNamespace
    from hivemind_authority.jobs import JobRepository
    from live_mem import worker

    c = contract
    _seed_worker_spaces(store, {'space': c.TENANT})
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'claimed', 'space', 'consolidation', {}, c.AT)
    clock = [c.AT]
    class FailStop(Exception):
        pass
    def fail_stop():
        raise FailStop
    class Supervised(worker.WorkerSupervisor):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, fail_stop=fail_stop, **kwargs)
    monkeypatch.setattr(worker, 'WorkerSupervisor', Supervised)
    claim = JobRepository.claim
    ready, stop = asyncio.Event(), asyncio.Event()
    release = Event()
    loop = asyncio.get_running_loop()
    def hold_claim(repo, *args, **kwargs):
        row = claim(repo, *args, **kwargs)
        loop.call_soon_threadsafe(ready.set)
        assert release.wait(10)
        return row
    monkeypatch.setattr(JobRepository, 'claim', hold_claim)
    started = []
    async def handle(row):
        started.append(row['job_id'])
        return {'status': 'ok'}
    runtime = SimpleNamespace(authority=store, storage=object(), clock=lambda: clock[0])
    task = asyncio.create_task(worker.run_worker(runtime, owner='old', stop=stop,
                                                 handlers={'consolidation': handle}))
    try:
        await asyncio.wait_for(ready.wait(), 3)
        assert jobs.get(c.TENANT, 'claimed')['state'] == 'running'
        if interruption == 'deployment-lease-loss':
            clock[0] = '2026-11-02T20:01:01.000000Z'
            await asyncio.to_thread(jobs.acquire_worker, 'replacement', clock[0],
                                    lease_seconds=60, quarantine_seconds=40)
        elif interruption == 'cancellation':
            task.cancel()
            await asyncio.sleep(0)
            assert not task.done(), 'in-flight store claim was abandoned'
        else:
            stop.set()
        release.set()
        if interruption == 'deployment-lease-loss':
            with pytest.RaisesGroup(FailStop):
                await asyncio.wait_for(task, 3)
        elif interruption == 'cancellation':
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 3)
        else:
            await asyncio.wait_for(task, 3)
        assert not started
        assert jobs.get(c.TENANT, 'claimed')['state'] == 'running'
    finally:
        release.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_durable_worker_crash_recovers_all_interrupted_lanes(store):
    import asyncio
    import subprocess
    import sys
    from types import SimpleNamespace
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import run_worker

    c = contract
    spaces = {'committed': c.TENANT, 'interrupted': c.TENANT, 'other': c.OTHER}
    _seed_worker_spaces(store, spaces)
    jobs = JobRepository(store)
    for space, tenant in spaces.items():
        jobs.enqueue(tenant, space, space, 'consolidation', {}, c.AT)
        jobs.enqueue(tenant, f'{space}-next', space, 'compaction', {}, c.AT)

    script = """
import asyncio, os, sys
from types import SimpleNamespace
from hivemind_authority.jobs import JobRepository
from live_mem.worker import run_worker

dialect, location, deployment, stamp = sys.argv[1:]
if dialect == 'sqlite':
    from hivemind_authority.sqlite import SQLiteAuthority
    store = SQLiteAuthority(location, deployment)
else:
    from hivemind_authority.postgres import PostgresAuthority
    store = PostgresAuthority(os.environ['AUTHORITY_POSTGRES_DSN'], deployment, schema=location)
jobs = JobRepository(store)

async def hold(job):
    assert job['kind'] == 'consolidation'
    if job['job_id'] == 'committed':
        await asyncio.to_thread(jobs.record_consolidation_result, job['tenant_id'], job['job_id'],
            job['lease_owner'], job['lease_term'], stamp, {'status': 'ok', 'notes_processed': 1})
    print(job['job_id'], flush=True)
    await asyncio.Future()

runtime = SimpleNamespace(authority=store, storage=object(), clock=lambda: stamp)
asyncio.run(run_worker(runtime, owner='crashed', handlers={'consolidation': hold, 'compaction': hold}))
"""
    location = str(store.path) if store.dialect == 'sqlite' else store.schema
    process = subprocess.Popen([sys.executable, '-c', script, store.dialect, location, c.DEPLOYMENT, c.AT],
                               stdout=subprocess.PIPE, text=True)
    try:
        def read_markers():
            return {process.stdout.readline().strip() for _ in spaces}
        running = await asyncio.wait_for(asyncio.to_thread(read_markers), 12)
        assert running == set(spaces)
        assert all(jobs.get(tenant, space)['state'] == 'running' for space, tenant in spaces.items())
    finally:
        if process.poll() is None:
            process.kill()
        await asyncio.to_thread(process.wait)
        process.stdout.close()
    assert process.returncode < 0

    # Advance only the isolated fixture clock through lease + quarantine.
    runtime = SimpleNamespace(authority=store, storage=object(), clock=lambda: '2026-11-02T20:01:41.000000Z')
    stop = asyncio.Event()
    ran = set()
    async def finish(job):
        assert job['kind'] == 'compaction', 'replayed an interrupted consolidation'
        ran.add(job['job_id'])
        if len(ran) == len(spaces):
            stop.set()
        return {'status': 'ok'}
    await asyncio.wait_for(run_worker(runtime, owner='replacement', stop=stop,
        handlers={'consolidation': finish, 'compaction': finish}), 5)
    assert ran == {f'{space}-next' for space in spaces}
    for space, tenant in spaces.items():
        original = jobs.status(tenant, space)
        assert original['attempts'] == 1
        if space == 'committed':
            assert original['state'] == 'succeeded'
            assert original['result']['notes_processed'] == 1
            assert original['result']['auto_compaction'] == {'status': 'cancelled', 'recovery_required': True}
        else:
            assert (original['state'], original['error_code']) == ('dead_letter', 'lease_expired')
        assert jobs.get(tenant, f'{space}-next')['state'] == 'succeeded'
    assert store.verify_audit()


async def test_durable_worker_once_stays_bounded_to_one_job_per_active_tenant(store):
    from types import SimpleNamespace
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import run_worker

    c = contract
    spaces = {'first': c.TENANT, 'second': c.TENANT, 'third': c.OTHER}
    _seed_worker_spaces(store, spaces)
    jobs = JobRepository(store)
    for space, tenant in spaces.items():
        jobs.enqueue(tenant, space, space, 'consolidation', {}, c.AT)
    ran = []
    async def handle(row):
        ran.append(row['job_id'])
        return {'status': 'ok'}

    runtime = SimpleNamespace(authority=store, storage=object(), clock=lambda: c.AT)
    assert await run_worker(runtime, owner='once', once=True, handlers={'consolidation': handle}) == [
        'succeeded', 'succeeded']
    assert set(ran) == {'first', 'third'}
    assert jobs.get(c.TENANT, 'second')['state'] == 'queued'


@pytest.mark.parametrize('handler_outcome', ['success', 'effect_lease_lost'])
async def test_durable_worker_terminal_lease_refusal_does_not_cancel_sibling(store, monkeypatch, handler_outcome):
    import asyncio
    from types import SimpleNamespace
    from live_mem import worker
    from hivemind_authority.jobs import JobRepository

    c = contract
    _seed_worker_spaces(store, {'expired': c.TENANT, 'healthy': c.OTHER})
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'expired', 'expired', 'consolidation', {}, c.AT)
    jobs.enqueue(c.OTHER, 'healthy', 'healthy', 'consolidation', {}, c.AT)
    clock = [c.AT]
    class ShortJobLease(worker.JobWorker):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, lease_seconds=30, **kwargs)
    monkeypatch.setattr(worker, 'JobWorker', ShortJobLease)
    claim = JobRepository.claim
    def staggered_lease(repo, tenant, *args, lease_seconds, **kwargs):
        return claim(repo, tenant, *args, lease_seconds=60 if tenant == c.OTHER else lease_seconds, **kwargs)
    monkeypatch.setattr(JobRepository, 'claim', staggered_lease)
    entered = asyncio.Queue()
    finish_expired, finish_healthy, stop = asyncio.Event(), asyncio.Event(), asyncio.Event()
    cancelled = []
    async def handle(row):
        job_id = row['job_id']
        entered.put_nowait(job_id)
        if job_id == 'expired':
            await finish_expired.wait()
            if handler_outcome == 'effect_lease_lost':
                raise StoreError('job_lease_lost')
        else:
            try:
                await finish_healthy.wait()
            except asyncio.CancelledError:
                cancelled.append(job_id)
                raise
        return {'status': 'ok'}

    runtime = SimpleNamespace(authority=store, storage=object(), clock=lambda: clock[0])
    task = asyncio.create_task(worker.run_worker(runtime, owner='worker', stop=stop,
                                                 handlers={'consolidation': handle}))
    try:
        assert {await asyncio.wait_for(entered.get(), 3) for _ in range(2)} == {'expired', 'healthy'}
        clock[0] = jobs.get(c.TENANT, 'expired')['lease_until']
        finish_expired.set()
        async with asyncio.timeout(3):
            while jobs.get(c.TENANT, 'expired')['state'] != 'dead_letter':
                if task.done():
                    await task
                await asyncio.sleep(0.01)
        assert not cancelled
        assert jobs.get(c.OTHER, 'healthy')['state'] == 'running'
        stop.set()
        finish_healthy.set()
        await asyncio.wait_for(task, 3)
        assert jobs.get(c.OTHER, 'healthy')['state'] == 'succeeded'
        assert jobs.get(c.TENANT, 'expired')['attempts'] == 1
    finally:
        finish_expired.set()
        finish_healthy.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_worker_supervisor_keeps_lease_alive_during_shutdown_drain(store):
    import asyncio
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import WorkerSupervisor

    c = contract
    clock = [c.AT]
    entered, draining, finish_cleanup = asyncio.Event(), asyncio.Event(), asyncio.Event()
    async def serve():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            draining.set()
            await finish_cleanup.wait()

    async def reconcile():
        pass

    jobs = JobRepository(store, clock=lambda: clock[0])
    supervisor = WorkerSupervisor(jobs, owner='worker', clock=lambda: clock[0], lease_seconds=3)
    task = asyncio.create_task(supervisor.run(serve, reconcile))
    try:
        await asyncio.wait_for(entered.wait(), 3)
        task.cancel()
        await asyncio.wait_for(draining.wait(), 3)
        clock[0] = '2026-11-02T20:00:02.000000Z'
        async with asyncio.timeout(3):
            while store.read(None, lambda q: q.get('worker_lease', (1,)))['last_clock_at'] == c.AT:
                await asyncio.sleep(0.01)
        assert not task.done()
        finish_cleanup.set()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    finally:
        finish_cleanup.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)


def test_compaction_reclaim_remembers_completed_effect_without_history_scan(store, monkeypatch):
    import json
    from uuid import uuid5
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.repository import _Queries
    c = contract
    store.transact(c.TENANT, 1, c.event(880), lambda tx: tx.put('spaces', dict(
        space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
        created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')))
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'compact', 'team', 'compaction', {}, c.AT)
    jobs.acquire_worker('old', c.AT, lease_seconds=10, quarantine_seconds=40)
    jobs.claim(c.TENANT, 'old', c.AT, lease_seconds=10)
    event = uuid4()
    detail = dict(job_id='compact', job_term=1, worker_id='old', worker_term=1, effect='put')
    for outcome, eid, body in [('attempted', uuid5(event, 'attempted'), detail | {'settles_event_id': str(event)}),
                               ('committed', event, detail)]:
        store.append_audit(c.event(action='mid.write', outcome=outcome, event_id=str(eid), detail=json.dumps(body)),
                           fence=('compact', 1, 'old', 1))
    monkeypatch.setattr(_Queries, 'worker_attempts', lambda q: pytest.fail('scanned all attempts'))
    assert jobs.claim(c.TENANT, 'new', '2026-11-02T20:00:51.000000Z', lease_seconds=10) is None
    assert jobs.status(c.TENANT, 'compact')['error_code'] == 'compaction_partial'


def test_slow_writer_reports_only_action_and_duration(store, monkeypatch, caplog):
    from types import SimpleNamespace
    from hivemind_authority import repository
    monkeypatch.setattr(repository, 'time', SimpleNamespace(monotonic=iter([10., 11.25]).__next__))
    store.append_audit(contract.event(990, action='test.slow'))
    assert [r.message for r in caplog.records if 'Slow authority writer' in r.message] == [
        "Slow authority writer action='test.slow' seconds=1.250"]


def test_claim_rechecks_uncertainty_arriving_after_snapshot(store, monkeypatch):
    from contextlib import contextmanager
    from uuid import uuid5
    from hivemind_authority.jobs import JobRepository
    c = contract
    store.transact(c.TENANT, 1, c.event(881), lambda tx: tx.put('spaces', dict(
        space_id='team', tenant_id=c.TENANT, owner_user_id=None, kind='common',
        created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')))
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'late', 'team', 'consolidation', {}, c.AT)
    target = uuid4()
    def append(outcome):
        store.append_audit(c.event(action='mid.write', outcome=outcome, event_id=str(uuid5(target, outcome)),
                                   detail='{"settles_event_id":"' + str(target) + '"}'))
    for _ in range(33):
        target = uuid4()
        append('attempted')
        append('refused')
    original = store._connection
    @contextmanager
    def interleave(write=False):
        if write:
            # A large burst before settlement, then late uncertainty before claim.
            with monkeypatch.context() as nested:
                nested.setattr(store, '_connection', original)
                if not arrived:
                    for n in range(33):
                        store.append_audit(c.event(3100 + n))
                elif len(arrived) == 1:
                    window = store._effect_window
                    assert not window.pending
                    assert window.affected[str(uuid5(target, 'uncertain'))] == {str(uuid5(target, 'attempted'))}
                    append('uncertain')
                else:
                    store.append_audit(c.event(3000 + len(arrived)))
                arrived.append(True)
        with original(write) as db:
            yield db
    arrived = []
    monkeypatch.setattr(store, '_connection', interleave)
    store.append_audit(c.event(3000, action='mid.write', outcome='committed'))
    assert len(arrived) == 1
    assert jobs.claim(c.TENANT, 'worker', c.AT, lease_seconds=30) is None
    assert len(arrived) == 2
    assert jobs.get(c.TENANT, 'late')['state'] == 'queued'
    assert store.verify_audit()


def _maintenance_fixture(store, spaces, per_space):
    """#3778: active spaces, one real terminal job each, then clones in one transaction."""
    import json
    from datetime import timedelta
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.analytics import records

    c = contract
    store.transact(c.TENANT, store.store_version, c.event(3778),
        lambda tx: [tx.put('spaces', dict(space_id=space, tenant_id=c.TENANT, owner_user_id=None, kind='common',
                    created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active')) for space in spaces])
    jobs, now = JobRepository(store), records.parse_time(c.AT)

    def tick():
        nonlocal now
        now += timedelta(seconds=1)
        return now.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    templates = {}
    for space in (spaces[0], spaces[-1]) if len(spaces) > 2 else spaces:  # the last one is in the second batch
        jobs.enqueue(c.TENANT, f'template-{space}', space, 'consolidation', {'requested_by': 'automatic'}, tick(),
                     analytics_generation='1' * 32)
        running = jobs.claim(c.TENANT, 'worker', tick(), lease_seconds=10)
        jobs.succeed(c.TENANT, running['job_id'], 'worker', running['lease_term'], tick(), {'status': 'ok'})
        templates[space] = dict(jobs.get(c.TENANT, f'template-{space}'))

    def clone(tx):
        seq = tx.last_job_sequence()
        for space, template in templates.items():
            for n in range(per_space):
                seq += 1
                tx.scoped(c.TENANT).put('jobs', dict(template, job_id=f'bulk-{space}-{n:05d}', enqueue_seq=seq,
                                                     payload=json.dumps(json.loads(template['payload']), sort_keys=True,
                                                                        separators=(',', ':'), ensure_ascii=False)))
    store.transact(None, store.store_version, c.event(3779), clone)
    return records.parse_time(c.AT), now + timedelta(seconds=1)


def _scopes(spaces, start):
    from live_mem.core.analytics.durable_activity import _utc
    return tuple((space, _utc(contract.AT), '1' * 32, _utc(start)) for space in sorted(spaces))


def test_maintenance_jobs_are_paged_by_keyset_without_skip_or_repeat(store):
    """#3778: 15,000 jobs read page by page, in (space, enqueue order), each exactly once,
    also when jobs are inserted between two pages read in separate transactions."""
    from live_mem.core.analytics.durable_activity import _utc
    start, cutoff = _maintenance_fixture(store, ['alpha', 'team'], 7500)
    # Scopes given in reverse: the order of the rows comes from the query, never from the input.
    scopes, iso = tuple(reversed(_scopes(['alpha', 'team'], start))), (lambda t: _utc(t))

    def page(after, limit=997):
        return store.read(None, lambda q: q.maintenance_activity_jobs(scopes, iso(start), iso(cutoff), limit, after))

    seen, after, inserted = [], None, False
    while True:
        rows = page(after)
        seen.extend((row['space_id'], row['enqueue_seq'], row['job_id']) for row in rows)
        if not inserted:  # a job inserted between pages, in another transaction
            from hivemind_authority.jobs import JobRepository
            JobRepository(store).enqueue(contract.TENANT, 'late-alpha', 'alpha', 'consolidation', {}, iso(cutoff),
                                         analytics_generation='1' * 32)
            inserted = True
        if len(rows) < 997 or len(seen) > 20_000:
            break
        after = (rows[-1]['space_id'], rows[-1]['enqueue_seq'])
    keys = [(space, seq) for space, seq, _ in seen]
    assert keys == sorted(keys) and len(set(keys)) == len(keys)  # ordered, never repeated
    expected = {f'bulk-{space}-{n:05d}' for space in ('alpha', 'team') for n in range(7500)}
    expected |= {'template-alpha', 'template-team'}
    assert expected <= {job for *_, job in seen}  # no existing job skipped
    with pytest.raises(StoreError, match='^input$'):
        page(('alpha', -1))


async def test_maintenance_projection_reads_every_page_in_one_snapshot(store, monkeypatch):
    """#3778: past the former 10,000 refusal, the section is complete and read in one transaction."""
    from live_mem.core.analytics import durable_activity
    from live_mem.core.analytics.generations import Generation
    start, cutoff = _maintenance_fixture(store, ['alpha', 'team'], 7500)
    monkeypatch.setattr(durable_activity, 'PAGE_JOBS', 1000)
    reads, original = [], store.read

    def counted(*args, **kwargs):
        reads.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, 'read', counted)
    generations = {space: Generation(space, '1' * 32, contract.AT, start, None) for space in ('alpha', 'team')}
    projection = await durable_activity.read(store, generations, start=start, cutoff=cutoff)
    assert len(reads) == 1  # every page inside one read: one snapshot
    assert len({row.op for row in projection.rows}) == 15_002 and not projection.gaps


async def test_maintenance_projection_batches_more_than_1000_spaces(store):
    """#3778: the former 1,000-space refusal is gone; scopes are read in batches."""
    from live_mem.core.analytics import durable_activity
    from live_mem.core.analytics.generations import Generation
    spaces = [f'space-{n:04d}' for n in range(1001)]
    start, cutoff = _maintenance_fixture(store, spaces, 0)
    generations = {space: Generation(space, '1' * 32, contract.AT, start, None) for space in spaces}
    projection = await durable_activity.read(store, generations, start=start, cutoff=cutoff)
    assert {row.op for row in projection.rows} == {'template-space-0000', 'template-space-1000'}
    assert not projection.gaps


def test_maintenance_projection_fails_closed_on_a_page_that_does_not_advance(monkeypatch):
    """#3778: a page that repeats or goes back would loop or double count: refused."""
    from types import SimpleNamespace
    from live_mem.core.analytics import durable_activity

    # Only the paging is under test: each row folds to nothing.
    monkeypatch.setattr(durable_activity.JobRepository, 'project', staticmethod(lambda row: {}))
    monkeypatch.setattr(durable_activity, '_usage', lambda row, job, start, cutoff: ([], []))
    monkeypatch.setattr(durable_activity, '_rows', lambda row, partition, cutoff: [])

    def row(space, seq):
        return {'space_id': space, 'enqueue_seq': seq, 'analytics_generation': 'g'}

    for pages in ([[row('a', 1), row('a', 2)], [row('a', 2), row('a', 3)]],  # repeats the cursor row
                  [[row('a', 2), row('a', 1)]]):  # out of order inside a page
        served = list(pages)

        class Q:
            def maintenance_activity_jobs(self, scopes, start, cutoff, limit, after=None):
                return served.pop(0) if served else []

        store = SimpleNamespace(read=lambda scope, fn: fn(Q()))
        original = durable_activity.PAGE_JOBS
        durable_activity.PAGE_JOBS = 2
        try:
            with pytest.raises(ValueError, match='maintenance_activity_order'):
                durable_activity._snapshot(store, (('a', 'x', 'g', 'y'),), {'a': 'g'},
                                           '2026-01-01T00:00:00.000000Z', '2026-01-02T00:00:00.000000Z')
        finally:
            durable_activity.PAGE_JOBS = original
