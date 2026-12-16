"""Archive routing through the real bridge; fake storage/transport, no inference."""

from copy import deepcopy
from contextlib import asynccontextmanager
from datetime import datetime
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from live_mem.core.engines.long_engine import LongEngine
from live_mem.core.graph_bridge import GraphBridgeService
from tests.fakes import GraphLongFakeStorage
from tests.store_memory_fixtures import STAMP, store_runtime  # noqa: F401
from tests.test_long_ingest_async import unbound_ingest_bridge  # noqa: F401


@pytest.mark.parametrize("embedded_url", ["http://graph-memory:8002", ""])
@pytest.mark.parametrize("inventory", ["empty", "retained", "unreadable"])
async def test_unbound_archive_status_requires_verified_empty_pin_inventory(
    unbound_ingest_bridge, monkeypatch, embedded_url, inventory,
):
    from live_mem.core import graph_bridge as bridge_module

    case = unbound_ingest_bridge
    monkeypatch.setattr(bridge_module.get_settings(), "long_embedded_url", embedded_url)
    if inventory == "retained":
        await case.storage.put_json("test-space/_mid_archive_bindings/old-incarnation.json", {})
    elif inventory == "unreadable":
        monkeypatch.setattr(case.storage, "list_objects", AsyncMock(side_effect=OSError("inventory unavailable")))
    before = case.storage.snapshot()

    result = await case.bridge.status("test-space", archive=True, include_graph=True)

    assert result["status"] == "ok" and result["archive"] is True
    assert result["reachable"] is False
    assert result["connected"] is (inventory != "empty")
    assert result["reason"] == ("archive_not_configured" if inventory == "empty" else "archive_unavailable")
    assert "graph_stats" not in result and "graph_view" not in result
    assert case.storage.snapshot() == before
    case.client.call_tool.assert_not_awaited()


@pytest.mark.parametrize('reply, expected', [
    ('absent', ('not_connected', None)),
    ({'status': 'ok', 'capture_count': 0}, ('known', 0)),
    ({'status': 'ok', 'capture_count': 3, 'document_count': 17}, ('known', 3)),
    ({'status': 'ok', 'document_count': 17}, ('unknown', None)),
    ({'status': 'ok', 'capture_count': True}, ('unknown', None)),
    ({'status': 'error'}, ('unavailable', None)),
    ('timeout', ('unavailable', None)),
])
async def test_vault_counts_classify_archive_capture_results(archive_case, monkeypatch, reply, expected):
    import asyncio
    from live_mem.auth.context import current_token_info, graph_session_caller
    from live_mem.core import auth_runtime, graph_bridge

    c = archive_case
    if reply != 'absent':
        assert (await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1'))['status'] == 'ok'
    before = c.storage.snapshot()
    previous = c.client.call_tool.side_effect
    seen = []

    async def read(tool, arguments):
        if tool == 'memory_stats':
            seen.append((arguments, graph_session_caller()))
            if reply == 'timeout':
                await asyncio.Event().wait()
            return reply
        return await previous(tool, arguments)

    c.client.call_tool.side_effect = read
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: object())
    if reply == 'timeout':
        monkeypatch.setattr(graph_bridge, '_SPACE_LONG_TIMEOUT', .1)
    token = current_token_info.set(dict(type='auth17', mode='browser', session_id='session',
                                        user_id='owner', binding_id=None))
    try:
        row = (await c.bridge.vault_counts(['space-a']))['space-a']
    finally:
        current_token_info.reset(token)
    assert (row['state'], row['documents']) == expected
    assert c.storage.snapshot() == before and graph_session_caller() is None
    if reply == 'absent':
        assert seen == []
    else:
        [(arguments, caller)] = seen
        pin = await read_archive_pin(c)
        assert arguments == {'memory_id': pin['memory_id'], 'archive_captures': True}
        assert caller['session_id'] == 'session' and caller['space_id'] == 'space-a'


async def storage_pin(storage, memory_id, space_id="space-a"):
    return await storage.get_json(f"{space_id}/_mid_archive_bindings/{memory_id}.json")


async def read_archive_pin(case):
    meta = await case.storage.get_json("space-a/_meta.json")
    return await case.storage.get_json(case.bridge._archive_binding_key("space-a", meta))


@pytest.mark.parametrize('mode', ['automatic', 'named'])
async def test_explicit_empty_archive_choice_preserves_complete_first_capture(archive_case, mode):
    c = archive_case
    await c.engine.prepare_archive_ingest('space-a', preimage_id='ontology_setup')
    pin = await read_archive_pin(c)
    remote = c.remote[pin['memory_id']]
    remote['ontology_setup_mode'] = mode
    remote['ontology'] = 'cloud' if mode == 'named' else 'general'
    prepared = await c.engine.prepare_archive_ingest('space-a', preimage_id='first-real-capture')
    assert prepared == {'status': 'ok', 'ontology_mode': 'frozen' if mode == 'named' else 'auto'}
    docs = [{'filename': 'a.md'}, {'filename': 'b.md'}]
    submitted = await c.engine.ingest_archive('space-a', documents=docs, automatic=mode == 'automatic')
    assert submitted['status'] == 'ok'
    args = [args for name, args in c.calls if name == 'memory_ingest_batch_async'][-1]
    assert args['documents'] == docs and args['memory_id'] == pin['memory_id']
    assert 'ontology' not in args  # Graph consumes the stored choice, including pending Automatic.
    assert c.remote['documentary']['ontology'] == 'cloud'


@pytest.mark.parametrize('scope', ['document', 'mid_archive'])
async def test_empty_choice_facade_targets_only_the_requested_corpus(archive_case, scope):
    c = archive_case
    await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
    pin = await read_archive_pin(c)
    if scope == 'mid_archive':
        c.remote[pin['memory_id']]['ontology'] = 'auto_' + 'a' * 16
    previous = c.client.call_tool.side_effect
    targets = []

    async def change(name, args):
        if name == 'memory_ontology_set':
            targets.append(args)
            return {'status': 'ok'}
        return await previous(name, args)

    c.client.call_tool.side_effect = change
    result = await c.engine.set_ontology('space-a', scope, 'auto', 'b' * 64)
    assert result == {'status': 'ok', 'space_id': 'space-a', 'scope': scope}
    assert targets == [{'memory_id': pin['memory_id'] if scope == 'mid_archive' else 'documentary',
                        'expected_selection': 'b' * 64, 'mode': 'automatic', 'content': None}]


async def local_archive_case(case, monkeypatch, binding="explicit"):
    from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL

    monkeypatch.setattr("live_mem.core.graph_bridge.get_settings", lambda: SimpleNamespace(
        long_embedded_url="https://GRAPH.EXAMPLE.COM/sse/",
    ))
    monkeypatch.setattr("live_mem.core.graph_bridge.resolve_embedded_token", lambda *a, **kw: "test-secret")
    meta = await case.storage.get_json("space-a/_meta.json")
    meta["graph_memory"]["binding"] = binding
    if binding == "embedded":
        meta["graph_memory"]["token"] = EMBEDDED_TOKEN_SENTINEL
    await case.storage.put_json("space-a/_meta.json", meta)
    return case.bridge._archive_memory_id("space-a", meta)


