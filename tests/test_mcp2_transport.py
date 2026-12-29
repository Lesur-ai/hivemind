"""SDK 2 wire contract through the production factories and auth middleware.

No external provider/storage traffic: Core identity uses the existing isolated
native store fixture. Process infrastructure remains covered by lifespan owners.
These tests isolate the actual MCP HTTP app/auth boundary.
"""
import asyncio
from contextlib import asynccontextmanager
import json
import socket
from types import SimpleNamespace
from uuid import uuid4

import uvicorn

import pytest
from starlette.testclient import TestClient

from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
from tests.store_memory_fixtures import STAMP, store_runtime  # noqa: F401

KEY = "mcp2-wire-fixture-bootstrap-key-32chars"
HEADERS = {"Authorization": f"Bearer {KEY}",
           "Content-Type": "application/json",
           "Accept": "application/json, text/event-stream"}


def _native_core_runtime(monkeypatch, native):
    """Reuse the native store fixture; lifecycle preparation does not authenticate."""
    from hivemind_authority.protocol import Audit
    from live_mem.core import auth_runtime
    from live_mem.core.auth_browser import hashed
    from live_mem.core.auth_runtime import AuthRuntime
    from tests.test_asgi_lifespan_integration import _prepare_core_session_preflight

    preflight = _prepare_core_session_preflight(monkeypatch)
    runtime, identity, deployment = native
    # The internal startup credential stays with the lifecycle-only preflight;
    # the HTTP caller below is authenticated by the real native token methods.
    runtime.authenticate = preflight.authenticate

    def register(tx):
        q = tx.scoped(runtime.test_tenant)
        credential = dict(q.get('credentials', (identity.credential_id,)))
        q.put('credentials', credential | {'secret_hash': hashed(KEY)})
        agent = dict(q.get('agents', (identity.agent_id,)))
        q.put('agents', agent | {'kind': 'owned', 'owner_user_id': runtime.test_user,
                                'revision': agent['revision'] + 1})

    runtime.authority.transact(None, runtime.authority.store_version,
        Audit(str(uuid4()), STAMP, 'system', deployment, 'system', deployment,
              'fixture', 'deployment', deployment, 'success'), register)
    runtime._store_only = True
    runtime.native = SimpleNamespace(oauth=None, human=None)
    for name in ('token_info', 'managed_actions', 'managed_spaces', 'managed_operator',
                 'managed_capability_flags'):
        setattr(runtime, name, getattr(AuthRuntime, name).__get__(runtime))
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    return runtime


def _second_agent(runtime, deployment, bearer, *, grants=(), spaces=()):
    """Another synthetic agent of the same tenant: only the given levels, never the first agent's rights."""
    from hivemind_authority.protocol import Audit
    from live_mem.core.auth_browser import hashed

    agent = str(uuid4())

    def add(tx):
        q = tx.scoped(runtime.test_tenant)
        for space in spaces:
            q.put('spaces', dict(space_id=space, tenant_id=runtime.test_tenant, owner_user_id=None, kind='common',
                created_at=STAMP, status_changed_at=STAMP, retired_at=None, status='active'))
        q.put('agents', dict(agent_id=agent, tenant_id=runtime.test_tenant,
            name='reader', kind='system', status='active', owner_user_id=None, revision=1))
        q.put('credentials', dict(credential_id=str(uuid4()), tenant_id=runtime.test_tenant,
            kind='agent', principal_kind='agent', principal_id=agent,
            secret_hash=hashed(bearer), not_after=None, revoked_at=None))
        for space, level in grants:
            q.put('grants', dict(grant_id=str(uuid4()), tenant_id=runtime.test_tenant,
                subject_kind='agent', subject_id=agent, scope_kind='space', scope_id=space,
                level=level, created_by=None, revoked_at=None))

    runtime.authority.transact(None, runtime.authority.store_version,
        Audit(str(uuid4()), STAMP, 'system', deployment, 'system', deployment,
              'fixture', 'deployment', deployment, 'success'), add)
    return agent


def _production_core(monkeypatch):
    """Core's own factory and registrations behind the real auth middleware."""
    from live_mem import server
    from live_mem.auth.middleware import AuthMiddleware

    monkeypatch.setattr(server.settings, "hivemind_mesh_enabled", "false")
    monkeypatch.setattr(server.settings, "admin_bootstrap_key", KEY)
    app = server.create_app()
    while hasattr(app, "app"):
        app = app.app
    return AuthMiddleware(app)


