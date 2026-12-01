"""#2914: complete space backups and restore under ``HIVEMIND_AUTH=off`` on SQLite.

Process-level witness of the shipped local profile: the real ``off`` Core app
(ingress, tool funnel, authority store) on Core's real SQLite object storage,
talking through its real HTTP client to Graph's real internal archive endpoint,
which reads and writes Graph's own real SQLite document store. Only Graph's
graph and vector databases are empty doubles; LONG semantics on a real stack
are recorded in the PR evidence.
"""
import asyncio
import json
import os
from types import SimpleNamespace
from uuid import uuid4

import pytest

from tests.test_authority_store import authority_factory  # noqa: F401  (fixture)
from tests.test_local_declared import HOST, _local_tool, _store_local

SECRET = 'synthetic-local-archive-transport'
AGENT = {'x-hivemind-agent': 'claude'}


def _private(path):
    path.mkdir(mode=0o700, parents=True)
    os.chmod(path, 0o700)
    return path


def _graph_app(monkeypatch, graph_storage):
    """Graph's real internal endpoint; its Core tickets call Core's real handlers."""
    from starlette.responses import JSONResponse
    from mcp_memory import server
    from mcp_memory.core import maintenance
    from mcp_memory.space_backup import endpoint
    from mcp_memory.auth.native_reader import NativeReadRefusal, TicketDenied
    from live_mem.core import auth_runtime
    from live_mem.core.control_errors import ControlError

    monkeypatch.setattr(maintenance, '_coordinator', maintenance.MaintenanceCoordinator())

    class Reader:
        store = True
        proofs = []
        async def check(self, bearer, *, _startup, transport):
            if transport != SECRET:
                raise NativeReadRefusal()
        async def ticket(self, route, value):
            runtime = auth_runtime.get_auth_runtime()
            try:
                if route == 'backup-authorize':
                    from live_mem.core.store_space_backup import authorize_export
                    answer = await authorize_export(runtime, value)
                else:
                    assert route == 'backup-restore-authorize'
                    from live_mem.core.store_space_restore import authorize
                    answer = await authorize(runtime, value)
            except ControlError:
                raise TicketDenied('auth17_ticket_denied') from None
            self.proofs.append((route, answer['auth_mode']))
            return answer
    reader = Reader()
    monkeypatch.setattr('mcp_memory.auth.native_reader.get_native_reader', lambda: reader)

    class Graph:
        from contextlib import asynccontextmanager
        @asynccontextmanager
        async def session(self):
            class Result:
                async def single(self): return None
            class Session:
                async def run(self, query, **values): return Result()
            yield Session()
        async def get_memory(self, memory_id): return None

    class Vectors:
        async def export_snapshot_page(self, memory_id, offset=None):
            return dict(identity={}, count=0, points=[], next=None)
        async def preflight_import(self, memory_id, identity, points):
            assert identity == {} and not list(points)

    monkeypatch.setattr(server, 'get_graph', Graph)
    monkeypatch.setattr(server, 'get_vector_store', Vectors)
    monkeypatch.setattr(server, 'get_storage', lambda: graph_storage['current'])
    async def ontology(memory_id): return None
    monkeypatch.setattr(server, '_memory_snapshot_ontology', ontology)

    class Middleware:
        _settings = SimpleNamespace(hivemind_auth_core_url='http://core.internal',
                                    hivemind_auth_deployment_id=str(uuid4()))
        async def _send_error(self, send, status, code):
            await send(dict(type='http.response.start', status=status,
                            headers=[(b'content-type', b'application/json')]))
            await send(dict(type='http.response.body', body=json.dumps(dict(code=code)).encode()))

    async def app(scope, receive, send):
        assert scope['path'] == '/internal/space-backup'
        await endpoint(Middleware(), scope, receive, send)
    return app, reader


def _deployment(monkeypatch, root, authority_factory, graph_storage):
    """One local SQLite deployment: Core objects, authority store, Graph documents."""
    from mcp_memory.core.storage import SQLiteStorageService as GraphStorage
    from live_mem.core.storage import SQLiteStorageService as CoreStorage
    from live_mem.core.core_lease_runtime import CoreLeaseSupervisor
    from hivemind_authority.core_lease import CoreLease
    core = CoreStorage(SimpleNamespace(sqlite_path=str(_private(root/'core')/'objects.sqlite'),
        sqlite_deployment_id=str(uuid4()), sqlite_create=True, sqlite_busy_timeout_ms=2000))
    graph = GraphStorage(SimpleNamespace(graph_storage_backend='sqlite',
        graph_sqlite_path=str(_private(root/'graph')/'graph.sqlite'), graph_sqlite_deployment_id=str(uuid4()),
        graph_sqlite_create=True, graph_sqlite_busy_timeout_ms=2000, graph_legacy_s3_buckets=''))
    graph_storage['current'] = graph
    local = _store_local(monkeypatch, _private(root/'app'), authority_factory, storage=core, internal_secret=SECRET)
    runtime = local.runtime
    owner, lease = str(uuid4()), CoreLease(runtime.authority)
    claim = lease.acquire(owner, local.now, lease_seconds=120)
    runtime._core_lease = CoreLeaseSupervisor(lease, clock=runtime.clock,
        fail_stop=lambda: pytest.fail('local archive test lost its Core lease'))
    runtime._core_lease.owner, runtime._core_lease.term = owner, claim['term']
    runtime._store_only = True
    # Core's local mode reads its storage through these accessors.
    from live_mem.core import backup, complete_backup, graph_bridge
    for module in (backup, complete_backup, graph_bridge):
        monkeypatch.setattr(module, 'get_storage', lambda: core)
    return SimpleNamespace(local=local, core=core, graph=graph, runtime=runtime)


