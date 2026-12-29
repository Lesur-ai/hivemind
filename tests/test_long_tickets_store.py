"""#1777: Graph's LONG commit tickets served from the authority store.

Existing-test search (PLAN-1777 §5): ``rg`` over tests/ for ``tickets/register``,
``remote.register``, ``RemoteCommit``, ``long.commit`` and ``STORE_ROUTES`` found the
ledger ticket suites (``runtime.control``) and the opt-in assembled proof
``test_native_long_1613`` only; no case serves a ticket from the store. Core runs the
real ``AuthMiddleware`` + ``GraphReadRouter`` over a real store ``AuthRuntime`` (as
``test_authority_reads``' integrated case); Graph is the real ``NativeCoreReader``,
``RemoteCommit`` and ``IngestQueueService`` (#1758's harness shape). Only the Neo4j/Qdrant
commit itself is doubled. Backends: fake, SQLite and PostgreSQL (``AUTHORITY_POSTGRES_DSN``).
"""
import asyncio
import contextlib
import json
import os
from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace
from uuid import UUID, uuid4, uuid5

import httpx
import pytest

from tests.test_automatic_ontology_product import product, graph_env  # noqa: F401

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.protocol import Audit
from hivemind_authority.sqlite import SQLiteAuthority

AT = '2026-11-03T20:00:00.000000Z'
INTERNAL, CALLER = 'internal-test', 'caller-test'
WORKER = dict(kind='graph', worker_instance_id=str(UUID(int=7001, version=4)),
              channel_session_id=str(UUID(int=7002, version=4)))


class Clock:
    def __init__(self, now=AT):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        from datetime import datetime, timedelta
        moved = datetime.strptime(self.now, '%Y-%m-%dT%H:%M:%S.%fZ') + timedelta(seconds=seconds)
        self.now = moved.strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def hashed(secret):
    return 'sha256:' + sha256(secret.encode()).hexdigest()


@pytest.fixture(params=('fake', 'sqlite', 'postgres'))
def backend(request, tmp_path):
    deployment = str(uuid4())
    if request.param == 'postgres':
        dsn = os.environ.get('AUTHORITY_POSTGRES_DSN')
        if not dsn:
            pytest.skip('PostgreSQL service proof requires AUTHORITY_POSTGRES_DSN')
        from hivemind_authority.postgres import PostgresAuthority
        store = PostgresAuthority(dsn, deployment, schema='long_tickets_' + uuid4().hex)
    elif request.param == 'sqlite':
        store = SQLiteAuthority(tmp_path / 'authority.sqlite', deployment)
    else:
        store = FakeAuthority(deployment)
    yield store
    close = getattr(store, 'close', None)  # the fake holds an in-memory image only
    if close is not None:
        close()


def install(store, mode):
    """The installer's rows (#1730) plus one managed agent with ``write`` on ``team``."""
    deployment = store.deployment_id
    ids = SimpleNamespace(tenant=str(uuid4()), agent=str(uuid4()), credential=str(uuid4()), grant=str(uuid4()),
                          internal_agent=str(uuid5(UUID(deployment), 'internal-long-agent')))

    def command(tx):
        tx.set_instance_id(str(uuid4()))
        tx.set_auth_mode(mode)
        tx.put('tenants', dict(tenant_id=ids.tenant, name='Default', status='active'))
        tx.set_default_tenant(ids.tenant)
        q = tx.scoped(ids.tenant)
        for agent, credential, kind, secret in ((ids.internal_agent, str(uuid5(UUID(deployment), 'internal-long-credential')),
                                                 'internal', INTERNAL), (ids.agent, ids.credential, 'agent', CALLER)):
            q.put('agents', dict(agent_id=agent, tenant_id=ids.tenant, name=secret, revision=1, kind='system',
                                 status='active', owner_user_id=None))
            q.put('credentials', dict(credential_id=credential, tenant_id=ids.tenant, kind=kind, principal_kind='agent',
                                      principal_id=agent, secret_hash=hashed(secret), not_after=None, revoked_at=None))
        tx.put('agent_operator_grants', dict(agent_id=ids.internal_agent, origin='install', created_by=None,
                                             revoked_at=None))
        q.put('spaces', dict(space_id='team', tenant_id=ids.tenant, owner_user_id=None, kind='common',
                             created_at=AT, retired_at=None, status='active', status_changed_at=AT))
        q.put('grants', dict(grant_id=ids.grant, tenant_id=ids.tenant, subject_kind='agent', subject_id=ids.agent,
                             scope_kind='space', scope_id='team', level='write', created_by=None, revoked_at=None))
    store.transact(None, 0, Audit(str(uuid4()), AT, 'system', deployment, 'system', deployment, 'install',
                                  'deployment', deployment, 'success'), command)
    return ids


def write(store, tenant, command):
    store.transact(tenant, store.store_version, Audit(str(uuid4()), AT, 'system', store.deployment_id, 'system',
                   store.deployment_id, 'fixture.write', 'deployment', store.deployment_id, 'success'), command)


@pytest.fixture
def core(backend, monkeypatch, request):
    """A ready store Core in ``mode`` (``on`` unless parametrized) behind its real internal routes."""
    from live_mem.auth.graph_read import GraphReadRouter
    from live_mem.auth.middleware import AuthMiddleware
    from live_mem.config import Settings
    from live_mem.core import auth_runtime, local_mode
    from live_mem.core.auth_runtime import AuthRuntime
    mode = getattr(request, 'param', 'on')
    ids = install(backend, mode)
    clock = Clock()
    runtime = AuthRuntime(Settings.model_construct(), None, None, clock, authority=backend)
    runtime.state, runtime.native_route_ready, runtime._configured_auth_mode = 'ready', mode == 'on', mode
    monkeypatch.setattr(local_mode, '_state', None)
    local_mode.admit_store_mode(backend, mode)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)

    async def root_must_not_be_read():
        raise AssertionError('store-mode Core must not observe the Root')
    runtime.current = root_must_not_be_read
    return SimpleNamespace(store=backend, runtime=runtime, ids=ids, clock=clock, mode=mode,
                           app=AuthMiddleware(GraphReadRouter(None)))


async def post(core, route, body, bearer=INTERNAL):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=core.app), base_url='http://core.test') as client:
        response = await client.post('/_internal/auth17/tickets/' + route, headers={'Authorization': 'Bearer ' + bearer},
                                     json=dict(version=1, deployment_id=core.store.deployment_id, **body))
        return response.status_code, response.json()


def register_body(core, **overrides):
    return dict(dict(parent_request_id=str(uuid4()), agent_id=core.ids.agent, credential_id=core.ids.credential,
                     association_revision=1, space_id='team', actions=['read', 'write'], worker=WORKER), **overrides)


def report_body(ticket, disposition, worker=WORKER):
    return dict(ticket_id=ticket, worker=worker, disposition=disposition, report_sha256='a' * 64,
                finished_at_utc=AT)


def rows(core, ticket):
    """The attempted, committed and refused rows of one ticket, by their deterministic identities."""
    event = str(uuid5(UUID(core.store.deployment_id), json.dumps(['long.commit', ticket], separators=(',', ':'))))
    ids = (str(uuid5(UUID(event), 'attempted')), event, str(uuid5(UUID(event), 'refused')))
    return core.store.read(None, lambda q: tuple(q.audit_event(i) for i in ids))


def unsettled(core):
    """The exporter's count of unresolved effects on ``team``, read in one store view."""
    from hivemind_authority.export import unsettled_space
    return core.store.read(None, lambda q: unsettled_space(getattr(q, 'store', core.store), 'team'))


def audit_count(core):
    def count(q):
        tail = q.audit_tail()
        return 0 if tail is None else tail['seq']
    return core.store.read(None, count)


@pytest.fixture
async def capture(core, monkeypatch, tmp_path):
    """A real, userless retained v2 capture over the existing store fixture."""
    from live_mem.core.storage import SQLiteStorageService
    from live_mem.config import Settings
    from live_mem.core.mid_archive import prepare_mid_archive
    from live_mem.core.auth_capture import reference
    from hivemind_authority.core_lease import CoreLease
    storage = SQLiteStorageService(Settings.model_construct(sqlite_path=str(tmp_path / 'capture-objects.db'),
        sqlite_deployment_id=core.store.deployment_id, sqlite_create=True))
    core.runtime.storage = storage
    lease, owner = CoreLease(core.store), str(uuid4())
    claim = lease.acquire(owner, core.clock(), lease_seconds=120)
    core.runtime._core_lease = SimpleNamespace(lease=lease, owner=owner, term=claim['term'],
        check=lambda: lease.check(owner, claim['term'], core.clock()),
        fail_stop=lambda: pytest.fail('unexpected Core lease failure'))
    meta = dict(space_id='team', created_at=AT)
    await storage.put_json('team/_meta.json', meta)
    preimage = 'team/2026-11-03T20-00-00-' + 'a' * 32
    raw = b'# Decisions\nThe contract is renewed annually.\n'
    await storage.put('_backups/' + preimage + '/bank/facts.md', raw.decode())
    documents = [dict(bank_path='facts.md', sha256=sha256(raw).hexdigest(), size_bytes=len(raw))]
    key = await prepare_mid_archive(storage, space_id='team', preimage_id=preimage, documents=documents)
    record = await storage.get_json(key)
    monkeypatch.setattr('live_mem.core.graph_bridge.get_storage', lambda: storage)
    yield SimpleNamespace(core=core, storage=storage, key=key, record=record, caller=reference(record))
    lease.release(owner, claim['term'], core.clock())
    await storage.close_exact_io()
    await storage.close_legacy_io()


async def test_retained_capture_uses_native_background_ticket_lifecycle(capture):
    c, core = capture, capture.core
    before = audit_count(core)
    status, decision = await post(core, 'capture-authorize', c.caller)
    assert status == 200 and decision['decision'] == 'allowed'
    assert c.caller['memory_id'] in decision['memory_ids'] and len(decision['memory_ids']) == 2
    assert audit_count(core) == before  # A proof read creates no authority or audit event.
    assert await post(core, 'capture-authorize', c.caller | {'capture_sha256': 'f' * 64}) == (
        403, {'error': 'control_authority'})
    status, ticket = await post(core, 'capture-register', c.caller | dict(
        parent_request_id=str(uuid4()), worker=WORKER))
    assert status == 200
    assert (await post(core, 'check', dict(ticket_id=ticket['ticket_id'], worker=WORKER)))[1]['decision'] == 'allowed'
    assert (await post(core, 'report', report_body(ticket['ticket_id'], 'settled')))[0] == 200
    attempted, committed, refused = rows(core, ticket['ticket_id'])
    assert attempted['actor_kind'] == committed['actor_kind'] == 'system' and refused is None
    assert committed['actor_id'] == committed['credential_id'] == core.store.deployment_id
    assert core.store.verify_audit() and not unsettled(core)


@pytest.mark.parametrize('changed', ['source', 'incarnation', 'pause', 'mode'])
async def test_capture_ticket_rechecks_its_source_and_current_background_policy(capture, changed):
    c, core = capture, capture.core
    status, ticket = await post(core, 'capture-register', c.caller | dict(
        parent_request_id=str(uuid4()), worker=WORKER))
    assert status == 200
    if changed == 'source':
        await c.storage.put('_backups/' + c.record['preimage_id'] + '/bank/facts.md', 'changed')
    elif changed == 'incarnation':
        await c.storage.put_json('team/_meta.json', dict(space_id='team', created_at='2026-11-04T20:00:00.000000Z'))
    elif changed == 'pause':
        from live_mem.core.store_maintenance import pause_space
        pause_space(core.store, INTERNAL, core.ids.tenant, 'team', 'fixture pause', at=AT,
                    event_id=str(uuid4()), operation_id=str(uuid4()), mode='background')
    else:
        restart_into(core, 'off', 'on')
    status, answer = await post(core, 'check', dict(ticket_id=ticket['ticket_id'], worker=WORKER))
    assert status == 200 and answer['decision'] == 'denied'
    attempted, committed, refused = rows(core, ticket['ticket_id'])
    assert attempted is not None and committed is None and refused['outcome'] == 'refused'
    assert core.store.verify_audit() and not unsettled(core)


