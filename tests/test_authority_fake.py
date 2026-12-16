"""Backend-neutral repository contract: A2 supplies additional authority_factory values."""
from dataclasses import replace
import json
from uuid import UUID, uuid5

import pytest

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.protocol import Audit, AuthorityStore, StoreError

DEPLOYMENT, TENANT, OTHER, USER, AGENT = [str(UUID(int=i)) for i in range(1, 6)]
AT = '2026-11-02T20:00:00.000000Z'


def event(n=1, **changes):
    if changes.get('action') in ('short.write', 'mid.write'):
        import json
        detail = json.loads(changes.get('detail', '{}'))
        key = changes.get('target_id', detail.get('object_key',
            'team/live/note.md' if changes['action'] == 'short.write' else 'team/bank/note.md'))
        detail.setdefault('space_id', key.partition('/')[0])
        detail.setdefault('object_key', key)
        for field, value in dict(actor_kind='agent', actor_id=AGENT, credential_kind='credential', credential_id=str(UUID(int=7)),
                                 target_kind='object', target_id=key).items():
            changes.setdefault(field, value)
        changes['detail'] = json.dumps(detail, sort_keys=True, separators=(',', ':'))
    return replace(Audit(str(UUID(int=100+n)), AT, 'system', DEPLOYMENT,
                         'system', DEPLOYMENT, 'test', 'deployment', DEPLOYMENT, 'success'), **changes)


@pytest.fixture
def authority_factory():
    return FakeAuthority


@pytest.fixture
def store(authority_factory) -> AuthorityStore:
    s = authority_factory(DEPLOYMENT)
    def seed(tx):
        tx.put('users', dict(origin='oidc', user_id=USER, status='active', email='u@example.org', email_normalized='u@example.org', created_at=AT, updated_at=AT))
        for tenant in (TENANT, OTHER):
            tx.put('tenants', dict(tenant_id=tenant, name=tenant, status='active'))
            tx.scoped(tenant).put('tenant_members', dict(tenant_id=tenant, user_id=USER, role='manager'))
        tx.scoped(TENANT).put('agents', dict(agent_id=AGENT, tenant_id=TENANT, name='agent', kind='owned', status='active', owner_user_id=USER, revision=1))
        tx.scoped(TENANT).put('credentials', dict(credential_id=str(UUID(int=7)), tenant_id=TENANT, kind='agent',
            principal_kind='agent', principal_id=AGENT, secret_hash='fixture-secret-hash', not_after=None, revoked_at=None))
    s.transact(None, 0, event(), seed)
    return s


def group(tenant=TENANT, **changes):
    return dict(group_id=str(UUID(int=6)), tenant_id=tenant, name='team', status='active') | changes


def test_fenced_memory_audit_rejects_stale_job_term(store):
    """Reclaiming a job atomically fences both old attempts and outcomes."""
    job_id = str(UUID(int=801))
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    job = dict(job_id=job_id, tenant_id=TENANT, kind='consolidate', space_id='team',
               state='running', lease_owner='worker-a', lease_until='2026-11-02T21:00:00.000000Z',
               attempts=1, lease_term=1, enqueue_seq=2, payload='{"recovery_hold":false}')
    store.transact(TENANT, 1, event(800), lambda tx: (tx.put('spaces', space), tx.put('jobs', job)))
    attempted = event(801, action='mid.write', outcome='attempted')
    store.append_audit(attempted, fence=(job_id, 1))
    assert store.read(None, lambda q: q.audit_event(attempted.event_id))['outcome'] == 'attempted'
    store.transact(TENANT, 2, event(802), lambda tx: tx.put('jobs', job | {
        'lease_owner': 'worker-b', 'lease_term': 2, 'attempts': 2}))
    for outcome, number in (('attempted', 803), ('committed', 804)):
        stale = event(number, action='mid.write', outcome=outcome)
        with pytest.raises(StoreError, match='^lease_lost$'):
            store.append_audit(stale, fence=(job_id, 1))
        assert store.read(None, lambda q: q.audit_event(stale.event_id)) is None
    current = event(805, action='mid.write', outcome='committed')
    store.append_audit(current, fence=(job_id, 2))
    assert store.read(None, lambda q: q.audit_event(current.event_id))['outcome'] == 'committed'
    for update in ({'lease_term': 1}, {'lease_owner': 'worker-c'}, {'space_id': 'another'}):
        with pytest.raises(StoreError):
            store.transact(TENANT, 3, event(810), lambda tx: tx.put('jobs', job | {
                'lease_owner': 'worker-b', 'lease_term': 2, 'attempts': 2, **update}))
    with pytest.raises(StoreError):
        store.transact(TENANT, 3, event(811), lambda tx: tx.delete('jobs', (job_id,)))
    expired = event(806, action='mid.write', outcome='attempted', at_utc='2026-11-02T21:00:00.000000Z')
    with pytest.raises(StoreError, match='^lease_lost$'):
        store.append_audit(expired, fence=(job_id, 2))
    assert store.read(None, lambda q: q.audit_event(expired.event_id)) is None
    with pytest.raises(StoreError, match='^input$'):
        store.append_audit(event(807), fence=(job_id, 2))
    store.append_audit(event(808, at_utc='2026-11-02T21:00:00.000000Z'))
    regressed = event(809, action='mid.write', outcome='attempted')
    with pytest.raises(StoreError, match='^lease_lost$'):
        store.append_audit(regressed, fence=(job_id, 2))
    assert store.read(None, lambda q: q.audit_event(regressed.event_id)) is None
    assert store.store_version == 3 and store.verify_audit()


def test_mesh_bound_space_refuses_new_jobs_and_worker_attempts(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(1900), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, 'before-mesh', 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=60)
    def seal(tx):
        row = dict(tx.get('spaces', ('team',)))
        tx.put('spaces', row | {'mesh_bound': 1})
    store.transact(TENANT, store.store_version, event(1901, action='authority.mesh_inventory'), seal)
    with pytest.raises(StoreError, match='^space_mesh_bound$'):
        jobs.enqueue(TENANT, 'after-mesh', 'team', 'consolidation', {}, AT)
    attempted = event(1902, action='mid.write', outcome='attempted')
    with pytest.raises(StoreError, match='^space_mesh_bound$'):
        store.append_audit(attempted, fence=('before-mesh', 1))
    assert jobs.get(TENANT, 'after-mesh') is None
    assert store.read(None, lambda q: q.audit_event(attempted.event_id)) is None
    assert store.verify_audit()


@pytest.mark.parametrize('action,target', [
    ('mid.write', '_backups/other/2026-11-03T12-00-00/bank/note.md'),
    ('mid.write', '_backups/team/../note.md'),
    ('mid.write', '_backups/team/2026-11-03T12-00-00'),
    ('short.write', '_backups/team/2026-11-03T12-00-00/bank/note.md'),
])
def test_memory_audit_rejects_unrelated_or_malformed_backup_targets(store, action, target):
    # The worker-takeover witness covers valid backup targets; these cases
    # ensure the expanded namespace never weakens space or SHORT isolation.
    from dataclasses import replace
    row = event(1890, action=action, outcome='attempted')
    detail = json.loads(row.detail) | {'space_id': 'team', 'object_key': target}
    row = replace(row, target_id=target, detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    with pytest.raises(StoreError, match='^input$'):
        store.append_audit(row)
    assert store.read(None, lambda q: q.audit_event(row.event_id)) is None
    assert store.verify_audit()


def test_durable_jobs_cancel_interrupted_consolidation_and_keep_fifo(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(820), lambda tx: tx.put('spaces', space))
    # Same timestamp and reverse-sorted IDs must still preserve admission order.
    first_id, second_id, third_id = (str(UUID(int=i)) for i in (822, 821, 819))
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, first_id, 'team', 'consolidation', {'agent': 'a'}, AT)
    jobs.enqueue(TENANT, second_id, 'team', 'consolidation', {'agent': 'b'}, AT)
    jobs.enqueue(TENANT, third_id, 'team', 'consolidation', {'agent': 'c'}, AT)
    first = jobs.claim(TENANT, 'worker-a', AT, lease_seconds=10)
    assert first['job_id'] == first_id and first['lease_term'] == 1
    refs = [['10324662-bfeb-44d7-bef4-8634439fe391', None]]
    jobs.progress(TENANT, first_id, 'worker-a', 1, AT,
                  {'phase': 'planned', 'note_author_refs': refs})
    assert jobs.claim(TENANT, 'worker-b', AT, lease_seconds=10) is None
    second = jobs.get(TENANT, second_id)
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(TENANT, store.store_version, event(823), lambda tx: tx.put('jobs', dict(second) | {
            'state': 'running', 'lease_owner': 'worker-b', 'lease_until': '2026-11-02T20:00:10.000000Z',
            'lease_term': 1, 'attempts': 1}))
    restarted = JobRepository(store)
    later = '2026-11-02T20:00:11.000000Z'
    assert restarted.claim(TENANT, 'worker-b', later, lease_seconds=10) is None
    cancelled = restarted.get(TENANT, first_id)
    assert cancelled['lease_term'] == 1
    assert restarted.project(cancelled, include_author_refs=True)['note_author_refs'] == refs
    assert 'note_author_refs' not in restarted.status(TENANT, first_id)['progress']
    assert restarted.status(TENANT, first_id)['error_code'] == 'lease_expired'
    assert restarted.get(TENANT, second_id) == second
    next_job = restarted.claim(TENANT, 'worker-b', later, lease_seconds=10)
    assert next_job['job_id'] == second_id
    assert 'note_author_refs' not in restarted.project(next_job, include_author_refs=True)
    assert restarted.claim(TENANT, 'worker-c', later, lease_seconds=10) is None
    assert restarted.get(TENANT, third_id)['state'] == 'queued'
    restarted.succeed(TENANT, second_id, 'worker-b', 1, later)
    assert restarted.claim(TENANT, 'worker-c', later, lease_seconds=10)['job_id'] == third_id
    assert store.verify_audit()


