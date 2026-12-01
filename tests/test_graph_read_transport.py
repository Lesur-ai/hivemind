"""#1910: bounded MCP sessions and witnessed HTTP/1.1 reuse, with real auth."""
import asyncio
import json

import pytest

from tests.test_mcp2_transport import KEY, _running_http, graph_wire_app as wire_app  # noqa: F401
from tests.test_mid_archive_bridge import archive_case, read_archive_pin  # noqa: F401
from tests.test_graph_store_authority import core, serving, session_header, write  # noqa: F401


@pytest.mark.parametrize('wire_app', ['graph'], indirect=True)
async def test_graph_pool_reuses_tcp_after_terminal_replies(wire_app):
    """A real pool/client count alone cannot prove TCP reuse (#1910)."""
    from live_mem.core.graph_bridge import GraphBridgeService, GraphMemoryClient

    app, _, _ = wire_app
    traffic = []
    bridge = GraphBridgeService()
    try:
        async with _running_http(app, traffic=traffic) as url:
            client = GraphMemoryClient(url, KEY, timeout=5,
                                       http_client_provider=bridge._pooled_http_client)
            replies = await client.call_tools_batch([('system_whoami', {})] * 4)
            assert all(reply['status'] == 'ok' for reply in replies)
            ports = {row['port'] for row in traffic}
            print(f'1910 pooled batch: requests={len(traffic)} TCP connections={len(ports)}')
            # The idle GET stream may occupy a second HTTP/1.1 connection;
            # initialize/notification scheduling may briefly need a third.
            assert len(ports) <= 3, traffic
    finally:
        await bridge.close_http_client()


@pytest.mark.parametrize('wire_app', ['graph', 'graph-sse'], indirect=True)
@pytest.mark.parametrize('archive_state', ['ok', 'no-pin', 'absent', 'unavailable', 'refused', 'incarnation', 'ontology'])
async def test_plain_status_has_one_session_and_bounded_requests(wire_app, archive_case, monkeypatch, archive_state):
    """Actual status, SDK, Graph tools/auth and TCP; only storage engines are doubled."""
    from datetime import datetime
    from types import SimpleNamespace
    from live_mem.core.graph_bridge import GraphBridgeService
    from mcp_memory import server

    c = archive_case
    app, _, transport = wire_app
    calls, traffic = [], []

    async def stats(memory_id):
        calls.append(('memory_stats', memory_id))
        return SimpleNamespace(document_count=2, entity_count=7, relation_count=4,
                               entity_types={}, top_entities=[])

    async def documents(**kwargs):
        calls.append(('document_list', kwargs['memory_id']))
        return dict(documents=[], total_count=0, limit=None, offset=0)

    async def memories():
        calls.append(('memory_list', None))
        if archive_state in {'unavailable', 'refused'}:
            raise OSError('archive unavailable') if archive_state == 'unavailable' else PermissionError('refused')
        return [SimpleNamespace(id=row['id'], name=row['id'], description='',
                ontology_setup_mode=row.get('ontology_setup_mode'),
                ontology=row['ontology'], created_at=datetime.fromisoformat(row['created_at']))
                for row in c.remote.values()]

    async def embedding(memory_id, **kwargs):
        calls.append(('embedding', memory_id))
        return {'state': 'missing'}

    monkeypatch.setattr(server, 'get_graph', lambda: SimpleNamespace(
        get_memory_stats=stats, list_documents_catalog=documents, list_memories=memories))
    monkeypatch.setattr(server, 'get_vector_store', lambda: SimpleNamespace(get_collection_info=embedding))
    bridge = GraphBridgeService(url_validator=lambda *a, **kw: None)
    try:
        async with _running_http(app, traffic=traffic) as url:
            meta = await c.storage.get_json('space-a/_meta.json')
            meta['graph_memory'].update(url=url, token=KEY)
            await c.storage.put_json('space-a/_meta.json', meta)
            archive_id = None
            if archive_state != 'no-pin':
                await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
                archive_id = (await read_archive_pin(c))['memory_id']
                if archive_state == 'absent':
                    c.remote.pop(archive_id)
                elif archive_state == 'incarnation':
                    c.remote[archive_id]['created_at'] = '2026-10-01T00:00:00'
                elif archive_state == 'ontology':
                    c.remote[archive_id]['ontology'] = 'unrecognized-catalogue'
            before = c.storage.snapshot()
            result = await bridge.status('space-a')
            assert result['reachable'] and result['graph_stats']['entity_count'] == 7
            expected = [('memory_stats', 'documentary'), ('embedding', 'documentary'), ('document_list', 'documentary')]
            if archive_state != 'no-pin':
                expected.append(('memory_list', None))
            if archive_state == 'ok':
                expected.append(('embedding', archive_id))
                assert result['mid_archive_index']['status'] == 'ok', result
            else:
                reason = {'no-pin': 'archive_not_configured', 'absent': 'archive_destination_changed',
                          'incarnation': 'archive_destination_changed',
                          'ontology': 'archive_destination_changed'}.get(archive_state, 'archive_unavailable')
                assert result['mid_archive_index']['reason'] == reason, result
            assert calls == expected
            assert c.storage.snapshot() == before
            posts = [json.loads(row['body']) for row in traffic if row['body']]
            sessions = sum(row['method'] == 'initialize' for row in posts)
            print(f'1910 plain status: sessions={sessions} requests={len(traffic)} '
                  f'TCP connections={len({row["port"] for row in traffic})}')
            assert sessions == 1
            assert len(traffic) <= 9
            if transport == 'graph':
                assert len({row['port'] for row in traffic}) <= 3
            assert sum(row['method'] == 'DELETE' for row in traffic) == 1
    finally:
        await bridge.close_http_client()