@pytest.fixture
async def archive_case(monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    storage = GraphLongFakeStorage()
    await storage.put_json("space-a/_meta.json", {
        "space_id": "space-a", "created_at": "2026-09-16T08:00:00+00:00",
        "graph_memory": {
            "binding": "explicit", "url": "https://graph.example.com/mcp",
            "token": "test-secret", "memory_id": "documentary", "ontology": "cloud",
        },
    })
    monkeypatch.setattr("live_mem.core.graph_bridge.get_storage", lambda: storage)
    remote = {"documentary": {
        "id": "documentary", "created_at": "2026-09-15T08:00:00", "ontology": "cloud",
    }}
    calls = []

    async def call_tool(name, arguments):
        calls.append((name, deepcopy(arguments)))
        if name == "system_health":
            return {"status": "healthy"}
        if name == "memory_list":
            # Use the real node-to-Memory projection: raw fake rows previously
            # concealed missing setup fields in the production list path.
            from mcp_memory.core.graph import GraphService
            from neo4j.time import DateTime
            class Rows:
                def __aiter__(self):
                    async def rows():
                        for value in deepcopy(remote).values():
                            node = dict(value, name=value.get('name', value['id']),
                                created_at=DateTime.from_native(datetime.fromisoformat(value['created_at'])))
                            yield {'m': node}
                    return rows()
            @asynccontextmanager
            async def session():
                yield SimpleNamespace(run=AsyncMock(return_value=Rows()))
            graph = object.__new__(GraphService)
            graph.session = session
            memories = await graph.list_memories()
            return {"status": "ok", "memories": [dict(id=m.id, ontology=m.ontology,
                created_at=m.created_at.isoformat(), ontology_setup_mode=m.ontology_setup_mode,
                ontology_setup_id=m.ontology_setup_id, ontology_setup_yaml=m.ontology_setup_yaml)
                for m in memories]}
        if name == "memory_create":
            marker = (await storage.get_json(f"space-a/_mid_archive_bindings/{arguments['memory_id']}.json"))
            assert marker["memory_id"] == arguments["memory_id"]
            assert marker["initial_preimage_id"]
            remote[arguments["memory_id"]] = {
                "id": arguments["memory_id"], "ontology": arguments["ontology"],
                "created_at": "2026-09-16T09:00:00.123456",
                **{key:arguments[key] for key in ('ontology_setup_mode', 'ontology_setup_id', 'ontology_setup_yaml') if key in arguments},
            }
            return {"status": "created"}
        if name == 'ontology_get':
            row = remote[arguments['memory_id']]
            return dict(status='ok', kind=row.get('ontology_setup_mode', 'named'),
                state='pending', content='', name='', usage='empty', can_change=True,
                setup_id=row.get('ontology_setup_id'), selection_etag='c' * 64)
        if name == 'memory_ontology_set':
            assert arguments['expected_selection'] == 'c' * 64
            remote[arguments['memory_id']]['ontology_setup_mode'] = arguments['mode']
            return {'status': 'ok'}
        if name == "memory_ingest_batch_async":
            if arguments["memory_id"] != "documentary":
                marker = (await storage.get_json(f"space-a/_mid_archive_bindings/{arguments['memory_id']}.json"))
                assert marker["remote_created_at"] == remote[arguments["memory_id"]]["created_at"]
            return {"status": "ok", "batch_id": "batch-1", "items": [{"status": "queued"}]}
        if name == "ingest_job_status":
            return {"status": "ok", "job": {"job_id": arguments["job_id"], "status": "completed"}}
        if name == "ingest_job_list":
            return {"status": "ok", "memory_id": arguments["memory_id"],
                    "total": 1, "jobs": [{"job_id": "job-1", "status": "running",
                                           "current_step": "extracting", "progress_percent": 40}]}
        if name == "document_get":
            return {"status": "ok", "document": {"id": "doc-1", "source_path": arguments["source_path"], "sha256": "sha"}}
        if name in {"memory_stats", "memory_embedding_status"}:
            return {"status": "ok", "embedding_collection": {"state": "missing"},
                    "embedding_identity": {"configured": {"provider": "openai-compatible", "model": "qwen-test", "dimensions": 1024}, "persisted": None}}
        if name == "memory_reindex":
            return {"status": "ok", "phase": "verified", "reason": None,
                    "operation_id": "a" * 32, "source_documents": 1,
                    "source_chunks": 2, "vectors_written": 2, "activated": True,
                    "active_state": "ready"}
        raise AssertionError(name)

    client = SimpleNamespace(call_tool=AsyncMock(side_effect=call_tool))
    bridge = GraphBridgeService(client_factory=lambda *a, **kw: client, url_validator=lambda *a, **kw: None)
    return SimpleNamespace(storage=storage, remote=remote, calls=calls, client=client,
                           bridge=bridge, engine=LongEngine(bridge=bridge))


@pytest.mark.parametrize('ontology', ['auto', 'cloud'])
async def test_first_empty_vault_choice_pins_its_own_shell_before_complete_capture(archive_case, store_runtime, monkeypatch, ontology):
    from uuid import uuid4
    from live_mem.auth.context import graph_session_caller_scope
    from live_mem.core.engines import get_engine_registry
    from live_mem.core.memory_id import derive_memory_id
    c = archive_case
    named_yaml = 'name: cloud\n'
    if ontology != 'auto':
        # Use the real choice builder; only the Graph catalogue responses are doubled.
        monkeypatch.setattr(get_engine_registry(), 'long_engine', lambda: c.engine)
        monkeypatch.setattr(c.engine, 'get_ontology', AsyncMock(return_value={
            'status': 'ok', 'content': named_yaml}))
        monkeypatch.setattr(c.engine, 'validate_ontology', AsyncMock(return_value={
            'status': 'ok', 'valid': True, 'name': 'cloud', 'yaml_content': named_yaml}))
    await local_archive_case(c, monkeypatch, binding='embedded')
    meta = await c.storage.get_json('space-a/_meta.json')
    meta['created_at'] = STAMP
    primary = derive_memory_id('space-a')
    meta['graph_memory']['memory_id'] = primary
    await c.storage.put_json('space-a/_meta.json', meta)
    c.remote[primary] = {**c.remote.pop('documentary'), 'id': primary}
    from hivemind_authority.protocol import Audit
    runtime, _, deployment = store_runtime
    # The real pin writer and conditional storage share the bridge's objects.
    # Keep only Graph transport doubled, never the session writer/authority.
    runtime.storage.objects = c.storage.objects
    monkeypatch.setattr('live_mem.core.auth_runtime.get_auth_runtime', lambda: runtime)
    def seed(tx):
        q = tx.scoped(runtime.test_tenant)
        q.put('spaces', dict(space_id='space-a', tenant_id=runtime.test_tenant,
            owner_user_id=None, kind='common', created_at=STAMP, status_changed_at=STAMP,
            retired_at=None, status='active'))
        q.put('grants', dict(grant_id=str(uuid4()), tenant_id=runtime.test_tenant,
            subject_kind='user', subject_id=runtime.test_user, scope_kind='space', scope_id='space-a',
            level='manage', created_by=None, revoked_at=None))
    runtime.authority.transact(None, runtime.authority.store_version,
        Audit(str(uuid4()), STAMP, 'system', deployment, 'system', deployment,
              'test.seed', 'deployment', deployment, 'success'), seed)
    session = dict(user_id=runtime.test_user, session_id=runtime.test_session, binding_id=None,
        space_id='space-a', operation='long_ontology_set', level='manage')
    initial = await c.engine.get_effective_ontology('space-a', 'mid_archive')
    assert initial['can_change'] is True and initial['state'] == 'pending'
    # A new request receives call()'s outer shape, without a read having
    # enriched its context first. _archive_context must resolve its binding.
    assert 'memory_id' not in session
    with graph_session_caller_scope(session):
        result = await c.engine.set_ontology('space-a', 'mid_archive', ontology, initial['selection_etag'])
    assert result == {'status': 'ok', 'space_id': 'space-a', 'scope': 'mid_archive'}
    pin = await read_archive_pin(c)
    assert pin['initial_preimage_id'] == 'ontology_setup' and pin['remote_created_at']
    assert len(runtime.storage.puts) == 2
    runtime.authority.verify_audit()
    from tests.store_memory_fixtures import last_mid_event_id
    event_id = last_mid_event_id(runtime)
    audit = runtime.authority.read(None, lambda q: q.audit_event(event_id))
    assert audit['actor_kind'] == 'user' and audit['actor_id'] == runtime.test_user
    assert audit['credential_kind'] == 'session' and audit['credential_id'] == runtime.test_session
    assert c.remote[primary]['ontology'] == 'cloud'
    automatic = ontology == 'auto'
    mode = 'automatic' if automatic else 'named'
    assert c.remote[pin['memory_id']]['ontology_setup_mode'] == mode
    assert [args for name, args in c.calls if name == 'memory_ontology_set'] == [{
        'memory_id': pin['memory_id'], 'expected_selection': 'c' * 64,
        'mode': mode, 'content': None if automatic else named_yaml,
    }]
    prepared = await c.engine.prepare_archive_ingest('space-a', preimage_id='actual-complete-capture')
    assert prepared == {'status': 'ok', 'ontology_mode': 'auto' if automatic else 'frozen'}
    documents = [{'filename': 'first.md'}, {'filename': 'second.md'}]
    result = await c.engine.ingest_archive('space-a', documents=documents, automatic=automatic)
    assert result['status'] == 'ok'
    submitted = [args for name, args in c.calls if name == 'memory_ingest_batch_async'][-1]
    assert submitted['documents'] == documents and 'ontology' not in submitted


@pytest.mark.parametrize('archive', [False, True])
async def test_status_selects_own_graph_without_writes(archive_case, monkeypatch, archive):
    c = archive_case
    await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
    archive_id = (await read_archive_pin(c))['memory_id']
    previous = c.client.call_tool.side_effect
    selected_preview = None

    async def read(name, args):
        if name == 'memory_stats':
            c.calls.append((name, deepcopy(args)))
            if selected_preview is not None:
                return {'status': 'ok', 'document_count': 30, 'entity_count': 136, 'relation_count': 0}
            return {'status': 'ok', 'document_count': 8 if args['memory_id'] == archive_id else 0,
                    'entity_count': 927 if args['memory_id'] == archive_id else 0,
                    'relation_count': 743 if args['memory_id'] == archive_id else 0,
                    'token': 'test-secret', 'url': 'https://private.invalid'}
        if name == 'document_list':
            return {'status': 'ok', 'documents': []}
        if name == 'memory_graph':
            c.calls.append((name, deepcopy(args)))
            if selected_preview is not None:
                return selected_preview
            return {'status': 'ok', 'format': 'preview', 'nodes': [
                {'id': f'private-{i}', 'name': f'Entity {i}', 'type': 'Concept',
                 'node_type': 'entity', 'source_docs': ['private-source']}
                for i in range(400)] if args['memory_id'] == archive_id else [],
                'edges': [], 'token': 'test-secret'}
        return await previous(name, args)

    async def batch(calls):
        return [await c.client.call_tool(name, args) for name, args in calls]

    c.client.call_tool.side_effect = read
    monkeypatch.setattr(c.client, 'call_tools_batch', AsyncMock(side_effect=batch), raising=False)
    before = deepcopy(c.storage.objects)
    writes = [AsyncMock(wraps=getattr(c.storage, name)) for name in ('put', 'put_json')]
    for name, spy in zip(('put', 'put_json'), writes):
        monkeypatch.setattr(c.storage, name, spy)
    c.calls.clear()
    result = await c.engine.status('space-a', include_graph=True, **({'archive': True} if archive else {}))
    assert result['graph_stats']['document_count'] == (8 if archive else 0)
    assert result['graph_stats']['entity_count'] == (927 if archive else 0)
    selected = archive_id if archive else 'documentary'
    assert [args for name, args in c.calls if name == 'memory_graph'] == [{'memory_id': selected, 'format': 'preview'}]
    assert [args['memory_id'] for name, args in c.calls if name == 'memory_stats'] == [selected]
    if not archive:
        assert [args['memory_id'] for name, args in c.calls if name == 'memory_embedding_status'] == [archive_id]
    assert c.storage.objects == before
    for spy in writes:
        spy.assert_not_awaited()
    assert not any(name in {'memory_create', 'memory_ingest_batch_async'} for name, _ in c.calls)
    if archive:
        assert 0 < len(result['graph_view']['nodes']) < 400
        assert result['graph_view']['truncated']
        for secret in ('test-secret', 'https://', 'private-source', 'private-0', 'secret_ref'):
            assert secret not in json.dumps(result)

    # Same source-ranked selection must survive both existing corpus paths.
    documents = [dict(id=f'd{i:02d}', filename=f'document-{i:02d}.md', day=(i * 7) % 11)
                 for i in range(1, 31)]
    wanted = sorted(documents, key=lambda d: (-d['day'], d['id']))[:24]
    selected_preview = dict(status='ok', format='preview', total_node_count=166,
        total_edge_count=0, edges=[], nodes=[dict(id=f'e{i}', label=f'Entity {i}',
            node_type='entity', mentions=1) for i in range(136)] + [dict(
            id='doc:' + d['id'], filename=d['filename'], label=d['filename'],
            node_type='document') for d in wanted])
    c.calls.clear()
    result = await c.engine.status('space-a', include_graph=True, archive=archive)
    assert result['graph_stats']['document_count'] == 30
    assert [n['filename'] for n in result['graph_view']['nodes'] if n['node_type'] == 'document'] == [
        d['filename'] for d in wanted]
    assert [args for name, args in c.calls if name == 'memory_graph'] == [
        {'memory_id': selected, 'format': 'preview'}]
    assert c.storage.objects == before
    for spy in writes:
        spy.assert_not_awaited()


@pytest.mark.parametrize('scope', ['document', 'mid_archive'])
async def test_query_scope_reads_exactly_one_current_corpus(archive_case, scope):
    c = archive_case
    await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
    archive_id = (await read_archive_pin(c))['memory_id']
    previous = c.client.call_tool.side_effect

    async def read(name, args):
        if name == 'memory_query':
            c.calls.append((name, deepcopy(args)))
            return {'status': 'ok', 'memory_id': args['memory_id'], 'entities': [],
                    'rag_chunks': [{'text': 'actual passage', 'memory_id': args['memory_id']}],
                    'source_documents': []}
        return await previous(name, args)

    c.client.call_tool.side_effect = read
    before = deepcopy(c.storage.objects)
    c.calls.clear()
    result = await c.engine.query('space-a', 'historical fact', limit=4, scope=scope)
    selected = archive_id if scope == 'mid_archive' else 'documentary'
    assert result['status'] == 'ok'
    assert result['space_id'] == 'space-a' and result['scope'] == scope
    assert result['memory_id'] == selected
    assert [args for name, args in c.calls if name == 'memory_query'] == [
        {'memory_id': selected, 'query': 'historical fact', 'limit': 4}]
    assert c.storage.objects == before


@pytest.mark.parametrize('graph', ['applied', 'ignored', 'refused', 'misattributed'])
async def test_query_latest_captures_are_reported_only_when_graph_memory_applied_them(archive_case, graph):
    """#3022: only Graph Memory's echo proves a latest-only read. An older Graph
    Memory that ignores the selection read full history; one that refuses it
    gets one plain read, so the archive corpus stays available."""
    c = archive_case
    await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
    archive_id = (await read_archive_pin(c))['memory_id']
    previous = c.client.call_tool.side_effect

    async def read(name, args):
        if name != 'memory_query':
            return await previous(name, args)
        c.calls.append((name, deepcopy(args)))
        body = {'status': 'ok', 'memory_id': args['memory_id'], 'entities': [],
                'rag_chunks': [{'text': 'actual passage'}], 'source_documents': []}
        if 'capture_selection' in args:
            if graph == 'applied':
                return {**body, 'capture_selection': 'latest', 'capture_selection_documents': 2}
            if graph == 'refused':
                return {'status': 'error', 'message': 'unexpected argument capture_selection'}
            if graph == 'misattributed':
                return {**body, 'memory_id': 'another-corpus', 'capture_selection': 'latest'}
        return body

    c.client.call_tool.side_effect = read
    c.calls.clear()
    result = await c.engine.query('space-a', 'fact', limit=8, scope='mid_archive', capture_selection='latest')
    assert result['status'] == 'ok' and result['memory_id'] == archive_id and result['scope'] == 'mid_archive'
    assert result['capture_selection'] == ('latest' if graph == 'applied' else 'all')
    assert ('capture_selection_documents' in result) is (graph == 'applied')
    latest = {'memory_id': archive_id, 'query': 'fact', 'limit': 8, 'capture_selection': 'latest'}
    plain = {'memory_id': archive_id, 'query': 'fact', 'limit': 8}
    assert [args for name, args in c.calls if name == 'memory_query'] == (
        [latest, plain] if graph in {'refused', 'misattributed'} else [latest])


@pytest.mark.parametrize('missing', ['pin', 'remote', 'incarnation'])
async def test_query_missing_archive_never_falls_back(archive_case, missing):
    c = archive_case
    if missing != 'pin':
        await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
        pin = await read_archive_pin(c)
        if missing == 'remote':
            c.remote.pop(pin['memory_id'])
        else:
            meta = await c.storage.get_json('space-a/_meta.json')
            meta['created_at'] = '2026-10-31T00:00:00+00:00'
            await c.storage.put_json('space-a/_meta.json', meta)
    c.calls.clear()
    before = deepcopy(c.storage.objects)
    result = await c.engine.query('space-a', 'fact', scope='mid_archive')
    assert result['status'] != 'ok'
    assert not any(name in {'memory_query', 'memory_create'} for name, _ in c.calls)
    assert c.storage.objects == before


@pytest.mark.parametrize('scope,query,limit,selection', [('bogus', 'fact', 4, 'all'), ('document', '', 4, 'all'),
    ('document', 'x' * 4001, 4, 'all'), ('mid_archive', 'fact', 0, 'all'), ('document', 'fact', 21, 'all'),
    # #3022: only the archive has captures to select, and only two selections exist.
    ('document', 'fact', 4, 'latest'), ('all', 'fact', 4, 'latest'), ('mid_archive', 'fact', 4, 'newest'),
    ('mid_archive', 'fact', 4, None)])
async def test_query_scope_rejects_invalid_input_without_remote_read(archive_case, scope, query, limit, selection):
    c = archive_case
    result = await c.engine.query('space-a', query, limit=limit, scope=scope, capture_selection=selection)
    assert result == {'status': 'error', 'message': 'Invalid query scope or bounds'}
    assert not c.calls


@pytest.mark.parametrize('payload', [
    {'memory_id': 'another-corpus', 'rag_chunks': [{'text': 'private'}]},
    {'memory_id': 'documentary', 'rag_chunks': [{'text': 'private', 'memory_id': 'other'}]},
])
async def test_query_scope_rejects_wrong_upstream_memory(archive_case, payload):
    c = archive_case
    c.client.call_tool.side_effect = AsyncMock(return_value={
        'status': 'ok', **payload})
    result = await c.engine.query('space-a', 'fact', scope='document')
    assert result['status'] == 'error'
    assert 'private' not in json.dumps(result)


@pytest.mark.parametrize('missing', ['pin', 'parent', 'remote', 'incarnation', 'denied'])
async def test_archive_status_refusal_never_creates_or_falls_back(archive_case, monkeypatch, missing):
    c = archive_case
    if missing in {'remote', 'incarnation', 'denied'}:
        await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
        pin = await read_archive_pin(c)
        if missing == 'remote':
            c.remote.pop(pin['memory_id'])
        elif missing == 'incarnation':
            meta = await c.storage.get_json('space-a/_meta.json')
            meta['created_at'] = '2026-10-31T00:00:00+00:00'
            await c.storage.put_json('space-a/_meta.json', meta)
        else:
            previous = c.client.call_tool.side_effect
            async def denied(name, args):
                if name == 'memory_stats':
                    raise PermissionError('sensitive upstream URL/token must not reach the browser')
                return await previous(name, args)
            c.client.call_tool.side_effect = denied
    if missing == 'parent':
        meta = await c.storage.get_json('space-a/_meta.json')
        meta.pop('graph_memory')
        await c.storage.put_json('space-a/_meta.json', meta)
    before, remote = deepcopy(c.storage.objects), deepcopy(c.remote)
    writes = [AsyncMock(wraps=getattr(c.storage, name)) for name in ('put', 'put_json')]
    for name, spy in zip(('put', 'put_json'), writes):
        monkeypatch.setattr(c.storage, name, spy)
    c.calls.clear()
    result = await c.engine.status('space-a', archive=True, include_graph=True)
    assert result['archive'] is True
    assert result.get('graph_stats') is None and 'graph_view' not in result
    assert result['reason'] in {'archive_not_configured', 'archive_unavailable', 'archive_destination_changed'}
    assert c.storage.objects == before and c.remote == remote
    for spy in writes:
        spy.assert_not_awaited()
    assert 'sensitive upstream' not in json.dumps(result)
    assert not any(name in {'memory_stats', 'memory_graph', 'memory_create', 'memory_ingest_batch_async'} for name, _ in c.calls)


async def test_archive_first_capture_pins_before_egress_and_resumes_after_restart(archive_case):
    c = archive_case
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1") == {"status": "ok", "ontology_mode": "auto"}
    meta = await c.storage.get_json("space-a/_meta.json")
    marker = await read_archive_pin(c)
    assert marker["memory_id"] != "documentary"
    assert marker["memory_id"] == "mid_904d2560db94ee25fc24001f872f82d29ec2f87d"
    assert len(marker["memory_id"]) <= 64
    assert set(marker) == {"memory_id", "initial_preimage_id", "remote_created_at"}
    assert "mid_archive" not in meta["graph_memory"]
    assert "test-secret" not in str(marker)
    assert meta["graph_memory"]["ontology"] == "cloud"
    assert meta["graph_memory"]["token"] == "test-secret"
    restarted = GraphBridgeService(client_factory=lambda *a, **kw: c.client, url_validator=lambda *a, **kw: None)
    assert await restarted.prepare_archive_ingest("space-a", preimage_id="capture-1") == {"status": "ok", "ontology_mode": "auto"}
    pending = await restarted.prepare_archive_ingest("space-a", preimage_id="capture-2")
    assert pending["reason"] == "initial_capture_pending"
    assert len([call for call in c.calls if call[0] == "memory_create"]) == 1
    result = await c.engine.ingest_archive("space-a", documents=[{"filename": "old.md"}], automatic=True)
    assert result["batch_id"] == "batch-1"
    args = c.calls[-1][1]
    assert args["memory_id"] == marker["memory_id"]
    assert args["ontology"] == "auto" and args["replace_existing"] is False


async def test_pinned_archive_cache_reads_metadata_once_and_keys_by_incarnation(archive_case, monkeypatch):
    c = archive_case
    monkeypatch.setattr('live_mem.core.graph_bridge._graph_bridge', c.bridge)
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    meta = await c.storage.get_json("space-a/_meta.json")
    reads = []
    get = c.storage.get

    async def counted(key):
        if key == "space-a/_meta.json":
            reads.append(key)
        return await get(key)

    monkeypatch.setattr(c.storage, "get", counted)
    expected = (await read_archive_pin(c))['memory_id']
    # The authority store canonicalizes timestamps to Z; old space metadata may
    # retain the equivalent explicit +00:00 offset.
    store_incarnation = '2026-09-16T08:00:00.000000Z'
    reads.clear()
    for _ in range(10):
        assert await c.bridge.pinned_archive("space-a", meta['created_at']) == [expected]
    assert await c.bridge.pinned_archive("space-a", store_incarnation) == [expected]
    assert reads == ["space-a/_meta.json"]

    from live_mem.core.storage import _notify_space_meta_write
    _notify_space_meta_write("space-a/_meta.json")
    assert await c.bridge.pinned_archive("space-a", meta['created_at']) == [expected]
    assert reads == ["space-a/_meta.json", "space-a/_meta.json"]

    meta['created_at'] = '2026-10-01T00:00:00+00:00'
    await c.storage.put_json("space-a/_meta.json", meta)
    assert await c.bridge.pinned_archive("space-a", meta['created_at']) == []
    assert reads == ["space-a/_meta.json"] * 3

    # A valid space with no archive marker caches the negative lookup too.
    await c.storage.put_json('space-b/_meta.json', {
        'space_id': 'space-b', 'created_at': '2026-11-01T00:00:00.000000Z',
        'graph_memory': {'binding': 'explicit', 'url': 'https://graph.example.com/mcp',
                         'token': 'test-secret', 'memory_id': 'documentary', 'ontology': 'cloud'},
    })
    no_pin_reads = []
    async def counted_b(key):
        if key == 'space-b/_meta.json':
            no_pin_reads.append(key)
        return await get(key)
    monkeypatch.setattr(c.storage, 'get', counted_b)
    for _ in range(10):
        assert await c.bridge.pinned_archive('space-b', '2026-11-01T00:00:00.000000Z') == []
    assert no_pin_reads == ['space-b/_meta.json']


@pytest.mark.asyncio
async def test_store_session_read_reuses_real_archive_pin_across_utc_encodings(
        archive_case, monkeypatch, tmp_path):
    from uuid import UUID
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.auth_runtime import AuthRuntime
    from live_mem.core.memory_id import derive_memory_id
    from tests.test_authority_reads import AT, DEPLOYMENT, TENANT, _graph_runtime

    c = archive_case
    await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
    pin = (await read_archive_pin(c))['memory_id']
    runtime, _, _, session, user = _graph_runtime(SQLiteAuthority(tmp_path / 'session-archive.sqlite', DEPLOYMENT))
    audit = Audit(str(UUID(int=9001)), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT,
                  'fixture.space.create', 'space', 'space-a', 'success')
    runtime.authority.transact(None, runtime.authority.store_version, audit, lambda tx: (
        tx.scoped(TENANT).put('spaces', dict(space_id='space-a', tenant_id=TENANT,
            owner_user_id=None, kind='common', created_at='2026-09-16T08:00:00.000000Z',
            retired_at=None, status='active', status_changed_at=AT)),
        tx.scoped(TENANT).put('grants', dict(grant_id=str(UUID(int=9002)), tenant_id=TENANT,
            subject_kind='user', subject_id=user, scope_kind='space', scope_id='space-a',
            level='read', created_by=user, revoked_at=None)),
    ))
    runtime._pinned_archive = AuthRuntime._pinned_archive
    monkeypatch.setattr('live_mem.core.graph_bridge._graph_bridge', c.bridge)
    reads = []
    get = c.storage.get

    async def counted(key):
        if key == 'space-a/_meta.json':
            reads.append(key)
        return await get(key)

    monkeypatch.setattr(c.storage, 'get', counted)
    session_value = dict(session_id=session, user_id=user, binding_id=None,
                         space_id='space-a', memory_id=derive_memory_id('space-a'))
    try:
        for _ in range(10):
            result = await runtime.session_graph_read(session_value)
            assert result == {'decision': 'allowed',
                              'memory_ids': [derive_memory_id('space-a'), pin], '_job_access': 'own'}
        assert reads == ['space-a/_meta.json']

        from live_mem.core.storage import _notify_space_meta_write
        meta = await c.storage.get_json('space-a/_meta.json')
        meta['created_at'] = '2026-10-01T00:00:00+00:00'
        await c.storage.put_json('space-a/_meta.json', meta)
        _notify_space_meta_write('space-a/_meta.json')
        reads.clear()
        result = await runtime.session_graph_read(session_value)
        assert result['memory_ids'] == [derive_memory_id('space-a')]
        assert reads == ['space-a/_meta.json']
    finally:
        runtime.authority.close()


@pytest.mark.asyncio
async def test_archive_pin_accepts_authority_store_z_metadata(archive_case):
    c = archive_case
    meta = await c.storage.get_json('space-a/_meta.json')
    meta['created_at'] = '2026-09-16T08:00:00.000000Z'
    await c.storage.put_json('space-a/_meta.json', meta)
    memory_id = c.bridge._archive_memory_id('space-a', meta)
    await c.storage.put_json(c.bridge._archive_binding_key('space-a', meta), {
        'memory_id': memory_id, 'initial_preimage_id': 'capture-z',
    })

    assert await c.bridge.pinned_archive('space-a', meta['created_at']) == [memory_id]


async def test_exact_metadata_write_invalidates_archive_pin_when_settled(archive_case, monkeypatch):
    from live_mem.core import graph_bridge
    from live_mem.core.storage import _notify_space_meta_write_when_settled

    bridge = archive_case.bridge
    monkeypatch.setattr(graph_bridge, '_graph_bridge', bridge)
    key = ('space-a', '2026-09-17T08:00:00.000000Z')
    bridge._archive_pin_cache[key] = ('mid_' + '0' * 40,)
    generation = bridge._archive_meta_generation.get('space-a', 0)

    successful = asyncio.get_running_loop().create_future()
    _notify_space_meta_write_when_settled('space-a/_meta.json', successful)
    successful.set_result(None)
    await asyncio.sleep(0)
    assert key not in bridge._archive_pin_cache
    assert bridge._archive_meta_generation['space-a'] == generation + 1

    bridge._archive_pin_cache[key] = ('mid_' + '0' * 40,)
    failed = asyncio.get_running_loop().create_future()
    _notify_space_meta_write_when_settled('space-a/_meta.json', failed)
    failed.set_exception(RuntimeError('write failed'))
    await asyncio.sleep(0)
    assert key not in bridge._archive_pin_cache
    assert bridge._archive_meta_generation['space-a'] == generation + 2


async def prepare_recorded_job(c, version, job_id):
    from live_mem.core.mid_archive import prepare_mid_archive, source_path, space_identity
    import hashlib
    capture = 'space-a/2026-10-27T06-41-43-' + 'a' * 32
    await c.storage.put('_backups/' + capture + '/bank/activeContext.md', 'private captured content')
    docs = [{'bank_path': 'activeContext.md', 'sha256': hashlib.sha256(b'private captured content').hexdigest(), 'size_bytes': 24}]
    key = await prepare_mid_archive(c.storage, space_id='space-a', preimage_id=capture, documents=docs)
    await c.engine.prepare_archive_ingest('space-a', preimage_id=capture)
    marker = await read_archive_pin(c)
    record = await c.storage.get_json(key)
    record['version'] = version
    record['binding_sha256'] = space_identity(await c.storage.get_json('space-a/_meta.json'), 'space-a', archive=version == 2)[1]
    record['jobs'] = {source_path(record, docs[0]): job_id}
    await c.storage.put_json(key, record)
    return capture, key, marker, record, docs


@pytest.mark.parametrize('version', [1, 2])
async def test_pending_files_use_the_real_pinned_job_read_without_provisioning(archive_case, version):
    from live_mem.core.mid_archive import pending_files, source_path
    c = archive_case
    capture, _, marker, record, docs = await prepare_recorded_job(c, version, 'recorded-job')
    original = c.client.call_tool.side_effect
    async def read(name, arguments):
        if name == 'ingest_job_list':
            c.calls.append((name, deepcopy(arguments)))
            return {'status': 'ok', 'jobs': [{'job_id': 'recorded-job', 'source_path': source_path(record, docs[0]),
                'sha256': docs[0]['sha256'], 'status': 'running', 'progress_percent': 40}]}
        if name == 'ingest_job_status':
            c.calls.append((name, deepcopy(arguments)))
            return {'job_id': 'recorded-job', 'source_path': source_path(record, docs[0]),
                    'sha256': docs[0]['sha256'], 'status': 'running'}
        return await original(name, arguments)
    c.client.call_tool.side_effect = read
    c.calls.clear()
    before = c.storage.snapshot()
    result = await pending_files(c.storage, c.engine, 'space-a')
    assert result['captures'][0]['files'][0]['state'] == 'running'
    assert result['captures'][0]['files'][0]['progress_percent'] == 40
    listed = [args for name, args in c.calls if name == 'ingest_job_list']
    assert listed[0]['memory_id'] == (marker['memory_id'] if version == 2 else 'documentary')
    assert not any(name in ('memory_create', 'memory_ingest_batch_async') for name, _ in c.calls)
    assert c.storage.snapshot() == before and 'private captured content' not in repr(result)
    from live_mem.core.engines import EngineRegistry
    from live_mem.core.locks import LockManager
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    worker = MidArchiveProjector(storage=c.storage, long_engine=c.engine,
        registry=EngineRegistry(storage=c.storage), locks=LockManager())
    reply = await worker.retry_capture('space-a', capture)
    assert reply['outcome'] == 'already_running' and reply['resumed'] is False
    status = [args for name, args in c.calls if name == 'ingest_job_status']
    assert status == [{'job_id': 'recorded-job', 'expected_memory_id': marker['memory_id'] if version == 2 else 'documentary'}]
    assert c.storage.snapshot() == before
    assert not any(name in ('memory_create', 'memory_ingest_batch_async') for name, _ in c.calls)


@pytest.mark.parametrize("binding", ["embedded", "explicit"])
@pytest.mark.parametrize("sentinel", ["_meta.json", "bank/.keep", "_hivemind/members.json", "unavailable"])
async def test_archive_provisioning_refuses_hivemind_owned_prefix(archive_case, monkeypatch, binding, sentinel):
    c = archive_case
    archive_id = await local_archive_case(c, monkeypatch, binding)
    if sentinel == "unavailable":
        original_get = c.storage.get
        async def failed_get(key):
            if key.startswith(archive_id + "/"):
                raise OSError("storage unavailable")
            return await original_get(key)
        monkeypatch.setattr(c.storage, "get", failed_get)
    else:
        await c.storage.put(f"{archive_id}/{sentinel}", "historical authority")
    before = c.storage.snapshot()
    result = await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    assert result["status"] == "error" and result.get("recovery_required") is True
    assert c.storage.snapshot() == before and c.calls == []


@pytest.mark.parametrize("binding", ["embedded", "explicit"])
@pytest.mark.parametrize("operation", ["prepare", "document", "ingest", "status"])
async def test_existing_archive_pin_refuses_historical_collision(archive_case, monkeypatch, binding, operation):
    c = archive_case
    archive_id = await local_archive_case(c, monkeypatch, binding)
    assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "ok"
    c.remote[archive_id]["ontology"] = "auto_0123456789abcdef"
    await c.storage.put(f"{archive_id}/_rules.md", "historical authority")
    before = c.storage.snapshot()
    c.calls.clear()
    calls = {
        "prepare": lambda: c.engine.prepare_archive_ingest("space-a", preimage_id="capture-2"),
        "document": lambda: c.engine.get_archive_document("space-a", source_path="old.md"),
        "ingest": lambda: c.engine.ingest_archive("space-a", documents=[{}], automatic=False),
        "status": lambda: c.engine.archive_ingest_status("space-a", "job-1"),
    }
    result = await calls[operation]()
    assert result["status"] == "error" and result.get("recovery_required") is True
    assert c.storage.snapshot() == before and c.calls == []


async def test_remote_archive_does_not_claim_local_storage(archive_case, monkeypatch):
    c = archive_case
    monkeypatch.setattr("live_mem.core.graph_bridge.get_settings", lambda: SimpleNamespace(
        long_embedded_url="http://graph-memory:8002",
    ))
    meta = await c.storage.get_json("space-a/_meta.json")
    archive_id = c.bridge._archive_memory_id("space-a", meta)
    await c.storage.put(f"{archive_id}/_meta.json", "unrelated local authority")
    assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "ok"
    assert (await c.engine.get_archive_document("space-a", source_path="old.md"))["status"] == "ok"
    assert await c.storage.get(f"{archive_id}/_meta.json") == "unrelated local authority"


@pytest.mark.parametrize("operation", ["query", "document"])
async def test_reserved_archive_id_is_not_a_public_long_space(archive_case, operation):
    c = archive_case
    meta = await c.storage.get_json("space-a/_meta.json")
    archive_id = c.bridge._archive_memory_id("space-a", meta)
    await c.storage.put_json(f"{archive_id}/_meta.json", {**meta, "space_id": archive_id})
    before = c.storage.snapshot()
    if operation == "query":
        result = await c.engine.query(archive_id, "historical fact")
    else:
        result = await c.engine.get_document(archive_id, source_path="old.md")
    assert result["status"] == "error" and result.get("recovery_required") is True
    assert c.storage.snapshot() == before and c.calls == []


async def test_archive_frozen_catalogue_and_documentary_choices_remain_independent(archive_case):
    c = archive_case
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    marker = (await read_archive_pin(c))
    refused = await c.engine.ingest_archive("space-a", documents=[{}], automatic=False)
    assert refused["reason"] == "initial_capture_pending"
    c.remote[marker["memory_id"]]["ontology"] = "auto_0123456789abcdef"
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-2") == {"status": "ok", "ontology_mode": "frozen"}
    await c.engine.ingest_archive("space-a", documents=[{"filename": "old.md"}], automatic=False)
    archive_args = c.calls[-1][1]
    assert archive_args["memory_id"] == marker["memory_id"] and "ontology" not in archive_args
    await c.engine.ingest_async("space-a", documents=[{"filename": "new.md"}], options={"ontology": "legal"})
    assert c.calls[-1][1]["memory_id"] == "documentary"
    assert c.calls[-1][1]["ontology"] == "legal"
    assert (await c.engine.archive_ingest_status("space-a", "job-1"))["job"]["status"] == "completed"
    assert c.calls[-1][1]["expected_memory_id"] == marker["memory_id"]
    assert (await c.engine.get_archive_document("space-a", source_path="archive/old.md"))["document"]["document_id"] == "doc-1"
    assert c.calls[-1][1]["memory_id"] == marker["memory_id"]


async def test_archive_job_list_reads_only_pinned_archive_without_provisioning(archive_case):
    c = archive_case
    missing = await c.engine.ingest_list("space-a", archive=True, status="running", limit=10)
    assert missing["reason"] == "archive_not_configured"
    assert not c.calls

    assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "ok"
    marker = await read_archive_pin(c)
    c.calls.clear()
    before = c.storage.snapshot()
    archive = await c.engine.ingest_list("space-a", archive=True, status="running", limit=10)
    assert archive["status"] == "ok" and archive["memory_id"] == marker["memory_id"]
    assert archive["jobs"][0]["current_step"] == "extracting"
    assert c.calls[-1] == ("ingest_job_list", {"memory_id": marker["memory_id"],
                                               "limit": 10, "offset": 0, "status": "running"})
    assert not any(name == "memory_create" for name, _ in c.calls)
    assert c.storage.snapshot() == before

    primary = await c.engine.ingest_list("space-a", status="running", limit=10)
    assert primary["memory_id"] == "documentary"
    assert c.calls[-1][1]["memory_id"] == "documentary"


async def test_archive_model_status_reads_pinned_namespace_and_refuses_changed_incarnation(archive_case):
    c = archive_case
    assert (await c.bridge.archive_index_status("space-a"))["reason"] == "archive_not_configured"
    assert not c.calls
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    marker = await read_archive_pin(c)
    c.calls.clear()
    before = c.storage.snapshot()
    result = await c.bridge.archive_index_status("space-a")
    assert result["embedding_identity"]["configured"]["model"] == "qwen-test"
    assert c.calls[-1] == ("memory_embedding_status", {"memory_id": marker["memory_id"]})
    assert c.storage.snapshot() == before
    assert not any(name == "memory_create" for name, _ in c.calls)
    c.remote[marker["memory_id"]]["created_at"] = "2026-09-17T09:00:00.123456"
    c.calls.clear()
    refused = await c.bridge.archive_index_status("space-a")
    assert refused["reason"] == "archive_destination_changed"
    assert not any(name in {"memory_stats", "memory_embedding_status"} for name, _ in c.calls)


@pytest.mark.parametrize("target", ["embedded", "explicit", "unpinned", "changed", "repinned", "busy"])
async def test_reindex_only_dispatches_to_verified_embedded_archive(archive_case, monkeypatch, target):
    c = archive_case
    if target != "explicit":
        await local_archive_case(c, monkeypatch, binding="embedded")
    if target != "unpinned":
        assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "ok"
        marker = await read_archive_pin(c)
        if target == "changed":
            c.remote[marker["memory_id"]]["created_at"] = "2026-09-17T09:00:00.123456"
    if target in ("repinned", "busy"):
        from live_mem.core.graph_bridge import _reindex_error

        previous = c.client.call_tool.side_effect

        async def call(name, args):
            result = await previous(name, args)
            if target == "repinned" and name == "memory_list":
                meta = await c.storage.get_json("space-a/_meta.json")
                await c.storage.put_json(c.bridge._archive_binding_key("space-a", meta),
                                         {**marker, "initial_preimage_id": "replacement"})
            if target == "busy" and name == "memory_reindex":
                return _reindex_error("namespace_busy")
            return result

        c.client.call_tool.side_effect = call
    c.calls.clear()
    before = c.storage.snapshot()

    result = await c.engine.reindex_archive("space-a")

    if target != "repinned":
        assert c.storage.snapshot() == before
    if target in ("embedded", "busy"):
        assert c.calls == [("memory_list", {}), ("memory_reindex", {"memory_id": marker["memory_id"]})]
        assert result["status"] == ("ok" if target == "embedded" else "error")
        assert result["reason"] == (None if target == "embedded" else "namespace_busy")
    else:
        assert not any(name == "memory_reindex" for name, _ in c.calls)
        assert result["reason"] == {
            "explicit": "unsupported_runtime", "unpinned": "archive_not_configured",
            "changed": "archive_destination_changed", "repinned": "archive_destination_changed",
        }[target]
        assert result["activated"] is False


@pytest.mark.parametrize("paused_tool", ["memory_list", "memory_reindex"])
async def test_reindex_transport_leaves_short_admission_and_archive_scan_unblocked(
        archive_case, monkeypatch, paused_tool):
    from live_mem.config import get_settings
    from live_mem.core import locks
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    from live_mem.core.short_receipts import ShortReceiptService

    c = archive_case
    await local_archive_case(c, monkeypatch, binding="embedded")
    assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "ok"
    lifecycle = locks.LockManager()
    monkeypatch.setattr(locks, "get_lock_manager", lambda: lifecycle)
    settings = get_settings()
    monkeypatch.setattr(settings, "mid_auto_archive", True)
    monkeypatch.setattr(settings, "mid_auto_archive_spaces", ["space-a", "space-b"])
    await c.storage.put("space-a/_mid_archive_pending/a", "")
    await c.storage.put("space-b/_mid_archive_pending/b", "")
    monkeypatch.setattr(c.storage, "list_prefixes", AsyncMock(return_value=["space-a/", "space-b/"]), raising=False)
    worker = MidArchiveProjector(storage=c.storage, long_engine=c.engine, registry=object(), locks=lifecycle)
    monkeypatch.setattr(worker, "_project_record", AsyncMock())

    receipts = ShortReceiptService(SimpleNamespace(authority=None))
    # Use real admission orchestration and lifecycle locks. Storage effects
    # and permission proofs are irrelevant to the scheduling assertion.
    monkeypatch.setattr(receipts, "_authorize", Mock())
    monkeypatch.setattr(receipts, "_route", AsyncMock())
    monkeypatch.setattr(receipts, "_incarnation", AsyncMock(return_value="incarnation"))
    monkeypatch.setattr(receipts, "_bind_response", Mock())
    monkeypatch.setattr(receipts, "_store_admit", AsyncMock(return_value={"outcome": "committed"}))
    entered, release = asyncio.Event(), asyncio.Event()
    previous = c.client.call_tool.side_effect

    async def pause(name, args):
        if name == paused_tool:
            entered.set()
            await release.wait()
        return await previous(name, args)

    c.client.call_tool.side_effect = pause
    rebuild = asyncio.create_task(c.engine.reindex_archive("space-a"))
    try:
        await asyncio.wait_for(entered.wait(), timeout=1)
        receipt, _ = await asyncio.wait_for(asyncio.gather(
            receipts._admit("agent", "space-a", "event", "parsed", "digest"),
            worker.run_once(),
        ), timeout=1)
        assert receipt["outcome"] == "committed"
        assert worker._project_record.await_args_list == [
            call("space-a", "space-a/_mid_archive_pending/a"),
            call("space-b", "space-b/_mid_archive_pending/b"),
        ]
        assert not rebuild.done()
    finally:
        release.set()
        result = await rebuild
    assert result["phase"] == "verified"


async def test_archive_job_list_refuses_changed_archive_incarnation(archive_case):
    c = archive_case
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    marker = await read_archive_pin(c)
    c.remote[marker["memory_id"]]["created_at"] = "2026-09-17T09:00:00.123456"
    c.calls.clear()
    result = await c.engine.ingest_list("space-a", archive=True)
    assert result["status"] == "error" and result["reason"] == "archive_destination_changed"
    assert not any(name == "ingest_job_list" for name, _ in c.calls)


async def test_archive_job_list_reports_graph_read_failure_without_primary_fallback(archive_case):
    c = archive_case
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    original = c.client.call_tool.side_effect

    async def fail_list(name, arguments):
        if name == "ingest_job_list":
            raise ConnectionError("synthetic archive outage")
        return await original(name, arguments)

    c.client.call_tool.side_effect = fail_list
    c.calls.clear()
    result = await c.engine.ingest_list("space-a", archive=True, status="running", limit=10)
    assert result["status"] == "error" and result["reason"] == "archive_unavailable"
    assert not any(args.get("memory_id") == "documentary" for name, args in c.calls
                   if name == "ingest_job_list")


@pytest.mark.parametrize("change", ["parent", "url", "space", "remote", "missing", "ontology"])
async def test_archive_refuses_changed_destination_before_content(archive_case, change):
    c = archive_case
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    meta = await c.storage.get_json("space-a/_meta.json")
    archive_id = (await read_archive_pin(c))["memory_id"]
    if change == "parent":
        meta["graph_memory"]["memory_id"] = "other-parent"
    elif change == "url":
        meta["graph_memory"]["url"] = "https://other.example.com/mcp"
    elif change == "space":
        meta["created_at"] = "2026-09-17T08:00:00+00:00"
    elif change == "remote":
        c.remote[archive_id]["created_at"] = "2026-09-17T09:00:00"
    elif change == "missing":
        del c.remote[archive_id]
    else:
        c.remote[archive_id]["ontology"] = "auto_cloud"
    await c.storage.put_json("space-a/_meta.json", meta)
    c.calls.clear()
    if change in {"remote", "missing", "ontology"}:
        result = await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
        assert result["reason"] == "archive_destination_changed"
    else:
        # A different scope has no pin yet. Existing pending records reject
        # this change via their own binding hash; a read must not create it.
        result = await c.engine.get_archive_document("space-a", source_path="old.md")
        assert result["reason"] == "archive_not_configured"
    result = await c.engine.ingest_archive("space-a", documents=[{}], automatic=True)
    assert result["status"] == "error"
    assert not any(name in {"memory_create", "memory_ingest_batch_async"} for name, _ in c.calls)


async def test_archive_read_without_marker_never_provisions(archive_case):
    c = archive_case
    before = c.storage.snapshot()
    for response in (await c.engine.get_archive_document("space-a", source_path="archive/old.md"),
                     await c.engine.archive_ingest_status("space-a", "job-1")):
        assert response["status"] == "error"
        assert response["reason"] == "archive_not_configured"
    assert c.calls == [] and c.storage.snapshot() == before


async def test_reconnect_same_parent_preserves_archive_marker(archive_case):
    c = archive_case
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    before = (await read_archive_pin(c))
    result = await c.bridge._connect_locked("space-a", "https://graph.example.com/mcp", "rotated", "documentary", "legal")
    assert result["status"] == "connected"
    after = (await c.storage.get_json("space-a/_meta.json"))["graph_memory"]
    assert await read_archive_pin(c) == before
    assert "mid_archive" not in after
    assert after["token"] == "rotated" and after["ontology"] == "legal"


async def test_archive_refuses_unverified_marker_write(archive_case, monkeypatch):
    c = archive_case
    monkeypatch.setattr(c.storage, "put_json", AsyncMock())
    result = await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    assert result["status"] == "error"
    assert not any(name in {"memory_create", "memory_ingest_batch_async"} for name, _ in c.calls)


async def test_archive_reuses_shell_after_remote_pin_write_failure(archive_case, monkeypatch):
    c = archive_case
    real_put = c.storage.put_json

    async def fail_remote_pin(key, value):
        if "/_mid_archive_bindings/" in key and value.get("remote_created_at"):
            raise OSError("storage unavailable")
        await real_put(key, value)

    monkeypatch.setattr(c.storage, "put_json", fail_remote_pin)
    assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "error"
    assert (await c.engine.ingest_archive("space-a", documents=[{}], automatic=True))["status"] == "error"
    assert not any(name == "memory_ingest_batch_async" for name, _ in c.calls)
    monkeypatch.setattr(c.storage, "put_json", real_put)
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1") == {"status": "ok", "ontology_mode": "auto"}
    assert len([call for call in c.calls if call[0] == "memory_create"]) == 1


async def test_archive_bootstraps_embedded_parent_without_duplicating_secret(unbound_ingest_bridge):
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL

    c = unbound_ingest_bridge
    remote = {}

    async def call_tool(name, arguments):
        if name == "system_health":
            return {"status": "healthy"}
        if name == "memory_list":
            return {"status": "ok", "memories": list(remote.values())}
        if name == "memory_create":
            if arguments["memory_id"] != derive_memory_id("test-space"):
                meta = await c.storage.get_json("test-space/_meta.json")
                assert (await storage_pin(c.storage, arguments["memory_id"], "test-space"))["memory_id"] == arguments["memory_id"]
            remote[arguments["memory_id"]] = {
                "id": arguments["memory_id"], "created_at": "2026-09-16T09:00:00", "ontology": "general",
            }
            return {"status": "created"}
        raise AssertionError(name)

    c.client.call_tool.side_effect = call_tool
    assert await c.bridge.prepare_archive_ingest("test-space", preimage_id="capture-1") == {"status": "ok", "ontology_mode": "auto"}
    meta = await c.storage.get_json("test-space/_meta.json")
    assert len(remote) == 2
    assert meta["graph_memory"]["memory_id"] == derive_memory_id("test-space")
    assert meta["graph_memory"]["token"] == EMBEDDED_TOKEN_SENTINEL
    assert "live-test-secret" not in c.storage.objects["test-space/_meta.json"]


async def test_archive_failed_listing_never_creates_a_namespace(archive_case):
    c = archive_case
    c.client.call_tool.side_effect = None
    c.client.call_tool.return_value = {"status": "error", "message": "forbidden"}
    assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["reason"] == "archive_unavailable"
    assert [call.args[0] for call in c.client.call_tool.await_args_list] == ["memory_list"]


@pytest.mark.parametrize("loss", ["disconnect_reconnect", "restore"])
async def test_archive_readopts_frozen_namespace_after_marker_loss(archive_case, loss):
    c = archive_case
    before_archive = await c.storage.get_json("space-a/_meta.json")
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    original = (await read_archive_pin(c))
    c.remote[original["memory_id"]]["ontology"] = "auto_0123456789abcdef"
    if loss == "disconnect_reconnect":
        assert (await c.bridge.disconnect("space-a"))["status"] == "disconnected"
        assert (await c.bridge._connect_locked("space-a", "https://graph.example.com/mcp",
                                               "rotated", "documentary", "cloud"))["status"] == "connected"
    else:
        await c.storage.put_json("space-a/_meta.json", before_archive)
    # Unlike ordinary disconnect/metadata restore, actual loss of derived
    # local state requires re-adoption of the surviving frozen namespace.
    c.storage.objects.pop(f"space-a/_mid_archive_bindings/{original['memory_id']}.json")
    c.calls.clear()
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-2") == {
        "status": "ok", "ontology_mode": "frozen"}
    marker = (await read_archive_pin(c))
    assert marker["memory_id"] == original["memory_id"]
    assert marker["remote_created_at"] == original["remote_created_at"]
    assert (await c.engine.get_archive_document("space-a", source_path="old.md"))["status"] == "ok"
    assert not any(name in {"memory_create", "memory_ingest_batch_async"} for name, _ in c.calls)