@pytest.fixture(params=["core", "graph"])
def wire_app(request, monkeypatch, store_runtime):
    if request.param == "core":
        from live_mem import server
        from live_mem.auth.context import bind_mcp_request_identity
        from live_mem.auth.middleware import AuthMiddleware
        from live_mem.tools import register_all_tools
        from live_mem.tools.exposure import HivemindMCPServer
        _native_core_runtime(monkeypatch, store_runtime)
        mcp = HivemindMCPServer("core-wire", version="1.6.1",
                               lifespan=server._lifespan,
                               middleware=[bind_mcp_request_identity])
        register_all_tools(mcp)
        monkeypatch.setattr(server, "mcp", mcp)
        monkeypatch.setattr(server.settings, "hivemind_mesh_enabled", "false")
        monkeypatch.setattr(server.settings, "admin_bootstrap_key", KEY)
        factory = server.create_app()
        limit = server.settings.mcp_request_max_bytes
    else:
        return graph_wire_app.__wrapped__(request, monkeypatch)
    # Preserve the factory's SDK configuration, isolate infrastructure hooks,
    # and put the real component auth middleware around its HTTP transport.
    inner = factory
    while hasattr(inner, "app"):
        inner = inner.app
    return AuthMiddleware(inner), limit, request.param


@pytest.fixture(params=["graph"])
def graph_wire_app(request, monkeypatch):
    """Graph's production factory, independent of Core's native-store fixture."""
    from mcp.server.mcpserver import MCPServer
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory import server
    from mcp_memory.auth.context import bind_mcp_auth
    from mcp_memory.auth.middleware import AuthMiddleware
    mcp = MCPServer("graph-wire", tools=server.mcp._tool_manager.list_tools(),
                    middleware=[bind_mcp_auth])
    if request.param == 'graph-sse':
        streamable_http_app = mcp.streamable_http_app
        monkeypatch.setattr(mcp, 'streamable_http_app', lambda **kwargs:
                            streamable_http_app(**(kwargs | {'json_response': False})))
    monkeypatch.setattr(server, "mcp", mcp)
    monkeypatch.setattr(server.settings, "admin_bootstrap_key", KEY)
    # #2776: this wire fixture authenticates with the 1.6 bootstrap key, a declared mode.
    from tests.fakes.inference_fakes import declare_graph_legacy_auth
    declare_graph_legacy_auth(monkeypatch)
    factory = server._create_app()
    limit = server.settings.mcp_request_max_bytes
    # Preserve the factory's SDK configuration, isolate infrastructure hooks,
    # and put the real component auth middleware around its HTTP transport.
    inner = factory
    while hasattr(inner, "app"):
        inner = inner.app
    return AuthMiddleware(inner), limit, request.param


def _rpc(client, method, params, *, size=None, headers=None):
    body = json.dumps({"jsonrpc": "2.0", "id": 1,
                       "method": method, "params": params}).encode()
    if size is not None:
        assert size >= len(body)
        body += b" " * (size - len(body))
    headers = dict(headers or HEADERS)
    if headers.get("MCP-Protocol-Version") == "2026-07-28":
        headers["MCP-Method"] = method
        if "name" in params:
            headers["MCP-Name"] = params["name"]
    return client.post("/mcp", headers=headers, content=body)


def _initialize(client, *, size=None, headers=None):
    return _rpc(client, "initialize", {
        "protocolVersion": "2025-11-25", "capabilities": {},
        "clientInfo": {"name": "wire-fixture", "version": "1"},
    }, size=size, headers=headers)


@pytest.mark.parametrize('store_runtime', [pytest.param('sqlite', id=pytest.HIDDEN_PARAM)], indirect=True)
def test_factory_accepts_above_four_mib_and_exact_wire_limit(wire_app):
    app, limit, _ = wire_app
    assert limit == 75 * 1024 * 1024
    with TestClient(app, base_url="http://localhost:8002") as client:
        assert _initialize(client, size=5 * 1024 * 1024).status_code == 200
        assert _initialize(client, size=limit).status_code == 200
        assert _initialize(client, size=limit + 1).status_code == 413


