"""LS3 (#1433): Graph observes Core authority over Core's machine-only listener.

Existing-test search (PLAN-1433 §6): ``rg`` over tests/ for local_mode_gate,
_read_record, read_transport_bundle, S3TokenValidator, NativeCoreReader,
validate_transport, LocalIngressMiddleware and storage_backend. The S3 seams
stay covered by test_local_declared (Graph queue family), test_auth_graph_readers
(frozen-root machine transport), test_p7_4_unified_token and
test_sqlite_storage_integration; they are unchanged. No existing case serves a
Core observation, opens a second listener, or runs Graph without S3, so this
module adds only those oracles and reuses the Graph queue harness shape.
The Core Root-observation, LOCAL-3 SQLite creation-mode and v3 cases were
removed with the ledger (#1731); Core's store ``check`` on the machine socket is
covered by tests/test_store_local_authority.py.
"""
import asyncio
import base64
import json
import socket
import threading
from hashlib import sha256
from types import SimpleNamespace

import pytest

from hivemind_identity import local_mode_values as values
from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, prime_graph_settings_consumers
from tests.test_local_declared import ORIGIN

MACHINE = 'ls3-machine-credential-fixture-0123456789abcdef'
TOKENS = '_system/tokens.json'
DEPLOYMENT = '00000000-0000-4000-8000-000000001433'


def _entry(token, **overrides):
    entry = dict(hash='sha256:' + sha256(token.encode()).hexdigest(), name='internal-long', email='',
                 permissions=['read', 'write'], space_ids=[], revoked=False, expires_at=None)
    entry.update(overrides)
    return entry


def _registry(*entries):
    return json.dumps({'version': 2, 'tokens': list(entries)}).encode()


@pytest.fixture
def graph(monkeypatch):
    """Graph modules under the local profile; S3 SDK construction fails the test."""
    apply_graph_memory_baseline_env(monkeypatch)
    prime_graph_settings_consumers()  # No module may first bind the patched alias below.
    import boto3
    from mcp_memory.config import get_settings
    from mcp_memory.auth import native_reader
    monkeypatch.setattr(boto3, 'client', lambda *a, **k: pytest.fail('local profile constructed an S3 client'))
    settings = get_settings().model_copy(update=dict(storage_backend='sqlite', graph_storage_backend='sqlite',
        graph_sqlite_path='/data/graph/graph.db', graph_sqlite_deployment_id=DEPLOYMENT,
        hivemind_core_internal_url='http://127.0.0.1:8003', hivemind_auth_core_url=None,
        hivemind_auth_deployment_id=None, hivemind_auth_transport_token=None,
        graph_auth_mode='legacy'))  # #2776: an unbound Graph is a declared mode
    monkeypatch.setattr('mcp_memory.config.get_settings', lambda: settings)
    # The middleware binds get_settings at import; patch its alias too.
    monkeypatch.setattr('mcp_memory.auth.middleware.get_settings', lambda: settings)
    monkeypatch.setattr(native_reader, '_reader', None)
    return settings


def _wire(result):
    return json.dumps(result).encode()


# ─── Machine-only listener ───────────────────────────────────────────────────


@pytest.mark.parametrize('backend', ['s3', 'sqlite'])
def test_main_opens_the_machine_socket_only_with_sqlite(monkeypatch, backend):
    import uvicorn
    from live_mem import server
    ports = []
    for _ in range(2):
        with socket.socket() as probe:
            probe.bind(('127.0.0.1', 0))
            ports.append(probe.getsockname()[1])
    calls = []
    monkeypatch.setattr(uvicorn, 'run', lambda app, **kwargs: calls.append(('run', kwargs)))

    def run(self, sockets=None):
        calls.append(('server', [s.getsockname() for s in sockets]))
        self.started = True
        for item in sockets:
            item.close()
    monkeypatch.setattr(uvicorn.Server, 'run', run)
    monkeypatch.setattr(server, 'create_app', lambda: object())
    monkeypatch.setattr(server.settings, 'admin_bootstrap_key', 'ls3-bootstrap-fixture-' + 'k' * 32)
    for name, value in dict(storage_backend=backend, mcp_server_host='127.0.0.1',
                            mcp_server_port=ports[0], hivemind_internal_port=ports[1]).items():
        monkeypatch.setattr(server.settings, name, value)
    server.main()
    if backend == 's3':
        assert [c[0] for c in calls] == ['run'] and calls[0][1]['proxy_headers'] is False
    else:
        assert calls == [('server', [('127.0.0.1', ports[0]), ('127.0.0.1', ports[1])])]


