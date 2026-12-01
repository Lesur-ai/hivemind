"""Focused immutable creation contract, without services or inference."""
import hashlib
from unittest.mock import AsyncMock, patch

import pytest

from live_mem.core.ontology_setup import OntologySetup, prepare_ontology_setup
from live_mem.core.models import SpaceMeta, meta_shared_projection

YAML = 'name: private-model\nversion: "1"\ndescription: Synthetic private model\nentity_types:\n  - name: Person\n    description: A person\nrelation_types:\n  - name: KNOWS\n    description: A connection\n'


@pytest.mark.asyncio
async def test_creation_default_is_automatic_without_graph_io():
    with patch('live_mem.core.engines.get_engine_registry') as registry:
        setup = await prepare_ontology_setup('auto', None)
    assert setup.mode == 'automatic'
    registry.assert_not_called()
    assert 'ontology_setup' not in meta_shared_projection({'ontology_setup': setup.model_dump()})

@pytest.mark.asyncio
async def test_chosen_definition_is_validated_and_retained_at_creation():
    engine = AsyncMock()
    engine.get_ontology.return_value = {'status': 'ok', 'content': YAML}
    engine.validate_ontology.return_value = {'status': 'ok', 'valid': True, 'name': 'private-model', 'yaml_content': YAML}
    with patch('live_mem.core.engines.get_engine_registry') as registry:
        registry.return_value.long_engine.return_value = engine
        setup = await prepare_ontology_setup('private-model', None)
    assert setup.content == YAML
    assert setup.sha256 == hashlib.sha256(YAML.encode()).hexdigest()
    meta = SpaceMeta(space_id='new', description='', owner='', created_at='now', ontology_setup=setup)
    assert SpaceMeta(**meta.model_dump()).ontology_setup == setup

@pytest.mark.asyncio
async def test_invalid_definition_never_becomes_a_setup():
    engine = AsyncMock()
    engine.validate_ontology.return_value = {'status': 'ok', 'valid': False, 'errors': ['invalid YAML']}
    with patch('live_mem.core.engines.get_engine_registry') as registry:
        registry.return_value.long_engine.return_value = engine
        with pytest.raises(ValueError, match='invalid YAML'):
            await prepare_ontology_setup('auto', 'invalid')

def test_corrupt_chosen_snapshot_cannot_fall_back_to_mutable_library():
    with pytest.raises(ValueError):
        OntologySetup(mode='named', name='private-model', content=YAML, sha256='bad')

from contextlib import ExitStack
import base64
import json
from types import SimpleNamespace
from tests.test_automatic_ontology_state import graph_env as persistent_graph, CREATED
from tests.test_lm2_11_access_roles import wired, _token, _seed_store
from tests.test_long_auto_bind import FakeStorage, _bridge, _settings, _patches, _META, _SPACE


@pytest.mark.asyncio
async def test_empty_corpus_choice_round_trips_then_refuses_retained_content(persistent_graph):
    from mcp_memory.core.ontology_selection import selection_status, set_empty_ontology
    from mcp_memory.core.maintenance import get_maintenance_coordinator
    graph, backend, _ = persistent_graph
    from neo4j.time import DateTime
    backend.node.update(name='test', created_at=DateTime.from_native(CREATED))
    vectors = SimpleNamespace(get_collection_info=AsyncMock(return_value={'state': 'missing'}))
    queue = SimpleNamespace(is_idle_for_memory=AsyncMock(return_value=True))
    status = await selection_status(graph, vectors, queue, 'test')
    assert status['usage'] == 'empty' and status['can_change'] is True
    result = await set_empty_ontology(graph, vectors, queue, 'test',
        expected_selection=status['selection_etag'], mode='named', content=YAML)
    assert result['status'] == 'ok'
    for query, _ in backend.queries:
        if ' AS empty' in query:
            assert 'MATCH (n)' not in query and 'MATCH ()-[r]->()' not in query
            for label in ('Document', 'Entity', 'TemporalOccurrence'):
                assert f'NOT EXISTS {{ MATCH (:{label} {{memory_id: $memory_id}})' in query
    memory = await graph.get_memory('test')
    from mcp_memory.core.ontology_setup import chosen_definition
    assert chosen_definition(memory) == YAML
    exported = await graph.export_memory_data('test')
    assert exported['memory']['ontology_setup_yaml'] == YAML
    current = await selection_status(graph, vectors, queue, 'test')
    assert current['selection_etag'] != status['selection_etag']
    stale = await set_empty_ontology(graph, vectors, queue, 'test',
        expected_selection=status['selection_etag'], mode='automatic', content=None)
    assert stale['code'] == 'ontology_selection_changed'
    backend.documents = 1
    used = await selection_status(graph, vectors, queue, 'test')
    assert used['usage'] == 'used' and used['can_change'] is False
    refused = await set_empty_ontology(graph, vectors, queue, 'test',
        expected_selection=current['selection_etag'], mode='automatic', content=None)
    assert refused['code'] == 'ontology_in_use'
    assert chosen_definition(await graph.get_memory('test')) == YAML
    async with get_maintenance_coordinator().ordinary('test'):
        busy = await set_empty_ontology(graph, vectors, queue, 'test',
            expected_selection=current['selection_etag'], mode='automatic', content=None)
    assert busy['code'] == 'ontology_busy'


