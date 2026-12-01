"""Real store-native browser admission into retained signed Mesh handlers (#1765)."""
import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from tests.native_mesh_store_fixtures import enrollment, operator_login, uid, confirm, revoke, AT, TENANT, USER, event, runtime_for, bound_app
from tests.test_mesh_pairing_e2e import _build_admin_instances as build_peers, _drive_to_approved as approved_peers, A_URL, SPACE, NOW_MS
from tests.test_mesh_admin import _fallback, _local_service
from tests.test_authority_startup import neutral_factory, neutral_conditioned, backend, run_store_admission
from live_mem.auth.browser import COOKIE, CSRF
from live_mem.auth.middleware import AuthMiddleware
from live_mem.mesh.mesh_admin import MeshAdminMiddleware

async def _paired(factory, *args):
    result = await factory(*args)
    a, b, _, _, _, _, peers, _ = result
    peers['A'] = bound_app(a, peers['A'])
    peers['B'] = bound_app(b, peers['B'])
    for service in (a, b):
        runtime = runtime_for(service)
        from live_mem.core.durable_queue import DurableConsolidationQueue
        service._consolidation_queue = DurableConsolidationQueue(runtime)
        # These protocol fixtures already own Mesh membership before startup.
        if await service._hive_store(SPACE).get_membership() is not None:
            def inventory(q):
                row = q.scoped(TENANT).get('spaces', (SPACE,))
                if row is not None:
                    q.scoped(TENANT).put('spaces', dict(row) | {'mesh_bound': 1})
            runtime.authority.transact(None, runtime.authority.store_version, event('authority.mesh_inventory'), inventory)
    return result


async def _build_admin_instances(*args):
    return await _paired(build_peers, *args)


async def _drive_to_approved(*args):
    return await _paired(approved_peers, *args)


def headers(delivery):
    return {'cookie': COOKIE + '=' + delivery['cookie'] + '; ' + CSRF + '=' + delivery['csrf'],
            'origin': 'https://memory.example', 'x-hivemind-csrf': delivery['csrf']}


def client(service, *, app=None):
    from live_mem.core.durable_queue import DurableConsolidationQueue
    runtime = runtime_for(service)
    if getattr(service._consolidation_queue, 'runtime', None) is not runtime:
        service._consolidation_queue = DurableConsolidationQueue(runtime)
    app = app or AuthMiddleware(MeshAdminMiddleware(_fallback, service))
    result = httpx.AsyncClient(transport=httpx.ASGITransport(app=bound_app(service, app)), base_url='https://memory.example')
    result.mesh_runtime = runtime_for(service)
    return result


async def post(c, delivery, action, **body):
    runtime = c.mesh_runtime
    tail = runtime.authority.read(None, lambda q: q.audit_tail()['seq'])
    result = await c.post('/api/admin/mesh/' + action, headers=headers(delivery), json={'confirm': True, **body})
    assert result.status_code == 200, (action, result.text)
    assert result.json()['status'] == 'ok', result.text
    rows = runtime.authority.read(None, lambda q: [dict(r) for r in q.store._db.execute(
        'SELECT * FROM audit_events WHERE seq>? ORDER BY seq', (tail,))])
    # One row for each local transition: admission, then physical reconciliation.
    for suffix, outcome in (('.admit', 'admitted'), ('.reconcile', 'committed')):
        selected = [r for r in rows if r['action'] == 'mesh.' + action + suffix]
        assert len(selected) == 1 and selected[0]['outcome'] == outcome
        assert selected[0]['actor_id'] == USER
    return result.json()


async def test_shared_session_drives_real_pairing_and_keeps_content_scoped(enrollment, caplog, monkeypatch):
    runtime, f, *_ = enrollment
    identity, ordinary, delivery = await operator_login(enrollment)
    a, b, ac, bc, ast, bst, peers, _ = await _build_admin_instances(181, 182)
    caplog.set_level('INFO', logger='live_mem.audit')
    async with client(a) as ca, client(b) as cb:
        # Neither stale UI capabilities nor ordinary resource authority admits
        # any Mesh route. Current grants never make an ordinary user an operator.
        before = ast.snapshot(), bst.snapshot()
        for method, route in [('GET', v) for v in ('availability', 'status', 'members/'+SPACE,
                         'source-readiness/'+SPACE, 'approval/pair_'+'a'*32)] + [
                         ('POST', v) for v in ('invitation-preview', 'prepare-source', 'invitation', 'accept',
                         'approve', 'enroll', 'resume', 'resync', 'abandon', 'cancel', 'evict',
                         'force-evict-member', 'recover-orphaned-reservation')]:
            r = await ca.request(method, '/api/admin/mesh/'+route, headers=headers(ordinary),
                                 **({'json': {'confirm': True}} if method == 'POST' else {}))
            assert r.status_code == 403 and r.json()['code'] == 'access_denied', (route, r.text)
        assert before == (ast.snapshot(), bst.snapshot())
        for route in ('availability', 'status', 'members/'+SPACE, 'source-readiness/'+SPACE):
            r = await ca.get('/api/admin/mesh/'+route, headers=headers(delivery))
            assert r.status_code == 200 and r.json()['status'] == 'ok', r.text
        inv = await post(ca, delivery, 'invitation', space_id=SPACE, scopes=['read', 'commit'])
        preview = await cb.post('/api/admin/mesh/invitation-preview', headers=headers(delivery),
                               json={'invitation': inv['invitation'], 'source_endpoint': A_URL})
        assert preview.status_code == 200 and preview.json()['target']['can_accept_existing']
        acc = await post(cb, delivery, 'accept', invitation=inv['invitation'], secret=inv['secret'],
                         source_endpoint=A_URL, target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True)
        assert acc['state'] == 'claimed'
        approved = await post(ca, delivery, 'approve', pair_id=inv['pair_id'])
        assert approved['epoch'] == 2
        observed = await cb.get('/api/admin/mesh/approval/'+inv['pair_id'], headers=headers(delivery))
        assert observed.status_code == 200 and observed.json()['approval'] == 'approved'
        enrolled = await post(cb, delivery, 'enroll', pair_id=inv['pair_id'])
        assert enrolled['state'] == 'active'
        resumed = await post(ca, delivery, 'resume', pair_id=inv['pair_id'])
        assert resumed['state'] == 'active'
        from live_mem.core.hivemind.state import HivemindStateStore
        am = await HivemindStateStore(storage=ast, space_id=SPACE).get_membership()
        bm = await HivemindStateStore(storage=bst, space_id=SPACE).get_membership()
        # The protocol's canonical roster oracle excludes local audit fields.
        from live_mem.mesh.membership_sync import candidate_view_digest
        assert candidate_view_digest(am) == candidate_view_digest(bm)
        assert am.epoch == 3 and all(m.status == 'active' for m in am.members)
        assert await b.store.get_reservation(SPACE) is None
        completed = runtime_for(b).authority.read(None, lambda q: q.audit_event(q.audit_tail()['event_id']))
        assert completed['action'] == 'mesh.enroll.reconcile'
        assert json.loads(completed['detail'])['object_digest'] == candidate_view_digest(am)
        assert json.loads(completed['detail'])['revision'] == am.epoch
        assert runtime_for(b).authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))['mesh_bound'] == 1
        # This capability is never a broad content or legacy-admin grant.
        async with client(a, app=runtime.test_app) as portal:
            for name, arguments, code in (
                ('space_info', {'space_id': 'ordinary'}, 'access_denied'),
                ('admin_list_tokens', {}, 'auth17_session_unavailable')):
                denied = await portal.post('/api/tool', headers=headers(delivery), json=dict(tool=name, arguments=arguments))
                assert denied.json()['code'] == code, denied.text
        revoke(runtime, space=SPACE)
        before = ast.snapshot(), bst.snapshot()
        for method, route in (('GET','members/'+SPACE), ('POST','resume')):
            denied = await ca.request(method, '/api/admin/mesh/'+route, headers=headers(delivery),
                **({'json':dict(confirm=True, pair_id=inv['pair_id'], space_id='ordinary')} if method=='POST' else {}))
            assert denied.status_code == 403 and denied.json()['code'] == 'access_denied'
        assert (await ca.get('/api/admin/mesh/status', headers=headers(delivery))).json()['pairings'] == []
        assert before == (ast.snapshot(), bst.snapshot())
        # Removing the operator grant takes effect on the next request while
        # the ordinary browser session remains valid, with no TTL cache.
        revoke(runtime)
        before = ast.snapshot(), bst.snapshot()
        for method, route in (('GET','status'), ('POST','resume')):
            denied = await ca.request(method, '/api/admin/mesh/'+route, headers=headers(delivery),
                                      **({'json': dict(confirm=True, pair_id=inv['pair_id'])} if method=='POST' else {}))
            assert denied.status_code == 403 and denied.json()['code'] == 'access_denied'
        assert before == (ast.snapshot(), bst.snapshot())
        async with client(a, app=runtime.test_app) as portal:
            assert (await portal.get('/api/auth17/browser/session', headers=headers(delivery))).status_code == 200
    audit = [json.loads(r.message) for r in caplog.records if r.name == 'live_mem.audit' and 'mesh_operator_action' in r.message]
    assert audit and all(r['operator'] == 'user:'+identity['user_id'] for r in audit)
    assert any(r.get('space_id') == SPACE and r.get('pair_id') == inv['pair_id'] for r in audit)
    assert any(r['outcome'] == 'refused' for r in audit)
    assert inv['secret'] not in str(audit) and delivery['cookie'] not in str(audit)