@pytest.fixture
async def native_session_wire(wire_app, core, monkeypatch):
    from types import SimpleNamespace
    from live_mem.core.graph_bridge import GraphBridgeService
    from mcp_memory.auth import native_reader

    app, _, _ = wire_app
    # #2776: the wire fixture declares 1.6 authentication for its bootstrap
    # key; bound to Core it is native again (legacy plus a binding refuses).
    for name, value in dict(hivemind_auth_core_url='http://core.test',
                            hivemind_auth_deployment_id=core.runtime.authority.deployment_id,
                            hivemind_auth_transport_token='transport', graph_auth_mode='native').items():
        monkeypatch.setattr(app._settings, name, value)
    monkeypatch.setattr('mcp_memory.auth.local_mode_gate.read_transport_bundle', lambda: None)
    bridge, traffic = GraphBridgeService(), []
    async with serving(core) as reader:
        monkeypatch.setattr(native_reader, 'get_native_reader', lambda: reader)
        async with _running_http(app, traffic=traffic) as url:
            from live_mem.config import get_settings
            installed = get_settings().model_copy(update={'long_embedded_url': url})
            monkeypatch.setattr('live_mem.config.get_settings', lambda: installed)
            monkeypatch.setattr('live_mem.core.graph_bridge.get_settings', lambda: installed)
            monkeypatch.setattr('live_mem.core.graph_bridge.resolve_embedded_token', lambda *a, **kw: 'transport')
            try:
                yield SimpleNamespace(url=url, bridge=bridge, traffic=traffic, core=core)
            finally:
                await bridge.close_http_client()