def test_core_settings_keep_the_machine_port_distinct():
    from tests.test_config import _make_settings
    base = dict(storage_backend='sqlite', sqlite_path='/data/core/core.db',
                sqlite_deployment_id=DEPLOYMENT, hivemind_mesh_enabled='false')
    assert _make_settings(**base).hivemind_internal_port == 8003
    for port in (0, 8002, 70000):
        with pytest.raises(ValueError, match='HIVEMIND_INTERNAL_PORT'):
            _make_settings(**base, mcp_server_port=8002, hivemind_internal_port=port)
    assert _make_settings(mcp_server_port=8002, hivemind_internal_port=8002).storage_backend == 's3'


# ─── Graph: selection, configuration, strict observation contract ────────────


def test_graph_authority_source_follows_core_backend_and_composes_with_ls2(monkeypatch):
    apply_graph_memory_baseline_env(monkeypatch)
    import boto3
    from mcp_memory.config import Settings
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    from mcp_memory.auth import native_reader
    # #2776: declared, so the refusals below stay those of the machine origin.
    local = dict(_env_file=None, storage_backend='sqlite', hivemind_core_internal_url='http://hivemind:8003',
                 graph_auth_mode='legacy')
    settings = Settings(**local)
    assert settings.graph_storage_backend == 's3'  # Documents keep LS2's own selection.
    reader = native_reader.NativeCoreReader(settings)
    asyncio.run(reader.start())
    assert reader.local and reader.started
    asyncio.run(reader.close())
    for url in (None, 'http://hivemind', 'http://u:p@hivemind:8003', 'http://hivemind:8003/x',
                'ftp://hivemind:8003', 'http://hivemind:8003?x=1'):
        # The shared .env never fails Settings; the startup hook refuses before serving.
        reader = native_reader.NativeCoreReader(Settings(**dict(local, hivemind_core_internal_url=url)))
        with pytest.raises(native_reader.NativeReadRefusal):
            asyncio.run(reader.start())
    with pytest.raises(ValueError, match='exactly s3 or sqlite'):
        Settings(**dict(local, storage_backend='local'))
    # Core on S3 with local Graph documents: no Core observation exists and the
    # S3 authority readers refuse (LS2 guard) before any SDK client.
    for name in ('S3_ENDPOINT_URL', 'S3_ACCESS_KEY_ID', 'S3_SECRET_ACCESS_KEY'):
        monkeypatch.delenv(name)
    mixed = Settings(_env_file=None, graph_storage_backend='sqlite', graph_sqlite_path='/data/graph/graph.db',
                     graph_sqlite_deployment_id=DEPLOYMENT)
    monkeypatch.setattr('mcp_memory.config.get_settings', lambda: mixed)
    monkeypatch.setattr(boto3, 'client', lambda *a, **k: pytest.fail('SDK constructed'))
    assert asyncio.run(S3TokenValidator().validate_token(MACHINE, internal_only=True)) is None


OPERATION = '55555555-5555-4555-8555-555555555555'