@pytest.mark.parametrize('boundary', ['body', 'maintenance', 'pair-resource'])
async def test_native_mesh_revalidates_after_body_and_keeps_csrf_confirmations(enrollment, monkeypatch, boundary):
    runtime, f, *_ = enrollment
    identity, _, delivery = await operator_login(enrollment)
    a, *_ = await _build_admin_instances(183, 184)
    app = AuthMiddleware(MeshAdminMiddleware(_fallback, a))
    async with client(a, app=app) as c:
        before = a._storage_factory().snapshot()
        for change in ({'x-hivemind-csrf': ''}, {'origin':'https://foreign.example'}):
            r = await c.post('/api/admin/mesh/invitation', headers={**headers(delivery), **change},
                             json=dict(confirm=True, space_id=SPACE, scopes=['read']))
            assert r.status_code == 401
        r = await c.post('/api/admin/mesh/invitation', headers=headers(delivery), json=dict(space_id=SPACE))
        assert r.status_code == 400 and 'confirmation' in r.json()['message']
        assert a._storage_factory().snapshot() == before
        entered, release = asyncio.Event(), asyncio.Event()
        async def slow_body():
            if boundary == 'body':
                entered.set()
                await release.wait()
            yield json.dumps(dict(confirm=True, space_id=SPACE, scopes=['read'])).encode()
        if boundary == 'maintenance':
            from contextlib import asynccontextmanager
            from hivemind_inference import selective_maintenance
            real_operation = selective_maintenance.operation
            @asynccontextmanager
            async def delayed_admission(*args, **kwargs):
                async with real_operation(*args, **kwargs):
                    entered.set()
                    await release.wait()
                    yield
            monkeypatch.setattr(selective_maintenance, 'operation', delayed_admission)
        if boundary == 'pair-resource':
            invitation = await a.create_invitation(SPACE, requested_scopes=['read','commit'])
            before = a._storage_factory().snapshot()
            get_session = a.store.get_session
            async def waiting_pair(pair_id):
                retained = await get_session(pair_id)
                entered.set()
                await release.wait()
                return retained
            monkeypatch.setattr(a.store, 'get_session', waiting_pair)
            pending = asyncio.create_task(c.post('/api/admin/mesh/resume', headers=headers(delivery),
                json=dict(confirm=True, pair_id=invitation['pair_id'])))
        else:
            pending = asyncio.create_task(c.post('/api/admin/mesh/invitation', headers=headers(delivery), content=slow_body()))
        await entered.wait()
        revoke(runtime, space=SPACE if boundary == 'pair-resource' else None)
        release.set()
        r = await pending
        assert r.status_code == 403 and r.json()['code'] == 'access_denied'
        assert a._storage_factory().snapshot() == before


async def test_native_mesh_preparation_and_explicit_orphan_recovery(enrollment, caplog):
    identity, _, delivery = await operator_login(enrollment)
    app, svc, storage = await _local_service()
    caplog.set_level('INFO', logger='live_mem.audit')
    async with client(svc) as c:
        readiness = await c.get('/api/admin/mesh/source-readiness/'+SPACE, headers=headers(delivery))
        assert readiness.status_code == 200 and readiness.json()['status'] == 'ok', readiness.text
        token = readiness.json()['source']['state_token']
        refused = await c.post('/api/admin/mesh/prepare-source', headers=headers(delivery),
            json=dict(confirm=True, space_id=SPACE, expected_state_token='0'*64, quiesced=True))
        assert refused.status_code == 409 and refused.json()['code'] == 'source_state_changed'
        prepared = await post(c, delivery, 'prepare-source', space_id=SPACE, expected_state_token=token, quiesced=True)
        assert prepared['status'] == 'ok'
        space, pair_id = 'orphan-proof', 'pair_'+'a'*32
        for suffix, value in (('_meta.json', json.dumps(dict(space_id=space, version=1))),
                              ('_rules.md',''), ('live/.keep',''), ('bank/.keep','')):
            await storage.put(space+'/'+suffix, value)
        await svc.store.reserve(space, pair_id, now_ms=NOW_MS)
        recovered = await post(c, delivery, 'recover-orphaned-reservation', pair_id=pair_id,
                               space_id=space, operator='forged-browser-operator')
        assert recovered['state'] == 'orphaned_reservation_released'
        assert await svc.store.get_reservation(space) is None
        assert runtime_for(svc).authority.read(TENANT, lambda q: q.get('spaces', (space,)))['mesh_bound'] == 0
    audit = [json.loads(r.message) for r in caplog.records if r.name == 'live_mem.audit' and 'mesh_operator_action' in r.message]
    assert any(r['action'] == 'recover-orphaned-reservation' and r['outcome'] == 'completed'
               and r['operator'] == 'user:'+identity['user_id'] for r in audit)
    assert any(r['action']=='prepare-source' and r['outcome']=='refused' and r.get('space_id')==SPACE for r in audit)
    assert 'forged-browser-operator' not in str(audit)


async def test_native_mesh_recovery_controls_use_signed_peer_contracts(enrollment):
    # Extend the existing corrupt-import and lost-ACK witnesses through the
    # missing real browser HTTP path; no new protocol/recovery implementation.
    from tests.test_mesh_pairing_e2e import AsgiPeerSender, PeerResponse, _AckDropSender
    from live_mem.core.hivemind.state import HivemindStateStore
    identity, _, delivery = await operator_login(enrollment)
    a, b, ac, bc, ast, bst, peers, pair_id = await _drive_to_approved(185, 186)
    fail = [True]
    class CorruptOnce(AsgiPeerSender):
        async def send(self, method, path, *, headers, body):
            r = await super().send(method, path, headers=headers, body=body)
            return PeerResponse(r.status_code, r.headers, r.body+b'x') if fail[0] and path.endswith('/bootstrap') else r
    b._sender_factory = lambda _: CorruptOnce(peers, 'A')
    async with client(a) as ca, client(b) as cb:
        blocked = await cb.post('/api/admin/mesh/enroll', headers=headers(delivery), json=dict(confirm=True, pair_id=pair_id))
        assert blocked.status_code == 400
        assert (await b.store.get_session(pair_id)).state == 'blocked_recovery'
        assert await b.store.get_reservation(SPACE) == pair_id
        fail[0] = False
        assert (await post(cb, delivery, 'resync', pair_id=pair_id))['state'] == 'active'
        assert await b.store.get_reservation(SPACE) is None
        # A dead active member can be removed only through the explicit command.
        class Dead:
            async def send(self, *args, **kwargs):
                return PeerResponse(503, [], b'')
        a._sender_factory = lambda _: Dead()
        removed = await post(ca, delivery, 'force-evict-member', pair_id=pair_id,
                             operator='forged-browser-operator', reason='isolated dead peer')
        # A converged pairing remains historical 'active'; its member is evicted.
        assert removed['state'] == 'active' and removed['evicted_node'] == bc.fingerprint.split(':',1)[1]
        membership = await HivemindStateStore(storage=ast, space_id=SPACE).get_membership()
        assert membership.epoch == 4
        assert all(m.status == 'evicted' for m in membership.members if m.node_id == removed['evicted_node'])
        retained = '\n'.join(str(v) for v in ast.snapshot().values())
        assert 'user:'+identity['user_id'] in retained and 'forged-browser-operator' not in retained
    a, b, ac, bc, ast, bst, peers, pair_id = await _drive_to_approved(187, 188)
    b._sender_factory = lambda _: _AckDropSender(peers, 'A')
    async with client(a) as ca, client(b) as cb:
        assert (await post(cb, delivery, 'enroll', pair_id=pair_id))['state'] != 'active'
        assert await b.store.get_reservation(SPACE) == pair_id
        assert (await post(ca, delivery, 'evict', pair_id=pair_id,
                           operator='forged-browser-operator', reason='give up isolated pairing'))['state'] == 'cancelled'
        assert await b.store.get_reservation(SPACE) == pair_id
        assert (await post(cb, delivery, 'abandon', pair_id=pair_id))['state'] == 'cancelled'
        assert await b.store.get_reservation(SPACE) is None
        await b._bootstrap()._assert_blank_target(SPACE)
        assert runtime_for(b).authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))['mesh_bound'] == 0
    # Cancel remains the pre-admission path, not a substitute for eviction.
    a, *_ = await _build_admin_instances(189, 190)
    async with client(a) as ca:
        inv = await post(ca, delivery, 'invitation', space_id=SPACE, scopes=['read'])
        assert (await post(ca, delivery, 'cancel', pair_id=inv['pair_id']))['state'] == 'cancelled'