@pytest.mark.parametrize('wire_app', ['graph'], indirect=True)
@pytest.mark.parametrize('revoke_before', [None, 'memory_list', 'memory_embedding_status'])
async def test_embedded_browser_status_continues_and_rechecks_each_archive_read(
        native_session_wire, archive_case, monkeypatch, revoke_before):
    """The Portal route, including real pin resolution and audited grant withdrawal."""
    from datetime import datetime
    from types import SimpleNamespace
    from uuid import UUID
    from tests.test_authority_reads import AT, TENANT
    from live_mem.auth.context import _graph_session_caller
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL
    from mcp_memory import server
    from mcp_memory.auth.context import current_auth

    wire, c = native_session_wire, archive_case
    space, primary = 'space-a', derive_memory_id('space-a')
    grant = str(UUID(int=8401))

    def seed(tx):
        scoped = tx.scoped(TENANT)
        scoped.put('spaces', dict(space_id=space, tenant_id=TENANT, owner_user_id=None,
            kind='common', created_at=AT, retired_at=None, status='active', status_changed_at=AT))
        scoped.put('grants', dict(grant_id=grant, tenant_id=TENANT, subject_kind='user',
            subject_id=wire.core.user, scope_kind='space', scope_id=space, level='read',
            created_by=wire.core.user, revoked_at=None))

    write(wire.core, seed)
    meta = await c.storage.get_json(f'{space}/_meta.json')
    meta['created_at'] = AT
    meta['graph_memory'].update(binding='embedded', url=wire.url, token=EMBEDDED_TOKEN_SENTINEL,
                                memory_id=primary)
    await c.storage.put_json(f'{space}/_meta.json', meta)
    c.remote[primary] = c.remote.pop('documentary') | {'id': primary}
    await c.engine.prepare_archive_ingest(space, preimage_id='capture-portal')
    marker = await read_archive_pin(c)
    archive = marker['memory_id']
    # Core uses the real pin resolver, not a mocked allowed-memory decision.
    monkeypatch.setattr(wire.core.runtime, '_pinned_archive', wire.bridge.pinned_archive)
    observed = []

    def revoke():
        write(wire.core, lambda tx: tx.scoped(TENANT).put('grants', dict(
            tx.scoped(TENANT).get('grants', (grant,))) | {'revoked_at': AT}))

    async def stats(memory_id):
        observed.append(('memory_stats', memory_id))
        return SimpleNamespace(document_count=2, entity_count=7, relation_count=4,
                               entity_types={}, top_entities=[])

    async def documents(**kwargs):
        observed.append(('document_list', kwargs['memory_id']))
        if revoke_before == 'memory_list':
            revoke()
        return dict(documents=[], total_count=0, limit=None, offset=0)

    async def memories():
        observed.append(('memory_list', None))
        assert set(current_auth.get()['memory_ids']) == {primary, archive}
        if revoke_before == 'memory_embedding_status':
            revoke()
        return [SimpleNamespace(id=row['id'], name=row['id'], description='',
                ontology_setup_mode=row.get('ontology_setup_mode'), ontology=row['ontology'],
                                created_at=datetime.fromisoformat(row['created_at'])) for row in c.remote.values()]

    async def embedding(memory_id, **kwargs):
        observed.append(('embedding', memory_id))
        return {'state': 'missing'}

    monkeypatch.setattr(server, 'get_graph', lambda: SimpleNamespace(
        get_memory_stats=stats, list_documents_catalog=documents, list_memories=memories))
    monkeypatch.setattr(server, 'get_vector_store', lambda: SimpleNamespace(get_collection_info=embedding))
    caller = json.loads(session_header(wire.core, space=space))
    token = _graph_session_caller.set(caller)
    before = c.storage.snapshot()
    try:
        result = await wire.bridge.status(space)
        assert result.get('reachable') and result['graph_stats']['entity_count'] == 7, result
        assert _graph_session_caller.get() == caller
    finally:
        _graph_session_caller.reset(token)
    assert c.storage.snapshot() == before
    assert observed[:3] == [('memory_stats', primary), ('embedding', primary), ('document_list', primary)]
    if revoke_before is None:
        assert result['mid_archive_index']['status'] == 'ok'
        assert observed[3:] == [('memory_list', None), ('embedding', archive)]
    else:
        assert result['mid_archive_index']['reason'] == 'archive_unavailable'
        assert ('embedding', archive) not in observed
        assert (('memory_list', None) in observed) == (revoke_before == 'memory_embedding_status')
    posts = [json.loads(row['body']) for row in wire.traffic if row['body']]
    assert sum(row['method'] == 'initialize' for row in posts) == 1
    assert len(wire.traffic) <= 9
    assert [row['status'] for row in wire.traffic if row['method'] == 'DELETE'] == [200]


@pytest.mark.parametrize('wire_app', ['graph'], indirect=True)
@pytest.mark.parametrize('continuation', [False, True])
@pytest.mark.parametrize('graph_preview', [False, True])
async def test_reused_session_refuses_next_tool_after_store_revocation(native_session_wire, monkeypatch, continuation, graph_preview):
    """Real Graph middleware/dispatch -> real Core session-read -> authority store."""
    from types import SimpleNamespace
    from uuid import UUID
    from tests.test_authority_reads import AT, TENANT
    from live_mem.auth.context import _graph_session_caller
    from live_mem.core.models import GraphMemoryConfig
    from mcp_memory import server

    wire = native_session_wire
    observed = []

    async def embedding(memory_id, **kwargs):
        observed.append(memory_id)
        return {'state': 'missing'}

    monkeypatch.setattr(server, 'get_vector_store', lambda: SimpleNamespace(get_collection_info=embedding))
    async def preview(memory_id):
        observed.append(memory_id)
        return {'nodes': [], 'edges': [], 'total_node_count': 0, 'total_edge_count': 0}
    if graph_preview:
        monkeypatch.setattr(server, 'get_graph', lambda: SimpleNamespace(get_graph_preview=preview))

    def revoke(*args):
        write(wire.core, lambda tx: tx.scoped(TENANT).put('grants', dict(
            tx.scoped(TENANT).get('grants', (str(UUID(int=2000)),))) | {'revoked_at': AT}))

    caller = json.loads(session_header(wire.core))
    context = _graph_session_caller.set(caller)
    try:
        client = wire.bridge._make_bound_client(GraphMemoryConfig(
            url=wire.url, token='transport', memory_id=caller['memory_id']))
        tool = (('memory_graph', {'memory_id': caller['memory_id'], 'format': 'preview'})
                if graph_preview else ('memory_embedding_status', {'memory_id': caller['memory_id']}))
        calls = [tool] if continuation else [tool, tool]

        async def delivered(index, reply):
            if index == 0:
                # The archive continuation resolves asynchronously inside the batch.
                await asyncio.sleep(0)
                revoke()
                if continuation:
                    calls.append(tool)

        replies = await client.call_tools_batch(calls, on_result=delivered)
        assert replies[0]['status'] == 'ok'
        if graph_preview:
            assert replies[0]['format'] == 'preview' and replies[0]['nodes'] == []
        assert replies[1]['status'] == 'error'

    finally:
        _graph_session_caller.reset(context)
    assert observed == [caller['memory_id']]
    assert sum(json.loads(row['body']).get('method') == 'initialize'
               for row in wire.traffic if row['body']) == 1
    assert any(row.get('status') == 403 for row in wire.traffic)
    # Closing proves only the internal transport after caller revocation.
    assert [row['status'] for row in wire.traffic if row['method'] == 'DELETE'] == [200]