@pytest.mark.parametrize("ontology", ["general", "cloud", "auto_cloud"])
async def test_archive_unknown_existing_namespace_never_leaves_half_marker(archive_case, ontology):
    c = archive_case
    before = await c.storage.get_json("space-a/_meta.json")
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    marker = (await read_archive_pin(c))
    c.remote[marker["memory_id"]]["ontology"] = ontology
    await c.storage.put_json("space-a/_meta.json", before)
    c.storage.objects.pop(f"space-a/_mid_archive_bindings/{marker['memory_id']}.json")
    c.calls.clear()
    result = await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-2")
    assert result["reason"] == "archive_destination_changed"
    assert await c.storage.get_json("space-a/_meta.json") == before
    assert await read_archive_pin(c) is None
    assert not any(name in {"memory_create", "memory_ingest_batch_async"} for name, _ in c.calls)


async def test_archive_counter_updates_during_meta_reads_do_not_change_destination(archive_case, monkeypatch):
    c = archive_case
    get_json = c.storage.get_json

    async def concurrent_push_count(key):
        value = await get_json(key)
        if key == "space-a/_meta.json":
            value["graph_memory"]["push_count"] = value["graph_memory"].get("push_count", 0) + 1
            await c.storage.put_json(key, value)
        return value

    monkeypatch.setattr(c.storage, "get_json", concurrent_push_count)
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1") == {"status": "ok", "ontology_mode": "auto"}
    meta = await get_json("space-a/_meta.json")
    assert meta["graph_memory"]["push_count"] > 1
    assert (await read_archive_pin(c))["remote_created_at"]
    assert (await c.engine.get_archive_document("space-a", source_path="old.md"))["status"] == "ok"