async def test_mesh_import_preserves_the_native_registry_on_the_same_backend(enrollment):
    """Extra oracle: physical native observations after real target import.

    The other peer witnesses isolate the auth owner and protocol storage. This
    one shares the real exact-storage adapter, as the production assembly does.
    """
    from tests.test_mesh_pairing_e2e import _fallback as peer_fallback
    from tests.test_mesh_router import FakeProcessLock, FakeReplayLedger
    from live_mem.mesh.router import MeshNamespaceRouter
    runtime, f, *_ = enrollment
    _, _, delivery = await operator_login(enrollment, spaces=('ordinary',))
    a, b, ac, bc, ast, bst, peers, _ = await _build_admin_instances(193, 194)
    # AUTH's exact-storage fake normally exercises no ordinary S3 DELETE.
    # Complete that backend verb for Mesh's verified reservation release.
    # The native fixture already retains the blank common target 'ordinary'.
    # Seed the source's same protocol fixture under that exact logical ID.
    target = 'ordinary'
    for key, value in ast.snapshot().items():
        if key.startswith(SPACE+'/'):
            if key.endswith('/_meta.json'):
                value = json.dumps({**json.loads(value), 'space_id':target})
            await ast.put(target+key[len(SPACE):], value)
    b._storage_factory = lambda: f.backend.storage
    b._store_cache = None
    peers['B'] = bound_app(b, MeshNamespaceRouter(peer_fallback(), config=bc, process_lock=FakeProcessLock(),
        storage_factory=lambda: f.backend.storage, replay_ledger=FakeReplayLedger(),
        clock_ms=lambda: NOW_MS, pairing_service=b))
    async with client(a) as ca, client(b) as cb:
        inv = await post(ca, delivery, 'invitation', space_id=target, scopes=['read','commit'])
        await post(cb, delivery, 'accept', invitation=inv['invitation'], secret=inv['secret'],
                   source_endpoint=A_URL, target_space_id=target, scopes=['read','commit'], quiesced=True)
        await post(ca, delivery, 'approve', pair_id=inv['pair_id'])
        assert (await post(cb, delivery, 'enroll', pair_id=inv['pair_id']))['state'] == 'active'
        # A physical observation and subsequent native operation must remain
        # valid after bootstrap, not merely the retained authentication view.
        runtime = runtime_for(b)
        row = runtime.authority.read(TENANT, lambda q: q.get('spaces', (target,)))
        assert row['status'] == 'active' and row['owner_user_id'] is None
        assert runtime.state == 'ready' and runtime.authority.verify_audit()
        from live_mem.core.auth_native import store_create_resource
        store_create_resource(runtime.authority, 'mesh-operator-cookie', 'mesh-csrf', AT,
            uid(161704), 'group', uid(161705), 'after Mesh import')
        group = runtime.authority.read(TENANT, lambda q: q.get('groups', (uid(161705),)))
        assert group['name'] == 'after Mesh import'



@pytest.mark.skipif(os.environ.get('HM_NATIVE_MESH_BROWSER') != '1', reason='focused browser author proof: HM_NATIVE_MESH_BROWSER=1')
async def test_native_mesh_browser_real_handler(enrollment):
    """Opt-in compiled-browser witness; never expands ordinary PR admission."""
    runtime, f, *_ = enrollment
    _, _, delivery = await operator_login(enrollment)
    a, *_ = await _build_admin_instances(191, 192)
    await run_browser(runtime, f, a, delivery)
    sessions, truncated = await a.store.list_sessions_diagnostic(max_sessions=100)
    assert len(sessions) == 1 and sessions[0].space_id == SPACE and not truncated


async def run_browser(runtime, f, service, delivery, **extra):
    import socket
    from pathlib import Path
    import uvicorn
    app = bound_app(service, AuthMiddleware(MeshAdminMiddleware(runtime.test_app, service)))
    async def local_tls_seam(scope, receive, send):
        # Test-only loopback proxy, mirroring the exact browser HTTPS origin.
        # Native auth/session/CSRF and all Mesh handlers remain real.
        scope = {**scope, 'scheme': 'https'}
        await app(scope, receive, send)
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    server = uvicorn.Server(uvicorn.Config(local_tls_seam, lifespan='off', log_level='error', access_log=False))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    root = Path(__file__).resolve().parents[1]
    proc = None
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(.01)
        proc = await asyncio.create_subprocess_exec('node', str(root/'tests/e2e/fixtures/native-mesh-1617.mjs'),
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        payload = json.dumps(dict(upstream=f'http://127.0.0.1:{sock.getsockname()[1]}',
                                 delivery=delivery, now=f.backend.now, **extra))
        async with asyncio.timeout(120):
            out, err = await proc.communicate(payload.encode())
        assert proc.returncode == 0, (out.decode()+err.decode())[-6000:]
    finally:
        if proc is not None and proc.returncode is None:
            proc.terminate()
            await proc.wait()
        server.should_exit = True
        await task
        sock.close()


@pytest.mark.skipif(os.environ.get('HM_MESH_SPACES_INTEGRATION') != '1', reason='assembled #1614/#1617 owner-source proof')
async def test_join_create_accept_uses_real_native_lifecycle(enrollment):
    """The agreed #1614 interface, exercised only on its actual assembled source.

    Existing equivalent owner test: test_auth_native_spaces::
    test_create_open_and_delete_with_explicit_grant_in_one_session. This adds
    the missing real Browser Join -> native creation -> real Mesh accept oracle.
    """
    import base64
    from tests.test_mesh_pairing_e2e import _fallback as peer_fallback
    from tests.test_mesh_router import FakeProcessLock, FakeReplayLedger
    from live_mem.mesh.router import MeshNamespaceRouter
    runtime, f, *_ = enrollment
    assert hasattr(runtime.native, 'spaces'), '#1614 owner source must be assembled'
    identity, _, delivery = await operator_login(enrollment, spaces=())
    a, b, ac, bc, ast, bst, peers, _ = await _build_admin_instances(195, 196)
    source_runtime = runtime_for(a)
    def source_authority(q):
        # The source already owns its populated Mesh space. Its explicit local
        # authority must not appear in the independent blank target's store.
        q.put('spaces', dict(space_id=SPACE, tenant_id=TENANT, owner_user_id=None, kind='common',
            created_at=AT, status_changed_at=AT, retired_at=None, status='active', mesh_bound=1))
        q.put('grants', dict(grant_id=uid(176503), tenant_id=TENANT, subject_kind='user', subject_id=USER,
            scope_kind='space', scope_id=SPACE, level='manage', created_by=USER, revoked_at=None))
    source_runtime.authority.transact(TENANT, source_runtime.authority.store_version, event('import_v2'), source_authority)
    b._storage_factory = lambda: f.backend.storage
    b._store_cache = None
    peers['B'] = bound_app(b, MeshNamespaceRouter(peer_fallback(), config=bc, process_lock=FakeProcessLock(),
        storage_factory=lambda: f.backend.storage, replay_ledger=FakeReplayLedger(),
        clock_ms=lambda: NOW_MS, pairing_service=b))
    assert not any(key.startswith(SPACE+'/') for key in f.backend.objects)
    async with client(a) as ca:
        source = await a.create_invitation(SPACE, requested_scopes=['read','commit'])
        inv = {**source, 'invitation':base64.urlsafe_b64encode(source['invitation_bytes']).decode()}
        code = base64.urlsafe_b64encode(json.dumps(dict(v=1, secret=inv['secret'],
            invitation=inv['invitation'], source_endpoint=A_URL)).encode()).decode().rstrip('=')
        await run_browser(runtime, f, b, delivery, mode='join-create', invitation_code=code)
        runtime = runtime_for(b)
        binding = dict(runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,))))
        assert binding['status'] == 'active'
        grants = runtime.authority.read(TENANT, lambda q: q.scan('grants'))
        assert any(g['subject_id'] == identity['user_id'] and g['scope_id'] == SPACE and g['level'] == 'manage' for g in grants)
        assert (await b.store.get_session(inv['pair_id'])).state == 'claimed'
        await post(ca, delivery, 'approve', pair_id=inv['pair_id'])
    async with client(b) as cb:
        assert (await post(cb, delivery, 'enroll', pair_id=inv['pair_id']))['state'] == 'active'
        assert await b.store.get_reservation(SPACE) is None
    assert runtime.state == 'ready' and runtime.authority.verify_audit()
    assert runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))['created_at'] == binding['created_at']
    async with client(b, app=runtime.test_app) as portal:
        result = await portal.post('/api/tool', headers=headers(delivery),
            json=dict(tool='space_info', arguments=dict(space_id=SPACE)))
        assert result.json()['status'] == 'ok', result.text