def _record(context, operation=OPERATION):
    """A canonical record with real, receipted LOCAL-3 evidence for ``context``."""
    mode, epoch = context
    if (mode, epoch) == ('off', 1):
        record = values.ModeRecord('off', 1, operation, (), '2026-10-29T00:00:00Z', None)
        intent = values.new_intent(operation, 'fresh_create', record)
    else:
        previous = values.ModeRecord('off' if mode == 'on' else 'on', epoch - 1, ORIGIN, (),
                                     '2026-10-29T00:00:00Z', None).to_bytes()
        inventory = values.canonical_bytes(dict(version=1, mode='off' if mode == 'on' else 'on', epoch=epoch - 1,
            objects=[], spaces=[], pending=[], registry_version=2, credential_count=1, sessions=[],
            oauth=[], registry_context=None, registry_key=TOKENS)).decode()
        record = values.ModeRecord(mode, epoch, operation, (), '2026-10-29T00:00:00Z',
                                   sha256(previous).hexdigest())
        intent = values.new_intent(operation, f"{'off' if mode == 'on' else 'on'}_to_{mode}", record,
            predecessor_etag='"rev-0"', predecessor_sha256=sha256(previous).hexdigest(),
            predecessor=previous.decode(), inventory=inventory)
    content = record.to_bytes()
    receipt = values.ModeReceipt(operation, '"rev-1"', sha256(content).hexdigest(), epoch, mode)
    return content, intent.to_bytes(), receipt.to_bytes()


def _observation(context=('off', 1), *, scope='authority', registry=None, record=..., intent=..., receipt=...):
    evidence = (None, None, None) if context == ('on', 0) else _record(context)
    if record is ...:
        record = evidence[0]
    encode = lambda raw: None if raw is None else base64.b64encode(raw).decode()
    value = dict(version=1, scope=scope, context=dict(auth_mode=context[0], mode_epoch=context[1]),
                 record=None if record is None else dict(content=encode(record), revision='"rev-1"'),
                 intent=encode(evidence[1]) if intent is ... else intent,
                 receipt=encode(evidence[2]) if receipt is ... else receipt)
    if scope == 'authority':
        content = _registry(_entry(MACHINE)) if registry is None else registry
        value.update(registry=dict(content=base64.b64encode(content).decode(), revision='"rev-2"',
                                   sha256=sha256(content).hexdigest()))
    return value


@pytest.mark.parametrize('mutate,code', [
    (lambda v: v.update(extra=1), 'authority_unavailable'),
    (lambda v: v.update(version=2), 'authority_unavailable'),
    (lambda v: v['registry'].update(sha256='0' * 64), 'authority_unavailable'),
    (lambda v: v['registry'].update(content=v['registry']['content'] + '\n'), 'authority_unavailable'),
    (lambda v: v['registry'].update(content='!!!!'), 'authority_unavailable'),
    (lambda v: v['record'].update(revision='\n'), 'authority_unavailable'),
    (lambda v: v.update(receipt=None), 'authority_unavailable'),
    (lambda v: v.update(context={'auth_mode': 'off', 'mode_epoch': 0}), 'authority_unavailable'),
    (lambda v: v.update(context={'auth_mode': 'off', 'mode_epoch': 2}), 'mode_changed'),
    # Evidence must be the record's own receipted postimage at the observed revision.
    (lambda v: v['record'].update(revision='"rev-unreceipted"'), 'authority_unavailable'),
    (lambda v: v.update(receipt=base64.b64encode(b'{}').decode()), 'authority_unavailable'),
    (lambda v: v.update(intent=_observation(('on', 2))['intent']), 'authority_unavailable'),
    (lambda v: v.update(receipt=base64.b64encode(values.ModeReceipt(OPERATION, '"rev-1"', '0' * 64, 1,
                        'off').to_bytes()).decode()), 'authority_unavailable'),
    (lambda v: v.update(record=None, intent=None, receipt=None), 'mode_changed'),
])
def test_graph_parser_refuses_anything_but_one_coherent_answer(graph, mutate, code):
    from mcp_memory.auth import core_authority
    value = _observation()
    assert core_authority.parse(_wire(value), 'authority').context == ('off', 1)
    mutate(value)
    with pytest.raises(core_authority.AuthorityUnavailable, match=f'^{code}$'):
        core_authority.parse(_wire(value), 'authority')
    with pytest.raises(core_authority.AuthorityUnavailable):
        core_authority.parse(_wire(_observation())[:-1] + b',"version":1}', 'authority')  # Duplicate key.
    on = _observation(('on', 0), receipt=base64.b64encode(b'{}').decode())
    with pytest.raises(core_authority.AuthorityUnavailable):
        core_authority.parse(_wire(on), 'authority')  # Evidence without an off record is ambiguous.