@pytest.mark.parametrize('wire_app', ['graph'], indirect=True)
async def test_parallel_read_scopes_keep_distinct_session_identities(native_session_wire, monkeypatch):
    from types import SimpleNamespace
    from uuid import UUID
    from tests.test_authority_reads import AT, TENANT
    from live_mem.auth.context import _graph_session_caller
    from live_mem.core.graph_bridge import _GRAPH_REQUEST_HEADERS
    from live_mem.core.models import GraphMemoryConfig
    from mcp_memory import server
    from mcp_memory.auth.context import current_auth

    wire = native_session_wire
    first = json.loads(session_header(wire.core))
    second = json.loads(session_header(wire.core, space='space-01'))
    second.update(user_id=str(UUID(int=8201, version=4)), session_id=str(UUID(int=8202, version=4)))

    def seed(tx):
        user = dict(tx.get('users', (wire.core.user,)))
        tx.put('users', user | {'user_id': second['user_id'], 'email': 'second@example.org',
                               'email_normalized': 'second@example.org'})
        scoped = tx.scoped(TENANT)
        scoped.put('tenant_members', dict(tenant_id=TENANT, user_id=second['user_id'], role='member'))
        session = dict(scoped.get('browser_sessions', (wire.core.session,)))
        scoped.put('browser_sessions', session | {'user_id': second['user_id'],
            'session_id': second['session_id'], 'cookie_hash': 'second-cookie-hash'})
        scoped.put('grants', dict(grant_id=str(UUID(int=8203)), tenant_id=TENANT,
            subject_kind='user', subject_id=second['user_id'], scope_kind='space',
            scope_id='space-01', level='read', created_by=second['user_id'], revoked_at=None))

    write(wire.core, seed)
    observed = []
    arrived, release = asyncio.Event(), asyncio.Event()

    async def embedding(memory_id, **kwargs):
        auth = current_auth.get()
        observed.append((auth['caller']['user_id'], memory_id, tuple(auth['memory_ids'])))
        if len(observed) == 2:
            arrived.set()
        await release.wait()
        return {'state': 'missing'}

    monkeypatch.setattr(server, 'get_vector_store', lambda: SimpleNamespace(get_collection_info=embedding))

    async def read(caller):
        token = _graph_session_caller.set(caller)
        try:
            config = GraphMemoryConfig(url=wire.url, token='transport', memory_id=caller['memory_id'])
            replies = await wire.bridge._make_bound_client(config).call_tools_batch([
                ('memory_embedding_status', {'memory_id': caller['memory_id']})] * 2)
            assert [reply['memory_id'] for reply in replies] == [caller['memory_id']] * 2

        finally:
            _graph_session_caller.reset(token)

    tasks = [asyncio.create_task(read(caller)) for caller in (first, second)]
    try:
        await asyncio.wait_for(arrived.wait(), 5)
    finally:
        release.set()
        await asyncio.gather(*tasks)
    assert sorted(observed) == sorted([
        (caller['user_id'], caller['memory_id'], (caller['memory_id'],))
        for caller in (first, second) for _ in range(2)])
    session_owners = {}
    for row in wire.traffic:
        caller = json.loads(row['headers'][b'x-hivemind-auth17-session-caller'])
        session = row['headers'].get(b'mcp-session-id') or row.get('response_headers', {}).get(b'mcp-session-id')
        if session:
            session_owners.setdefault(session, set()).add(caller['user_id'])
    assert len(session_owners) == 2
    assert sorted(session_owners.values(), key=repr) == sorted(
        [{first['user_id']}, {second['user_id']}], key=repr)
    assert _GRAPH_REQUEST_HEADERS.get() is None