@pytest.mark.parametrize('actions', [(), ('read',)])
async def test_mesh_operator_needs_current_action_resource_rights(enrollment, actions):
    """F1: existing all-route witness lacked a registered, ungranted resource.

    Read-only authority may inspect but cannot export, import or change topology.
    Real signed sessions supply authoritative pair -> space bindings; a body alias
    must not redirect the native check. Peer state must remain byte-identical.
    """
    _, _, delivery = await operator_login(enrollment, spaces=(SPACE,) if actions else ('ordinary',),
                                          actions=actions or ('read','write','manage'), step_up=False)
    a, b, ac, bc, ast, bst, peers, pair_id = await _drive_to_approved(197, 198)
    mutations = ('prepare-source','invitation','accept','approve','enroll','resume','resync','abandon',
                 'cancel','evict','force-evict-member','recover-orphaned-reservation')
    before = ast.snapshot(), bst.snapshot()
    async with client(a) as ca, client(b) as cb:
        status = (await ca.get('/api/admin/mesh/status', headers=headers(delivery))).json()
        assert bool(status['pairings']) == bool(actions)
        for route in ('members/'+SPACE, 'source-readiness/'+SPACE):
            assert (await ca.get('/api/admin/mesh/'+route, headers=headers(delivery))).status_code == (200 if actions else 403)
        import base64
        preview = await cb.post('/api/admin/mesh/invitation-preview', headers=headers(delivery),
            json=dict(invitation=base64.urlsafe_b64encode(await a.store.get_blob(pair_id, 'invitation')).decode(), source_endpoint=A_URL))
        assert preview.status_code == 403 and preview.json()['code']=='access_denied'
        # #1665: without a step-up every mutation is refused first, whatever its target.
        for action in mutations:
            c = cb if action in ('accept','enroll','resync','abandon','recover-orphaned-reservation') else ca
            unconfirmed = await c.post('/api/admin/mesh/'+action, headers=headers(delivery), json=dict(
                confirm=True, space_id=SPACE, target_space_id=SPACE, pair_id=pair_id, quiesced=True))
            assert unconfirmed.status_code == 403 and unconfirmed.json()['code'] == 'step_up_required', (action, unconfirmed.text)
        from tests.native_mesh_store_fixtures import confirm
        confirm(enrollment[0], delivery)
        for action in mutations:
            c = cb if action in ('accept','enroll','resync','abandon','recover-orphaned-reservation') else ca
            denied = await c.post('/api/admin/mesh/'+action, headers=headers(delivery), json=dict(
                confirm=True, space_id=SPACE if action in ('prepare-source','invitation','accept') else 'ordinary',
                target_space_id=SPACE, pair_id=pair_id, quiesced=True, operator='forged', scopes=['read','commit']))
            assert denied.status_code == 403 and denied.json()['code']=='access_denied', (action, denied.text)
    assert before == (ast.snapshot(), bst.snapshot())


async def test_store_pairing_requires_operator_identity(enrollment):
    """Pilot 871f099c: current grants replace the removed frozen ceiling."""
    _, ordinary, delivery = await operator_login(enrollment)
    a, *_ = await _build_admin_instances(201, 202)
    async with client(a) as c:
        denied = await c.get('/api/admin/mesh/availability', headers=headers(ordinary))
        assert denied.status_code == 403 and denied.json()['code'] == 'access_denied'
        admitted = await c.get('/api/admin/mesh/availability', headers=headers(delivery))
        assert admitted.status_code == 200 and admitted.json()['status'] == 'ok'


async def test_new_admission_survives_older_orphan_release(enrollment):
    """Gap: physical pairing tests cannot observe a later SQL-only admission."""
    from live_mem.auth.context import current_token_info
    from live_mem.mesh.authority_store import admit, reconcile
    from live_mem.mesh.pairing_service import MeshPairingServiceError
    from tests.native_mesh_store_fixtures import SESSION
    runtime, _ = enrollment
    _, _, delivery = await operator_login(enrollment)
    _, service, storage = await _local_service()
    space, pair_id = 'orphan-proof', 'pair_'+'d'*32
    for key, value in ((space+'/_meta.json', json.dumps(dict(space_id=space, version=1))),
                       (space+'/_rules.md', ''), (space+'/live/.keep', ''), (space+'/bank/.keep', '')):
        await storage.put(key, value)
    await service.store.reserve(space, pair_id, now_ms=NOW_MS)
    scope = dict(headers=[(k.encode(), v.encode()) for k, v in headers(delivery).items()], scheme='https')
    scope['headers'].append((b'host', b'memory.example'))
    info = dict(type='auth17', mode='browser', tenant_id=TENANT, user_id=USER, session_id=SESSION)
    token = current_token_info.set(info)
    try:
        identifiers = dict(space_id=space, required_actions=('write', 'manage'))
        old = admit(scope, 'recover-orphaned-reservation', identifiers, b'first exact request')
        result = await service.recover_orphaned_target_reservation(pair_id, space_id=space, operator='user:'+USER)
        admit(scope, 'accept', identifiers, b'newer exact request')
        with pytest.raises(MeshPairingServiceError, match='Local Mesh lifecycle requires recovery'):
            await reconcile(service, space, old, result)
        assert runtime.authority.read(TENANT, lambda q: q.get('spaces', (space,)))['mesh_bound'] == 1
    finally:
        current_token_info.reset(token)


@pytest.mark.parametrize('revocation', ['csrf', 'operator', 'space', 'unrelated', 'confirmation', 'commit-reply', 'completion-reply'])
async def test_mesh_transaction_revalidates_after_conflict(enrollment, monkeypatch, revocation):
    """Extends the body-wait oracle to an interleaving inside the SQL admission."""
    runtime, _ = enrollment
    _, _, delivery = await operator_login(enrollment)
    a, *_ = await _build_admin_instances(203, 204)
    before = a._storage_factory().snapshot()
    runtime = runtime_for(a)
    bound_before = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))['mesh_bound']
    real = runtime.authority.transact
    def conflict(scope, version, audit, command):
        if audit.action.startswith('mesh.') and (revocation != 'completion-reply' or audit.action.endswith('.reconcile')):
            monkeypatch.setattr(runtime.authority, 'transact', real)
            if revocation in ('commit-reply', 'completion-reply'):
                from hivemind_authority.protocol import StoreError
                real(scope, version, audit, command)
                raise StoreError('conflict')
            if revocation in ('operator', 'space'):
                revoke(runtime, space=SPACE if revocation == 'space' else None)
            elif revocation == 'confirmation':
                runtime.clock = lambda: (datetime.fromisoformat(AT) + timedelta(minutes=15)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
            else:
                def change(q):
                    if revocation == 'csrf':
                        from tests.native_mesh_store_fixtures import SESSION
                        session = q.get('browser_sessions', (SESSION,))
                        q.put('browser_sessions', dict(session) | {'csrf_hash': 'changed'})
                real(TENANT, version, event(), change)
        return real(scope, version, audit, command)
    monkeypatch.setattr(runtime.authority, 'transact', conflict)
    async with client(a) as c:
        result = await c.post('/api/admin/mesh/invitation', headers=headers(delivery),
                              json=dict(confirm=True, space_id=SPACE, scopes=['read']))
    if revocation in ('unrelated', 'commit-reply', 'completion-reply'):
        assert result.status_code == 200, result.text
        sessions, _ = await a.store.list_sessions_diagnostic(max_sessions=100)
        assert len(sessions) == 1
        admits = runtime.authority.read(None, lambda q: q.store._db.execute(
            "SELECT count(*) FROM audit_events WHERE action='mesh.invitation.admit'").fetchone()[0])
        assert admits == 1
    else:
        assert result.status_code == 403 and result.json()['code'] == ('step_up_required' if revocation == 'confirmation' else 'access_denied')
        assert a._storage_factory().snapshot() == before
        assert runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))['mesh_bound'] == bound_before