def test_durable_jobs_heartbeat_fencing_and_bounded_retries(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(830), lambda tx: tx.put('spaces', space))
    # Search: loader reuse and bounded retries existed separately; extend this
    # backend-neutral contract to cover operational writes and audit atomicity.
    from hivemind_authority.loader import SnapshotLoader
    jobs, job_id = JobRepository(store), str(UUID(int=831))
    loader = SnapshotLoader(store)
    snapshot = loader.load()
    assert 'jobs' not in snapshot.tables and 'worker_lease' not in snapshot.tables
    version = store.store_version
    audit_tail = lambda: store.read(None, lambda q: dict(q.store._db.execute(
        'SELECT seq,action,target_id FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    assert audit_tail()['action'] == 'job.enqueue'
    worker = jobs.acquire_worker('worker', AT, lease_seconds=30, quarantine_seconds=40)
    for _ in range(100):
        jobs.heartbeat_worker('worker', worker['term'], AT, lease_seconds=30)
        assert loader.load() is snapshot and store.store_version == version
    assert audit_tail()['action'] == 'job.enqueue'
    # Progress attribution is attempt-bound and private to the status projection.
    refs = [['10324662-bfeb-44d7-bef4-8634439fe391', None], None]
    for attempt in (1, 2, 3):
        claimed = jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
        assert claimed['lease_term'] == attempt and claimed['attempts'] == attempt
        assert jobs.status(TENANT, job_id)['started_at'] == AT
        assert 'note_author_refs' not in json.loads(claimed['payload']).get('progress', {})
        updated = jobs.progress(TENANT, job_id, 'worker', attempt, AT,
                                {'phase': 'planned', 'note_author_refs': refs})
        assert jobs.project(updated, include_author_refs=True)['note_author_refs'] == refs
        assert 'note_author_refs' not in json.dumps(jobs.status(TENANT, job_id))
        with pytest.raises(StoreError, match='^input$'):
            jobs.progress(TENANT, job_id, 'worker', attempt, AT,
                          {'phase': 'planned', 'note_author_refs': [['user@example.org', None]]})
        with pytest.raises(StoreError, match='^conflict$'):
            jobs.progress(TENANT, job_id, 'worker', attempt + 1, AT,
                          {'phase': 'planned', 'note_author_refs': []})
        with pytest.raises(StoreError, match='^conflict$'):
            jobs.heartbeat(TENANT, job_id, 'worker', attempt + 1, AT, lease_seconds=20)
        renewed = jobs.heartbeat(TENANT, job_id, 'worker', attempt, AT, lease_seconds=20)
        assert renewed['lease_until'] == '2026-11-02T20:00:20.000000Z'
        failed = jobs.fail(TENANT, job_id, 'worker', attempt, AT, 'provider_unavailable')
        assert failed['state'] == ('dead_letter' if attempt == 3 else 'queued')
        assert ('note_author_refs' in json.loads(failed['payload'])['progress']) == (attempt == 3)
    assert JobRepository(store).claim(TENANT, 'worker', AT, lease_seconds=10) is None
    assert json.loads(failed['payload'])['error_code'] == 'provider_unavailable'
    assert jobs.status(TENANT, job_id)['finished_at'] == AT
    tail = audit_tail()
    assert tail['action'] == 'job.dead_letter' and tail['target_id'] == job_id
    assert tail['seq'] == 4 and store.store_version == version and loader.load() is snapshot
    with pytest.raises(StoreError, match='^constraint$'):
        store.operational_transact(event(832), lambda tx: tx.scoped(TENANT).put('groups', group()))
    assert store.read(TENANT, lambda q: q.scan('groups')) == ()
    assert store.verify_audit()


@pytest.mark.asyncio
async def test_partial_consolidation_is_not_replayed_after_possible_mutation(store, monkeypatch):
    # Search: test_worker_retries_then_retains_sanitized_dead_letter covers
    # pre-effect exceptions, not the consolidator's partial-result contract.
    import asyncio
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import JobWorker
    if isinstance(store, FakeAuthority):
        async def inline(function, *args, **kwargs):
            return function(*args, **kwargs)
        monkeypatch.setattr(asyncio, 'to_thread', inline)
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(1800), lambda tx: tx.put('spaces', space))
    jobs, job_id, calls = JobRepository(store), str(UUID(int=1801)), []
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    async def partial(_job):
        calls.append(True)
        return {'status': 'partial', 'notes_processed': 1, 'message': 'private content',
                'diagnostic': {'cause': 'maintenance_paused', 'phase': 'persistence'}}
    worker = JobWorker(jobs, {'consolidation': partial}, owner='worker', clock=lambda: AT)
    assert await worker.run_once(TENANT) == 'failed'
    assert await worker.run_once(TENANT) == 'idle'
    status = jobs.status(TENANT, job_id)
    assert status['state'] == 'dead_letter' and status['attempts'] == 1
    assert status['error_code'] == 'consolidation_partial'
    assert status['result'] == {'status': 'partial', 'notes_processed': 1}
    # PR #2232 R1-F2: the closed cause of a partial stop reaches the durable status
    # beside the unchanged result; the stop was already terminal.
    assert status['diagnostic'] == {'cause': 'maintenance_paused', 'category': 'intervention', 'phase': 'persistence'}
    assert 'private content' not in jobs.get(TENANT, job_id)['payload']
    assert calls == [True] and store.verify_audit()


def test_inference_allowance_is_shared_by_requeued_job_attempts(store):
    # #2200: the existing lease/retry test counts executions, not possible model
    # calls. This witness crosses execution terms with one frozen selection.
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.inference_budget import BudgetError
    store.transact(TENANT, 1, event(1830), lambda tx: tx.put('spaces', dict(
        space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
        created_at=AT, status_changed_at=AT, retired_at=None, status='active')))
    jobs, job_id = JobRepository(store), str(UUID(int=1831))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    plan = {'selection': 'a' * 64, 'units': 1, 'transient_retries': 3}
    for attempt, count in [(1, 2), (2, 3)]:
        claimed = jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
        assert claimed['attempts'] == attempt
        held = jobs.inference_budget(TENANT, job_id, 'worker', attempt, AT, 'start', plan)
        assert held['calls'] == (0 if attempt == 1 else 2)
        assert held['wait_seconds'] == (0 if attempt == 1 else 300)
        if attempt == 1:
            held = jobs.inference_budget(TENANT, job_id, 'worker', attempt, AT, 'call', 1)
            held = jobs.inference_budget(TENANT, job_id, 'worker', attempt, AT, 'wait', 300)
            count -= 1
        else:
            before = jobs.get(TENANT, job_id)
            with pytest.raises(BudgetError, match='^batch_budget_exhausted$'):
                jobs.inference_budget(TENANT, job_id, 'worker', attempt, AT, 'wait', 300)
            assert jobs.get(TENANT, job_id) == before
        for _ in range(count):
            held = jobs.inference_budget(TENANT, job_id, 'worker', attempt, AT, 'call', 1)
        assert held['calls'] == (2 if attempt == 1 else 5)
        before = jobs.get(TENANT, job_id)
        with pytest.raises(StoreError, match='^conflict$'):
            jobs.inference_budget(TENANT, job_id, 'worker', attempt + 1, AT, 'call', 1)
        with pytest.raises(BudgetError, match='^batch_budget_invalid$'):
            jobs.inference_budget(TENANT, job_id, 'worker', attempt, AT,
                                  'start', dict(plan, units=2))
        assert jobs.get(TENANT, job_id) == before
        reset = dict(before)
        body = json.loads(reset['payload'])
        body['inference_budget']['calls'] = 0
        reset['payload'] = json.dumps(body)
        with pytest.raises(StoreError, match='^constraint$'):
            store.operational_transact(event(1832), lambda tx: tx.scoped(TENANT).put('jobs', reset))
        assert jobs.get(TENANT, job_id) == before
        if attempt == 2:
            with pytest.raises(BudgetError, match='^batch_budget_exhausted$'):
                jobs.inference_budget(TENANT, job_id, 'worker', attempt, AT, 'call', 1)
            with pytest.raises(BudgetError, match='^batch_budget_exhausted$'):
                jobs.inference_budget(TENANT, job_id, 'worker', attempt, AT, 'wait', 60)
            assert jobs.get(TENANT, job_id) == before
        jobs.fail(TENANT, job_id, 'worker', attempt, AT,
                  'provider_unavailable' if attempt == 1 else 'batch_budget_exhausted')
    assert jobs.claim(TENANT, 'worker', AT, lease_seconds=10) is None
    assert jobs.status(TENANT, job_id)['error_code'] == 'batch_budget_exhausted'
    assert jobs.status(TENANT, job_id)['inference_budget']['calls'] == 5
    # A pre-upgrade attempted row has no spending proof. It must not receive
    # the fresh allowance of an old queued, never-attempted row.
    legacy_id = str(UUID(int=1833))
    legacy = jobs.enqueue(TENANT, legacy_id, 'team', 'consolidation', {}, AT)
    body = json.loads(legacy['payload'])
    body.update(started_at=AT, last_seen_at=AT, last_clock_at=AT)
    legacy = dict(legacy, state='running', attempts=1, lease_term=1, lease_owner='worker',
                  lease_until='2026-11-02T20:00:10.000000Z', payload=json.dumps(body))
    store.operational_transact(event(1834), lambda tx: tx.scoped(TENANT).put('jobs', legacy))
    from hivemind_authority.consolidation_continuation import empty as empty_continuation
    forged = dict(legacy, payload=json.dumps(dict(body, continuation=empty_continuation())))
    with pytest.raises(StoreError, match='^constraint$'):
        store.operational_transact(event(1839), lambda tx: tx.scoped(TENANT).put('jobs', forged))
    from hivemind_authority.inference_budget import empty_budget
    for graft in (empty_budget(), dict(empty_budget(), **plan)):
        forged = dict(legacy, payload=json.dumps(dict(body, inference_budget=graft)))
        with pytest.raises(StoreError, match='^constraint$'):
            store.operational_transact(event(1835), lambda tx: tx.scoped(TENANT).put('jobs', forged))
    with pytest.raises(BudgetError, match='^batch_budget_invalid$'):
        jobs.inference_budget(TENANT, legacy_id, 'worker', 1, AT, 'start', plan)
    assert jobs.get(TENANT, legacy_id) == legacy
    jobs.fail(TENANT, legacy_id, 'worker', 1, AT, 'batch_budget_invalid')
    assert jobs.status(TENANT, legacy_id)['state'] == 'dead_letter'
    growing_id = str(UUID(int=1836))
    jobs.enqueue(TENANT, growing_id, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    sources = {'team/live/first.md': '1' * 64,
               **{f'team/live/source-{i}.md': '1' * 64 for i in range(99)}}
    growing_plan = dict(plan, units=101)  # One original batch plus 100 possible isolated notes.
    jobs.inference_budget(TENANT, growing_id, 'worker', 1, AT, 'start', growing_plan, sources=sources)
    jobs.inference_budget(TENANT, growing_id, 'worker', 1, AT, 'call', 1)
    jobs.inference_budget(TENANT, growing_id, 'worker', 1, AT, 'wait', 60)
    jobs.fail(TENANT, growing_id, 'worker', 1, AT, 'provider_unavailable')
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    # Repartitioning into 50 pairs + one single gives 151 units, but only
    # one source is new: old work cannot replenish the original allowance.
    expanded = dict(growing_plan, selection='b' * 64, units=151)
    grown_sources = sources | {'team/live/new.md': '2' * 64}
    for refused_sources in (sources, {'team/live/new.md': '2' * 64},
                            grown_sources | {'team/live/first.md': '3' * 64}):
        before = jobs.get(TENANT, growing_id)
        with pytest.raises(BudgetError, match='^batch_budget_invalid$'):
            jobs.inference_budget(TENANT, growing_id, 'worker', 2, AT, 'start', expanded,
                                  sources=refused_sources)
        assert jobs.get(TENANT, growing_id) == before
    forged = dict(before)
    payload = json.loads(forged['payload'])
    payload['inference_budget'].update(expanded)
    payload['inference_sources'] = grown_sources
    forged['payload'] = json.dumps(payload)
    with pytest.raises(StoreError, match='^constraint$'):
        store.operational_transact(event(1838), lambda tx: tx.scoped(TENANT).put('jobs', forged))
    held = jobs.inference_budget(TENANT, growing_id, 'worker', 2, AT, 'start', expanded,
                                 sources=grown_sources)
    assert held == dict(expanded, version=1, units=103, calls=1, wait_seconds=60)
    assert jobs.inference_budget(TENANT, growing_id, 'worker', 2, AT, 'call', 1)['calls'] == 2
    assert jobs.inference_budget(TENANT, growing_id, 'worker', 2, AT, 'start', expanded,
                                 sources=grown_sources) == dict(held, calls=2)
    assert 'inference_sources' not in jobs.status(TENANT, growing_id)
    forged = jobs.get(TENANT, growing_id)
    payload = json.loads(forged['payload'])
    payload['inference_sources'] = sources
    forged = dict(forged, payload=json.dumps(payload))
    with pytest.raises(StoreError, match='^constraint$'):
        store.operational_transact(event(1837), lambda tx: tx.scoped(TENANT).put('jobs', forged))
    assert store.verify_audit()


def test_durable_job_completion_requires_current_unexpired_lease(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(860), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=861))
    jobs.enqueue(TENANT, job_id, 'team', 'compaction', {'private': 'do-not-expose'}, AT)
    jobs.claim(TENANT, 'worker-a', AT, lease_seconds=10)
    now = '2026-11-02T20:00:11.000000Z'
    jobs.claim(TENANT, 'worker-b', now, lease_seconds=10)
    with pytest.raises(StoreError, match='^conflict$'):
        jobs.succeed(TENANT, job_id, 'worker-a', 1, now)
    complete = jobs.succeed(TENANT, job_id, 'worker-b', 2, now)
    assert complete['state'] == 'succeeded' and complete['lease_owner'] is None
    assert jobs.get(TENANT, job_id)['state'] == 'succeeded'
    assert jobs.get(OTHER, job_id) is None
    status = jobs.status(TENANT, job_id)
    assert status['state'] == 'succeeded' and status['job_id'] == job_id
    assert 'do-not-expose' not in json.dumps(status)
    assert jobs.status(OTHER, job_id) is None
    with pytest.raises(StoreError, match='^conflict$'):
        store.transact(TENANT, store.store_version, event(862, at_utc=now),
                       lambda tx: tx.put('jobs', dict(tx.get('jobs', (job_id,))) | {'state': 'queued'}))
    assert JobRepository(store).claim(TENANT, 'worker-c', now, lease_seconds=10) is None
    assert store.verify_audit()


def test_durable_job_success_clears_old_retry_diagnostic(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(863), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=864))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    jobs.fail(TENANT, job_id, 'worker', 1, AT, 'worker_failed',
              result={'status': 'error', 'failed_note': 1},
              diagnostic={'cause': 'provider_unavailable', 'phase': 'generation'})
    assert jobs.status(TENANT, job_id)['result'] == {'status': 'error', 'failed_note': 1}
    # CONS-1: the closed stop cause follows the same lifecycle as the error code.
    waiting = {'cause': 'provider_unavailable', 'category': 'transient', 'phase': 'generation'}
    assert jobs.status(TENANT, job_id)['diagnostic'] == waiting
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    assert jobs.status(TENANT, job_id)['diagnostic'] == waiting  # still the last observed stop
    jobs.record_consolidation_result(TENANT, job_id, 'worker', 2, AT,
                                     {'status': 'ok', 'notes_processed': 2})
    succeeded = jobs.succeed(TENANT, job_id, 'worker', 2, AT)
    assert jobs.status(TENANT, job_id)['error_code'] is None
    assert jobs.status(TENANT, job_id)['result'] is None
    assert 'diagnostic' not in jobs.status(TENANT, job_id) and 'diagnostic' not in succeeded['payload']
    # The same failure after a committed result is terminal and preserves counts.
    committed_job = str(UUID(int=865))
    jobs.enqueue(TENANT, committed_job, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    jobs.record_consolidation_result(TENANT, committed_job, 'worker', 1, AT,
                                     {'status': 'ok', 'notes_processed': 2, 'batches_completed': 1})
    jobs.fail(TENANT, committed_job, 'worker', 1, AT, 'worker_failed')
    committed = jobs.status(TENANT, committed_job)
    assert committed['state'] == 'dead_letter' and committed['error_code'] == 'consolidation_partial'
    assert committed['result']['notes_processed'] == 2
    assert committed['result']['auto_compaction']['recovery_required'] is True
    assert jobs.claim(TENANT, 'worker', AT, lease_seconds=10) is None
    # New fenced native jobs preserve the full MID success even if the
    # subsequent maintenance/checkpoint response is interrupted. The historical
    # no-proof oracle above stays unchanged.
    lease = jobs.acquire_worker('worker', AT, lease_seconds=60, quarantine_seconds=40)
    native_id = str(UUID(int=866))
    jobs.enqueue(TENANT, native_id, 'team', 'consolidation',
                 {'identity': {'space_id': 'team'}, 'selected': '', 'requested_by': 'reader'}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10, worker_term=lease['term'])
    jobs.record_consolidation_result(TENANT, native_id, 'worker', 1, AT,
                                     {'status': 'ok', 'notes_processed': 2, 'batches_completed': 1})
    jobs.fail(TENANT, native_id, 'worker', 1, AT, 'worker_failed',
              result={'status': 'partial', 'notes_processed': 0})
    native = jobs.status(TENANT, native_id)
    assert native['state'] == 'succeeded' and native['error_code'] is None
    assert native['result']['status'] == 'ok' and native['result']['notes_processed'] == 2
    assert native['result']['batches_completed'] == 1
    assert native['result']['auto_compaction']['recovery_required'] is True
    assert jobs.claim(TENANT, 'worker', AT, lease_seconds=10, worker_term=lease['term']) is None
    assert store.verify_audit()


@pytest.mark.parametrize('ending', ['claim_recovery', 'preserved_failure', 'worker_success', 'partial'])
def test_recorded_window_cursor_queues_its_follow_up_however_the_job_ends(store, ending):
    # #3722 (Codex round 1, finding 1). Extends
    # test_durable_job_success_clears_old_retry_diagnostic: a committed window
    # with more notes leads to exactly one queued follow-up on every path that
    # ends the job as succeeded, and to none on a partial end.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(870), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=870))
    work = {'identity': {'space_id': 'team'}, 'selected': 'agent', 'requested_by': 'agent'}
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', work, AT)
    lease = jobs.acquire_worker('worker', AT, lease_seconds=60, quarantine_seconds=40)
    native = ending != 'partial'
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10, **({'worker_term': lease['term']} if native else {}))
    cursor = 'team/live/20261103T110000_agent_observation_x.md'
    result = {'status': 'ok', 'notes_processed': 480, 'batches_completed': 160, 'continue_after': cursor}
    jobs.record_consolidation_result(TENANT, job_id, 'worker', 1, AT, result)
    with pytest.raises(StoreError, match='^input$'):
        jobs.record_consolidation_result(TENANT, job_id, 'worker', 1, AT,
                                         dict(result, continue_after='other/live/x.md'))
    later = '2026-11-02T20:00:30.000000Z'
    if ending == 'claim_recovery':
        # The worker stopped inside the maintenance window, after the checkpoint.
        follow_up = jobs.claim(TENANT, 'worker', later, lease_seconds=10, worker_term=lease['term'])
    elif ending == 'preserved_failure':
        jobs.fail(TENANT, job_id, 'worker', 1, AT, 'worker_failed', result={'status': 'partial', 'notes_processed': 0})
        follow_up = None
    elif ending == 'worker_success':
        jobs.succeed(TENANT, job_id, 'worker', 1, AT, {key: value for key, value in result.items()
                                                       if key != 'continue_after'})
        follow_up = None
    else:
        jobs.fail(TENANT, job_id, 'worker', 1, AT, 'worker_failed')
        follow_up = None
    status = jobs.status(TENANT, job_id)
    queued = [row for row in store.read(TENANT, lambda q: q.scan('jobs')) if row['state'] == 'queued']
    if not native:
        assert status['state'] == 'dead_letter' and 'follow_up_job_id' not in status['result'] and queued == []
        return
    assert status['state'] == 'succeeded' and len(queued) == 1, (status, queued)
    assert status['result']['follow_up_job_id'] == queued[0]['job_id']
    body = json.loads(queued[0]['payload'])
    assert body['work'] == dict(work, after=cursor) and body['continues'] == job_id
    assert 'continue_after' not in json.loads(jobs.get(TENANT, job_id)['payload'])
    if follow_up is not None:
        assert follow_up['job_id'] == queued[0]['job_id']  # the same claim takes the follow-up
    assert store.verify_audit()


@pytest.mark.parametrize("processed", [0, 1])
def test_durable_consolidation_retains_only_closed_quarantine_counts(store, processed):
    from hivemind_authority.jobs import JobRepository

    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(865), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=865))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    result = dict(status='ok', notes_processed=processed,
                  quarantined_notes={'journal_source_capacity': 1, 'context_source_capacity': True,
                                     'untrusted_key': 4})
    if processed:
        jobs.record_consolidation_result(TENANT, job_id, 'worker', 1, AT, result)
        checkpoint = jobs.status(TENANT, job_id)
        assert checkpoint['result']['quarantined_notes'] == {'journal_source_capacity': 1}
    jobs.succeed(TENANT, job_id, 'worker', 1, AT, result)

    terminal = jobs.status(TENANT, job_id)
    assert terminal['state'] == 'succeeded'
    assert terminal['result']['notes_processed'] == processed
    assert terminal['result']['quarantined_notes'] == {'journal_source_capacity': 1}


def test_durable_job_stop_diagnostic_stays_outside_the_result_contract(store):
    # Search: test_durable_jobs_heartbeat_fencing_and_bounded_retries pins three
    # attempts and test_durable_job_success_clears_old_retry_diagnostic the error
    # code lifecycle. Neither observes a closed cause, nor that the row keeps
    # the result/error vocabulary an older reader validates (CONS-1).
    from hivemind_authority.jobs import JOB_ERROR_CODES, JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(866), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=867))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    # The budget is an explicit new observation; diagnostics keep their own contract.
    budget = dict(version=1, selection=None, units=0, transient_retries=0, calls=0, wait_seconds=0)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    plain = jobs.fail(TENANT, job_id, 'worker', 1, AT, 'batch_llm_failed',
                      result={'status': 'error', 'failure_reason': 'batch_llm_failed'})
    assert plain['state'] == 'queued' and 'diagnostic' not in json.loads(plain['payload'])
    assert jobs.status(TENANT, job_id) == dict(
        job_id=job_id, space_id='team', kind='consolidation', state='queued', attempts=1, created_at=AT,
        started_at=AT, finished_at=None, error_code='batch_llm_failed',
        result={'status': 'error', 'failure_reason': 'batch_llm_failed'}, inference_budget=budget)
    # The declared category is never trusted: a transient cause stays retryable.
    stop = {'cause': 'provider_timeout', 'category': 'permanent', 'phase': 'generation',
            'attempts': {'generation': 4, 'correction': 0, 'transient_retry': 3},
            'acquired': {'notes': 2, 'batches': 1}, 'remaining': {'notes': 5, 'batches': 2}}
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    failed = jobs.fail(TENANT, job_id, 'worker', 2, AT, 'batch_llm_failed', diagnostic=stop,
                       result={'status': 'error', 'failure_reason': 'batch_llm_failed', 'notes_processed': 2,
                               'diagnostic': stop, 'message': 'private provider text'})
    assert failed['state'] == 'queued' and failed['attempts'] == 2
    body = json.loads(failed['payload'])
    assert body['diagnostic'] == stop | {'category': 'transient'}
    # The result keeps its earlier closed form and the error code its closed set.
    assert body['result'] == {'status': 'error', 'failure_reason': 'batch_llm_failed', 'notes_processed': 2}
    assert body['error_code'] == 'batch_llm_failed' and body['error_code'] in JOB_ERROR_CODES
    assert JOB_ERROR_CODES == {
        'batch_llm_failed', 'batch_prompt_failed', 'batch_write_failed', 'batch_refresh_failed',
        'batch_finalization_failed', 'batch_budget_exhausted', 'batch_budget_invalid',
        'gc_reviewed_set_changed', 'eligible_set_proposal_required',
        'provider_unavailable', 'inference_timeout', 'storage_unavailable', 'worker_failed', 'lease_expired',
        'consolidation_partial', 'compaction_partial', 'gc_partial'}
    assert set(body) == {'created_at', 'work', 'started_at', 'last_seen_at', 'last_clock_at',
                         'error_code', 'result', 'diagnostic', 'inference_budget'}
    assert body['inference_budget'] == budget
    status = jobs.status(TENANT, job_id)
    assert status['diagnostic'] == stop | {'category': 'transient'} and status['result'] == body['result']
    assert 'private provider text' not in failed['payload'] and 'private provider text' not in json.dumps(status)
    # An unrecognized cause is dropped whole: it neither stops the job nor leaks.
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    last = jobs.fail(TENANT, job_id, 'worker', 3, AT, 'worker_failed',
                     diagnostic={'cause': 'private provider text', 'phase': 'generation'})
    assert last['state'] == 'dead_letter' and last['attempts'] == 3
    assert 'diagnostic' not in json.loads(last['payload']) and 'diagnostic' not in jobs.status(TENANT, job_id)
    assert 'private provider text' not in last['payload']
    assert store.verify_audit()


@pytest.mark.parametrize('stop, state', [
    ({'cause': 'metadata_invalid', 'phase': 'preflight'}, 'dead_letter'),
    ({'cause': 'capacity_exceeded', 'phase': 'collection'}, 'dead_letter'),
    ({'cause': 'journal_selection_required', 'phase': 'journal'}, 'dead_letter'),
    ({'cause': 'batch_budget_invalid', 'phase': 'generation'}, 'dead_letter'),
    ({'cause': 'batch_budget_exhausted', 'phase': 'generation'}, 'dead_letter'),
    ({'cause': 'provider_auth', 'phase': 'generation'}, 'dead_letter'),
    # Declaring a permanent cause transient does not buy another attempt.
    ({'cause': 'context_window_exhausted', 'category': 'transient', 'phase': 'generation'}, 'dead_letter'),
    # Not proven repeatable: the bounded retry policy is unchanged.
    ({'cause': 'provider_rate_limited', 'phase': 'generation'}, 'queued'),
    ({'cause': 'model_invalid_json', 'phase': 'generation'}, 'queued'),
    ({'cause': 'authority_refused', 'phase': 'admission'}, 'queued'),
    ({'cause': 'write_capacity_exceeded', 'phase': 'persistence'}, 'queued'),
    ({'cause': 'unknown', 'category': 'permanent', 'phase': 'generation'}, 'queued'),
    ({'cause': 'effect_unsettled', 'phase': 'settlement'}, 'queued'),
    # A permanent cause with one malformed field is not a recognized cause.
    ({'cause': 'metadata_invalid', 'phase': 'preflight', 'attempts': {'generation': True}}, 'queued'),
    ({'cause': 'metadata_invalid', 'phase': 'preflight', 'detail': 'private text'}, 'queued'),
])
def test_durable_job_recognized_permanent_cause_is_not_run_again(store, stop, state):
    # Search: the bounded-retry witness above only knows the three-attempt rule.
    # New oracle (CONS-1): the first failure is terminal only for a cause proven
    # deterministic, decided from the closed table and never from the input.
    from hivemind_authority.job_diagnostics import CAUSES, safe_diagnostic
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(868), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=869))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    failed = jobs.fail(TENANT, job_id, 'worker', 1, AT, 'worker_failed', diagnostic=stop,
                       result={'status': 'error', 'notes_processed': 0})
    assert failed['state'] == state and failed['attempts'] == 1
    status = jobs.status(TENANT, job_id)
    assert status['error_code'] == 'worker_failed' and status['result'] == {'status': 'error', 'notes_processed': 0}
    expected = safe_diagnostic(stop)
    assert status.get('diagnostic') == expected
    if expected is not None:
        assert expected['category'] == CAUSES[stop['cause']]
        assert (expected['category'] == 'permanent') == (state == 'dead_letter')
    assert 'private text' not in failed['payload']
    claimed = jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    if state == 'dead_letter':
        assert claimed is None and status['finished_at'] == AT
    else:
        assert claimed['attempts'] == 2 and claimed['job_id'] == job_id
    assert store.verify_audit()