async def test_capture_rpc_accepts_only_its_verified_archive_corpus(capture):
    import base64
    from mcp_memory.auth.capture_writer import permitted
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    c = capture
    status, proof = await post(c.core, 'capture-authorize', c.caller)
    assert status == 200
    raw = await c.storage.read_exact_bytes('_backups/' + c.record['preimage_id'] + '/bank/facts.md', max_bytes=1024)
    doc = MidArchiveProjector._payload(c.record, c.record['documents'][0], raw)
    args = dict(memory_id=proof['memory_ids'][1], documents=[doc], ontology='auto')
    allowed = lambda value: permitted(dict(capture=proof), dict(name='memory_ingest_batch_async', arguments=value))
    assert allowed(args)
    for changed in (dict(memory_id=proof['memory_ids'][0]), dict(replace_existing=True),
                    dict(documents=[doc, doc | {'source_path': 'foreign.md'}]),
                    dict(documents=[doc | {'content_base64': base64.b64encode(b'X' * len(raw)).decode()}])):
        assert not allowed(args | changed)


@pytest.mark.parametrize('creation', ['legacy', 'automatic'])
@pytest.mark.parametrize('epoch', [0, 2])
async def test_userless_projector_binds_and_crafts_through_native_core_and_graph(capture, product, monkeypatch, creation, epoch):
    """Real projector/bridge/RPC admission/server/constructor/jobs/tickets; external backends only doubled."""
    from live_mem.auth.context import graph_caller
    from live_mem.config import Settings
    from live_mem.core import graph_bridge
    from live_mem.core.engines import EngineRegistry
    from live_mem.core.engines.long_engine import LongEngine
    from live_mem.core.locks import LockManager
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    from mcp_memory.auth.context import bind_mcp_auth
    from mcp_memory.auth.native_reader import RemoteCommit
    from mcp_memory.core.models import Memory
    from tests.fakes.inference_fakes import prime_graph_settings_consumers
    c, core = capture, capture.core
    if epoch:
        from live_mem.core.local_mode import capture_job_context
        from live_mem.core.auth_capture import reference
        restart_into(core, 'off', 'on')
        c.record['mode_context'] = capture_job_context()
        await c.storage.put_json(c.key, c.record)
        c.caller = reference(c.record)
    if creation == 'automatic':
        from live_mem.core.ontology_setup import OntologySetup
        meta = await c.storage.get_json('team/_meta.json')
        await c.storage.put_json('team/_meta.json', meta | dict(ontology_setup=OntologySetup(mode='automatic').model_dump()))
    prime_graph_settings_consumers()
    settings = Settings.model_construct(long_embedded_url='http://graph.test/mcp', mid_auto_archive=True)
    core.runtime._personal_long_url = settings.long_embedded_url
    core.runtime.mid.ready = True
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr(graph_bridge, 'get_settings', lambda: settings)
    monkeypatch.setattr(RemoteCommit, '_finished', lambda self: core.clock())

    def installed_transport(*args, **kwargs):
        assert not kwargs['generate']  # Background projection never installs credentials.
        return INTERNAL
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', installed_transport)
    memories = {}
    async def create(**kwargs):
        memory = Memory(id=kwargs.pop('memory_id'), **kwargs, created_at=product.backend.node['created_at'])
        memories[memory.id] = memory
        return memory
    async def memory(memory_id):
        found = memories.get(memory_id)
        if found is not None and memory_id.startswith('mid_'):
            found.ontology = product.backend.node['ontology']
        return found
    async def listing():
        return [await memory(key) for key in memories]
    product.graph.create_memory, product.graph.get_memory = create, memory
    product.graph.list_memories = listing
    async def document_details(memory_id, doc_id=None, source_path=None):
        return next((dict(doc) for doc in product.graph_docs.values()
                     if doc['id'] == doc_id or source_path and doc['source_path'] == source_path), None)
    product.graph.get_document_details = document_details
    product.pause_first_extraction = True
    save_catalogue = product.graph.save_automatic_ontology
    catalogue_tickets = []
    async def audited_catalogue(*args, **kwargs):
        catalogue_tickets.append(unsettled(core))
        return await save_catalogue(*args, **kwargs)
    product.graph.save_automatic_ontology = audited_catalogue
    rpc = []
    async with graph_reader(core, monkeypatch) as reader:
        class Transport:
            async def call_tool(self, name, arguments):
                rpc.append(name)
                raw = json.dumps(graph_caller()).encode()
                auth = await reader.bridge(INTERNAL, raw)
                context = SimpleNamespace(method='tools/call', params=dict(name=name, arguments=arguments),
                    request=SimpleNamespace(scope=dict(auth=auth, auth17_bearer=INTERNAL, auth17_bridge=raw)))
                async def dispatch(_):
                    return await getattr(product.server, name)(**arguments)
                result = await bind_mcp_auth(context, dispatch)
                assert not result.get('isError'), (name, result)
                if name != 'document_get':
                    assert result.get('status') != 'error', (name, result)
                return result
        bridge = graph_bridge.GraphBridgeService(client_factory=lambda *a, **kw: Transport(),
                                                  url_validator=lambda *a, **kw: None)
        monkeypatch.setattr(graph_bridge, 'get_graph_bridge', lambda: bridge)
        worker = MidArchiveProjector(storage=c.storage, long_engine=LongEngine(bridge=bridge),
            registry=EngineRegistry(storage=c.storage), locks=LockManager(), clock=lambda: 2_000_000_000.)
        await worker.run_space('team')
        pending = await c.storage.get_json(c.key)
        assert pending is not None and pending['jobs'] and pending['error'] is None, (json.dumps(pending), rpc)
        await asyncio.wait_for(product.extraction_entered.wait(), timeout=5)
        product.extraction_release.set()
        await asyncio.wait_for(asyncio.gather(*product.queue._workers.values()), timeout=15)
        jobs = list(product.queue._jobs.values())
        assert jobs and all(job.status == 'succeeded' for job in jobs), [(j.status, j.error) for j in jobs]
        assert product.calls.count('d1') == 1 and 'freeze' in product.events
        assert catalogue_tickets and all(count == 1 for count in catalogue_tickets)
        assert product.graph_docs and product.vectors and product.extractions
        frozen = await product.graph.load_automatic_ontology(next(k for k in memories if k.startswith('mid_')))
        assert frozen['ontology_yaml'] and frozen['checkpoint']['diagnostics']['catalogue_sha256']
        # Restart the projector over the retained intent: no session, inference or duplicate ingest.
        prior = list(product.calls)
        pending['next_attempt_at'] = 0
        await c.storage.put_json(c.key, pending)
        await worker.run_space('team')
        assert await c.storage.get_json(c.key) is None
        assert product.calls == prior
    meta = await c.storage.get_json('team/_meta.json')
    marker = await c.storage.get_json(bridge._archive_binding_key('team', meta))
    assert marker['remote_created_at'] and marker['initial_preimage_id'] == c.record['preimage_id']
    assert {'memory_create', 'memory_ingest_batch_async', 'document_get'} <= set(rpc)
    assert c.storage._store.get('_backups/' + c.record['preimage_id'] + '/bank/facts.md').content
    assert core.store.verify_audit() and not unsettled(core)


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['fake', 'sqlite'], indirect=True)
@pytest.mark.parametrize('case', ['write', 'manage', 'read-only', 'wrong-space', 'unknown-space', 'owner-grant-removed',
                                  'agent-grant-removed', 'inactive', 'wrong-tenant', 'invalid-credential', 'revoked', 'ontology-mismatch'])