@pytest.fixture
def sqlite_profile(monkeypatch):
    """Core's archive code sees the shipped SQLite profile and its embedded Graph."""
    import httpx
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from live_mem.core import complete_backup as full
    real = full.get_settings()
    settings = SimpleNamespace(**{k: getattr(real, k) for k in dir(real) if not k.startswith('_')})
    settings.storage_backend, settings.long_embedded_url = 'sqlite', 'http://graph-memory:8002/mcp'
    monkeypatch.setattr(full, 'get_settings', lambda: settings)
    monkeypatch.setattr('live_mem.core.embedded_secret.resolve_embedded_token', lambda *_a, **_k: SECRET)
    graph_storage = {}
    app, reader = _graph_app(monkeypatch, graph_storage)
    def client(**kwargs):
        kwargs.pop('trust_env', None)
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), **kwargs)
    monkeypatch.setattr(full, 'httpx', SimpleNamespace(AsyncClient=client, Timeout=httpx.Timeout))
    return SimpleNamespace(graph_storage=graph_storage, reader=reader)


def _settle(client, runtime):
    async def wait():
        for _ in range(200):
            tasks = [t for t in tuple(runtime.remote.tasks) if not t.done()]
            if not tasks:
                return
            await asyncio.gather(*tasks, return_exceptions=True)
    client.portal.call(wait)


def _populate(client, deployment):
    from live_mem.core.memory_id import derive_memory_id
    created = _local_tool(client, 'space_create', space_id='alpha', description='local')
    assert created['status'] == 'created', created
    for text in ('first local note', 'second local note'):
        assert _local_tool(client, 'short_note', space_id='alpha', content=text,
                           category='observation')['status'] == 'created'
    memory = derive_memory_id('alpha')
    store = deployment.graph._store
    store.put(memory+'/documents/report.txt', b'Original LONG document bytes.\n', content_type='text/plain')
    store.put(memory+'/extracted_text/doc-1.txt', b'Original LONG document bytes.', content_type='text/plain')
    return memory


def _complete(client, deployment):
    accepted = _local_tool(client, 'backup_create', space_id='alpha', description='before deletion', complete=True)
    assert accepted['status'] == 'accepted' and accepted['coverage'] == 'SHORT/MID/LONG', accepted
    assert accepted['authority'] == 'store' and accepted['backup_id'].startswith('alpha/full-')
    _settle(client, deployment.runtime)
    listed = _local_tool(client, 'backup_list', space_id='alpha')
    row, = [r for r in listed['backups'] if r['backup_id'] == accepted['backup_id']]
    assert row['state'] == 'complete' and row['coverage'] == 'SHORT/MID/LONG', row
    return accepted['backup_id']