def test_durable_job_diagnostic_never_admits_or_survives_a_store_decided_end(store):
    # Search: no existing witness covers a stored diagnostic at claim time.
    # New oracle (CONS-1): a diagnostic is never read to lease a job, and a
    # terminal state the store decides itself drops the earlier attempt's cause.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(872), lambda tx: tx.put('spaces', space))
    jobs, exhausted, interrupted = JobRepository(store), str(UUID(int=873)), str(UUID(int=874))
    waiting = {'cause': 'provider_timeout', 'category': 'transient', 'phase': 'generation'}
    jobs.enqueue(TENANT, exhausted, 'team', 'consolidation', {}, AT)
    for attempt in (1, 2, 3):
        jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
        failed = jobs.fail(TENANT, exhausted, 'worker', attempt, AT, 'batch_llm_failed', diagnostic=waiting)
    # Exhausted on a transient cause: the description stays, the job does not come back.
    assert failed['state'] == 'dead_letter' and jobs.status(TENANT, exhausted)['diagnostic'] == waiting
    assert jobs.claim(TENANT, 'worker', AT, lease_seconds=10) is None
    jobs.enqueue(TENANT, interrupted, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    jobs.fail(TENANT, interrupted, 'worker', 1, AT, 'batch_llm_failed', diagnostic=waiting)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    assert jobs.status(TENANT, interrupted)['diagnostic'] == waiting
    # The second attempt's worker stops: the store closes the job as interrupted.
    later = '2026-11-02T20:00:11.000000Z'
    assert jobs.claim(TENANT, 'other', later, lease_seconds=10) is None
    status = jobs.status(TENANT, interrupted)
    assert status['state'] == 'dead_letter' and status['error_code'] == 'lease_expired'
    assert 'diagnostic' not in status and 'diagnostic' not in jobs.get(TENANT, interrupted)['payload']
    assert store.verify_audit()


def test_durable_job_malformed_stored_diagnostic_never_breaks_the_read(store):
    # Search: project() already tolerates malformed note_author_refs; this is
    # the same rule for the new optional key, which no existing case writes.
    from hivemind_authority import jobs as jobs_module
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(875), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=876))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    def store_raw(stored):
        # White box: write the key as a foreign or damaged writer would.
        def write(row, _pending, _now):
            body = json.loads(row['payload'])
            body['diagnostic'] = stored
            return dict(row) | {'payload': json.dumps(body, sort_keys=True, separators=(',', ':'))}
        token = jobs_module._RAW_CLOCK.set(AT)
        try:
            jobs._owned_change(TENANT, job_id, 'worker', 1, AT, 'job.progress', write)
        finally:
            jobs_module._RAW_CLOCK.reset(token)
    for stored in ({'cause': 'private provider text', 'category': 'transient', 'phase': 'generation'},
                   'private provider text', ['provider_auth']):
        store_raw(stored)
        assert json.loads(jobs.get(TENANT, job_id)['payload'])['diagnostic'] == stored
        status = jobs.status(TENANT, job_id)
        assert status['state'] == 'running' and 'diagnostic' not in status
        assert 'private provider text' not in json.dumps(status)
    # A stored category that this reader's table contradicts is recomputed.
    store_raw({'cause': 'metadata_invalid', 'category': 'transient', 'phase': 'preflight'})
    assert jobs.status(TENANT, job_id)['diagnostic'] == {
        'cause': 'metadata_invalid', 'category': 'permanent', 'phase': 'preflight'}


@pytest.mark.asyncio
@pytest.mark.parametrize('failure, phase, runs, expected', [
    (('control', 'control_capacity'), 'collection', 1,
     {'cause': 'capacity_exceeded', 'category': 'permanent', 'phase': 'collection'}),
    # The same code met while writing depends on the generated plan.
    (('control', 'control_capacity'), None, 3,
     {'cause': 'write_capacity_exceeded', 'category': 'unknown', 'phase': 'unknown'}),
    # A fixed denial that can also hide a store failure keeps the bounded policy.
    (('control', 'control_authority'), 'admission', 3,
     {'cause': 'authority_refused', 'category': 'unknown', 'phase': 'admission'}),
    (('journal', 'journal_selection_required'), 'journal', 1,
     {'cause': 'journal_selection_required', 'category': 'permanent', 'phase': 'journal'}),
    (('journal', 'journal_capacity'), 'journal', 3,
     {'cause': 'journal_refused', 'category': 'unknown', 'phase': 'journal'}),
    (('pending', 'write_pending'), None, 3,
     {'cause': 'effect_unsettled', 'category': 'intervention', 'phase': 'unknown'}),
    # Only fixed-code classes are read: the same text elsewhere is no cause.
    (('runtime', 'control_capacity'), 'collection', 3, None),
    (('runtime', 'sensitive provider details'), None, 3, None),
])
async def test_worker_classifies_only_fixed_code_refusals(store, monkeypatch, failure, phase, runs, expected):
    # Search: test_worker_retries_then_retains_sanitized_dead_letter (SQLite
    # only) proves three sanitized attempts for an arbitrary exception. New
    # oracle (CONS-1): a fixed-code refusal keeps a closed cause and phase, and
    # only a deterministic one ends the job after a single run.
    import asyncio
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.auth_mid import WritePending
    from live_mem.core.consolidation_journal import JournalError
    from live_mem.core.control_errors import ControlError
    from live_mem.core.stop_diagnostics import exception_diagnostic, tag_phase
    from live_mem.worker import JobWorker
    if isinstance(store, FakeAuthority):
        async def inline(function, *args, **kwargs):
            return function(*args, **kwargs)
        monkeypatch.setattr(asyncio, 'to_thread', inline)
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(877), lambda tx: tx.put('spaces', space))
    jobs, job_id, seen = JobRepository(store), str(UUID(int=878)), []
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    kind, code = failure
    async def refuse(job):
        seen.append(job['lease_term'])
        error = {'control': ControlError, 'journal': JournalError, 'runtime': RuntimeError}.get(kind)
        error = WritePending() if kind == 'pending' else error(code)
        raise tag_phase(error, phase) if phase else error
    worker = JobWorker(jobs, {'consolidation': refuse}, owner='worker', clock=lambda: AT,
                       diagnose=exception_diagnostic)
    outcomes = [await worker.run_once(TENANT) for _ in range(3)]
    assert outcomes == ['failed'] * runs + ['idle'] * (3 - runs) and seen == list(range(1, runs + 1))
    assert await worker.run_once(TENANT) == 'idle'
    status = jobs.status(TENANT, job_id)
    assert status['state'] == 'dead_letter' and status['attempts'] == runs
    assert status['error_code'] == 'worker_failed' and status['result'] is None
    assert status.get('diagnostic') == expected
    payload = jobs.get(TENANT, job_id)['payload']
    assert 'sensitive provider details' not in payload
    if kind == 'runtime':
        assert code not in payload and 'diagnostic' not in json.loads(payload)
    assert store.verify_audit()


@pytest.mark.asyncio
async def test_worker_names_the_unsettled_effect_that_keeps_a_job_open(store, monkeypatch):
    # Search: test_durable_job_reclaim_blocks_new_effect_until_evidence_settles
    # proves the terminal write is refused. New oracle (CONS-1): the owning
    # worker records why the row stays running, and nothing else changes.
    import asyncio
    from hivemind_authority.jobs import JobOwnershipConflict, JobRepository
    from live_mem.worker import JobWorker
    if isinstance(store, FakeAuthority):
        async def inline(function, *args, **kwargs):
            return function(*args, **kwargs)
        monkeypatch.setattr(asyncio, 'to_thread', inline)
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(879), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=880))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    lease = jobs.acquire_worker('worker', AT, lease_seconds=30, quarantine_seconds=40)
    async def leave_effect(job):
        # A worker effect that was attempted for this job and never settled.
        settles = str(UUID(int=881))
        fence = (job['job_id'], job['lease_term'], 'worker', lease['term'])
        attempted = event(882, action='mid.write', outcome='attempted', detail=json.dumps(
            {'settles_event_id': settles} | dict(zip(('job_id', 'job_term', 'worker_id', 'worker_term'), fence)),
            sort_keys=True, separators=(',', ':')))
        store.append_audit(replace(attempted, event_id=str(uuid5(UUID(settles), 'attempted'))), fence=fence)
        return {'status': 'partial', 'notes_processed': 1,
                'diagnostic': {'cause': 'storage_failed', 'phase': 'persistence'}}
    worker = JobWorker(jobs, {'consolidation': leave_effect}, owner='worker', clock=lambda: AT)
    with pytest.raises(JobOwnershipConflict) as refused:
        await worker.run_once(TENANT)
    assert refused.value.reason == 'effect_unsettled'
    row, status = jobs.get(TENANT, job_id), jobs.status(TENANT, job_id)
    assert row['state'] == 'running' and row['lease_owner'] == 'worker' and row['attempts'] == 1
    assert status['error_code'] is None and status['result'] is None
    assert status['diagnostic'] == {'cause': 'effect_unsettled', 'category': 'intervention', 'phase': 'settlement'}
    # Only an intervention cause can be recorded on a job that stays open.
    for refused_stop in ({'cause': 'provider_timeout', 'phase': 'generation'},
                         {'cause': 'metadata_invalid', 'phase': 'preflight'},
                         {'cause': 'private provider text', 'phase': 'settlement'}):
        with pytest.raises(StoreError, match='^input$'):
            jobs.hold(TENANT, job_id, 'worker', 1, AT, refused_stop)
    with pytest.raises(StoreError, match='^conflict$'):
        jobs.hold(TENANT, job_id, 'worker', 2, AT, {'cause': 'effect_unsettled', 'phase': 'settlement'})
    assert jobs.get(TENANT, job_id)['payload'] == row['payload']


def test_durable_job_heartbeat_refuses_clock_regression(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(870), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=871))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    store.append_audit(event(872, at_utc='2026-11-02T20:00:11.000000Z'))
    with pytest.raises(StoreError, match='^conflict$'):
        jobs.heartbeat(TENANT, job_id, 'worker', 1, AT, lease_seconds=30)
    row = store.read(TENANT, lambda q: q.get('jobs', (job_id,)))
    assert row['lease_until'] == '2026-11-02T20:00:10.000000Z'
    assert store.verify_audit()


def test_job_resamples_clock_when_a_concurrent_audit_wins(store):
    # Search: the existing regression witness uses a genuinely stale clock;
    # this covers a newer API audit arriving after the worker sampled time.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(875), lambda tx: tx.put('spaces', space))
    later = '2026-11-02T20:00:00.000001Z'
    jobs = JobRepository(store, clock=lambda: later)
    jobs.acquire_worker('worker', AT, lease_seconds=30, quarantine_seconds=40)
    jobs.enqueue(TENANT, 'race-clock', 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=20)
    store.append_audit(event(876, at_utc=later))
    assert jobs.heartbeat_worker('worker', 1, AT, lease_seconds=30)['lease_until'] > later
    assert jobs.heartbeat(TENANT, 'race-clock', 'worker', 1, AT, lease_seconds=20)['lease_until'] > later
    assert jobs.succeed(TENANT, 'race-clock', 'worker', 1, later)['state'] == 'succeeded'
    jobs.clock = lambda: '2026-11-02T19:59:59.999999Z'
    with pytest.raises(StoreError, match='^conflict$'):
        jobs.heartbeat_worker('worker', 1, '2026-11-02T19:59:59.999999Z', lease_seconds=30)
    assert store.verify_audit()


def test_foreign_clock_lead_does_not_stop_worker_and_own_regression_is_refused(store, monkeypatch):
    # Search: test_job_resamples_clock_when_a_concurrent_audit_wins assumes the
    # second sample reaches the audit; this keeps the foreign clock ahead.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(877), lambda tx: tx.put('spaces', space))
    own = '2026-11-02T20:00:00.001000Z'
    ahead = '2026-11-02T20:00:00.200000Z'
    jobs = JobRepository(store, clock=lambda: own)
    jobs.acquire_worker('worker', AT, lease_seconds=30, quarantine_seconds=40)
    jobs.enqueue(TENANT, 'clock-ahead', 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=20)
    store.append_audit(event(878, at_utc=ahead))
    original = store.operational_transact
    from itertools import count
    counter = count(880)
    def with_foreign_audit(audit, command):
        store.append_audit(event(next(counter), at_utc=ahead))
        return original(audit, command)
    monkeypatch.setattr(store, 'operational_transact', with_foreign_audit)
    assert jobs.heartbeat_worker('worker', 1, own, lease_seconds=30)['lease_until'] > ahead
    assert jobs.heartbeat(TENANT, 'clock-ahead', 'worker', 1, own, lease_seconds=20)['lease_until'] > ahead
    def forge_clock(tx):
        row = dict(tx.get('jobs', ('clock-ahead',)))
        body = json.loads(row['payload'])
        body['last_clock_at'] = AT
        row['payload'] = json.dumps(body, sort_keys=True, separators=(',', ':'))
        tx.put('jobs', row)
    with pytest.raises(StoreError):
        store.transact(TENANT, store.store_version, event(879), forge_clock)
    # A claim sample can precede a concurrent successful heartbeat. Refreshing
    # that stale sample must not falsely report lease loss.
    assert jobs.claim(TENANT, 'worker', AT, lease_seconds=20, worker_term=1) is None
    previous = '2026-11-02T20:00:00.000500Z'
    jobs.clock = lambda: previous
    with pytest.raises(StoreError, match='^conflict$'):
        jobs.heartbeat_worker('worker', 1, previous, lease_seconds=30)
    reopened = JobRepository(store, clock=lambda: previous)
    with pytest.raises(StoreError, match='^conflict$'):
        reopened.heartbeat_worker('worker', 1, previous, lease_seconds=30)
    with pytest.raises(StoreError, match='^lease_lost$'):
        jobs.check_worker('worker', 1, previous)
    with pytest.raises(StoreError, match='^lease_lost$'):
        jobs.claim(TENANT, 'worker', previous, lease_seconds=20, worker_term=1)
    jobs.clock = lambda: own
    jobs.check_worker('worker', 1, own)
    jobs.clock = lambda: previous
    with pytest.raises(StoreError, match='^conflict$'):
        jobs.succeed(TENANT, 'clock-ahead', 'worker', 1, previous)
    jobs.clock = lambda: own
    assert jobs.succeed(TENANT, 'clock-ahead', 'worker', 1, own)['state'] == 'succeeded'
    admitted = jobs.enqueue(TENANT, 'clock-ahead-enqueue', 'team', 'consolidation', {}, own)
    assert jobs.status(TENANT, admitted['job_id'])['created_at'] == ahead
    assert store.verify_audit()


def test_durable_job_refuses_time_before_unjournaled_claim(store):
    # Search: test_durable_job_heartbeat_refuses_clock_regression covers an
    # advanced audit tail; claims now have no audit event and need their own guard.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(873), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, 'clock-job', 'team', 'consolidation', {}, AT)
    later = '2026-11-02T20:00:10.000000Z'
    jobs.claim(TENANT, 'worker', later, lease_seconds=20)
    for action in (lambda: jobs.heartbeat(TENANT, 'clock-job', 'worker', 1, AT, lease_seconds=20),
                   lambda: jobs.succeed(TENANT, 'clock-job', 'worker', 1, AT)):
        with pytest.raises(StoreError, match='^conflict$'):
            action()
    assert jobs.status(TENANT, 'clock-job')['state'] == 'running'
    assert jobs.succeed(TENANT, 'clock-job', 'worker', 1, later)['state'] == 'succeeded'


@pytest.mark.parametrize('silent', [False, True])
def test_operational_job_audit_failure_rolls_back_admission_and_dead_letter(store, monkeypatch, silent):
    # Search: test_writer_failure_and_missing_audit_are_atomic covers ordinary
    # policy writes only; operational events use a distinct transaction path.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(837), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), 'atomic-job'
    original = store._append
    def fail(*_args):
        if not silent:
            raise StoreError('audit')
    monkeypatch.setattr(store, '_append', fail)
    with pytest.raises(StoreError, match='^audit$'):
        jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    assert jobs.get(TENANT, job_id) is None and store.store_version == 2
    monkeypatch.setattr(store, '_append', original)
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    for term in (1, 2):
        jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
        assert jobs.fail(TENANT, job_id, 'worker', term, AT, 'worker_failed')['state'] == 'queued'
    jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
    monkeypatch.setattr(store, '_append', fail)
    with pytest.raises(StoreError, match='^audit$'):
        jobs.fail(TENANT, job_id, 'worker', 3, AT, 'worker_failed')
    assert jobs.get(TENANT, job_id)['state'] == 'running' and store.store_version == 2
    monkeypatch.setattr(store, '_append', original)
    assert jobs.fail(TENANT, job_id, 'worker', 3, AT, 'worker_failed')['state'] == 'dead_letter'
    assert store.verify_audit()


@pytest.mark.parametrize('kind', ['consolidation', 'compaction'])
def test_durable_jobs_repeated_expired_leases_end_in_dead_letter(store, kind):
    # Search: this existing reclaim witness covers a job with no attempted
    # effect; extend it to compaction so crash safety does not prevent retries.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(835), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=836))
    jobs.enqueue(TENANT, job_id, 'team', kind, {}, AT)
    claim_times = (0,) if kind == 'consolidation' else (0, 11, 22)
    for second in claim_times:
        now = f'2026-11-02T20:00:{second:02d}.000000Z'
        assert jobs.claim(TENANT, 'worker', now, lease_seconds=10)['job_id'] == job_id
    expiry = '2026-11-02T20:00:11.000000Z' if kind == 'consolidation' else '2026-11-02T20:00:33.000000Z'
    assert jobs.claim(TENANT, 'worker', expiry, lease_seconds=10) is None
    row = store.read(TENANT, lambda q: q.get('jobs', (job_id,)))
    assert row['state'] == 'dead_letter' and row['attempts'] == len(claim_times)
    assert json.loads(row['payload'])['error_code'] == 'lease_expired'
    last = store.read(None, lambda q: q.audit_event(q.audit_tail()['event_id']))
    assert (last['seq'], last['action'], last['target_id']) == (4, 'job.dead_letter', job_id)
    assert store.store_version == 2 and store.verify_audit()