@pytest.mark.asyncio
async def test_empty_selection_refuses_queue_vectors_and_unverifiable_state(persistent_graph):
    from mcp_memory.core.ontology_selection import selection_status, set_empty_ontology
    graph, backend, _ = persistent_graph
    vectors = SimpleNamespace(get_collection_info=AsyncMock(return_value={'state': 'missing'}))
    queue = SimpleNamespace(is_idle_for_memory=AsyncMock(return_value=True))
    choice = await selection_status(graph, vectors, queue, 'test')
    for vector_state, idle, expected_code in [
        ({'state': 'ready', 'points_count': 1}, True, 'ontology_in_use'),
        ({'state': 'unavailable'}, True, 'ontology_usage_unavailable'),
        ({'state': 'missing'}, False, 'ontology_busy'),
    ]:
        vectors.get_collection_info.return_value = vector_state
        queue.is_idle_for_memory.return_value = idle
        before = dict(backend.node)
        result = await set_empty_ontology(graph, vectors, queue, 'test',
            expected_selection=choice['selection_etag'], mode='automatic', content=None)
        assert result['code'] == expected_code
        assert backend.node == before


@pytest.mark.asyncio
async def test_empty_choice_conditional_write_catches_content_appearing_after_read(persistent_graph):
    from mcp_memory.core.ontology_selection import selection_status, set_empty_ontology
    graph, backend, _ = persistent_graph
    vectors = SimpleNamespace(get_collection_info=AsyncMock(return_value={'state': 'missing'}))
    queue = SimpleNamespace(is_idle_for_memory=AsyncMock(return_value=True))
    choice = await selection_status(graph, vectors, queue, 'test')
    backend.before_write = lambda: setattr(backend, 'documents', 1)
    before = dict(backend.node)
    result = await set_empty_ontology(graph, vectors, queue, 'test',
        expected_selection=choice['selection_etag'], mode='named', content=YAML)
    assert result['code'] == 'ontology_selection_changed'
    assert backend.node == before