@pytest.mark.parametrize("change", ["memory_id", "url", "created_at"])
async def test_archive_identity_change_between_context_reads_is_still_refused(archive_case, monkeypatch, change):
    c = archive_case
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    get_json, reads = c.storage.get_json, 0

    async def change_destination(key):
        nonlocal reads
        value = await get_json(key)
        if key == "space-a/_meta.json":
            reads += 1
            if reads == 2:
                if change == "created_at":
                    value[change] = "2026-09-17T08:00:00+00:00"
                else:
                    value["graph_memory"][change] = {"memory_id": "changed", "url": "https://other.example.com/mcp"}[change]
                await c.storage.put_json(key, value)
        return value

    c.calls.clear()
    monkeypatch.setattr(c.storage, "get_json", change_destination)
    assert (await c.engine.get_archive_document("space-a", source_path="old.md"))["status"] == "error"
    assert c.calls == []


@pytest.mark.parametrize("name", [None, 42, {}, "", "general", "auto_cloud", "auto_0123456789abcdef",
                                  "auto_0123456789abcde", "auto_0123456789abcdef0", "auto_0123456789ABCDEF",
                                  "auto_0123456789abcdef\n"])
def test_archive_frozen_name_agrees_with_graph_catalogue_contract(name):
    from mcp_memory.core.ontology import is_automatic_ontology_name

    assert GraphBridgeService._archive_frozen({"ontology": name}) == is_automatic_ontology_name(name)