@pytest.mark.parametrize('wire_app', ['graph'], indirect=True)
@pytest.mark.parametrize('stop', ['timeout', 'cancel'])
async def test_batch_preserves_dependent_call_deadline_and_cancellation(native_session_wire, monkeypatch, stop):
    from types import SimpleNamespace
    from live_mem.auth.context import _graph_session_caller
    from live_mem.core.graph_bridge import _TimedGraphRead, _GRAPH_REQUEST_HEADERS
    from live_mem.core.models import GraphMemoryConfig
    from mcp_memory import server

    wire = native_session_wire
    started, release = asyncio.Event(), asyncio.Event()
    seen = []

    async def embedding(memory_id, **kwargs):
        seen.append(memory_id)
        if len(seen) == 2:
            started.set()
            await release.wait()
        return {'state': 'missing'}

    monkeypatch.setattr(server, 'get_vector_store', lambda: SimpleNamespace(get_collection_info=embedding))

    async def operation():
        caller = json.loads(session_header(wire.core))
        token = _graph_session_caller.set(caller)
        config = GraphMemoryConfig(url=wire.url, token='transport', memory_id=caller['memory_id'])
        tool = ('memory_embedding_status', {'memory_id': caller['memory_id']})
        try:
            client = wire.bridge._make_bound_client(config, timeout=5)
            replies = await client.call_tools_batch([
                tool, _TimedGraphRead(tool[0], tool[1], 0.1 if stop == 'timeout' else 5)])
            assert stop == 'timeout'
            assert replies[0]['status'] == 'ok' and replies[1]['status'] == 'error'

        finally:
            _graph_session_caller.reset(token)
            assert _GRAPH_REQUEST_HEADERS.get() is None

    task = asyncio.create_task(operation())
    try:
        await asyncio.wait_for(started.wait(), 5)
        if stop == 'cancel':
            task.cancel()
        if stop == 'cancel':
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(task, 2)
        else:
            await asyncio.wait_for(task, 2)
    finally:
        release.set()
        if not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    assert sum(json.loads(row['body']).get('method') == 'initialize'
               for row in wire.traffic if row['body']) == 1
    if stop == 'cancel':
        assert [row['status'] for row in wire.traffic if row['method'] == 'DELETE'] == [200]


@pytest.mark.parametrize('changed', ['binding', 'caller'])
async def test_status_continuation_keeps_fresh_binding_and_caller_boundary(monkeypatch, changed):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from live_mem.auth.context import _graph_session_caller
    from live_mem.core.graph_bridge import GraphBridgeService, GraphMemoryClient
    from live_mem.core.models import GraphMemoryConfig

    url = 'http://graph.internal'
    monkeypatch.setattr('live_mem.core.graph_bridge.get_settings', lambda: SimpleNamespace(long_embedded_url=url))
    monkeypatch.setattr('live_mem.core.graph_bridge.resolve_embedded_token', lambda *a, **kw: KEY)
    bridge = GraphBridgeService()
    client = GraphMemoryClient(url, KEY)
    config = GraphMemoryConfig(url=url, token=KEY, memory_id='documentary')
    calls = [('memory_stats', {}), ('document_list', {})]
    before = _graph_session_caller.get()

    async def resolve(space):
        if changed == 'caller':
            _graph_session_caller.set({'memory_id': 'another-memory', 'session_id': 'another-session'})
        rebound = config.model_copy(update={'token': 'different-credential'}) if changed == 'binding' else config
        return rebound, {}, {'memory_id': 'archive'}, None

    async def batch(pending, on_result):
        await on_result(1, {})
        assert len(pending) == 2  # never append the archive to the old caller's session
        return [{}, {}]

    monkeypatch.setattr(bridge, '_archive_context', resolve)
    monkeypatch.setattr(client, 'call_tools_batch', batch)
    fallback = AsyncMock(return_value={'status': 'ok', 'witness': 'fresh-client'})
    monkeypatch.setattr(bridge, 'archive_index_status', fallback)
    _, archive = await bridge._status_reads('space-a', config, client, calls, include_graph=False)
    # status performs the ordinary fresh-client archive read after parsing its
    # primary results, preserving the old full-graph/reference/error ordering.
    assert archive is None
    fallback.assert_not_awaited()
    assert _graph_session_caller.get() == before