async def test_owned_agent_first_automatic_ingest_uses_native_store_tickets(capture, product, monkeypatch, case):
    """#2139: issued owned credential → public gate → first bind → real construction/tickets.

    Reuses the capture witness's SQLite object store/Core lease and product
    backends. No source, Core authorization, queue or construction is mocked.
    """
    from live_mem import server as core_server
    from live_mem.auth.context import current_token_info, graph_caller, check_manage_permission
    from live_mem.config import Settings
    from live_mem.core import engines, graph_bridge, storage
    from live_mem.core.auth_native import store_owned_agent, store_issue_credential
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.core.ontology_setup import OntologySetup
    from mcp_memory.auth.context import bind_mcp_auth
    from mcp_memory.auth.native_reader import RemoteCommit
    from mcp_memory.core.models import Memory
    from tests.test_automatic_ontology_product import documents
    from tests.fakes.inference_fakes import prime_graph_settings_consumers

    c, core = capture, capture.core
    user, session, owner_grant, agent, credential = (str(uuid4()) for _ in range(5))
    end = '2026-11-03T21:00:00.000000Z'
    def seed(tx):
        tx.put('users', dict(origin='local', user_id=user, status='active', email='owner@example.org',
            email_normalized='owner@example.org', created_at=AT, updated_at=AT))
        q = tx.scoped(core.ids.tenant)
        q.put('tenant_members', dict(tenant_id=core.ids.tenant, user_id=user, role='member'))
        q.put('browser_sessions', dict(session_id=session, tenant_id=core.ids.tenant, user_id=user,
            cookie_hash=hashed('owner'), csrf_hash=hashed('csrf'), auth_profile='local', connection_id=None,
            subject=None, authentication_at=AT, issued_at=AT, expires_at=end, original_not_after=end,
            updated_at=AT, revoked_at=None, parent_session_id=None))
        q.put('grants', dict(grant_id=owner_grant, tenant_id=core.ids.tenant, subject_kind='user', subject_id=user,
            scope_kind='space', scope_id='team', level='manage', created_by=user, revoked_at=None))
        q.put('spaces', dict(space_id='denied', tenant_id=core.ids.tenant, owner_user_id=None, kind='common',
            created_at=AT, status_changed_at=AT, retired_at=None, status='active'))
    write(core.store, None, seed)
    store_owned_agent(core.store, 'owner', 'csrf', core.clock(), str(uuid4()), agent, 'native-ingest',
        ({'resource_kind': 'space', 'resource_id': 'team', 'actions': ['read', 'write']},))
    issued = store_issue_credential(core.store, 'owner', 'csrf', core.clock(), str(uuid4()), agent, credential, end)
    info = await core.runtime.token_info(issued['secret'])
    assert info['agent_id'] == agent and info['credential_id'] == credential
    assert core.runtime.managed_capability_flags(info) == ()
    assert core.runtime.managed_actions(info, 'team') == frozenset({'read', 'write'})
    assert core.runtime.managed_actions(info, 'denied') == frozenset()
    if case in ('read-only', 'manage', 'agent-grant-removed'):
        def reduce(q):
            grant = next(row for row in q.scan('grants') if row['subject_kind'] == 'agent' and row['subject_id'] == agent)
            q.put('grants', dict(grant) | ({'revoked_at': AT} if case == 'agent-grant-removed'
                else {'level': 'read' if case == 'read-only' else 'manage'}))
        write(core.store, core.ids.tenant, reduce)
    elif case == 'owner-grant-removed':
        write(core.store, core.ids.tenant, lambda q: q.put('grants', dict(q.get('grants', (owner_grant,))) | {'revoked_at': AT}))
    elif case == 'revoked':
        write(core.store, core.ids.tenant, lambda q: q.put('credentials', dict(q.get('credentials', (credential,))) | {'revoked_at': AT}))
    elif case == 'inactive':
        write(core.store, core.ids.tenant, lambda q: q.put('agents', dict(q.get('agents', (agent,))) | {'status': 'suspended', 'revision': 2}))
    elif case == 'wrong-tenant':
        info = info | {'tenant_id': str(uuid4())}
    elif case == 'invalid-credential':
        info = info | {'credential_id': str(uuid4())}

    meta = dict(space_id='team', created_at=AT, ontology_setup=OntologySetup(mode='automatic').model_dump())
    await c.storage.put_json('team/_meta.json', meta)
    before = (await c.storage.read_exact_observation('team/_meta.json', max_bytes=1024 * 1024)).content
    prime_graph_settings_consumers()
    settings = Settings.model_construct(long_embedded_url='http://graph.test/mcp')
    core.runtime._personal_long_url, core.runtime.mid.ready = settings.long_embedded_url, True
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr(graph_bridge, 'get_settings', lambda: settings)
    monkeypatch.setattr(storage, 'get_storage', lambda: c.storage)
    monkeypatch.setattr(RemoteCommit, '_finished', lambda self: core.clock())
    def installed_transport(*args, **kwargs):
        assert not kwargs['generate']  # The managed writer never installs a machine secret.
        return INTERNAL
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', installed_transport)
    memories, rpc, catalogue_tickets, ticket_ids = {}, [], [], []
    async def create(**kwargs):
        memory = Memory(id=kwargs.pop('memory_id'), **kwargs, created_at=product.backend.node['created_at'])
        memories[memory.id] = memory
        return memory
    async def memory(memory_id):
        found = memories.get(memory_id)
        if found is not None:
            found.ontology = product.backend.node['ontology']
        return found
    async def listing():
        return [await memory(key) for key in memories]
    product.graph.create_memory, product.graph.get_memory, product.graph.list_memories = create, memory, listing
    original_save, original_open = product.graph.save_automatic_ontology, RemoteCommit.open
    async def audited_save(*args, **kwargs):
        catalogue_tickets.append(unsettled(core))
        return await original_save(*args, **kwargs)
    async def opened(ticket):
        result = await original_open(ticket)
        ticket_ids.append(ticket.ticket_id)
        return result
    product.graph.save_automatic_ontology = audited_save
    monkeypatch.setattr(RemoteCommit, 'open', opened)
    submitted = documents(2)
    async with graph_reader(core, monkeypatch) as reader:
        class Transport:
            async def call_tool(self, name, arguments):
                bound = graph_caller()
                rpc.append((name, dict(bound)))
                raw = json.dumps(bound).encode()
                auth = await reader.bridge(INTERNAL, raw)
                context = SimpleNamespace(method='tools/call', params=dict(name=name, arguments=arguments),
                    request=SimpleNamespace(scope=dict(auth=auth, auth17_bearer=INTERNAL, auth17_bridge=raw)))
                async def dispatch(_):
                    return await getattr(product.server, name)(**arguments)
                result = await bind_mcp_auth(context, dispatch)
                assert not result.get('isError'), (name, result)
                assert result.get('status') != 'error', (name, result)
                return result
        bridge = graph_bridge.GraphBridgeService(client_factory=lambda *a, **kw: Transport(),
            url_validator=lambda *a, **kw: None)
        registry = engines.EngineRegistry(storage=c.storage, bridge=bridge)
        monkeypatch.setattr(engines, 'get_engine_registry', lambda: registry)
        monkeypatch.setattr(graph_bridge, 'get_graph_bridge', lambda: bridge)
        token = current_token_info.set(info)
        try:
            assert check_manage_permission()['status'] == 'error'
            result = await core_server.mcp._tool_manager._tools['long_ingest_async'].fn(
                space_id='denied' if case == 'wrong-space' else 'missing' if case == 'unknown-space' else 'team',
                documents=submitted, options={'ontology': 'medical' if case == 'ontology-mismatch' else 'auto'})
            assert check_manage_permission()['status'] == 'error'
        finally:
            current_token_info.reset(token)
        if case not in ('write', 'manage'):
            assert result['status'] == 'error', result
            assert not rpc and not ticket_ids and not memories and not product.queue._jobs
            assert not product.graph_docs and not product.vectors and not product.stored
            assert (await c.storage.read_exact_observation('team/_meta.json', max_bytes=1024 * 1024)).content == before
            assert core.store.verify_audit() and not unsettled(core)
            return
        assert result['status'] == 'ok', result
        await asyncio.wait_for(asyncio.gather(*product.queue._workers.values()), timeout=15)
        jobs = [await product.queue.get_job(item['job_id']) for item in result['items']]
        assert len(jobs) == 2 and all(job['status'] == 'succeeded' for job in jobs), jobs
        assert {doc['source_path']: doc['hash'] for doc in product.graph_docs.values()} == {
            doc['source_path']: doc['sha256'] for doc in submitted}
        assert len(product.graph_docs) == len(product.vectors) == 2
        assert product.events.index('freeze') < product.events.index('s3_upload') < product.events.index('graph_document')
        assert product.events.count('freeze') == 1 and product.calls.count('d1') == 1
        # Same native-client option after freeze reuses the existing catalogue
        # and source deduplication; it never rebuilds or uploads a second time.
        calls, events, tickets = list(product.calls), list(product.events), list(ticket_ids)
        token = current_token_info.set(info)
        try:
            replay = await core_server.mcp._tool_manager._tools['long_ingest_async'].fn(
                space_id='team', documents=submitted, options={'ontology': 'auto'})
        finally:
            current_token_info.reset(token)
        assert replay['status'] == 'ok' and replay['counts']['skipped'] == 2, replay
        assert product.calls == calls and product.events == events and ticket_ids == tickets
        assert catalogue_tickets and all(count == 1 for count in catalogue_tickets)
        assert ticket_ids and all(rows(core, ticket)[0]['actor_id'] == agent for ticket in ticket_ids)
        assert all(rows(core, ticket)[1]['outcome'] == 'committed' and rows(core, ticket)[2] is None for ticket in ticket_ids)
        assert all(json.loads(rows(core, ticket)[0]['detail'])['actions'] == 'read,write' for ticket in ticket_ids)
    after = await c.storage.get_json('team/_meta.json')
    assert {k: v for k, v in after.items() if k != 'graph_memory'} == meta
    assert after['graph_memory']['memory_id'] == derive_memory_id('team')
    assert after['graph_memory']['binding'] == 'embedded'
    assert all(bound['agent_id'] == agent and bound['credential_id'] == credential
               and bound['level'] == ('read' if name == 'ontology_get' else 'write') for name, bound in rpc)
    assert {'memory_create', 'memory_ingest_batch_async'} <= {name for name, _ in rpc}
    assert core.store.verify_audit() and not unsettled(core)


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['fake', 'sqlite'], indirect=True)
@pytest.mark.parametrize('case', ['unbound', 'bound', 'read-only', 'volatile-write', 'empty-bank',
                                  'no-ontology-setup'])
async def test_agent_long_push_projects_its_bank_through_native_store_tickets(capture, product, monkeypatch, case):
    """#4408 (port of #4404): issued agent credential → public ``long_push`` gate → first bind → real admission/tickets.

    The gap the sibling Ingest test leaves: it enters through ``long_ingest_async``, whose gate sets the
    ingestion marker. ``long_push`` binds its own caller, so only this entry proves that the bank
    projection of a Read + write agent creates the embedded binding of a new shared space (``unbound``),
    and is admitted on a bound one (``bound``). This line has no ingestion mode, so main's ``setting-none`` case is absent.
    Same real pieces as the sibling: no source, Core authorization, queue or construction is mocked.
    """
    import base64
    from live_mem import server as core_server
    from live_mem.auth.context import current_token_info, graph_caller
    from live_mem.config import Settings
    from live_mem.core import engines, graph_bridge, storage
    from live_mem.core.auth_native import store_owned_agent, store_issue_credential
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.core.ontology_setup import OntologySetup
    from mcp_memory.auth.context import bind_mcp_auth
    from mcp_memory.auth.native_reader import RemoteCommit
    from mcp_memory.core.models import Memory
    from tests.test_automatic_ontology_product import documents
    from tests.fakes.inference_fakes import prime_graph_settings_consumers

    c, core = capture, capture.core
    user, session, owner_grant, agent, credential = (str(uuid4()) for _ in range(5))
    end = '2026-11-03T21:00:00.000000Z'
    def seed(tx):
        tx.put('users', dict(origin='local', user_id=user, status='active', email='owner@example.org',
            email_normalized='owner@example.org', created_at=AT, updated_at=AT))
        q = tx.scoped(core.ids.tenant)
        q.put('tenant_members', dict(tenant_id=core.ids.tenant, user_id=user, role='member'))
        q.put('browser_sessions', dict(session_id=session, tenant_id=core.ids.tenant, user_id=user,
            cookie_hash=hashed('owner'), csrf_hash=hashed('csrf'), auth_profile='local', connection_id=None,
            subject=None, authentication_at=AT, issued_at=AT, expires_at=end, original_not_after=end,
            updated_at=AT, revoked_at=None, parent_session_id=None))
        q.put('grants', dict(grant_id=owner_grant, tenant_id=core.ids.tenant, subject_kind='user', subject_id=user,
            scope_kind='space', scope_id='team', level='manage', created_by=user, revoked_at=None))
    write(core.store, None, seed)
    store_owned_agent(core.store, 'owner', 'csrf', core.clock(), str(uuid4()), agent, 'native-push',
        ({'resource_kind': 'space', 'resource_id': 'team', 'actions': ['read', 'write']},))
    issued = store_issue_credential(core.store, 'owner', 'csrf', core.clock(), str(uuid4()), agent, credential, end)
    info = await core.runtime.token_info(issued['secret'])
    assert core.runtime.managed_actions(info, 'team') == frozenset({'read', 'write'})
    if case == 'read-only':
        def reduce(q):
            grant = next(row for row in q.scan('grants') if row['subject_kind'] == 'agent' and row['subject_id'] == agent)
            q.put('grants', dict(grant) | {'level': 'read'})
        write(core.store, core.ids.tenant, reduce)

    meta = dict(space_id='team', created_at=AT, ontology_setup=OntologySetup(mode='automatic').model_dump())
    if case == 'no-ontology-setup':
        del meta['ontology_setup']
    await c.storage.put_json('team/_meta.json', meta)
    submitted = documents(2)
    bank = {} if case == 'empty-bank' else {
        'systemPatterns.md': base64.b64decode(submitted[0]['content_base64']).decode(),
        'techContext.md': base64.b64decode(submitted[1]['content_base64']).decode(),
        'activeContext.md': '# Current focus\nVolatile working notes.\n'}
    for name, content in bank.items():
        await c.storage.put('team/bank/' + name, content)
    before = (await c.storage.read_exact_observation('team/_meta.json', max_bytes=1024 * 1024)).content
    prime_graph_settings_consumers()
    settings = Settings.model_construct(long_embedded_url='http://graph.test/mcp',
                                        graph_push_volatile_files=['activeContext.md', 'progress.md'])
    core.runtime._personal_long_url, core.runtime.mid.ready = settings.long_embedded_url, True
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr(graph_bridge, 'get_settings', lambda: settings)
    monkeypatch.setattr(storage, 'get_storage', lambda: c.storage)
    monkeypatch.setattr(RemoteCommit, '_finished', lambda self: core.clock())
    def installed_transport(*args, **kwargs):
        assert not kwargs['generate']  # The managed writer never installs a machine secret.
        return INTERNAL
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', installed_transport)
    memories, rpc, ticket_ids = {}, [], []
    async def create(**kwargs):
        memory = Memory(id=kwargs.pop('memory_id'), **kwargs, created_at=product.backend.node['created_at'])
        memories[memory.id] = memory
        return memory
    async def memory(memory_id):
        found = memories.get(memory_id)
        if found is not None:
            found.ontology = product.backend.node['ontology']
        return found
    async def listing():
        return [await memory(key) for key in memories]
    product.graph.create_memory, product.graph.get_memory, product.graph.list_memories = create, memory, listing
    original_open = RemoteCommit.open
    async def opened(ticket):
        result = await original_open(ticket)
        ticket_ids.append(ticket.ticket_id)
        return result
    monkeypatch.setattr(RemoteCommit, 'open', opened)
    bank_paths = {'__hivemind_bank__/systemPatterns.md', '__hivemind_bank__/techContext.md'}
    async with graph_reader(core, monkeypatch) as reader:
        class Transport:
            async def call_tool(self, name, arguments):
                bound = graph_caller()
                rpc.append((name, dict(bound)))
                raw = json.dumps(bound).encode()
                auth = await reader.bridge(INTERNAL, raw)
                context = SimpleNamespace(method='tools/call', params=dict(name=name, arguments=arguments),
                    request=SimpleNamespace(scope=dict(auth=auth, auth17_bearer=INTERNAL, auth17_bridge=raw)))
                async def dispatch(_):
                    return await getattr(product.server, name)(**arguments)
                return await bind_mcp_auth(context, dispatch)
        bridge = graph_bridge.GraphBridgeService(client_factory=lambda *a, **kw: Transport(),
            url_validator=lambda *a, **kw: None)
        registry = engines.EngineRegistry(storage=c.storage, bridge=bridge)
        monkeypatch.setattr(engines, 'get_engine_registry', lambda: registry)
        monkeypatch.setattr(graph_bridge, 'get_graph_bridge', lambda: bridge)
        tools = core_server.mcp._tool_manager._tools

        async def as_agent(name, **arguments):
            token = current_token_info.set(info)
            try:
                return await tools[name].fn(space_id='team', **arguments)
            finally:
                current_token_info.reset(token)

        async def settle():
            await asyncio.wait_for(asyncio.gather(*product.queue._workers.values()), timeout=15)

        if case == 'bound':
            # The binding and its memory exist, made by the path that already works for this agent.
            first = await as_agent('long_ingest_async', documents=submitted, options={'ontology': 'auto'})
            assert first['status'] == 'ok', first
            await settle()
            rpc.clear()
        result = await as_agent('long_push', **({'include_volatile': True} if case == 'volatile-write' else {}))

        if case in ('read-only', 'volatile-write', 'empty-bank', 'no-ontology-setup'):
            if case == 'no-ontology-setup':
                assert result['status'] == 'error' and result['code'] == 'ontology_setup_required', result
            elif case == 'empty-bank':
                assert result['status'] == 'ok' and result['pushed'] == 0 and result['message'] == 'No bank files to push'
            else:
                # Refused by the level at Core's gate (write for the push, manage for volatile files).
                assert result['status'] == 'error' and result['message'] == "Access denied to space 'team'", result
            assert not rpc and not ticket_ids and not memories and not product.queue._jobs and not product.graph_docs
            assert (await c.storage.read_exact_observation('team/_meta.json', max_bytes=1024 * 1024)).content == before
            assert core.store.verify_audit() and not unsettled(core)
            return

        assert result['status'] == 'queued', result
        assert result['skipped_volatile'] == ['activeContext.md'] and result['errors'] == 0 and result['total'] == 2
        await settle()
        assert bank_paths <= {doc['source_path'] for doc in product.graph_docs.values()}
        assert 'activeContext.md' not in ''.join(doc['source_path'] for doc in product.graph_docs.values())
        # The same bank pushed again is admitted again and indexes nothing twice.
        documents_before, tickets_before = dict(product.graph_docs), list(ticket_ids)
        replay = await as_agent('long_push')
        assert replay['status'] == 'queued' and replay['errors'] == 0, replay
        await settle()
        assert product.graph_docs == documents_before and ticket_ids == tickets_before
        pushes = [(name, bound) for name, bound in rpc if name == 'memory_ingest_batch_async']
        assert len(pushes) == 2 and all(bound['agent_id'] == agent and bound['credential_id'] == credential
            and bound['level'] == 'write' and bound['ingest'] is True for _, bound in pushes), pushes
        assert ('memory_create' in {name for name, _ in rpc}) == (case != 'bound')
        assert ticket_ids and all(rows(core, ticket)[0]['actor_id'] == agent for ticket in ticket_ids)
        assert all(rows(core, ticket)[1]['outcome'] == 'committed' and rows(core, ticket)[2] is None for ticket in ticket_ids)
        assert all(json.loads(rows(core, ticket)[0]['detail'])['actions'] == 'read,write' for ticket in ticket_ids)
    after = await c.storage.get_json('team/_meta.json')
    assert {k: v for k, v in after.items() if k not in ('graph_memory', 'bank_mirror', 'last_graph_push')} == meta
    assert after['graph_memory']['memory_id'] == derive_memory_id('team')
    assert after['graph_memory']['binding'] == 'embedded'
    assert core.store.verify_audit() and not unsettled(core)