@pytest.mark.parametrize("frozen", [False, True])
async def test_real_push_cannot_erase_archive_prepared_after_its_metadata_read(archive_case, frozen):
    c = archive_case
    await c.storage.put("space-a/bank/systemPatterns.md", "Documentary patterns")
    original_call = c.client.call_tool.side_effect
    pinned = None

    async def call_tool(name, arguments):
        if name == "document_list":
            return {"status": "ok", "documents": []}
        return await original_call(name, arguments)

    async def batch(calls):
        nonlocal pinned
        assert calls and calls[0][0] == "memory_ingest"
        assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1") == {
            "status": "ok", "ontology_mode": "auto"}
        _, _, pinned, err = await c.bridge._archive_context("space-a")
        assert err is None
        if frozen:
            c.remote[pinned["memory_id"]]["ontology"] = "auto_0123456789abcdef"
        return [{"status": "ok"} for _ in calls]

    c.client.call_tool.side_effect = call_tool
    c.client.call_tools_batch = AsyncMock(side_effect=batch)
    result = await c.engine.push("space-a")
    assert result["status"] == "ok" and result["pushed"] == 1
    assert await storage_pin(c.storage, pinned["memory_id"]) == pinned
    assert (await c.engine.get_archive_document("space-a", source_path="old.md"))["status"] == "ok"
    expected = "frozen" if frozen else "auto"
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1") == {"status": "ok", "ontology_mode": expected}