def test_durable_job_reclaim_blocks_new_effect_until_evidence_settles(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(850), lambda tx: tx.put('spaces', space))
    jobs, job_id = JobRepository(store), str(UUID(int=851))
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker-a', AT, lease_seconds=10)
    committed_id = str(UUID(int=852))
    detail = json.dumps({'settles_event_id': committed_id}, sort_keys=True, separators=(',', ':'))
    attempted = event(853, action='mid.write', outcome='attempted', detail=detail)
    attempted = replace(attempted, event_id=str(uuid5(UUID(committed_id), 'attempted')))
    store.append_audit(attempted, fence=(job_id, 1))
    # The heartbeat no longer counts pending effects (#3162). The space-wide
    # count it used to run proves the attempt is pending before the reclaim.
    assert store.read(None, lambda q: q.audit_count(
        None, 'team', '1970-01-01T00:00:00.000000Z', outcomes=('attempted', 'uncertain'),
        unsettled_only=True))[0] == 1
    active = jobs.heartbeat(TENANT, job_id, 'worker-a', 1, AT, lease_seconds=10)
    assert 'recovery_required' not in active and active['attempts'] == 1
    now = '2026-11-02T20:00:11.000000Z'
    reclaimed = jobs.claim(TENANT, 'worker-b', now, lease_seconds=20)
    assert reclaimed is None
    assert jobs.get(TENANT, job_id)['lease_term'] == 1
    second_id = str(UUID(int=854))
    second = event(855, action='mid.write', outcome='attempted',
                   detail=json.dumps({'settles_event_id': second_id}, separators=(',', ':')))
    second = replace(second, event_id=str(uuid5(UUID(second_id), 'attempted')), at_utc=now)
    with pytest.raises(StoreError, match='^lease_lost$'):
        store.append_audit(second, fence=(job_id, 1))
    with pytest.raises(StoreError, match='^conflict$'):
        jobs.fail(TENANT, job_id, 'worker-b', 2, now, 'worker_failed')
    committed = replace(attempted, event_id=committed_id, outcome='committed', at_utc=now,
                        detail=json.dumps({k: v for k, v in json.loads(attempted.detail).items()
                                           if k != 'settles_event_id'}, sort_keys=True, separators=(',', ':')))
    store.append_audit(committed)  # Legacy two-field fence has no worker identity.
    assert jobs.claim(TENANT, 'worker-b', now, lease_seconds=20) is None
    row = jobs.get(TENANT, job_id)
    assert row['state'] == 'dead_letter' and row['lease_term'] == row['attempts'] == 1
    assert store.verify_audit()


@pytest.mark.asyncio
async def test_worker_defers_only_blocked_space_and_completes_with_foreign_effect(store, monkeypatch):
    # Search: test_worker_never_invokes_handler_before_pending_effect_settles
    # covers one space; this exercises another space and an API effect arriving
    # after a different job has already started.
    import json
    from dataclasses import replace
    from uuid import UUID, uuid4, uuid5
    from hivemind_authority.jobs import JobRepository
    from live_mem.worker import JobWorker
    from tests import test_authority_fake as c
    if isinstance(store, FakeAuthority):
        import asyncio
        async def inline(fn, *args, **kwargs):
            return fn(*args, **kwargs)
        monkeypatch.setattr(asyncio, 'to_thread', inline)
    def spaces(tx):
        for name in ('team', 'other'):
            tx.put('spaces', dict(space_id=name, tenant_id=c.TENANT, owner_user_id=None, kind='common',
                   created_at=c.AT, status_changed_at=c.AT, retired_at=None, status='active'))
    store.transact(c.TENANT, 1, c.event(895), spaces)
    jobs = JobRepository(store)
    jobs.enqueue(c.TENANT, 'blocked', 'team', 'consolidation', {}, c.AT)
    jobs.enqueue(c.TENANT, 'independent', 'other', 'consolidation', {}, c.AT)
    def api_attempt(space, n):
        parent = str(uuid4())
        item = c.event(n, action='mid.write', outcome='attempted', target_id=f'{space}/bank/a.md',
                       detail=json.dumps({'settles_event_id': parent}, separators=(',', ':')))
        store.append_audit(replace(item, event_id=str(uuid5(UUID(parent), 'attempted'))))
    api_attempt('team', 896)
    seen = []
    async def handle(job):
        seen.append(job['job_id'])
        api_attempt('other', 897)
        return {'status': 'ok'}
    worker = JobWorker(jobs, {'consolidation': handle}, owner='worker', clock=lambda: c.AT)
    assert await worker.run_once(c.TENANT) == 'succeeded'
    assert seen == ['independent']
    assert jobs.status(c.TENANT, 'blocked')['state'] == 'queued'
    assert jobs.status(c.TENANT, 'independent')['state'] == 'succeeded'
    assert await worker.run_once(c.TENANT) == 'idle'
    assert store.verify_audit()



@pytest.mark.asyncio
@pytest.mark.parametrize('blocker', ['held', 'core'])
async def test_dispatcher_backs_off_a_space_blocked_by_an_unsettled_effect(store, monkeypatch, blocker):
    # Search (#3168): `rg -n "_dispatch\(|run_worker\(|next_job|unsettled" tests/`.
    # Closest: test_worker_defers_only_blocked_space_and_completes_with_foreign_effect
    # and test_worker_names_the_unsettled_effect_that_keeps_a_job_open (run_once:
    # one claim per call, no dispatcher pass), and
    # test_durable_worker_dispatches_independent_space_lanes (dispatcher lanes, a
    # space held only by its FIFO, no unsettled effect). Gap: the claim writer
    # transactions the dispatcher opens per pass for a space blocked by an
    # unsettled effect, and its return once the effect is settled.
    # `held`: a running job held by its own unsettled write, lease expired, with a
    # queued successor. `core`: a queued job behind a bare Core attempt. Space
    # `gone` of the other tenant is blocked by a Core attempt throughout.
    import asyncio
    from datetime import datetime, timedelta
    from types import SimpleNamespace
    from hivemind_authority.jobs import JobRepository
    from live_mem import worker as module

    def at(seconds):
        moment = datetime.fromisoformat(AT) + timedelta(seconds=seconds)
        return moment.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    clock = [AT]
    def spaces(tx):
        for name in ('team', 'other', 'third'):
            tx.put('spaces', dict(space_id=name, tenant_id=TENANT, owner_user_id=None, kind='common',
                   created_at=AT, status_changed_at=AT, retired_at=None, status='active'))
    store.transact(TENANT, 1, event(910), spaces)
    store.transact(None, store.store_version, event(913), lambda tx: tx.scoped(OTHER).put('spaces', dict(
        space_id='gone', tenant_id=OTHER, owner_user_id=None, kind='common', created_at=AT,
        status_changed_at=AT, retired_at=None, status='active')))
    jobs = JobRepository(store, clock=lambda: clock[0])
    settles = str(UUID(int=911))
    if blocker == 'held':
        jobs.enqueue(TENANT, 'held', 'team', 'consolidation', {}, AT)
        assert jobs.claim(TENANT, 'old', AT, lease_seconds=10)['job_id'] == 'held'
        fence = ('held', 1)  # The job's own write, as in the reclaim test above.
    else:
        fence = None
    detail = {'settles_event_id': settles}
    attempted = replace(event(912, action='mid.write', outcome='attempted',
                              detail=json.dumps(detail, sort_keys=True, separators=(',', ':'))),
                        event_id=str(uuid5(UUID(settles), 'attempted')))
    store.append_audit(attempted, fence=fence)
    if blocker == 'held':
        jobs.hold(TENANT, 'held', 'old', 1, AT, {'cause': 'effect_unsettled', 'phase': 'settlement'})
    jobs.enqueue(TENANT, 'waiting', 'team', 'consolidation', {}, AT)
    jobs.enqueue(TENANT, 'independent', 'other', 'consolidation', {}, AT)
    store.append_audit(replace(event(914, action='mid.write', outcome='attempted', target_id='gone/bank/a.md',
                                     detail=json.dumps({'settles_event_id': str(UUID(int=915))})),
                               event_id=str(uuid5(UUID(int=915), 'attempted'))))
    jobs.enqueue(OTHER, 'gone-job', 'gone', 'consolidation', {}, AT)
    blocked = 'held' if blocker == 'held' else 'waiting'
    clock[0] = at(11)  # Past the held job's 10 s lease.

    claims, seen, recorded = [], [], []
    passes = [0]
    claim = jobs.claim
    def counted(tenant, owner, now, **kwargs):
        row = claim(tenant, owner, now, **kwargs)
        claims.append((passes[0], kwargs['candidate'][0], row is not None))
        return row
    jobs.claim = counted
    backoff = getattr(module, '_ClaimBackoff', None)
    if backoff is not None:
        class Recording(backoff):
            def __init__(self):
                super().__init__()
                recorded.append(self)
        monkeypatch.setattr(module, '_ClaimBackoff', Recording)
    async def handle(job):
        # The dispatcher forgets a space once it is dispatched again.
        seen.append((job['job_id'], bool(recorded) and recorded[-1].holds(TENANT, 'team')))
        return {'status': 'ok'}
    # Passes run back to back: the test's clock, not the 1 s idle wait, moves time.
    wait = asyncio.wait
    async def no_idle(waiters, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        return await wait(waiters, timeout=0 if timeout == 1 else timeout, return_when=return_when)
    monkeypatch.setattr(asyncio, 'wait', no_idle)

    async def dispatch(script):
        """Run one worker process; ``script(pass_number)`` acts before each pass."""
        stop = asyncio.Event()
        passes[0] = 0
        async def call(method, *args, **kwargs):
            if method == store.read and getattr(args[1], '__name__', '') == 'inventory':
                passes[0] += 1
                if script(passes[0]) or passes[0] > 300:
                    stop.set()
            return method(*args, **kwargs)
        worker = module.JobWorker(jobs, {'consolidation': handle}, owner='worker',
                                  clock=lambda: clock[0], store_call=call)
        supervisor = SimpleNamespace(halted=asyncio.Event())
        assert await asyncio.wait_for(module._dispatch(worker, supervisor, stop, once=False), 10) == []

    def offered(job_id):
        return [n for n, job, _ in claims if job == job_id]

    def tenant(status):
        store.transact(None, store.store_version, event(916 if status == 'suspended' else 917),
                       lambda tx: tx.put('tenants', dict(tx.get('tenants', (OTHER,))) | {'status': status}))
    def first_run(n):
        # A job that arrives behind the held-back space in the same tenant's
        # page is still claimed in that pass.
        if n == 2:
            jobs.enqueue(TENANT, 'later', 'third', 'consolidation', {}, clock[0])
        # The other tenant leaves for pass 3 and comes back for pass 5: a space
        # that was not a candidate for a whole pass is forgotten (criterion 5).
        if n in (3, 5):
            tenant('suspended' if n == 3 else 'active')
        return n > 6

    # #3168 criteria 1 and 3: one refused claim per blocked space over six
    # passes, and the other space claimed in the first pass, as before.
    await dispatch(first_run)
    assert offered(blocked) == [1]
    assert offered('gone-job') == [1, 5]
    assert offered('independent') == [1]
    assert offered('later') == [2]
    assert sorted(job for job, _ in seen) == ['independent', 'later']
    assert jobs.get(TENANT, blocked)['state'] == ('running' if blocker == 'held' else 'queued')

    # Criteria 2 and 5: a new process remembers nothing; the space is offered
    # again only once its delay has passed, and dispatched within the bounded
    # delay once its effect is settled, with no restart.
    limit = module._BLOCKED_CLAIM_RETRY_MAX_SECONDS
    del claims[:]
    def restarted(n):
        # A clock that steps back never stretches the delay: both blocked
        # spaces are offered again at once.
        if n == 2:
            clock[0] = at(10)
        elif n == 4:
            clock[0] = at(11 + limit)
        elif n == 6:
            committed = replace(attempted, event_id=settles, outcome='committed', at_utc=clock[0],
                                detail=json.dumps({k: v for k, v in json.loads(attempted.detail).items()
                                                   if k != 'settles_event_id'}, sort_keys=True, separators=(',', ':')))
            store.append_audit(committed)
            clock[0] = at(11 + 2 * limit)
        return any(job == 'waiting' for job, _ in seen)
    await dispatch(restarted)
    assert offered(blocked) == [1, 2, 4, 6]
    assert offered('gone-job') == [1, 2, 4, 6]
    # A held job without continuation is closed by the claim that finds its
    # effect settled; its successor is claimed on the next pass, not delayed.
    assert [n for n, job, ran in claims if ran] == [7 if blocker == 'held' else 6]
    if blocker == 'held':
        assert jobs.get(TENANT, 'held')['state'] == 'dead_letter'
    # The blocked space was remembered while the others ran.
    assert sorted(seen[:2]) == [('independent', True), ('later', True)]
    assert seen[2:] == [('waiting', False)]
    assert jobs.get(TENANT, 'waiting')['state'] == 'succeeded'
    # Only the space still blocked is remembered.
    assert len(recorded) == 2 and len(recorded[-1]) == 1 and recorded[-1].holds(OTHER, 'gone')
    assert store.verify_audit()


def test_user_origin_is_required_valid_and_immutable(store):
    user = dict(store.read(None, lambda q: q.get('users', (USER,))))
    for changed in (user | {'origin': 'local'}, user | {'origin': 'unknown'}):
        with pytest.raises(StoreError):
            store.transact(None, 1, event(2), lambda q: q.put('users', changed))
    missing = user | {'user_id': OTHER, 'email': 'other@example.org', 'email_normalized': 'other@example.org'}
    del missing['origin']
    with pytest.raises(StoreError):
        store.transact(None, 1, event(2), lambda q: q.put('users', missing))
    assert store.read(None, lambda q: q.get('users', (USER,)))['origin'] == 'oidc'
    assert store.store_version == 1 and store.verify_audit()


def test_agent_revision_increments_on_mutation_and_rejects_stale_updates(store):
    agent = store.read(TENANT, lambda q: q.get('agents', (AGENT,)))
    assert agent['revision'] == 1
    with pytest.raises(StoreError, match='^conflict$'):
        store.transact(TENANT, 1, event(2), lambda q: q.put('agents', dict(agent) | {'name': 'changed'}))
    assert store.store_version == 1
    store.transact(TENANT, 1, event(2), lambda q: q.put('agents', dict(agent) | {'name': 'changed', 'revision': 2}))
    assert store.read(TENANT, lambda q: q.get('agents', (AGENT,)))['revision'] == 2
    with pytest.raises(StoreError, match='^conflict$'):
        store.transact(TENANT, 2, event(3), lambda q: q.put('agents', dict(agent) | {'name': 'stale', 'revision': 2}))
    assert store.store_version == 2 and store.verify_audit()


def test_local_totp_step_and_challenge_are_durable_single_use(store):
    credential = dict(user_id=USER, password_hash='hash', totp_secret_enc='sealed', recovery_codes_hash='recovery',
                      enrolled_at=AT, last_totp_step=-1, failed_attempts=0, locked_until=None)
    challenge = dict(challenge_id=str(UUID(int=20)), user_id=USER, operation='signin', sealed_ref='private/ref',
                     sealed_sha256='a'*64, secret_hash='sha256:'+'b'*64, failed_attempts=0,
                     created_at=AT, expires_at='2026-11-02T20:05:00.000000Z', consumed_at=None, revoked_at=None)
    store.transact(None, 1, event(2), lambda q: (q.put('local_credentials', credential), q.put('local_challenges', challenge)))
    def consume(q):
        q.consume_totp_step(USER, 42)
        q.put('local_challenges', challenge | {'consumed_at': '2026-11-02T20:01:00.000000Z'})
    store.transact(None, 2, event(3, at_utc='2026-11-02T20:01:00.000000Z'), consume)
    assert store.read(None, lambda q: q.get('local_credentials', (USER,)))['last_totp_step'] == 42
    with pytest.raises(StoreError, match='^conflict$'):
        store.transact(None, 3, event(4), lambda q: q.consume_totp_step(USER, 42))
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 3, event(4), lambda q: q.put('local_challenges', challenge))
    later = challenge | {'challenge_id': str(UUID(int=21)), 'secret_hash': 'sha256:' + 'd'*64}
    store.transact(None, 3, event(4), lambda q: q.put('local_challenges', later))
    def expired(q):
        q.consume_totp_step(USER, 43)
        q.put('local_challenges', later | {'consumed_at': later['expires_at']})
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 4, event(5, at_utc=later['expires_at']), expired)
    assert store.read(None, lambda q: q.get('local_credentials', (USER,)))['last_totp_step'] == 42
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 4, event(5, at_utc=later['expires_at']),
                       lambda q: q.put('local_challenges', later | {'challenge_id': str(UUID(int=22)), 'secret_hash': 'sha256:' + 'e'*64}))
    assert store.store_version == 4 and store.verify_audit()


def test_local_setup_consumption_requires_complete_credential_atomically(store):
    # Extends the durable challenge test to the one-use 24-hour setup access.
    user, challenge_id = str(UUID(int=80)), str(UUID(int=81))
    challenge = dict(challenge_id=challenge_id, user_id=user, operation='setup', sealed_ref='private/setup',
        sealed_sha256='a'*64, secret_hash='sha256:'+'c'*64, failed_attempts=0, created_at=AT,
        expires_at='2026-11-03T20:00:00.000000Z', consumed_at=None, revoked_at=None)
    def seed(tx):
        tx.put('users', dict(origin='oidc', user_id=user, status='active', email='setup@example.org', email_normalized='setup@example.org',
                             created_at=AT, updated_at=AT))
        tx.put('local_challenges', challenge)
    store.transact(None, 1, event(2), seed)
    for invalid in (challenge | {'challenge_id': str(UUID(int=82))},
                    challenge | {'challenge_id': str(UUID(int=82)), 'secret_hash': 'sha256:'+'d'*64,
                                 'expires_at': '2026-11-03T19:59:00.000000Z'}):
        with pytest.raises(StoreError, match='^constraint$'):
            store.transact(None, 2, event(3), lambda tx: tx.put('local_challenges', invalid))
    store.transact(None, 2, event(3), lambda tx: tx.put('local_challenges', challenge | {'failed_attempts': 1}))
    challenge = challenge | {'failed_attempts': 1}
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 3, event(4), lambda tx: tx.put('local_challenges', challenge | {'failed_attempts': 0}))
    consumed = '2026-11-02T20:01:00.000000Z'
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 3, event(4, at_utc=consumed),
                       lambda tx: tx.put('local_challenges', challenge | {'consumed_at': consumed}))
    def finish(tx):
        tx.put('local_credentials', dict(user_id=user, password_hash='hash', totp_secret_enc='sealed',
            recovery_codes_hash='recovery', enrolled_at=consumed, last_totp_step=42, failed_attempts=0, locked_until=None))
        tx.put('local_challenges', challenge | {'consumed_at': consumed})
    store.transact(None, 3, event(4, at_utc=consumed), finish)
    assert store.read(None, lambda q: q.get('local_challenges', (challenge_id,)))['consumed_at'] == consumed
    assert store.read(None, lambda q: q.get('local_credentials', (user,)))['last_totp_step'] == 42
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 4, event(5, at_utc=consumed), lambda tx: tx.put('local_challenges', challenge))
    assert store.verify_audit()


