"""#1777: store successor of LS3's cross-process witness (Graph first, then Core ``off``).

Replaces ``tests/test_local_authority_observation.py::
test_real_core_bootstrap_first_machine_call_and_cross_process_promotion``, retired by #1730
because its Core started without the authority store and its assertions used the mode record
and the Root. It keeps that test's substance with a real Core ``main()`` process on a store:
Graph becomes ready before Core; Core's machine credential is admitted after Core starts and
an invalid one is refused; a change of the admitted ``off`` epoch made by another process
between job start and promotion prevents the effect. Nothing here reads a Root or a mode
record, and no module #1731 deletes is imported (the ledger fixtures stay in that module).
"""
import asyncio
import os
import socket
import sqlite3
import subprocess
import sys
import time
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import pytest

from hivemind_identity import local_mode_values as values
from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, prime_graph_settings_consumers

MACHINE = 'store-machine-credential-fixture-0123456789abcdef'
IMAGE = 'sha256:' + 'a' * 64
_LAUNCHER = r'''
from live_mem import server

async def unrelated():
    pass

for name in ("_validate_inference_startup", "_start_mid_archive_projection", "_stop_mid_archive_projection",
             "_start_analytics", "_stop_analytics", "_start_auto_consolidation", "_stop_auto_consolidation",
             "_start_trash_retention", "_stop_trash_retention",
             "_close_inference_runtime"):
    setattr(server, name, unrelated)
server.main()
'''


def _free_port():
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        return probe.getsockname()[1]


