"""#2913: automatic consolidation, compaction and the MID archive under ``off``.

Search before adding (docs/WORKFLOW_ENGINEERING.md section 4): the automatic
producer is covered under ``on`` by tests/test_mid_automation.py and
tests/test_auth_store_automation.py; local jobs by tests/test_local_declared.py
(manual selection, held epochs, worker caller isolation). None drives the
automatic producer, the follow-up compaction or the archive capture of a
store-bound ``off`` deployment, so this module adds that path on the real
``off`` application (`_store_local`) with the real compactor.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from hivemind_identity import local_mode_values as values
from live_mem.core import local_mode
from tests.test_authority_store import authority_factory  # noqa: F401 (fixture)
from tests.test_local_declared import HOST, _store_local

PENDING = 'vault/_mid_archive_pending/'


def _tool(client, tool, who='claude', **arguments):
    return client.post('/api/tool', headers={'x-hivemind-agent': who},
                       json={'tool': tool, 'arguments': arguments}).json()


@pytest.fixture
def pipeline(monkeypatch, tmp_path, authority_factory):  # noqa: F811
    """A store-bound ``off`` app whose queue, producer and compactor are real."""
    from starlette.testclient import TestClient
    from live_mem.core import consolidation_queue, engines, mid_automation
    from live_mem.core.consolidator import ConsolidatorService
    from tests.test_consolidator_compaction import make_service

    local = _store_local(monkeypatch, tmp_path, authority_factory)
    monkeypatch.setattr(consolidation_queue, '_queue_service', None)
    monkeypatch.setattr(mid_automation, '_auto_consolidation_service', None)
    settings = mid_automation.get_settings()
    monkeypatch.setattr(settings, 'mid_auto_compact', True)
    monkeypatch.setattr(settings, 'consolidation_cooldown_seconds', 0)
    compactor = make_service(max_size=10_000)
    compactor._plan_single_file_compaction = AsyncMock(return_value=(
        '# Compacted\n\n' + 'c' * 40 + '\n',
        dict(status='ok', action='edit', operation_reasons=('Remove repetition.',))))
    runs = []

    class SelectingConsolidator:
        """The queue's consolidation step: real selection, one MID write."""
        _batch_size = 5
        _context_window = 131_072

        async def consolidate(self, space_id, *, agent, storage, **_options):
            inputs = await ConsolidatorService._collect_inputs(
                SimpleNamespace(_max_notes=100), space_id, agent=agent, storage=storage)
            selected = sorted(note['key'] for note in inputs['notes'])
            await storage.put(f'{space_id}/bank/activeContext.md', '# Active\n\n' + 'a' * 400 + '\n')
            for key in selected:
                await storage.delete(key)
            runs.append((type(storage).__name__, agent, selected))
            return {'status': 'ok', 'notes_processed': len(selected)}

    monkeypatch.setattr(consolidation_queue, 'get_consolidator', lambda: SelectingConsolidator())
    with TestClient(local.app, base_url=f'http://{HOST}') as client:
        queue = consolidation_queue.get_consolidation_queue()
        registry = engines.EngineRegistry(storage=local.storage, consolidator=compactor, queue=queue)
        monkeypatch.setattr(engines, 'get_engine_registry', lambda: registry)
        monkeypatch.setattr(mid_automation, 'get_engine_registry', lambda: registry)
        service = mid_automation.AutoConsolidationService(queue=queue)
        monkeypatch.setattr(mid_automation, '_auto_consolidation_service', service)

        async def settle():
            worker = queue._workers.get('vault')
            if worker is not None:
                await asyncio.wait_for(worker, 15)

        yield SimpleNamespace(client=client, local=local, queue=queue, service=service, runs=runs,
                              compactor=compactor, registry=registry, settle=lambda: client.portal.call(settle),
                              call=client.portal.call)


def _legacy_note(storage):
    # A note of another kind (legacy, no closed provenance) in a common space.
    storage.objects['vault/live/20261028T000000_claude_observation_abcd1234.md'] = (
        b'---\ntimestamp: "2026-10-28T00:00:00+00:00"\nagent: "claude"\ncategory: "observation"\n'
        b'tags: []\nspace_id: "vault"\n---\n\nlegacy')


def _live(storage):
    return sorted(key for key in storage.objects if key.startswith('vault/live/') and key.endswith('.md'))