def test_local_setup_revocation_is_durable_and_cannot_be_reversed(store):
    challenge = dict(challenge_id=str(UUID(int=80)), user_id=USER, operation='setup', sealed_ref='private/setup',
        sealed_sha256='a'*64, secret_hash='sha256:'+'c'*64, failed_attempts=0, created_at=AT,
        expires_at='2026-11-03T20:00:00.000000Z', consumed_at=None, revoked_at=None)
    store.transact(None, 1, event(2), lambda q: q.put('local_challenges', challenge))
    at = '2026-11-02T20:01:00.000000Z'
    store.transact(None, 2, event(3, at_utc=at), lambda q: q.put('local_challenges', challenge | {'revoked_at': at}))
    assert store.read(None, lambda q: q.get('local_challenges', (challenge['challenge_id'],)))['revoked_at'] == at
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 3, event(4, at_utc=at), lambda q: q.put('local_challenges', challenge))
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 3, event(4, at_utc=at), lambda q: q.put('local_challenges', challenge | {'consumed_at': at, 'revoked_at': at}))
    store.transact(None, 3, event(4, at_utc=at), lambda q: q.delete('local_challenges', (challenge['challenge_id'],)))
    assert store.read(None, lambda q: q.get('local_challenges', (challenge['challenge_id'],))) is None
    assert store.verify_audit()


def test_default_tenant_is_transactional_audited_and_cannot_be_suspended(store, authority_factory):
    assert store.deployment_id == DEPLOYMENT
    assert store.read(None, lambda q: q.default_tenant_id) is None
    with pytest.raises(StoreError, match='^scope$'):
        store.read(TENANT, lambda q: q.default_tenant_id)
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 1, event(2), lambda tx: tx.set_default_tenant(str(UUID(int=99))))
    assert store.store_version == 1 and store.read(None, lambda q: q.default_tenant_id) is None
    store.transact(None, 1, event(2), lambda tx: tx.set_default_tenant(TENANT))
    assert store.read(None, lambda q: q.default_tenant_id) == TENANT
    assert store.verify_audit()
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 2, event(3), lambda tx: tx.put('tenants', dict(tx.get('tenants', (TENANT,))) | {'status': 'suspended'}))
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 2, event(3), lambda tx: tx.set_default_tenant(OTHER))
    assert store.store_version == 2 and store.verify_audit()
    restored = authority_factory(DEPLOYMENT)
    restored.restore(store.snapshot())
    assert restored.read(None, lambda q: q.default_tenant_id) == TENANT and restored.verify_audit()
    fresh = authority_factory(DEPLOYMENT)
    def install(tx):
        tx.set_default_tenant(TENANT)  # The deferred FK permits creation later in this transaction.
        tx.put('tenants', dict(tenant_id=TENANT, name='default', status='active'))
    fresh.transact(None, 0, event(5), install)
    assert fresh.read(None, lambda q: q.default_tenant_id) == TENANT and fresh.verify_audit()


def test_legacy_import_receipt_is_instance_scoped_and_immutable(store):
    receipt = dict(import_id='1.6', source_sha256='a' * 64, imported_at=AT, archived_at=None, activated_at=None)
    store.transact(None, 1, event(2), lambda tx: tx.put('legacy_imports', receipt))
    assert store.read(None, lambda q: q.get('legacy_imports', ('1.6',))) == receipt
    before = store.verify_audit()
    with pytest.raises(StoreError, match='^scope$'):
        store.read(TENANT, lambda q: q.scan('legacy_imports'))
    for action in (lambda tx: tx.put('legacy_imports', receipt | {'source_sha256': 'b' * 64}),
                   lambda tx: tx.delete('legacy_imports', ('1.6',))):
        with pytest.raises(StoreError, match='^constraint$'):
            store.transact(None, 2, event(3), action)
        assert store.store_version == 2 and store.verify_audit() == before
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 2, event(3), lambda tx: tx.put('legacy_imports', receipt | {'archived_at': AT}))
    store.transact(None, 2, event(3, action='import_archive'), lambda tx: tx.put('legacy_imports', receipt | {'archived_at': AT}))
    assert store.read(None, lambda q: q.get('legacy_imports', ('1.6',)))['archived_at'] == AT
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 3, event(4), lambda tx: tx.put('legacy_imports', receipt))
    assert store.store_version == 3
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 3, event(4), lambda tx: tx.put('legacy_imports', receipt | {'archived_at': AT, 'activated_at': AT}))
    store.transact(None, 3, event(4, action='import_activate'), lambda tx: tx.put('legacy_imports', receipt | {'archived_at': AT, 'activated_at': AT}))


def test_audit_binding_requires_restore_and_cannot_be_deleted(store):
    row = dict(binding_id='current', prefix='_system/audit-namespaces/recovery-1/', restored_at=AT)
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 1, event(2), lambda tx: tx.put('audit_bindings', row))
    recovery = event(2, actor_kind='system', actor_id=DEPLOYMENT, credential_kind='system',
                     credential_id=DEPLOYMENT, action='authority.restore', target_kind='deployment', target_id=DEPLOYMENT)
    store.transact(None, 1, recovery, lambda tx: tx.put('audit_bindings', row))
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 2, event(3), lambda tx: tx.delete('audit_bindings', ('current',)))
    assert store.read(None, lambda q: q.get('audit_bindings', ('current',)))['prefix'] == row['prefix']
    assert store.verify_audit()


def test_imported_operator_grant_cannot_attach_to_owned_agent(store):
    row = dict(agent_id=AGENT, origin='import_1_6', created_by=None, revoked_at=None)
    before = store.verify_audit()
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 1, event(2), lambda tx: tx.put('agent_operator_grants', row))
    assert store.store_version == 1 and store.verify_audit() == before
    system = str(UUID(int=55))
    def create(tx):
        tx.scoped(TENANT).put('agents', dict(agent_id=system, tenant_id=TENANT, name='system', revision=1,
                                             kind='system', status='active', owner_user_id=None))
        tx.put('agent_operator_grants', row | {'agent_id': system})
    store.transact(None, 1, event(2), create)
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(TENANT, 2, event(3), lambda tx: tx.put('agents', dict(
            agent_id=system, tenant_id=TENANT, name='system', revision=2, kind='owned', status='active', owner_user_id=USER)))
    assert store.read(None, lambda q: q.get('agent_operator_grants', (system,)))['origin'] == 'import_1_6'


def test_atomic_scope_and_unique_contract(store):
    store.transact(TENANT, 1, event(2), lambda tx: tx.put('groups', group()))
    assert store.read(OTHER, lambda q: q.scan('groups')) == ()
    assert store.read(OTHER, lambda q: q.get('groups', (group()['group_id'],))) is None
    for scope, row, code in [(OTHER, group(OTHER), 'scope'), (TENANT, group(OTHER), 'scope'),
                             (TENANT, group(group_id=str(UUID(int=7))), 'constraint')]:
        with pytest.raises(StoreError, match=f'^{code}$'):
            store.transact(scope, 2, event(3), lambda tx: tx.put('groups', row))
        assert store.store_version == 2
    with pytest.raises(StoreError, match='^scope$'):
        store.read(None, lambda q: q.scan('groups'))
    with pytest.raises(StoreError, match='^scope$'):
        store.read(TENANT, lambda q: q.scoped(OTHER))
    with pytest.raises(StoreError, match='^input$'):
        store.transact(TENANT, 2, event(3), lambda tx: tx.put('groups', group(unexpected='x')))
    assert store.read(TENANT, lambda q: q.get('groups', (group()['group_id'],))) == group()


def test_scope_global_users_and_retained_transaction_handle(store):
    captured = []
    store.read(None, lambda q: captured.append(q))
    with pytest.raises(StoreError, match='^input$'):
        captured[0].scan('users')
    with pytest.raises(StoreError, match='^scope$'):
        store.transact(TENANT, 1, event(2), lambda tx: tx.delete('users', (USER,)))
    store.transact(OTHER, 1, event(2), lambda tx: tx.delete('tenant_members', (OTHER, USER)))
    assert store.read(OTHER, lambda q: q.scan('users')) == ()
    assert store.read(TENANT, lambda q: q.get('users', (USER,)))['email'] == 'u@example.org'


def test_rollback_stale_version_and_replayed_event(store):
    before = store.verify_audit()
    for version, audit, expected in [(0, event(2), 'conflict'), (1, event(), 'conflict'), (1, None, 'input'), (1, {}, 'input')]:
        with pytest.raises(StoreError, match=f'^{expected}$'):
            store.transact(TENANT, version, audit, lambda tx: tx.put('groups', group()))
        assert store.store_version == 1
        assert store.read(TENANT, lambda q: q.scan('groups')) == ()
        assert store.verify_audit() == before
    def broken(tx):
        tx.put('groups', group())
        raise RuntimeError('caller refused')
    with pytest.raises(RuntimeError, match='caller refused'):
        store.transact(TENANT, 1, event(2), broken)
    assert store.store_version == 1
    assert store.verify_audit() == before


def test_command_receipt_is_tenant_scoped_and_atomic(store):
    # Extends test_rollback_stale_version_and_replayed_event to the durable
    # command receipt required for retry without relying on audit retention.
    row = dict(parent_request_id=str(UUID(int=501)), tenant_id=TENANT, request_digest='a' * 64,
               actor_kind='user', actor_id=USER, credential_id=str(UUID(int=502)), action='grant_create',
               target_kind='grant', target_id=str(UUID(int=503)), outcome='success',
               public_result='{"status":"committed"}', event_id=event(2).event_id, created_at=AT)
    audit = event(2, actor_kind='user', actor_id=USER, credential_kind='session', credential_id=row['credential_id'],
                  action=row['action'], target_kind=row['target_kind'], target_id=row['target_id'])
    def fail(tx):
        tx.put('command_receipts', row)
        raise RuntimeError('rollback')
    with pytest.raises(RuntimeError, match='rollback'):
        store.transact(TENANT, 1, audit, fail)
    assert store.read(TENANT, lambda q: q.get('command_receipts', (row['parent_request_id'],))) is None

    store.transact(TENANT, 1, audit, lambda tx: tx.put('command_receipts', row))
    assert store.read(TENANT, lambda q: dict(q.get('command_receipts', (row['parent_request_id'],)))) == row
    assert store.read(OTHER, lambda q: q.get('command_receipts', (row['parent_request_id'],))) is None
    assert store.read(OTHER, lambda q: q.receipt_in_use(row['parent_request_id'])) is True
    assert store.read(OTHER, lambda q: q.receipt_in_use(str(UUID(int=999)))) is False
    with pytest.raises(StoreError, match='scope'):
        store.read(None, lambda q: q.receipt_in_use(row['parent_request_id']))
    with pytest.raises(StoreError):
        store.transact(TENANT, 2, event(3), lambda tx: tx.put('command_receipts', row | {'public_result': '{"secret":"value"}'}))
    fresh = row | {'parent_request_id': str(UUID(int=504)), 'event_id': event(3).event_id}
    wrong_audit = replace(audit, event_id=event(3).event_id, target_id='other')
    with pytest.raises(StoreError):
        store.transact(TENANT, 2, wrong_audit, lambda tx: tx.put('command_receipts', fresh))
    matching = replace(audit, event_id=event(3).event_id)
    for public in ('{"secret":"value"}', '{"status": "committed"}', '{"status":"committed","nested":{"secret":"value"}}'):
        with pytest.raises(StoreError):
            store.transact(TENANT, 2, matching, lambda tx: tx.put('command_receipts', fresh | {'public_result': public}))
    assert store.store_version == 2
    with pytest.raises(StoreError):
        store.transact(TENANT, 2, event(3), lambda tx: tx.delete('command_receipts', (row['parent_request_id'],)))
    expired = event(3, at_utc='2026-11-09T20:00:00.000001Z')
    store.transact(TENANT, 2, expired, lambda tx: tx.delete('command_receipts', (row['parent_request_id'],)))
    assert store.read(TENANT, lambda q: q.get('command_receipts', (row['parent_request_id'],))) is None


async def test_daily_receipt_prune_keeps_seven_day_boundary(store):
    from hivemind_authority.housekeeping import prune_command_receipts
    from datetime import datetime, timezone
    from uuid import UUID
    for n, at in ((600, '2026-11-02T20:00:00.000000Z'), (601, '2026-11-02T20:00:00.000001Z')):
        credential, target, event_id = (str(UUID(int=n + d)) for d in (100, 200, 300))
        audit = event(n, at_utc=at, actor_kind='user', actor_id=USER, credential_kind='session',
                      credential_id=credential, action='grant_create', target_kind='grant', target_id=target)
        row = dict(parent_request_id=str(UUID(int=n)), tenant_id=TENANT, request_digest='a' * 64,
                   actor_kind='user', actor_id=USER, credential_id=credential, action='grant_create',
                   target_kind='grant', target_id=target, outcome='success',
                   public_result='{"status":"committed"}', event_id=audit.event_id, created_at=at)
        store.transact(TENANT, store.store_version, audit, lambda tx: tx.put('command_receipts', row))
    now = datetime(2026, 11, 9, 20, 0, 0, 1, tzinfo=timezone.utc)
    assert await prune_command_receipts(store, now) == 1
    assert store.read(TENANT, lambda q: q.get('command_receipts', (str(UUID(int=600)),))) is None
    assert store.read(TENANT, lambda q: q.get('command_receipts', (str(UUID(int=601)),))) is not None
    assert store.verify_audit()
    version = store.store_version
    assert await prune_command_receipts(store, now) == 0
    assert store.store_version == version