def _local_reader(graph, monkeypatch, answers):
    """A started local reader whose Core answers come from ``answers`` (callables or values)."""
    from mcp_memory.auth import core_authority, native_reader
    calls = []

    def observe(scope, *, bearer=None, settings=None):
        calls.append((scope, bearer if bearer is not None else core_authority.credential.get()))
        answer = answers.pop(0)
        answer = answer() if callable(answer) else answer
        if isinstance(answer, Exception):
            raise answer
        return core_authority.parse(_wire(answer), scope)
    monkeypatch.setattr(core_authority, 'observe', observe)
    reader = native_reader.NativeCoreReader(graph)
    asyncio.run(reader.start())
    monkeypatch.setattr(native_reader, '_reader', reader)
    return reader, calls


def test_graph_local_startup_never_waits_for_core_and_pins_the_first_window(graph, monkeypatch):
    from mcp_memory.auth import core_authority
    reader, calls = _local_reader(graph, monkeypatch, [_observation(scope='mode'),
        _observation(('off', 2), scope='mode')])
    assert reader.started and calls == [] and reader.mode_context is None  # No startup observation.
    token = core_authority.credential.set(MACHINE)
    try:
        assert asyncio.run(reader.observe('mode')).context == ('off', 1)
        assert (reader.mode_context, reader.local_epoch) == (('off', 1), 1)
        with pytest.raises(core_authority.AuthorityUnavailable, match='^mode_changed$'):
            asyncio.run(reader.observe('mode'))
    finally:
        core_authority.credential.reset(token)
    assert calls == [('mode', MACHINE), ('mode', MACHINE)]
    assert reader.mode_context == ('off', 1)


async def test_cancelled_observation_never_pins_or_allows(graph, monkeypatch):
    from mcp_memory.auth import core_authority
    released, entered = threading.Event(), threading.Event()

    def blocked():
        entered.set()
        released.wait(5)
        return _observation(scope='mode')
    reader, _ = await asyncio.to_thread(_local_reader, graph, monkeypatch, [blocked])
    token = core_authority.credential.set(MACHINE)
    try:
        task = asyncio.create_task(reader.observe('mode'))
        await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert reader.mode_context is None
    finally:
        core_authority.credential.reset(token)
        released.set()
    await reader.close()


def test_graph_token_validation_observes_core_with_the_bearer_it_validates(graph, monkeypatch):
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    from mcp_memory.auth import core_authority
    other = _registry(_entry(MACHINE), _entry('ordinary-reader-token', name='agent', permissions=['read']))
    reader, calls = _local_reader(graph, monkeypatch, [_observation(), _observation(registry=other),
        core_authority.AuthorityUnavailable(), _observation(('off', 2))])
    validator = S3TokenValidator()
    info = asyncio.run(validator.validate_token(MACHINE, internal_only=True))
    assert (info.client_name, info.permissions) == ('internal-long', ['read', 'write'])
    assert asyncio.run(validator.validate_token('ordinary-reader-token', internal_only=True)) is None
    assert asyncio.run(validator.validate_token(MACHINE)) is None  # Core unavailable: deny.
    assert asyncio.run(validator.validate_token(MACHINE)) is None  # Another window: deny.
    assert calls == [('authority', MACHINE), ('authority', 'ordinary-reader-token'),
                     ('authority', MACHINE), ('authority', MACHINE)]
    assert core_authority.credential.get() is None