@pytest.mark.asyncio
@pytest.mark.parametrize('guard', ['retained_record', 'queue', 'unknown_vectors'])
async def test_empty_choice_guards_are_mutation_proven(persistent_graph, monkeypatch, guard):
    import inspect
    import textwrap
    from mcp_memory.core import ontology_selection
    graph, backend, module = persistent_graph
    vectors = SimpleNamespace(get_collection_info=AsyncMock(return_value={'state': 'missing'}))
    queue = SimpleNamespace(is_idle_for_memory=AsyncMock(return_value=True))
    choice = await ontology_selection.selection_status(graph, vectors, queue, 'test')
    if guard == 'retained_record':
        owner, name = module.GraphService, 'set_empty_ontology'
        source = textwrap.dedent(inspect.getsource(owner.set_empty_ontology))
        old, new = 'NOT EXISTS { MATCH (n) WHERE n.memory_id = $memory_id }', 'true'
        backend.before_write = lambda: setattr(backend, 'documents', 1)
        namespace = vars(module).copy()
    else:
        owner, name = ontology_selection, 'set_empty_ontology'
        source = textwrap.dedent(inspect.getsource(owner.set_empty_ontology))
        namespace = vars(ontology_selection).copy()
        if guard == 'queue':
            old, new = 'idle_check=lambda: queue.is_idle_for_memory(memory_id)', 'idle_check=None'
            queue.is_idle_for_memory.return_value = False
        else:
            old, new = "if usage != 'empty':", "if usage == 'used':"
            vectors.get_collection_info.return_value = {'state': 'unavailable'}
    assert source.count(old) == 1
    exec(source.replace(old, new), namespace)
    monkeypatch.setattr(owner, name, namespace[name])
    result = await ontology_selection.set_empty_ontology(graph, vectors, queue, 'test',
        expected_selection=choice['selection_etag'], mode='named', content=YAML)
    assert result.get('status') == 'ok', 'Mutation was not exercised at its actual effect boundary'
    assert backend.node['ontology_setup_mode'] == 'named'


def test_empty_choice_graph_tool_has_startup_maintenance_classification(persistent_graph):
    from mcp_memory import server
    from mcp_memory.core.selective_admission import READ_TOOLS, MUTATION_TOOLS
    assert 'memory_ontology_set' in MUTATION_TOOLS
    assert set(server.mcp._tool_manager._tools) == READ_TOOLS | MUTATION_TOOLS


@pytest.mark.asyncio
async def test_real_space_commit_contains_automatic_setup(wired):
    from live_mem.core.space import SpaceService
    storage, _ = wired
    manager = _token('manager', 'a', permissions=['manage'])
    _seed_store(storage, manager)
    result = await SpaceService().create('alpha', 'description', '# Rules\n', actor_token_hash=manager.hash)
    assert result['status'] == 'created'
    assert (await storage.get_json('alpha/_meta.json'))['ontology_setup']['mode'] == 'automatic'


@pytest.mark.asyncio
async def test_pending_read_and_override_denial_do_not_provision():
    storage = FakeStorage()
    storage.objects[_META] = json.dumps({'space_id': _SPACE, 'ontology_setup': {'mode': 'automatic'}})
    bridge, factory = _bridge()
    before = storage.snapshot()
    with ExitStack() as stack:
        for item in _patches(storage, _settings()): stack.enter_context(item)
        result = await bridge.get_effective_ontology(_SPACE, 'document')
        denied = await bridge.ingest_async(_SPACE, documents=[], options={'ontology': 'medical'})
        disconnected = await bridge.disconnect(_SPACE)
        connected = await bridge.connect(_SPACE, 'https://gm.example.com', 'token', 'other')
    assert result['state'] == 'pending' and result['kind'] == 'automatic'
    assert denied['code'] == disconnected['code'] == connected['code'] == 'ontology_locked'
    assert storage.snapshot() == before
    assert factory.instances == []


@pytest.mark.asyncio
async def test_configured_provisioning_sends_choice_and_checks_remote_snapshot():
    setup = OntologySetup(mode='named', name='private-model', content=YAML, sha256=hashlib.sha256(YAML.encode()).hexdigest())
    storage = FakeStorage()
    storage.objects[_META] = json.dumps({'space_id': _SPACE, 'ontology_setup': setup.model_dump()})
    identity = hashlib.sha256((_SPACE + '\n\n' + setup.model_dump_json()).encode()).hexdigest()
    bridge, factory = _bridge(responses={'ontology_get': {'status': 'ok', 'kind': 'named', 'frozen': True, 'content': YAML, 'setup_id': identity}})
    with ExitStack() as stack:
        for item in _patches(storage, _settings()): stack.enter_context(item)
        config, error = await bridge._load_gm_config(_SPACE, provision=True)
    assert error is None
    creates = [call for client in factory.instances for call in client.calls if call.tool_name == 'memory_create']
    assert creates[0].arguments['ontology_setup_yaml'] == YAML
    assert creates[0].arguments['ontology_setup_mode'] == 'named'
    assert storage.raw_meta()['ontology_setup'] == setup.model_dump()


