"""Core's versioned read seam over the shared authority-store contract."""
import asyncio
from dataclasses import dataclass
from time import perf_counter
from uuid import UUID
import threading
import time
from types import MappingProxyType
import pytest
import httpx

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.loader import AuthoritySnapshot
from hivemind_authority.protocol import Audit, StoreError, Table
from hivemind_authority.sqlite import SQLiteAuthority
from live_mem.core.auth_runtime import AuthRuntime
from live_mem.core.authority_reads import SnapshotQueries


DEPLOYMENT = str(UUID(int=1, version=4))
TENANT = str(UUID(int=2))
AT = '2026-11-02T20:00:00.000000Z'


def test_runtime_authority_snapshot_reuses_version_and_refreshes_after_commit():
    authority = FakeAuthority(DEPLOYMENT)
    runtime = object.__new__(AuthRuntime)
    runtime.authority = authority
    runtime._authority_snapshot_loader = None

    first = runtime.authority_snapshot()
    assert first.store_version == 0
    assert first.deployment['deployment_id'] == DEPLOYMENT
    assert first.deployment['store_version'] == 0
    assert 'singleton' not in first.deployment
    assert 'audit_anchor_hash' not in first.deployment
    assert runtime.authority_snapshot() is first
    first_reader = runtime.authority_reader()
    assert first_reader.snapshot is first
    assert runtime.authority_reader() is first_reader

    audit = Audit(str(UUID(int=3)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'tenant.create', 'tenant', TENANT, 'success')
    authority.transact(None, 0, audit, lambda tx: tx.put(
        'tenants', dict(tenant_id=TENANT, name='fixture', status='active')))

    updated = runtime.authority_snapshot()
    assert updated.store_version == 1
    assert updated is not first
    assert runtime.authority_reader().snapshot is updated
    assert runtime.authority_reader() is not first_reader
    assert updated.tables['tenants'][0]['tenant_id'] == TENANT


def test_deployment_projection_includes_future_columns_and_excludes_audit_anchors():
    from hivemind_authority.loader import SnapshotLoader

    authority = FakeAuthority(DEPLOYMENT)
    try:
        authority._db.execute('ALTER TABLE deployment ADD COLUMN future_projection INTEGER NOT NULL DEFAULT 7')
        authority._db.execute('ALTER TABLE deployment ADD COLUMN audit_anchor_probe TEXT')
        direct = authority.read(None, lambda q: dict(q.deployment()))
        snapshot = SnapshotLoader(authority).load()
        assert direct['future_projection'] == 7
        assert snapshot.deployment['future_projection'] == 7
        assert 'audit_anchor_probe' not in direct
        assert 'audit_anchor_probe' not in snapshot.deployment
        assert 'singleton' not in direct and 'singleton' not in snapshot.deployment
    finally:
        authority._db.close()


def test_authority_snapshot_read_during_two_second_write_is_not_blocked(tmp_path, record_property, *, _qualify=False):
    authority = SQLiteAuthority(tmp_path / 'authority.sqlite', DEPLOYMENT)
    runtime = object.__new__(AuthRuntime)
    runtime.authority = authority
    runtime._authority_snapshot_loader = None
    assert runtime.authority_reader().store_version == 0

    entered = threading.Event()
    result = []

    def write():
        audit = Audit(str(UUID(int=4)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                      'tenant.create', 'tenant', TENANT, 'success')

        def command(tx):
            tx.put('tenants', dict(tenant_id=TENANT, name='fixture', status='active'))
            entered.set()
            time.sleep(2)

        result.append(authority.transact(None, 0, audit, command))

    from tests.authority_timing import REFERENCE_SAMPLES
    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert entered.wait(1)
        # The reference job reads nine times during the same write (#3092).
        reads_ms = []
        for _ in range(REFERENCE_SAMPLES if _qualify else 1):
            started = time.perf_counter()
            reader = runtime.authority_reader()
            reads_ms.append((time.perf_counter() - started) * 1000)
            assert reader.store_version == 0
            assert reader.scan('tenants') == ()
        assert writer.is_alive()
        writer.join(3)
        assert not writer.is_alive()
        assert result == [None]
        refreshed = runtime.authority_reader()
        assert refreshed.store_version == 1
        assert [row['tenant_id'] for row in refreshed.scan('tenants')] == [TENANT]
        record_property('snapshot_read_during_write_ms', reads_ms)
        if _qualify:
            from tests.authority_timing import assert_one_outlier_budget, qualify_latency
            qualify_latency(record_property)
            print('snapshot_read_during_write_ms=[' + ', '.join(f'{read:.3f}' for read in reads_ms) + ']')
            assert_one_outlier_budget(reads_ms, 15, 'snapshot read during a two-second write')
        else:
            record_property('latency_qualification', 'NOT RUN (reference job only)')
    finally:
        writer.join(3)
        authority.close()


def test_snapshot_queries_preserve_tenant_scope_and_resolve_contract():
    first_user, second_user = str(UUID(int=10)), str(UUID(int=11))
    revoked_user = str(UUID(int=13))
    rows = {name: () for name in Table.__args__}
    rows['tenants'] = (
        MappingProxyType(dict(tenant_id=TENANT)),
        MappingProxyType(dict(tenant_id=str(UUID(int=12)))),
    )
    rows['tenant_members'] = (
        MappingProxyType(dict(tenant_id=TENANT, user_id=first_user, revoked_at=None)),
        MappingProxyType(dict(tenant_id=str(UUID(int=12)), user_id=second_user, revoked_at=None)),
        MappingProxyType(dict(tenant_id=TENANT, user_id=revoked_user, revoked_at=AT)),
    )
    rows['users'] = (
        MappingProxyType(dict(user_id=first_user)),
        MappingProxyType(dict(user_id=second_user)),
        MappingProxyType(dict(user_id=revoked_user)),
    )
    rows['credentials'] = (
        MappingProxyType(dict(credential_id=str(UUID(int=20)), tenant_id=TENANT, secret_hash='first')),
        MappingProxyType(dict(credential_id=str(UUID(int=21)), tenant_id=str(UUID(int=12)), secret_hash='second')),
    )
    rows['browser_sessions'] = (
        MappingProxyType(dict(session_id=str(UUID(int=30)), tenant_id=None, cookie_hash='unselected')),
        MappingProxyType(dict(session_id=str(UUID(int=31)), tenant_id=TENANT, cookie_hash='selected')),
    )
    rows['local_challenges'] = (
        MappingProxyType(dict(challenge_id=str(UUID(int=40)), user_id=first_user)),
    )
    rows['command_receipts'] = (
        MappingProxyType(dict(parent_request_id='global', tenant_id=None)),
        MappingProxyType(dict(parent_request_id='tenant', tenant_id=TENANT)),
    )
    rows['groups'] = (
        MappingProxyType(dict(group_id=str(UUID(int=50)), tenant_id=TENANT, status='active')),
        MappingProxyType(dict(group_id=str(UUID(int=51)), tenant_id=TENANT, status='deleted')),
    )
    rows['group_members'] = (
        MappingProxyType(dict(group_id=str(UUID(int=50)), member_kind='user', member_id=first_user, tenant_id=TENANT)),
        MappingProxyType(dict(group_id=str(UUID(int=51)), member_kind='user', member_id=first_user, tenant_id=TENANT)),
    )
    rows['oauth_grants'] = (
        MappingProxyType(dict(grant_id='refresh-1', tenant_id=TENANT, kind='refresh',
                              resulting_credential_id='oauth-credential')),
        MappingProxyType(dict(grant_id='refresh-2', tenant_id=TENANT, kind='refresh',
                              resulting_credential_id='oauth-credential')),
        MappingProxyType(dict(grant_id='code', tenant_id=TENANT, kind='code',
                              resulting_credential_id='oauth-credential')),
    )
    reader = SnapshotQueries(AuthoritySnapshot(7, MappingProxyType(rows), MappingProxyType({})))

    assert reader.store_version == 7
    assert [row['cookie_hash'] for row in reader.scan('browser_sessions')] == ['unselected']
    assert reader.resolve('credential', 'second')['tenant_id'] == str(UUID(int=12))
    assert [row['parent_request_id'] for row in reader.scan('command_receipts')] == ['global']
    assert reader.get('local_challenges', (str(UUID(int=40)),))['user_id'] == first_user
    with pytest.raises(StoreError, match='scope'):
        reader.scan('credentials')

    scoped = reader.scoped(TENANT)
    assert [row['user_id'] for row in scoped.scan('users')] == [first_user]
    assert [row['user_id'] for row in scoped.scan('tenant_members')] == [first_user]
    assert scoped.get('users', (revoked_user,)) is None
    assert [row['secret_hash'] for row in scoped.scan('credentials')] == ['first']
    assert scoped.get('credentials', (str(UUID(int=20)),))['secret_hash'] == 'first'
    assert [row['parent_request_id'] for row in scoped.scan('command_receipts')] == ['tenant']
    assert scoped.active_groups_for_user(first_user) == {str(UUID(int=50))}
    assert [row['grant_id'] for row in scoped.refresh_grants_for_credential('oauth-credential')] == [
        'refresh-1', 'refresh-2']
    with pytest.raises(StoreError, match='scope'):
        scoped.scan('local_challenges')
    with pytest.raises(StoreError, match='scope'):
        scoped.resolve('credential', 'first')
    with pytest.raises(StoreError, match='scope'):
        reader.scoped(str(UUID(int=99)))


@dataclass(frozen=True)
class _Context:
    marker: str


def _graph_runtime(authority, *, spaces=44, owned=False, oauth=False, stale_refresh_rows=0):
    from types import SimpleNamespace
    from live_mem.core.auth_browser import hashed
    from live_mem.core.auth_runtime import AuthRuntime

    caller, transport = str(UUID(int=101)), str(UUID(int=102))
    caller_credential, transport_credential = str(UUID(int=103)), str(UUID(int=104))
    user, session = str(UUID(int=201, version=4)), str(UUID(int=202, version=4))
    audit = Audit(str(UUID(int=105)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'install', 'deployment', DEPLOYMENT, 'success')

    def seed(tx):
        tx.put('tenants', dict(tenant_id=TENANT, name='fixture', status='active'))
        tx.put('users', dict(user_id=user, status='active', origin='local', email='reader@example.org',
                             email_normalized='reader@example.org', created_at=AT, updated_at=AT))
        tx.scoped(TENANT).put('tenant_members', dict(tenant_id=TENANT, user_id=user, role='member'))
        tx.scoped(TENANT).put('browser_sessions', dict(session_id=session, tenant_id=TENANT, user_id=user,
            cookie_hash=hashed('session-cookie'), csrf_hash='csrf', connection_id=None, subject=None,
            auth_profile='local', authentication_at=AT, issued_at=AT,
            expires_at='2027-11-02T20:00:00.000000Z', original_not_after='2027-11-02T20:00:00.000000Z',
            updated_at=AT, revoked_at=None, parent_session_id=None))
        scoped = tx.scoped(TENANT)
        for agent, credential, secret in ((caller, caller_credential, 'caller'),
                                          (transport, transport_credential, 'transport')):
            scoped.put('agents', dict(agent_id=agent, tenant_id=TENANT, name=agent,
                                      kind='owned' if owned and agent == caller else 'system',
                                      status='active', owner_user_id=user if owned and agent == caller else None,
                                      revision=1))
            scoped.put('credentials', dict(credential_id=credential, tenant_id=TENANT,
                                           kind='internal' if secret == 'transport' else 'oauth' if oauth else 'agent',
                                           principal_kind='agent', principal_id=agent, secret_hash=hashed(secret),
                                           not_after=None, revoked_at=None))
        if oauth:
            client_id, family_id, refresh_id = (str(UUID(int=value)) for value in (106, 107, 108))
            scope, resource, issuer, policy_sha = ('hivemind:read hivemind:write',
                'https://memory.example/resource', 'https://issuer.example', 'f' * 64)
            scoped.put('oauth_clients', dict(client_id=client_id, tenant_id=TENANT,
                protocol_client_id='fixture-client', client_kind='native_public', registration_mode='static',
                redirect_uris='[]', scope=scope, resource_uri=resource, policy_sha256=policy_sha,
                metadata_sha256=None, revision=1, status='active'))
            common = dict(tenant_id=TENANT, client_id=client_id, user_id=user, agent_id=caller,
                secret_hash=None, session_id=None, parent_id=None, replacement_id=None,
                redirect_uri='https://app.example/callback', code_challenge=None, scope=scope,
                resource_uri=resource, issuer=issuer, audience=resource, protocol_client_id='fixture-client',
                policy_sha256=policy_sha, client_revision=1, issued_at=AT,
                expires_at='2027-11-02T20:00:00.000000Z', original_not_after='2027-11-02T20:00:00.000000Z',
                consumed_at=None, revoked_at=None, resulting_credential_id=None)
            scoped.put('oauth_grants', dict(common, grant_id=family_id, kind='family', family_id=None))
            scoped.put('oauth_grants', dict(common, grant_id=refresh_id, kind='refresh', family_id=family_id,
                                            resulting_credential_id=caller_credential))
            for index in range(stale_refresh_rows):
                scoped.put('oauth_grants', dict(common, grant_id=str(UUID(int=10000 + index)),
                    kind='refresh', family_id=family_id, consumed_at=AT))
        tx.put('agent_operator_grants', dict(agent_id=transport, origin='install', created_by=None, revoked_at=None))
        for index in range(spaces):
            space_id = f'space-{index:02d}'
            scoped.put('spaces', dict(space_id=space_id, tenant_id=TENANT, owner_user_id=None, kind='common',
                                      created_at=AT, retired_at=None, status='active', status_changed_at=AT))
            if index < spaces - 1:
                scoped.put('grants', dict(grant_id=str(UUID(int=1000 + index)), tenant_id=TENANT,
                    subject_kind='agent', subject_id=caller, scope_kind='space', scope_id=space_id,
                    level='read', created_by=None, revoked_at=None))
                scoped.put('grants', dict(grant_id=str(UUID(int=2000 + index)), tenant_id=TENANT,
                    subject_kind='user', subject_id=user, scope_kind='space', scope_id=space_id,
                    level='read', created_by=user, revoked_at=None))

    authority.transact(None, authority.store_version, audit, seed)
    runtime = object.__new__(AuthRuntime)
    runtime.authority = authority
    runtime._authority_snapshot_loader = None
    runtime._authority_reader_cache = None
    runtime.state = 'ready'
    runtime._store_only = True
    runtime.installed = SimpleNamespace(policy=SimpleNamespace(deployment_id=DEPLOYMENT))
    runtime.native = SimpleNamespace(oauth=(SimpleNamespace(policy=SimpleNamespace(
        issuer='https://issuer.example', resource='https://memory.example/resource')) if oauth else None))
    runtime.clock = lambda: AT
    runtime._adopted_current = SimpleNamespace(root_sha256='a' * 64, snapshot=SimpleNamespace(
        revision=1, operation_id=str(UUID(int=106)), storage_context=_Context('fixture'),
        resources=SimpleNamespace(personal_spaces=())))
    async def no_archive_pin(space_id, incarnation=None):
        return []
    runtime._pinned_archive = no_archive_pin
    return runtime, 'transport', 'caller', session, user


def test_graph_check_p95_and_snapshot_admission(tmp_path, record_property, *, _qualify=False):
    runtime, transport, caller, session, user = _graph_runtime(SQLiteAuthority(tmp_path / 'read-path.sqlite', DEPLOYMENT))
    try:
        readings = []
        for _ in range(40):
            started = perf_counter()
            result = asyncio.run(runtime.graph_read(transport, caller, 'a' * 64, DEPLOYMENT))
            readings.append((perf_counter() - started) * 1000)
        p95 = sorted(readings)[int(len(readings) * .95) - 1]
        assert len(result['readable_space_ids']) == 43
        assert result['identity']['capability_id'] is None
        from live_mem.core.memory_id import derive_memory_id
        session_value = dict(session_id=session, user_id=user, binding_id=None,
            space_id='space-00', memory_id=derive_memory_id('space-00'))
        session_times = []
        for _ in range(40):
            started = perf_counter()
            session_result = asyncio.run(runtime.session_graph_read(session_value))
            session_times.append((perf_counter() - started) * 1000)
            assert session_result['decision'] == 'allowed'
            assert session_result['memory_ids'] == [session_value['memory_id']]
        session_p95 = sorted(session_times)[int(len(session_times) * .95) - 1]
        record_property('graph_check_p95_ms', p95)
        record_property('session_graph_read_p95_ms', session_p95)
        if _qualify:
            from tests.authority_timing import qualify_latency
            qualify_latency(record_property)
            # Printed so passing runs also leave their distribution in the log.
            print(f'graph_check_p95_ms={p95:.3f} session_graph_read_p95_ms={session_p95:.3f} '
                  'graph_check_ms=[' + ', '.join(f'{reading:.3f}' for reading in readings) + '] '
                  'session_graph_read_ms=[' + ', '.join(f'{reading:.3f}' for reading in session_times) + ']')
            assert p95 < 7.5, f'check p95 was {p95:.3f} ms'
            assert session_p95 < 15, f'session-read p95 was {session_p95:.3f} ms'
        else:
            record_property('latency_qualification', 'NOT RUN (reference job only)')
    finally:
        runtime.authority.close()


def test_graph_check_median_on_five_hundred_spaces(record_property, *, _qualify=False):
    runtime, transport, caller, _, _ = _graph_runtime(
        FakeAuthority(DEPLOYMENT), spaces=500, owned=True)
    try:
        readings = []
        for _ in range(31):
            started = perf_counter()
            result = asyncio.run(runtime.graph_read(transport, caller, 'a' * 64, DEPLOYMENT))
            readings.append((perf_counter() - started) * 1000)
        median = sorted(readings)[len(readings) // 2]
        assert len(result['readable_space_ids']) == 499
        from tests.authority_timing import qualify_latency
        record_property('graph_check_median_ms', median)
        if _qualify:
            qualify_latency(record_property)
            print(f'graph_check_median_ms={median:.3f} graph_check_ms=[' + ', '.join(f'{reading:.3f}' for reading in readings) + ']')
            assert median < 30, f'500-space check median was {median:.3f} ms'
        else:
            record_property('latency_qualification', 'NOT RUN (reference job only)')
    finally:
        runtime.authority._db.close()


def test_graph_check_median_on_five_hundred_spaces_keeps_system_caller(record_property, *, _qualify=False):
    runtime, transport, caller, _, _ = _graph_runtime(FakeAuthority(DEPLOYMENT), spaces=500)
    try:
        readings = []
        for _ in range(31):
            started = perf_counter()
            result = asyncio.run(runtime.graph_read(transport, caller, 'a' * 64, DEPLOYMENT))
            readings.append((perf_counter() - started) * 1000)
        median = sorted(readings)[len(readings) // 2]
        assert len(result['readable_space_ids']) == 499
        from tests.authority_timing import qualify_latency
        record_property('graph_check_median_ms', median)
        if _qualify:
            qualify_latency(record_property)
            print(f'graph_check_median_ms={median:.3f} graph_check_ms=[' + ', '.join(f'{reading:.3f}' for reading in readings) + ']')
            assert median < 30, f'500-space system check median was {median:.3f} ms'
        else:
            record_property('latency_qualification', 'NOT RUN (reference job only)')
    finally:
        runtime.authority._db.close()


def test_graph_reply_keeps_current_oauth_scope_as_a_ceiling():
    from live_mem.core.auth_policy import RuntimeRefusal
    runtime, transport, caller, _, _ = _graph_runtime(FakeAuthority(DEPLOYMENT), spaces=2, owned=True, oauth=True)
    def change(number, command):
        runtime.authority.transact(None, runtime.authority.store_version,
            Audit(str(UUID(int=number)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'test.oauth_ceiling', 'tenant', TENANT, 'success'), command)
    def grants(tx):
        q = tx.scoped(TENANT)
        for row in q.scan('grants'):
            q.put('grants', dict(row, level='manage'))
    def scope(tx):
        q = tx.scoped(TENANT)
        for row in q.scan('oauth_grants'):
            q.put('oauth_grants', dict(row, scope='hivemind:read'))
    def revoke(tx):
        q = tx.scoped(TENANT)
        for row in q.scan('oauth_grants'):
            if row['kind'] == 'family':
                q.put('oauth_grants', dict(row, revoked_at=AT))
    def reply():
        return asyncio.run(runtime.graph_read(transport, caller, 'a' * 64, DEPLOYMENT))
    try:
        change(601, grants)
        assert list(reply()['actions'].values()) == [['read', 'write']]
        change(602, scope)
        assert list(reply()['actions'].values()) == [['read']]
        change(603, revoke)
        with pytest.raises(RuntimeRefusal, match='auth_runtime_authority'):
            reply()
    finally:
        runtime.authority._db.close()


def test_graph_check_median_on_five_hundred_oauth_spaces_with_stale_refresh_rows(record_property, *, _qualify=False):
    runtime, transport, caller, _, _ = _graph_runtime(
        FakeAuthority(DEPLOYMENT), spaces=500, owned=True, oauth=True, stale_refresh_rows=300)
    try:
        readings = []
        for _ in range(31):
            started = perf_counter()
            result = asyncio.run(runtime.graph_read(transport, caller, 'a' * 64, DEPLOYMENT))
            readings.append((perf_counter() - started) * 1000)
        median = sorted(readings)[len(readings) // 2]
        assert len(result['readable_space_ids']) == 499
        from tests.authority_timing import qualify_latency
        record_property('graph_check_median_ms', median)
        if _qualify:
            qualify_latency(record_property)
            print(f'graph_check_median_ms={median:.3f} graph_check_ms=[' + ', '.join(f'{reading:.3f}' for reading in readings) + ']')
            assert median < 30, f'500-space OAuth check median was {median:.3f} ms'
        else:
            record_property('latency_qualification', 'NOT RUN (reference job only)')
    finally:
        runtime.authority._db.close()


def test_graph_check_uses_store_authority_without_pinning_to_old_root(tmp_path):
    from live_mem.core.auth_policy import RuntimeRefusal
    from live_mem.core.authority_reads import graph_read

    runtime, transport, caller, _, _ = _graph_runtime(SQLiteAuthority(tmp_path / 'refusal.sqlite', DEPLOYMENT))
    async def root_must_not_be_read():
        raise AssertionError('store-mode /check must not read the Root')
    runtime.current = root_must_not_be_read
    try:
        result = asyncio.run(graph_read(runtime, transport, caller, 'a' * 64, DEPLOYMENT))
        assert result['authority'] == 'store'
        assert result['store_version'] == runtime.authority.store_version
        assert len(result['readable_space_ids']) == 43
        assert 'read' in result['actions']['space-00']
        assert not {'snapshot_sha256', 'revision', 'operation_id', 'context'} & result.keys()
        anonymous = asyncio.run(graph_read(runtime, transport, None, 'a' * 64, DEPLOYMENT))
        assert anonymous['identity'] is None and anonymous['readable_space_ids'] == [] and anonymous['actions'] == {}
        assert not {'snapshot_sha256', 'revision', 'operation_id', 'context'} & anonymous.keys()
        with pytest.raises(RuntimeRefusal, match='auth_runtime_authority'):
            asyncio.run(graph_read(runtime, transport, 'unknown-caller', 'a' * 64, DEPLOYMENT))
        with pytest.raises(RuntimeRefusal, match='auth_runtime_authority'):
            asyncio.run(graph_read(runtime, transport, transport, 'a' * 64, DEPLOYMENT))
        refreshed = asyncio.run(graph_read(runtime, transport, caller, 'c' * 64, DEPLOYMENT))
        assert refreshed['store_version'] == result['store_version']
    finally:
        runtime.authority.close()


@pytest.mark.asyncio
async def test_internal_routes_keep_contract_shapes_and_map_authority_refusals(tmp_path, monkeypatch):
    import json
    from live_mem.auth.graph_read import GraphReadRouter, PATH, TICKETS
    from live_mem.core.memory_id import derive_memory_id

    runtime, transport, caller, session, user = _graph_runtime(SQLiteAuthority(tmp_path / 'routes.sqlite', DEPLOYMENT))
    monkeypatch.setattr('live_mem.core.auth_runtime.get_auth_runtime', lambda: runtime)

    async def post(path, value, bearer='transport'):
        pending = [{'type': 'http.request', 'body': json.dumps(value, separators=(',', ':')).encode(),
                    'more_body': False}]
        sent = []

        async def receive():
            return pending.pop(0)

        async def send(message):
            sent.append(message)

        scope = {'type': 'http', 'path': path, 'raw_path': path.encode(), 'method': 'POST',
                 'auth17_transport_bearer': bearer}
        await GraphReadRouter(None)(scope, receive, send)
        return sent[0]['status'], json.loads(sent[1]['body'])

    try:
        check = dict(version=1, deployment_id=DEPLOYMENT, snapshot_sha256='a' * 64, caller_bearer=caller)
        status, body = await post(PATH, check)
        assert status == 200
        assert set(body) == {'version', 'authority', 'deployment_id', 'store_version',
                             'identity', 'readable_space_ids', 'actions', 'auth_mode', 'auth_mode_epoch'}
        assert (body['auth_mode'], body['auth_mode_epoch']) == ('on', 0)  # #1777: the store's window
        assert body['authority'] == 'store' and body['store_version'] == runtime.authority.store_version
        assert not {'snapshot_sha256', 'revision', 'operation_id', 'context'} & body.keys()
        async def root_must_not_be_read():
            raise AssertionError('store-mode /check must not read the Root')
        runtime.current = root_must_not_be_read
        status, body = await post(PATH, dict(check, snapshot_sha256='b' * 64))
        assert status == 200 and body['authority'] == 'store'
        status, body = await post(PATH, dict(check, caller_bearer='unknown-caller'))
        assert (status, body) == (403, {'error': 'auth_runtime_authority'})

        session_read = dict(version=1, deployment_id=DEPLOYMENT, session_id=session, user_id=user,
            binding_id=None, space_id='space-00', memory_id=derive_memory_id('space-00'))
        runtime.installed.policy.deployment_id = str(UUID(int=999, version=4))
        status, body = await post(TICKETS + 'session-read', session_read)
        assert status == 200
        assert body == {'decision': 'allowed', 'memory_ids': [derive_memory_id('space-00')], 'job_access': 'own'}
        status, body = await post(TICKETS + 'session-read', session_read, bearer='unknown-transport')
        assert (status, body) == (403, {'error': 'auth_runtime_authority'})
    finally:
        runtime.authority.close()


def test_graph_check_finishes_during_two_second_write(tmp_path, record_property, *, _qualify=False):
    import threading

    runtime, transport, caller, _, _ = _graph_runtime(SQLiteAuthority(tmp_path / 'concurrent-read.sqlite', DEPLOYMENT))
    authority = runtime.authority
    entered = threading.Event()
    audit = Audit(str(UUID(int=107)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'fixture.write', 'deployment', DEPLOYMENT, 'success')

    def write():
        def command(tx):
            scoped = tx.scoped(TENANT)
            grant_id = str(UUID(int=1000))
            scoped.put('grants', dict(scoped.get('grants', (grant_id,))) | {'revoked_at': AT})
            entered.set()
            time.sleep(2)
        authority.transact(None, authority.store_version, audit, command)

    from tests.authority_timing import REFERENCE_SAMPLES
    writer = threading.Thread(target=write)
    writer.start()
    try:
        assert entered.wait(1)
        # The reference job checks nine times during the same write (#3092).
        # Dropping the loader and reader caches makes every sample load the
        # authority from SQLite while the write transaction is open.
        reads_ms = []
        for _ in range(REFERENCE_SAMPLES if _qualify else 1):
            runtime._authority_snapshot_loader = None
            runtime._authority_reader_cache = None
            started = perf_counter()
            result = asyncio.run(runtime.graph_read(transport, caller, 'a' * 64, DEPLOYMENT))
            reads_ms.append((perf_counter() - started) * 1000)
            assert result['readable_space_ids'] == [f'space-{index:02d}' for index in range(43)]
        assert writer.is_alive()
        writer.join(3)
        assert not writer.is_alive()
        updated = asyncio.run(runtime.graph_read(transport, caller, 'a' * 64, DEPLOYMENT))
        assert len(updated['readable_space_ids']) == 42
        record_property('graph_read_during_write_ms', reads_ms)
        if _qualify:
            from tests.authority_timing import assert_one_outlier_budget, qualify_latency
            qualify_latency(record_property)
            print('graph_read_during_write_ms=[' + ', '.join(f'{read:.3f}' for read in reads_ms) + ']')
            assert_one_outlier_budget(reads_ms, 15, 'Graph check during a two-second write')
        else:
            record_property('latency_qualification', 'NOT RUN (reference job only)')
    finally:
        writer.join(3)
        authority.close()


def test_snapshot_backed_internal_route_contracts(monkeypatch, tmp_path):
    from live_mem.auth.graph_read import GraphReadRouter
    from live_mem.core import auth_runtime
    from live_mem.core.memory_id import derive_memory_id

    runtime, transport, caller, session, user = _graph_runtime(
        SQLiteAuthority(tmp_path / 'route-contracts.sqlite', DEPLOYMENT))
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)

    async def transport_scope(scope, receive, send):
        scope['auth17_transport_bearer'] = transport
        await GraphReadRouter(None)(scope, receive, send)

    async def exercise():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=transport_scope),
                                     base_url='http://core.test') as client:
            check = await client.post('/_internal/auth17/check', json=dict(
                version=1, deployment_id=DEPLOYMENT, snapshot_sha256='a' * 64,
                caller_bearer=caller))
            proof = await client.post('/_internal/auth17/tickets/session-read', json=dict(
                version=1, deployment_id=DEPLOYMENT, session_id=session, user_id=user,
                binding_id=None, space_id='space-00', memory_id=derive_memory_id('space-00')))
            return check, proof

    try:
        check, proof = asyncio.run(exercise())
        assert check.status_code == 200
        assert set(check.json()) == {'version', 'authority', 'deployment_id', 'store_version',
                                     'identity', 'readable_space_ids', 'actions', 'auth_mode', 'auth_mode_epoch'}
        assert check.json()['authority'] == 'store'
        assert not {'snapshot_sha256', 'revision', 'operation_id', 'context'} & check.json().keys()
        assert set(check.json()['identity']) == {'mode', 'credential_id', 'token_hash', 'agent_id',
                                                 'association_revision', 'capability_id'}
        assert proof.status_code == 200
        assert set(proof.json()) == {'decision', 'memory_ids', 'job_access'}
        assert proof.json()['decision'] == 'allowed' and proof.json()['job_access'] == 'own'
    finally:
        runtime.authority.close()


@pytest.mark.asyncio
async def test_integrated_graph_read_uses_actual_store_runtime_without_legacy_owner(tmp_path, monkeypatch):
    from live_mem.config import Settings
    from live_mem.core.auth_browser import hashed
    from live_mem.core.auth_runtime import AuthRuntime
    from hivemind_authority.install import bootstrap
    from dataclasses import replace
    deployment = str(UUID(int=501, version=4))
    tenant = str(UUID(int=502, version=4))
    owner = str(UUID(int=503, version=4))
    agent = str(UUID(int=504, version=4))
    credential = str(UUID(int=505, version=4))
    store = SQLiteAuthority(tmp_path / 'authority.sqlite', deployment)
    audit = Audit(str(UUID(int=506, version=4)), AT, 'system', deployment,
                  'system', deployment, 'install', 'deployment', deployment, 'success')
    bootstrap(store, deployment_id=deployment, tenant_id=tenant, user_id=owner,
              owner_email='owner@example.org', now=AT, audit=audit, internal_secret='internal-test')
    def seed(tx):
        tx.put('users', dict(tx.get('users', (owner,))) | {'status': 'active'})
        tx = tx.scoped(tenant)
        tx.put('spaces', dict(space_id='team', tenant_id=tenant, owner_user_id=None, kind='common',
                              created_at=AT, retired_at=None, status='active', status_changed_at=AT))
        tx.put('agents', dict(agent_id=agent, tenant_id=tenant, name='agent', revision=1,
                              kind='system', status='active', owner_user_id=None))
        tx.put('credentials', dict(credential_id=credential, tenant_id=tenant, kind='agent', principal_kind='agent',
                                   principal_id=agent, secret_hash=hashed('caller-test'), not_after=None, revoked_at=None))
        tx.put('grants', dict(grant_id=str(UUID(int=507, version=4)), tenant_id=tenant, subject_kind='agent',
                              subject_id=agent, scope_kind='space', scope_id='team', level='read',
                              created_by=None, revoked_at=None))
        tx.put('grants', dict(grant_id=str(UUID(int=511, version=4)), tenant_id=tenant, subject_kind='user',
                              subject_id=owner, scope_kind='space', scope_id='team', level='read',
                              created_by=None, revoked_at=None))
        tx.put('browser_sessions', dict(session_id=str(UUID(int=510, version=4)), tenant_id=tenant, user_id=owner,
            cookie_hash=hashed('session-cookie'), csrf_hash='csrf', connection_id=None, subject=None,
            auth_profile='local', authentication_at=AT, issued_at=AT, expires_at='2027-11-02T20:00:00.000000Z',
            original_not_after='2027-11-02T20:00:00.000000Z', updated_at=AT, revoked_at=None, parent_session_id=None))
    store.transact(None, 1, replace(audit, event_id=str(UUID(int=508, version=4)), action='fixture.seed'), seed)
    runtime = AuthRuntime(Settings.model_construct(), None, None, lambda: AT, authority=store)
    runtime.state = 'ready'
    result = await runtime.graph_read('internal-test', 'caller-test', 'a' * 64, deployment)
    assert result['authority'] == 'store' and result['readable_space_ids'] == ['team']
    assert not hasattr(runtime, 'owner') and not hasattr(runtime, 'installed')
    from live_mem.auth.graph_read import GraphReadRouter
    from live_mem.auth.middleware import AuthMiddleware
    from live_mem.core.memory_id import derive_memory_id
    monkeypatch.setattr('live_mem.core.auth_runtime.get_auth_runtime', lambda: runtime)
    app = AuthMiddleware(GraphReadRouter(None))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://core.test') as client:
        headers = {'Authorization': 'Bearer internal-test'}
        check = await client.post('/_internal/auth17/check', headers=headers, json=dict(
            version=1, deployment_id=deployment, snapshot_sha256='a' * 64, caller_bearer='caller-test'))
        assert check.status_code == 200 and check.json()['readable_space_ids'] == ['team']
        invalid = await client.post('/_internal/auth17/check', headers={'Authorization': 'Bearer caller-test'},
            json=dict(version=1, deployment_id=deployment, snapshot_sha256='a' * 64, caller_bearer='caller-test'))
        assert invalid.status_code == 401
        session = await client.post('/_internal/auth17/tickets/session-read', headers=headers, json=dict(
            version=1, deployment_id=deployment, session_id=str(UUID(int=509, version=4)), user_id=owner,
            binding_id=None, space_id='team', memory_id=derive_memory_id('team')))
        assert session.status_code == 403
        session = await client.post('/_internal/auth17/tickets/session-read', headers=headers, json=dict(
            version=1, deployment_id=deployment, session_id=str(UUID(int=510, version=4)), user_id=owner,
            binding_id=None, space_id='team', memory_id=derive_memory_id('team')))
        assert session.status_code == 200 and session.json()['decision'] == 'allowed'
        internal = store.read(None, lambda q: q.resolve('credential', hashed('internal-test')))
        store.transact(tenant, store.store_version,
            replace(audit, event_id=str(UUID(int=512, version=4)), action='credential.revoke'),
            lambda tx: tx.put('credentials', dict(internal) | {'revoked_at': AT}))
        check = await client.post('/_internal/auth17/check', headers=headers, json=dict(
            version=1, deployment_id=deployment, snapshot_sha256='a' * 64, caller_bearer='caller-test'))
        assert check.status_code == 401
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['fake', 'sqlite'])
@pytest.mark.parametrize('oidc', [False, True])
async def test_portal_session_binding_authorizes_graph_read(tmp_path, monkeypatch, backend, oidc):
    from live_mem.auth.browser import COOKIE
    from live_mem.auth.portal_session import portal_identity
    from live_mem.core.control_errors import ControlError
    from live_mem.core.memory_id import derive_memory_id

    store = FakeAuthority(DEPLOYMENT) if backend == 'fake' else SQLiteAuthority(tmp_path / 'read.sqlite', DEPLOYMENT)
    runtime, _, _, session_id, user_id = _graph_runtime(store, spaces=2)
    connection_id = str(UUID(int=301, version=4)) if oidc else None
    if oidc:
        def bind(tx):
            tx.put('oidc_connections', dict(connection_id=connection_id, issuer='https://id.example',
                client_id='client', secret_ref='sealed', allowed_email_domains='[]', status='active'))
            tx.put('oidc_bindings', dict(connection_id=connection_id, subject='subject', user_id=user_id,
                status='active', linked_at=AT))
            scoped = tx.scoped(TENANT)
            row = dict(scoped.get('browser_sessions', (session_id,)))
            scoped.delete('browser_sessions', (session_id,))
            scoped.put('browser_sessions', row | {'connection_id': connection_id, 'subject': 'subject',
                                                   'auth_profile': 'standard'})
        store.transact(None, store.store_version,
            Audit(str(UUID(int=302)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'fixture.bind', 'deployment', DEPLOYMENT, 'success'), bind)
    monkeypatch.setattr('live_mem.core.auth_runtime.get_auth_runtime', lambda: runtime)
    scope = {'type': 'http', 'method': 'GET', 'path': '/api/tool', 'scheme': 'https',
             'headers': [(b'host', b'core.example'), (b'cookie', (COOKIE + '=session-cookie').encode())]}
    if backend == 'sqlite':
        loop_thread = threading.get_ident()
        read = store.read
        def off_loop(*args):
            assert threading.get_ident() != loop_thread
            return read(*args)
        monkeypatch.setattr(store, 'read', off_loop)
    try:
        status, identity = await portal_identity(scope)
        assert status == 200
        ticket = {key: identity[key] for key in ('session_id', 'user_id', 'binding_id')}
        ticket.update(space_id='space-00', memory_id=derive_memory_id('space-00'))
        assert (await runtime.session_graph_read(ticket))['decision'] == 'allowed'
        assert identity['binding_id'] == connection_id
        with pytest.raises(ControlError, match='control_authority'):
            await runtime.session_graph_read(ticket | {'binding_id': str(UUID(int=303, version=4))})
        if oidc:
            with pytest.raises(ControlError, match='control_authority'):
                await runtime.session_graph_read(ticket | {'binding_id': None})
        with pytest.raises(ControlError, match='control_authority'):
            await runtime.session_graph_read(ticket | {'space_id': 'space-01', 'memory_id': derive_memory_id('space-01')})
    finally:
        if backend == 'sqlite':
            store.close()


def test_cached_sqlite_snapshot_does_not_open_connections(tmp_path, monkeypatch):
    from hivemind_authority.loader import SnapshotLoader
    authority = SQLiteAuthority(tmp_path / 'cached.sqlite', DEPLOYMENT)
    try:
        loader = SnapshotLoader(authority)
        first = loader.load()
        opened = []
        connect = authority._connect
        def counted():
            opened.append(None)
            return connect()
        monkeypatch.setattr(authority, '_connect', counted)
        for _ in range(100):
            assert loader.load() is first
        assert opened == []
    finally:
        authority.close()


@pytest.mark.parametrize('writer_kind', ['connection', 'process'])
def test_cached_snapshot_observes_external_grant_revocation(tmp_path, writer_kind):
    from hivemind_authority.loader import SnapshotLoader
    import subprocess
    import sys
    authority = SQLiteAuthority(tmp_path / 'revocation.sqlite', DEPLOYMENT)
    runtime, *_ = _graph_runtime(authority)
    try:
        loader = SnapshotLoader(authority)
        first = loader.load()
        grant = next(r for r in first.tables['grants'] if r['subject_kind'] == 'agent')
        grant_id = grant['grant_id']
        from live_mem.core.auth_policy import store_admit, store_credential_actions
        from live_mem.core.auth_browser import hashed
        identity = store_admit(SnapshotQueries(first), 'credential', hashed('caller'), AT)
        assert 'read' in store_credential_actions(SnapshotQueries(first), identity, grant['scope_id'])
        program = '''
from hivemind_authority.sqlite import SQLiteAuthority
from hivemind_authority.protocol import Audit
import sys
store = SQLiteAuthority(sys.argv[1], sys.argv[2])
def revoke(tx):
    q = tx.scoped(sys.argv[3])
    row = q.get('grants', (sys.argv[4],))
    q.put('grants', dict(row) | {'revoked_at': sys.argv[5]})
try:
    store.transact(None, store.store_version,
        Audit(sys.argv[6], sys.argv[5], 'system', sys.argv[2], 'system', sys.argv[2],
              'grant.revoke', 'grant', sys.argv[4], 'success'), revoke)
finally:
    store.close()
'''
        args = [str(authority.path), DEPLOYMENT, TENANT, grant_id, AT, str(UUID(int=9001))]
        if writer_kind == 'process':
            subprocess.run([sys.executable, '-c', program, *args], check=True)
        else:
            other = SQLiteAuthority(authority.path, DEPLOYMENT)
            try:
                def revoke(tx):
                    q = tx.scoped(TENANT)
                    q.put('grants', dict(q.get('grants', (grant_id,))) | {'revoked_at': AT})
                other.transact(None, other.store_version,
                    Audit(args[-1], AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                          'grant.revoke', 'grant', grant_id, 'success'), revoke)
            finally:
                other.close()
        current = loader.load()
        assert current.store_version == first.store_version + 1
        assert next(r for r in current.tables['grants'] if r['grant_id'] == grant_id)['revoked_at'] == AT
        # Exercise the policy decision through the runtime's fresh reader too.
        before = next(r for r in first.tables['grants'] if r['grant_id'] == grant_id)
        assert before['revoked_at'] is None
        assert 'read' not in store_credential_actions(runtime.authority_reader(), identity, grant['scope_id'])
    finally:
        authority.close()


def test_cached_snapshot_rechecks_audit_damage_without_version_change(tmp_path):
    from hivemind_authority.loader import SnapshotLoader
    import sqlite3
    authority = SQLiteAuthority(tmp_path / 'damaged.sqlite', DEPLOYMENT)
    try:
        loader = SnapshotLoader(authority)
        first = loader.load()
        with sqlite3.connect(authority.path) as other:
            other.execute('PRAGMA ignore_check_constraints=ON')
            other.execute('UPDATE deployment SET audit_anchor_seq=-1')
        for _ in range(2):
            with pytest.raises(StoreError, match='^audit$'):
                loader.load()
        assert first.store_version == 0
    finally:
        authority.close()


@pytest.mark.asyncio
async def test_async_snapshot_rebuild_runs_off_event_loop(tmp_path, monkeypatch):
    from hivemind_authority.loader import SnapshotLoader
    authority = SQLiteAuthority(tmp_path / 'async.sqlite', DEPLOYMENT)
    try:
        loader = SnapshotLoader(authority)
        original = authority.read
        loop_thread = threading.get_ident()
        def read(*args):
            assert threading.get_ident() != loop_thread
            return original(*args)
        monkeypatch.setattr(authority, 'read', read)
        first = await loader.aload()
        assert await loader.aload() is first
        event = Audit(str(UUID(int=9002)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                      'tenant.create', 'tenant', TENANT, 'success')
        await asyncio.to_thread(authority.transact, None, 0, event,
            lambda tx: tx.put('tenants', dict(tenant_id=TENANT, name='async', status='active')))
        assert (await loader.aload()).store_version == 1
    finally:
        authority.close()


def test_snapshot_token_captured_before_read_observes_racing_commit(tmp_path, monkeypatch):
    from hivemind_authority.loader import SnapshotLoader
    store = SQLiteAuthority(tmp_path / 'race.sqlite', DEPLOYMENT)
    other = SQLiteAuthority(store.path, DEPLOYMENT)
    try:
        loader = SnapshotLoader(store)
        read = store.read
        injected = False
        def racing(scope, callback):
            nonlocal injected
            result = read(scope, callback)
            if not injected:
                injected = True
                event = Audit(str(UUID(int=9010)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                              'tenant.create', 'tenant', TENANT, 'success')
                other.transact(None, 0, event, lambda tx: tx.put('tenants',
                    dict(tenant_id=TENANT, name='racing', status='active')))
            return result
        monkeypatch.setattr(store, 'read', racing)
        assert loader.load().store_version == 0
        assert loader.load().store_version == 1
    finally:
        other.close()
        store.close()


@pytest.mark.asyncio
async def test_cached_authentication_is_not_starved_by_default_executor(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    store = SQLiteAuthority(tmp_path / 'isolated.sqlite', DEPLOYMENT)
    runtime, *_ = _graph_runtime(store)
    released, entered = threading.Event(), threading.Event()
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(pool)
    def blocked_storage():
        entered.set()
        released.wait(5)
    pending = loop.run_in_executor(None, blocked_storage)
    try:
        while not entered.is_set():
            await asyncio.sleep(0)
        # Prime via the synchronous seam while the storage pool is occupied.
        runtime.authority_snapshot()
        info = await asyncio.wait_for(runtime.token_info('caller'), timeout=0.5)
        assert info['mode'] == 'managed'
    finally:
        released.set()
        await pending
        pool.shutdown(wait=True)
        store.close()


@pytest.mark.asyncio
async def test_concurrent_snapshot_misses_share_one_rebuild(tmp_path, monkeypatch):
    from hivemind_authority.loader import SnapshotLoader
    store = SQLiteAuthority(tmp_path / 'coalesced.sqlite', DEPLOYMENT)
    loader = SnapshotLoader(store)
    read = store.read
    builds = []
    def counted(*args):
        builds.append(None)
        time.sleep(0.02)  # Ensure requests overlap during the real read.
        return read(*args)
    monkeypatch.setattr(store, 'read', counted)
    try:
        first = await asyncio.gather(*(loader.aload() for _ in range(12)))
        assert len(builds) == 1 and all(s is first[0] for s in first)
        event = Audit(str(UUID(int=9011)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                      'tenant.create', 'tenant', TENANT, 'success')
        store.transact(None, 0, event, lambda tx: tx.put('tenants',
            dict(tenant_id=TENANT, name='changed', status='active')))
        second = await asyncio.gather(*(loader.aload() for _ in range(12)))
        assert len(builds) == 2 and all(s is second[0] for s in second)
        assert second[0].store_version == 1
    finally:
        store.close()


def test_async_request_paths_do_not_call_authority_read_inline():
    import ast
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / 'src' / 'live_mem'
    violations = []
    def visit(node, path, owner=None):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            owner = node
        if isinstance(owner, ast.AsyncFunctionDef) and isinstance(node, ast.Call):
            call = node.func
            if (isinstance(call, ast.Attribute) and call.attr == 'read'
                    and isinstance(call.value, ast.Attribute) and call.value.attr == 'authority'):
                violations.append(f'{path.relative_to(root)}:{node.lineno}')
        for child in ast.iter_child_nodes(node):
            visit(child, path, owner)
    for path in root.rglob('*.py'):
        visit(ast.parse(path.read_text()), path)
    assert violations == []