def test_threshold_runs_consolidation_compaction_and_capture_with_automatic_provenance(pipeline):
    client, local, service = pipeline.client, pipeline.local, pipeline.service
    created = _tool(client, 'space_create', space_id='vault', description='local',
                    mid_file_threshold_bytes=300)
    assert created['status'] == 'created', created
    row = local.store.read(local.tenant, lambda q: q.get('spaces', ('vault',)))
    assert (row['mid_file_threshold_bytes'], row['mid_archive_enabled']) == (300, None)

    configured = _tool(client, 'space_auto_consolidation', 'codex', space_id='vault', threshold=3)
    assert (configured['status'], configured['threshold'], configured['source']) == ('ok', 3, 'space'), configured
    control = json.loads(local.storage.objects['vault/_auto_consolidation.json'])
    assert (control['version'], control['threshold'], control['pending_job']) == (1, 3, None)

    _legacy_note(local.storage)
    for who in ('claude', 'codex'):
        assert _tool(client, 'short_note', who, space_id='vault', content=who, category='observation')['status'] == 'created'
    waiting = pipeline.call(service.check_space, 'vault')
    # Three objects are listed, but only this deployment's two local notes count.
    assert (waiting['status'], waiting['reason'], waiting['eligible_notes']) == ('waiting', 'below_threshold', 2), waiting
    assert not pipeline.runs

    assert _tool(client, 'short_note', 'claude', space_id='vault', content='third', category='observation')['status'] == 'created'
    state = local_mode.current_mode_state()
    started = pipeline.call(service.check_space, 'vault')
    assert started['trigger'] == {'kind': 'note_threshold', 'threshold': 3, 'source': 'space', 'eligible_notes': 3}
    assert started['submission'] == values.submission('hivemind-automatic', state.origin_instance_id, state.epoch)
    assert started['scope_label'] == "This deployment's local notes (automatic)"
    pipeline.settle()

    job = _tool(client, 'bank_consolidation_status', 'codex', job_id=started['job_id'])
    assert job['status'] == 'succeeded', job
    assert job['result']['notes_processed'] == 3
    assert job['result']['auto_compaction']['status'] == 'ok', job['result']['auto_compaction']
    kind, agent, selected = pipeline.runs[-1]
    assert (kind, agent, len(selected)) == ('LocalAutomaticMidStorage', '', 3)
    # The legacy note is never selected by an automatic run (§6).
    assert _live(local.storage) == ['vault/live/20261028T000000_claude_observation_abcd1234.md']

    captures = [key for key in local.storage.objects if key.startswith(PENDING)]
    assert len(captures) == 1
    capture = json.loads(local.storage.objects[captures[0]])
    assert capture['submission'] == started['submission'] and 'mode_context' not in capture
    for document in capture['documents']:
        assert f"_backups/{capture['preimage_id']}/bank/{document['bank_path']}" in local.storage.objects
    # The projector's own gate admits it under the current epoch.
    assert pipeline.call(local_mode.job_hold, capture['submission'], 'vault') is None
    # The projector binds the capture's proven submission while it provisions
    # the space's first LONG binding (a never-bound local space), and only then.
    from live_mem.core import graph_bridge
    from live_mem.core.locks import LockManager
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    seen = []

    class Long:
        async def archive_index_status(self, space_id):
            return {'status': 'ok'}

        async def prepare_ingest(self, space_id):
            seen.append((graph_bridge._local_store_caller(space_id), graph_bridge._local_store_caller('other'),
                         local_mode.current_local_job(space_id)))
            return {'status': 'error'}
    projector = MidArchiveProjector(storage=local.storage, long_engine=Long(), registry=pipeline.registry,
                                    locks=LockManager())
    pipeline.call(projector._project_record, 'vault', captures[0])
    assert seen == [(True, False, capture['submission'])]
    assert local_mode.current_local_job('vault') is None and not graph_bridge._local_store_caller('vault')

    control = json.loads(local.storage.objects['vault/_auto_consolidation.json'])
    assert control['pending_job'] is None
    info = _tool(client, 'space_info', 'codex', space_id='vault')
    automatic = info['automatic_consolidation']
    assert (automatic['threshold'], automatic['source'], automatic['pending_job']) == (3, 'space', None), automatic
    assert automatic['state'] not in ('not_applicable', 'blocked'), automatic