@pytest.mark.asyncio
async def test_a_ticket_lifecycle_is_one_audited_append_per_transition(core):
    """#1777 acceptance 3: register → check → report, each one store append, audited; replay refused."""
    version, before = core.store.store_version, audit_count(core)
    status, ticket = await post(core, 'register', register_body(core))
    assert status == 200 and set(ticket) == {'ticket_id', 'authority_epochs', 'issued_at_utc', 'deadline_at_utc'}
    assert ticket['authority_epochs'] == [] and UUID(ticket['ticket_id']).version == 4
    assert (ticket['issued_at_utc'], ticket['deadline_at_utc']) == (AT, '2026-11-03T20:00:30.000000Z')
    attempted, committed, refused = rows(core, ticket['ticket_id'])
    assert (attempted['outcome'], committed, refused) == ('attempted', None, None)
    assert (attempted['action'], attempted['actor_id'], attempted['credential_id'], attempted['target_kind'],
            attempted['target_id']) == ('long.commit', core.ids.agent, core.ids.credential, 'space', 'team')
    detail = json.loads(attempted['detail'])
    event = str(uuid5(UUID(core.store.deployment_id), json.dumps(['long.commit', ticket['ticket_id']], separators=(',', ':'))))
    assert detail == dict(space_id='team', attempt_id=ticket['ticket_id'], revision=1, actions='read,write',
                          worker_digest=sha256(json.dumps(WORKER, sort_keys=True, separators=(',', ':')).encode()).hexdigest(),
                          settles_event_id=event)
    check = dict(ticket_id=ticket['ticket_id'], worker=WORKER)
    assert await post(core, 'check', check) == (200, {'decision': 'allowed', 'reason': None,
                                                      'auth_mode': 'on', 'auth_mode_epoch': 0})
    assert audit_count(core) == before + 1  # a check that allows appends nothing
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled')) == (200, {'status': 'settled'})
    attempted, committed, refused = rows(core, ticket['ticket_id'])
    assert committed['outcome'] == 'committed' and refused is None
    assert json.loads(committed['detail']) == {k: v for k, v in detail.items() if k != 'settles_event_id'}
    # Replays: a settled ticket is never checked again; reports are idempotent or conflict.
    assert await post(core, 'check', check) == (403, {'error': 'control_ticket'})
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled')) == (200, {'status': 'settled'})
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'fenced')) == (200, {'status': 'conflict'})
    assert audit_count(core) == before + 2 and core.store.store_version == version  # memory rows only
    core.store.verify_audit()
    assert unsettled(core) == 0


DENIALS = {
    'credential-revoked': ('control_authority', lambda core: write(core.store, core.ids.tenant, lambda tx: tx.put(
        'credentials', dict(tx.get('credentials', (core.ids.credential,))) | {'revoked_at': AT}))),
    'grant-revoked': ('control_authority', lambda core: write(core.store, core.ids.tenant, lambda tx: tx.put(
        'grants', dict(tx.get('grants', (core.ids.grant,))) | {'revoked_at': AT}))),
    'agent-revision-moved': ('control_authority', lambda core: write(core.store, core.ids.tenant, lambda tx: tx.put(
        'agents', dict(tx.get('agents', (core.ids.agent,))) | {'revision': 2}))),
    'at-the-deadline': ('control_ticket', lambda core: core.clock.advance(30)),
    'past-the-deadline': ('control_ticket', lambda core: core.clock.advance(31)),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('name', sorted(DENIALS))
async def test_a_denied_check_settles_as_refused_and_no_commit_can_follow(core, name):
    """A stale ticket or lost authority is denied once, settled ``refused``, and a later commit
    report is a conflict: Graph fences, Core never records a commit after its own denial."""
    reason, change = DENIALS[name]
    _, ticket = await post(core, 'register', register_body(core))
    change(core)
    check = dict(ticket_id=ticket['ticket_id'], worker=WORKER)
    assert await post(core, 'check', check) == (200, {'decision': 'denied', 'reason': reason,
                                                      'auth_mode': 'on', 'auth_mode_epoch': 0})
    attempted, committed, refused = rows(core, ticket['ticket_id'])
    assert committed is None and refused['outcome'] == 'refused'
    assert json.loads(refused['detail']) == json.loads(attempted['detail'])
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled')) == (200, {'status': 'conflict'})
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'fenced')) == (200, {'status': 'settled'})
    assert await post(core, 'check', check) == (403, {'error': 'control_ticket'})
    assert rows(core, ticket['ticket_id'])[1] is None and unsettled(core) == 0  # refused settles the attempt
    core.store.verify_audit()


REGISTER_REFUSALS = {
    'action-not-granted': (dict(actions=['manage', 'read', 'write']), 403, 'control_authority'),
    'unknown-credential': (dict(credential_id=str(uuid4())), 403, 'control_authority'),
    'another-agent': (dict(agent_id=str(uuid4())), 403, 'control_authority'),
    'revision-mismatch': (dict(association_revision=2), 403, 'control_authority'),
    'unknown-space': (dict(space_id='elsewhere'), 403, 'control_authority'),
    'publication-binding': (dict(publication={'id': str(uuid4()), 'revision': 1}), 400, 'control_input'),
    'mesh-worker': (dict(worker=dict(kind='mesh', peer_id='peer', manifest_sha256='a' * 64)), 400, 'control_input'),
    'unknown-action': (dict(actions=['read', 'admin']), 400, 'control_input'),
    'no-action': (dict(actions=[]), 400, 'control_input'),
}


@pytest.mark.asyncio
@pytest.mark.parametrize('name', sorted(REGISTER_REFUSALS))
async def test_a_refused_registration_appends_nothing(core, name):
    overrides, status, error = REGISTER_REFUSALS[name]
    before = audit_count(core)
    assert await post(core, 'register', register_body(core, **overrides)) == (status, {'error': error})
    assert audit_count(core) == before


@pytest.mark.asyncio
async def test_a_ticket_is_bound_to_its_worker_and_its_deployment(core):
    _, ticket = await post(core, 'register', register_body(core))
    other = dict(WORKER, channel_session_id=str(uuid4()))
    assert await post(core, 'check', dict(ticket_id=ticket['ticket_id'], worker=other)) == (403, {'error': 'control_ticket'})
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled', other)) == (403, {'error': 'control_ticket'})
    assert await post(core, 'check', dict(ticket_id=str(uuid4()), worker=WORKER)) == (403, {'error': 'control_ticket'})
    assert rows(core, ticket['ticket_id'])[1:] == (None, None)
    # The transport must be Core's internal operator credential, never the caller's own bearer.
    assert (await post(core, 'register', register_body(core), bearer=CALLER))[0] == 401


@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['personal-register', 'legacy-read'])
async def test_routes_the_store_does_not_serve_answer_a_fixed_refusal(core, route):
    before = audit_count(core)
    assert await post(core, route, {}) == (503, {'error': 'control_state'})
    assert audit_count(core) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['common', 'personal'])