@pytest.mark.parametrize('kind', ['agent', 'internal'])
async def test_imported_system_operator_keeps_mesh_transport_separate(enrollment, kind):
    """Existing legacy-admin compatibility must not admit Graph transport keys."""
    from live_mem.core.auth_browser import hashed
    runtime, _ = enrollment
    agent, credential = uid(176501), uid(176502)
    def seed(tx):
        q = tx.scoped(TENANT)
        q.put('agents', dict(agent_id=agent, tenant_id=TENANT, kind='system', status='active',
                             name='imported operator', owner_user_id=None, revision=1))
        q.put('credentials', dict(credential_id=credential, tenant_id=TENANT, kind=kind, principal_kind='agent',
                                  principal_id=agent, secret_hash=hashed('imported-operator-test'), not_after=None, revoked_at=None))
        tx.put('agent_operator_grants', dict(agent_id=agent, origin='import_1_6', created_by=None, revoked_at=None))
    runtime.authority.transact(None, runtime.authority.store_version, event(), seed)
    a, *_ = await _build_admin_instances(205, 206)
    before = a._storage_factory().snapshot()
    async with client(a) as c:
        response = await c.post('/api/admin/mesh/invitation',
            headers={'authorization':'Bearer imported-operator-test', 'origin':'https://memory.example'},
            json=dict(confirm=True, space_id=SPACE, scopes=['read']))
    if kind == 'internal':
        assert response.status_code == 401  # #1730 rejects internal transport before Mesh dispatch.
        assert a._storage_factory().snapshot() == before
    else:
        assert response.status_code == 200, response.text
        tail = runtime_for(a).authority.read(None, lambda q: q.audit_event(q.audit_tail()['event_id']))
        assert tail['actor_kind'] == 'agent' and tail['actor_id'] == agent and tail['credential_id'] == credential


async def test_cancelled_completion_retains_admission_for_explicit_cancel(enrollment, monkeypatch):
    """Gap: signed recovery tests lacked the physical-effect/SQL-completion crash."""
    from copy import copy
    from live_mem.mesh import authority_store
    _, _, delivery = await operator_login(enrollment)
    service, *_ = await _build_admin_instances(207, 208)
    runtime = runtime_for(service)
    complete = authority_store.reconcile
    async def interrupted(*args, **kwargs):
        raise asyncio.CancelledError()
    monkeypatch.setattr(authority_store, 'reconcile', interrupted)
    async with client(service) as c:
        with pytest.raises(asyncio.CancelledError):
            await c.post('/api/admin/mesh/invitation', headers=headers(delivery),
                json=dict(confirm=True, space_id=SPACE, scopes=['read']))
    row = runtime.authority.read(TENANT, lambda q: dict(q.get('spaces', (SPACE,))))
    assert row['mesh_bound'] == 1 and row['mesh_transition_id']
    admission = runtime.authority.read(None, lambda q: dict(q.audit_event(row['mesh_transition_id'])))
    assert admission['action'] == 'mesh.invitation.admit'
    sessions = await service.store.list_sessions()
    assert len(sessions) == 1
    # A new service object reads the retained signed owner state; SQL retries
    # never replay invitation creation or need its one-time secret.
    restarted = copy(service)
    restarted._store_cache = None
    monkeypatch.setattr(authority_store, 'reconcile', complete)
    async with client(restarted) as c:
        await post(c, delivery, 'cancel', pair_id=sessions[0].pair_id)
    settled = runtime.authority.read(TENANT, lambda q: dict(q.get('spaces', (SPACE,))))
    assert settled['mesh_bound'] == 1 and settled['mesh_transition_id'] is None
    view, node = await restarted._hive_store(SPACE).get_membership(), await restarted._hive_store(SPACE).get_node_identity()
    assert any(member.node_id == node.node_id and member.status == 'active' for member in view.members)
    rows = runtime.authority.read(None, lambda q: [dict(r) for r in q.store._db.execute(
        "SELECT detail FROM audit_events WHERE action='mesh.cancel.admit'")])
    assert len(rows) == 1 and json.loads(rows[0]['detail'])['supersedes_event_id'] == admission['event_id']
    assert len(await restarted.store.list_sessions()) == 1
    assert runtime.authority.verify_audit()


@pytest.mark.parametrize('action,body', [
    ('prepare-source', dict(space_id=SPACE, quiesced=False, expected_state_token='not-a-token')),
    ('invitation', dict(space_id=SPACE, scopes='read')),
    ('accept', dict(target_space_id=SPACE, invitation='broken', secret='synthetic-secret',
                    source_endpoint=A_URL, scopes=['read'], quiesced=False)),
])
async def test_malformed_mesh_input_does_not_bind_space(enrollment, action, body):
    """Extends existing closed-field tests with the absent store-effect oracle."""
    _, _, delivery = await operator_login(enrollment)
    service, *_ = await _build_admin_instances(209, 210)
    async with client(service) as c:
        runtime = c.mesh_runtime
        binding = dict(runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,))))
        version, physical = runtime.authority.store_version, service._storage_factory().snapshot()
        response = await c.post('/api/admin/mesh/'+action, headers=headers(delivery), json=dict(confirm=True, **body))
        assert response.status_code == 400
        assert runtime.authority.store_version == version
        assert service._storage_factory().snapshot() == physical
        assert dict(runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))) == binding


@pytest.mark.parametrize('fault', ['none', 'same_instant', 'stale', 'extra', 'foreign', 'tampered', 'inactive', 'meta'])
async def test_native_marker_only_extends_existing_blank_target_contract(enrollment, fault):
    """Gap: existing bootstrap blank/seed cases have no native store marker."""
    from live_mem.core.hivemind import BootstrapService, BootstrapError
    runtime, f = enrollment
    storage = f.backend.storage
    for key in list(storage.objects):
        if key.startswith(SPACE+'/'):
            del storage.objects[key]
    marker = SPACE+'/_prepare/'+AT+'.json'
    content = dict(space_id=SPACE, created_at=AT)
    if fault == 'same_instant':
        content['created_at'] = datetime.fromisoformat(AT).astimezone(timezone(timedelta(hours=1))).isoformat()
    if fault == 'stale':
        content['created_at'] = '2026-11-03T17:00:00.000000Z'
    if fault == 'tampered':
        content['business'] = 'never ignored'
    if fault == 'foreign':
        marker = SPACE+'/_prepare/2026-11-03T17:00:00.000000Z.json'
    await storage.put(marker, json.dumps(content))
    if fault == 'extra':
        await storage.put(SPACE+'/bank/project.md', 'Never merge populated spaces')
    if fault == 'meta':
        await storage.put(SPACE+'/_meta.json', json.dumps(dict(space_id=SPACE, created_at='2026-11-02T18:00:00.000000Z')))
    if fault == 'inactive':
        runtime.authority.transact(TENANT, runtime.authority.store_version, event(),
            lambda q: q.put('spaces', dict(q.get('spaces', (SPACE,))) | {'status':'retired', 'retired_at':AT}))
    before = storage.snapshot()
    service = BootstrapService(storage)
    if fault in ('none', 'same_instant'):
        assert await service._assert_blank_target(SPACE) == ()
    else:
        with pytest.raises(BootstrapError):
            await service._assert_blank_target(SPACE)
    assert storage.snapshot() == before and marker in storage.objects