def test_cross_tenant_references_and_polymorphic_grants(store):
    def cross(tx):
        tx.put('groups', group())
        tx.put('group_members', dict(tenant_id=TENANT, group_id=group()['group_id'], member_kind='user', member_id=str(UUID(int=99))))
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(TENANT, 1, event(2), cross)
    store.transact(OTHER, 1, event(2), lambda tx: tx.put('projects', dict(project_id=str(UUID(int=10)), tenant_id=OTHER, name='other')))
    grant = dict(grant_id=str(UUID(int=11)), tenant_id=TENANT, subject_kind='agent', subject_id=AGENT,
                 scope_kind='project', scope_id=str(UUID(int=10)), level='read', created_by=USER, revoked_at=None)
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(TENANT, 2, event(3), lambda tx: tx.put('grants', grant))
    assert store.store_version == 2
    def resources(tx):
        tx.put('projects', dict(project_id=str(UUID(int=50)), tenant_id=TENANT, name='ours'))
        tx.put('spaces', dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common', created_at=AT, status_changed_at=AT, retired_at=None, status='active'))
        tx.put('groups', group())
    store.transact(TENANT, 2, event(3), resources)
    def positives(tx):
        for i, subject, subject_id, scope, scope_id in [
            (51, 'user', USER, 'space', 'team'), (52, 'agent', AGENT, 'project', str(UUID(int=50))),
            (53, 'group', group()['group_id'], 'group', group()['group_id'])]:
            tx.put('grants', grant | dict(grant_id=str(UUID(int=i)), subject_kind=subject, subject_id=subject_id,
                                         scope_kind=scope, scope_id=scope_id, created_by=None))
    store.transact(TENANT, 3, event(4), positives)
    assert {r['subject_kind'] for r in store.read(TENANT, lambda q: q.scan('grants'))} == {'user', 'agent', 'group'}
    assert {r['scope_kind'] for r in store.read(TENANT, lambda q: q.scan('grants'))} == {'space', 'project', 'group'}


def test_audit_only_memory_event_does_not_change_authority_version(store):
    before = store.verify_audit()
    store.append_audit(event(2, action='short_note', detail='{"object_digest":"' + 'a'*64 + '","space_id":"team"}'))
    assert store.store_version == 1
    assert store.verify_audit() != before
    found = store.read(None, lambda q: q.audit_event(event(2).event_id))
    assert found['event_id'] == event(2).event_id and found['action'] == 'short_note'
    assert found['detail'] == '{"object_digest":"' + 'a'*64 + '","space_id":"team"}'
    with pytest.raises(TypeError):
        found['outcome'] = 'committed'
    assert store.read(None, lambda q: q.audit_event(event(99).event_id)) is None
    with pytest.raises(StoreError, match='^scope$'):
        store.read(TENANT, lambda q: q.audit_event(event(2).event_id))
    for invalid_id in (None, 'not-a-uuid', 'AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA'):
        with pytest.raises(StoreError, match='^input$'):
            store.read(None, lambda q: q.audit_event(invalid_id))
    receipt_detail = '{"content_sha256":"' + 'b'*64 + '","object_key":"team/live/note.md","request_sha256":"' + 'c'*64 + '","space_id":"team"}'
    store.append_audit(event(8, action='short.write', detail=receipt_detail))
    assert store.read(None, lambda q: q.audit_event(event(8).event_id))['detail'] == receipt_detail
    attempt_detail = '{"content_sha256":"' + 'b'*64 + '","expected_prior_version":"none","object_key":"team/bank/note.md","request_sha256":"' + 'c'*64 + '"}'
    store.append_audit(replace(event(10, action='mid.write', detail=attempt_detail), outcome='attempted'))
    assert store.read(None, lambda q: q.audit_event(event(10).event_id))['outcome'] == 'attempted'
    short_detail = '{"content_bytes":7,"request_sha256":"' + 'd'*64 + '","space_id":"team"}'
    import json
    uncertain_detail = json.dumps(json.loads(short_detail) | {'settles_event_id': event(12).event_id},
                                  sort_keys=True, separators=(',', ':'))
    store.append_audit(replace(event(11, action='short.write', detail=uncertain_detail),
                               event_id=str(uuid5(UUID(event(12).event_id), 'uncertain')), outcome='uncertain'))
    store.append_audit(replace(event(12, action='short.write', detail=short_detail), outcome='committed'))
    short_detail = event(12, action='short.write', detail=short_detail).detail
    assert store.read(None, lambda q: q.audit_count(AGENT, 'team', AT)) == (1, len(short_detail.encode()) + 512)
    assert store.read(None, lambda q: q.audit_count(None, 'team', AT)) == (1, len(short_detail.encode()) + 512)
    tail = store.read(None, lambda q: q.audit_tail())
    assert tail['event_id'] == event(12).event_id and tail['at_utc'] == AT
    assert store.store_version == 1
    with pytest.raises(StoreError, match='^scope$'):
        store.read(TENANT, lambda q: q.audit_tail())
    with pytest.raises(StoreError, match='^scope$'):
        store.read(TENANT, lambda q: q.audit_count(DEPLOYMENT, 'team', AT))
    for args in ((None, None, AT), (DEPLOYMENT, 'team', 'invalid'), ('', 'team', AT)):
        with pytest.raises(StoreError, match='^input$'):
            store.read(None, lambda q: q.audit_count(*args))
    for detail in ('{"request_sha256":"secret"}', '{"content_sha256":4}',
                   '{"object_key":"bad\\nkey"}', '{"settles_event_id":"not-a-uuid"}',
                   '{"supersedes_event_id":"a-test-secret"}'):
        with pytest.raises(StoreError, match='^input$'):
            store.append_audit(event(9, detail=detail))
    captured = []
    store.read(None, lambda q: captured.append(q))
    with pytest.raises(StoreError, match='^input$'):
        captured[0].audit_event(event(2).event_id)
    accepted = store.verify_audit()
    with pytest.raises(StoreError, match='^conflict$'):
        store.append_audit(event(2, action='short_note', detail='{"object_digest":"' + 'a'*64 + '","space_id":"team"}'))
    assert store.verify_audit() == accepted
    for invalid in (None, {}, 'audit'):
        with pytest.raises(StoreError, match='^input$'):
            store.append_audit(invalid)
    with pytest.raises(StoreError, match='^input$'):
        store.append_audit(event(3, detail='{"password":"do-not-record"}'))
    # UTF-8 bytes, rather than code points, bound persisted audit detail.
    with pytest.raises(StoreError, match='^input$'):
        store.append_audit(event(3, detail='{"reason":"' + '界'*1000 + '"}'))
    assert store.store_version == 1


def test_audit_memory_receipt_fields_are_scoped_and_validated(store):
    import json
    def detail(**fields):
        return json.dumps(fields, sort_keys=True, separators=(',', ':'))
    valid = dict(space_id='team', object_key='team/live/note.md', content_sha256='a'*64, request_sha256='b'*64,
                 content_bytes=12, space_incarnation=AT)
    store.append_audit(event(2, action='short.write', detail=detail(**valid)))
    for changes, action in [({}, 'test'), ({'content_sha256': 'invalid'}, 'short.write'),
                            ({'request_sha256': 'invalid'}, 'short.write'),
                            ({'content_bytes': -1}, 'short.write'), ({'content_bytes': True}, 'short.write'),
                            ({'space_incarnation': 'invalid'}, 'short.write'),
                            ({'object_key': ''}, 'short.write')]:
        with pytest.raises(StoreError, match='^input$'):
            store.append_audit(event(3, action=action, detail=detail(**(valid | changes))))
def test_audit_clock_regression_clamps_append_and_transaction(store):
    old = replace(event(80), at_utc='2026-11-02T19:59:59.000000Z')
    store.append_audit(old)
    store.transact(TENANT, 1, replace(old, event_id=event(81).event_id),
                   lambda tx: tx.put('groups', group()))
    assert store.store_version == 2 and store.verify_audit()
    assert store.read(TENANT, lambda q: q.scan('groups')) == (group(),)
    assert store.read(None, lambda q: q.audit_event(old.event_id))['at_utc'] == AT
    assert store.read(None, lambda q: q.audit_event(event(81).event_id))['at_utc'] == AT


def test_memory_audit_stamps_at_least_the_existing_fence(store):
    from hivemind_authority.audit import append_memory_audit

    append_memory_audit(store, event(82), lambda: '2026-11-02T19:59:59.000000Z')
    assert store.read(None, lambda q: q.audit_event(event(82).event_id))['at_utc'] == AT
    assert store.store_version == 1


def test_audit_count_filters_incarnation_and_unsettled_outcomes(store):
    for options in ({'outcomes': ()}, {'outcomes': ('invalid',)}, {'incarnation': 'invalid'},
                    {'outcomes': ('committed',), 'unsettled_only': True}):
        with pytest.raises(StoreError, match='^input$'):
            store.read(None, lambda q: q.audit_count(None, 'team', AT, **options))
    incarnation = '2026-11-02T20:00:00.000000Z'
    detail = '{"content_bytes":5,"request_sha256":"' + 'd' * 64 + '","space_id":"team","space_incarnation":"' + incarnation + '"}'
    detail = event(85, action='short.write', detail=detail).detail
    store.append_audit(replace(event(85, action='short.write', detail=detail), outcome='committed'))
    assert store.read(None, lambda q: q.audit_count(None, 'team', AT, outcomes=('committed',),
                                                  incarnation=incarnation)) == (1, len(detail.encode()) + 512)
    assert store.read(None, lambda q: q.audit_count(None, 'team', AT, outcomes=('committed',),
                                                  incarnation='2026-11-02T20:00:01.000000Z')) == (0, 0)
    unresolved = '{"settles_event_id":"' + event(87).event_id + '","space_id":"team"}'
    store.append_audit(replace(event(86, action='mid.write', detail=unresolved),
                               event_id=str(uuid5(UUID(event(87).event_id), 'uncertain')), outcome='uncertain'))
    assert store.read(None, lambda q: q.audit_count(None, 'team', AT, outcomes=('attempted', 'uncertain'),
                                                  unsettled_only=True))[0] == 1
    store.append_audit(replace(event(87, action='mid.write', detail='{"space_id":"team"}'), outcome='committed'))
    assert store.read(None, lambda q: q.audit_count(None, 'team', AT, outcomes=('attempted', 'uncertain'),
                                                  unsettled_only=True)) == (0, 0)
    wrong = '{"content_sha256":"' + 'a' * 64 + '","settles_event_id":"' + event(89).event_id + '","space_id":"team"}'
    store.append_audit(replace(event(88, action='mid.write', detail=wrong),
                               event_id=str(uuid5(UUID(event(89).event_id), 'uncertain')), outcome='uncertain'))
    changed = '{"content_sha256":"' + 'b' * 64 + '","space_id":"team"}'
    store.append_audit(replace(event(89, action='mid.write', detail=changed), outcome='committed'))
    with pytest.raises(StoreError, match='^audit$'):
        store.read(None, lambda q: q.audit_count(None, 'team', AT, outcomes=('attempted', 'uncertain'),
                                               unsettled_only=True))
    assert store.store_version == 1


def test_refused_mid_settles_attempt_only_without_uncertain_evidence(store):
    from uuid import uuid5
    committed_id = event(90).event_id
    detail = '{"settles_event_id":"' + committed_id + '","space_id":"team"}'
    attempted_id = str(uuid5(UUID(committed_id), 'attempted'))
    refused_id = str(uuid5(UUID(committed_id), 'refused'))
    uncertain_id = str(uuid5(UUID(committed_id), 'uncertain'))
    store.append_audit(replace(event(90, action='mid.write', detail=detail), event_id=attempted_id, outcome='attempted'))
    store.append_audit(replace(event(90, action='mid.write', detail=detail), event_id=refused_id, outcome='refused'))
    count = lambda: store.read(None, lambda q: q.audit_count(None, 'team', AT, outcomes=('attempted', 'uncertain'),
                                                            unsettled_only=True))[0]
    assert count() == 0
    store.append_audit(replace(event(90, action='mid.write', detail=detail), event_id=uncertain_id, outcome='uncertain'))
    assert count() > 0


def test_mismatched_refusal_never_settles_a_mid_attempt(store):
    from uuid import uuid5
    committed_id = event(91).event_id
    first = '{"content_sha256":"' + 'a' * 64 + '","settles_event_id":"' + committed_id + '","space_id":"team"}'
    second = '{"content_sha256":"' + 'b' * 64 + '","settles_event_id":"' + committed_id + '","space_id":"team"}'
    store.append_audit(replace(event(91, action='mid.write', detail=first),
                               event_id=str(uuid5(UUID(committed_id), 'attempted')), outcome='attempted'))
    store.append_audit(replace(event(91, action='mid.write', detail=second),
                               event_id=str(uuid5(UUID(committed_id), 'refused')), outcome='refused'))
    with pytest.raises(StoreError, match='^audit$'):
        store.read(None, lambda q: q.audit_count(None, 'team', AT, outcomes=('attempted', 'uncertain'),
                                               unsettled_only=True))


def test_unsettled_event_id_must_bind_its_settlement_target(store):
    detail = '{"settles_event_id":"' + event(93).event_id + '","space_id":"team"}'
    store.append_audit(replace(event(94, action='mid.write', detail=detail), outcome='uncertain'))
    with pytest.raises(StoreError, match='^audit$'):
        store.read(None, lambda q: q.audit_count(None, 'team', AT, outcomes=('attempted', 'uncertain'),
                                               unsettled_only=True))


def test_fake_audit_clock_uses_pruned_anchor_timestamp():
    import sqlite3
    from hivemind_authority.audit import fence_audit_clock, receipt_audit_tail

    db = sqlite3.connect(':memory:')
    db.row_factory = sqlite3.Row
    db.execute('CREATE TABLE deployment (singleton INTEGER, audit_anchor_seq INTEGER, audit_anchor_at_utc TEXT)')
    db.execute('CREATE TABLE audit_events (seq INTEGER, event_id TEXT, at_utc TEXT)')
    db.execute('INSERT INTO deployment VALUES (1, 7, ?)', (AT,))
    assert receipt_audit_tail(db)['at_utc'] == AT
    assert fence_audit_clock(db, '2026-11-02T19:59:59.000000Z') == AT
    assert fence_audit_clock(db, AT) == AT


def test_snapshot_restore_and_header_checks(store, authority_factory):
    def repeated(tx):
        tx.put('groups', group())
        tx.put('groups', group(name='changed'))
    store.transact(TENANT, 1, event(2), repeated)
    store.transact(TENANT, 2, event(3), lambda tx: tx.delete('groups', (group()['group_id'],)))
    snap = store.snapshot()
    restored = authority_factory(DEPLOYMENT)
    restored.restore(snap)
    assert restored.store_version == store.store_version
    assert restored.verify_audit() == store.verify_audit()
    assert restored.read(TENANT, lambda q: q.scan('agents')) == store.read(TENANT, lambda q: q.scan('agents'))
    for bad in [replace(snap, schema_version=snap.schema_version+1), replace(snap, store_version=50), replace(snap, deployment_id=OTHER), replace(snap, data=b'broken')]:
        empty = authority_factory(DEPLOYMENT)
        with pytest.raises(StoreError, match='^snapshot$'):
            empty.restore(bad)
        assert empty.store_version == 0
        assert empty.read(None, lambda q: q.scan('users')) == ()
    with pytest.raises(StoreError, match='^snapshot$'):
        restored.restore(snap)


def test_immutable_publication_revision_and_current_snapshot_binding(store):
    publication = dict(publication_id=str(UUID(int=12)), tenant_id=TENANT, source_space_id='personal', owner_user_id=USER,
                       author_agent_id=AGENT, destination_space_id='team', revision=1, state='draft', record_version=1,
                       confirmed_by=None, submitted_at=None, approved_by=None, receipt_event_id=None)
    revision = dict(publication_id=publication['publication_id'], revision=1, tenant_id=TENANT, payload_sha256='a'*64,
                    snapshot_ref='immutable/1', destination_space_id='team', created_at=AT)
    def seed(tx):
        for name, kind, owner in [('personal', 'personal', USER), ('team', 'common', None)]:
            tx.put('spaces', dict(space_id=name, tenant_id=TENANT, owner_user_id=owner, kind=kind, created_at=AT, status_changed_at=AT, retired_at=None, status='active'))
        tx.put('publications', publication)
        tx.put('publication_revisions', revision)
    store.transact(TENANT, 1, event(2), seed)
    for table, row in [('publication_revisions', revision | {'snapshot_ref': 'changed'}), ('publications', publication | {'revision': 2})]:
        with pytest.raises(StoreError, match='^constraint$'):
            store.transact(TENANT, 2, event(3), lambda tx: tx.put(table, row))
    assert store.read(TENANT, lambda q: q.scan('publication_revisions')) == (revision,)


def test_fake_corruption_fails_closed():
    # White-box fault injection is fake-specific; public contract tests above reuse unchanged in A2.
    store = FakeAuthority(DEPLOYMENT)
    store.transact(None, 0, event(), lambda tx: None)
    store._db.execute("UPDATE audit_events SET action='tampered' WHERE seq=1")
    for operation in [store.verify_audit, store.snapshot, lambda: store.read(None, lambda q: q.scan('users'))]:
        with pytest.raises(StoreError, match='^audit$'):
            operation()


def test_fake_restore_refuses_unjournaled_populated_store():
    empty = FakeAuthority(DEPLOYMENT)
    snap = empty.snapshot()
    empty._db.execute('INSERT INTO users (user_id,status,email,email_normalized,created_at,updated_at,origin) VALUES (?,?,?,?,?,?,?)', (USER, 'active', 'u@example.org', 'u@example.org', AT, AT, 'oidc'))
    with pytest.raises(StoreError, match='^snapshot$'):
        empty.restore(snap)
    assert empty._db.execute('SELECT count(*) FROM users').fetchone()[0] == 1


def test_oidc_local_credentials_oauth_sessions_and_jobs_roundtrip(store):
    connection, session, credential, client, code, family, refresh, job = [str(UUID(int=i)) for i in range(20, 28)]
    browser = dict(session_id=session, tenant_id=TENANT, user_id=USER, cookie_hash='cookie-digest', csrf_hash='csrf-digest',
                   auth_profile='strict', connection_id=connection, subject='opaque-subject', authentication_at=AT, issued_at=AT, expires_at=AT,
                   original_not_after=AT, updated_at=AT, revoked_at=None, parent_session_id=None, operator_sign_in_required=0)
    def seed(tx):
        tx.put('oidc_connections', dict(connection_id=connection, issuer='https://issuer.example', client_id='rp', secret_ref='vault/rp', allowed_email_domains='["example.org"]', status='active'))
        tx.put('oidc_bindings', dict(connection_id=connection, subject='opaque-subject', user_id=USER, status='active', linked_at=AT))
        tx.put('local_credentials', dict(user_id=USER, password_hash='argon2-fixture', totp_secret_enc='ciphertext-fixture', recovery_codes_hash='recovery-digest', enrolled_at=AT, last_totp_step=-1, failed_attempts=0, locked_until=None))
        tx.put('operator_grants', dict(user_id=USER, created_by=None, revoked_at=None))
        q = tx.scoped(TENANT)
        q.put('spaces', dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common', created_at=AT, status_changed_at=AT, retired_at=None, status='active'))
        q.put('credentials', dict(credential_id=credential, tenant_id=TENANT, kind='oauth', principal_kind='agent', principal_id=AGENT, secret_hash='access-digest', not_after=None, revoked_at=None))
        q.put('browser_sessions', browser)
        q.put('oauth_clients', dict(client_id=client, tenant_id=TENANT, protocol_client_id='https://connector.example/client', client_kind='web_public', registration_mode='cimd', redirect_uris='https://connector.example/cb', scope='hivemind:read', resource_uri='https://core.example/mcp', policy_sha256='a'*64, metadata_sha256='b'*64, revision=1, status='active'))
        for id_, kind, family_id, parent in [(code, 'code', None, None), (family, 'family', None, code), (refresh, 'refresh', family, None)]:
            q.put('oauth_grants', dict(grant_id=id_, tenant_id=TENANT, client_id=client, user_id=USER, agent_id=AGENT, kind=kind, secret_hash=None if kind == 'family' else id_+'-digest', session_id=session, family_id=family_id, parent_id=parent, replacement_id=None, redirect_uri='https://connector.example/cb', code_challenge='challenge', scope='hivemind:read', resource_uri='https://core.example/mcp', issuer='https://core.example', audience='https://core.example/mcp', protocol_client_id='https://connector.example/client', policy_sha256='a'*64, client_revision=1, issued_at=AT, expires_at=AT, original_not_after=AT, consumed_at=None, revoked_at=None, resulting_credential_id=credential))
        q.put('jobs', dict(job_id=job, tenant_id=TENANT, kind='consolidate', space_id='team', state='queued', lease_owner=None, lease_until=None, attempts=0, lease_term=0, enqueue_seq=2, payload='opaque-work'))
    store.transact(None, 1, event(2), seed)
    assert store.read(TENANT, lambda q: q.get('browser_sessions', (session,))) == browser
    assert len(store.read(TENANT, lambda q: q.scan('oauth_grants'))) == 3
    assert store.read(TENANT, lambda q: q.get('jobs', (job,)))['state'] == 'queued'
    assert store.read(None, lambda q: (q.store_version, q.resolve('credential', 'access-digest')['tenant_id'])) == (2, TENANT)
    assert store.read(None, lambda q: q.resolve('session', 'cookie-digest')) == browser
    assert store.read(None, lambda q: q.resolve('credential', 'missing')) is None
    assert store.read(None, lambda q: q.resolve('credential', 'access-digest'))['not_after'] is None
    assert store.read(None, lambda q: q.resolve('oauth_grant', code+'-digest'))['tenant_id'] == TENANT
    assert store.read(None, lambda q: q.resolve('oauth_grant', refresh+'-digest'))['kind'] == 'refresh'
    with pytest.raises(StoreError, match='^scope$'):
        store.read(OTHER, lambda q: q.resolve('credential', 'access-digest'))
    # Pilot decision 15877761 permits the same user's lineage across tenants.
    child = browser | {'session_id': str(UUID(int=28)), 'tenant_id': OTHER,
                       'cookie_hash': 'other-cookie', 'parent_session_id': session}
    store.transact(OTHER, 2, event(3), lambda tx: tx.put('browser_sessions', child))
    assert store.read(OTHER, lambda q: q.get('browser_sessions', (child['session_id'],))) == child
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(OTHER, 3, event(4), lambda tx: tx.put('browser_sessions', child | {
            'session_id': str(UUID(int=29)), 'cookie_hash': 'other-invalid', 'auth_profile': 'standard'}))
    assert store.store_version == 3


def test_oidc_allowed_domains_require_canonical_idna_json(store):
    # Extends the OIDC connection round-trip contract to the JIT admission policy.
    connection = str(UUID(int=88))
    row = dict(connection_id=connection, issuer='https://issuer.example', client_id='rp', secret_ref='vault/rp',
               allowed_email_domains='["example.org","xn--bcher-kva.example"]', status='active')
    store.transact(None, 1, event(2), lambda tx: tx.put('oidc_connections', row))
    for invalid in ('', 'example.org', '[ ]', '["Example.org"]', '["bücher.example"]',
                    '["xn--bcher-kva.example","example.org"]', '["example.org","example.org"]',
                    '["example.org", 4]', '["example.org."]'):
        with pytest.raises(StoreError, match='^constraint$'):
            store.transact(None, 2, event(3), lambda tx: tx.put('oidc_connections', row | {'allowed_email_domains': invalid}))
        assert store.store_version == 2
    store.transact(None, 2, event(3), lambda tx: tx.put('oidc_connections', row | {'allowed_email_domains': '[]'}))
    assert store.verify_audit()


def test_unselected_session_and_canonical_absolute_expiry(store, authority_factory):
    user, session = str(UUID(int=60)), str(UUID(int=61))
    browser = dict(session_id=session, tenant_id=None, user_id=user, cookie_hash='no-access-cookie', csrf_hash='csrf',
                   auth_profile='local', connection_id=None, subject=None, authentication_at=AT, issued_at=AT, expires_at=AT,
                   original_not_after=AT, updated_at=AT, revoked_at=None, parent_session_id=None, operator_sign_in_required=0)
    def create(tx):
        tx.put('users', dict(origin='oidc', user_id=user, status='active', email='no-access@example.org', email_normalized='no-access@example.org', created_at=AT, updated_at=AT))
        tx.put('operator_grants', dict(user_id=user, created_by=None, revoked_at=None))
        tx.put('browser_sessions', browser)
    store.transact(None, 1, event(2), create)
    assert store.read(None, lambda q: q.resolve('session', 'no-access-cookie')) == browser
    assert store.read(TENANT, lambda q: q.scan('browser_sessions')) == ()
    for expiry, error in [('2026-11-02T20:00:00.500000Z', 'constraint'),
                           ('2026-11-02T20:00:00Z', 'input'), ('2026-11-02T20:00:00.000000+00:00', 'input')]:
        with pytest.raises(StoreError, match=f'^{error}$'):
            store.transact(None, 2, event(3), lambda tx: tx.put('browser_sessions', browser | {'expires_at': expiry}))
        assert store.store_version == 2
    parent = browser | {'original_not_after': '2026-11-02T20:00:02.000000Z'}
    def prepare(tx):
        tx.scoped(TENANT).put('tenant_members', dict(tenant_id=TENANT, user_id=user, role='member'))
        tx.put('browser_sessions', parent)
    store.transact(None, 2, event(3), prepare)
    selected = browser | dict(session_id=str(UUID(int=62)), tenant_id=TENANT, cookie_hash='selected', parent_session_id=session,
                              original_not_after='2026-11-02T20:00:01.000000Z')
    store.transact(TENANT, 3, event(4), lambda tx: tx.put('browser_sessions', selected))
    assert store.read(TENANT, lambda q: q.get('browser_sessions', (selected['session_id'],))) == selected
    for bad in [selected | {'user_id': USER}, selected | {'original_not_after': '2026-11-02T20:00:03.000000Z'}]:
        with pytest.raises(StoreError, match='^constraint$'):
            store.transact(TENANT, 4, event(5), lambda tx: tx.put('browser_sessions', bad))
    for bad in [parent | {'user_id': USER}, parent | {'original_not_after': '2026-11-02T20:00:00.500000Z'}]:
        with pytest.raises(StoreError, match='^constraint$'):
            store.transact(None, 4, event(5), lambda tx: tx.put('browser_sessions', bad))
        assert store.store_version == 4
    store.transact(None, 4, event(5), lambda tx: tx.put('browser_sessions',
                   parent | {'original_not_after': '2026-11-02T20:00:01.500000Z'}))
    restored = authority_factory(DEPLOYMENT)
    restored.restore(store.snapshot())
    assert restored.read(TENANT, lambda q: q.get('browser_sessions', (selected['session_id'],))) == selected
    assert store.verify_audit()


def test_fake_hot_path_hashes_only_changed_rows():
    store = FakeAuthority(DEPLOYMENT)
    row = dict(user_id=USER, status='active', email='u@example.org', email_normalized='u@example.org', created_at=AT, updated_at=AT, origin='oidc')
    store.transact(None, 0, event(), lambda tx: tx.put('users', row))
    sql = []
    store._db.set_trace_callback(sql.append)
    store.append_audit(event(2))
    store.transact(None, 1, event(3), lambda tx: tx.put('users', row | {'status': 'suspended'}))
    def refused(tx):
        tx.put('users', row)
        tx.put('users', row | {'user_id': OTHER})
    with pytest.raises(StoreError, match='^constraint$'):
        store.transact(None, 2, event(4), refused)
    store.append_audit(event(4))
    def denied(tx):
        tx.put('users', row)
        raise RuntimeError('authorization refused')
    with pytest.raises(RuntimeError, match='authorization refused'):
        store.transact(None, 2, event(5), denied)
    store.append_audit(event(5))
    store._db.set_trace_callback(None)
    assert not [q for q in sql if q.startswith('SELECT * FROM ') and ' WHERE ' not in q]
    assert store.read(None, lambda q: q.get('users', (USER,)))['status'] == 'suspended'
    assert store.verify_audit()


def test_key_types_refuse_before_lookup_or_delete(store):
    for key in [(123,), [USER], (), (USER, 'extra'), (None,)]:
        with pytest.raises(StoreError, match='^input$'):
            store.read(None, lambda q: q.get('users', key))
        with pytest.raises(StoreError, match='^input$'):
            store.transact(None, 1, event(2), lambda tx: tx.delete('users', key))
        assert store.store_version == 1
    assert store.read(None, lambda q: q.get('users', (USER,)))['user_id'] == USER
    assert store.snapshot().store_version == 1


def test_scope_and_resolve_types_refuse_before_sql(store):
    for invalid in [123, [], None]:
        with pytest.raises(StoreError, match='^input$'):
            store.read(None, lambda q: q.resolve('session', invalid))
        with pytest.raises(StoreError, match='^input$'):
            store.read(None, lambda q: q.scoped(invalid))
        if invalid is not None:
            with pytest.raises(StoreError, match='^input$'):
                store.read(invalid, lambda q: q.scan('groups'))
            with pytest.raises(StoreError, match='^input$'):
                store.transact(invalid, 1, event(2), lambda q: None)
    assert store.store_version == 1 and store.verify_audit()


def test_fake_wave1_durable_records():
    from tests.test_authority_store import exercise_wave1_records
    exercise_wave1_records(store.__wrapped__(FakeAuthority),FakeAuthority)


def test_worker_deployment_lease_refuses_live_process_and_quarantines_takeover(store):
    """One deployment owner; expiry alone never starts a successor's effects."""
    from hivemind_authority.jobs import JobRepository
    leases = JobRepository(store)
    with pytest.raises(StoreError, match='^input$'):
        leases.acquire_worker('worker-a', AT, lease_seconds=60, quarantine_seconds=39)
    first = leases.acquire_worker('worker-a', AT, lease_seconds=60, quarantine_seconds=40)
    assert first['term'] == 1
    with pytest.raises(StoreError, match='^worker_already_active$'):
        leases.acquire_worker('worker-b', '2026-11-02T20:00:01.000000Z', lease_seconds=60, quarantine_seconds=40)
    with pytest.raises(StoreError):
        store.transact(None, store.store_version, event(900), lambda tx: tx.put('worker_lease',
            dict(first) | {'worker_id': 'worker-b', 'term': 2}))
    with pytest.raises(StoreError):
        store.transact(None, store.store_version, event(901), lambda tx: tx.delete('worker_lease', (1,)))
    renewed = leases.heartbeat_worker('worker-a', 1, '2026-11-02T20:00:30.000000Z', lease_seconds=60)
    assert renewed['lease_until'] == '2026-11-02T20:01:30.000000Z'
    next_owner = leases.acquire_worker('worker-b', '2026-11-02T20:01:31.000000Z', lease_seconds=60, quarantine_seconds=40)
    assert next_owner['term'] == 2
    assert next_owner['not_before'] == '2026-11-02T20:02:10.000000Z'
    with pytest.raises(StoreError, match='^worker_quarantined$'):
        leases.check_worker('worker-b', 2, '2026-11-02T20:02:09.000000Z')
    leases.check_worker('worker-b', 2, '2026-11-02T20:02:10.000000Z')
    with pytest.raises(StoreError, match='^lease_lost$'):
        leases.check_worker('worker-a', 1, '2026-11-02T20:02:10.000000Z')
    with pytest.raises(StoreError, match='^lease_lost$'):
        leases.heartbeat_worker('worker-a', 1, '2026-11-02T20:01:32.000000Z', lease_seconds=60)
    with pytest.raises(StoreError, match='^worker_already_active$'):
        leases.acquire_worker('worker-c', '2026-11-02T20:01:32.000000Z', lease_seconds=60, quarantine_seconds=40)


def test_fenced_memory_audit_checks_deployment_lease_even_when_job_lease_is_live(store):
    from hivemind_authority.jobs import JobRepository
    job_id = str(UUID(int=985))
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(980), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {}, AT)
    jobs.acquire_worker('worker-a', AT, lease_seconds=10, quarantine_seconds=40)
    jobs.claim(TENANT, 'worker-a', AT, lease_seconds=60)
    binding = dict(job_id=job_id, job_term=1, worker_id='worker-a', worker_term=1)
    valid = event(981, action='mid.write', outcome='committed', detail=json.dumps(binding))
    store.append_audit(valid, fence=(job_id, 1, 'worker-a', 1))
    later = '2026-11-02T20:00:11.000000Z'
    jobs.acquire_worker('worker-b', later, lease_seconds=30, quarantine_seconds=40)
    stale = event(982, action='mid.write', outcome='attempted', at_utc=later, detail=json.dumps(binding))
    with pytest.raises(StoreError, match='^lease_lost$'):
        store.append_audit(stale, fence=(job_id, 1, 'worker-a', 1))
    assert store.read(None, lambda q: q.audit_event(stale.event_id)) is None


@pytest.mark.parametrize('operation', ['put', 'delete'])
def test_takeover_refusal_settles_uncertain_worker_effect_but_not_unrelated_effect(store, operation):
    """A takeover refusal settles both attempt and uncertainty for one bound effect."""
    # Search: extend the existing transactional fence witness to DELETE; a
    # caller must not be able to force a false takeover outcome directly.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(989), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, 'job-one', 'team', 'consolidation', {}, AT)
    jobs.acquire_worker('worker-a', AT, lease_seconds=10, quarantine_seconds=40)
    jobs.claim(TENANT, 'worker-a', AT, lease_seconds=60)
    base = str(UUID(int=990))
    detail = dict(space_id='team', object_key='team/bank/note.md', content_sha256='a' * 64,
                  content_bytes=4, effect=operation, job_id='job-one', job_term=1,
                  worker_id='worker-a', worker_term=1, settles_event_id=base)
    attempted = replace(event(991, action='mid.write', outcome='attempted', detail=json.dumps(detail)),
                        event_id=str(uuid5(UUID(base), 'attempted')))
    uncertain = replace(attempted, event_id=str(uuid5(UUID(base), 'uncertain')), outcome='uncertain')
    store.append_audit(attempted, fence=('job-one', 1, 'worker-a', 1))
    store.append_audit(uncertain, fence=('job-one', 1, 'worker-a', 1))
    count = lambda: store.read(None, lambda q: q.audit_count(None, 'team', '1970-01-01T00:00:00.000000Z',
        outcomes=('attempted', 'uncertain'), unsettled_only=True)[0])
    assert count() == 1
    with pytest.raises(StoreError):
        store.transact(TENANT, store.store_version, event(992), lambda tx: tx.put('jobs',
            dict(tx.get('jobs', ('job-one',))) | {'state': 'succeeded', 'lease_owner': None, 'lease_until': None}))
    refusal = replace(attempted, event_id=str(uuid5(UUID(base), 'takeover')), outcome='refused',
                      detail=json.dumps(detail | {'reason': 'takeover'}, sort_keys=True, separators=(',', ':')))
    with pytest.raises(StoreError):
        store.append_audit(refusal)
    jobs.acquire_worker('worker-b', '2026-11-02T20:00:11.000000Z', lease_seconds=100, quarantine_seconds=40)
    with pytest.raises(StoreError, match='^lease_lost$'):
        store.append_takeover_audit(replace(refusal, at_utc='2026-11-02T20:00:49.000000Z'), owner='worker-b', term=2)
    refusal = replace(refusal, at_utc='2026-11-02T20:00:51.000000Z')
    with pytest.raises(StoreError, match='^lease_lost$'):
        store.append_takeover_audit(refusal, owner='worker-a', term=1)
    bad_detail = json.loads(refusal.detail) | {'content_sha256': 'b' * 64}
    with pytest.raises(StoreError, match='^input$'):
        store.append_takeover_audit(replace(refusal, detail=json.dumps(bad_detail, sort_keys=True, separators=(',', ':'))), owner='worker-b', term=2)
    if operation == 'delete':
        with pytest.raises(StoreError, match='^input$'):
            store.append_takeover_audit(refusal, owner='worker-b', term=2)
        committed = replace(refusal, event_id=base, outcome='committed',
                            detail=json.dumps({k: v for k, v in detail.items() if k != 'settles_event_id'},
                                              sort_keys=True, separators=(',', ':')))
        with pytest.raises(StoreError, match='^input$'):
            store.append_takeover_audit(committed, owner='worker-b', term=2)
        assert count() == 1
        return
    store.append_takeover_audit(refusal, owner='worker-b', term=2)
    assert count() == 0
    committed = replace(refusal, event_id=base, outcome='committed',
                        detail=json.dumps({k: v for k, v in detail.items() if k != 'settles_event_id'},
                                          sort_keys=True, separators=(',', ':')))
    with pytest.raises(StoreError, match='^conflict$'):
        store.append_takeover_audit(committed, owner='worker-b', term=2)


@pytest.mark.asyncio
async def test_dispatcher_settles_its_own_held_effect_and_runs_the_space_again(store, monkeypatch):
    """#3133: the running dispatcher, not a restart, settles its own held write and frees the lane.

    Search: test_dispatcher_backs_off_a_space_blocked_by_an_unsettled_effect (the dispatcher
    only backs off; the effect is settled by hand). Gap: the dispatcher's own sweep, its
    timing bound (job lease end + 40 s quarantine + one 15 s sweep) and the reclaim.
    """
    import asyncio
    from datetime import datetime, timedelta
    from hashlib import sha256
    from types import SimpleNamespace
    from hivemind_authority.jobs import JobRepository
    from live_mem import worker as module
    from live_mem.core.job_fence import CURRENT_WORKER_FENCE

    def at(seconds):
        moment = datetime.fromisoformat(AT) + timedelta(seconds=seconds)
        return moment.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    clock = [at(0)]
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(2101), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store, clock=lambda: clock[0])
    jobs.enqueue(TENANT, 'held', 'team', 'consolidation', {}, AT)
    jobs.enqueue(TENANT, 'waiting', 'team', 'consolidation', {}, AT)
    jobs.acquire_worker('worker', AT, lease_seconds=3600, quarantine_seconds=40)
    body, key, base = b'body', 'team/bank/held.md', str(UUID(int=2102))
    detail = dict(space_id='team', object_key=key, content_sha256=sha256(body).hexdigest(),
                  content_bytes=len(body), effect='put', job_id='held', job_term=1,
                  worker_id='worker', worker_term=1, settles_event_id=base)
    objects = {}

    class Objects:
        async def read_exact_bytes(self, name, *, max_bytes):
            return objects.get(name)

    ran, passes = [], [0]
    async def handle(job):
        ran.append(job['job_id'])
        if job['job_id'] == 'held':
            # The write lands, its settlement is lost: the attempt stays open.
            worker.effects.note(base, tenant=TENANT, space='team', job_id='held', job_term=1, effect='put')
            store.append_audit(replace(event(2103, action='mid.write', outcome='attempted', target_id=key,
                                             at_utc=clock[0], detail=json.dumps(detail)),
                                       event_id=str(uuid5(UUID(base), 'attempted'))),
                               fence=('held', 1, 'worker', 1))
            objects[key] = body
        return {'status': 'ok'}
    wait = asyncio.wait
    async def no_idle(waiters, *, timeout=None, return_when=asyncio.ALL_COMPLETED):
        return await wait(waiters, timeout=0 if timeout == 1 else timeout, return_when=return_when)
    monkeypatch.setattr(asyncio, 'wait', no_idle)
    stop, done_at = asyncio.Event(), []
    async def call(method, *args, **kwargs):
        if method == store.read and getattr(args[1], '__name__', '') == 'inventory':
            passes[0] += 1
            if passes[0] > 1:
                clock[0] = at(passes[0] - 1)  # One second per dispatcher pass.
            if jobs.status(TENANT, 'waiting')['state'] == 'succeeded' or passes[0] > 400:
                done_at.append(clock[0])
                stop.set()
        return method(*args, **kwargs)
    worker = module.JobWorker(jobs, {'consolidation': handle}, owner='worker', clock=lambda: clock[0],
                              store_call=call, storage=Objects())
    token = CURRENT_WORKER_FENCE.set((jobs, 'worker', 1, lambda: clock[0], lambda: pytest.fail('fail-stop')))
    try:
        assert await asyncio.wait_for(module._dispatch(worker, SimpleNamespace(halted=asyncio.Event()), stop,
                                                       once=False), 10) == []
    finally:
        CURRENT_WORKER_FENCE.reset(token)
    assert ran == ['held', 'waiting']
    assert store.read(None, lambda q: q.audit_event(base))['outcome'] == 'committed'
    held = jobs.status(TENANT, 'held')
    assert (held['state'], held['error_code']) == ('dead_letter', 'lease_expired')
    assert jobs.status(TENANT, 'waiting')['state'] == 'succeeded' and len(worker.effects) == 0
    # Held at t=0 (its lease ends there): settled 40 s later, at the latest one sweep after.
    assert done_at and done_at[0] <= at(40 + 15 + 2), done_at
    assert store.verify_audit()