def _upload(client, backup_id, archive, **headers):
    return client.post('/api/backups/archive', params={'backup_id': backup_id}, content=archive,
                       headers={**AGENT, 'content-type': 'application/gzip', 'x-hivemind-archive': '1', **headers})


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_complete_backup_downloads_and_restores_on_a_fresh_deployment(
        monkeypatch, tmp_path, authority_factory, sqlite_profile):
    from starlette.testclient import TestClient
    from hivemind_inference.space_archive_files import Workspace, decode_files
    source = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(source.local.app, base_url=f'http://{HOST}') as client:
        memory = _populate(client, source)
        backup_id = _complete(client, source)
        assert ('backup-authorize', 'off') in sqlite_profile.reader.proofs
        # The pause was released: ordinary writes are admitted again.
        assert _local_tool(client, 'short_note', space_id='alpha', content='after the backup',
                           category='observation')['status'] == 'created'
        download = client.get('/api/backups/archive', params={'backup_id': backup_id}, headers=AGENT)
        assert download.status_code == 200, download.text
        assert download.headers['content-type'] == 'application/gzip'
        archive = download.content
        workspace = Workspace()
        try:
            path = workspace.new(); path.write_bytes(archive)
            manifest, objects, long = decode_files(path, workspace, expected_version=__import__('live_mem').__version__)
            assert manifest['namespaces'] == {'documents': memory}
            keys = set(objects)
            assert {memory+'/documents/report.txt', memory+'/extracted_text/doc-1.txt'} <= keys
            assert sum(k.startswith('alpha/live/') and k.endswith('.md') for k in keys) == 2
        finally:
            workspace.close()
        deleted = _local_tool(client, 'space_delete', space_id='alpha', confirm=True)
        assert deleted['status'] == 'deleted', deleted
        # Q2 default: the identifier stays retired on this deployment.
        refused = _upload(client, backup_id, archive)
        assert refused.status_code == 409 and refused.json()['code'] == 'backup_restore_target', refused.text
        assert source.runtime.authority.read(source.local.tenant,
            lambda q: q.get('spaces', ('alpha',)))['status'] == 'retired'

    target = _deployment(monkeypatch, tmp_path/'target', authority_factory, sqlite_profile.graph_storage)
    with TestClient(target.local.app, base_url=f'http://{HOST}') as client:
        accepted = _upload(client, backup_id, archive)
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()['kind'] == 'restore'
        _settle(client, target.runtime)
        row = target.runtime.authority.read(target.local.tenant, lambda q: q.get('spaces', ('alpha',)))
        assert row['status'] == 'active' and row['kind'] == 'common'
        notes = _local_tool(client, 'short_read', space_id='alpha')['notes']
        assert sorted(n['content'].strip() for n in notes) == ['first local note', 'second local note']
        assert all(n['authorship_kind'] == 'local_declared' for n in notes)
        assert target.graph._store.get(memory+'/documents/report.txt').content == b'Original LONG document bytes.\n'
        restored = _local_tool(client, 'backup_list', space_id='alpha')['backups']
        assert [r['state'] for r in restored if r.get('kind') == 'restore'] == ['restored']
        assert ('backup-restore-authorize', 'off') in sqlite_profile.reader.proofs
        # A second import into the now-active identifier refuses before any effect.
        again = _upload(client, backup_id, archive)
        assert again.status_code == 409 and again.json()['code'] == 'backup_restore_target'
        assert target.runtime.authority.verify_audit()


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_archive_route_keeps_every_ingress_refusal(monkeypatch, tmp_path, authority_factory, sqlite_profile):
    from starlette.testclient import TestClient
    source = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(source.local.app, base_url=f'http://{HOST}') as client:
        _populate(client, source)
        backup_id = _complete(client, source)
        url = '/api/backups/archive?backup_id='+backup_id
        assert client.get(url, headers={**AGENT, 'host': 'evil.example:8080'}).status_code == 421
        assert client.get(url, headers={**AGENT, 'origin': 'http://evil.example'}).status_code == 403
        assert client.get(url, headers={**AGENT, 'sec-fetch-site': 'cross-site'}).status_code == 403
        assert client.get(url, headers={**AGENT, 'authorization': 'Bearer x'}).status_code == 400
        assert client.get(url+'&token=x', headers=AGENT).status_code == 400
        assert client.delete(url, headers=AGENT).status_code == 404
        body = b'\x1f\x8b not an archive'
        for content_type in ('multipart/form-data; boundary=x', 'application/json', 'text/plain'):
            response = _upload(client, backup_id, body, **{'content-type': content_type})
            assert response.status_code == 415, (content_type, response.text)
        missing_header = client.post(url, content=body, headers={**AGENT, 'content-type': 'application/gzip'})
        assert missing_header.status_code == 403
        assert _upload(client, backup_id, body, origin='http://evil.example').status_code == 403
        # JSON stays the only body on every other route.
        tool = client.post('/api/tool', content=b'{}', headers={**AGENT, 'content-type': 'application/gzip'})
        assert tool.status_code == 415
        # The local actor deletes its own complete archive, validated before any effect.
        assert _local_tool(client, 'backup_delete', backup_id=backup_id)['status'] == 'error'  # no confirm
        deleted = _local_tool(client, 'backup_delete', backup_id=backup_id, confirm=True)
        assert deleted == dict(status='ok', backup_id=backup_id), deleted
        assert not source.core._store.list_page('_backups/'+backup_id+'/', limit=10)[0]
        assert backup_id not in {r['backup_id'] for r in _local_tool(client, 'backup_list', space_id='alpha')['backups']}


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_complete_backup_refuses_what_profile_l_never_holds(monkeypatch, tmp_path, authority_factory, sqlite_profile):
    from starlette.testclient import TestClient
    source = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(source.local.app, base_url=f'http://{HOST}') as client:
        _populate(client, source)
        everything = _local_tool(client, 'backup_create', space_id='', complete=True)
        assert everything['code'] == 'backup_profile_unavailable'
        from live_mem.core import local_mode
        unknown = _local_tool(client, 'backup_create', space_id='never-created', complete=True)
        assert unknown == local_mode.space_unavailable()
        # Importing an archive never grants deployment-wide or unsafe recovery.
        unsafe = _local_tool(client, 'backup_restore', backup_id='alpha/full-'+'0'*32, confirm=True,
                             unsafe_recovery=True, archive_base64='H4sIAAAAAAAAAwMAAAAAAAAAAAA=')
        # Existing combined pre-decode guard (unsafe_recovery or size): refused before any effect.
        assert unsafe['status'] == 'error' and unsafe['code'] == 'backup_archive_capacity'
        assert not source.core._store.list_page('_backups/', limit=10)[0]


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_import_refused_before_effect_keeps_its_preparation_for_an_exact_retry(
        monkeypatch, tmp_path, authority_factory, sqlite_profile):
    from starlette.testclient import TestClient
    source = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(source.local.app, base_url=f'http://{HOST}') as client:
        memory = _populate(client, source)
        backup_id = _complete(client, source)
        archive = client.get('/api/backups/archive', params={'backup_id': backup_id}, headers=AGENT).content

    target = _deployment(monkeypatch, tmp_path/'target', authority_factory, sqlite_profile.graph_storage)
    # A foreign object already occupies the Graph-owned destination namespace.
    target.graph._store.put(memory+'/documents/squatter.txt', b'not from this archive')
    with TestClient(target.local.app, base_url=f'http://{HOST}') as client:
        assert _upload(client, backup_id, archive).status_code == 202
        _settle(client, target.runtime)
        store, tenant = target.runtime.authority, target.local.tenant
        assert store.read(tenant, lambda q: q.get('spaces', ('alpha',)))['status'] == 'preparing'
        assert 'alpha/_meta.json' not in {k.key for k in target.core._store.list_page('alpha/', limit=100)[0]}
        # Startup recovery must not abandon a reserved import (never-orphan).
        clock, target.runtime.clock = target.runtime.clock, lambda: '2026-11-03T20:00:00.000000Z'
        try:
            assert client.portal.call(target.runtime.native.spaces.reconcile_preparing,
                                      tenant, 'alpha', target.local.deployment) is False
        finally:
            target.runtime.clock = clock
        assert store.read(tenant, lambda q: q.get('spaces', ('alpha',)))['status'] == 'preparing'
        # The operator clears the squatter; the same archive resumes its own reservation.
        target.graph._store.delete(memory+'/documents/squatter.txt')
        assert _upload(client, backup_id, archive).status_code == 202
        _settle(client, target.runtime)
        assert store.read(tenant, lambda q: q.get('spaces', ('alpha',)))['status'] == 'active'
        notes = _local_tool(client, 'short_read', space_id='alpha')['notes']
        assert len(notes) == 2
        # Another archive cannot adopt this identifier.
        other = archive[:-1] + bytes([archive[-1] ^ 1])
        assert _upload(client, backup_id, other).status_code in (403, 409)


