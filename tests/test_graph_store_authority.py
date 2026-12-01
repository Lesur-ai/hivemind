"""Graph's consumer of Core's authority-store ``check`` and ``session-read`` answers (#1758).

Core side: the real ``GraphReadRouter`` over #1729's snapshot fixture. Graph side:
the real ``NativeCoreReader``. Core's startup answer selects the mode: in store mode
Graph never reads a Root, even a retained one, so tests count every Root lookup.
"""
import contextlib
import json
from types import SimpleNamespace
from uuid import UUID

import httpx
import pytest

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.protocol import Audit
# #1729's own Core fixture: the contract test must consume exactly what Core produces.
from tests.test_authority_reads import AT, DEPLOYMENT, TENANT, _graph_runtime

CALLER_AGENT = str(UUID(int=101))
class Root:
    """The Graph-side Root object (absent unless a test retains one); counts every lookup."""

    def __init__(self, text=None):
        self.text, self.reads = text, 0

    async def __call__(self):
        self.reads += 1
        return self.text


class Tamper(httpx.AsyncBaseTransport):
    """The real Core app behind HTTP; once armed, rewrites each ``/check`` answer.

    ``rewrite(n, body)`` gets the 1-based call number since arming and Core's decoded
    JSON; it returns the JSON to deliver, or bytes for an answer built on the wire.
    """

    def __init__(self, app, rewrite=None):
        self.inner, self.rewrite, self.calls, self.armed = httpx.ASGITransport(app=app), rewrite, 0, False
        self.requests = []

    def arm(self, rewrite=None):
        self.rewrite = rewrite or self.rewrite
        self.armed, self.calls = True, 0

    async def handle_async_request(self, request):
        response = await self.inner.handle_async_request(request)
        if request.url.path != '/_internal/auth17/check':
            return response
        self.calls += 1
        self.requests.append(json.loads(request.content))
        if not self.armed or response.status_code != 200 or self.rewrite is None:
            return response
        delivered = self.rewrite(self.calls, json.loads(await response.aread()))
        content = delivered if type(delivered) is bytes else json.dumps(delivered).encode()
        return httpx.Response(200, content=content, headers={'content-type': 'application/json'})


@pytest.fixture(autouse=True)
def no_mode_record(monkeypatch):
    # No mode record in the bucket: the reader pins on/0 as a ledger Graph does.
    monkeypatch.setattr('mcp_memory.auth.local_mode_gate.read_transport_bundle', lambda: None)


def _core(monkeypatch, **options):
    from live_mem.auth.graph_read import GraphReadRouter
    from live_mem.core import auth_runtime

    runtime, transport, caller, session, user = _graph_runtime(FakeAuthority(DEPLOYMENT), **options)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)

    async def root_must_not_be_read():
        raise AssertionError('store-mode Core must not observe the Root')
    runtime.current = root_must_not_be_read

    async def app(scope, receive, send):
        # The real middleware proves the transport bearer; forward exactly what the header carries.
        header = dict(scope['headers']).get(b'authorization', b'').decode()
        scope['auth17_transport_bearer'] = header.removeprefix('Bearer ')
        await GraphReadRouter(None)(scope, receive, send)

    yield SimpleNamespace(runtime=runtime, app=app, caller=caller, session=session, user=user, writes=0)
    runtime.authority._db.close()


@pytest.fixture
def core(monkeypatch):
    yield from _core(monkeypatch)


@pytest.fixture
def owned_core(monkeypatch):
    # An owned agent reads a personal space only through its owner's grant.
    yield from _core(monkeypatch, owned=True)