def test_compaction_effects_reprove_the_epoch(pipeline, monkeypatch):
    """A mode transition after the consolidation stops every compaction effect."""
    from hivemind_authority.protocol import Audit
    client, local, service = pipeline.client, pipeline.local, pipeline.service
    assert _tool(client, 'space_create', space_id='vault', description='local',
                 mid_file_threshold_bytes=300)['status'] == 'created'
    assert _tool(client, 'space_auto_consolidation', space_id='vault', threshold=1)['status'] == 'ok'
    assert _tool(client, 'short_note', space_id='vault', content='one', category='observation')['status'] == 'created'
    original = pipeline.compactor._plan_single_file_compaction

    async def transition_then_plan(*args, **kwargs):
        # The record moves under the running process (an operator or restore).
        deployment = local.deployment
        if local.store.read(None, lambda q: q.auth_mode) == 'off':
            local.store.transact(None, local.store.store_version, Audit(str(uuid4()), local.now, 'system',
                deployment, 'system', deployment, 'authority.auth_mode', 'deployment', deployment, 'success'),
                lambda tx: tx.set_auth_mode('on'))
        return await original(*args, **kwargs)
    pipeline.compactor._plan_single_file_compaction = transition_then_plan
    before = {key: value for key, value in local.storage.objects.items() if key.startswith('vault/bank/')}
    started = pipeline.call(service.check_space, 'vault')
    assert started['status'] == 'running', started
    pipeline.settle()
    job = _tool(client, 'bank_consolidation_status', 'codex', job_id=started['job_id'])
    # The process's admitted epoch no longer matches the store: the status
    # read itself may be refused; the storage is the evidence.
    compaction = (job.get('result') or {}).get('auto_compaction', {})
    assert compaction.get('status') != 'ok', job
    assert not [key for key in local.storage.objects if key.startswith(PENDING)]
    assert not [key for key in local.storage.objects if key.startswith('_backups/vault/')]
    after = {key: value for key, value in local.storage.objects.items() if key.startswith('vault/bank/')}
    # Only the consolidation's own write (before the transition) changed MID.
    assert set(after) == set(before)
    assert all(after[key] == before[key] for key in before if key != 'vault/bank/activeContext.md')


def test_producer_candidates_are_common_active_spaces_only(pipeline, monkeypatch):
    client, local, service = pipeline.client, pipeline.local, pipeline.service
    for space in ('vault', 'beta'):
        assert _tool(client, 'space_create', space_id=space, description=space)['status'] == 'created'
    real = local.runtime.authority_snapshot()
    alpha = next(row for row in real.tables['spaces'] if row['space_id'] == 'vault')
    owner = '00000000-0000-0000-0000-000000000003'
    rows = [*real.tables['spaces'],
            # Retained from an earlier `on` period, or not active: never candidates.
            dict(alpha, space_id='personal-owner', kind='personal', owner_user_id=owner),
            dict(alpha, space_id='mesh-space', mesh_bound=1),
            dict(alpha, space_id='retired-space', status='retired', retired_at=alpha['created_at']),
            dict(alpha, space_id='preparing-space', status='preparing'),
            dict(alpha, space_id='other-tenant', tenant_id='00000000-0000-0000-0000-000000000009')]
    rows = [dict(row, status='retiring') if row['space_id'] == 'beta' else row for row in rows]
    monkeypatch.setattr(local.runtime, 'authority_snapshot',
                        lambda: SimpleNamespace(deployment=real.deployment, tables={'spaces': rows}))
    assert pipeline.call(service._local_candidates) == ['vault']
    # Only `off` with its admitted epoch yields candidates.
    state = local_mode.current_mode_state()
    local_mode._state = local_mode.ModeState('off', state.epoch + 1, (), state.origin_instance_id, store_bound=True)
    try:
        assert pipeline.call(service._local_candidates) == []
    finally:
        local_mode._state = state