@pytest.mark.parametrize("frozen", [False, True])
@pytest.mark.parametrize("operation", ["reconnect", "restore_meta"])
async def test_archive_pin_survives_lifecycle_and_is_readable_before_worker(archive_case, frozen, operation):
    c = archive_case
    original_meta = await c.storage.get_json("space-a/_meta.json")
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    _, _, original_pin, err = await c.bridge._archive_context("space-a")
    assert err is None
    if frozen:
        c.remote[original_pin["memory_id"]]["ontology"] = "auto_0123456789abcdef"
    if operation == "reconnect":
        assert (await c.bridge.disconnect("space-a"))["status"] == "disconnected"
        assert (await c.bridge._connect_locked("space-a", "https://graph.example.com/mcp",
                                               "rotated", "documentary", "cloud"))["status"] == "connected"
    else:
        await c.storage.put_json("space-a/_meta.json", original_meta)
    c.calls.clear()
    client, archive_id, err = await c.bridge._optional_archive_reader("space-a")
    assert err is None and client is not None and archive_id == original_pin["memory_id"]
    original_call = c.client.call_tool.side_effect

    async def list_documents(name, args):
        if name == "document_list":
            c.calls.append((name, deepcopy(args)))
            return {"status": "ok", "documents": [], "total_count": 0}
        return await original_call(name, args)

    c.client.call_tool.side_effect = list_documents
    assert (await c.engine.list_documents("space-a"))["status"] == "ok"
    assert {args["memory_id"] for name, args in c.calls if name == "document_list"} == {
        "documentary", original_pin["memory_id"]}
    assert (await c.engine.get_archive_document("space-a", source_path="old.md"))["status"] == "ok"
    assert await storage_pin(c.storage, original_pin["memory_id"]) == original_pin
    assert not any(name in {"memory_create", "memory_ingest_batch_async"} for name, _ in c.calls)
    if not frozen:
        assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-2"))["reason"] == "initial_capture_pending"
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1") == {
        "status": "ok", "ontology_mode": "frozen" if frozen else "auto"}