@pytest.mark.parametrize('store_runtime', [pytest.param('sqlite', id=pytest.HIDDEN_PARAM)], indirect=True)
def test_modern_stateless_request_preserves_real_auth_context(wire_app, store_runtime):
    app, _, kind = wire_app
    params = {
        "name": "system_whoami", "arguments": {},
        "_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        },
    }
    with TestClient(app, base_url="http://localhost:8002") as client:
        response = _rpc(client, "tools/call", params, headers={**HEADERS,
            "MCP-Protocol-Version": "2026-07-28"})
        assert response.status_code == 200, response.text
        assert "mcp-session-id" not in response.headers
        # Both production handlers expose the authenticated caller, not an
        # inherited session identity or missing-context fallback.
        if response.headers["content-type"].startswith("text/event-stream"):
            messages = [json.loads(line[6:]) for line in response.text.splitlines()
                        if line.startswith("data: ")]
            message = next(m for m in messages if m.get("id") == 1)
        else:
            message = response.json()
        result = json.loads(message["result"]["content"][0]["text"])
        assert result["status"] == "ok"
        if kind == 'core':
            assert result['auth_type'] == 'auth17'
            assert result['client_name'] == store_runtime[1].agent_id
            assert result['permissions'] == []
            assert result['allowed_spaces'] == ['team']
        else:
            assert result["auth_type"] == "bootstrap"
            assert {"read", "write", "admin"} <= set(result["permissions"])
        denied = _rpc(client, "tools/call", params, headers={
            "Content-Type": "application/json",
            "MCP-Protocol-Version": "2026-07-28",
            "Accept": "application/json, text/event-stream",
        })
        assert denied.status_code == 401


@asynccontextmanager
async def _running_http(app, *, lifespan="on", traffic=None):
    from sse_starlette.sse import AppStatus

    if traffic is not None:
        downstream = app

        async def app(scope, receive, send):
            if scope['type'] != 'http':
                return await downstream(scope, receive, send)
            row = {'method': scope['method'], 'port': scope['client'][1],
                   'headers': dict(scope['headers']), 'body': bytearray()}
            traffic.append(row)

            async def observed_receive():
                message = await receive()
                if message['type'] == 'http.request':
                    row['body'].extend(message.get('body', b''))
                return message

            async def observed_send(message):
                if message['type'] == 'http.response.start':
                    row['status'] = message['status']
                    row['response_headers'] = dict(message['headers'])
                await send(message)

            return await downstream(scope, observed_receive, observed_send)

    # sse-starlette 3.3.4 observes Uvicorn shutdown via process-global state.
    # Closing this test server must not drain the next test's fresh server.
    previous_sse_exit = AppStatus.should_exit
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        sock.listen()
        server = uvicorn.Server(uvicorn.Config(
            app, log_config=None, lifespan=lifespan, access_log=False,
        ))
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    if task.done():
                        await task
                        raise AssertionError("HTTP server exited before startup")
                    await asyncio.sleep(0.01)
            yield f"http://127.0.0.1:{sock.getsockname()[1]}"
        finally:
            server.should_exit = True
            try:
                await asyncio.wait_for(task, timeout=5)
            finally:
                AppStatus.should_exit = previous_sse_exit


@pytest.mark.parametrize('store_runtime', [pytest.param('sqlite', id=pytest.HIDDEN_PARAM)], indirect=True)
async def test_owned_cli_and_bridge_clients_over_real_http(wire_app, store_runtime):
    """Exercise both shipped Python adapters against each production transport."""
    from scripts.cli.client import MCPClient
    from live_mem.core.graph_bridge import GraphMemoryClient

    app, _, kind = wire_app
    async with _running_http(app) as url:
        cli = MCPClient(url, KEY, timeout=5)
        bridge = GraphMemoryClient(url, KEY, timeout=5)
        results = [await cli.call_tool("system_whoami", {}),
                   await bridge.call_tool("system_whoami", {})]
        delivered = []
        batch = await bridge.call_tools_batch([
            ("system_whoami", {}), ("system_whoami", {}),
        ], on_result=lambda index, reply: delivered.append((index, reply)))
        results += batch
        assert delivered == list(enumerate(batch))  # OP3: each reply is delivered as it completes
        assert len(results) == 4
        for result in results:
            assert result["status"] == "ok", (kind, result)
            if kind == 'core':
                assert result['auth_type'] == 'auth17'
                assert result['client_name'] == store_runtime[1].agent_id
                assert result['permissions'] == []
                assert result['allowed_spaces'] == ['team']
            else:
                assert result["auth_type"] == "bootstrap"
                assert {"read", "write", "admin"} <= set(result["permissions"])