@pytest.mark.parametrize('target', ['primary', 'archive'])
async def test_native_agent_long_read_through_store_bridge(core, monkeypatch, kind, target):
    """#1922: real exposure, Core router/store and Graph reader; no Root or write grant.

    Only the already-tested archive-pin reader is doubled here; the final live
    DBaaS proof exercises its real persisted marker and the document resolver.
    """
    from live_mem.auth.context import current_token_info, graph_caller
    from live_mem.core.auth_policy import store_token_info
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.tools.exposure import _managed_personal_long_read

    binding, _ = owned_read_caller(core, kind)
    space = binding['space_id']
    primary, archive = derive_memory_id(space), 'mid_' + 'a' * 40
    async def pin(space, incarnation):
        assert (space, incarnation) == (binding['space_id'], AT)
        return [archive]
    monkeypatch.setattr(core.runtime, '_pinned_archive', pin)
    info = store_token_info(core.runtime.authority_reader(), 'native-read-caller', core.clock())
    before = audit_count(core)
    async with graph_reader(core, monkeypatch) as reader:
        async def read():
            caller = graph_caller()
            assert caller == dict(binding, level='read', ingest=False)
            # The existing resolver binds exactly the selected primary/archive.
            auth = await reader.bridge(INTERNAL, json.dumps(caller |
                {'memory_id': primary if target == 'primary' else archive}).encode())
            assert auth['permissions'] == ['read']
            assert set(auth['memory_ids']) == {primary, archive}
            assert 'job_access' not in auth  # Agent reads retain the existing job visibility.
            return {'status': 'ok'}
        token = current_token_info.set(info)
        try:
            assert await _managed_personal_long_read(read, space, (), {}) == {'status': 'ok'}
        finally:
            current_token_info.reset(token)
    assert graph_caller() is None
    assert audit_count(core) == before


def owned_read_caller(core, kind='common'):
    """Create owned identities normally; agent/space kinds are immutable."""
    owner = browser_caller(core, level='read')['user_id']
    agent, credential = str(uuid4()), str(uuid4())
    space = 'read-space'
    def seed(q):
        q.put('agents', dict(agent_id=agent, tenant_id=core.ids.tenant, name='Reader',
            revision=1, kind='owned', status='active', owner_user_id=owner))
        q.put('credentials', dict(credential_id=credential, tenant_id=core.ids.tenant,
            kind='agent', principal_kind='agent', principal_id=agent,
            secret_hash=hashed('native-read-caller'), not_after=None, revoked_at=None))
        q.put('spaces', dict(space_id=space, tenant_id=core.ids.tenant,
            owner_user_id=owner if kind == 'personal' else None, kind=kind, created_at=AT, retired_at=None, status='active', status_changed_at=AT))
        for subject, identifier in (('agent', agent), ('user', owner)):
            q.put('grants', dict(grant_id=str(uuid4()), tenant_id=core.ids.tenant,
                subject_kind=subject, subject_id=identifier, scope_kind='space', scope_id=space,
                level='read', created_by=owner, revoked_at=None))
    write(core.store, core.ids.tenant, seed)
    return dict(agent_id=agent, credential_id=credential, association_revision=1,
                space_id=space), owner


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['credential-revoked', 'credential-expired', 'agent-grant',
    'owner-grant', 'owner-suspended', 'membership', 'revision', 'space-retiring',
    'wrong-agent', 'wrong-space', 'wrong-memory', 'unpinned-archive', 'wrong-tenant'])
async def test_native_agent_long_read_revalidates_before_dispatch(core, monkeypatch, fault):
    """A previously admitted read must not disclose after current authority changes."""
    from live_mem.core.memory_id import derive_memory_id
    from mcp_memory.auth.context import bind_mcp_auth
    binding, owner = owned_read_caller(core)
    primary, archive = derive_memory_id(binding['space_id']), 'mid_' + 'a' * 40
    async def pin(space, incarnation):
        assert (space, incarnation) == (binding['space_id'], AT)
        return [archive]
    monkeypatch.setattr(core.runtime, '_pinned_archive', pin)
    caller = dict(binding, memory_id=primary, level='read', ingest=False)
    async with graph_reader(core, monkeypatch) as reader:
        auth = await reader.bridge(INTERNAL, json.dumps(caller).encode())
        assert set(auth['memory_ids']) == {primary, archive}
        if fault in ('credential-revoked', 'credential-expired'):
            change = {'revoked_at': AT} if fault.endswith('revoked') else {'not_after': AT}
            write(core.store, core.ids.tenant, lambda q: q.put('credentials', dict(q.get(
                'credentials', (binding['credential_id'],))) | change))
        elif fault in ('agent-grant', 'owner-grant'):
            subject = binding['agent_id'] if fault == 'agent-grant' else owner
            def revoke(q):
                grant = next(g for g in q.scan('grants')
                    if g['subject_id'] == subject and g['scope_id'] == binding['space_id'])
                q.put('grants', dict(grant) | {'revoked_at': AT})
            write(core.store, core.ids.tenant, revoke)
        elif fault == 'owner-suspended':
            write(core.store, None, lambda q: q.put('users', dict(q.get(
                'users', (owner,))) | {'status': 'suspended'}))
        elif fault == 'membership':
            write(core.store, core.ids.tenant, lambda q: q.put('tenant_members', dict(q.get(
                'tenant_members', (core.ids.tenant, owner))) | {'revoked_at': AT}))
        elif fault == 'revision':
            write(core.store, core.ids.tenant, lambda q: q.put('agents', dict(q.get(
                'agents', (binding['agent_id'],))) | {'revision': 2}))
        elif fault == 'space-retiring':
            write(core.store, core.ids.tenant, lambda q: q.put('spaces', dict(q.get(
                'spaces', (binding['space_id'],))) | {'status': 'retiring'}))
        elif fault == 'wrong-agent':
            caller['agent_id'] = str(uuid4())
        elif fault == 'wrong-space':
            caller.update(space_id='team', memory_id=derive_memory_id('team'))
        elif fault in ('wrong-memory', 'unpinned-archive'):
            caller['memory_id'] = derive_memory_id('elsewhere') if fault == 'wrong-memory' else 'mid_' + 'b' * 40
        else:
            tenant = str(uuid4())
            def other(q):
                q.put('tenants', dict(tenant_id=tenant, name='Foreign', status='active'))
                q.scoped(tenant).put('spaces', dict(space_id='foreign', tenant_id=tenant,
                    owner_user_id=None, kind='common', created_at=AT, retired_at=None,
                    status='active', status_changed_at=AT))
            write(core.store, None, other)
            caller.update(space_id='foreign', memory_id=derive_memory_id('foreign'))
        before = audit_count(core)
        scope = dict(auth=auth, auth17_bearer=INTERNAL,
                     auth17_bridge=json.dumps(caller).encode())
        context = SimpleNamespace(request=SimpleNamespace(scope=scope), method='tools/call',
            params={'name': 'memory_query', 'arguments': {'memory_id': primary}})
        async def must_not_disclose(_):
            raise AssertionError('Revoked or misbound read reached the data handler')
        result = await bind_mcp_auth(context, must_not_disclose)
        assert result['isError'] is True
        assert json.loads(result['content'][0]['text']) == {
            'status': 'error', 'message': 'auth17_bridge_refused'}
        assert audit_count(core) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['empty', 'extra-field', 'transport',
    'transport-identity', 'revision-type', 'wrong-memory'])
async def test_native_agent_read_ticket_requires_its_closed_transport(core, monkeypatch, fault):
    from live_mem.core.memory_id import derive_memory_id
    binding, _ = owned_read_caller(core)
    async def pin(*_):
        return []
    monkeypatch.setattr(core.runtime, '_pinned_archive', pin)
    body = dict(binding, memory_id=derive_memory_id(binding['space_id']))
    if fault == 'empty':
        body = {}
    elif fault == 'extra-field':
        body['actions'] = ['read', 'write']
    elif fault == 'transport-identity':
        credential = next(c for c in core.runtime.authority_reader().scoped(core.ids.tenant).scan('credentials')
                          if c['principal_id'] == core.ids.internal_agent)
        body.update(agent_id=core.ids.internal_agent, credential_id=credential['credential_id'])
    elif fault == 'revision-type':
        body['association_revision'] = True
    elif fault == 'wrong-memory':
        body['memory_id'] = derive_memory_id('elsewhere')
    before = audit_count(core)
    status, result = await post(core, 'personal-read', body,
        bearer='native-read-caller' if fault == 'transport' else INTERNAL)
    code = ('auth_runtime_authority' if fault == 'transport' else
            'control_authority' if fault in ('transport-identity', 'wrong-memory') else
            'control_input' if fault == 'revision-type' else 'auth_runtime_input')
    assert (status, result) == (401 if fault == 'transport' else
                              403 if fault in ('transport-identity', 'wrong-memory') else 400,
                              {'error': code})
    assert audit_count(core) == before


@pytest.mark.asyncio
@pytest.mark.parametrize('core', ['off'], indirect=True)
async def test_an_off_store_issues_no_ticket(core):
    before = audit_count(core)
    status, body = await post(core, 'register', register_body(core))
    assert (status, body) == (403, {'error': 'auth_runtime_authority'})
    assert audit_count(core) == before


@contextlib.asynccontextmanager
async def graph_reader(core, monkeypatch):
    """The real Graph reader, started against this Core; it must never read a Root or the mode record."""
    from mcp_memory.auth import local_mode_gate, native_reader
    from mcp_memory.auth.native_reader import NativeCoreReader
    from mcp_memory.auth.s3_token_validator import S3TokenValidator

    def never(*args, **kwargs):
        raise AssertionError('a store deployment read the Root or the S3 mode record')
    async def never_async(*args, **kwargs):
        never()
    monkeypatch.setattr(local_mode_gate, 'read_transport_bundle', never)
    monkeypatch.setattr(local_mode_gate, '_read_record', never)
    settings = SimpleNamespace(hivemind_auth_core_url='http://core.test', hivemind_auth_deployment_id=core.store.deployment_id,
                               hivemind_auth_transport_token=INTERNAL)
    reader = NativeCoreReader(settings, validator=S3TokenValidator(read_tokens_json=never_async),
                              client=httpx.AsyncClient(transport=httpx.ASGITransport(app=core.app),
                                                       base_url='http://core.test'))
    await reader.start()
    monkeypatch.setattr(native_reader, '_reader', reader)
    try:
        yield reader
    finally:
        await reader.close()


@pytest.mark.asyncio
async def test_owned_ticket_pool_renews_and_retains_register_check_report_authority(core, monkeypatch):
    """#1940: real HTTP and middleware, current rights and audit, no POST replay."""
    from unittest.mock import AsyncMock
    from mcp_memory.auth.native_reader import NativeCoreReader, TicketDenied
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    from tests.test_graph_store_authority import idle_boundary_http

    async with idle_boundary_http(core.app, monkeypatch) as (url, traffic, clock):
        settings = SimpleNamespace(hivemind_auth_core_url=url, hivemind_auth_deployment_id=core.store.deployment_id,
                                   hivemind_auth_transport_token=INTERNAL)
        reader = NativeCoreReader(settings, validator=S3TokenValidator(read_tokens_json=lambda: None))
        await reader.start()
        try:
            ticket = await reader.ticket('register', register_body(core))
            old_port = traffic[-1]['port']
            assert len(clock.protocols) == 1  # startup and register really reused TCP
            clock.now += 4.99
            clock.armed = True
            check = dict(ticket_id=ticket['ticket_id'], worker=WORKER)
            assert (await reader.ticket('check', check))['decision'] == 'allowed'
            assert traffic[-1]['port'] != old_port and clock.closures == 0
            clock.armed = False
            DENIALS['grant-revoked'][1](core)
            assert (await reader.ticket('check', check)) == dict(decision='denied', reason='control_authority',
                                                               auth_mode='on', auth_mode_epoch=0)
            assert await reader.ticket('report', report_body(ticket['ticket_id'], 'fenced')) == {'status': 'settled'}
            assert await reader.ticket('report', report_body(ticket['ticket_id'], 'settled')) == {'status': 'conflict'}
            assert rows(core, ticket['ticket_id'])[1] is None and unsettled(core) == 0
            before = len(traffic)
            with pytest.raises(TicketDenied, match='^auth17_ticket_denied$'):
                await reader.ticket('register', register_body(core))
            assert len(traffic) == before + 1 and traffic[-1]['status'] == 403
            # A lost report remains unavailable, never retried by Graph.
            clock.armed = clock.force = True
            sending = AsyncMock(wraps=reader.client.post)
            monkeypatch.setattr(reader.client, 'post', sending)
            with pytest.raises(TicketDenied, match='^auth17_ticket_unavailable$'):
                await reader.ticket('report', report_body(ticket['ticket_id'], 'fenced'))
            assert sending.await_count == 1 and clock.closures >= 1
            core.store.verify_audit()
        finally:
            await reader.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('principal', ['agent', 'session', 'capture'])