async def test_new_parent_has_its_own_pin_and_return_to_old_parent_resumes_it(archive_case):
    c = archive_case
    await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    first = await read_archive_pin(c)
    c.remote["another-parent"] = {"id": "another-parent", "ontology": "cloud", "created_at": "2026-09-17T09:00:00"}
    assert (await c.bridge._connect_locked("space-a", "https://graph.example.com/mcp",
                                           "rotated", "another-parent", "cloud"))["status"] == "connected"
    assert await c.bridge._optional_archive_reader("space-a") == (None, None, None)
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-2") == {"status": "ok", "ontology_mode": "auto"}
    second = await read_archive_pin(c)
    assert second["memory_id"] != first["memory_id"] and second["initial_preimage_id"] == "capture-2"
    assert (await c.bridge._connect_locked("space-a", "https://graph.example.com/mcp",
                                           "rotated", "documentary", "cloud"))["status"] == "connected"
    assert await read_archive_pin(c) == first
    assert (await c.bridge._optional_archive_reader("space-a"))[1] == first["memory_id"]
    assert await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1") == {"status": "ok", "ontology_mode": "auto"}
    assert await storage_pin(c.storage, second["memory_id"]) == second


async def test_archive_pin_write_refuses_a_concurrently_changed_pin(archive_case):
    c = archive_case
    original_call = c.client.call_tool.side_effect
    meta = await c.storage.get_json("space-a/_meta.json")
    key = c.bridge._archive_binding_key("space-a", meta)
    conflicting = {"memory_id": c.bridge._archive_memory_id("space-a", meta), "initial_preimage_id": "other-capture"}

    async def change_pin(name, args):
        if name == "memory_list":
            await c.storage.put_json(key, conflicting)
        return await original_call(name, args)

    c.client.call_tool.side_effect = change_pin
    assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "error"
    assert await c.storage.get_json(key) == conflicting
    assert not any(name in {"memory_create", "memory_ingest_batch_async"} for name, _ in c.calls)


@pytest.mark.skipif(not __import__('os').getenv('HIVEMIND_TEST_NEO4J_URI'), reason='isolated Neo4j fixture required')
async def test_status_latency_on_large_isolated_archive(archive_case, monkeypatch):
    """Local before/after witness: real Neo4j, in-process Core/Graph transport."""
    import os
    import time
    from contextlib import asynccontextmanager
    from neo4j import AsyncGraphDatabase
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core.graph import GraphService

    from uuid import uuid4
    c = archive_case
    archive_suffix = uuid4().hex
    monkeypatch.setattr(c.bridge, '_archive_memory_id', lambda *args: 'mid_' + archive_suffix)
    await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1')
    archive_id = (await read_archive_pin(c))['memory_id']
    driver = AsyncGraphDatabase.driver(os.environ['HIVEMIND_TEST_NEO4J_URI'], auth=None)
    service = GraphService.__new__(GraphService)
    legacy = False
    @asynccontextmanager
    async def session():
        async with driver.session() as raw:
            class Proxy:
                async def run(self, query, **kwargs):
                    if legacy and 'MATCH (m:Memory' in query:
                        before_query = query
                        query = query.replace('WITH m, count(DISTINCT d) as doc_count\n                OPTIONAL MATCH (e:Entity {memory_id: $memory_id})\n                WITH m, doc_count, count(DISTINCT e) as entity_count',
                                              'OPTIONAL MATCH (e:Entity {memory_id: $memory_id})\n                WITH m, count(DISTINCT d) as doc_count, count(DISTINCT e) as entity_count')
                        assert query != before_query
                    return await raw.run(query, **kwargs)
            yield Proxy()
    service.session = session
    original = c.client.call_tool.side_effect
    async def call(name, args):
        if name == 'memory_stats':
            stats = await service.get_memory_stats(args['memory_id'])
            return {'status': 'ok', 'document_count': stats.document_count,
                    'entity_count': stats.entity_count, 'relation_count': stats.relation_count,
                    'entity_types': stats.entity_types, 'top_entities': stats.top_entities,
                    'embedding_collection': {'state': 'missing'}, 'embedding_identity': None}
        if name == 'document_list':
            return {'status': 'ok', 'documents': []}
        return await original(name, args)
    async def batch(calls):
        return [await c.client.call_tool(name, args) for name, args in calls]
    c.client.call_tool.side_effect = call
    monkeypatch.setattr(c.client, 'call_tools_batch', AsyncMock(side_effect=batch), raising=False)
    current = c.bridge.archive_index_status
    async def old_archive_status(space_id):
        client, memory_id, err = await c.bridge._resolve_archive_read_client_and_memory(space_id)
        if err:
            return err
        stats = await client.call_tool('memory_stats', {'memory_id': memory_id})
        return {'status': 'ok', 'embedding_collection': stats['embedding_collection'],
                'embedding_identity': stats['embedding_identity']}
    try:
        async with driver.session() as db:
            await (await db.run('CREATE (:Memory {id:$id})', id=archive_id)).consume()
            await (await db.run('UNWIND range(1,120) AS i CREATE (:Document {memory_id:$id, id:i})', id=archive_id)).consume()
            await (await db.run("UNWIND range(1,10000) AS i CREATE (:Entity {memory_id:$id, id:i, name:toString(i), type:'A', mention_count:i})", id=archive_id)).consume()
        legacy = True
        monkeypatch.setattr(c.bridge, 'archive_index_status', old_archive_status)
        before = []
        for _ in range(3):
            start = time.perf_counter()
            result = await c.engine.status('space-a')
            before.append(round((time.perf_counter() - start) * 1000))
            assert result['status'] == 'ok'
        legacy = False
        monkeypatch.setattr(c.bridge, 'archive_index_status', current)
        after = []
        for _ in range(3):
            start = time.perf_counter()
            result = await c.engine.status('space-a')
            after.append(round((time.perf_counter() - start) * 1000))
            assert result['status'] == 'ok'
        print(f'1861 graph_status ms before={before} after={after}; archive 120 docs, 10000 entities; isolated Neo4j and fake transport/Qdrant')
    finally:
        await driver.close()