def write(core, command):
    """One audited store commit, so Core's ``store_version`` moves."""
    core.writes += 1
    audit = Audit(str(UUID(int=9000 + core.writes)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'fixture.write', 'deployment', DEPLOYMENT, 'success')
    core.runtime.authority.transact(None, core.runtime.authority.store_version, audit, command)


def bump(core):
    write(core, lambda tx: tx.put('tenants', dict(tenant_id=str(UUID(int=7000 + core.writes)),
                                                  name='bump', status='active')))


@contextlib.asynccontextmanager
async def serving(core, *, root=None, transport='transport', wrap=None):
    from mcp_memory.auth.native_reader import NativeCoreReader
    from mcp_memory.auth.s3_token_validator import S3TokenValidator

    layer = wrap or httpx.ASGITransport(app=core.app)
    settings = SimpleNamespace(hivemind_auth_core_url='http://core.test',
                               hivemind_auth_deployment_id=DEPLOYMENT, hivemind_auth_transport_token=transport)
    reader = NativeCoreReader(settings, validator=S3TokenValidator(read_tokens_json=root or Root()),
                              client=httpx.AsyncClient(transport=layer, base_url='http://core.test'))
    await reader.start()
    try:
        yield reader
    finally:
        await reader.close()


@pytest.mark.asyncio
async def test_sqlite_native_start_constructs_and_closes_its_own_ticket_client(core, monkeypatch):
    from unittest.mock import AsyncMock
    from mcp_memory.auth.core_authority import AuthorityUnavailable
    from mcp_memory.auth.native_reader import NativeCoreReader
    from mcp_memory.auth.s3_token_validator import S3TokenValidator

    clients, requests = [], []
    original_client = httpx.AsyncClient
    class CoreTransport(httpx.AsyncBaseTransport):
        def __init__(self):
            self.inner = httpx.ASGITransport(app=core.app)
        async def handle_async_request(self, request):
            requests.append((request.url.host, request.url.path))
            return await self.inner.handle_async_request(request)
    def client_factory(*args, **kwargs):
        limits = kwargs.get('limits')
        assert limits is not None and limits.keepalive_expiry == 4.0
        assert limits.max_connections == 100 and limits.max_keepalive_connections == 20
        assert kwargs['timeout'] == 10 and not kwargs['trust_env'] and not kwargs['follow_redirects']
        client = original_client(*args, transport=CoreTransport(), **kwargs)
        clients.append(client)
        return client
    monkeypatch.setattr(httpx, 'AsyncClient', client_factory)
    root = Root()
    settings = SimpleNamespace(storage_backend='sqlite',
        hivemind_core_internal_url='http://core-machine.test:8003',
        hivemind_auth_core_url='http://core.test', hivemind_auth_deployment_id=DEPLOYMENT,
        hivemind_auth_transport_token='transport')
    reader = NativeCoreReader(settings, validator=S3TokenValidator(read_tokens_json=root))
    # A native store Core refuses the retired Root observation. Only this
    # legacy observation is doubled; store admission and ticket handlers run.
    monkeypatch.setattr(reader, 'observe', AsyncMock(side_effect=AuthorityUnavailable()))
    await reader.start()
    try:
        assert reader.started and not reader.store and reader.mode_context is None
        assert requests == []  # Graph-first readiness performs no Core request.
        assert await reader.check(None, _startup=True, transport='transport') is None
        assert reader.store and reader.mode_context == ('on', 0)
        header = session_header(core)
        auth = await reader.session_bridge('transport', header)
        assert auth['type'] == 'auth17-session-bridge' and auth['permissions'] == ['read']
        assert auth['memory_ids'] == [json.loads(header)['memory_id']] and auth['job_access'] == 'own'
        assert ('core-machine.test', '/_internal/auth17/check') in requests
        assert ('core.test', '/_internal/auth17/tickets/session-read') in requests
        assert root.reads == 0 and len(clients) == 2
    finally:
        await reader.close()
    assert all(client.is_closed for client in clients)


@contextlib.asynccontextmanager
async def idle_boundary_http(app, monkeypatch):
    """Existing real HTTP runner, with a deterministic server-close/pool-check race.

    Only HTTPcore's idle clock advances. At 4.99s, close a socket the pool still
    selects using Uvicorn's real 5s timer callback, after its readability check.
    This models the narrow ordering of the two clocks, without a timing lottery.
    """
    import httpcore._async.http11 as http11
    import uvicorn
    from uvicorn.protocols.http.h11_impl import H11Protocol
    from tests.test_mcp2_transport import _running_http

    clock = SimpleNamespace(now=100.0, armed=False, force=False, closures=0, protocols={})
    class Witness(H11Protocol):
        def connection_made(self, transport):
            super().connection_made(transport)
            clock.protocols[self.client[1]] = self

    config, expired = uvicorn.Config, http11.AsyncHTTP11Connection.has_expired
    def configured(*args, **kwargs):
        return config(*args, **kwargs, http=Witness)

    def checked(connection):
        result = expired(connection)
        aged = (connection._expire_at is not None and
                clock.now - (connection._expire_at - connection._keepalive_expiry) >= 4.98)
        if clock.armed and (aged or clock.force) and not result and connection.is_idle():
            port = connection._network_stream.get_extra_info('client_addr')[1]
            protocol = clock.protocols[port]
            assert protocol.timeout_keep_alive == 5
            protocol.timeout_keep_alive_handler()
            clock.closures += 1
        return result

    monkeypatch.setattr(uvicorn, 'Config', configured)
    monkeypatch.setattr(http11, 'time', SimpleNamespace(monotonic=lambda: clock.now))
    monkeypatch.setattr(http11.AsyncHTTP11Connection, 'has_expired', checked)
    traffic = []
    async with _running_http(app, lifespan='off', traffic=traffic) as url:
        yield url, traffic, clock


@pytest.mark.asyncio
@pytest.mark.parametrize('storage_backend', ['s3', 'sqlite'])
async def test_owned_core_pools_reuse_then_renew_before_server_idle_close(core, monkeypatch, storage_backend):
    import asyncio
    from unittest.mock import AsyncMock
    from mcp_memory.auth.core_authority import AuthorityUnavailable
    from mcp_memory.auth.native_reader import NativeCoreReader, NativeReadRefusal, TicketDenied
    from mcp_memory.auth.s3_token_validator import S3TokenValidator

    root = Root()
    async with idle_boundary_http(core.app, monkeypatch) as (url, traffic, clock):
        settings = SimpleNamespace(storage_backend=storage_backend, hivemind_core_internal_url=url,
            hivemind_auth_core_url=url, hivemind_auth_deployment_id=DEPLOYMENT,
            hivemind_auth_transport_token='transport')
        reader = NativeCoreReader(settings, validator=S3TokenValidator(read_tokens_json=root))
        # The retired Root observation is not part of the store transport under test.
        monkeypatch.setattr(reader, 'observe', AsyncMock(side_effect=AuthorityUnavailable()))
        clients = []
        try:
            await reader.start()
            await reader.check(None, _startup=True)
            first = await reader.check(core.caller)
            check_port = traffic[-1]['port']
            assert len(first['memory_ids']) == 43
            assert (await reader.check(core.caller)) == first
            assert traffic[-1]['port'] == check_port
            header = session_header(core)
            await reader.session_bridge('transport', header)
            ticket_port = traffic[-1]['port']
            await reader.session_bridge('transport', header)
            assert traffic[-1]['port'] == ticket_port
            assert len(clock.protocols) == (2 if storage_backend == 'sqlite' else 1)

            # Client says 4.99s; server's timeout fires at 5s immediately after
            # pool inspection if the old 5s expiry still admits this socket.
            clock.now += 4.99
            clock.armed = True
            assert (await reader.check(core.caller)) == first
            assert traffic[-1]['port'] != check_port
            clock.now += 4.99
            await reader.session_bridge('transport', header)
            assert traffic[-1]['port'] != ticket_port
            assert clock.closures == 0
            # SQLite's bridge also renews its separate machine proof at this idle boundary.
            assert len(clock.protocols) == (5 if storage_backend == 'sqlite' else 3)

            # A pooled connection is transport only: concurrent callers keep
            # their own identity/scope and the very next read sees revocation.
            from live_mem.core.auth_browser import hashed
            other_agent, other_credential = str(UUID(int=401)), str(UUID(int=402))
            def second_caller(tx):
                scoped = tx.scoped(TENANT)
                scoped.put('agents', dict(agent_id=other_agent, tenant_id=TENANT, name='other',
                    kind='system', status='active', owner_user_id=None, revision=1))
                scoped.put('credentials', dict(credential_id=other_credential, tenant_id=TENANT,
                    kind='agent', principal_kind='agent', principal_id=other_agent,
                    secret_hash=hashed('other-caller'), not_after=None, revoked_at=None))
                scoped.put('grants', dict(grant_id=str(UUID(int=4000)), tenant_id=TENANT,
                    subject_kind='agent', subject_id=other_agent, scope_kind='space', scope_id='space-43',
                    level='read', created_by=None, revoked_at=None))
            write(core, second_caller)
            clock.armed = False
            normal, other = await asyncio.gather(reader.check(core.caller), reader.check('other-caller'))
            assert normal['client_name'] == CALLER_AGENT and len(normal['memory_ids']) == 43
            assert other['client_name'] == other_agent and other['memory_ids'] == ['space-43']
            def revoke(tx):
                scoped = tx.scoped(TENANT)
                for grant in (1000, 2000):
                    row = dict(scoped.get('grants', (str(UUID(int=grant)),)))
                    scoped.put('grants', row | {'revoked_at': AT})
            write(core, revoke)
            assert (await reader.check(core.caller))['memory_ids'] == [f'space-{i:02d}' for i in range(1, 43)]
            before = len(traffic)
            with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
                await reader.session_bridge('transport', header)
            assert len(traffic) == before + (2 if storage_backend == 'sqlite' else 1)
            assert traffic[-1]['status'] == 403  # SQLite also proves its machine transport once.

            # Even with the safe margin, a genuine connection loss fails closed
            # once. Never replay a ticket whose effect could already be admitted.
            clock.armed = clock.force = True
            sending = AsyncMock(wraps=reader.client.post)
            monkeypatch.setattr(reader.client, 'post', sending)
            with pytest.raises(TicketDenied, match='^auth17_ticket_unavailable$'):
                await reader.ticket('session-read', json.loads(header))
            assert sending.await_count == 1 and clock.closures >= 1
            clients = [c for c in (reader.client, reader._machine) if c is not None]
            for client in clients:
                pool = client._transport._pool
                assert (pool._max_connections, pool._max_keepalive_connections, pool._keepalive_expiry) == (100, 20, 4.0)
                assert client.timeout == httpx.Timeout(10) and not client.follow_redirects
            assert root.reads == 0
        finally:
            print(f'1940 {storage_backend}: TCP opens={len(clock.protocols)} idle-close races={clock.closures}')
            await reader.close()
        assert all(c.is_closed for c in clients)


def session_header(core, space='space-00'):
    from live_mem.core.memory_id import derive_memory_id
    return json.dumps(dict(session_id=core.session, user_id=core.user, binding_id=None,
                           space_id=space, memory_id=derive_memory_id(space))).encode()


@pytest.mark.asyncio
async def test_store_mode_long_read_succeeds_with_no_root(core):
    """Acceptance 1: RED without the consumer change (start refuses a missing Root)."""
    from live_mem.core.auth_browser import hashed
    root, tamper = Root(), Tamper(core.app)
    async with serving(core, root=root, wrap=tamper) as reader:
        assert reader.started and reader.store and root.reads == 0
        auth = await reader.check(core.caller)
        again = await reader.check(core.caller)
        assert auth == again
        assert auth['type'] == 'auth17' and auth['permissions'] == ['read']
        assert auth['client_name'] == CALLER_AGENT and auth['token_hash'] == hashed(core.caller)
        assert auth['memory_ids'] == [f'space-{index:02d}' for index in range(43)]
        assert set(auth['identity']) == {'mode', 'credential_id', 'token_hash', 'agent_id',
                                         'association_revision', 'capability_id'}
        assert root.reads == 0  # no Root lookup, at startup or for any LONG read
        # Core's route still wants the digest field; Graph sends the digest of nothing, never a Root's.
        nothing = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
        assert tamper.requests == [dict(version=1, deployment_id=DEPLOYMENT, snapshot_sha256=nothing, caller_bearer=bearer)
                                   for bearer in (None, core.caller, core.caller)]


@pytest.mark.asyncio
async def test_store_changes_are_visible_on_the_next_check_without_a_graph_cache(core):
    async with serving(core) as reader:
        assert len((await reader.check(core.caller))['memory_ids']) == 43
        write(core, lambda tx: tx.scoped(TENANT).put('grants', dict(
            tx.scoped(TENANT).get('grants', (str(UUID(int=1000)),))) | {'revoked_at': AT}))
        assert (await reader.check(core.caller))['memory_ids'] == [f'space-{index:02d}' for index in range(1, 43)]


@pytest.mark.asyncio
async def test_store_mode_maps_a_personal_space_to_its_derived_memory_id(owned_core):
    core = owned_core
    from live_mem.core.memory_id import derive_memory_id

    def personal(tx):
        scoped = tx.scoped(TENANT)
        scoped.put('spaces', dict(space_id='personal-1', tenant_id=TENANT, owner_user_id=core.user, kind='personal',
                                  created_at=AT, retired_at=None, status='active', status_changed_at=AT))
        for grant_id, kind, subject in ((9101, 'agent', CALLER_AGENT), (9102, 'user', core.user)):
            scoped.put('grants', dict(grant_id=str(UUID(int=grant_id)), tenant_id=TENANT, subject_kind=kind,
                                      subject_id=subject, scope_kind='space', scope_id='personal-1',
                                      level='read', created_by=None, revoked_at=None))
    write(core, personal)
    async with serving(core) as reader:
        ids = (await reader.check(core.caller))['memory_ids']
        assert derive_memory_id('personal-1') in ids and 'personal-1' not in ids
        assert 'space-00' in ids


@pytest.mark.asyncio
async def test_store_mode_session_read_and_transport_proof_need_no_root(core):
    def second_transport(tx):
        from live_mem.core.auth_browser import hashed
        scoped = tx.scoped(TENANT)
        agent, credential = str(UUID(int=301)), str(UUID(int=302))
        scoped.put('agents', dict(agent_id=agent, tenant_id=TENANT, name=agent, kind='system',
                                  status='active', owner_user_id=None, revision=1))
        scoped.put('credentials', dict(credential_id=credential, tenant_id=TENANT, kind='internal',
                                       principal_kind='agent', principal_id=agent, secret_hash=hashed('transport-b'),
                                       not_after=None, revoked_at=None))
        tx.put('agent_operator_grants', dict(agent_id=agent, origin='import_1_6', created_by=None, revoked_at=None))
    write(core, second_transport)
    from mcp_memory.auth.native_reader import NativeReadRefusal
    root, tamper = Root(), Tamper(core.app)
    async with serving(core, root=root, wrap=tamper) as reader:
        header = session_header(core)
        tamper.arm()
        # Graph's own transport bearer: the ticket answer is the proof, no extra check.
        auth = await reader.session_bridge('transport', header)
        assert auth['type'] == 'auth17-session-bridge' and auth['permissions'] == ['read']
        assert auth['memory_ids'] == [json.loads(header)['memory_id']] and auth['job_access'] == 'own'
        assert tamper.calls == 0
        # Another internal bearer is proven by a caller-less store check.
        await reader.session_bridge('transport-b', header)
        assert tamper.calls == 1
        # A caller secret is no transport: refused before any session-read ticket.
        with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
            await reader.session_bridge(core.caller, header)
        assert tamper.calls == 2
        # The imported operator grant is checked again, not cached after admission.
        write(core, lambda tx: tx.put('agent_operator_grants', dict(
            agent_id=str(UUID(int=301)), origin='import_1_6', created_by=None, revoked_at=AT)))
        with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
            await reader.session_bridge('transport-b', header)
        assert tamper.calls == 3
        assert root.reads == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('caller', ['unknown-caller', 'transport'])
async def test_core_refusal_is_final_and_not_retried(core, caller):
    from mcp_memory.auth.native_reader import NativeReadRefusal
    tamper = Tamper(core.app)
    async with serving(core, wrap=tamper) as reader:
        tamper.arm()
        with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
            await reader.check(caller)  # unknown bearer, and the internal transport used as a caller
        assert tamper.calls == 1


def _ids(body):
    return body['readable_space_ids']


def _leak(body):
    body['snapshot_sha256'] = 'a' * 64


def _foreign_identity(field, value):
    return lambda body: body['identity'].update({field: value})


def _rename_space(body, name):
    """A consistent but invalid id: the actions follow the rename, so only the id check can refuse it."""
    body['actions'][name] = body['actions'].pop(body['readable_space_ids'][0])
    body['readable_space_ids'][0] = name


def _too_many(body):
    body['readable_space_ids'] = [f'space-{index}' for index in range(2001)]
    body['actions'] = {identifier: ['read'] for identifier in body['readable_space_ids']}


MUTATIONS = {
    'store_version-text': lambda b: b.update(store_version='7'),
    'store_version-bool': lambda b: b.update(store_version=True),
    'store_version-negative': lambda b: b.update(store_version=-1),
    'store_version-float': lambda b: b.update(store_version=1.0),
    'store_version-over-int64': lambda b: b.update(store_version=2 ** 63),
    'store_version-missing': lambda b: b.pop('store_version') and None,
    # #1777: the window fields are closed too; a malformed one is retried once like any other.
    'auth_mode-missing': lambda b: b.pop('auth_mode') and None,
    'auth_mode-unknown': lambda b: b.update(auth_mode='none'),
    'auth_mode-not-text': lambda b: b.update(auth_mode=1),
    'auth_mode_epoch-missing': lambda b: b.pop('auth_mode_epoch') and None,
    'auth_mode_epoch-text': lambda b: b.update(auth_mode_epoch='0'),
    'auth_mode_epoch-bool': lambda b: b.update(auth_mode_epoch=False),
    'auth_mode_epoch-negative': lambda b: b.update(auth_mode_epoch=-1),
    'root-field-leaked': _leak,
    'authority-ledger': lambda b: b.update(authority='ledger'),
    'authority-missing': lambda b: b.pop('authority') and None,
    'version-two': lambda b: b.update(version=2),
    'version-true': lambda b: b.update(version=True),
    'foreign-deployment': lambda b: b.update(deployment_id=str(UUID(int=999, version=4))),
    'identity-null': lambda b: b.update(identity=None),
    'identity-of-another-bearer': _foreign_identity('token_hash', 'sha256:' + '0' * 64),
    'identity-capability': _foreign_identity('capability_id', 'capability'),
    'identity-legacy-mode': _foreign_identity('mode', 'legacy'),
    'identity-extra-field': _foreign_identity('tenant_id', TENANT),
    'identity-agent-not-a-uuid': _foreign_identity('agent_id', 'agent-1'),
    'identity-revision-negative': _foreign_identity('association_revision', -1),
    'space-duplicate': lambda b: _ids(b).append(_ids(b)[0]),
    'space-not-text': lambda b: _ids(b).__setitem__(0, 7),
    'space-empty': lambda b: _rename_space(b, ''),
    'space-over-128-bytes': lambda b: _rename_space(b, 's' * 129),
    'space-without-actions': lambda b: b['actions'].pop(_ids(b)[0]) and None,
    'actions-for-an-unlisted-space': lambda b: b['actions'].update({'elsewhere': ['read']}),
    'actions-without-read': lambda b: b['actions'].update({_ids(b)[0]: ['write']}),
    'actions-unknown': lambda b: b['actions'].update({_ids(b)[0]: ['read', 'root']}),
    'actions-unsorted': lambda b: b['actions'].update({_ids(b)[0]: ['write', 'read']}),
    'personal-outside-the-readable-spaces': lambda b: b.update(personal_memory_ids={'elsewhere': 'memory'}),
    'personal-memory-id-too-long': lambda b: b.update(personal_memory_ids={_ids(b)[0]: 'm' * 65}),
    'too-many-spaces': _too_many,
    'extra-key': lambda b: b.update(personal=[]),
    'not-an-object': lambda b: b'[]',
    'invalid-json': lambda b: b'{"authority":',
    'duplicate-key-with-the-same-value': lambda b: json.dumps(b).encode()[:-1] + b', "authority": "store"}',
    'duplicate-key-with-another-value': lambda b: json.dumps(b).encode()[:-1] + b', "store_version": 0}',
    'not-utf8': lambda b: b'\xff\xfe',
    'valid-answer-over-8-MiB': lambda b: json.dumps(b).encode() + b' ' * (8 * 1024 * 1024),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('name', sorted(MUTATIONS))
async def test_tampered_store_answer_is_refused_after_exactly_one_retry(core, name):
    from mcp_memory.auth.native_reader import NativeReadRefusal

    def rewrite(n, body):
        wire = MUTATIONS[name](body)
        return wire if type(wire) is bytes else body
    tamper = Tamper(core.app)
    async with serving(core, wrap=tamper) as reader:
        assert (await reader.check(core.caller))['memory_ids']  # the untampered control is accepted
        tamper.arm(rewrite)
        with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
            await reader.check(core.caller)
        assert tamper.calls == 2  # the answer, then the single retry


@pytest.mark.asyncio
async def test_a_stale_store_version_is_retried_once_and_a_fresh_retry_is_accepted(core):
    from mcp_memory.auth.native_reader import NativeReadRefusal
    tamper = Tamper(core.app)
    async with serving(core, wrap=tamper) as reader:
        bump(core)
        bump(core)
        seen = (await reader.check(core.caller))
        assert seen['memory_ids']
        def stale(n, body):
            return dict(body, store_version=body['store_version'] - 1)
        tamper.arm(lambda n, body: stale(n, body) if n == 1 else body)
        assert (await reader.check(core.caller)) == seen  # the retry reached the fresh answer
        assert tamper.calls == 2
        tamper.arm(stale)
        with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
            await reader.check(core.caller)  # a replica that stays behind is refused
        assert tamper.calls == 2
        tamper.arm(lambda n, body: body)
        bump(core)
        assert (await reader.check(core.caller))['memory_ids']  # versions only move forward
        assert tamper.calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('name,mutate', [
    ('identity', lambda b: b.update(identity={'mode': 'managed'})),
    ('rights', lambda b: b.update(readable_space_ids=['space-00'], actions={'space-00': ['read']})),
    ('personal', lambda b: b.update(personal_memory_ids={})),
    ('authority', lambda b: b.update(authority='ledger')),
])
async def test_startup_answer_must_carry_no_identity_and_no_rights(core, name, mutate):
    from mcp_memory.auth.native_reader import NativeReadRefusal
    tamper = Tamper(core.app, lambda n, body: (mutate(body), body)[1])
    tamper.armed = True
    with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
        async with serving(core, wrap=tamper):
            pytest.fail('a reader must not start on a startup answer that grants anything')
    assert tamper.calls == 2


RETAINED_ROOTS = {
    'absent': None,
    'legacy-1.6-tokens': '{"version":2,"tokens":[]}',
    'v3-of-this-deployment': json.dumps({'version': 3, 'deployment_id': DEPLOYMENT}),
    'v3-of-another-deployment': json.dumps({'version': 3, 'deployment_id': str(UUID(int=999, version=4))}),
    'corrupt': '{not json',
}


@pytest.mark.asyncio
@pytest.mark.parametrize('name', sorted(RETAINED_ROOTS))
async def test_a_retained_root_never_selects_the_mode_and_is_never_read(core, name):
    """Pilot f0c854c8: an imported deployment keeps its Root; only Core's answer picks the mode."""
    root = Root(RETAINED_ROOTS[name])
    async with serving(core, root=root) as reader:
        assert reader.store and root.reads == 0
        assert (await reader.check(core.caller))['memory_ids']
    assert root.reads == 0


NOTHING = 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855'
LEDGER_ANSWER = {'version': 1, 'deployment_id': DEPLOYMENT, 'snapshot_sha256': NOTHING, 'revision': 1,
                 'operation_id': str(UUID(int=106)), 'identity': None, 'context': {}, 'readable_space_ids': []}


def probe_harness(respond, root):
    """A reader whose Core is a stub; returns it with the list of requests Core received."""
    from mcp_memory.auth.native_reader import NativeCoreReader
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    requests = []

    def handler(request):
        requests.append(json.loads(request.content))
        return respond()
    settings = SimpleNamespace(hivemind_auth_core_url='http://core.test',
                               hivemind_auth_deployment_id=DEPLOYMENT, hivemind_auth_transport_token='transport')
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), base_url='http://core.test')
    return NativeCoreReader(settings, validator=S3TokenValidator(read_tokens_json=root), client=client), requests