@pytest.mark.asyncio
async def test_a_stalled_evidence_read_holds_back_only_its_own_space(store):
    """#3133 round 1 F1: one slow storage read must not stop the other held spaces.

    Search: the dispatcher test above settles one entry; no case had two entries or a
    read that does not return. Gap: isolation between entries and no duplicate read.
    """
    import asyncio
    from datetime import datetime, timedelta
    from hashlib import sha256
    from hivemind_authority.jobs import JobOwnershipConflict, JobRepository
    from live_mem import worker as module
    from live_mem.core.job_fence import CURRENT_WORKER_FENCE

    def at(seconds):
        moment = datetime.fromisoformat(AT) + timedelta(seconds=seconds)
        return moment.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    clock = [at(0)]
    def spaces(tx):
        for name in ('slow', 'fast'):
            tx.put('spaces', dict(space_id=name, tenant_id=TENANT, owner_user_id=None, kind='common',
                   created_at=AT, status_changed_at=AT, retired_at=None, status='active'))
    store.transact(TENANT, 1, event(2201), spaces)
    jobs = JobRepository(store, clock=lambda: clock[0])
    jobs.acquire_worker('worker', AT, lease_seconds=3600, quarantine_seconds=40)
    body, objects, reads, gate = b'body', {}, [], asyncio.Event()

    class Objects:
        async def read_exact_bytes(self, name, *, max_bytes):
            reads.append(name)
            if name.startswith('slow/'):
                await gate.wait()  # A GET that keeps the sweep waiting.
            return objects.get(name)

    async def inline(method, *args, **kwargs):
        return method(*args, **kwargs)  # The in-memory store is thread-affine.
    worker = module.JobWorker(jobs, {}, owner='worker', clock=lambda: clock[0], storage=Objects(),
                              store_call=inline)
    targets = {}
    for n, name in enumerate(('slow', 'fast')):
        jobs.enqueue(TENANT, name, name, 'consolidation', {}, AT)
        assert jobs.claim(TENANT, 'worker', AT, lease_seconds=60, worker_term=1, candidate=(name, name))
        base, key = str(UUID(int=2210 + n)), f'{name}/bank/a.md'
        detail = dict(space_id=name, object_key=key, content_sha256=sha256(body).hexdigest(),
                      content_bytes=len(body), effect='put', job_id=name, job_term=1,
                      worker_id='worker', worker_term=1, settles_event_id=base)
        worker.effects.note(base, tenant=TENANT, space=name, job_id=name, job_term=1, effect='put')
        store.append_audit(replace(event(2220 + n, action='mid.write', outcome='attempted', target_id=key,
                                         detail=json.dumps(detail)), event_id=str(uuid5(UUID(base), 'attempted'))),
                           fence=(name, 1, 'worker', 1))
        objects[key], targets[name] = body, base
        with pytest.raises(JobOwnershipConflict):
            jobs.succeed(TENANT, name, 'worker', 1, AT, {'status': 'ok'})
        jobs.hold(TENANT, name, 'worker', 1, AT, {'cause': 'effect_unsettled', 'phase': 'settlement'})
    clock[0] = at(40)
    settled = []
    token = CURRENT_WORKER_FENCE.set((jobs, 'worker', 1, lambda: clock[0], lambda: pytest.fail('fail-stop')))
    try:
        first = asyncio.create_task(worker.reconcile_own_effects(
            on_released=lambda tenant, space: settled.append(space)))
        for _ in range(50):
            await asyncio.sleep(0)
            if settled:
                break
        # The healthy space is settled while the other read still waits.
        assert settled == ['fast'] and not first.done()
        assert store.read(None, lambda q: q.audit_event(targets['fast']))['outcome'] == 'committed'
        assert store.read(None, lambda q: q.audit_event(targets['slow'])) is None
        # A later sweep does not start the stalled read again.
        assert await asyncio.wait_for(worker.reconcile_own_effects(), 2) == set()
        assert reads.count('slow/bank/a.md') == 1
        gate.set()
        assert await asyncio.wait_for(first, 5) == {(TENANT, 'fast'), (TENANT, 'slow')}
    finally:
        CURRENT_WORKER_FENCE.reset(token)
    assert settled == ['fast', 'slow'] and len(worker.effects) == 0
    assert worker._reconciling == {}
    assert store.read(None, lambda q: q.audit_event(targets['slow']))['outcome'] == 'committed'
    assert store.verify_audit()