@pytest.mark.parametrize('action', ['accept', 'prepare-source', 'invitation', 'recover-orphaned-reservation'])
async def test_semantic_refusal_does_not_bind_an_unowned_local_space(enrollment, action):
    """R1 F1: reuse the real local-only source; shape validation is insufficient."""
    import base64
    runtime, _ = enrollment
    _, _, delivery = await operator_login(enrollment)
    _, service, physical = await _local_service()
    # Every case starts with real committed local content and no Mesh owner.
    async with client(service) as c:
        runtime = c.mesh_runtime
        before, version = physical.snapshot(), runtime.authority.store_version
        body = {
            'accept': dict(target_space_id=SPACE, invitation=base64.urlsafe_b64encode(b'not a signed invitation').decode(),
                           secret='synthetic-secret', source_endpoint=A_URL, scopes=['read'], quiesced=True),
            'prepare-source': dict(space_id=SPACE, quiesced=True, expected_state_token='0'*64),
            'invitation': dict(space_id=SPACE, scopes=['read']),
            'recover-orphaned-reservation': dict(space_id=SPACE, pair_id='pair_'+'b'*32),
        }[action]
        result = await c.post('/api/admin/mesh/'+action, headers=headers(delivery), json=dict(confirm=True, **body))
        assert result.status_code in (400,409), result.text
        row = runtime.authority.read(TENANT, lambda q: dict(q.get('spaces', (SPACE,))))
        assert row['mesh_bound'] == 0 and row['mesh_transition_id'] is None
        assert runtime.authority.store_version == version
        assert physical.snapshot() == before
        runtime.authority.transact(TENANT, version, event('space_retire', 'space', SPACE),
            lambda q: q.put('spaces', row | {'status':'retiring'}))


@pytest.mark.parametrize('action', ['prepare-source', 'accept', 'invitation', 'prepare-populated'])
@pytest.mark.parametrize('boundary', ['before-owner', 'after-owner'])
async def test_pending_mesh_recovery_uses_exact_public_owner(enrollment, monkeypatch, action, boundary):
    """R1 F1: distinguish an SQL-only crash from a retained signed owner."""
    import base64
    from copy import copy
    from live_mem.mesh import authority_store
    from tests.native_mesh_store_fixtures import CURRENT_RUNTIME
    runtime, f = enrollment
    _, _, delivery = await operator_login(enrollment)
    marker = SPACE+'/_prepare/'+AT+'.json'
    await f.backend.storage.put(marker, json.dumps(dict(space_id=SPACE, created_at=AT, request_digest='a'*64)))
    secret = None
    prepare = action in ('prepare-source', 'prepare-populated')
    route = 'prepare-source' if prepare else action
    if prepare:
        _, service, _ = await _local_service()
        body = dict(space_id=SPACE, quiesced=True)
        if action == 'prepare-populated':
            await f.backend.storage.put(SPACE+'/bank/project.md', 'Existing populated business content')
    elif action == 'invitation':
        service, *_ = await _build_admin_instances(219,220)
        f.backend.objects.update(service._storage_factory().snapshot())
        body = dict(space_id=SPACE, scopes=['read','commit'])
    else:
        a, service, *_ = await _build_admin_instances(215,216)
        source = await a.create_invitation(SPACE, requested_scopes=['read','commit'])
        secret = source['secret']
        body = dict(target_space_id=SPACE, invitation=base64.urlsafe_b64encode(source['invitation_bytes']).decode(),
            secret=secret, source_endpoint=A_URL, scopes=['read','commit'], quiesced=True)
    service._storage_factory = lambda: f.backend.storage
    service._store_cache = None
    runtime = runtime_for(service)
    before_effect, complete = authority_store.before_effect, authority_store.reconcile
    def interrupted_owner(svc, owner):
        before_effect(svc, owner)
        if svc is service:
            raise asyncio.CancelledError()
    async def interrupted_completion(*args):
        raise asyncio.CancelledError()
    monkeypatch.setattr(authority_store, 'before_effect', interrupted_owner if boundary == 'before-owner' else before_effect)
    monkeypatch.setattr(authority_store, 'reconcile', interrupted_completion if boundary == 'after-owner' else complete)
    async with client(service) as c:
        if prepare:
            body['expected_state_token'] = (await c.get('/api/admin/mesh/source-readiness/'+SPACE,
                headers=headers(delivery))).json()['source']['state_token']
        with pytest.raises(asyncio.CancelledError):
            await c.post('/api/admin/mesh/'+route, headers=headers(delivery), json=dict(confirm=True, **body))
    row = runtime.authority.read(TENANT, lambda q: dict(q.get('spaces', (SPACE,))))
    audit = runtime.authority.read(None, lambda q: q.audit_event(row['mesh_transition_id']))
    assert row['mesh_bound'] == 1 and 'mesh_owner' in json.loads(audit['detail'])
    for private in (delivery['cookie'], delivery['csrf'], secret):
        assert private is None or private not in audit['detail']
    restarted = copy(service)
    restarted._store_cache = None
    monkeypatch.setattr(authority_store, 'before_effect', before_effect)
    monkeypatch.setattr(authority_store, 'reconcile', complete)
    token = CURRENT_RUNTIME.set(runtime)
    try:
        from live_mem.core.reservation_guard import assert_direct_local_allowed, DirectLocalProvenanceError
        with pytest.raises(DirectLocalProvenanceError):
            await assert_direct_local_allowed(SPACE)
        if boundary == 'after-owner' and not prepare:
            owner = json.loads(json.loads(audit['detail'])['mesh_owner'])
            assert await authority_store._recover_pair(restarted, SPACE, owner | {'digest':'0'*64}) is None
            assert dict(runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))) == row
        if boundary == 'after-owner' and action in ('prepare-source', 'invitation'):
            async def unavailable(*args, **kw):
                raise OSError('test owner storage unavailable')
            faults = [(restarted._storage_factory(), 'list_objects')]
            if action == 'invitation':
                faults.append((restarted.store, 'get_blob'))
            for target, name in faults:
                with monkeypatch.context() as failed:
                    failed.setattr(target, name, unavailable)
                    with pytest.raises(RuntimeError, match='^mesh_recovery_failed$'):
                        await authority_store.recover_pending(runtime, restarted)
                assert dict(runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))) == row
        recovery_tail = runtime.authority.read(None, lambda q: q.audit_tail()['seq'])
        recovered = await authority_store.recover_pending(runtime, restarted)
    finally:
        CURRENT_RUNTIME.reset(token)
    if boundary == 'before-owner' and action != 'prepare-source':
        assert recovered == 0
        retained = runtime.authority.read(TENANT, lambda q: dict(q.get('spaces', (SPACE,))))
        assert retained == row and await restarted.store.get_reservation(SPACE) is None
        async with client(restarted) as c:
            await post(c, delivery, route, **body)
    else:
        assert recovered == 1
        rows = runtime.authority.read(None, lambda q: [dict(r) for r in q.store._db.execute(
            "SELECT action,outcome FROM audit_events WHERE action LIKE ? AND seq>?", ('mesh.recovery.%', recovery_tail))])
        assert {(r['action'],r['outcome']) for r in rows} == {
            ('mesh.recovery.attempt','attempted'), ('mesh.recovery.reconcile','committed')}
        assert len(rows) == 2
    final = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))
    assert final['mesh_bound'] == 1 and final['mesh_transition_id'] is None
    assert final['created_at'] == row['created_at'] and marker in f.backend.objects
    if action == 'prepare-populated':
        assert await f.backend.storage.get(SPACE+'/bank/project.md') == 'Existing populated business content'
    assert runtime.authority.verify_audit()


async def test_refused_pair_command_does_not_block_another_pair(enrollment):
    _, _, delivery = await operator_login(enrollment)
    service, *_ = await _build_admin_instances(221,222)
    async with client(service) as c:
        first = await post(c, delivery, 'invitation', space_id=SPACE, scopes=['read'])
        second = await post(c, delivery, 'invitation', space_id=SPACE, scopes=['read'])
        for terminal in (False, True):
            if terminal:
                await post(c, delivery, 'cancel', pair_id=first['pair_id'])
            before = service._storage_factory().snapshot()
            refused = await c.post('/api/admin/mesh/approve', headers=headers(delivery),
                json=dict(confirm=True, pair_id=first['pair_id']))
            assert refused.status_code == 400
            assert service._storage_factory().snapshot() == before
            await post(c, delivery, 'cancel', pair_id=second['pair_id'])
            second = await post(c, delivery, 'invitation', space_id=SPACE, scopes=['read'])
            row = c.mesh_runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))
            assert row['mesh_bound'] == 1 and row['mesh_transition_id'] is None


