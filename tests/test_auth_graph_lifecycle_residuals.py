"""Consumed Graph restart and session-only reduction contracts, not browser login."""

import asyncio
from contextlib import asynccontextmanager
from hashlib import sha256
from types import SimpleNamespace

import pytest

from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, prime_graph_settings_consumers
from tests.test_asgi_lifespan_integration import _lifespan
from tests.test_auth_coordinated_maintenance import installation


def _graph_factory(monkeypatch, settings):
    from mcp_memory import server
    from mcp_memory.core import graph
    from mcp_memory.core import storage, ingest_queue, backup, reindex
    from mcp_memory.auth import native_reader
    from hivemind_inference.process_window import ProcessWindowGate

    # Each case is a distinct process; all its applications share the same gate.
    monkeypatch.setattr(server, '_process_window', ProcessWindowGate(service='Graph residual'))
    monkeypatch.setattr(server, 'settings', settings)
    monkeypatch.setattr('mcp_memory.config.get_settings', lambda: settings)
    monkeypatch.setattr('mcp_memory.auth.middleware.get_settings', lambda: settings)
    monkeypatch.setattr(server, '_graph_service', None)
    monkeypatch.setattr(graph, '_graph_service', None)
    for module, name in ((server, '_storage_service'), (storage, '_storage_service'),
                         (ingest_queue, '_queue_service'), (server, '_backup_service'),
                         (backup, '_backup_service'), (reindex, '_reindex_service')):
        monkeypatch.setattr(module, name, None)
    monkeypatch.setattr(native_reader, '_reader', None)
    async def unrelated():
        pass
    for name in ('_validate_inference_startup', '_initialize_graph_document_schema',
                 '_close_llm_singletons', '_close_inference_runtime'):
        monkeypatch.setattr(server, name, unrelated)
    return server._create_app


@pytest.mark.asyncio
async def test_actual_token_validation_tracks_clean_factory_restart_and_pins_injection(monkeypatch, installation):
    from coverage import Coverage
    apply_graph_memory_baseline_env(monkeypatch)
    prime_graph_settings_consumers()
    from mcp_memory.config import get_settings
    from mcp_memory.core import graph
    from mcp_memory.auth import token_manager
    from mcp_memory.auth.s3_token_validator import S3TokenValidator

    settings = get_settings().model_copy(update={'hivemind_auth_core_url': '',
        'hivemind_auth_deployment_id': '', 'hivemind_auth_transport_token': '',
        'graph_auth_mode': 'legacy'})  # #2776: the 1.6 registry is a declared mode
    factory = _graph_factory(monkeypatch, settings)
    from hivemind_inference import maintenance
    owners = []
    def owned_factory(window, role, supplied_settings, *paths, **kwargs):
        # Inject only the installation provider seam. Real ownership, lease,
        # ingress, drain, release and factory shutdown callbacks remain consumed.
        assert role == 'graph' and supplied_settings is settings
        owner = maintenance.ServingOwner(installation, role, window)
        owners.append(owner)
        return owner
    monkeypatch.setattr(maintenance, 'factory_owner', owned_factory)
    async def legacy_root(_self):
        return '{"version":2,"tokens":[]}'
    monkeypatch.setattr(S3TokenValidator, '_read_tokens_json_from_s3', legacy_root)
    # The legacy installation has no mode record (on/epoch 0). Supply that
    # independent observation too; keep the actual reader and owner lifecycle.
    monkeypatch.setattr('mcp_memory.auth.local_mode_gate.read_transport_bundle', lambda: None)
    monkeypatch.setattr(token_manager, '_token_manager', None)
    bearer = 'synthetic-legacy-graph-restart-bearer'
    digest = sha256(bearer.encode()).hexdigest()
    made = []

    class Graph:
        def __init__(self, name):
            self.name, self.closed, self.lookups = name, 0, []
        @asynccontextmanager
        async def session(self):
            assert self.closed == 0, 'TokenManager used a closed serving Graph'
            async def run(query, **arguments):
                assert 'MATCH (t:Token' in query
                self.lookups.append(arguments['hash'])
                async def single():
                    if arguments['hash'] != digest:
                        return None
                    return {'t': dict(hash=digest, client_name=self.name, email=None,
                        permissions=['read'], memory_ids=['ordinary'], created_at=None,
                        expires_at=None, is_active=True)}
                return SimpleNamespace(single=single)
            yield SimpleNamespace(run=run)
        async def close(self):
            self.closed += 1
    def create_graph():
        value = Graph('serving-'+str(len(made)+1))
        made.append(value)
        return value
    monkeypatch.setattr(graph, 'GraphService', create_graph)
    manager = token_manager.get_token_manager()
    pinned = Graph('injected-owner')
    injected = token_manager.TokenManager(graph_service=pinned)
    life = None
    cap = 90 if Coverage.current() is not None else 30
    try:
        async with asyncio.timeout(cap):
            life = _lifespan(factory())
            await life.startup()
            assert not life.startup_failed and not life.should_exit
            first = await manager.validate_token(bearer)
            assert first.client_name == 'serving-1' and first.token_hash == digest
            assert (await injected.validate_token(bearer)).client_name == 'injected-owner'
            assert await manager.validate_token('wrong-bearer') is None
            await life.shutdown()
            assert not life.shutdown_failed and made[0].closed == 1
            assert graph._graph_service is None
            assert installation.document('graph.json')['status'] == 'clean'
            life = None
            life = _lifespan(factory())
            await life.startup()
            assert not life.startup_failed and not life.should_exit
            assert token_manager.get_token_manager() is manager
            second = await manager.validate_token(bearer)
            assert second.client_name == 'serving-2' and second.token_hash == digest
            assert made[0].lookups == [digest, sha256(b'wrong-bearer').hexdigest()]
            assert made[1].lookups == [digest] and made[1].closed == 0
            assert (await injected.validate_token(bearer)).client_name == 'injected-owner'
            assert pinned.lookups == [digest, digest] and pinned.closed == 0
            await life.shutdown()
            assert not life.shutdown_failed and made[1].closed == 1
            assert len(owners) == 2 and owners[0].owner_id != owners[1].owner_id
            assert installation.document('graph.json')['status'] == 'clean'
            life = None
    finally:
        if life is not None:
            async with asyncio.timeout(60 if Coverage.current() is not None else 10):
                await life.shutdown()