async def test_long_ingest_end_to_end_on_the_store_without_a_root(core, monkeypatch, principal, capture):
    """#1777 acceptance 3: Core's bridged caller → Graph job → register → commit → report, no Root."""
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, prime_graph_settings_consumers
    apply_graph_memory_baseline_env(monkeypatch)
    prime_graph_settings_consumers()
    from mcp_memory.core import ingest_queue as module
    from mcp_memory.auth.native_reader import RemoteCommit
    from live_mem.core.memory_id import derive_memory_id
    monkeypatch.setattr(RemoteCommit, '_finished', lambda self: core.clock())
    commits = []

    async def resolve(memory_id, source_path, sha, replace_existing):
        return {'action': 'ingest', 'norm_source_path': source_path, 'reason': 'new'}

    async def pipeline(**kwargs):
        ticket = kwargs['commit_ticket']
        await ticket.open()
        commits.append((ticket.ticket_id, ticket.worker))  # the Neo4j/Qdrant commit is the doubled step
        await ticket.settled({'memory_id': kwargs['memory_id'], 'document_id': 'doc'})
        return {'status': 'ok', 'document_id': 'doc'}
    monkeypatch.setattr(module, 'resolve_ingestion', resolve)
    monkeypatch.setattr(module, 'run_ingest_pipeline', pipeline)
    async with graph_reader(core, monkeypatch) as reader:
        assert reader.store and reader.mode_context == ('on', 0)
        caller = dict(agent_id=core.ids.agent, credential_id=core.ids.credential, association_revision=1,
                      space_id='team', memory_id=derive_memory_id('team'), level='write', ingest=True)
        if principal == 'session':
            caller = browser_caller(core) | {'operation': 'long_ingest_async'}
            auth = await reader.session_bridge(INTERNAL, json.dumps(caller).encode())
        elif principal == 'capture':
            caller = capture.caller
            auth = await reader.bridge(INTERNAL, json.dumps(caller).encode())
        else:
            auth = await reader.bridge(INTERNAL, json.dumps(caller).encode())
        queue = module.IngestQueueService()
        result = await queue.submit(memory_id=caller['memory_id'], content=b'text', filename='a.md',
                                    sha256=sha256(b'text').hexdigest(), source_path='a.md', replace_existing=False,
                                    commit_caller=auth['caller'])
        job = queue._jobs[result['job_id']]
        for _ in range(500):
            if job.status not in ('queued', 'running'):
                break
            await asyncio.sleep(0.01)
        assert (job.status, job.error) == ('succeeded', None) and len(commits) == 1
        ticket_id, worker = commits[0]
        attempted, committed, refused = rows(core, ticket_id)
        assert attempted['outcome'] == 'attempted' and committed['outcome'] == 'committed' and refused is None
        assert attempted['actor_id'] == (core.store.deployment_id if principal == 'capture' else
                                        caller['user_id'] if principal == 'session' else core.ids.agent)
        assert json.loads(attempted['detail'])['actions'] == 'read,write'
        # The same worker replaying its settled ticket is refused before any commit.
        from mcp_memory.auth.native_reader import TicketDenied
        with pytest.raises(TicketDenied, match='^auth17_ticket_denied$'):
            await reader.ticket('check', dict(ticket_id=ticket_id, worker=worker))
    core.store.verify_audit()


def restart_into(core, *modes):
    """Audited transitions of a stopped Core, then a Core process admitting the new window."""
    from live_mem.core import local_mode
    for mode in modes:
        core.store.transact(None, core.store.store_version, Audit(str(uuid4()), AT, 'system', core.store.deployment_id,
            'system', core.store.deployment_id, 'authority.auth_mode', 'deployment', core.store.deployment_id,
            'success'), lambda tx, mode=mode: tx.set_auth_mode(mode))
    local_mode.admit_store_mode(core.store, modes[-1])
    core.runtime._configured_auth_mode = modes[-1]


@pytest.mark.asyncio
async def test_a_job_from_the_pinned_window_never_commits_after_core_restarts_into_another(core, monkeypatch):
    """Round-1 finding 1: an unmarked on/0 job has no epoch gate of its own; Core restarted into on/2
    between job start and commit admits its own window, so Graph refuses the check's other window,
    fences the ticket (the report still lands) and keeps every later call closed."""
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, prime_graph_settings_consumers
    apply_graph_memory_baseline_env(monkeypatch)
    prime_graph_settings_consumers()
    from mcp_memory.core import ingest_queue as module
    from mcp_memory.auth.native_reader import NativeReadRefusal, RemoteCommit, TicketDenied
    from live_mem.core.memory_id import derive_memory_id
    monkeypatch.setattr(RemoteCommit, '_finished', lambda self: core.clock())
    tickets, commits = [], []

    async def resolve(memory_id, source_path, sha, replace_existing):
        return {'action': 'ingest', 'norm_source_path': source_path, 'reason': 'new'}

    async def pipeline(**kwargs):
        ticket = kwargs['commit_ticket']
        restart_into(core, 'off', 'on')  # Core stopped, off/1, on/2, restarted: grants unchanged
        try:
            await ticket.open()
        except TicketDenied as denied:
            tickets.append(ticket.ticket_id)
            return {'status': 'error', 'code': str(denied), 'message': 'denied'}
        commits.append(ticket.ticket_id)
        return {'status': 'ok', 'document_id': 'doc'}
    monkeypatch.setattr(module, 'resolve_ingestion', resolve)
    monkeypatch.setattr(module, 'run_ingest_pipeline', pipeline)
    async with graph_reader(core, monkeypatch) as reader:
        caller = dict(agent_id=core.ids.agent, credential_id=core.ids.credential, association_revision=1,
                      space_id='team', memory_id=derive_memory_id('team'), level='write', ingest=True)
        auth = await reader.bridge(INTERNAL, json.dumps(caller).encode())
        queue = module.IngestQueueService()
        result = await queue.submit(memory_id=caller['memory_id'], content=b'text', filename='a.md',
                                    sha256=sha256(b'text').hexdigest(), source_path='a.md', replace_existing=False,
                                    commit_caller=auth['caller'])
        job = queue._jobs[result['job_id']]
        for _ in range(500):
            if job.status not in ('queued', 'running'):
                break
            await asyncio.sleep(0.01)
        assert commits == [] and len(tickets) == 1 and job.status != 'succeeded'
        attempted, committed, refused = rows(core, tickets[0])
        assert attempted is not None and committed is None and refused['outcome'] == 'refused'
        assert unsettled(core) == 0  # the fenced report settled the attempt
        assert reader.mode_context == ('on', 0)
        with pytest.raises(NativeReadRefusal):
            await reader.check(None, _startup=True)  # latched until Graph restarts


@pytest.mark.asyncio
async def test_registration_racing_maintenance_pause_never_appends(core, monkeypatch):
    """Registration must order its durable attempt with closure of the pause barrier."""
    from live_mem.core import long_tickets
    from live_mem.core.store_maintenance import pause_scopes
    authority = long_tickets._authority
    operation = str(uuid4())
    def pause_after_check(*args, **kwargs):
        result = authority(*args, **kwargs)
        assert result is None
        pause_scopes(core.store, INTERNAL, core.ids.tenant, ['team'], at=AT,
                     event_id=str(uuid4()), operation_id=operation, mode='all', reason='online maintenance')
        return result
    monkeypatch.setattr(long_tickets, '_authority', pause_after_check)
    before = audit_count(core)
    status, result = await post(core, 'register', register_body(core))
    assert status == 503 and result['error'] == 'control_state'
    assert audit_count(core) == before + 1 and unsettled(core) == 0


@pytest.mark.asyncio
async def test_pending_long_blocks_resume_until_graph_reports_during_pause(core):
    """A pre-pause LONG ticket remains recoverable through its real report route."""
    from live_mem.core.auth_policy import RuntimeRefusal
    from live_mem.core.store_maintenance import pause_scopes, resume_operation
    status, ticket = await post(core, 'register', register_body(core))
    assert status == 200
    assert (await post(core, 'check', {'ticket_id': ticket['ticket_id'], 'worker': WORKER}))[1]['decision'] == 'allowed'
    operation = str(uuid4())
    pause_scopes(core.store, INTERNAL, core.ids.tenant, ['team'], at=AT,
                 event_id=str(uuid4()), operation_id=operation, mode='all', reason='online maintenance')
    with pytest.raises(RuntimeRefusal, match='^maintenance_unsettled$'):
        resume_operation(core.store, INTERNAL, core.ids.tenant, at=AT, event_id=str(uuid4()), operation_id=operation)
    assert unsettled(core) == 1
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled')) == (200, {'status': 'settled'})
    assert unsettled(core) == 0
    assert resume_operation(core.store, INTERNAL, core.ids.tenant, at=AT, event_id=str(uuid4()), operation_id=operation)
    assert core.store.verify_audit()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['all', 'background'])
async def test_operator_resolves_lost_long_report_after_ticket_deadline(core, monkeypatch, mode):
    from live_mem.core.auth_policy import RuntimeRefusal
    from live_mem.core.store_maintenance import pause_scopes, resume_operation, maintenance_status
    from live_mem.auth import store_maintenance as route
    from hivemind_authority.core_lease import CoreLease
    owner, lease = str(uuid4()), CoreLease(core.store)
    claim = lease.acquire(owner, AT, lease_seconds=120)
    core.runtime._core_lease = SimpleNamespace(lease=lease, owner=owner, term=claim['term'])
    if isinstance(core.store, FakeAuthority):
        async def fake_run(call, *args, **kwargs):
            return call(*args, **kwargs)
        monkeypatch.setattr(route, '_run', fake_run)
    status, ticket = await post(core, 'register', register_body(core))
    assert status == 200
    assert (await post(core, 'check', {'ticket_id': ticket['ticket_id'], 'worker': WORKER}))[1]['decision'] == 'allowed'
    attempted, _, _ = rows(core, ticket['ticket_id'])
    original = json.loads(attempted['detail'])['settles_event_id']
    operation = str(uuid4())
    pause_scopes(core.store, INTERNAL, core.ids.tenant, ['team'], at=AT,
                 event_id=str(uuid4()), operation_id=operation, mode=mode, reason='online maintenance')
    from live_mem.core.auth_policy import store_internal_operator
    from hivemind_authority.protocol import StoreError
    operator = core.store.read(None, lambda q: store_internal_operator(q, hashed(INTERNAL), AT))
    forged = Audit(str(uuid4()), AT, 'agent', operator.principal_id, 'internal', operator.credential_id,
                   'long.settle_operator', 'space', 'team', 'refused',
                   json.dumps({'reason': 'report lost', 'settles_event_id': original}, sort_keys=True, separators=(',', ':')))
    with pytest.raises(StoreError):
        core.store.append_audit(forged)
    summary = maintenance_status(core.store, INTERNAL, core.ids.tenant, at=AT, operation_id=operation)
    assert summary['pending_long'] == [{'event_id': original, 'space_id': 'team',
                                        'settleable_at': '2026-11-03T20:00:30.000000Z'}]
    with pytest.raises(RuntimeRefusal, match='^maintenance_unsettled$'):
        resume_operation(core.store, INTERNAL, core.ids.tenant, at=AT, event_id=str(uuid4()), operation_id=operation)
    async def fallback(scope, receive, send):
        raise AssertionError('unexpected fallback')
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=route.MaintenanceRouter(fallback)),
                                 base_url='http://test', headers={'Authorization': 'Bearer ' + INTERNAL}) as client:
        status = await client.post('/api/maintenance', json={'action': 'status', 'operation_id': operation})
        assert status.status_code == 200 and status.json()['pending_long'] == summary['pending_long']
        body = dict(action='settle', event_id=original, outcome='refused', reason='report lost')
        assert (await client.post('/api/maintenance', json=body | {'outcome': 'committed'})).status_code == 409
        too_early = await client.post('/api/maintenance', json=body)
        assert too_early.status_code == 409 and too_early.json()['error'] == 'settle_too_early'
        core.clock.advance(30)
        assert (await client.post('/api/maintenance', json=body)).status_code == 200
    assert resume_operation(core.store, INTERNAL, core.ids.tenant, at=core.clock(), event_id=str(uuid4()), operation_id=operation)
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled')) == (200, {'status': 'conflict'})
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'fenced')) == (200, {'status': 'conflict'})
    from hivemind_authority.protocol import StoreError
    details = json.loads(attempted['detail'])
    details.pop('settles_event_id')
    late = Audit(original, core.clock(), attempted['actor_kind'], attempted['actor_id'],
                 attempted['credential_kind'], attempted['credential_id'], 'long.commit', 'space', 'team',
                 'committed', json.dumps(details, sort_keys=True, separators=(',', ':')))
    with pytest.raises(StoreError):
        core.store.append_audit(late)
    assert core.store.verify_audit()