@pytest.mark.asyncio
async def test_frozen_named_snapshot_survives_graph_read_and_backup(persistent_graph, monkeypatch):
    graph, backend, _ = persistent_graph
    from neo4j.time import DateTime
    backend.node['created_at'] = DateTime.from_native(CREATED)
    backend.node.update(name='private', ontology='private-model', ontology_setup_mode='named', ontology_setup_yaml=YAML, ontology_setup_id='b' * 64)
    memory = await graph.get_memory('test')
    from mcp_memory.core.ontology_setup import chosen_definition
    assert chosen_definition(memory) == YAML
    exported = await graph.export_memory_data('test')
    exported['memory']['created_at'] = CREATED.isoformat()
    graph.get_memory = AsyncMock(return_value=None)
    graph._run_consumed = AsyncMock()
    await graph.import_memory_data(exported)
    assert graph._run_consumed.await_args_list[0].kwargs['ontology_setup_yaml'] == YAML
    assert graph._run_consumed.await_args_list[0].kwargs['ontology_setup_id'] == 'b' * 64
    exported['memory']['ontology_setup_yaml'] = 'corrupt'
    graph._run_consumed.reset_mock()
    with pytest.raises(ValueError): await graph.import_memory_data(exported)
    graph._run_consumed.assert_not_awaited()


@pytest.mark.asyncio
async def test_automatic_default_queues_complete_corpus_then_uses_frozen_default(persistent_graph, monkeypatch):
    from mcp_memory import server
    from mcp_memory.core import ingest_queue
    from mcp_memory.core.models import Memory
    graph, _, _ = persistent_graph
    memory = Memory(id='test', name='test', ontology='general', ontology_setup_mode='automatic')
    graph.get_memory = AsyncMock(return_value=memory)
    monkeypatch.setattr(server, 'get_graph', lambda: graph)
    monkeypatch.setattr(server, 'check_memory_access', lambda _: None)
    monkeypatch.setattr(server, 'check_write_permission', lambda: None)
    monkeypatch.setattr(server, 'get_storage', lambda: SimpleNamespace(compute_hash=lambda content: hashlib.sha256(content).hexdigest()))
    queue = SimpleNamespace(submit_automatic_batch=AsyncMock(return_value=[{'status': 'queued', 'job_id': 'j1'}]), submit=AsyncMock(return_value={'status': 'queued', 'job_id': 'j2'}))
    monkeypatch.setattr(ingest_queue, 'get_ingest_queue', lambda: queue)
    doc = {'filename': 'doc.md', 'source_path': 'doc.md', 'content_base64': base64.b64encode(b'text').decode(), 'sha256': hashlib.sha256(b'text').hexdigest()}
    response = await server.memory_ingest_batch_async('test', [doc])
    assert response['status'] == 'ok' and response['ontology_mode'] == 'auto'
    queue.submit_automatic_batch.assert_awaited_once()
    queue.submit.assert_not_awaited()
    denied = await server.memory_ingest_batch_async('test', [doc], ontology='medical')
    assert denied['code'] == 'ontology_locked'
    memory.ontology = 'auto_' + hashlib.sha256(YAML.encode()).hexdigest()[:16]
    response = await server.memory_ingest_batch_async('test', [doc])
    assert response['status'] == 'ok'
    assert queue.submit_automatic_batch.await_count == 1
    queue.submit.assert_awaited_once()
    assert queue.submit.await_args.kwargs['ontology'] is None