def _response_message(response):
    assert response.status_code == 200, response.text[:1000]
    if response.headers["content-type"].startswith("text/event-stream"):
        return next(json.loads(line[6:]) for line in response.text.splitlines()
                    if line.startswith("data: ") and json.loads(line[6:]).get("id") == 1)
    return response.json()


@pytest.mark.parametrize('store_runtime', [pytest.param('sqlite', id=pytest.HIDDEN_PARAM)], indirect=True)
def test_production_core_discovery_binds_current_identity(monkeypatch, store_runtime):
    """Do not replace server.mcp: pin its actual registration and middleware.

    Each agent's own session projects that agent's current rights, and modern
    stateless discovery must use the same production wiring.
    """
    from live_mem.tools.exposure import DISCOVERY_NAMES_BY_PERMISSION, registered_exposure_names

    runtime = _native_core_runtime(monkeypatch, store_runtime)
    reader_agent = _second_agent(runtime, store_runtime[2], 'reader-fixture', grants=[('team', 'read')])
    app = _production_core(monkeypatch)
    # Same exact native set as the real startup transport owner, with MID ready.
    # #2500: receipted SHORT tools are not offered on the 1.7 line.
    # #3621: long_push is admitted once the native route is ready, so it is listed.
    common = set(DISCOVERY_NAMES_BY_PERMISSION['read']) | {'short_note', 'long_push', 'mid_consolidate'}
    receipted = {'short_note_once', 'short_note_receipt'}
    owned_tools = {'space_personal', 'publication_draft', 'publication_revise',
        'publication_submit', 'publication_cancel', 'publication_apply', 'publication_get',
        'publication_list', 'publication_review', 'publication_policy_get', 'publication_policy_set'}
    order = registered_exposure_names()
    with TestClient(app, base_url="http://localhost:8002") as client:
        sessions = {}
        for token in (KEY, 'reader-fixture'):
            bearer = {**HEADERS, "Authorization": f"Bearer {token}"}
            initialized = _initialize(client, headers=bearer)
            assert initialized.status_code == 200
            sessions[token] = {**bearer,
                "MCP-Session-Id": initialized.headers["mcp-session-id"],
                "MCP-Protocol-Version": "2025-11-25"}
            ready = client.post("/mcp", headers=sessions[token],
                                json={"jsonrpc": "2.0", "method": "notifications/initialized"})
            assert ready.status_code == 202
        for modern in (False, True):
            for owned, token, agent in ((True, KEY, store_runtime[1].agent_id),
                                        (False, 'reader-fixture', reader_agent)):
                headers = {**(HEADERS if modern else sessions[token]),
                           "Authorization": f"Bearer {token}"}
                params = {}
                if modern:
                    headers["MCP-Protocol-Version"] = "2026-07-28"
                    params["_meta"] = {
                        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                        "io.modelcontextprotocol/clientCapabilities": {},
                    }
                message = _response_message(_rpc(client, "tools/list", params, headers=headers))
                expected = common | (owned_tools if owned else set())
                assert [tool['name'] for tool in message['result']['tools']] == sorted(expected, key=order.index)
                assert not (receipted | {'graph_push'}) & {tool['name'] for tool in message['result']['tools']}
                whoami = _response_message(_rpc(client, 'tools/call',
                    {'name': 'system_whoami', 'arguments': {}, **params}, headers=headers))
                caller = json.loads(whoami['result']['content'][0]['text'])
                assert caller['auth_type'] == 'auth17' and caller['client_name'] == agent
                assert caller['allowed_spaces'] == ['team'] and caller['permissions'] == []
                about = _response_message(_rpc(client, 'tools/call',
                    {'name': 'system_about', 'arguments': {}, **params}, headers=headers))
                about = json.loads(about['result']['content'][0]['text'])
                assert about['capabilities']['short_write_receipts'] == {'version': 1, 'available': False}
                assert {tool['name'] for tool in about['tools']} == expected


OTHER = 'other-agent-fixture'


def _session_headers(bearer, session=None, **extra):
    headers = {**HEADERS, 'Authorization': f'Bearer {bearer}', **extra}
    return headers if session is None else {
        **headers, 'MCP-Session-Id': session, 'MCP-Protocol-Version': '2025-11-25'}