@pytest.mark.asyncio
async def test_sqlite_archive_above_one_core_object_refuses_instead_of_truncating(monkeypatch, tmp_path):
    from hivemind_inference.space_archive import ArchiveError
    import hivemind_storage.sqlite as sqlite
    from live_mem.core import complete_backup as full
    monkeypatch.setattr(full, 'get_settings', lambda: SimpleNamespace(storage_backend='sqlite'))
    monkeypatch.setattr(sqlite, 'MAX_OBJECT_BYTES', 8)
    written = []
    storage = SimpleNamespace(bucket='local-core', _sse_kwargs=dict,
        _client_data=SimpleNamespace(put_object=lambda **k: written.append(k), upload_file=lambda **k: written.append(k)))
    path = tmp_path / 'archive.tar.gz'
    path.write_bytes(b'123456789')
    with pytest.raises(ArchiveError, match='^backup_archive_capacity$'):
        await full.put_object(storage, '_backups/alpha/full-x/archive.tar.gz',
                              dict(content=path, content_type='application/gzip', metadata={}))
    assert written == []


# Valid for the archive grammar, but its serialized form is above the SQLite
# store's metadata limit once every quotation mark is escaped (round 2 F1).
ESCAPED_METADATA = {f'k{i:02d}' + 'x' * 125: '"' * 1024 for i in range(32)}


def _with_oversized_member(archive, key, *, metadata=None):
    """Re-encode a genuine archive with one extra member its destination store
    cannot hold: content one byte above the object limit, or ``metadata`` above
    the store's serialized metadata limit. An S3 archive or a crafted import can
    carry either while staying far below the compressed archive limit."""
    from hivemind_inference.space_archive_files import Workspace, decode_files, encode_files
    from hivemind_storage.sqlite import MAX_OBJECT_BYTES
    from hivemind_inference.space_archive import _manifest_header
    workspace = Workspace()
    try:
        path = workspace.new(); path.write_bytes(archive)
        manifest, objects, long = decode_files(path, workspace, expected_version=__import__('live_mem').__version__)
        header = _manifest_header(manifest)
        big = workspace.new()
        if key.endswith('/_meta.json'):
            # Round 3 F1: an archived activation exactly at the object limit;
            # the restore's own provenance fields push it above.
            from hivemind_inference.space_archive import canonical, load_json
            meta = load_json(objects[key]['content'].read_bytes() if hasattr(objects[key]['content'], 'read_bytes')
                             else objects[key]['content'])
            meta['description'] = ''
            meta['description'] = 'x' * (MAX_OBJECT_BYTES - len(canonical(meta)))
            big.write_bytes(canonical(meta))
            assert big.stat().st_size == MAX_OBJECT_BYTES
            objects[key] = dict(objects[key], content=big)
        else:
            with big.open('wb') as output:
                output.truncate(16 if metadata else MAX_OBJECT_BYTES + 1)
            objects[key] = dict(content=big, content_type='application/octet-stream', metadata=metadata or {})
        return encode_files(header, objects, long, workspace).read_bytes()
    finally:
        workspace.close()


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
@pytest.mark.parametrize('owner, excess', [('core', 'content'), ('graph', 'content'), ('core', 'metadata'),
                                           ('graph', 'metadata'), ('core', 'activation')])
def test_local_import_above_a_destination_object_limit_refuses_before_any_effect(
        monkeypatch, tmp_path, authority_factory, sqlite_profile, owner, excess):
    """#2950 round 1 F1: a small compressed archive whose member exceeds the
    destination store limit refuses at admission: no preparation, no object,
    no staged attempt, no retained pause."""
    from starlette.testclient import TestClient
    source = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(source.local.app, base_url=f'http://{HOST}') as client:
        memory = _populate(client, source)
        backup_id = _complete(client, source)
        archive = client.get('/api/backups/archive', params={'backup_id': backup_id}, headers=AGENT).content
    archive = _with_oversized_member(archive, 'alpha/_meta.json' if excess == 'activation'
                                     else 'alpha/bank/oversized.md' if owner == 'core'
                                     else memory+'/documents/oversized.bin',
                                     metadata=ESCAPED_METADATA if excess == 'metadata' else None)
    assert len(archive) < 1024 * 1024  # the member, not the archive, is over the limit

    target = _deployment(monkeypatch, tmp_path/'target', authority_factory, sqlite_profile.graph_storage)
    with TestClient(target.local.app, base_url=f'http://{HOST}') as client:
        made = _local_tool(client, 'space_create', space_id='beta', description='bystander')
        assert made['status'] == 'created', made
        refused = _upload(client, backup_id, archive)
        assert 400 <= refused.status_code < 500 and refused.json().get('code') == 'backup_archive_capacity', (
            refused.status_code, refused.text)
        _settle(client, target.runtime)
        store, tenant = target.runtime.authority, target.local.tenant
        assert store.read(tenant, lambda q: q.get('spaces', ('alpha',))) is None
        assert not target.core._store.list_page('alpha/', limit=10)[0]
        assert not target.graph._store.list_page(memory+'/', limit=10)[0]
        assert not [r for r in _local_tool(client, 'backup_list')['backups'] if r.get('kind') == 'restore']
        # No tenant pause is retained: an unrelated space still accepts writes.
        assert _local_tool(client, 'short_note', space_id='beta', content='still writable',
                           category='observation')['status'] == 'created'
        assert store.verify_audit()