@pytest.mark.parametrize('contender', ['browser', 'scheduled', 'child'])
async def test_live_mesh_admission_keeps_its_own_completion(enrollment, monkeypatch, contender):
    from live_mem.mesh.authority_store import recover_pending
    _, _, delivery = await operator_login(enrollment)
    source, *_ = await _build_admin_instances(225,226)
    entered, release = asyncio.Event(), asyncio.Event()
    children = []
    real_put, sessions = source.store.put_session, []
    async def held_put(session):
        sessions.append(session.pair_id)
        if len(sessions) == 1:
            if contender == 'child':
                children.append(asyncio.create_task(recover_pending(runtime, source)))
            entered.set()
            await release.wait()
        await real_put(session)
    monkeypatch.setattr(source.store, 'put_session', held_put)
    async with client(source) as c:
        async def invitation(scopes):
            return await c.post('/api/admin/mesh/invitation', headers=headers(delivery),
                json=dict(confirm=True, space_id=SPACE, scopes=scopes))
        runtime = c.mesh_runtime
        first = asyncio.create_task(invitation(['read']))
        await asyncio.wait_for(entered.wait(), 10)
        event_id = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))['mesh_transition_id']
        second = children[0] if contender == 'child' else asyncio.create_task(
            invitation(['read','commit']) if contender == 'browser' else recover_pending(runtime, source))
        try:
            for _ in range(50):
                await asyncio.sleep(0)
            assert not second.done()
        finally:
            release.set()
        a, b = await asyncio.wait_for(asyncio.gather(first, second), 10)
        assert a.status_code == 200 and a.json()['secret'], a.text
        if contender == 'browser':
            assert b.status_code == 200 and b.json()['secret'], b.text
            assert a.json()['pair_id'] != b.json()['pair_id'] and len(sessions) == 2
        else:
            assert b == 0 and len(sessions) == 1
        rows = runtime.authority.read(None, lambda q: [dict(r) for r in q.store._db.execute(
            "SELECT action,actor_kind,detail FROM audit_events WHERE action LIKE ?", ('mesh.%.reconcile',))])
        own = [r for r in rows if json.loads(r['detail'])['settles_event_id'] == event_id]
        assert len(own) == 1 and own[0]['action'] == 'mesh.invitation.reconcile' and own[0]['actor_kind'] == 'user'
        assert runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))['mesh_transition_id'] is None


async def test_real_server_startup_completes_signed_mesh_owner(neutral_factory, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from live_mem.mesh import replay
    # This test owns its temporary lock directory on macOS/CI overlay; actual
    # flock and process ownership stay real, the Linux FS allowlist is separate.
    monkeypatch.setattr(replay, '_require_process_lock_filesystem', lambda fd: None)
    source, *_ = await build_peers(223,224)
    invitation = await source.create_invitation(SPACE, requested_scopes=['read'])
    from live_mem.core.consolidation_queue import reset_consolidation_queue_for_tests
    reset_consolidation_queue_for_tests()  # The offline peer fixture is not the API process.
    from live_mem.mesh.artifacts import SignedMeshArtifact
    signed = SignedMeshArtifact.from_bytes(invitation['invitation_bytes'])
    mesh = SimpleNamespace(config=source._config, space_id=SPACE,
        owner=dict(kind='pair', role='source', pair_id=invitation['pair_id'], digest=signed.digest()),
        objects=source._storage_factory().snapshot())
    await run_store_admission(neutral_factory, tmp_path, monkeypatch, False, mesh=mesh)


@pytest.mark.parametrize('outcome', ['attempted', 'uncertain'])
async def test_mesh_transaction_refuses_interleaved_unsettled_effect(enrollment, monkeypatch, outcome):
    from live_mem.core import consolidation_queue
    monkeypatch.setattr(consolidation_queue, '_queue_service', None)
    from dataclasses import replace
    from uuid import UUID, uuid4, uuid5
    from hivemind_authority.protocol import StoreError
    _, _, delivery = await operator_login(enrollment)
    _, service, physical = await _local_service()
    runtime = runtime_for(service)
    from live_mem.core.durable_queue import DurableConsolidationQueue
    service._consolidation_queue = DurableConsolidationQueue(runtime)
    async def readiness(_space):
        return {'running_job_id': '', 'queued_count': 0}
    monkeypatch.setattr(service._consolidation_queue, 'get_space_readiness_summary', readiness)
    real = runtime.authority.transact
    committed = replace(event('mid.write', 'object', SPACE+'/bank/worker.md'), event_id=str(uuid4()),
        outcome='committed', detail=json.dumps(dict(space_id=SPACE, object_key=SPACE+'/bank/worker.md', effect='put'), sort_keys=True, separators=(',', ':')))
    pending = replace(committed, event_id=str(uuid5(UUID(committed.event_id), outcome)), outcome=outcome,
        detail=json.dumps(dict(space_id=SPACE, object_key=committed.target_id, settles_event_id=committed.event_id, effect='put'), sort_keys=True, separators=(',', ':')))
    def race(scope, version, audit, command):
        if audit.action == 'mesh.prepare-source.admit':
            monkeypatch.setattr(runtime.authority, 'transact', real)
            runtime.authority.append_audit(pending)
            raise StoreError('conflict')
        return real(scope, version, audit, command)
    async with client(service) as c:
        state = (await c.get('/api/admin/mesh/source-readiness/'+SPACE, headers=headers(delivery))).json()['source']
        before = physical.snapshot()
        monkeypatch.setattr(runtime.authority, 'transact', race)
        result = await c.post('/api/admin/mesh/prepare-source', headers=headers(delivery),
            json=dict(confirm=True, quiesced=True, space_id=SPACE, expected_state_token=state['state_token']))
        assert result.status_code == 409 and result.json()['code'] == 'mesh_effect_pending', result.text
        row = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))
        assert row['mesh_bound'] == 0 and row['mesh_transition_id'] is None
        assert physical.snapshot() == before
        runtime.authority.append_audit(committed)
        await post(c, delivery, 'prepare-source', space_id=SPACE, quiesced=True, expected_state_token=state['state_token'])
        row = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))
        assert row['mesh_bound'] == 1 and row['mesh_transition_id'] is None


async def test_target_cancel_and_terminal_history_do_not_rebind_local_data(enrollment):
    from live_mem.core.reservation_guard import assert_direct_local_allowed
    from tests.native_mesh_store_fixtures import CURRENT_RUNTIME
    _, _, delivery = await operator_login(enrollment)
    a, b, _, _, _, physical, *_ = await _build_admin_instances(217,218)
    async with client(a) as ca, client(b) as cb:
        inv = await post(ca, delivery, 'invitation', space_id=SPACE, scopes=['read','commit'])
        await post(cb, delivery, 'accept', invitation=inv['invitation'], secret=inv['secret'],
            source_endpoint=A_URL, target_space_id=SPACE, scopes=['read','commit'], quiesced=True)
        await post(ca, delivery, 'cancel', pair_id=inv['pair_id'])
        await post(cb, delivery, 'cancel', pair_id=inv['pair_id'])
        runtime = cb.mesh_runtime
        assert runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))['mesh_bound'] == 0
        token = CURRENT_RUNTIME.set(runtime)
        try:
            await assert_direct_local_allowed(SPACE)
        finally:
            CURRENT_RUNTIME.reset(token)
        await physical.put(SPACE+'/bank/local.md', 'New local business bytes after positive release')
        before, version = physical.snapshot(), runtime.authority.store_version
        for action in ('abandon', 'resume'):
            result = await cb.post('/api/admin/mesh/'+action, headers=headers(delivery),
                json=dict(confirm=True, pair_id=inv['pair_id']))
            assert result.status_code == 400
            assert runtime.authority.store_version == version
            assert physical.snapshot() == before
        await post(cb, delivery, 'cancel', pair_id=inv['pair_id'])
        final = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))
        assert final['mesh_bound'] == 0 and final['mesh_transition_id'] is None
        assert physical.snapshot() == before


@pytest.mark.parametrize('legacy_endpoints', [False, True])
async def test_native_accept_retry_binds_expected_owner(enrollment, legacy_endpoints):
    from dataclasses import replace
    _, _, delivery = await operator_login(enrollment)
    a, b, *_ = await _build_admin_instances(241, 242)
    async with client(a) as ca, client(b) as cb:
        inv = await post(ca, delivery, 'invitation', space_id=SPACE, scopes=['read', 'commit'])
        await post(cb, delivery, 'accept', invitation=inv['invitation'], secret=inv['secret'],
                   source_endpoint=A_URL, target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True)
        session = await b.store.get_session(inv['pair_id'])
        if legacy_endpoints:
            session = replace(session, source_endpoint=session.source_endpoint + ':443/',
                              target_endpoint=session.target_endpoint + ':443/')
            await b.store.put_session(session)
        runtime = cb.mesh_runtime
        tail = runtime.authority.read(None, lambda q: q.audit_tail()['seq'])
        result = await post(cb, delivery, 'accept', invitation=inv['invitation'], secret=inv['secret'],
                            source_endpoint=A_URL, target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True)
        assert result['state'] == 'claimed'
        rows = runtime.authority.read(None, lambda q: [dict(row) for row in q.store._db.execute(
            'SELECT action, outcome, detail FROM audit_events WHERE seq>? ORDER BY seq', (tail,))])
        admitted = [row for row in rows if row['action'] == 'mesh.accept.admit']
        assert len(admitted) == 1 and admitted[0]['outcome'] == 'admitted'
        owner = json.loads(json.loads(admitted[0]['detail'])['mesh_owner'])
        assert owner == dict(kind='pair', role='target', pair_id=inv['pair_id'],
                             digest=session.invitation_digest,
                             scopes_digest=b._target_requested_scopes_digest(session))