def test_local_mid_policy_is_set_and_reset_with_an_audited_event(pipeline):
    client, local = pipeline.client, pipeline.local
    assert _tool(client, 'space_create', space_id='vault', description='local')['status'] == 'created'
    row = lambda: local.store.read(local.tenant, lambda q: q.get('spaces', ('vault',)))
    changed = _tool(client, 'space_update', 'codex', space_id='vault', mid_archive_enabled=False,
                    mid_file_threshold_bytes=4096)
    assert changed == {'status': 'ok', 'space_id': 'vault', 'mid_file_threshold_bytes': 4096,
                       'mid_archive_enabled': False}, changed
    assert (row()['mid_file_threshold_bytes'], row()['mid_archive_enabled']) == (4096, 0)
    status = _tool(client, 'long_status', 'codex', space_id='vault')
    policy = status.get('mid_automation')
    if policy is not None:  # LONG may be unreachable in this harness; the policy is still read.
        assert (policy['archive_enabled'], policy['file_threshold_bytes']) == (False, 4096), policy
    reset = _tool(client, 'space_update', 'codex', space_id='vault', mid_archive_enabled='default',
                  mid_file_threshold_bytes='default')
    assert (reset['mid_file_threshold_bytes'], reset['mid_archive_enabled']) == (None, None), reset
    assert (row()['mid_file_threshold_bytes'], row()['mid_archive_enabled']) == (None, None)
    with local.store._session():
        events = local.store._db.execute(
            "SELECT action,actor_id,credential_kind FROM audit_events WHERE target_id='vault' "
            "AND action='space_mid_policy_set' ORDER BY seq").fetchall()
    actor = values.local_actor_id('codex')
    assert [(e['action'], e['actor_id'], e['credential_kind']) for e in events] == [
        ('space_mid_policy_set', actor, 'local_declared')] * 2
    assert local.store.verify_audit()
    invalid = _tool(client, 'space_update', 'codex', space_id='vault', mid_file_threshold_bytes=0)
    assert invalid['status'] == 'error' and row()['mid_file_threshold_bytes'] is None
    assert _tool(client, 'space_update', 'codex', space_id='ghost', mid_archive_enabled=False) == \
        local_mode.space_unavailable()


@pytest.mark.asyncio
async def test_mid_policy_stays_a_portal_session_setting_outside_local_mode(monkeypatch):
    """Authenticated mode keeps its refusal for both tools (no local caller)."""
    from live_mem.auth import context
    from live_mem.tools import register_all_tools
    from live_mem.tools.exposure import HivemindMCPServer

    server = HivemindMCPServer('mid-policy-on')
    register_all_tools(server)
    tools = server._tool_manager._tools
    monkeypatch.setattr(context, 'get_effective_token_info', lambda: {'type': 'agent', 'permissions': ['manage']})
    monkeypatch.setattr(context, 'check_access', lambda *_: None)
    monkeypatch.setattr(context, 'check_write_permission', lambda: None)
    monkeypatch.setattr(context, 'check_manage_permission', lambda: None)
    created = await tools['space_create'].fn(space_id='vault', description='x', mid_archive_enabled=False)
    assert created == {'status': 'error', 'message': 'Initial MID policy requires a Portal session'}
    updated = await tools['space_update'].fn(space_id='vault', mid_archive_enabled=False)
    assert updated == {'status': 'error', 'message': 'MID policy changes require a Portal session'}


def test_off_compaction_sink_needs_a_job_or_a_caller_but_consolidation_route_proof_does_not(pipeline):
    """The worker proves the consolidation route without a caller (its storage
    is the job's own); a compaction sink without a job scope or caller refuses."""
    from live_mem.core.local_mode import LocalJobStorage, automatic_submission, local_job_scope
    from live_mem.core.write_sink import StagedWriteNotImplemented
    client, compactor = pipeline.client, pipeline.compactor
    assert _tool(client, 'space_create', space_id='vault', description='local')['status'] == 'created'

    async def resolve(operation, scoped):
        if scoped:
            with local_job_scope(automatic_submission(), 'vault'):
                return await compactor._resolve_direct_local_compaction_sink('vault', operation=operation)
        return await compactor._resolve_direct_local_compaction_sink('vault', operation=operation)

    routed = pipeline.call(resolve, 'consolidate', False)
    assert not isinstance(routed.storage, LocalJobStorage)  # route proof only
    with pytest.raises(StagedWriteNotImplemented):
        pipeline.call(resolve, 'compact', False)
    assert isinstance(pipeline.call(resolve, 'compact', True).storage, LocalJobStorage)