@pytest.mark.asyncio
async def test_overlapping_sweeps_start_one_reconciliation_per_effect(store):
    """#3133 round 2: two sweeps overlapping on the deployment check share one read per effect.

    Search: test_a_stalled_evidence_read_holds_back_only_its_own_space starts its second
    sweep after the first registered its tasks. Gap: a second sweep that selects entries
    while the first still awaits its fence check, and a finished task that must not drop
    another task's record.
    """
    import asyncio
    from datetime import datetime, timedelta
    from hashlib import sha256
    from hivemind_authority.jobs import JobOwnershipConflict, JobRepository
    from live_mem import worker as module
    from live_mem.core.job_fence import CURRENT_WORKER_FENCE

    def at(seconds):
        moment = datetime.fromisoformat(AT) + timedelta(seconds=seconds)
        return moment.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    clock = [at(0)]
    store.transact(TENANT, 1, event(2301), lambda tx: tx.put('spaces', dict(
        space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common', created_at=AT,
        status_changed_at=AT, retired_at=None, status='active')))
    jobs = JobRepository(store, clock=lambda: clock[0])
    jobs.acquire_worker('worker', AT, lease_seconds=3600, quarantine_seconds=40)
    jobs.enqueue(TENANT, 'held', 'team', 'consolidation', {}, AT)
    assert jobs.claim(TENANT, 'worker', AT, lease_seconds=60, worker_term=1)
    body, key, base = b'body', 'team/bank/a.md', str(UUID(int=2302))
    reads, gate, checks = [], asyncio.Event(), []

    class Objects:
        async def read_exact_bytes(self, name, *, max_bytes):
            reads.append(name)
            await gate.wait()
            return body

    async def inline(method, *args, **kwargs):
        return method(*args, **kwargs)
    worker = module.JobWorker(jobs, {}, owner='worker', clock=lambda: clock[0], storage=Objects(), store_call=inline)
    check = worker._check_global
    async def slow_check():
        checks.append(True)
        for _ in range(5):
            await asyncio.sleep(0)  # The other sweep runs meanwhile.
        await check()
    worker._check_global = slow_check
    detail = dict(space_id='team', object_key=key, content_sha256=sha256(body).hexdigest(), content_bytes=len(body),
                  effect='put', job_id='held', job_term=1, worker_id='worker', worker_term=1, settles_event_id=base)
    worker.effects.note(base, tenant=TENANT, space='team', job_id='held', job_term=1, effect='put')
    store.append_audit(replace(event(2303, action='mid.write', outcome='attempted', target_id=key,
                                     detail=json.dumps(detail)), event_id=str(uuid5(UUID(base), 'attempted'))),
                       fence=('held', 1, 'worker', 1))
    with pytest.raises(JobOwnershipConflict):
        jobs.succeed(TENANT, 'held', 'worker', 1, AT, {'status': 'ok'})
    jobs.hold(TENANT, 'held', 'worker', 1, AT, {'cause': 'effect_unsettled', 'phase': 'settlement'})
    clock[0] = at(40)
    token = CURRENT_WORKER_FENCE.set((jobs, 'worker', 1, lambda: clock[0], lambda: pytest.fail('fail-stop')))
    try:
        sweeps = [asyncio.create_task(worker.reconcile_own_effects()) for _ in range(2)]
        for _ in range(30):
            await asyncio.sleep(0)
        assert len(checks) == 2 and reads == [key] and list(worker._reconciling) == [base]
        gate.set()
        results = await asyncio.wait_for(asyncio.gather(*sweeps), 5)
    finally:
        CURRENT_WORKER_FENCE.reset(token)
    assert sorted(map(len, results)) == [0, 1] and reads == [key]
    assert worker._reconciling == {} and len(worker.effects) == 0
    assert store.read(None, lambda q: q.audit_event(base))['outcome'] == 'committed'


@pytest.mark.parametrize('operation', ['put', 'delete'])
def test_live_worker_settles_its_own_attempt_only_after_the_job_lease_quarantine(store, operation):
    """#3133: the same worker term may settle its own attempt, once no request of the job can land.

    Search: the takeover witness above covers an earlier term only (a same-term settlement
    was refused as `input`). Gap: the store-side fence of the in-process reconciliation, on
    every backend: job lease plus the 40 s physical quarantine, same job term, same worker.
    """
    from hivemind_authority.jobs import JobRepository
    from datetime import datetime, timedelta

    def at(seconds):
        moment = datetime.fromisoformat(AT) + timedelta(seconds=seconds)
        return moment.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(1989), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, 'job-own', 'team', 'consolidation', {}, AT)
    jobs.acquire_worker('worker-a', AT, lease_seconds=3600, quarantine_seconds=40)
    assert jobs.claim(TENANT, 'worker-a', AT, lease_seconds=60, worker_term=1)['lease_until'] == at(60)
    base = str(UUID(int=1990))
    detail = dict(space_id='team', object_key='team/bank/note.md', content_sha256='a' * 64,
                  content_bytes=4, effect=operation, job_id='job-own', job_term=1,
                  worker_id='worker-a', worker_term=1, settles_event_id=base)
    attempted = replace(event(1991, action='mid.write', outcome='attempted', detail=json.dumps(detail)),
                        event_id=str(uuid5(UUID(base), 'attempted')))
    store.append_audit(attempted, fence=('job-own', 1, 'worker-a', 1))
    count = lambda: store.read(None, lambda q: q.audit_count(None, 'team', '1970-01-01T00:00:00.000000Z',
        outcomes=('attempted', 'uncertain'), unsettled_only=True)[0])
    committed = replace(attempted, event_id=base, outcome='committed', detail=json.dumps(
        {k: v for k, v in detail.items() if k != 'settles_event_id'}, sort_keys=True, separators=(',', ':')))
    refusal = replace(attempted, event_id=str(uuid5(UUID(base), 'takeover')), outcome='refused',
                      detail=json.dumps(detail | {'reason': 'takeover'}, sort_keys=True, separators=(',', ':')))
    if operation == 'delete':
        # #1826: no object evidence settles a DELETE, for an earlier or the current term.
        for row in (committed, refusal):
            with pytest.raises(StoreError, match='^input$'):
                store.append_takeover_audit(replace(row, at_utc=at(200)), owner='worker-a', term=1)
        assert count() == 1
        return
    # While the job lease is live, and for 40 s after it ended, a request may still land.
    for moment in (at(30), at(99.999999)):
        for row in (committed, refusal):
            with pytest.raises(StoreError, match='^worker_quarantined$'):
                store.append_takeover_audit(replace(row, at_utc=moment), owner='worker-a', term=1)
    # A settlement whose body is not exactly the attempt's (here another worker id) is refused.
    foreign = detail | {'worker_id': 'worker-z'}
    with pytest.raises(StoreError, match='^input$'):
        store.append_takeover_audit(replace(committed, at_utc=at(100), detail=json.dumps(
            {k: v for k, v in foreign.items() if k != 'settles_event_id'}, sort_keys=True, separators=(',', ':'))),
            owner='worker-a', term=1)
    with pytest.raises(StoreError, match='^lease_lost$'):
        store.append_takeover_audit(replace(refusal, at_utc=at(100)), owner='worker-b', term=1)
    store.append_takeover_audit(replace(refusal, at_utc=at(100)), owner='worker-a', term=1)
    assert count() == 0
    with pytest.raises(StoreError, match='^conflict$'):
        store.append_takeover_audit(replace(committed, at_utc=at(101)), owner='worker-a', term=1)
    assert store.verify_audit()


def test_durable_job_work_and_creation_time_cannot_change_after_enqueue(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(995), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, 'job-immutable', 'team', 'consolidation', {'subject': 'original'}, AT)
    for update in ({'work': {'subject': 'other'}}, {'created_at': '2026-11-02T20:00:01.000000Z'}):
        def alter(tx):
            row = dict(tx.get('jobs', ('job-immutable',)))
            row['payload'] = json.dumps(json.loads(row['payload']) | update, sort_keys=True, separators=(',', ':'))
            tx.put('jobs', row)
        with pytest.raises(StoreError):
            store.transact(TENANT, store.store_version, event(996), alter)
    assert json.loads(jobs.get(TENANT, 'job-immutable')['payload'])['work'] == {'subject': 'original'}


@pytest.mark.parametrize('kind', ['consolidation', 'gc'])
def test_succeeded_job_discards_private_work_but_keeps_status(store, kind):
    # Search: test_durable_job_work_and_creation_time_cannot_change_after_enqueue
    # covers immutable queued work, not scrubbing at successful completion.
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(998), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    work = {'requested_by': AGENT, 'selected': '', 'identity': {'private': 'discard-me'},
            'options': {'selected_keys': ['team/live/a.md', 'team/live/b.md'], 'expected': 'discard-token'},
            'trigger': {'kind': 'discard-trigger'}}
    jobs.enqueue(TENANT, 'scrub-job', 'team', kind, work, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=30)
    def forge(tx):
        row = dict(tx.get('jobs', ('scrub-job',)))
        body = json.loads(row['payload'])
        body['work'] = {'requested_by': 'other', 'selected': ''}
        row.update(state='succeeded', lease_owner=None, lease_until=None,
                   payload=json.dumps(body, sort_keys=True, separators=(',', ':')))
        tx.put('jobs', row)
    with pytest.raises(StoreError):
        store.transact(TENANT, store.store_version, event(999), forge)
    result = {'status': 'ok'}
    if kind == 'gc':
        with pytest.raises(StoreError, match='^constraint$'):
            jobs.succeed(TENANT, 'scrub-job', 'worker', 1, AT,
                         {'status': 'ok', 'deleted_note_keys': ['team/live/not-selected.md']})
        assert json.loads(jobs.get(TENANT, 'scrub-job')['payload'])['work'] == work
        result['deleted_note_keys'] = ['team/live/a.md']
    jobs.succeed(TENANT, 'scrub-job', 'worker', 1, AT, result)
    payload = json.loads(jobs.get(TENANT, 'scrub-job')['payload'])
    assert payload['work']['requested_by'] == AGENT and payload['work']['selected'] == ''
    assert 'discard-me' not in json.dumps(payload) and 'discard-token' not in json.dumps(payload)
    assert 'trigger' not in payload['work']
    assert 'team/live/b.md' not in json.dumps(payload)
    assert jobs.status(TENANT, 'scrub-job')['result'] == result
    from live_mem.core.durable_queue import DurableConsolidationQueue
    projected = DurableConsolidationQueue._project(jobs.get(TENANT, 'scrub-job'))
    assert projected['requested_by'] == AGENT and projected['result'] == result
    jobs.enqueue(TENANT, 'dead-job', 'team', kind, work, AT)
    for attempt in (1, 2, 3):
        jobs.claim(TENANT, 'worker', AT, lease_seconds=30)
        jobs.fail(TENANT, 'dead-job', 'worker', attempt, AT, 'worker_failed')
    dead = jobs.get(TENANT, 'dead-job')
    assert dead['state'] == 'dead_letter' and json.loads(dead['payload'])['work'] == work
    if kind == 'consolidation':
        # #3121: only the worker-checked note-threshold trigger of a global
        # automatic job survives completion; any other shape is still dropped.
        trigger = {'kind': 'note_threshold', 'threshold': 3, 'source': 'space', 'eligible_notes': 4,
                   'space_created_at': AT}
        automatic = {'requested_by': 'automatic', 'selected': '', 'trigger': trigger,
                     'identity': {'space_created_at': AT, 'private': 'discard-me'}}
        cases = [(automatic, True), (automatic | {'selected': AGENT}, False),
                 (automatic | {'requested_by': AGENT}, False),
                 (automatic | {'identity': {'space_created_at': '2026-11-02T19:00:00.000000Z'}}, False)]
        cases += [(automatic | {'trigger': trigger | change}, False) for change in (
            {'kind': 'manual'}, {'threshold': 0}, {'threshold': True}, {'eligible_notes': -1},
            {'source': 'agent'}, {'extra': 'discard-token'})]
        cases += [(automatic | {'trigger': {k: v for k, v in trigger.items() if k != 'source'}}, False)]
        for index, (shaped, kept) in enumerate(cases):
            job_id = f'auto-job-{index}'
            jobs.enqueue(TENANT, job_id, 'team', kind, shaped, AT)
            jobs.claim(TENANT, 'worker', AT, lease_seconds=30)
            jobs.succeed(TENANT, job_id, 'worker', 1, AT, {'status': 'ok'})
            payload = json.loads(jobs.get(TENANT, job_id)['payload'])
            assert payload['work'] == {key: shaped[key] for key in ('requested_by', 'selected')} | (
                {'trigger': trigger} if kept else {}), (index, payload['work'])
            assert 'discard' not in json.dumps(payload)
            projected = DurableConsolidationQueue._project(jobs.get(TENANT, job_id))
            assert projected.get('trigger') == (trigger if kept else None), index
    assert store.verify_audit()


@pytest.mark.parametrize('status', ['ok', 'error', 'partial', 'cancelled', 'not_needed', 'disabled',
                                    'not_applicable', 'not_run'])
def test_durable_consolidation_keeps_only_attempted_compaction_timings(store, status):
    # Search (#3121): rg "auto_compaction|_safe_result" tests/. The durable
    # worker witness (test_actual_automation_durable_worker) proves the real
    # producer's ok/error/cancelled outcomes; none covers each status's shape,
    # malformed timings, or a record stored before the timings were kept.
    from hivemind_authority.jobs import JobRepository
    from live_mem.core.durable_queue import DurableConsolidationQueue
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(868), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    attempted = status in ('ok', 'error', 'partial', 'cancelled')
    # The compaction observer's own format: datetime.isoformat() with +00:00.
    timings = {'started_at': '2026-11-02T20:00:01.250000+00:00', 'finished_at': '2026-11-02T20:00:02+00:00'}
    canonical = {'started_at': '2026-11-02T20:00:01.250000Z', 'finished_at': '2026-11-02T20:00:02.000000Z'}
    cases = [(timings, canonical if attempted else {}),
             ({'started_at': timings['finished_at'], 'finished_at': timings['started_at']}, {}),
             ({'started_at': timings['started_at']}, {}),
             ({'started_at': '2026-11-02T20:00:01.250000', 'finished_at': timings['finished_at']}, {}),
             ({'started_at': 1, 'finished_at': timings['finished_at']}, {}),
             ({'started_at': 'not a time', 'finished_at': timings['finished_at']}, {})]
    for index, (given, kept) in enumerate(cases):
        job_id = f'timed-{index}'
        jobs.enqueue(TENANT, job_id, 'team', 'consolidation', {'requested_by': AGENT, 'selected': ''}, AT)
        jobs.claim(TENANT, 'worker', AT, lease_seconds=10)
        report = {'status': status, 'files_total': 2, 'files_over_limit': 1, 'private': 'discard-me'} | given
        jobs.succeed(TENANT, job_id, 'worker', 1, AT, {'status': 'ok', 'notes_processed': 1,
                                                       'auto_compaction': report})
        followup = jobs.status(TENANT, job_id)['result']['auto_compaction']
        assert followup == {'status': status, 'files_total': 2, 'files_over_limit': 1} | kept, (index, followup)
        assert DurableConsolidationQueue._project(jobs.get(TENANT, job_id))['result']['auto_compaction'] == followup
    # A record stored before #3121 has neither the timings nor the trigger: it
    # still reads, unchanged.
    row = jobs.get(TENANT, 'timed-0')
    body = json.loads(row['payload'])
    for key in ('started_at', 'finished_at'):
        body['result']['auto_compaction'].pop(key, None)
    legacy = dict(row, payload=json.dumps(body, sort_keys=True, separators=(',', ':')))
    assert JobRepository.project(legacy)['result']['auto_compaction'] == {
        'status': status, 'files_total': 2, 'files_over_limit': 1}
    assert 'trigger' not in DurableConsolidationQueue._project(legacy)
    # A stored timing the sanitizer would not have written still fails closed.
    body['result']['auto_compaction'].update(timings if attempted else canonical)
    forged = dict(row, payload=json.dumps(body, sort_keys=True, separators=(',', ':')))
    with pytest.raises(StoreError, match='^constraint$'):
        JobRepository.project(forged)


def test_job_sequence_advances_past_existing_batch(store):
    from hivemind_authority.jobs import JobRepository
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    def seed(tx):
        tx.put('spaces', space)
        for seq in range(1, 6):
            tx.put('jobs', dict(job_id=f'older-{seq}', tenant_id=TENANT, space_id='team', kind='historical',
                state='succeeded', lease_owner=None, lease_until=None, lease_term=0, attempts=1,
                enqueue_seq=seq, payload='legacy'))
    store.transact(TENANT, 1, event(997), seed)
    row = JobRepository(store).enqueue(TENANT, 'new-job', 'team', 'consolidation', {}, AT)
    assert row['enqueue_seq'] == 6