async def test_local_middleware_admits_only_the_header_machine_credential(graph, monkeypatch):
    import httpx
    from mcp_memory.auth.middleware import AuthMiddleware
    from mcp_memory.auth import core_authority
    reader, calls = await asyncio.to_thread(_local_reader, graph, monkeypatch,
                                            [_observation() for _ in range(3)])
    seen = []

    async def app(scope, receive, send):
        seen.append((scope.get('auth', {}).get('client_name'), scope.get('hivemind_machine_credential'),
                     core_authority.credential.get()))
        await send({'type': 'http.response.start', 'status': 200, 'headers': []})
        await send({'type': 'http.response.body', 'body': b'ok'})
    middleware = AuthMiddleware(app)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=middleware),
                                 base_url='http://graph-memory:8002') as client:
        assert (await client.post('/mcp', headers={'Authorization': 'Bearer ' + MACHINE})).status_code == 200
        bootstrap = graph.admin_bootstrap_key or 'b' * 40
        monkeypatch.setattr(graph, 'admin_bootstrap_key', bootstrap)
        assert (await client.post('/mcp', headers={'Authorization': 'Bearer ' + bootstrap})).status_code == 401
        assert (await client.post('/mcp', headers={'Cookie': 'graphmem_auth=' + MACHINE})).status_code == 401
        assert (await client.post('/mcp?token=' + MACHINE)).status_code == 401
        assert (await client.post('/api/login', json={'token': MACHINE})).status_code == 404
        assert (await client.post('/mcp', headers={'Authorization': 'Bearer ' + MACHINE,
                                                   'x-hivemind-auth17-caller': '{}'})).status_code == 403
        assert (await client.get('/health')).status_code == 200
    assert seen[0] == ('internal-long', MACHINE, MACHINE) and seen[-1] == (None, None, None)
    assert [c[1] for c in calls] == [MACHINE, bootstrap]  # The bootstrap key is never a machine credential.
    await reader.close()


# ─── Graph jobs: start, construction effects and promotion ───────────────────


@pytest.fixture
def local_queue(graph, monkeypatch):
    from mcp_memory.core import ingest_queue as module

    async def resolve(memory_id, source_path, sha, replace_existing):
        return {'action': 'ingest', 'norm_source_path': source_path, 'reason': 'new'}
    pipelines = []

    async def pipeline(**kwargs):
        from mcp_memory.auth.native_reader import TicketDenied
        from mcp_memory.auth import core_authority
        pipelines.append(core_authority.credential.get())
        try:
            await kwargs['commit_ticket'].open() if kwargs['commit_ticket'] is not None else None
        except TicketDenied as denied:
            return {'status': 'error', 'code': str(denied), 'message': 'denied'}
        return {'status': 'ok', 'document_id': 'doc'}
    monkeypatch.setattr(module, 'resolve_ingestion', resolve)
    monkeypatch.setattr(module, 'run_ingest_pipeline', pipeline)
    return module, pipelines


async def _run(queue, metadata, credential=MACHINE):
    from mcp_memory.auth import core_authority
    token = core_authority.credential.set(credential)
    try:
        result = await queue.submit(memory_id='m', content=b'text', filename='a.md',
                                    sha256=sha256(b'text').hexdigest(), source_path='a.md',
                                    replace_existing=False, metadata=metadata)
    finally:
        core_authority.credential.reset(token)
    job = queue._jobs[result['job_id']]
    assert 'authority_credential' not in json.dumps(result) and MACHINE not in json.dumps(result)
    for _ in range(500):
        if job.status not in ('queued', 'running'):
            return job
        await asyncio.sleep(0.01)
    raise AssertionError(job.status)