def _restore_rows(client, **scope):
    listed = _local_tool(client, 'backup_list', **scope)
    assert listed['status'] == 'ok', listed
    return [r for r in listed['backups'] if r.get('kind') == 'restore']


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_import_attempt_stays_observable_while_its_target_is_preparing(
        monkeypatch, tmp_path, authority_factory, sqlite_profile):
    """#2950 round 1 F2: a local import is followed through backup_list, scoped
    and unscoped, when it fails before or after its first effect."""
    from starlette.testclient import TestClient
    from live_mem.core import complete_backup as full
    source = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(source.local.app, base_url=f'http://{HOST}') as client:
        memory = _populate(client, source)
        backup_id = _complete(client, source)
        archive = client.get('/api/backups/archive', params={'backup_id': backup_id}, headers=AGENT).content

    # Refused before any effect: a foreign object occupies the Graph namespace.
    target = _deployment(monkeypatch, tmp_path/'preflight', authority_factory, sqlite_profile.graph_storage)
    target.graph._store.put(memory+'/documents/squatter.txt', b'not from this archive')
    with TestClient(target.local.app, base_url=f'http://{HOST}') as client:
        accepted = _upload(client, backup_id, archive)
        assert accepted.status_code == 202, accepted.text
        attempt = accepted.json()['backup_id']
        _settle(client, target.runtime)
        for scope in ({}, {'space_id': 'alpha'}):
            row, = _restore_rows(client, **scope)
            assert row['backup_id'] == attempt and row['state'] == 'failed', row
        # Only a restore-bound preparation is visible; the space itself is not.
        assert _local_tool(client, 'short_read', space_id='alpha')['status'] == 'error'
        from live_mem.core import store_space_restore
        with monkeypatch.context() as unbound:
            unbound.setattr(store_space_restore, 'preparation', lambda q, row: None)
            assert _restore_rows(client) == []
            assert _local_tool(client, 'backup_list', space_id='alpha')['code'] == 'space_unavailable'
        assert 'alpha' not in {s.get('space_id') for s in _local_tool(client, 'space_list').get('spaces', [])}

    # Fails after its first effect: Graph refuses its objects after Core wrote.
    target = _deployment(monkeypatch, tmp_path/'effect', authority_factory, sqlite_profile.graph_storage)
    async def refuse(action, *args, **kwargs):
        raise full.ArchiveError('backup_long_unavailable')
    monkeypatch.setattr(full, 'long_objects', refuse)
    with TestClient(target.local.app, base_url=f'http://{HOST}') as client:
        accepted = _upload(client, backup_id, archive)
        assert accepted.status_code == 202, accepted.text
        _settle(client, target.runtime)
        for scope in ({}, {'space_id': 'alpha'}):
            row, = _restore_rows(client, **scope)
            assert row['state'] == 'recovery_required' and row.get('reason') == 'backup_long_unavailable', row
        assert target.runtime.authority.read(target.local.tenant,
            lambda q: q.get('spaces', ('alpha',)))['status'] == 'preparing'


# ─── #2962: local writers behind the maintenance pause ──────────────────────

def _pause(client, deployment, operation):
    """The pause a complete backup takes: persisted, then the producer drain."""
    from live_mem.core.store_maintenance import pause_and_drain
    from live_mem.core.store_space_backup import _secret
    async def run():
        return await pause_and_drain(deployment.runtime, _secret(), deployment.local.tenant, ['alpha'],
                                     operation_id=operation, mode='all', reason='complete space backup')
    return run


def _resume(client, deployment, operation):
    from live_mem.core.store_space_backup import resume
    client.portal.call(resume, deployment.runtime, dict(tenant_id=deployment.local.tenant, operation_id=operation))


def _live_keys(client):
    return sorted(n['filename'] for n in _local_tool(client, 'short_read', space_id='alpha')['notes'])


def _bank(client, filename):
    return _local_tool(client, 'mid_read', space_id='alpha', filename=filename)


def _job_storage(deployment):
    from live_mem.core.local_mode import LocalJobStorage, automatic_submission
    return LocalJobStorage(deployment.core, automatic_submission(), 'alpha')


@pytest.mark.parametrize('writer', ['short_note', 'mid_write', 'job_put', 'consolidation_delete'])
@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_writer_is_refused_while_a_backup_holds_the_pause(
        monkeypatch, tmp_path, authority_factory, sqlite_profile, writer):
    """#2962 (E3-F1): under ``off`` no local writer commits into a space paused
    for a complete backup; the refusal is explicit and retryable, nothing is
    written or deleted, and the same write succeeds once the pause is released."""
    from starlette.testclient import TestClient
    from live_mem.core.local_mode import LocalMidStorage, automatic_submission
    deployment = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(deployment.local.app, base_url=f'http://{HOST}') as client:
        _populate(client, deployment)
        notes = _live_keys(client)
        operation = str(uuid4())
        client.portal.call(_pause(client, deployment, operation))

        def attempt():
            if writer == 'short_note':
                return _local_tool(client, 'short_note', space_id='alpha', content='during the cut',
                                   category='observation')
            if writer == 'mid_write':
                return _local_tool(client, 'mid_write', space_id='alpha', filename='cut.md',
                                   content='# During the cut\n')
            if writer == 'job_put':
                storage = _job_storage(deployment)
                async def put():
                    await storage.put('alpha/bank/cut.md', '# During the cut\n')
                return put, storage
            storage = LocalMidStorage(deployment.core, automatic_submission(), 'alpha', '')
            async def delete():
                rows = await storage.list_and_get('alpha/live/')
                storage.capture_selection([row['key'] for row in rows])
                await storage.delete(rows[0]['key'])
            return delete, storage

        if writer in ('short_note', 'mid_write'):
            refused = attempt()
            assert refused['status'] == 'error' and refused['code'] == 'maintenance_paused', refused
        else:
            effect, storage = attempt()
            with pytest.raises(Exception, match='^maintenance_paused$'):
                client.portal.call(effect)
            assert storage.refused == 'maintenance_paused'  # Latched: no later effect, no rollback.
        assert _live_keys(client) == notes
        assert _bank(client, 'cut.md')['status'] != 'ok'

        _resume(client, deployment, operation)
        if writer in ('short_note', 'mid_write'):
            assert attempt()['status'] in ('created', 'ok'), writer
        else:
            effect, _ = attempt()
            client.portal.call(effect)