@pytest.fixture
def store_core(tmp_path):
    """The real Core ``main()`` on an installed ``off`` SQLite authority store, two sockets."""
    import httpx
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.auth_install_cli import install
    from live_mem.core.operational import initialize
    private, data, operational = tmp_path / 'private', tmp_path / 'core', tmp_path / 'operational'
    for directory in (private, data, operational):
        directory.mkdir(mode=0o700)
    path = private / 'authority.sqlite'
    ids = install(path, 'owner@example.org', SQLiteAuthority, auth_mode='off', internal_secret=MACHINE)
    initialize(SimpleNamespace(operational_directory=str(operational)))
    (tmp_path / 'launch_core.py').write_text(_LAUNCHER)
    public, internal = _free_port(), _free_port()
    env = {k: v for k, v in os.environ.items() if not k.startswith(
        ('S3_', 'HIVEMIND_', 'STORAGE_', 'SQLITE_', 'LONG_', 'MCP_', 'AUTH_', 'AUTHORITY_', 'LLMAAS_', 'INFERENCE_'))}
    env.update(AUTHORITY_BACKEND='sqlite', AUTHORITY_STORE_PATH=str(path), AUTHORITY_IMAGE_DIGEST=IMAGE,
               STORAGE_BACKEND='sqlite', SQLITE_PATH=str(data / 'core.db'), SQLITE_DEPLOYMENT_ID=ids['deployment_id'],
               SQLITE_CREATE='true', HIVEMIND_MESH_ENABLED='false', HIVEMIND_AUTH='off',
               HIVEMIND_LOCAL_INGRESS='loopback-bind', HIVEMIND_LOCAL_PORT=str(public),
               MCP_SERVER_HOST='127.0.0.1', MCP_SERVER_PORT=str(public), HIVEMIND_INTERNAL_PORT=str(internal),
               ADMIN_BOOTSTRAP_KEY='store-bootstrap-fixture-' + 'k' * 32,
               LONG_EMBEDDED_TOKEN=MACHINE, OPERATIONAL_DIRECTORY=str(operational))
    started = []

    def start():
        process = subprocess.Popen([sys.executable, str(tmp_path / 'launch_core.py')], cwd=tmp_path, env=env,
                                   stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        started.append(process)
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise AssertionError(process.stdout.read().decode(errors='replace')[-4000:])
            try:
                if httpx.get(f'http://127.0.0.1:{public}/health', timeout=1).status_code == 200:
                    return process
            except httpx.HTTPError:
                time.sleep(0.2)
        raise AssertionError('Core did not become healthy')
    yield SimpleNamespace(start=start, public=public, internal=internal, path=path, ids=ids)
    for process in started:
        process.terminate()
        try:
            process.wait(10)
        except subprocess.TimeoutExpired:
            process.kill()


@pytest.fixture
def graph(monkeypatch, store_core):
    """Graph's local (``sqlite``) profile with the installer's ``graph.env`` values."""
    apply_graph_memory_baseline_env(monkeypatch)
    prime_graph_settings_consumers()
    import boto3
    from mcp_memory.config import get_settings
    from mcp_memory.auth import local_mode_gate, native_reader
    monkeypatch.setattr(boto3, 'client', lambda *a, **k: pytest.fail('local profile constructed an S3 client'))

    def never(*args, **kwargs):
        raise AssertionError('a store deployment read the mode record')
    monkeypatch.setattr(local_mode_gate, 'read_transport_bundle', never)
    monkeypatch.setattr(local_mode_gate, '_read_record', never)
    settings = get_settings().model_copy(update=dict(
        storage_backend='sqlite', graph_storage_backend='sqlite', graph_sqlite_path='/data/graph/graph.db',
        graph_sqlite_deployment_id=store_core.ids['deployment_id'],
        hivemind_core_internal_url=f'http://127.0.0.1:{store_core.internal}',
        hivemind_auth_core_url=f'http://127.0.0.1:{store_core.public}',
        hivemind_auth_deployment_id=store_core.ids['deployment_id'], hivemind_auth_transport_token=MACHINE))
    monkeypatch.setattr('mcp_memory.config.get_settings', lambda: settings)
    monkeypatch.setattr('mcp_memory.auth.middleware.get_settings', lambda: settings)
    monkeypatch.setattr(native_reader, '_reader', None)
    return settings


def _move_epoch(store_core, how):
    """Another process changes the store's admitted window under the live Core."""
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    deployment = store_core.ids['deployment_id']
    if how == 'tampered-epoch':
        # An unaudited write that still moves the store version: Core serves what the store says.
        with sqlite3.connect(store_core.path) as db:
            db.execute('UPDATE deployment SET auth_mode_epoch=auth_mode_epoch+1, store_version=store_version+1')
        return
    store = SQLiteAuthority(store_core.path, deployment)
    try:
        store.transact(None, store.store_version, Audit(str(uuid4()), '2026-11-03T21:00:00.000000Z', 'system',
                       deployment, 'system', deployment, 'authority.auth_mode', 'deployment', deployment, 'success'),
                       lambda tx: tx.set_auth_mode('on'))
    finally:
        store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('how', ['audited-transition', 'tampered-epoch'])
async def test_store_core_first_machine_call_and_cross_process_epoch_fencing(store_core, graph, monkeypatch, how):
    import httpx
    from mcp_memory.auth import native_reader
    from mcp_memory.auth.native_reader import NativeReadRefusal, TicketDenied
    from mcp_memory.core import ingest_queue as module
    # Graph first, exactly as Compose orders it: readiness needs no Core at all.
    reader = native_reader.NativeCoreReader(graph)
    await reader.start()
    monkeypatch.setattr(native_reader, '_reader', reader)
    try:
        with pytest.raises(NativeReadRefusal):
            await reader.check(MACHINE)
        assert reader.mode_context is None and not reader.store  # An outage pins nothing.

        await asyncio.to_thread(store_core.start)
        machine = await reader.check(MACHINE)
        assert machine == dict(type='local-internal', client_name='internal-long', permissions=['read', 'write'],
                               memory_ids=[], mode_epoch=1)
        assert reader.store and reader.mode_context == ('off', 1)
        with pytest.raises(NativeReadRefusal):
            await reader.check(MACHINE[::-1])  # Core proves the bearer itself: an invalid one is refused
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{store_core.public}') as public:
            published = await public.post('/_internal/auth17/check', json={'version': 1},
                                          headers={'Authorization': 'Bearer ' + MACHINE})
            assert (published.status_code, published.json()) == (400, {'error': 'local_mode_rejects_credentials'})

        async def resolve(memory_id, source_path, sha, replace_existing):
            return {'action': 'ingest', 'norm_source_path': source_path, 'reason': 'new'}
        phases = []

        async def pipeline(**kwargs):
            phases.append('started')
            await asyncio.to_thread(_move_epoch, store_core, how)
            try:
                await kwargs['commit_ticket'].open()
            except TicketDenied as denied:
                phases.append(str(denied))
                return {'status': 'error', 'code': str(denied), 'message': 'denied'}
            phases.append('promoted')
            return {'status': 'ok', 'document_id': 'doc'}
        monkeypatch.setattr(module, 'resolve_ingestion', resolve)
        monkeypatch.setattr(module, 'run_ingest_pipeline', pipeline)
        queue = module.IngestQueueService()
        result = await queue.submit(memory_id='m', content=b'text', filename='a.md', sha256=sha256(b'text').hexdigest(),
                                    source_path='a.md', replace_existing=False,
                                    metadata={'hivemind_submission': values.submission('claude', str(uuid4()), 1)})
        job = queue._jobs[result['job_id']]
        for _ in range(1000):
            if job.status not in ('queued', 'running'):
                break
            await asyncio.sleep(0.01)
        # Started on a real store answer, held at promotion: never promoted.
        assert (job.status, job.error) == ('held', 'mode_changed')
        assert phases == ['started', 'mode_changed']
        with pytest.raises(NativeReadRefusal):
            await reader.check(MACHINE)  # the moved window stays refused until Graph restarts
    finally:
        await reader.close()


@pytest.mark.asyncio
async def test_off_backup_proofs_reach_core_only_on_its_machine_socket(store_core, graph):
    """#2914: the ``off`` ingress never serves /_internal/auth17, so Graph's two
    complete-archive proofs go to Core's machine socket, behind the machine bearer."""
    import httpx
    from mcp_memory.auth import native_reader
    from mcp_memory.auth.native_reader import TicketDenied
    await asyncio.to_thread(store_core.start)
    reader = native_reader.NativeCoreReader(graph)
    await reader.start()
    try:
        await reader.check(MACHINE)
        assert reader.mode_context == ('off', 1)
        class Published:
            async def post(self, *args, **kwargs):
                raise AssertionError('a backup proof used the published listener')
            async def aclose(self):
                pass
        reader.client = Published()
        proof = dict(tenant_id=str(uuid4()), space_id='absent', space_created_at='2026-11-22T20:00:00.000000Z',
                     operation_id=str(uuid4()), memory_id='mem-absent')
        # Reaches Core's real backup handler, which refuses an unknown cut (403).
        with pytest.raises(TicketDenied, match='^auth17_ticket_denied$'):
            await reader.ticket('backup-authorize', proof)
        with pytest.raises(TicketDenied, match='^auth17_ticket_denied$'):
            await reader.ticket('backup-restore-authorize', dict(proof, request_sha256='a'*64, action='restore'))
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{store_core.internal}') as machine:
            path = '/_internal/auth17/tickets/backup-authorize'
            body = dict(version=1, deployment_id=store_core.ids['deployment_id'], **proof)
            assert (await machine.post(path, json=body)).status_code == 401
            assert (await machine.post(path, json=body, headers={'Authorization': 'Bearer ' + MACHINE[::-1]})).status_code == 401
            # Every other ticket route stays absent from the machine socket.
            other = await machine.post('/_internal/auth17/tickets/capture-authorize', json=body,
                                       headers={'Authorization': 'Bearer ' + MACHINE})
            assert other.status_code == 404
        async with httpx.AsyncClient(base_url=f'http://127.0.0.1:{store_core.public}') as public:
            published = await public.post('/_internal/auth17/tickets/backup-authorize', json={'version': 1})
            assert published.status_code == 404
    finally:
        await reader.close()
