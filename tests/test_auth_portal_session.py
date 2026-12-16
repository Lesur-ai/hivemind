"""#1592: the single browser session is the Portal identity on Portal API routes.

These cases keep the LONG session-caller binding; the store Portal routes are
covered by test_auth_store_browser (#1731 removed the ledger-runtime cases).
"""
import pytest

from tests.test_graph_secret_references import wired


def test_managed_long_read_caller_never_leaves_embedded_transport(monkeypatch):
    import json
    import pytest
    from types import SimpleNamespace
    from live_mem.auth.context import graph_caller_scope
    from live_mem.core import graph_bridge
    monkeypatch.setattr(graph_bridge, 'get_settings', lambda: SimpleNamespace(long_embedded_url='http://embedded/mcp'))
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', lambda *a, **k: 'test-embedded-transport')
    caller = dict(agent_id='agent', credential_id='credential', association_revision=1,
                  space_id='ordinary', memory_id='hm-ordinary', level='read', ingest=False)
    embedded = graph_bridge.GraphMemoryClient('http://embedded', 'test-embedded-transport')
    external = graph_bridge.GraphMemoryClient('https://external.invalid', 'test-external-transport')
    wrong_bearer = graph_bridge.GraphMemoryClient('http://embedded', 'test-external-transport')
    name = 'X-Hivemind-Auth17-Caller'
    with graph_caller_scope(caller):
        assert json.loads(embedded._headers[name]) == caller
        for client in (external, wrong_bearer):
            with pytest.raises(ConnectionError, match='embedded Core transport'):
                _ = client._headers
    assert name not in embedded._headers


def test_session_caller_header_goes_only_to_the_embedded_graph(monkeypatch):
    import json
    from types import SimpleNamespace
    from live_mem.auth.context import graph_session_caller_scope, _graph_session_caller
    from live_mem.core import graph_bridge
    monkeypatch.setattr(graph_bridge, 'get_settings', lambda: SimpleNamespace(long_embedded_url='http://embedded/mcp'))
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', lambda *a, **k: 'test-embedded-transport')
    embedded = graph_bridge.GraphMemoryClient('http://embedded', 'test-embedded-transport')
    external = graph_bridge.GraphMemoryClient('https://external.invalid', 'test-external-transport')
    name = 'X-Hivemind-Auth17-Session-Caller'
    with graph_session_caller_scope(dict(session_id='s', space_id='ordinary')):
        assert name not in embedded._headers  # No resolved memory yet.
        _graph_session_caller.set(dict(_graph_session_caller.get(), memory_id='hm-ordinary'))
        assert json.loads(embedded._headers[name]) == dict(session_id='s', space_id='ordinary', memory_id='hm-ordinary')
        assert name not in external._headers
    assert name not in embedded._headers


async def test_browser_long_read_binds_only_the_session_caller(monkeypatch):
    """R1-F2: the gate hands a browser LONG read the session caller, never an agent."""
    from live_mem.auth.context import current_token_info, graph_session_caller, graph_caller
    from live_mem.core import auth_runtime
    from live_mem.tools.exposure import _managed_personal_long_read
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: object())
    seen = []

    async def handler():
        seen.append((graph_session_caller(), graph_caller()))
        return {'status': 'ok'}

    info = dict(type='auth17', mode='browser', session_id='s', user_id='u', binding_id='b', permissions=['read'])
    token = current_token_info.set(info)
    try:
        assert await _managed_personal_long_read(handler, 'ordinary', (), {}) == {'status': 'ok'}
    finally:
        current_token_info.reset(token)
    assert seen == [(dict(session_id='s', user_id='u', binding_id='b', space_id='ordinary'), None)]
    assert graph_session_caller() is None


async def test_browser_long_counts_carry_the_session_caller_into_the_batch(monkeypatch, request):
    """R1-F2 sibling: space listing LONG counts send the bound session caller."""
    from tests.test_graph_secret_references import SPACE
    from tests.fakes.fake_graph_transport import FakeGraphTransport
    from live_mem.auth.context import current_token_info, graph_session_caller
    from live_mem.core import auth_runtime
    _, engine, _ = request.getfixturevalue('wired')
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: object())
    seen = []
    original = FakeGraphTransport.call_tools_batch

    async def batch(self, calls, on_result=None):
        seen.append(graph_session_caller())
        return await original(self, calls, on_result)

    monkeypatch.setattr(FakeGraphTransport, 'call_tools_batch', batch)
    info = dict(type='auth17', mode='browser', session_id='s', user_id='u', binding_id='b', permissions=['read'])
    token = current_token_info.set(info)
    try:
        await engine.bridge.document_counts([SPACE])
    finally:
        current_token_info.reset(token)
    # The bound caller reaches the batch; only the embedded binding resolves its
    # memory and therefore its header (test_session_caller_header_goes_only_to_the_embedded_graph).
    assert len(seen) == 1 and seen[0]['session_id'] == 's' and seen[0]['space_id'] == SPACE
    assert graph_session_caller() is None


@pytest.mark.parametrize('binding, listed, state, documents', [
    ('embedded', True, 'known', 0),
    ('embedded', False, 'unknown', None),
    ('unbound', False, 'not_connected', None),
    ('external', False, 'unavailable', None),
])
async def test_personal_count_requires_a_scoped_embedded_catalogue(
    wired, monkeypatch, binding, listed, state, documents,
):
    import json
    from live_mem.auth.context import current_token_info, graph_session_caller
    from live_mem.core import auth_runtime, graph_bridge
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL

    storage, engine, factory = wired
    sid = 'p_' + 'a' * 32
    memory_id = derive_memory_id(sid)
    url = graph_bridge.get_settings().long_embedded_url
    block = dict(binding='embedded', url=url, memory_id=memory_id, token=EMBEDDED_TOKEN_SENTINEL)
    if binding == 'external':
        block.update(url='https://external.invalid')
    storage.objects[f'{sid}/_meta.json'] = json.dumps(dict(
        space_id=sid, owner_user_id='u', graph_memory=block if binding != 'unbound' else None))
    before = storage.snapshot()
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: object())
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', lambda *args, **kwargs: 'transport')
    from tests.fakes.fake_graph_transport import FakeGraphTransport

    async def batch(self, calls, on_result=None):
        assert calls == [('memory_stats', {'memory_id': memory_id}), ('memory_list', {})]
        assert graph_session_caller() == dict(session_id='s', user_id='u', binding_id=None,
                                              space_id=sid, memory_id=memory_id)
        return [{'status': 'ok', 'document_count': 0},
                {'status': 'ok', 'memories': [{'id': memory_id}] if listed else []}]

    monkeypatch.setattr(FakeGraphTransport, 'call_tools_batch', batch)
    info = dict(type='auth17', mode='browser', session_id='s', user_id='u', binding_id=None)
    token = current_token_info.set(info)
    try:
        count = (await engine.bridge.document_counts([sid], personal_session=True))[sid]
    finally:
        current_token_info.reset(token)
    assert (count['state'], count['documents']) == (state, documents)
    assert len(factory.instances) == (1 if binding == 'embedded' else 0)
    assert storage.snapshot() == before and graph_session_caller() is None