async def _open_session(client, bearer):
    opened = await client.post('/mcp', headers=_session_headers(bearer), json={
        'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {
            'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'owner', 'version': '1'}}})
    assert opened.status_code == 200, opened.text
    session = opened.headers['mcp-session-id']
    ready = await client.post('/mcp', headers=_session_headers(bearer, session),
                              json={'jsonrpc': '2.0', 'method': 'notifications/initialized'})
    assert ready.status_code == 202
    return session


async def _call(client, bearer, session, request_id, name, arguments=None):
    return await client.post('/mcp', headers=_session_headers(bearer, session), json={
        'jsonrpc': '2.0', 'id': request_id, 'method': 'tools/call',
        'params': {'name': name, 'arguments': arguments or {}}})


def _answer(response, request_id):
    assert response.status_code == 200, response.text
    message, = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith('data: ')]
    assert message['id'] == request_id
    return json.loads(message['result']['content'][0]['text'])


def _seen(response):
    """Everything a client can compare between two refusals."""
    return response.status_code, response.content, {k: v for k, v in response.headers.items() if k != 'date'}


# Search before adding (rg "mcp-session-id|same_session|_session_owners" tests): the same-session cases follow one
# credential (P10) or asserted that a second agent is served; none refuses another principal's session.
@pytest.mark.parametrize('store_runtime', [pytest.param('sqlite', id=pytest.HIDDEN_PARAM)], indirect=True)
async def test_session_is_unknown_to_another_agent_on_every_method(monkeypatch, store_runtime):
    import httpx

    runtime = _native_core_runtime(monkeypatch, store_runtime)
    _second_agent(runtime, store_runtime[2], OTHER)
    app = _production_core(monkeypatch)
    async with _running_http(app) as url, httpx.AsyncClient(base_url=url, timeout=5) as client:
        session = await _open_session(client, KEY)

        async def attempt(target):
            headers = _session_headers(OTHER, target)
            initialize = {'jsonrpc': '2.0', 'id': 2, 'method': 'initialize', 'params': {
                'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 'other', 'version': '1'}}}
            requests = {
                'call': client.post('/mcp', headers=headers, json={'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                    'params': {'name': 'system_whoami', 'arguments': {}}}),
                'initialize': client.post('/mcp', headers=headers, json=initialize),
                'cancel': client.post('/mcp', headers=headers, json={'jsonrpc': '2.0',
                    'method': 'notifications/cancelled', 'params': {'requestId': 2}}),
                'response': client.post('/mcp', headers=headers, json={'jsonrpc': '2.0', 'id': 1, 'result': {}}),
                'invalid body': client.post('/mcp', headers=headers, content=b'{'),
                'stream': client.get('/mcp', headers=headers),
                'resume': client.get('/mcp', headers={**headers, 'Last-Event-ID': '1'}),
                'delete': client.delete('/mcp', headers=headers),
            }
            return {name: _seen(await request) for name, request in requests.items()}

        foreign, unknown = await attempt(session), await attempt(uuid4().hex)
        assert {seen[0] for seen in unknown.values()} == {404}
        assert foreign == unknown  # nothing tells an existing session from one that never existed
        # The owner's session survived all of it.
        whoami = _answer(await _call(client, KEY, session, 3, 'system_whoami'), 3)
        assert whoami['client_name'] == store_runtime[1].agent_id
        async with client.stream('GET', '/mcp', headers=_session_headers(KEY, session)) as stream:
            assert stream.status_code == 200
        assert (await client.delete('/mcp', headers=_session_headers(KEY, session))).status_code == 200
        assert (await _call(client, KEY, session, 4, 'system_whoami')).status_code == 404


# Additional oracle: the transport files pending replies by request id alone, so a second principal reusing an id
# in flight received the first one's reply (or answered it) whatever its own rights.
@pytest.mark.parametrize('store_runtime', [pytest.param('sqlite', id=pytest.HIDDEN_PARAM)], indirect=True)
@pytest.mark.parametrize('first', ['owner', 'other'])
async def test_reused_request_id_never_crosses_agents(monkeypatch, store_runtime, first):
    import httpx
    from live_mem.core import live

    runtime = _native_core_runtime(monkeypatch, store_runtime)
    _second_agent(runtime, store_runtime[2], OTHER, spaces=['other-room'], grants=[('other-room', 'read')])
    app = _production_core(monkeypatch)
    entered = {space: asyncio.Event() for space in ('team', 'other-room')}
    release = {space: asyncio.Event() for space in entered}

    class Notes:
        async def read_notes(self, *, space_id, **_filters):
            entered[space_id].set()
            await release[space_id].wait()
            return {'status': 'ok', 'notes': [{'content': f'only for {space_id}'}], 'total': 1}

    monkeypatch.setattr(live, 'get_live_service', Notes)
    async with _running_http(app) as url, httpx.AsyncClient(base_url=url, timeout=3) as client:
        session = await _open_session(client, KEY)
        spaces = {'owner': (KEY, 'team'), 'other': (OTHER, 'other-room')}
        second = 'other' if first == 'owner' else 'owner'
        calls = {}
        for who in (first, second):
            bearer, space = spaces[who]
            calls[who] = asyncio.create_task(_call(client, bearer, session, 7, 'short_read', {'space_id': space}))
            reached = asyncio.create_task(entered[space].wait())
            await asyncio.wait({calls[who], reached}, timeout=2, return_when=asyncio.FIRST_COMPLETED)
            reached.cancel()
        # The first caller's reply is produced while the second one's request holds the same id.
        release[spaces[first][1]].set()
        await asyncio.wait({calls['other']}, timeout=1)
        release[spaces[second][1]].set()
        owner, other = await asyncio.gather(calls['owner'], calls['other'], return_exceptions=True)
    assert not isinstance(other, Exception) and (other.status_code, 'only for' in other.text) == (404, False), other
    assert not isinstance(owner, Exception), owner
    assert _answer(owner, 7)['notes'] == [{'content': 'only for team'}]


@pytest.mark.parametrize('store_runtime', [pytest.param('sqlite', id=pytest.HIDDEN_PARAM)], indirect=True)
async def test_session_survives_the_rotation_of_its_agents_credential(monkeypatch, store_runtime):
    """The principal is the agent: the product's own rotation revokes the old secret, not the session."""
    import httpx
    from hivemind_authority.protocol import Audit
    from live_mem.core.auth_browser import hashed
    from live_mem.core.auth_native import store_rotate_credential

    runtime = _native_core_runtime(monkeypatch, store_runtime)
    _, identity, deployment = store_runtime

    def sign_in(tx):
        q = tx.scoped(runtime.test_tenant)
        row = dict(q.get('browser_sessions', (runtime.test_session,)))
        q.put('browser_sessions', row | {'cookie_hash': hashed('cookie'), 'csrf_hash': hashed('csrf')})

    runtime.authority.transact(None, runtime.authority.store_version,
        Audit(str(uuid4()), STAMP, 'system', deployment, 'system', deployment,
              'fixture', 'deployment', deployment, 'success'), sign_in)
    app = _production_core(monkeypatch)
    async with _running_http(app) as url, httpx.AsyncClient(base_url=url, timeout=5) as client:
        session = await _open_session(client, KEY)
        rotated = store_rotate_credential(runtime.authority, 'cookie', 'csrf', STAMP, str(uuid4()),
                                          identity.credential_id, str(uuid4()))
        assert rotated['agent_id'] == identity.agent_id and rotated['credential_id'] != identity.credential_id
        assert (await _call(client, KEY, session, 2, 'system_whoami')).status_code == 401
        whoami = _answer(await _call(client, rotated['secret'], session, 3, 'system_whoami'), 3)
        assert whoami['client_name'] == identity.agent_id


@pytest.mark.parametrize('info', [
    {'type': 'auth17', 'tenant_id': 'tenant', 'agent_id': None}, {'type': 'auth17', 'agent_id': 'agent'},
    {'type': 'token', 'client_name': 'same-name'}, {'client_name': 'untyped'}])
async def test_caller_without_a_session_principal_never_reaches_mcp(monkeypatch, info):
    """An unidentified caller would share the sessions the SDK leaves unbound."""
    import httpx
    from live_mem.auth.middleware import AuthMiddleware

    reached = []

    async def inner(scope, receive, send):
        reached.append(scope['path'])

    app = AuthMiddleware(inner)

    async def validate(_token):
        return {'permissions': [], 'allowed_resources': [], **info}

    monkeypatch.setattr(app, '_validate_token', validate)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://localhost') as client:
        for method in ('POST', 'GET', 'DELETE'):
            assert (await client.request(method, '/mcp', headers=HEADERS)).status_code == 401
    assert reached == []


def test_session_principals_are_distinct_and_carry_no_bearer():
    from mcp.server.auth.middleware.bearer_auth import authorization_context
    from live_mem.auth.context import mcp_session_user

    agent = {'type': 'auth17', 'tenant_id': 't1', 'agent_id': 'a1', 'credential_id': 'c1', 'token_hash': 'h1'}
    others = [agent | {'agent_id': 'a2'}, agent | {'tenant_id': 't2'}, {'type': 'bootstrap', 'token_hash': None},
              {'type': 'token', 'client_name': 'same', 'token_hash': 'h1'},
              {'type': 'token', 'client_name': 'same', 'token_hash': 'h2'}]
    principal = authorization_context(mcp_session_user(agent))
    assert authorization_context(mcp_session_user(agent | {'credential_id': 'c2', 'token_hash': 'h2'})) == principal
    contexts = [principal, *(authorization_context(mcp_session_user(other)) for other in others)]
    assert all(left != right for i, left in enumerate(contexts) for right in contexts[i + 1:])
    assert mcp_session_user(agent).access_token.token == ''


def test_production_graph_installs_request_identity_boundary(monkeypatch):
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory import server
    from mcp_memory.auth.context import bind_mcp_auth

    assert bind_mcp_auth in server.mcp.middleware


@pytest.mark.parametrize("adapter", ["cli", "bridge", "bridge-batch"])
async def test_owned_clients_receive_exports_above_request_envelope(adapter):
    """SDK 1 allowed large SSE replies: the request cap must not cap backups."""
    from mcp.server.mcpserver import MCPServer
    from scripts.cli.client import MCPClient
    from live_mem.core.graph_bridge import GraphMemoryClient

    mcp = MCPServer("large-export-fixture")
    payload_size = 76 * 1024 * 1024

    @mcp.tool()
    def backup_download() -> dict:
        return {"status": "ok", "archive_base64": "A" * payload_size}

    async with _running_http(mcp.streamable_http_app()) as url:
        if adapter == "cli":
            result = await MCPClient(url, timeout=30).call_tool("backup_download", {})
        else:
            bridge = GraphMemoryClient(url, "", timeout=30)
            if adapter == "bridge-batch":
                result, = await bridge.call_tools_batch([("backup_download", {})])
            else:
                result = await bridge.call_tool("backup_download", {})
        assert result["status"] == "ok"
        assert len(result["archive_base64"]) == payload_size


@pytest.mark.parametrize("batch", [False, True])
async def test_bridge_refuses_invalid_operator_ca_file(monkeypatch, tmp_path, batch):
    """CA environment remains effective even while proxy routing is disabled."""
    from live_mem.core.graph_bridge import GraphMemoryClient

    ca = tmp_path / "invalid-ca.pem"
    ca.write_text("this is not a certificate")
    monkeypatch.setenv("SSL_CERT_FILE", str(ca))
    bridge = GraphMemoryClient("https://127.0.0.1:1", "", timeout=1)
    if batch:
        result, = await bridge.call_tools_batch([("system_whoami", {})])
        assert result["status"] == "error"
        assert "certificate" in result["message"].lower()
    else:
        with pytest.raises(ConnectionError, match="(?i)certificate"):
            await bridge.call_tool("system_whoami", {})


@pytest.mark.parametrize("fresh", [None, {
    "type": "token", "client_name": "reader", "permissions": ["read"],
    "memory_ids": ["allowed"],
}])
async def test_graph_request_middleware_overrides_stale_admin_identity(fresh):
    from types import SimpleNamespace
    from mcp_memory.auth.context import (
        bind_mcp_auth, check_admin_permission, check_memory_access, current_auth,
    )
    old = {"type": "bootstrap", "permissions": ["admin", "read", "write"]}
    token = current_auth.set(old)
    context = SimpleNamespace(request=SimpleNamespace(scope={"auth": fresh}))

    async def call_next(_context):
        assert current_auth.get() == fresh
        assert check_admin_permission()["status"] == "error"
        assert check_memory_access("denied")["status"] == "error"
        raise RuntimeError("handler failure")

    try:
        with pytest.raises(RuntimeError, match="handler failure"):
            await bind_mcp_auth(context, call_next)
        assert current_auth.get() is old
    finally:
        current_auth.reset(token)