@pytest.mark.asyncio
async def test_operator_settlement_wins_race_with_graph_report(core, monkeypatch):
    from live_mem.core import long_tickets
    from live_mem.core.store_maintenance import pause_scopes, settle_attempt
    _, ticket = await post(core, 'register', register_body(core))
    assert (await post(core, 'check', {'ticket_id': ticket['ticket_id'], 'worker': WORKER}))[1]['decision'] == 'allowed'
    attempted, _, _ = rows(core, ticket['ticket_id'])
    original = json.loads(attempted['detail'])['settles_event_id']
    pause_scopes(core.store, INTERNAL, core.ids.tenant, ['team'], at=AT, event_id=str(uuid4()),
                 operation_id=str(uuid4()), mode='all', reason='online maintenance')
    core.clock.advance(30)
    append = long_tickets._append
    def interleave(runtime, audit, **kwargs):
        if audit.outcome == 'committed':
            settle_attempt(core.store, INTERNAL, core.ids.tenant, original, 'refused', 'report lost',
                           at=core.clock(), event_id=str(uuid4()))
        return append(runtime, audit, **kwargs)
    monkeypatch.setattr(long_tickets, '_append', interleave)
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled')) == (200, {'status': 'conflict'})
    assert rows(core, ticket['ticket_id'])[1] is None and core.store.verify_audit()


# #1841 search: existing browser LONG tests prove reads/header scoping only;
# this extends the store ticket harness through the missing human write path.
def browser_caller(core, level='manage'):
    from live_mem.core.memory_id import derive_memory_id
    user, session, grant = (str(uuid4()) for _ in range(3))
    def seed(tx):
        tx.put('users', dict(user_id=user, status='active', origin='local', email='owner@example.org',
            email_normalized='owner@example.org', created_at=AT, updated_at=AT))
        q = tx.scoped(core.ids.tenant)
        q.put('tenant_members', dict(tenant_id=core.ids.tenant, user_id=user, role='member'))
        q.put('browser_sessions', dict(session_id=session, tenant_id=core.ids.tenant, user_id=user,
            cookie_hash=hashed('owner-cookie'), csrf_hash=hashed('owner-csrf'), auth_profile='local',
            connection_id=None, subject=None, authentication_at=AT, issued_at=AT,
            expires_at='2026-11-04T20:00:00.000000Z', original_not_after='2026-11-04T20:00:00.000000Z',
            updated_at=AT, revoked_at=None, parent_session_id=None))
        if level == 'operator':
            tx.put('operator_grants', dict(user_id=user, created_by=None, revoked_at=None))
        else:
            q.put('grants', dict(grant_id=grant, tenant_id=core.ids.tenant, subject_kind='user', subject_id=user,
                scope_kind='space', scope_id='team', level=level, created_by=user, revoked_at=None))
    write(core.store, None, seed)
    core.runtime.mid.ready = True
    return dict(session_id=session, user_id=user, binding_id=None, space_id='team',
                memory_id=derive_memory_id('team'), operation='long_push', level='write')


@pytest.mark.asyncio
@pytest.mark.parametrize('backend', ['sqlite'], indirect=True)
async def test_operator_memory_overview_large_tenant_reaches_last_incident(core, monkeypatch):
    from live_mem.core import auth_portal, operator_health

    caller = browser_caller(core, 'operator')
    expected = {f'space-{i:04}' for i in range(1024)} | {'team'}
    projects = {str(UUID(int=i + 1)) for i in range(1089)}
    def seed(tx):
        q = tx.scoped(core.ids.tenant)
        template = q.get('spaces', ('team',))
        for sid in sorted(expected - {'team'}):
            q.put('spaces', dict(template, space_id=sid))
        for project in sorted(projects):
            q.put('projects', dict(tenant_id=core.ids.tenant, project_id=project, name=project))
    write(core.store, None, seed)
    seen, observed_projects = [], []
    cursor = ''
    while cursor is not None:
        data = await auth_portal.operator_memory_overview(core.runtime, 'owner-cookie', '7d', cursor)
        assert len(data['spaces']) <= 64 and len(data['projects']) <= 64
        seen.extend(row['space_id'] for row in data['spaces'])
        observed_projects.extend(row['project_id'] for row in data['projects'])
        cursor = data['next_page']
    assert seen == sorted(expected) and observed_projects == sorted(projects)

    async def observe(runtime, space, identity):
        assert identity['user_id'] == caller['user_id']
        return dict(complete=True, incidents=[{'kind': 'needs_rebuild'}] if space['space_id'] == 'team' else [])
    monkeypatch.setattr(operator_health, 'inspect_space', observe)
    seen, incidents = [], []
    cursor = ''
    while cursor is not None:
        data = await auth_portal.operator_health_batch(core.runtime, 'owner-cookie', after=cursor)
        assert 0 < len(data['spaces']) <= 8
        for row in data['spaces']:
            seen.append(row['space_id'])
            if row['health']['incidents']:
                incidents.append(row['space_id'])
        cursor = data['next_space']
    assert seen == sorted(expected) and incidents == ['team']

    async def retire_pending(runtime, space, identity):
        def change(tx):
            q = tx.scoped(core.ids.tenant)
            q.put('spaces', dict(q.get('spaces', ('team',)), status='retiring'))
        write(core.store, None, change)
        return dict(complete=True, incidents=[dict(kind='needs_rebuild', rebuild=True)])
    monkeypatch.setattr(operator_health, 'inspect_space', retire_pending)
    changed = await auth_portal.operator_health_batch(core.runtime, 'owner-cookie', ['team'])
    assert changed['spaces'] == [dict(space_id='team', created_at=AT, health=dict(complete=False, incidents=[]))]

    async def revoke(runtime, space, identity):
        write(core.store, None, lambda q: q.put('operator_grants', dict(
            q.get('operator_grants', (caller['user_id'],)), revoked_at=AT)))
        return dict(complete=True, incidents=[])
    from live_mem.core.auth_runtime import RuntimeRefusal
    monkeypatch.setattr(operator_health, 'inspect_space', revoke)
    with pytest.raises(RuntimeRefusal):
        await auth_portal.operator_health_batch(core.runtime, 'owner-cookie', ['team'])


@pytest.mark.asyncio
@pytest.mark.parametrize('operation,level,kind', [('long_push', 'write', 'common'),
    ('long_push', 'write', 'personal'), ('long_ingest_async', 'write', 'common'),
    ('long_ingest_cancel', 'write', 'common'), ('long_reindex', 'manage', 'common'),
    ('long_ontology_set', 'manage', 'common')])
async def test_browser_long_mutations_use_current_session_through_graph_ticket(core, monkeypatch, operation, level, kind):
    from live_mem.auth.context import current_token_info, graph_session_caller
    from live_mem.auth.long_session import call, permitted
    from mcp_memory.auth.native_reader import RemoteCommit
    caller = browser_caller(core) | dict(operation=operation, level=level)
    if kind == 'personal':
        def personal(tx):
            q = tx.scoped(core.ids.tenant)
            q.put('spaces', dict(q.get('spaces', ('team',)), kind='personal', owner_user_id=caller['user_id']))
        write(core.store, None, personal)
    info = dict(type='auth17', mode='browser', tenant_id=core.ids.tenant,
                **{k: caller[k] for k in ('session_id', 'user_id', 'binding_id')})
    monkeypatch.setattr(RemoteCommit, '_finished', lambda self: core.clock())
    async with graph_reader(core, monkeypatch) as reader:
        async def handler():
            assert permitted('team', level) is None
            auth = await reader.session_bridge(INTERNAL, json.dumps(graph_session_caller() |
                {'memory_id': caller['memory_id']}).encode())
            assert auth['client_name'] == caller['user_id'] and auth['job_access'] == 'manage'
            from mcp_memory.auth.context import bind_mcp_auth
            graph_tool = {'long_push': 'memory_ingest_batch_async', 'long_ingest_async': 'memory_ingest_batch_async',
                          'long_ingest_cancel': 'ingest_job_cancel', 'long_reindex': 'memory_reindex',
                          'long_ontology_set': 'memory_ontology_set'}[operation]
            rpc = SimpleNamespace(method='tools/call', params={'name': graph_tool}, request=SimpleNamespace(scope={
                'auth': auth, 'auth17_bearer': INTERNAL, 'auth17_session': json.dumps(auth['caller']).encode()}))
            async def dispatched(context):
                return {'dispatched': context.params['name']}
            assert await bind_mcp_auth(rpc, dispatched) == {'dispatched': graph_tool}
            ticket = RemoteCommit(auth['caller'], ['read', 'write'] if level == 'write' else ['manage', 'read', 'write'])
            await ticket.open()
            assert await ticket.settled({'document_id': 'human-document'}) is not None
            attempted, committed, refused = rows(core, ticket.ticket_id)
            assert (attempted['actor_kind'], attempted['actor_id'], attempted['credential_kind'],
                    attempted['credential_id']) == ('user', caller['user_id'], 'session', caller['session_id'])
            assert committed is not None and refused is None and unsettled(core) == 0
            return {'status': 'ok'}
        token = current_token_info.set(info)
        try:
            assert await call(handler, operation, 'team', (), {}) == {'status': 'ok'}
        finally:
            current_token_info.reset(token)
    assert graph_session_caller() is None and core.store.verify_audit()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['read-only', 'write-cannot-manage', 'wrong-user', 'wrong-binding',
                                  'wrong-memory', 'wrong-space', 'revoked', 'expired', 'paused'])