def test_projection_binding_effects_reprove_the_capture_epoch(pipeline, monkeypatch):
    """Round-1 finding: the capture's LONG bookkeeping is fenced by its epoch.

    The mode record moves while the embedded binding is being provisioned
    (an awaited remote call); the binding metadata, the archive pin and any
    later remote provisioning are then refused, and nothing is written.
    """
    from hivemind_authority.protocol import Audit
    from live_mem.core import graph_bridge
    from live_mem.core.local_mode import LocalModeError, automatic_submission, local_job_scope
    client, local = pipeline.client, pipeline.local
    assert _tool(client, 'space_create', space_id='vault', description='local')['status'] == 'created'
    bridge = graph_bridge.GraphBridgeService()
    submission = automatic_submission()
    before = local.storage.objects['vault/_meta.json']

    def move_epoch():
        deployment = local.deployment
        if local.store.read(None, lambda q: q.auth_mode) == 'off':
            local.store.transact(None, local.store.store_version, Audit(str(uuid4()), local.now, 'system',
                deployment, 'system', deployment, 'authority.auth_mode', 'deployment', deployment, 'success'),
                lambda tx: tx.set_auth_mode('on'))

    async def provisioned_while_the_epoch_moved(space_id, *, provision):
        move_epoch()  # e.g. an operator or restore acting during the awaited Graph call
        block = {'binding': 'embedded', 'url': 'http://graph-memory:8080/mcp', 'memory_id': 'm', 'ontology': 'general'}
        return graph_bridge.GraphMemoryConfig(**{**block, 'token': 'x'}), block, None
    monkeypatch.setattr(bridge, '_resolve_or_embedded', provisioned_while_the_epoch_moved)

    async def run():
        with local_job_scope(submission, 'vault'):
            config, error = await bridge._load_gm_config('vault', provision=True)
            assert config is None and error['status'] == 'error'
            assert not (await local.storage.get_json('vault/_meta.json')).get('graph_memory')  # still unbound
            # A binding persisted earlier (seeded directly): the archive pin is
            # the next bookkeeping write, and the epoch has already moved.
            meta = dict(await local.storage.get_json('vault/_meta.json'), graph_memory={
                'binding': 'embedded', 'url': 'http://graph-memory:8080/mcp', 'memory_id': 'm', 'ontology': 'general'})
            await local.storage.put_json('vault/_meta.json', meta)
            key = bridge._archive_binding_key('vault', meta)
            with pytest.raises(LocalModeError):
                await bridge._persist_archive_marker('vault', meta, {'memory_id': 'a', 'initial_preimage_id': 'p'},
                                                     previous=None)
            with pytest.raises(LocalModeError):
                await graph_bridge._prove_local_job('vault')
            return key
    key = pipeline.call(run)
    assert before != local.storage.objects['vault/_meta.json']  # only the test's own seed
    assert key not in local.storage.objects


def test_embedded_provisioning_reproves_the_job_immediately_before_memory_create(pipeline, monkeypatch):
    """Round-2 finding: the real provisioning path; the epoch moves during the
    awaited memory_list, so no memory_create may follow."""
    from types import SimpleNamespace as NS
    from hivemind_authority.protocol import Audit
    from live_mem.core import graph_bridge
    from live_mem.core.local_mode import automatic_submission, local_job_scope
    client, local = pipeline.client, pipeline.local
    assert _tool(client, 'space_create', space_id='vault', description='local')['status'] == 'created'
    bridge = graph_bridge.GraphBridgeService()
    calls = []

    def move_epoch():
        deployment = local.deployment
        local.store.transact(None, local.store.store_version, Audit(str(uuid4()), local.now, 'system',
            deployment, 'system', deployment, 'authority.auth_mode', 'deployment', deployment, 'success'),
            lambda tx: tx.set_auth_mode('on'))

    class Graph:
        async def call_tool(self, name, arguments):
            calls.append(name)
            if name == 'system_health':
                return {'status': 'ok'}
            if name == 'memory_list':
                move_epoch()  # an operator or restore during the awaited list
                return {'status': 'ok', 'memories': []}
            return {'status': 'ok'}
    settings = NS(long_embedded_url='http://graph-memory:8080/mcp')
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', lambda *_a, **_k: 'machine-token')
    monkeypatch.setattr(bridge, '_local_memory_namespace_error', lambda *_a: _none())
    monkeypatch.setattr(bridge, '_guard_url', lambda *_a: None)
    monkeypatch.setattr(bridge, '_health_ok', lambda *_a: True)
    monkeypatch.setattr(bridge, '_make_client', lambda *_a, **_k: Graph())
    monkeypatch.setattr(local.runtime, 'authenticate', lambda *_a, **_k: _value(NS(mode='internal')))

    async def run():
        meta = await local.storage.get_json('vault/_meta.json')
        with local_job_scope(automatic_submission(), 'vault'):
            return await bridge._provision_embedded('vault', meta, settings)
    config, block, error = pipeline.call(run)
    assert calls == ['system_health', 'memory_list']  # never memory_create
    assert config is None and block is None and error['status'] == 'error'


async def _none():
    return None


async def _value(value):
    return value