@pytest.mark.parametrize('answers,status,code', [
    ([('off', 1)] * 3, 'succeeded', None),
    ([('off', 1), ('off', 1), ('off', 2)], 'held', 'mode_changed'),   # Core restarted into epoch 2.
    ([('off', 1), ('off', 1), 'record-moved'], 'held', 'mode_changed'),  # Record moved under Core.
    ([('off', 1), ('off', 1), 'down'], 'held', 'mode_unverifiable'),    # Core unavailable at promotion.
    (['down'], 'held', 'mode_unverifiable'),                            # Unavailable at start.
    ([('off', 2)], 'held', 'mode_changed'),                              # Window already moved.
])
def test_local_jobs_reobserve_core_at_start_and_promotion(local_queue, graph, monkeypatch, answers, status, code):
    from mcp_memory.auth import core_authority
    module, pipelines = local_queue
    moved = dict(_observation(('off', 2), scope='mode'), context={'auth_mode': 'off', 'mode_epoch': 1})
    table = {'down': core_authority.AuthorityUnavailable(), 'record-moved': moved}
    reader, calls = _local_reader(graph, monkeypatch, [
        table[a] if isinstance(a, str) else _observation(a, scope='mode') for a in answers])
    job = asyncio.run(_run(module.IngestQueueService(), {'hivemind_submission': values.submission('claude', ORIGIN, 1)}))
    assert (job.status, job.error) == (status, code)
    assert job.authority_credential is None  # Never retained past the job.
    assert all(c == ('mode', MACHINE) for c in calls) and len(calls) == len(answers)
    assert pipelines == ([MACHINE] if len(answers) == 3 else [])


def test_unmarked_local_jobs_observe_core_at_every_start(local_queue, graph, monkeypatch):
    module, pipelines = local_queue
    on, off = _observation(('on', 0), scope='mode'), _observation(('off', 1), scope='mode')
    reader, calls = _local_reader(graph, monkeypatch, [on, on, on, off, on, on, off])
    queue = module.IngestQueueService()
    job = asyncio.run(_run(queue, {}))  # Pin, start proof, promotion proof: all on/0.
    assert job.status == 'succeeded' and reader.mode_context == ('on', 0) and len(calls) == 3
    job = asyncio.run(_run(queue, {}))  # Core restarted into another window: every start observes.
    assert (job.status, job.error, len(calls)) == ('held', 'mode_changed', 4)
    job = asyncio.run(_run(queue, {}))  # Window moved during ingestion: promotion is fenced (R1-F1).
    assert (job.status, job.error, len(calls)) == ('held', 'mode_changed', 7)
    assert pipelines == [MACHINE, MACHINE]
    reader2, calls2 = _local_reader(graph, monkeypatch, [off])
    job = asyncio.run(_run(module.IngestQueueService(), {}))
    assert (job.status, job.error) == ('held', 'mode_changed') and len(calls2) == 1


def test_s3_selection_never_calls_core(monkeypatch):
    """Unchanged external-S3 behaviour: the existing S3 seams, no Core observation."""
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.auth import core_authority, local_mode_gate, native_reader
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    monkeypatch.setattr(core_authority, 'observe', lambda *a, **k: pytest.fail('S3 profile observed Core'))
    monkeypatch.setattr(local_mode_gate, '_read_record', lambda: None)  # Existing S3 seam.
    assert asyncio.run(local_mode_gate.refusal(values.submission('x', ORIGIN, 1))) == 'mode_changed'

    async def store():
        return _registry(_entry(MACHINE)).decode()
    monkeypatch.setattr(S3TokenValidator, '_read_tokens_json_from_s3', lambda self: store())
    assert asyncio.run(S3TokenValidator().validate_token(MACHINE, internal_only=True)).client_name == 'internal-long'
    reader = native_reader.NativeCoreReader(SimpleNamespace(hivemind_auth_core_url=None,
        hivemind_auth_deployment_id=None, hivemind_auth_transport_token=None))
    assert reader.local is False