@pytest.mark.parametrize('writer', ['short_note', 'mid_write', 'job_put', 'consolidation_delete'])
@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_backup_drain_waits_for_a_local_effect_admitted_before_the_pause(
        monkeypatch, tmp_path, authority_factory, sqlite_profile, writer):
    """#2962 (E3-F1): a local effect already admitted when the pause lands is
    drained before the capture may start; it never lands after the drain."""
    from starlette.testclient import TestClient
    from live_mem.core.local_mode import LocalMidStorage, automatic_submission
    deployment = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(deployment.local.app, base_url=f'http://{HOST}') as client:
        _populate(client, deployment)
        operation, core = str(uuid4()), deployment.core
        entered, release, landed = asyncio.Event(), asyncio.Event(), []
        method = 'delete' if writer == 'consolidation_delete' else 'put'
        prefix = 'alpha/live/' if writer in ('short_note', 'consolidation_delete') else 'alpha/bank/'
        real = getattr(type(core), method)

        async def slow(self, key, *args, **kwargs):
            if key.startswith(prefix) and not entered.is_set():
                entered.set()
                await release.wait()
                result = await real(self, key, *args, **kwargs)
                landed.append(key)
                return result
            return await real(self, key, *args, **kwargs)
        monkeypatch.setattr(type(core), method, slow)

        async def scenario():
            if writer in ('short_note', 'mid_write'):
                # The tool call is served by this same loop: send it from a thread.
                arguments = (dict(content='in flight', category='observation') if writer == 'short_note'
                             else dict(filename='in-flight.md', content='# In flight\n'))
                write = asyncio.ensure_future(asyncio.to_thread(
                    _local_tool, client, writer, space_id='alpha', **arguments))
            elif writer == 'job_put':
                write = asyncio.ensure_future(_job_storage(deployment).put('alpha/bank/in-flight.md', '# In flight\n'))
            else:
                storage = LocalMidStorage(core, automatic_submission(), 'alpha', '')
                rows = await storage.list_and_get('alpha/live/')
                storage.capture_selection([row['key'] for row in rows])
                write = asyncio.ensure_future(storage.delete(rows[0]['key']))
            await asyncio.wait_for(entered.wait(), 10)
            pause = asyncio.ensure_future(_pause(client, deployment, operation)())
            await asyncio.sleep(0.5)
            drained_early = pause.done()
            release.set()
            await asyncio.wait_for(pause, 60)
            return drained_early, await write

        drained_early, outcome = client.portal.call(scenario)
        assert not drained_early, 'the drain completed while an admitted local effect was still running'
        assert len(landed) == 1 and landed[0].startswith(prefix), landed
        if writer in ('short_note', 'mid_write'):
            assert outcome['status'] in ('created', 'ok'), outcome
        _resume(client, deployment, operation)


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_tool_and_projector_writers_are_held_by_the_pause(
        monkeypatch, tmp_path, authority_factory, sqlite_profile):
    """#2971 round 1 F2: every local mutating tool call (here ``space_update``,
    which writes ``_meta.json`` outside the write sink, like ``long_push``) and
    the MID archive projector's own effects obey the pause; the projector holds
    its capture instead of recording a failure."""
    from starlette.testclient import TestClient
    from live_mem.core.local_mode import automatic_submission
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    deployment = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    from live_mem.core import space as space_module
    monkeypatch.setattr(space_module, 'get_storage', lambda: deployment.core)  # Imported at module level.
    with TestClient(deployment.local.app, base_url=f'http://{HOST}') as client:
        _populate(client, deployment)
        before = client.portal.call(deployment.core.get_json, 'alpha/_meta.json')
        operation = str(uuid4())
        client.portal.call(_pause(client, deployment, operation))
        refused = _local_tool(client, 'space_update', space_id='alpha', description='during the cut')
        assert refused['status'] == 'error' and refused['code'] == 'maintenance_paused', refused
        # long_push writes _meta.json through raw storage, outside every per-effect barrier.
        pushed = _local_tool(client, 'long_push', space_id='alpha')
        assert pushed['status'] == 'error' and pushed['code'] == 'maintenance_paused', pushed
        assert client.portal.call(deployment.core.get_json, 'alpha/_meta.json') == before

        projector = MidArchiveProjector(storage=deployment.core, long_engine=object(), registry=object())
        record = dict(space_id='alpha', submission=automatic_submission())
        key = 'alpha/_mid_archive/pending/cut.json'
        assert client.portal.call(projector._held, record, 'alpha') is True
        with pytest.raises(Exception, match='^maintenance_paused$'):
            client.portal.call(projector._save, key, record)
        assert client.portal.call(deployment.core.get_json, key) is None

        _resume(client, deployment, operation)
        assert _local_tool(client, 'space_update', space_id='alpha', description='after')['status'] in ('ok', 'updated')
        assert client.portal.call(projector._held, record, 'alpha') is False


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_capture_holds_each_long_namespace_until_its_last_export(
        monkeypatch, tmp_path, authority_factory, sqlite_profile):
    """#2971 round 1 F1: Graph's own writers (queued ingestion) do not obey the
    Core pause. A local capture holds each LONG namespace exclusive from before
    the inventory to after the records export: an ordinary Graph mutation
    between the objects and the records export is refused, and a capture whose
    namespace has queued ingestion fails before any export, its pause released."""
    from starlette.testclient import TestClient
    from live_mem.core import complete_backup as full
    from mcp_memory.core.maintenance import MaintenanceAdmissionError, get_maintenance_coordinator
    deployment = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(deployment.local.app, base_url=f'http://{HOST}') as client:
        memory = _populate(client, deployment)
        between = []
        real_call = full.long_call

        async def records_export(action, memory_id, *args, **kwargs):
            if action == 'export':
                try:
                    async with get_maintenance_coordinator().ordinary(memory_id):
                        between.append('admitted')
                except MaintenanceAdmissionError:
                    between.append('refused')
            return await real_call(action, memory_id, *args, **kwargs)
        monkeypatch.setattr(full, 'long_call', records_export)
        _complete(client, deployment)
        assert between == ['refused'], between
        # Released: ordinary Graph mutations are admitted again.
        async def ordinary():
            async with get_maintenance_coordinator().ordinary(memory):
                return True
        assert client.portal.call(ordinary)
        monkeypatch.setattr(full, 'long_call', real_call)

        from mcp_memory.core.ingest_queue import get_ingest_queue
        async def busy(memory_id):
            return False
        monkeypatch.setattr(type(get_ingest_queue()), 'is_idle_for_memory', lambda self, memory_id: busy(memory_id))
        exports, real_objects = [], full.long_objects
        async def counted(*args, **kwargs):
            exports.append(args[0])
            return await real_objects(*args, **kwargs)
        monkeypatch.setattr(full, 'long_objects', counted)
        accepted = _local_tool(client, 'backup_create', space_id='alpha', description='busy LONG', complete=True)
        assert accepted['status'] == 'accepted', accepted
        _settle(client, deployment.runtime)
        row, = [r for r in _local_tool(client, 'backup_list', space_id='alpha')['backups']
                if r['backup_id'] == accepted['backup_id']]
        # Refused at the hold, before any export; the pause is released.
        assert row['state'] == 'failed' and row.get('reason') == 'backup_capture_failed', row
        assert exports == []
        assert _local_tool(client, 'short_note', space_id='alpha', content='after a refused capture',
                           category='observation')['status'] == 'created'


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_capture_refuses_while_an_admitted_local_effect_still_runs(
        monkeypatch, tmp_path, authority_factory, sqlite_profile):
    """#2971 round 1: the drain is bounded; a local effect still running after
    it fails the capture before any LONG request instead of letting it land mid-capture."""
    from starlette.testclient import TestClient
    from live_mem.core import local_mode
    deployment = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    with TestClient(deployment.local.app, base_url=f'http://{HOST}') as client:
        _populate(client, deployment)
        monkeypatch.setattr(local_mode, 'local_inflight', lambda space_id: 1 if space_id == 'alpha' else 0)
        proofs = len(sqlite_profile.reader.proofs)
        accepted = _local_tool(client, 'backup_create', space_id='alpha', description='busy', complete=True)
        assert accepted['status'] == 'accepted', accepted
        _settle(client, deployment.runtime)
        row, = [r for r in _local_tool(client, 'backup_list', space_id='alpha')['backups']
                if r['backup_id'] == accepted['backup_id']]
        # Refused right after the drain: no LONG request was made; the pause is released.
        assert row['state'] == 'failed' and row.get('reason') == 'backup_capture_failed', row
        assert len(sqlite_profile.reader.proofs) == proofs
        monkeypatch.setattr(local_mode, 'local_inflight', lambda space_id: 0)
        assert _local_tool(client, 'short_note', space_id='alpha', content='after a refused capture',
                           category='observation')['status'] == 'created'