@pytest.mark.asyncio
async def test_inspector_reads_saved_automatic_yaml_without_calculating(persistent_graph, monkeypatch):
    from mcp_memory import server
    graph, backend, _ = persistent_graph
    from neo4j.time import DateTime
    backend.node['created_at'] = DateTime.from_native(CREATED)
    backend.node.update(name='Auto', ontology_setup_mode='automatic')
    denied = {'status': 'error', 'message': 'auth17_read_refused'}
    monkeypatch.setattr(server, 'check_memory_access', lambda _: denied)
    monkeypatch.setattr(server, 'get_graph', lambda: pytest.fail('denied ontology read reached Graph'))
    assert await server._memory_default_ontology('test') == denied
    monkeypatch.setattr(server, 'get_graph', lambda: graph)
    monkeypatch.setattr(server, 'check_memory_access', lambda _: None)
    assert (await server._memory_default_ontology('test'))['state'] == 'pending'
    await graph.save_automatic_ontology('test', expected_created_at=CREATED.isoformat(), batch_fingerprint='a' * 64, checkpoint={}, ontology_yaml=YAML)
    result = await server._memory_default_ontology('test')
    assert result['kind'] == 'automatic' and result['state'] == 'ready'
    assert result['content'] == YAML and result['frozen'] is True
    # #1532: a 1.6 archive's named catalogue resolves only in the target library, read-only.
    library = await server._library_snapshot_ontology('general')
    assert library['status'] == 'ok' and library['kind'] == 'named' and library['state'] == 'ready'
    assert library['frozen'] is False and library['name'] == 'general'
    with open(server._ontology_file_for_name('general'), encoding='utf-8') as source:
        assert library['content'] == source.read()
    for name in ('absent-catalogue', '../general', 'auto_0123456789abcdef', '', None):
        assert (await server._library_snapshot_ontology(name))['status'] == 'not_found'


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['other-memory', 'old-incarnation', 'named-choice', 'no-batch',
                                 'succeeded', 'failed', 'cancelled', 'skipped', 'changed_skipped', 'held'])
async def test_inspector_ignores_unrelated_or_finished_automatic_jobs(persistent_graph, monkeypatch, case):
    from mcp_memory import server
    from mcp_memory.core import ingest_queue
    from mcp_memory.core.automatic_ontology import AutomaticOntologyBatch
    from mcp_memory.core.ingest_queue import IngestJob, IngestQueueService
    from neo4j.time import DateTime
    graph, backend, _ = persistent_graph
    backend.node['created_at'] = DateTime.from_native(CREATED)
    backend.node['name'] = 'Test'
    if case == 'named-choice':
        backend.node.update(ontology='private-model', ontology_setup_mode='named', ontology_setup_yaml=YAML)
    batch = AutomaticOntologyBatch('old' if case == 'old-incarnation' else CREATED.isoformat(), 'a' * 64, [])
    queue = IngestQueueService()
    queue._jobs['job'] = IngestJob(job_id='job', memory_id='other' if case == 'other-memory' else 'test',
        source_path='capture.md', sha256='b' * 64, filename='capture.md',
        status='running' if case in ('other-memory', 'old-incarnation', 'named-choice', 'no-batch') else case,
        _automatic_ontology=None if case == 'no-batch' else batch)
    monkeypatch.setattr(ingest_queue, 'get_ingest_queue', lambda: queue)
    monkeypatch.setattr(server, 'get_graph', lambda: graph)
    monkeypatch.setattr(server, 'check_memory_access', lambda _: None)
    result = await server._memory_default_ontology('test', include_preparation=True)
    assert (result['kind'], result['state']) == ('named', 'ready')
    assert result['name'] == ('private-model' if case == 'named-choice' else 'general')


@pytest.mark.asyncio
@pytest.mark.parametrize('tool,method,kwargs', [
    ('ontology_list', 'list_ontologies', {}),
    ('ontology_get', 'get_ontology', {'name': 'general'}),
    ('ontology_validate', 'validate_ontology', {'content_yaml': YAML}),
])
async def test_precreation_library_requires_manage_before_any_bridge_read(monkeypatch, tool, method, kwargs):
    from tests.test_lm2_11_access_roles import _handler
    from live_mem.tools.graph import register
    from live_mem.auth.context import current_token_info
    engine = AsyncMock()
    getattr(engine, method).return_value = {'status': 'ok'}
    handler = _handler(register, tool)
    with patch('live_mem.core.engines.get_engine_registry') as registry:
        registry.return_value.long_engine.return_value = engine
        token = current_token_info.set({'type': 's3', 'permissions': ['read'], 'space_ids': ['*'], 'token_hash': 'a' * 64})
        try:
            result = await handler('', **kwargs)
            assert result['status'] != 'ok'
            getattr(engine, method).assert_not_awaited()
        finally:
            current_token_info.reset(token)
        token = current_token_info.set({'type': 'bootstrap', 'permissions': ['admin'], 'space_ids': ['*']})
        try:
            result = await handler('', **kwargs)
            assert result['status'] == 'ok'
            getattr(engine, method).assert_awaited_once()
        finally:
            current_token_info.reset(token)