# probe answer -> (stub response, Core requests expected before Graph refuses)
PROBE_REFUSALS = {
    'bearer-refused-401': (lambda: httpx.Response(401, json={'error': 'Invalid or expired token'}), 1),
    'bad-input-400': (lambda: httpx.Response(400, json={'error': 'auth_runtime_input'}), 1),
    'core-not-ready-503': (lambda: httpx.Response(503, json={'error': 'auth_runtime_state'}), 1),
    'another-403-body': (lambda: httpx.Response(403, json={'error': 'control_authority'}), 1),
    'refusal-that-is-not-json': (lambda: httpx.Response(403, content=b'denied'), 2),
    'oversized-refusal': (lambda: httpx.Response(403, content=b'x' * 5000), 1),
    'ledger-shaped-200': (lambda: httpx.Response(200, json=LEDGER_ANSWER), 2),
    'unknown-200': (lambda: httpx.Response(200, json={'ok': True}), 2),
    'invalid-json-200': (lambda: httpx.Response(200, content=b'{'), 2),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('name', sorted(PROBE_REFUSALS))
async def test_start_fails_closed_on_any_probe_answer_that_is_neither_store_nor_the_ledger_refusal(name):
    from mcp_memory.auth.native_reader import NativeReadRefusal
    respond, expected = PROBE_REFUSALS[name]
    root = Root(RETAINED_ROOTS['v3-of-this-deployment'])  # a valid Root must not rescue an unknown answer
    reader, requests = probe_harness(respond, root)
    with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
        await reader.start()
    assert len(requests) == expected and root.reads == 0
    assert not reader.started and not reader.store and reader.client is None


@pytest.mark.asyncio
@pytest.mark.parametrize('probe', ['ledger-refusal', 'transport-error'])
async def test_the_ledger_refusal_or_no_answer_hands_over_to_the_ledger_startup(probe):
    """Neither outcome is a store answer: startup refuses without reading the Root (#1731, no ledger startup)."""
    from mcp_memory.auth.native_reader import NativeReadRefusal

    def respond():
        if probe == 'transport-error':
            raise httpx.ConnectError('Core is unreachable')
        return httpx.Response(403, json={'error': 'auth_runtime_authority'})
    root = Root(RETAINED_ROOTS['v3-of-this-deployment'])
    reader, requests = probe_harness(respond, root)
    with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
        await reader.start()
    assert requests[0] == dict(version=1, deployment_id=DEPLOYMENT, snapshot_sha256=NOTHING, caller_bearer=None)
    assert root.reads == 0 and not reader.store and not reader.started


@pytest.mark.asyncio
async def test_close_during_the_startup_probe_refuses_startup_and_finishes_the_cleanup(core):
    """Round-2 F2: a store answer that lands after close() began must not revive the reader."""
    import asyncio
    from mcp_memory.auth.native_reader import NativeCoreReader, NativeReadRefusal
    from mcp_memory.auth.s3_token_validator import S3TokenValidator

    asked, release = asyncio.Event(), asyncio.Event()
    inner = httpx.ASGITransport(app=core.app)

    class Held(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            asked.set()
            await release.wait()
            return await inner.handle_async_request(request)
    settings = SimpleNamespace(hivemind_auth_core_url='http://core.test',
                               hivemind_auth_deployment_id=DEPLOYMENT, hivemind_auth_transport_token='transport')
    reader = NativeCoreReader(settings, validator=S3TokenValidator(read_tokens_json=Root()),
                              client=httpx.AsyncClient(transport=Held(), base_url='http://core.test'))
    starting = asyncio.create_task(reader.start())
    await asyncio.wait_for(asked.wait(), 5)  # the probe is in flight, Core has not answered
    closing = asyncio.create_task(reader.close())
    while reader.started or reader._close_task is None:
        await asyncio.sleep(0)  # close() has begun
    release.set()  # now the valid store answer arrives
    with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
        await asyncio.wait_for(starting, 5)
    await asyncio.wait_for(closing, 5)
    assert not reader.started and reader.client is None and not reader._checks and reader._close_task.done()
    with pytest.raises(NativeReadRefusal):
        await reader.check(core.caller)


@pytest.mark.asyncio
async def test_a_store_answer_pins_the_window_and_the_mode_record_is_never_read(core, monkeypatch):
    """#1777 acceptance 1: Core's store answer is the only mode source; the S3 record is never read.

    Mutation witness: moving ``_admit_job_mode`` (or any record read) before the probe fails here.
    """
    from mcp_memory.auth import local_mode_gate
    from mcp_memory.auth.native_reader import NativeCoreReader

    def never(*args, **kwargs):
        raise AssertionError('a store deployment read the S3 mode record')
    async def never_async(self):
        never()
    monkeypatch.setattr(local_mode_gate, 'read_transport_bundle', never)
    monkeypatch.setattr(local_mode_gate, '_read_record', never)
    monkeypatch.setattr(NativeCoreReader, '_admit_job_mode', never_async)
    tamper = Tamper(core.app)
    async with serving(core, wrap=tamper) as reader:
        monkeypatch.setattr('mcp_memory.auth.native_reader._reader', reader)
        assert reader.store and reader.mode_context == ('on', 0) and reader.local_epoch is None
        assert (await reader.check(core.caller))['client_name'] == CALLER_AGENT
        assert await reader.store_window() == ('on', 0)
        assert await local_mode_gate.refusal({'auth_mode': 'on', 'mode_epoch': 0}) is None
    assert all(request['caller_bearer'] in (None, core.caller) for request in tamper.requests)


@pytest.mark.asyncio
async def test_a_ledger_refusal_keeps_the_legacy_off_sequence(monkeypatch):
    """An off-mode reader whose probe is not a store answer refuses without reading its Root (#1731)."""
    from mcp_memory.auth.native_reader import NativeCoreReader, NativeReadRefusal

    async def off(self):
        self.mode_context = ('off', 3)
    monkeypatch.setattr(NativeCoreReader, '_admit_job_mode', off)
    root = Root()  # an off-mode ledger reader without its Root must not start
    reader, requests = probe_harness(lambda: httpx.Response(403, json={'error': 'auth_runtime_authority'}), root)
    with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
        await reader.start()
    assert len(requests) == 1 and root.reads == 0 and not reader.store


# A valid answer for another window: never retried, never accepted.
WINDOW_CHANGES = {
    'epoch-advanced': lambda b: b.update(auth_mode_epoch=b['auth_mode_epoch'] + 1),
    'mode-switched-off': lambda b: b.update(auth_mode='off', auth_mode_epoch=b['auth_mode_epoch'] + 1),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('name', sorted(WINDOW_CHANGES))
@pytest.mark.parametrize('first', ['caller', 'startup'])
async def test_a_window_change_between_probes_fails_closed_until_restart(core, name, first, monkeypatch):
    """#1777 acceptance 1: a mode or epoch change after the pin refuses every later call, even a
    return to the pinned window; only a new process pins again."""
    from mcp_memory.auth.core_authority import AuthorityUnavailable
    from mcp_memory.auth.native_reader import NativeReadRefusal, TicketDenied
    from mcp_memory.auth import local_mode_gate

    def rewrite(n, body):
        if n == 1:
            WINDOW_CHANGES[name](body)
        return body
    tamper = Tamper(core.app)
    async with serving(core, wrap=tamper) as reader:
        monkeypatch.setattr('mcp_memory.auth.native_reader._reader', reader)
        tamper.arm(rewrite)
        with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
            await (reader.check(core.caller) if first == 'caller' else reader.check(None, _startup=True))
        assert tamper.calls == 1 and reader.mode_context == ('on', 0)  # one answer, no retry
        tamper.armed = False  # Core is back at the pinned window: still refused
        with pytest.raises(NativeReadRefusal):
            await reader.check(core.caller)
        with pytest.raises(AuthorityUnavailable, match='^mode_changed$'):
            await reader.store_window()
        assert await local_mode_gate.refusal({'auth_mode': 'on', 'mode_epoch': 0}) == 'mode_changed'
        with pytest.raises(TicketDenied):
            await reader.ticket('check', {'ticket_id': str(UUID(int=1, version=4))})
        assert tamper.calls == 1  # the latch asks Core nothing more
    async with serving(core, wrap=Tamper(core.app)) as restarted:
        assert restarted.mode_context == ('on', 0) and await restarted.check(core.caller)


@pytest.mark.asyncio
async def test_an_unreachable_or_refusing_core_holds_jobs_without_pinning_anything_new(core):
    """No answer is never a window: jobs are held ``mode_unverifiable`` and the pin is kept."""
    from mcp_memory.auth import local_mode_gate, native_reader

    class Down(httpx.AsyncBaseTransport):
        def __init__(self):
            self.inner, self.down = httpx.ASGITransport(app=core.app), False

        async def handle_async_request(self, request):
            if self.down:
                raise httpx.ConnectError('Core is unreachable')
            return await self.inner.handle_async_request(request)
    layer = Down()
    async with serving(core, wrap=layer) as reader:
        previous, native_reader._reader = native_reader._reader, reader
        try:
            layer.down = True
            assert await local_mode_gate.refusal({'auth_mode': 'on', 'mode_epoch': 0}) == 'mode_unverifiable'
            layer.down = False
            assert await local_mode_gate.refusal({'auth_mode': 'on', 'mode_epoch': 0}) is None
            assert await local_mode_gate.refusal({'auth_mode': 'off', 'mode_epoch': 1}) == 'mode_changed'
        finally:
            native_reader._reader = previous


@pytest.mark.asyncio
async def test_off_window_admits_only_the_machine_bearer_core_proves(core):
    """#1777: under off nobody is a caller. Core proves the presented bearer as its transport,
    Graph accepts a caller-less answer at the pinned epoch and keeps refusing bridged callers."""
    from mcp_memory.auth.native_reader import NativeReadRefusal

    def off(n, body):
        return dict(body, auth_mode='off', auth_mode_epoch=1)
    tamper = Tamper(core.app, off)
    tamper.armed = True
    async with serving(core, wrap=tamper) as reader:
        assert reader.mode_context == ('off', 1) and reader.local_epoch == 1
        machine = await reader.check('transport')
        assert machine == dict(type='local-internal', client_name='internal-long', permissions=['read', 'write'],
                               memory_ids=[], mode_epoch=1)
        assert tamper.requests[-1]['caller_bearer'] is None
        with pytest.raises(NativeReadRefusal):
            await reader.check(core.caller)  # an agent bearer is not Core's transport: 401 is final
        with pytest.raises(NativeReadRefusal):
            await reader.bridge('transport', json.dumps(dict(
                agent_id=CALLER_AGENT, credential_id=str(UUID(int=103)), association_revision=1, space_id='space-00',
                memory_id='space-00', level='write', ingest=True)).encode())


@pytest.mark.asyncio
async def test_a_ledger_reader_never_accepts_a_store_answer(core):
    """A reader that is not in store mode keeps its Root checks: a store-shaped answer cannot bypass them."""
    from mcp_memory.auth.native_reader import NativeCoreReader, NativeReadRefusal
    from mcp_memory.auth.s3_token_validator import S3TokenValidator

    root = Root('{"version":3}')
    settings = SimpleNamespace(hivemind_auth_core_url='http://core.test',
                               hivemind_auth_deployment_id=DEPLOYMENT, hivemind_auth_transport_token='transport')
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=core.app), base_url='http://core.test')
    reader = NativeCoreReader(settings, validator=S3TokenValidator(read_tokens_json=root), client=client)
    try:
        reader.started = True  # a started ledger reader; its startup is covered by the existing ledger suites
        assert not reader.store
        with pytest.raises(NativeReadRefusal, match='^auth17_read_refused$'):
            await reader.check(core.caller)
        assert root.reads == 0  # #1731: refused without the former Root read
    finally:
        await reader.close()


async def test_embedding_status_session_bridge_rechecks_core_and_denies_refusal(monkeypatch):
    from unittest.mock import AsyncMock
    from mcp_memory.auth import native_reader
    from mcp_memory.auth.context import bind_mcp_auth, check_memory_access

    auth = {'type': 'auth17-session-bridge', 'caller': {}, 'memory_ids': ['allowed'], 'permissions': ['read']}
    reader = SimpleNamespace(session_bridge=AsyncMock(return_value=auth))
    monkeypatch.setattr(native_reader, 'get_native_reader', lambda: reader)
    scope = {'auth': auth, 'auth17_bearer': 'bearer', 'auth17_session': b'session'}
    rpc = SimpleNamespace(method='tools/call', params={'name': 'memory_embedding_status'},
                          request=SimpleNamespace(scope=scope))
    async def dispatch(_):
        assert check_memory_access('allowed') is None
        assert check_memory_access('denied')['status'] == 'error'
        return 'dispatched'
    assert await bind_mcp_auth(rpc, dispatch) == 'dispatched'
    reader.session_bridge.assert_awaited_once_with('bearer', b'session')
    reader.session_bridge.side_effect = native_reader.NativeReadRefusal()
    assert (await bind_mcp_auth(rpc, dispatch))['isError'] is True