@pytest.mark.parametrize('lost', ['before_objects', 'between_exports', 'during_records', 'before_release'])
@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_local_capture_fails_when_its_long_hold_is_lost(
        monkeypatch, tmp_path, authority_factory, sqlite_profile, lost):
    """#2971 round 2: a hold that expires or is lost (Graph restart) at any point
    of a local capture fails it; an export never reacquires a fresh exclusion,
    and no complete backup is published."""
    from starlette.testclient import TestClient
    from live_mem.core import complete_backup as full
    from mcp_memory.core import space_snapshot_records
    from mcp_memory.core.maintenance import get_maintenance_coordinator
    deployment = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)

    async def drop(memory_id, operation):
        # Same effect as expiry or a restarted Graph: the hold is gone.
        assert await get_maintenance_coordinator().release(memory_id, operation)

    real_objects, real_call, real_hold = full.long_objects, full.long_call, full.long_hold
    real_records = space_snapshot_records.export_records

    async def objects(action, memory_id, operation, **kwargs):
        if lost == 'before_objects':
            await drop(memory_id, operation)
        return await real_objects(action, memory_id, operation, **kwargs)

    async def records_call(action, memory_id, operation, *args, **kwargs):
        if lost == 'between_exports':
            await drop(memory_id, operation)
        if lost == 'during_records':
            async def export_then_drop(path, graph, vectors, storage, memory, reader):
                await real_records(path, graph, vectors, storage, memory, reader)
                await drop(memory, operation)
            monkeypatch.setattr(space_snapshot_records, 'export_records', export_then_drop)
        return await real_call(action, memory_id, operation, *args, **kwargs)

    async def hold(action, memory_id, operation, **kwargs):
        if action == 'capture_release' and lost == 'before_release':
            await drop(memory_id, operation)
        return await real_hold(action, memory_id, operation, **kwargs)

    monkeypatch.setattr(full, 'long_objects', objects)
    monkeypatch.setattr(full, 'long_call', records_call)
    monkeypatch.setattr(full, 'long_hold', hold)
    with TestClient(deployment.local.app, base_url=f'http://{HOST}') as client:
        _populate(client, deployment)
        accepted = _local_tool(client, 'backup_create', space_id='alpha', description='lost hold', complete=True)
        assert accepted['status'] == 'accepted', accepted
        _settle(client, deployment.runtime)
        rows = _local_tool(client, 'backup_list', space_id='alpha')['backups']
        row, = [r for r in rows if r['backup_id'] == accepted['backup_id']]
        assert row['state'] == 'failed' and row.get('reason') == 'backup_capture_failed', row
        assert not any(r.get('state') == 'complete' for r in rows)
        assert _local_tool(client, 'short_note', space_id='alpha', content='after a lost hold',
                           category='observation')['status'] == 'created'