@pytest.mark.asyncio
async def test_invalid_setup_refuses_real_creation_before_durable_writes(wired):
    from live_mem.core.space import SpaceService
    storage, _ = wired
    manager = _token('manager', 'a', permissions=['manage'])
    _seed_store(storage, manager)
    before = dict(storage.objects)
    engine = AsyncMock()
    engine.validate_ontology.return_value = {'status': 'ok', 'valid': False, 'errors': ['invalid YAML']}
    with patch('live_mem.core.engines.get_engine_registry') as registry:
        registry.return_value.long_engine.return_value = engine
        result = await SpaceService().create('alpha', 'description', '# Rules\n', actor_token_hash=manager.hash, ontology_yaml='invalid')
    assert result['status'] == 'error'
    assert storage.objects == before


@pytest.mark.asyncio
async def test_configured_mid_push_admits_one_complete_batch_without_claiming_completion():
    storage = FakeStorage(bank={'first.md': 'First source', 'second.md': 'Second source'})
    storage.objects[_META] = json.dumps({'space_id': _SPACE, 'version': 1, 'ontology_setup': {'mode': 'automatic'}})
    bridge, factory = _bridge()
    bridge.ingest_async = AsyncMock(return_value={'status': 'ok', 'items': [{'status': 'queued'}], 'errors': []})
    with ExitStack() as stack:
        for item in _patches(storage, _settings()): stack.enter_context(item)
        result = await bridge.push(_SPACE)
    assert result['status'] == 'queued' and result['pushed'] == 0
    assert 'watermark' not in storage.raw_meta()
    documents = bridge.ingest_async.await_args.kwargs['documents']
    assert {doc['source_path'] for doc in documents} == {'__hivemind_bank__/first.md', '__hivemind_bank__/second.md'}
    assert all(hashlib.sha256(base64.b64decode(doc['content_base64'])).hexdigest() == doc['sha256'] for doc in documents)
    assert bridge.ingest_async.await_args.kwargs['_bank_projection'] is True
    assert factory.instances == []


@pytest.mark.asyncio
async def test_other_space_incarnation_is_not_adopted_as_automatic_setup():
    storage = FakeStorage()
    storage.objects[_META] = json.dumps({'space_id': _SPACE, 'created_at': 'new-incarnation', 'ontology_setup': {'mode': 'automatic'}})
    bridge, factory = _bridge(responses={'ontology_get': {'status': 'ok', 'kind': 'automatic', 'state': 'pending', 'frozen': False, 'setup_id': '0' * 64}})
    with ExitStack() as stack:
        for item in _patches(storage, _settings()): stack.enter_context(item)
        config, error = await bridge._load_gm_config(_SPACE, provision=True)
    assert config is None and error['status'] == 'error'
    assert not storage.raw_meta().get('graph_memory')


@pytest.mark.asyncio
async def test_document_ingestion_cannot_collide_with_internal_mid_projection():
    storage = FakeStorage()
    storage.objects[_META] = json.dumps({'space_id': _SPACE, 'ontology_setup': {'mode': 'automatic'}})
    bridge, factory = _bridge()
    before = storage.snapshot()
    with ExitStack() as stack:
        for item in _patches(storage, _settings()): stack.enter_context(item)
        result = await bridge.ingest_async(_SPACE, documents=[{'source_path': '/__hivemind_bank__/notes.md'}])
        single = await bridge.ingest(_SPACE, filename='notes.md', content='user source', source_path='__hivemind_bank__/notes.md')
    assert 'reserved' in result['message'] and 'reserved' in single['message']
    assert storage.snapshot() == before and factory.instances == []