@pytest.mark.parametrize('legacy_endpoints', [False, True])
async def test_accept_retry_after_release_keeps_local_writes_available(enrollment, legacy_endpoints):
    from dataclasses import replace
    from live_mem.core.reservation_guard import assert_direct_local_allowed
    from tests.native_mesh_store_fixtures import CURRENT_RUNTIME
    _, _, delivery = await operator_login(enrollment)
    a, b, _, _, _, physical, *_ = await _build_admin_instances(245, 246)
    async with client(a) as ca, client(b) as cb:
        inv = await post(ca, delivery, 'invitation', space_id=SPACE, scopes=['read', 'commit'])
        await post(cb, delivery, 'accept', invitation=inv['invitation'], secret=inv['secret'],
                   source_endpoint=A_URL, target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True)
        await post(ca, delivery, 'cancel', pair_id=inv['pair_id'])
        await post(cb, delivery, 'cancel', pair_id=inv['pair_id'])
        runtime = cb.mesh_runtime
        if legacy_endpoints:
            session = await b.store.get_session(inv['pair_id'])
            await b.store.put_session(replace(session, source_endpoint=session.source_endpoint + ':443/',
                                              target_endpoint=session.target_endpoint + ':443/'))
        result = await cb.post('/api/admin/mesh/accept', headers=headers(delivery), json=dict(
            confirm=True, invitation=inv['invitation'], secret=inv['secret'], source_endpoint=A_URL,
            target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True))
        assert result.status_code == 200 and result.json()['state'] == 'cancelled', result.text
        row = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))
        assert row['mesh_bound'] == 0 and row['mesh_transition_id'] is None
        token = CURRENT_RUNTIME.set(runtime)
        try:
            await assert_direct_local_allowed(SPACE)
        finally:
            CURRENT_RUNTIME.reset(token)
        await physical.put(SPACE+'/bank/retry-local.md', 'local write after released retry')


async def test_terminal_accept_retry_does_not_clear_existing_binding(enrollment):
    from dataclasses import replace
    from live_mem.core.reservation_guard import assert_direct_local_allowed, DirectLocalProvenanceError
    from tests.native_mesh_store_fixtures import CURRENT_RUNTIME
    _, _, delivery = await operator_login(enrollment)
    a, b, *_ = await _build_admin_instances(251, 252)
    async with client(a) as ca, client(b) as cb:
        inv = await post(ca, delivery, 'invitation', space_id=SPACE, scopes=['read', 'commit'])
        await post(cb, delivery, 'accept', invitation=inv['invitation'], secret=inv['secret'],
                   source_endpoint=A_URL, target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True)
        session = await b.store.get_session(inv['pair_id'])
        await b.store.put_session(replace(session, state='cancelled'))
        result = await cb.post('/api/admin/mesh/accept', headers=headers(delivery), json=dict(
            confirm=True, invitation=inv['invitation'], secret=inv['secret'], source_endpoint=A_URL,
            target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True))
        assert result.status_code == 200 and result.json()['state'] == 'cancelled', result.text
        runtime = cb.mesh_runtime
        row = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))
        assert row['mesh_bound'] == 1
        token = CURRENT_RUNTIME.set(runtime)
        try:
            with pytest.raises(DirectLocalProvenanceError):
                await assert_direct_local_allowed(SPACE)
        finally:
            CURRENT_RUNTIME.reset(token)


async def test_legacy_accept_retry_with_lost_reservation_has_no_effect(enrollment):
    from dataclasses import replace
    _, _, delivery = await operator_login(enrollment)
    a, b, _, _, _, physical, *_ = await _build_admin_instances(249, 250)
    async with client(a) as ca, client(b) as cb:
        inv = await post(ca, delivery, 'invitation', space_id=SPACE, scopes=['read', 'commit'])
        await post(cb, delivery, 'accept', invitation=inv['invitation'], secret=inv['secret'],
                   source_endpoint=A_URL, target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True)
        session = await b.store.get_session(inv['pair_id'])
        await b.store.put_session(replace(session, source_endpoint=session.source_endpoint + ':443/',
                                          target_endpoint=session.target_endpoint + ':443/'))
        await b.store.release(SPACE, inv['pair_id'])
        runtime = cb.mesh_runtime
        before_row = runtime.authority.read(TENANT, lambda q: dict(q.get('spaces', (SPACE,))))
        before = physical.snapshot()
        result = await cb.post('/api/admin/mesh/accept', headers=headers(delivery), json=dict(
            confirm=True, invitation=inv['invitation'], secret=inv['secret'], source_endpoint=A_URL,
            target_space_id=SPACE, scopes=['read', 'commit'], quiesced=True))
        assert result.status_code == 400 and result.json()['code'] == 'pair_conflict', result.text
        assert runtime.authority.read(TENANT, lambda q: dict(q.get('spaces', (SPACE,)))) == before_row
        assert physical.snapshot() == before


async def test_worker_admission_and_effect_refused_during_mesh_transition(enrollment, monkeypatch):
    from live_mem.core import consolidation_queue
    monkeypatch.setattr(consolidation_queue, '_queue_service', None)
    from dataclasses import replace
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.protocol import StoreError
    _, _, delivery = await operator_login(enrollment)
    _, service, _ = await _local_service()
    runtime = runtime_for(service)
    from live_mem.core.durable_queue import DurableConsolidationQueue
    service._consolidation_queue = DurableConsolidationQueue(runtime)
    async def readiness(_space):
        return {'running_job_id': '', 'queued_count': 0}
    monkeypatch.setattr(service._consolidation_queue, 'get_space_readiness_summary', readiness)
    jobs = JobRepository(runtime.authority)
    jobs.enqueue(TENANT, 'pre-mesh-job', SPACE, 'consolidation', {}, AT)
    jobs.enqueue(TENANT, 'queued-before-mesh', SPACE, 'consolidation', {}, AT)
    jobs.claim(TENANT, 'worker', AT, lease_seconds=60)
    real = runtime.authority.transact
    seen = []
    def interleave(scope, version, audit, command):
        result = real(scope, version, audit, command)
        if audit.action == 'mesh.prepare-source.admit':
            row = runtime.authority.read(TENANT, lambda q: q.get('spaces', (SPACE,)))
            assert row['mesh_bound'] == 1 and row['mesh_transition_id'] == audit.event_id
            with pytest.raises(StoreError, match='^space_mesh_bound$'):
                jobs.enqueue(TENANT, 'post-mesh-job', SPACE, 'consolidation', {}, AT)
            attempted = replace(event('mid.write', 'object', SPACE+'/bank/worker.md'), outcome='attempted',
                detail=json.dumps({'space_id': SPACE, 'object_key': SPACE+'/bank/worker.md'}, sort_keys=True, separators=(',', ':')))
            with pytest.raises(StoreError, match='^space_mesh_bound$'):
                runtime.authority.append_audit(attempted, fence=('pre-mesh-job', 1))
            assert runtime.authority.read(None, lambda q: q.audit_event(attempted.event_id)) is None
            assert jobs.succeed(TENANT, 'pre-mesh-job', 'worker', 1, AT)['state'] == 'succeeded'
            assert jobs.claim(TENANT, 'worker', AT, lease_seconds=60) is None
            assert jobs.get(TENANT, 'queued-before-mesh')['state'] == 'queued'
            seen.append(True)
        return result
    async with client(service) as c:
        state = (await c.get('/api/admin/mesh/source-readiness/'+SPACE, headers=headers(delivery))).json()['source']
        monkeypatch.setattr(runtime.authority, 'transact', interleave)
        await post(c, delivery, 'prepare-source', space_id=SPACE, quiesced=True, expected_state_token=state['state_token'])
    assert seen == [True]
    assert jobs.get(TENANT, 'post-mesh-job') is None