async def test_operator_archive_health_is_bound_to_pin_and_returns_no_content(archive_case, monkeypatch):
    from live_mem.auth.context import graph_session_caller
    from live_mem.core import operator_health
    from live_mem.core.memory_id import derive_memory_id

    c = archive_case
    await local_archive_case(c, monkeypatch, binding='embedded')
    meta = await c.storage.get_json('space-a/_meta.json')
    meta['graph_memory']['memory_id'] = derive_memory_id('space-a')
    await c.storage.put_json('space-a/_meta.json', meta)
    assert (await c.engine.prepare_archive_ingest('space-a', preimage_id='capture-1'))['status'] == 'ok'
    marker = await read_archive_pin(c)
    monkeypatch.setattr(operator_health, 'get_graph_bridge', lambda: c.bridge)
    runtime = SimpleNamespace(storage=c.storage, _personal_long_url=meta['graph_memory']['url'])
    space = dict(space_id='space-a', created_at=meta['created_at'], _can_rebuild=True,
                 settings={'maintenance': {'paused': False}})
    caller = {'user_id': 'actor', 'session_id': 'session', 'binding_id': None}
    inventory = dict(c.remote[marker['memory_id']], documents=2, archive_bytes=80, last_status='error',
        last_reason='source_object_mismatch', last_at='2026-09-16T10:00:00+00:00', description='MUST-NOT-LEAK')
    state = {'state': 'reindex_required', 'reason': 'static_profile_mismatch'}

    async def rpc(name, args):
        assert name == 'memory_embedding_status' and args == {'memory_id': marker['memory_id']}
        assert graph_session_caller() == dict(caller, space_id='space-a', memory_id=marker['memory_id'],
                                             operation='operator_archive_health', level='read')
        return {'status': 'ok', 'inventory': inventory, 'embedding_collection': state}
    c.client.call_tool.side_effect = rpc
    from live_mem.core import operational_observers as observers
    graph = observers.LongView('known', None, 0, 'fresh', None)
    async def observed(_):
        return graph, observers.LaneView(False, 0, 'fresh', None)
    monkeypatch.setattr(observers, 'observed', observed)
    result = await operator_health.inspect_space(runtime, space, caller)
    assert result['complete']
    assert result['incidents'] == [dict(kind='rebuild_failed', since=inventory['last_at'],
                                         reason='source_object_mismatch', rebuild=True, inspect_first=True)]
    assert result['index']['archive_bytes'] == 80 and 'MUST-NOT-LEAK' not in str(result)
    state.clear()
    state.update(state='ready', points_count=123, profile_fingerprint='a' * 64)
    result = await operator_health.inspect_space(runtime, space, caller)
    assert result['incidents'] == [] and result['index']['points_count'] == 123
    assert result['complete']
    # The background LONG count does not apply to a personal space. The
    # operator still sees the verified archive's aggregate size and health.
    graph = observers.LongView('unavailable', 'unobservable', None, 'fresh', None)
    personal = dict(space, kind='personal', _can_rebuild=False)
    tenant = [personal]
    await operator_health.enrich(runtime, tenant, caller)
    assert personal['health']['complete'] and personal['health']['incidents'] == []
    assert personal['health']['graph_probe'] == 'not_applicable'
    assert personal['health']['index']['points_count'] == 123
    graph = observers.LongView('unavailable', 'timeout', None, 'fresh', None)
    result = await operator_health.inspect_space(runtime, space, caller)
    assert result['incidents'] == [{'kind': 'graph_unavailable', 'reason': 'timeout'}]
    graph = observers.LongView('unavailable', 'timeout', None, 'stale', None)
    result = await operator_health.inspect_space(runtime, space, caller)
    assert not result['complete'] and result['incidents'] == []
    from live_mem.core.mid_archive import WARN_AFTER_FAILURES, prepare_mid_archive
    import hashlib
    capture = 'space-a/2026-10-27T06-41-43-' + 'b' * 32
    await c.storage.put('_backups/' + capture + '/bank/note.md', 'x')
    key = await prepare_mid_archive(c.storage, space_id='space-a', preimage_id=capture,
        documents=[dict(bank_path='note.md', sha256=hashlib.sha256(b'x').hexdigest(), size_bytes=1)])
    record = await c.storage.get_json(key)
    graph = observers.LongView('known', None, 0, 'fresh', None)
    for code, failures, expected in [('projection_unavailable', 1, False), ('inference_rate_limited', 1, False),
                                      ('projection_unavailable', WARN_AFTER_FAILURES, True), ('route_refused', 1, True)]:
        await c.storage.put_json(key, dict(record, error=code, failures=failures))
        health = await operator_health.inspect_space(runtime, space, caller)
        assert health['complete']
        assert health['incidents'] == ([dict(kind='capture_blocked', reason=code,
                                              since=record['created_at'])] if expected else [])
    c.storage.objects.pop(key)
    from live_mem.core.control_errors import ControlError
    with pytest.raises(ControlError, match='control_conflict'):
        await operator_health.pinned_index(runtime, space, caller, rebuild=True)
    state.clear()
    state.update(state='reindex_required', reason='static_profile_mismatch')
    dispatch = AsyncMock(return_value={'activated': True})
    async def dispatch_bound(config, memory):
        assert memory == marker['memory_id']
        assert graph_session_caller()['operation'] == 'operator_archive_rebuild'
        assert graph_session_caller()['level'] == 'manage'
        return await dispatch(config, memory)
    monkeypatch.setattr(c.bridge, '_dispatch_reindex', dispatch_bound)
    assert await operator_health.pinned_index(runtime, space, caller, rebuild=True) == {'activated': True}
    async def replace_pin(name, args):
        reply = await rpc(name, args)
        await c.storage.put_json(c.bridge._archive_binding_key('space-a', meta), dict(marker, initial_preimage_id='new'))
        return reply
    c.client.call_tool.side_effect = replace_pin
    with pytest.raises(ControlError, match='control_conflict'):
        await operator_health.pinned_index(runtime, space, caller, rebuild=True)
    dispatch.assert_awaited_once()
    await c.storage.put_json(c.bridge._archive_binding_key('space-a', meta), marker)
    c.client.call_tool.side_effect = rpc
    inventory['created_at'] = '2026-09-18T08:00:00'
    result = await operator_health.inspect_space(runtime, space, caller)
    assert not result['complete'] and result['incidents'] == [{'kind': 'index_unavailable'}]


@pytest.mark.skipif(not __import__('os').getenv('HIVEMIND_TEST_NEO4J_URI'), reason='isolated Neo4j fixture required')
async def test_archive_health_observes_only_the_latest_attempt_on_this_incarnation(monkeypatch):
    import os
    from uuid import uuid4
    from neo4j import AsyncGraphDatabase
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core.graph import GraphService

    driver = AsyncGraphDatabase.driver(os.environ['HIVEMIND_TEST_NEO4J_URI'], auth=None)
    graph = GraphService.__new__(GraphService)
    graph.session = driver.session
    memory = 'mid_' + uuid4().hex
    created, first, second, finished, late = [f'2026-11-22T10:00:0{i}+00:00' for i in range(5)]
    try:
        async with driver.session() as db:
            await (await db.run('CREATE (:Memory {id:$id, ontology:"general", created_at:datetime($created)}), '
                                '(:Document {memory_id:$id, size_bytes:7}), (:Document {memory_id:$id, size_bytes:9})',
                                id=memory, created=created)).consume()
        assert await graph.archive_health(memory + '-absent') is None
        await graph.observe_rebuild_result(memory, second, finished, 'ok', None)
        await graph.observe_rebuild_result(memory, first, late, 'error', 'source_object_mismatch')
        observed = await graph.archive_health(memory)
        assert (observed['archive_bytes'], observed['documents'], observed['created_at']) == (16, 2, created)
        assert (observed['last_status'], observed['last_at'], observed['last_reason']) == ('ok', finished, None)
        async with driver.session() as db:
            await (await db.run('MATCH (m:Memory {id:$id}) DELETE m', id=memory)).consume()
            await (await db.run('CREATE (:Memory {id:$id, created_at:datetime($next)})', id=memory, next=late)).consume()
        await graph.observe_rebuild_result(memory, second, late, 'error', 'source_object_mismatch')
        assert (await graph.archive_health(memory))['last_status'] is None
    finally:
        async with driver.session() as db:
            await (await db.run('MATCH (n) WHERE (n:Memory AND n.id=$id) OR (n:Document AND n.memory_id=$id) '
                                'DELETE n', id=memory)).consume()
        await driver.close()


@pytest.mark.parametrize("manage", [False, True])
async def test_browser_retry_session_proves_pinned_job_read(archive_case, monkeypatch, manage):
    from uuid import uuid4
    from live_mem.auth import context
    from live_mem.core import auth_runtime, auth_maintenance, graph_bridge
    from live_mem.core.engines import EngineRegistry
    from live_mem.core.locks import LockManager
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.core.mid_archive_projection import MidArchiveProjector

    c = archive_case
    await local_archive_case(c, monkeypatch, binding="embedded")
    primary = derive_memory_id("space-a")
    meta = await c.storage.get_json("space-a/_meta.json")
    meta["graph_memory"]["memory_id"] = primary
    await c.storage.put_json("space-a/_meta.json", meta)
    c.remote[primary] = {**c.remote.pop("documentary"), "id": primary}
    capture, key, pin, record, _ = await prepare_recorded_job(c, 2, "old-job")
    record.update(error="projection_unavailable", failures=3, next_attempt_at=1)
    await c.storage.put_json(key, record)
    before = c.storage.snapshot()
    worker = MidArchiveProjector(storage=c.storage, long_engine=c.engine,
        registry=EngineRegistry(storage=c.storage), locks=LockManager())
    caller = dict(session_id=str(uuid4()), user_id=str(uuid4()), binding_id=str(uuid4()))
    info = dict(caller, type="auth17", mode="browser")
    # No Mesh binding or archive-policy override on this DirectLocal space.
    authority = SimpleNamespace(read=Mock(return_value=False))
    runtime = SimpleNamespace(authority=authority, state="ready", native_route_ready=True,
                              authority_snapshot=lambda: SimpleNamespace(tables={"spaces": []}),
                              mid=SimpleNamespace(authorize=AsyncMock(), facade=AsyncMock(return_value=c.storage)))
    monkeypatch.setattr(auth_runtime, "get_auth_runtime", lambda: runtime)
    monkeypatch.setattr(context, "get_effective_token_info", lambda: info)
    rights = {"read", "write", "manage"} if manage else {"read", "write"}
    monkeypatch.setattr(auth_maintenance, "read_authority", AsyncMock(return_value=rights))
    embedded = graph_bridge.GraphMemoryClient("https://GRAPH.EXAMPLE.COM", "test-secret")
    header = "X-Hivemind-Auth17-Session-Caller"
    seen = []
    previous = c.client.call_tool.side_effect

    async def transport(name, args):
        seen.append((name, args, embedded._headers.get(header)))
        if name == "ingest_job_status":
            return {"status": "not_found"}
        return await previous(name, args)

    c.client.call_tool.side_effect = transport
    read_job = c.engine.archive_ingest_status

    async def check_missing_job(*args):
        job = await read_job(*args)
        assert job["status"] == "not_found"
        return job

    monkeypatch.setattr(c.engine, "archive_ingest_status", check_missing_job)
    result = await auth_maintenance.call(
        worker.retry_capture, "mid_archive_retry", "space-a", ("space-a", capture), {},
    )
    assert context.graph_session_caller() is None and header not in embedded._headers
    if not manage:
        assert result["status"] == "error" and not seen
        runtime.mid.authorize.assert_not_awaited()
        runtime.mid.facade.assert_not_awaited()
        assert c.storage.snapshot() == before
        return
    runtime.mid.authorize.assert_awaited_once()
    runtime.mid.facade.assert_awaited_once_with(*runtime.mid.authorize.await_args.args)
    assert result["outcome"] == "accepted" and result["resumed"] is True
    scheduled = await c.storage.get_json(key)
    assert scheduled["error"] is None and scheduled["failures"] == scheduled["next_attempt_at"] == 0
    assert scheduled["jobs"] == record["jobs"] and not scheduled.get("completed")
    assert not any(name in ("memory_create", "memory_ingest_batch_async") for name, _, _ in seen)
    assert ("memory_embedding_status", {"memory_id": pin["memory_id"]}) in [row[:2] for row in seen]
    assert seen[-1][:2] == ("ingest_job_status", {"job_id": "old-job", "expected_memory_id": pin["memory_id"]})
    for _, _, proof in seen:
        assert proof and json.loads(proof) == dict(caller, space_id="space-a", memory_id=primary)