async def test_browser_long_session_refuses_before_registering_an_effect(core, fault, caplog):
    caller = browser_caller(core, 'read' if fault == 'read-only' else 'write' if fault == 'write-cannot-manage' else 'manage')
    if fault == 'write-cannot-manage':
        caller |= dict(operation='long_reindex', level='manage')
    if fault == 'wrong-user':
        caller['user_id'] = str(uuid4())
    if fault == 'wrong-binding':
        caller['binding_id'] = str(uuid4())
    if fault == 'wrong-memory':
        caller['memory_id'] = 'hm-another-space'
    if fault == 'wrong-space':
        from live_mem.core.memory_id import derive_memory_id
        caller |= dict(space_id='another-space', memory_id=derive_memory_id('another-space'))
    if fault in ('revoked', 'expired'):
        write(core.store, core.ids.tenant, lambda q: q.put('browser_sessions', dict(q.get(
            'browser_sessions', (caller['session_id'],))) | ({'revoked_at': AT} if fault == 'revoked' else {'expires_at': AT})))
    if fault == 'paused':
        from live_mem.core.store_maintenance import pause_scopes
        pause_scopes(core.store, INTERNAL, core.ids.tenant, ['team'], at=AT,
            event_id=str(uuid4()), operation_id=str(uuid4()), mode='background', reason='test pause')
    before = audit_count(core)
    status, body = await post(core, 'session-register', caller | dict(parent_request_id=str(uuid4()), worker=WORKER))
    expected = (400, 'control_input') if fault == 'wrong-memory' else (503, 'control_state') if fault == 'paused' else (403, 'control_authority')
    assert (status, body) == (expected[0], {'error': expected[1]})
    assert audit_count(core) == before and unsettled(core) == 0
    assert 'long_ticket_refused route=session-register code=' + expected[1] in caplog.text
    assert 'owner-cookie' not in caplog.text and 'owner-csrf' not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['logout', 'grant', 'membership', 'pause', 'deadline'])
async def test_browser_long_pending_ticket_rechecks_current_authority(core, change):
    caller = browser_caller(core)
    status, ticket = await post(core, 'session-register', caller | dict(parent_request_id=str(uuid4()), worker=WORKER))
    assert status == 200
    if change == 'logout':
        write(core.store, core.ids.tenant, lambda q: q.put('browser_sessions', dict(q.get(
            'browser_sessions', (caller['session_id'],))) | {'revoked_at': AT}))
    elif change == 'grant':
        def revoke(q):
            grant = next(g for g in q.scan('grants') if g['subject_id'] == caller['user_id'])
            q.put('grants', dict(grant) | {'revoked_at': AT})
        write(core.store, core.ids.tenant, revoke)
    elif change == 'membership':
        write(core.store, core.ids.tenant, lambda q: q.put('tenant_members', dict(q.get(
            'tenant_members', (core.ids.tenant, caller['user_id']))) | {'revoked_at': AT}))
    elif change == 'pause':
        from live_mem.core.store_maintenance import pause_scopes
        pause_scopes(core.store, INTERNAL, core.ids.tenant, ['team'], at=AT,
            event_id=str(uuid4()), operation_id=str(uuid4()), mode='background', reason='test pause')
    else:
        core.clock.advance(30)
    status, result = await post(core, 'check', dict(ticket_id=ticket['ticket_id'], worker=WORKER))
    assert status == 200 and result['decision'] == 'denied'
    attempted, committed, refused = rows(core, ticket['ticket_id'])
    assert attempted is not None and committed is None and refused['outcome'] == 'refused'
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled')) == (200, {'status': 'conflict'})
    assert unsettled(core) == 0 and core.store.verify_audit()


@pytest.mark.asyncio
async def test_browser_long_registration_orders_session_revocation_with_its_attempt(core, monkeypatch):
    from live_mem.core import long_tickets
    caller = browser_caller(core)
    original = long_tickets._session_authority
    def revoke_after_authorization(*args, **kwargs):
        result = original(*args, **kwargs)
        assert result is None
        write(core.store, core.ids.tenant, lambda q: q.put('browser_sessions', dict(q.get(
            'browser_sessions', (caller['session_id'],))) | {'revoked_at': AT}))
        return result
    monkeypatch.setattr(long_tickets, '_session_authority', revoke_after_authorization)
    before = audit_count(core)
    assert await post(core, 'session-register', caller | dict(parent_request_id=str(uuid4()), worker=WORKER)) == (
        403, {'error': 'control_authority'})
    assert audit_count(core) == before + 1 and unsettled(core) == 0  # revocation only


@pytest.mark.asyncio
@pytest.mark.parametrize('grant,operation', [
    ('manage', 'long_archive_reindex'), ('write', 'long_archive_reindex'),
    ('manage', 'long_archive_ontology_set'), ('write', 'long_archive_ontology_set'),
    ('operator', 'operator_archive_rebuild')])
async def test_archive_reindex_ticket_rejects_changed_target_and_pin(core, monkeypatch, grant, operation):
    from live_mem.core import graph_bridge
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL
    from tests.fakes import GraphLongFakeStorage

    storage = GraphLongFakeStorage()
    url = 'http://embedded.test:8002/mcp'
    core.runtime.storage, core.runtime._personal_long_url = storage, url
    bridge = graph_bridge.GraphBridgeService(url_validator=lambda *args, **kwargs: None)
    monkeypatch.setattr(graph_bridge, 'get_graph_bridge', lambda: bridge)
    monkeypatch.setattr(graph_bridge, 'get_storage', lambda: storage)
    monkeypatch.setattr(graph_bridge, 'get_settings', lambda: SimpleNamespace(long_embedded_url=url))
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', lambda *args, **kwargs: INTERNAL)
    meta = dict(space_id='team', created_at=AT, graph_memory=dict(
        url=url, memory_id=derive_memory_id('team'), binding='embedded',
        token=EMBEDDED_TOKEN_SENTINEL, ontology='general'))
    await storage.put_json('team/_meta.json', meta)
    archive = bridge._archive_memory_id('team', meta)
    pin_key = bridge._archive_binding_key('team', meta)
    await storage.put_json(pin_key, dict(memory_id=archive, initial_preimage_id='capture', remote_created_at=AT))
    caller = browser_caller(core, grant) | dict(operation=operation, level='manage', memory_id=archive)
    if grant == 'write':
        assert (await post(core, 'session-authorize', caller))[0] == 403
        assert (await post(core, 'session-register', caller | dict(parent_request_id=str(uuid4()), worker=WORKER)))[0] == 403
        assert unsettled(core) == 0
        return
    if grant == 'operator':
        from mcp_memory.auth import session_writer
        from mcp_memory.auth.native_reader import NativeReadRefusal
        health = caller | {'operation': 'operator_archive_health', 'level': 'read'}
        async with graph_reader(core, monkeypatch) as reader:
            auth = await reader.session_bridge(INTERNAL, json.dumps(health).encode())
            assert auth['permissions'] == ['read'] and auth['memory_ids'] == [archive]
            assert session_writer.OPERATIONS[health['operation']] == {'memory_embedding_status'}
            assert session_writer.OPERATIONS[operation] == {'memory_reindex'}
            for invalid in (health | {'level': 'manage'}, caller | {'level': 'read'}):
                with pytest.raises(NativeReadRefusal):
                    await reader.session_bridge(INTERNAL, json.dumps(invalid).encode())
    assert (await post(core, 'session-authorize', caller | {'memory_id': derive_memory_id('team')}))[0] == 403
    assert await post(core, 'session-authorize', caller) == (
        200, {'decision': 'allowed', 'memory_ids': [archive], 'job_access': 'own' if grant == 'operator' else 'manage'})
    status, ticket = await post(core, 'session-register',
                                caller | dict(parent_request_id=str(uuid4()), worker=WORKER))
    assert status == 200
    request = dict(ticket_id=ticket['ticket_id'], worker=WORKER)
    assert (await post(core, 'check', request))[0] == 403
    assert (await post(core, 'check', request | dict(archive_memory_id='mid_' + '0' * 40)))[0] == 403
    assert (await post(core, 'check', request | dict(archive_memory_id=archive)))[1]['decision'] == 'allowed'
    storage.objects.pop(pin_key)
    assert (await post(core, 'check', request | dict(archive_memory_id=archive)))[1]['decision'] == 'denied'
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'fenced') | dict(archive_memory_id=archive)) == (
        200, {'status': 'settled'})
    assert core.store.verify_audit()

    # The Graph transport must echo the same bound archive during both calls.
    from mcp_memory.auth.native_reader import RemoteCommit
    await storage.put_json(pin_key, dict(memory_id=archive, initial_preimage_id='capture', remote_created_at=AT))
    monkeypatch.setattr(RemoteCommit, '_finished', lambda self: core.clock())
    async with graph_reader(core, monkeypatch) as reader:
        auth = await reader.session_bridge(INTERNAL, json.dumps(caller).encode())
        assert auth['memory_ids'] == [archive]
        commit = RemoteCommit(auth['caller'], ['manage', 'read', 'write'])
        await commit.open()
        assert await commit.settled({'memory_id': archive}) == {'status': 'settled'}
    assert unsettled(core) == 0 and core.store.verify_audit()

    status, ticket = await post(core, 'session-register',
                                caller | dict(parent_request_id=str(uuid4()), worker=WORKER))
    assert status == 200
    original = bridge._archive_context

    async def revoke_during_pin_read(*args, **kwargs):
        result = await original(*args, **kwargs)
        write(core.store, core.ids.tenant, lambda q: q.put('browser_sessions', dict(q.get(
            'browser_sessions', (caller['session_id'],))) | {'revoked_at': AT}))
        return result

    monkeypatch.setattr(bridge, '_archive_context', revoke_during_pin_read)
    request = dict(ticket_id=ticket['ticket_id'], worker=WORKER, archive_memory_id=archive)
    assert (await post(core, 'check', request))[1]['decision'] == 'denied'
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'fenced') | dict(archive_memory_id=archive)) == (
        200, {'status': 'settled'})
    assert unsettled(core) == 0 and core.store.verify_audit()


@pytest.mark.asyncio
async def test_browser_long_observed_commit_remains_reportable_after_logout(core):
    caller = browser_caller(core)
    status, ticket = await post(core, 'session-register', caller | dict(parent_request_id=str(uuid4()), worker=WORKER))
    assert status == 200
    assert (await post(core, 'check', dict(ticket_id=ticket['ticket_id'], worker=WORKER)))[1]['decision'] == 'allowed'
    # The effect has happened. Logout denies future work, not reporting its outcome.
    write(core.store, core.ids.tenant, lambda q: q.put('browser_sessions', dict(q.get(
        'browser_sessions', (caller['session_id'],))) | {'revoked_at': AT}))
    assert await post(core, 'report', report_body(ticket['ticket_id'], 'settled')) == (200, {'status': 'settled'})
    assert rows(core, ticket['ticket_id'])[1]['actor_kind'] == 'user'
    assert unsettled(core) == 0 and core.store.verify_audit()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault,code', [('read-only', 'control_authority'),
    ('runtime-state', 'control_state'), ('adapter-unavailable', 'control_state'),
    ('malformed-caller', 'control_input')])
async def test_browser_long_refusal_logs_the_actual_closed_code(core, fault, code, caplog):
    from live_mem.auth.context import current_token_info, graph_session_caller_scope
    from live_mem.auth.long_session import call, permitted
    caller = browser_caller(core, 'read' if fault == 'read-only' else 'manage')
    if fault == 'runtime-state':
        core.runtime.state = 'cold'
    if fault == 'adapter-unavailable':
        core.runtime.mid.ready = False
    if fault == 'malformed-caller':
        caller['session_id'] = 'invalid-session'
    identity = dict(type='auth17', mode='browser', tenant_id=core.ids.tenant,
        **{key: caller[key] for key in ('session_id', 'user_id', 'binding_id')})
    token = current_token_info.set(identity)
    before = audit_count(core)
    async def never_called():
        raise AssertionError('refused admission must not run the operation')
    try:
        if fault == 'malformed-caller':
            with graph_session_caller_scope(caller):
                result = permitted('team', 'write')
        else:
            result = await call(never_called, 'long_push', 'team', (), {})
        assert result['status'] == 'error'
        assert 'code=' + code in caplog.text
        assert 'invalid-session' not in caplog.text
        assert audit_count(core) == before
    finally:
        current_token_info.reset(token)