def test_a_capture_hold_token_holds_once():
    """#2971 round 2: an expired or lost hold is never renewed by its token."""
    from mcp_memory.core.maintenance import MaintenanceAdmissionError, MaintenanceCoordinator

    async def scenario():
        coordinator = MaintenanceCoordinator()
        async def idle():
            return True
        await coordinator.hold('mem-a', 'op-1', ttl=0.05, idle_check=idle)
        assert coordinator.held('mem-a', 'op-1') and not coordinator.held('mem-a', 'op-2')
        await asyncio.sleep(0.2)  # Expired.
        assert not coordinator.held('mem-a', 'op-1')
        assert await coordinator.release('mem-a', 'op-1') is False
        with pytest.raises(MaintenanceAdmissionError):
            await coordinator.hold('mem-a', 'op-1', ttl=5, idle_check=idle)
        await coordinator.hold('mem-a', 'op-2', ttl=5, idle_check=idle)  # A new capture may hold it.
        assert await coordinator.release('mem-a', 'op-2') is True
    asyncio.run(scenario())


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_s3_off_capture_fails_closed_without_core_proofs(monkeypatch, tmp_path, authority_factory, sqlite_profile):
    """#2971 round 4 / #2973: on the external S3 profile under ``off``, Graph's
    real reader gets no backup proof from Core (startup check and
    ``backup-authorize`` answer ``400 local_mode_rejects_credentials`` at the
    local ingress, on ``main`` as on this PR). Pinned here: the capture fails
    explicitly and promptly, publishes nothing, holds nothing in Graph, and
    releases its pause, exactly as before this PR."""
    from starlette.testclient import TestClient
    from live_mem.core import complete_backup as full
    from mcp_memory.auth.native_reader import TicketDenied
    from mcp_memory.core.maintenance import get_maintenance_coordinator
    deployment = _deployment(monkeypatch, tmp_path/'source', authority_factory, sqlite_profile.graph_storage)
    monkeypatch.setattr(full.get_settings(), 'storage_backend', 's3')  # Core inventories its own bucket.
    real_ticket = sqlite_profile.reader.ticket

    async def s3_ticket(route, value):
        if route == 'backup-authorize':
            raise TicketDenied('auth17_ticket_denied')  # What the real S3 reader raises (fact proof).
        return await real_ticket(route, value)
    monkeypatch.setattr(sqlite_profile.reader, 'ticket', s3_ticket)
    with TestClient(deployment.local.app, base_url=f'http://{HOST}') as client:
        _populate(client, deployment)
        accepted = _local_tool(client, 'backup_create', space_id='alpha', description='S3 off', complete=True)
        assert accepted['status'] == 'accepted', accepted
        _settle(client, deployment.runtime)
        rows = _local_tool(client, 'backup_list', space_id='alpha')['backups']
        row, = [r for r in rows if r['backup_id'] == accepted['backup_id']]
        assert row['state'] == 'failed' and row.get('reason') == 'backup_capture_failed', row
        assert not any(r.get('state') == 'complete' for r in rows)
        published = client.portal.call(deployment.core.list_objects, full.artifact_prefix(accepted['backup_id']))
        assert [o['Key'].rsplit('/', 1)[1] for o in published] == ['attempt.json']  # No archive.
        assert not getattr(get_maintenance_coordinator(), '_holds', {})  # No Graph hold left.
        assert _local_tool(client, 'short_note', space_id='alpha', content='after the S3 refusal',
                           category='observation')['status'] == 'created'


@pytest.mark.parametrize('authority_factory', ['sqlite'], indirect=True)
def test_s3_off_real_graph_reader_gets_no_core_proof_today(monkeypatch, tmp_path, authority_factory):
    """#2973 characterization (pre-existing since #2914, identical on ``main``):
    Graph's real ``NativeCoreReader`` on the external S3 profile talks to Core's
    public listener, whose real local ingress refuses its bearer, so it can
    neither start nor obtain ``backup-authorize``. Only the HTTP transport is
    the ASGI transport into Core's real ``off`` application. Flip this test
    when #2973 is decided."""
    import asyncio
    import httpx
    from starlette.testclient import TestClient
    from mcp_memory.auth import native_reader
    local = _store_local(monkeypatch, tmp_path, authority_factory)
    real_client = httpx.AsyncClient

    def core_client(**kwargs):
        kwargs.pop('limits', None)
        return real_client(transport=httpx.ASGITransport(app=local.app), **kwargs)

    settings = SimpleNamespace(storage_backend='s3', hivemind_auth_core_url=f'http://{HOST}',
                               hivemind_auth_deployment_id=str(uuid4()),
                               hivemind_auth_transport_token='synthetic-machine-bearer',
                               hivemind_core_internal_url=None)
    with TestClient(local.app, base_url=f'http://{HOST}'):
        monkeypatch.setattr(httpx, 'AsyncClient', core_client)
        reader = native_reader.NativeCoreReader(settings, validator=object())
        assert reader.local is False  # S3: Core's machine socket is never selected.

        async def scenario():
            with pytest.raises(native_reader.NativeReadRefusal):
                await reader.start()
            async with core_client(base_url=settings.hivemind_auth_core_url) as client:
                for path in ('/_internal/auth17/check', '/_internal/auth17/tickets/backup-authorize'):
                    response = await client.post(path, json={},
                                                 headers={'Authorization': 'Bearer synthetic-machine-bearer'})
                    assert (response.status_code, response.json()) == (
                        400, {'error': 'local_mode_rejects_credentials'}), path
            forced = native_reader.NativeCoreReader(settings, validator=object())
            forced.started, forced.store = True, True
            forced.client = core_client(base_url=settings.hivemind_auth_core_url)
            with pytest.raises(native_reader.TicketDenied, match='auth17_ticket_denied'):
                await forced.ticket('backup-authorize', dict(
                    tenant_id=str(uuid4()), space_id='alpha', space_created_at='2026-11-23T00:00:00.000000Z',
                    memory_id='m', operation_id=str(uuid4())))
        asyncio.run(scenario())