@pytest.mark.asyncio
async def test_implicit_automatic_setup_requires_ingestion_binding(persistent_graph, monkeypatch):
    from mcp_memory import server
    from mcp_memory.core.models import Memory
    from mcp_memory.core import ingest_queue
    graph, _, _ = persistent_graph
    graph.get_memory = AsyncMock(return_value=Memory(id='test', name='test', ontology='general', ontology_setup_mode='automatic'))
    monkeypatch.setattr(server, 'get_graph', lambda: graph)
    monkeypatch.setattr(server, 'check_memory_access', lambda _: None)
    monkeypatch.setattr(server, 'check_write_permission', lambda: None)
    monkeypatch.setattr(server, '_bridge_caller', lambda: {'ingest': False})
    queue = SimpleNamespace(submit_automatic_batch=AsyncMock(), submit=AsyncMock())
    monkeypatch.setattr(ingest_queue, 'get_ingest_queue', lambda: queue)
    response = await server.memory_ingest_batch_async('test', [{'filename': 'doc.md'}])
    assert response == {'status': 'error', 'message': 'auth17_bridge_refused'}
    queue.submit_automatic_batch.assert_not_awaited()
    queue.submit.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('setup', [
    {'ontology_setup_mode': 'automatic'},
    {'ontology_setup_mode': 'named', 'ontology_setup_yaml': YAML},
    {'ontology_setup_id': 'a' * 64},
])
async def test_personal_create_never_silently_discards_setup_arguments(persistent_graph, monkeypatch, setup):
    from mcp_memory import server
    from mcp_memory.core import personal
    monkeypatch.setattr(server, 'check_write_permission', lambda: None)
    monkeypatch.setattr(server, 'check_memory_access', lambda _: None)
    monkeypatch.setattr(server, '_bridge_caller', lambda: {'memory_id': 'test', 'space_id': 'test'})
    monkeypatch.setattr(server, 'get_graph', lambda: None)
    monkeypatch.setattr(server, 'get_storage', lambda: None)
    create = AsyncMock(return_value={'status': 'created'})
    monkeypatch.setattr(personal, 'create_personal', create)
    result = await server.memory_create('test', 'Hivemind long — test', 'general', **setup)
    assert result == {'status': 'error', 'message': 'auth17_bridge_refused'}
    create.assert_not_awaited()


@pytest.mark.asyncio
async def test_creation_rejects_metadata_too_large_for_bounded_publication_reads(wired):
    """Count escaped JSON bytes, before preparation or access grants."""
    from live_mem.core.space import SpaceService
    storage, _ = wired
    manager = _token('manager', 'a', permissions=['manage'])
    _seed_store(storage, manager)
    before = dict(storage.objects)
    content = YAML + '# ' + ('\\' * 26000) + '\n'
    setup = OntologySetup(mode='named', name='private-model', content=content, sha256=hashlib.sha256(content.encode()).hexdigest())
    with patch('live_mem.core.ontology_setup.prepare_ontology_setup', AsyncMock(return_value=setup)):
        result = await SpaceService().create('large', 'description', '# Rules\n', actor_token_hash=manager.hash)
    assert result['status'] == 'error'
    assert 'metadata' in result['message'].lower()
    assert storage.objects == before


@pytest.mark.asyncio
async def test_creation_near_metadata_bound_leaves_publication_headroom(wired):
    from live_mem.core.space import SpaceService
    storage, _ = wired
    manager = _token('manager', 'a', permissions=['manage'])
    _seed_store(storage, manager)
    content = YAML + '# ' + ('é' * 23000) + '\n'
    setup = OntologySetup(mode='named', name='private-model', content=content, sha256=hashlib.sha256(content.encode()).hexdigest())
    with patch('live_mem.core.ontology_setup.prepare_ontology_setup', AsyncMock(return_value=setup)):
        result = await SpaceService().create('near', 'description', '# Rules\n', actor_token_hash=manager.hash)
    assert result['status'] == 'created'
    meta = await storage.get_json('near/_meta.json')
    assert len(json.dumps(meta, indent=2, ensure_ascii=False).encode()) < 48 * 1024
    meta.update(graph_memory={'endpoint': 'https://graph.example', 'memory_id': 'near', 'token': 'x' * 4096}, last_consolidation='2026-10-27T00:00:00Z')
    assert len(json.dumps(meta, indent=2, ensure_ascii=False).encode()) < 65536