async def test_synchronous_local_promotions_are_fenced(graph, monkeypatch):
    """R1-F1: memory_ingest and memory_reindex re-prove their epoch at promotion."""
    from mcp_memory.auth import local_mode_gate
    from mcp_memory.auth.native_reader import TicketDenied
    reader, calls = await asyncio.to_thread(_local_reader, graph, monkeypatch, [
        _observation(('off', 1), scope='mode'), _observation(('off', 1), scope='mode'),
        _observation(('off', 2), scope='mode')])
    await reader.observe('mode', bearer=MACHINE)  # The request's admission pinned off/1.
    submission = values.submission('claude', ORIGIN, 1)
    await local_mode_gate.request_fence({'hivemind_submission': submission}).open()
    with pytest.raises(TicketDenied, match='^mode_changed$'):
        await local_mode_gate.window_fence().open()
    reader.mode_context = None
    with pytest.raises(TicketDenied, match='^local_submission_invalid$'):
        await local_mode_gate.window_fence().open()  # No pinned window: nothing promotes.
    assert len(calls) == 3
    monkeypatch.setattr('mcp_memory.config.get_settings', lambda: graph.model_copy(update={'storage_backend': 's3'}))
    sentinel = object()
    assert local_mode_gate.request_fence({}, sentinel) is sentinel  # S3: unchanged ticket.
    assert local_mode_gate.window_fence(sentinel) is sentinel


async def test_memory_ingest_tool_passes_the_local_fence_to_promotion(graph, monkeypatch):
    from mcp_memory import server
    from mcp_memory.auth import context, local_mode_gate
    from mcp_memory.core import ingest_pipeline
    seen = []

    async def pipeline(**kwargs):
        seen.append(kwargs['commit_ticket'])
        return {'status': 'ok', 'document_id': 'doc'}

    class Graph:
        async def get_document_by_hash(self, memory_id, digest):
            return None
    monkeypatch.setattr(ingest_pipeline, 'run_ingest_pipeline', pipeline)
    monkeypatch.setattr(server, 'get_graph', lambda: Graph())
    monkeypatch.setattr(server, 'get_storage', lambda: SimpleNamespace(compute_hash=lambda c: sha256(c).hexdigest()))
    bound = context.current_auth.set({'type': 'token', 'client_name': 'internal-long',
                                      'permissions': ['read', 'write'], 'memory_ids': []})
    try:
        result = await server.memory_ingest(memory_id='m', content_base64=base64.b64encode(b'x').decode(),
            filename='a.md', metadata={'hivemind_submission': values.submission('claude', ORIGIN, 1)})
    finally:
        context.current_auth.reset(bound)
    assert result['status'] == 'ok', result
    assert type(seen[0]) is local_mode_gate.ModeEpochTicket


async def test_memory_reindex_tool_passes_the_window_fence_to_promotion(graph, monkeypatch):
    from mcp_memory import server
    from mcp_memory.auth import context, local_mode_gate
    from mcp_memory.core import reindex
    seen = []

    class Service:
        async def reindex(self, memory_id, *, commit_ticket=None):
            seen.append(commit_ticket)
            return {'status': 'ok'}
    monkeypatch.setattr(reindex, 'get_reindex_service', lambda: Service())
    bound = context.current_auth.set({'type': 'token', 'client_name': 'internal-long',
                                      'permissions': ['read', 'write'], 'memory_ids': []})
    try:
        assert (await server.memory_reindex(memory_id='m')) == {'status': 'ok'}
    finally:
        context.current_auth.reset(bound)
    assert type(seen[0]) is local_mode_gate.ModeEpochTicket


async def test_local_diagnostic_authenticates_through_core_not_s3(graph, monkeypatch):
    """R1-F3: the configuration preflight never reaches an S3 registry reader."""
    from mcp_memory.auth import native_reader
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    from mcp_memory.configuration import internal_authorized
    reader, calls = await asyncio.to_thread(_local_reader, graph, monkeypatch, [_observation(), _observation()])
    monkeypatch.setattr(S3TokenValidator, '_read_tokens_json_from_s3',
                        lambda self: pytest.fail('local diagnostic read the S3 registry'))
    assert await internal_authorized(graph, MACHINE, reader=reader, validator=S3TokenValidator())
    assert not await internal_authorized(graph, 'ordinary-reader-token', reader=reader,
                                         validator=S3TokenValidator())
    assert calls == [('authority', MACHINE), ('authority', 'ordinary-reader-token')]
    with pytest.raises(native_reader.NativeReadRefusal):
        await reader.raw()  # No bucket fallback remains in the local profile.
    with pytest.raises(native_reader.NativeReadRefusal):
        await reader.legacy_ready()
