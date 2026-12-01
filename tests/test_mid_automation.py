"""Automatic policy uses the existing compactor and archive worker offline."""
from types import SimpleNamespace
import asyncio
from unittest.mock import AsyncMock

import pytest

from live_mem.config import Settings, get_settings
from live_mem.core import mid_automation
from live_mem.core.write_sink import DirectLocalWriteSink
from tests.test_mid_archive_projection import setup_case
from live_mem.core.consolidation_queue import ConsolidationQueueService
from live_mem.core.locks import LockManager


def test_default_policy_and_independent_env_opt_out(monkeypatch, tmp_path):
    monkeypatch.delenv('MID_AUTO_COMPACT', raising=False)
    monkeypatch.delenv('MID_AUTO_ARCHIVE', raising=False)
    monkeypatch.delenv('MID_AUTO_ARCHIVE_SPACES', raising=False)
    settings = Settings(_env_file=None)
    assert settings.mid_auto_compact is True
    assert settings.mid_auto_archive is True
    assert settings.mid_auto_archive_spaces is None  # #1993: unset keeps every space.
    monkeypatch.setenv('MID_AUTO_COMPACT', 'false')
    settings = Settings(_env_file=None)
    assert settings.mid_auto_compact is False and settings.mid_auto_archive is True
    monkeypatch.setenv('MID_AUTO_ARCHIVE', 'false')
    assert Settings(_env_file=None).mid_auto_archive is False
    # #1993 allowlist: an explicit empty list admits zero spaces; entries are exact.
    for text, expected in (('[]', []), ('["space-a", "Space_B"]', ['space-a', 'Space_B'])):
        monkeypatch.setenv('MID_AUTO_ARCHIVE_SPACES', text)
        assert Settings(_env_file=None).mid_auto_archive_spaces == expected
    # Anything else fails closed at startup, never as an unrestricted list.
    invalid = ('null', '', ' ', 'space-a', '"space-a"', 'space-a,space-b', '{"space-a": true}', '[1]',
               '[null]', '["_system"]', '["../space"]', '["space-a\\n"]', '["' + 'a' * 65 + '"]',
               '["space-a", "space-a"]', '["space-a"')
    for text in invalid:
        monkeypatch.setenv('MID_AUTO_ARCHIVE_SPACES', text)
        with pytest.raises(ValueError, match='(?i)mid_auto_archive_spaces'):
            Settings(_env_file=None)
    # The .env file and the operator draft export take the same path.
    from hivemind_inference.operator_config import serialize_changes, validate_settings_changes
    from live_mem.core.configuration import CORE_FIELDS
    monkeypatch.delenv('MID_AUTO_ARCHIVE_SPACES')
    dotenv = tmp_path / 'archive.env'
    # A bare key (no `=`) is read as None by python-dotenv: present, not absent.
    for text in ('MID_AUTO_ARCHIVE_SPACES=null\n', 'MID_AUTO_ARCHIVE_SPACES=\n', 'MID_AUTO_ARCHIVE_SPACES\n',
                 'MCP_SERVER_PORT=8002\nmid_auto_archive_spaces\n'):
        dotenv.write_text(text)
        with pytest.raises(ValueError, match='(?i)mid_auto_archive_spaces'):
            Settings(_env_file=dotenv)
    dotenv.write_text('MCP_SERVER_PORT=8002\n')  # Genuinely absent keeps every space.
    assert Settings(_env_file=dotenv).mid_auto_archive_spaces is None
    normalized, _ = validate_settings_changes(Settings.model_construct(), CORE_FIELDS,
                                              {'MID_AUTO_ARCHIVE_SPACES': ['space-a']})
    dotenv.write_text(serialize_changes(normalized))
    assert Settings(_env_file=dotenv).mid_auto_archive_spaces == ['space-a']


def test_automatic_consolidation_threshold_has_one_env_default(monkeypatch):
    monkeypatch.delenv('AUTO_CONSOLIDATION_THRESHOLD', raising=False)
    assert Settings(_env_file=None).auto_consolidation_threshold == 50
    monkeypatch.setenv('AUTO_CONSOLIDATION_THRESHOLD', '75')
    assert Settings(_env_file=None).auto_consolidation_threshold == 75
    monkeypatch.setenv('AUTO_CONSOLIDATION_THRESHOLD', '0')
    assert Settings(_env_file=None).auto_consolidation_threshold == 0
    monkeypatch.setenv('AUTO_CONSOLIDATION_THRESHOLD', '-1')
    with pytest.raises(ValueError, match='AUTO_CONSOLIDATION_THRESHOLD'):
        Settings(_env_file=None)


@pytest.fixture
async def automatic_case(monkeypatch):
    from datetime import datetime, timezone
    from live_mem.core import consolidation_queue as queue_module
    storage, _, _, _, _, _ = await setup_case()
    async def list_and_get(prefix, *, nested=None):
        rows = [row['Key'] for row in await storage.list_objects(prefix) if not row['Key'].endswith('.keep')]
        if nested is not None:  # mirrors StorageService: nested keys are never read
            nested.extend(key for key in rows if '/' in key[len(prefix):])
            rows = [key for key in rows if '/' not in key[len(prefix):]]
        return [{'key': key, 'content': await storage.get(key)} for key in rows]
    storage.list_and_get = list_and_get
    settings = SimpleNamespace(auto_consolidation_threshold=50,
        consolidation_cooldown_seconds=60, consolidation_batch_size=2,
        mid_auto_compact=True, mid_auto_archive=False, bank_file_max_size=35000)
    engine = SimpleNamespace(write_sink=DirectLocalWriteSink(storage),
        compact_bank=AsyncMock(return_value={'status': 'ok', 'files_over_limit': 0}))
    registry = SimpleNamespace(resolve_sink=AsyncMock(return_value=engine.write_sink),
        mid_engine=AsyncMock(return_value=engine))
    now = [1_800_000_000.0]
    queue = ConsolidationQueueService()
    monkeypatch.setattr(mid_automation, 'get_settings', lambda: settings)
    monkeypatch.setattr(mid_automation, 'get_engine_registry', lambda: registry)
    monkeypatch.setattr(mid_automation, 'get_storage', lambda: storage, raising=False)
    monkeypatch.setattr(queue_module, 'get_settings', lambda: settings)
    monkeypatch.setattr(queue_module, 'get_lock_manager', lambda: LockManagerSingleton)
    monkeypatch.setattr(queue_module, '_queue_service', queue)
    monkeypatch.setattr(queue_module, '_now', lambda: datetime.fromtimestamp(now[0], timezone.utc).isoformat())
    monkeypatch.setattr('live_mem.core.auth_runtime.get_auth_runtime', lambda: None)
    LockManagerSingleton = LockManager()
    async def execute(space_id, **kwargs):
        assert kwargs['agent'] == ''  # operator policy, complete eligible snapshot
        rows = await storage.list_and_get(space_id + '/live/')
        for row in rows:
            await storage.delete(row['key'])
        meta = await storage.get_json(space_id + '/_meta.json')
        meta['last_consolidation'] = datetime.fromtimestamp(now[0], timezone.utc).isoformat()
        await storage.put_json(space_id + '/_meta.json', meta)
        return {'status': 'ok', 'notes_processed': len(rows)}
    consolidate = AsyncMock(side_effect=execute)
    monkeypatch.setattr(queue_module, 'get_consolidator', lambda: SimpleNamespace(consolidate=consolidate))
    service = mid_automation.AutoConsolidationService(queue=queue, clock=lambda: now[0])
    monkeypatch.setattr(mid_automation, '_auto_consolidation_service', service, raising=False)
    async def notes(count):
        for i in range(count):
            await storage.put(f'archive-test/live/note-{i:03d}.md', f'# Synthetic note {i}\nContent {i}')
    yield storage, settings, engine, queue, service, consolidate, now, notes
    await queue.close()


async def test_automatic_threshold_override_and_default_inheritance(automatic_case):
    _, settings, _, _, service, _, _, _ = automatic_case
    assert (await service.status('archive-test'))['threshold'] == 50
    await service.configure('archive-test', 80)
    settings.auto_consolidation_threshold = 60
    policy = await service.status('archive-test')
    assert policy['threshold'] == 80 and policy['source'] == 'space'
    await service.configure('archive-test', 'default')
    policy = await service.status('archive-test')
    assert policy['threshold'] == 60 and policy['source'] == 'instance'
    await service.configure('archive-test', 0)
    assert (await service.status('archive-test'))['state'] == 'disabled'


async def test_operator_policy_save_detects_stale_edits_under_existing_lock(automatic_case):
    # Existing configure/inherit oracle above covers persistence. This adds
    # only #1390's conditional edit, preserving the existing pending marker.
    storage, settings, _, _, service, *_ = automatic_case
    incarnation = (await service.status('archive-test'))['space_created_at']
    expected = {'source': 'instance', 'threshold': 50, 'space_created_at': incarnation}
    saved = await service.configure('archive-test', 0, expected=expected)
    assert saved['threshold'] == 0 and saved['source'] == 'space'
    before = await storage.get_json(service._key('archive-test'))
    with pytest.raises(mid_automation.AutomaticConsolidationRefused, match='policy_conflict'):
        await service.configure('archive-test', 90, expected=expected)
    assert await storage.get_json(service._key('archive-test')) == before
    with pytest.raises(mid_automation.AutomaticConsolidationRefused, match='policy_conflict'):
        await service.configure('archive-test', 90, expected={'source': 'space', 'threshold': 0, 'space_created_at': 'old-incarnation'})
    await service.configure('archive-test', 'default', expected={'source': 'space', 'threshold': 0, 'space_created_at': incarnation})
    settings.auto_consolidation_threshold = 70
    assert (await service.status('archive-test'))['threshold'] == 70
    denied = {'status': 'error', 'reason': 'access_revoked'}
    assert await service.configure('archive-test', 90, authorize=lambda: denied) == denied
    assert (await service.status('archive-test'))['source'] == 'instance'


async def test_automatic_count_queues_once_at_threshold_and_preserves_compaction(automatic_case, monkeypatch):
    storage, _, engine, queue, service, consolidate, now, notes = automatic_case
    storage.list_and_get = AsyncMock(wraps=storage.list_and_get)
    storage.list_objects = AsyncMock(wraps=storage.list_objects)
    await notes(49)
    waiting = await service.check_space('archive-test')
    storage.list_and_get.assert_not_awaited()
    assert waiting['status'] == 'waiting' and waiting['pending_notes'] == 49
    assert 'eligible_notes' not in waiting  # raw listing is only an upper bound
    storage.list_objects.assert_awaited_once_with('archive-test/live/')
    consolidate.assert_not_awaited()
    await notes(50)
    entered = asyncio.Event()
    execute = consolidate.side_effect
    async def observed(*args, **kwargs):
        result = await execute(*args, **kwargs)
        entered.set()
        return result
    consolidate.side_effect = observed
    service.start()  # real process producer scans the storage prefixes
    try:
        await asyncio.wait_for(entered.wait(), 2)
    finally:
        await service.stop()
    result = (await queue.get_space_summary('archive-test'))['latest_jobs'][0]
    assert result['trigger'] == {'kind': 'note_threshold', 'threshold': 50, 'source': 'instance', 'eligible_notes': 50}
    assert result['status'] == 'succeeded'
    consolidate.assert_awaited_once()
    engine.compact_bank.assert_awaited_once_with('archive-test', dry_run=False)
    assert (await service.status('archive-test'))['pending_job'] is None
    assert service._task is None
    await notes(50)
    reads = storage.list_and_get.await_count
    assert (await service.check_space('archive-test'))['reason'] == 'cooldown'
    assert storage.list_and_get.await_count == reads
    queue._jobs.clear()  # model bounded history eviction; metadata remains durable
    service = mid_automation.AutoConsolidationService(queue=queue, clock=lambda: now[0])
    monkeypatch.setattr(mid_automation, '_auto_consolidation_service', service)
    assert (await service.check_space('archive-test'))['reason'] == 'cooldown'
    assert storage.list_and_get.await_count == reads
    now[0] += 60
    await service.check_space('archive-test')
    await queue._workers['archive-test']
    assert consolidate.await_count == 2


async def test_automatic_failure_is_paused_across_service_restart_until_manual_success(automatic_case, monkeypatch):
    storage, _, _, queue, service, consolidate, now, notes = automatic_case
    await notes(50)
    consolidate.side_effect = RuntimeError('PRIVATE PROVIDER DETAILS')
    submitted = await service.check_space('archive-test')
    await queue._workers['archive-test']
    assert (await queue.get_job(submitted['job_id']))['status'] == 'failed'
    restarted = mid_automation.AutoConsolidationService(queue=queue, clock=lambda: now[0])
    monkeypatch.setattr(mid_automation, '_auto_consolidation_service', restarted)
    service = restarted
    now[0] += 3600
    assert (await restarted.check_space('archive-test'))['reason'] == 'automatic_run_needs_attention'
    assert len(await storage.list_and_get('archive-test/live/')) == 50
    assert consolidate.await_count == 1
    consolidate.side_effect = None
    consolidate.return_value = {'status': 'ok', 'notes_processed': 50}
    await queue.enqueue('archive-test', '', 'manager')
    await queue._workers['archive-test']
    resumed = await service.status('archive-test')
    assert resumed['pending_job'] is None
    assert (resumed['state'], resumed['reason']) == ('waiting', 'eligibility_not_checked')


async def test_automatic_native_and_shared_routes_do_not_start_work(automatic_case, monkeypatch, caplog):
    _, _, _, queue, service, consolidate, _, notes = automatic_case
    await notes(50)
    monkeypatch.setattr('live_mem.core.auth_runtime.get_auth_runtime', lambda: object())
    assert (await service.check_space('archive-test'))['reason'] == 'native_maintenance_unqualified'
    consolidate.assert_not_awaited()
    await queue.observe_manual_compaction('archive-test', 'manager', AsyncMock(return_value={'status': 'ok'}))
    assert 'Automatic consolidation remains paused' not in caplog.text
    monkeypatch.setattr('live_mem.core.auth_runtime.get_auth_runtime', lambda: None)
    registry = SimpleNamespace(resolve_sink=AsyncMock(return_value=object()))
    monkeypatch.setattr(mid_automation, 'get_engine_registry', lambda: registry)
    assert (await service.check_space('archive-test'))['reason'] == 'direct_local_route_required'
    consolidate.assert_not_awaited()


async def test_automatic_consolidation_never_runs_in_an_unproven_local_mode_process(automatic_case, monkeypatch):
    # #2913 (contract §7.5): under `off` automatic work runs only with its own
    # captured provenance AND a store-proven epoch. A process whose `off` mode
    # is not bound to the authority store (and has no readable mode record)
    # proves nothing, so nothing admits, configures, scans or writes the
    # control object. The proven path is tests/test_local_mode_automatic_pipeline.py.
    from live_mem.core import local_mode
    storage, _, _, queue, service, consolidate, _, notes = automatic_case
    await notes(50)
    assert (await service.eligibility('archive-test'))['status'] == 'ready'  # positive control
    local_mode._state = local_mode.ModeState('off', 1, (), '33333333-3333-4333-8333-333333333333')
    # The durable record is the only proof left: this storage holds none.
    monkeypatch.setattr('live_mem.core.storage.get_storage', lambda: storage)
    refused = await service.check_space('archive-test')
    assert (refused['status'], refused['reason']) == ('blocked', 'mode_unverifiable')
    status = await service.status('archive-test')
    assert (status['state'], status['reason']) == ('blocked', 'mode_unverifiable')
    with pytest.raises(mid_automation.AutomaticConsolidationRefused, match='local_caller_required'):
        await service.configure('archive-test', 10)
    with pytest.raises(ValueError, match='qualified operator scope'):
        await queue.enqueue('archive-test', '', 'automatic', automatic=True, local_submission={})
    await queue.observe_manual_compaction('archive-test', 'manager', AsyncMock(return_value={'status': 'ok'}))
    # Unproven mode: the manual receipt stands; no control object is touched.
    assert await storage.get_json('archive-test/_auto_consolidation.json') is None
    # The process producer reaches its mode check and never lists storage
    # prefixes: under `off` its candidates come from the store only.
    scanned, checked = asyncio.Event(), mid_automation._local_mode
    def observed():
        scanned.set()
        return checked()
    monkeypatch.setattr(mid_automation, '_local_mode', observed)
    storage.list_prefixes = AsyncMock(wraps=storage.list_prefixes)
    service.start()
    try:
        await asyncio.wait_for(scanned.wait(), 2)
        await asyncio.sleep(0)
    finally:
        await service.stop()
    storage.list_prefixes.assert_not_awaited()
    consolidate.assert_not_awaited()
    assert await storage.get_json('archive-test/_auto_consolidation.json') is None


async def test_automatic_status_preserves_the_last_closed_refusal(automatic_case, monkeypatch):
    _, _, _, _, service, _, _, _ = automatic_case
    with monkeypatch.context() as patch:
        patch.setattr('live_mem.core.consolidation_queue.assert_space_not_reserved',
            AsyncMock(side_effect=RuntimeError('synthetic reservation')))
        assert (await service.check_space('archive-test'))['status'] == 'blocked'
    status = await service.status('archive-test')
    assert (status['state'], status['reason']) == ('blocked', 'automatic_state_unavailable')
    monkeypatch.setattr(service, 'eligibility', AsyncMock(return_value={
        'status': 'not_applicable', 'reason': 'native_maintenance_unqualified'}))
    await service.check_space('archive-test')
    status = await service.status('archive-test')
    assert (status['state'], status['reason']) == ('not_applicable', 'native_maintenance_unqualified')


async def test_idle_lane_admission_is_atomic_and_manual_work_stays_available(automatic_case):
    _, _, _, queue, service, consolidate, _, notes = automatic_case
    await notes(50)
    entered, release = asyncio.Event(), asyncio.Event()
    async def execute(*args, **kwargs):
        entered.set()
        await release.wait()
        return {'status': 'ok', 'notes_processed': 50}
    consolidate.side_effect = execute
    try:
        results = await asyncio.gather(*(service.check_space('archive-test') for _ in range(5)))
        await entered.wait()
        assert len([r for r in results if r.get('job_id')]) == 1
        assert all(r.get('reason') == 'lane_busy' for r in results if not r.get('job_id'))
        assert (await service.status('archive-test'))['state'] == 'running'
        # Manual global requests keep their existing queue semantics.
        manual = await queue.enqueue('archive-test', '', 'manager')
        assert manual['status'] == 'queued' and 'trigger' not in manual
    finally:
        release.set()  # a failed guard oracle must not strand the fixture worker
    await queue._workers['archive-test']
    assert consolidate.await_count == 2


async def test_disabled_and_space_override_control_actual_admission(automatic_case):
    _, settings, _, queue, service, consolidate, _, notes = automatic_case
    settings.auto_consolidation_threshold = 0
    await notes(50)
    assert (await service.check_space('archive-test'))['status'] == 'disabled'
    await service.configure('archive-test', 51)
    waiting = await service.check_space('archive-test')
    assert waiting['pending_notes'] == 50 and 'eligible_notes' not in waiting
    await notes(51)
    job = await service.check_space('archive-test')
    assert job['trigger']['source'] == 'space' and job['trigger']['threshold'] == 51
    await queue._workers['archive-test']
    consolidate.assert_awaited_once()


async def test_automatic_count_reuses_publication_and_short_receipt_deferrals(automatic_case, monkeypatch):
    storage, _, _, _, service, consolidate, _, notes = automatic_case
    await notes(51)
    # #1408: a nested legacy object is never an eligible note, so it can
    # neither reach the threshold nor be offered to the deferral helpers.
    await storage.put('archive-test/live/_origin/legacy.json', 'legacy')
    publication = AsyncMock(return_value={'archive-test/live/note-000.md'})
    receipts = AsyncMock(return_value={'archive-test/live/note-001.md'})
    monkeypatch.setattr('live_mem.core.publication.deferred_notes', publication)
    monkeypatch.setattr('live_mem.core.short_receipts.deferred_receipted_notes', receipts)
    result = await service.check_space('archive-test')
    assert result['status'] == 'waiting' and result['eligible_notes'] == 49
    assert len(await storage.list_and_get('archive-test/live/')) == 51 + 1
    publication.assert_awaited_once()
    assert len(publication.call_args.args[2]) == 51
    receipts.assert_awaited_once()
    assert len(receipts.call_args.args[2]) == 50
    consolidate.assert_not_awaited()


async def test_quarantined_source_does_not_trigger_automatic_consolidation(automatic_case, monkeypatch):
    storage, settings, _, _, service, consolidate, _, notes = automatic_case
    settings.auto_consolidation_threshold = 2
    await notes(2)
    key = 'archive-test/live/note-000.md'
    original = 'é' * 300
    await storage.put(key, original)
    monkeypatch.setattr('live_mem.core.consolidation_journal.RECORD_BYTES', 1000)

    result = await service.check_space('archive-test')

    assert result['status'] == 'waiting'
    assert result['eligible_notes'] == 1
    assert result['quarantined_notes'] == {'journal_source_capacity': 1}
    assert (await service.status('archive-test'))['last_check']['quarantined_notes'] == result['quarantined_notes']
    assert await storage.get(key) == original
    consolidate.assert_not_awaited()


@pytest.mark.parametrize('fault', ['corrupt', 'incarnation', 'unverified_write'])
async def test_unverified_automatic_control_never_enters_provider(automatic_case, monkeypatch, fault):
    storage, _, _, queue, service, consolidate, _, notes = automatic_case
    await notes(50)
    await service.configure('archive-test', 50)
    key = service._key('archive-test')
    if fault in ('corrupt', 'incarnation'):
        record = await storage.get_json(key)
        record['threshold' if fault == 'corrupt' else 'space_created_at'] = 'invalid'
        await storage.put_json(key, record)
        result = await service.check_space('archive-test')
        assert result['reason'] == 'automatic_state_invalid'
    else:
        original = storage.get_json
        async def wrong_readback(key_):
            record = await original(key_)
            if key_ == key and record.get('pending_job'):
                record['pending_job'] = None
            return record
        monkeypatch.setattr(storage, 'get_json', wrong_readback)
        result = await service.check_space('archive-test')
        await queue._workers['archive-test']
        assert (await queue.get_job(result['job_id']))['status'] == 'failed'
    consolidate.assert_not_awaited()


async def test_worker_revalidates_space_incarnation_before_any_automatic_effect(automatic_case):
    storage, _, _, queue, service, consolidate, _, notes = automatic_case
    from live_mem.core import consolidation_queue as module
    await notes(50)
    async with module.get_lock_manager().consolidation('archive-test'):
        job = await service.check_space('archive-test')
        meta = await storage.get_json('archive-test/_meta.json')
        meta['created_at'] = '2026-10-28T12:00:00Z'
        await storage.put_json('archive-test/_meta.json', meta)
    await queue._workers['archive-test']
    skipped = await queue.get_job(job['job_id'])
    assert skipped['result']['automatic_skip_reason'] == 'space_identity_unverified'
    assert skipped['status'] == 'failed' and skipped['result']['status'] == 'not_run'
    assert 'not started' in skipped['error']
    assert await storage.get_json(service._key('archive-test')) is None
    consolidate.assert_not_awaited()
    next_job = await service.check_space('archive-test')
    assert next_job['status'] == 'running'  # a skipped request never starts cooldown
    await queue._workers['archive-test']


@pytest.mark.parametrize('failure', ['compaction', 'interrupted'])
async def test_maintenance_failure_or_interruption_pauses_until_verified_manual_maintenance(automatic_case, failure):
    _, _, engine, queue, service, consolidate, _, notes = automatic_case
    await notes(50)
    entered = asyncio.Event()
    if failure == 'compaction':
        engine.compact_bank.return_value = {'status': 'error', 'recovery_required': True}
    else:
        async def interrupted(*args, **kwargs):
            entered.set()
            await asyncio.Future()
        consolidate.side_effect = interrupted
    job = await service.check_space('archive-test')
    worker = queue._workers['archive-test']
    if failure == 'interrupted':
        await entered.wait()
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
    else:
        await worker
        assert (await queue.get_job(job['job_id']))['status'] == 'succeeded'  # SHORT committed separately
    assert (await service.status('archive-test'))['state'] == 'blocked'
    await service.configure('archive-test', 'default')
    assert (await service.status('archive-test'))['pending_job'] == job['job_id']
    await service.finish('archive-test', {'status': 'ok', 'notes_processed': 0})
    assert (await service.status('archive-test'))['state'] == 'blocked'
    assert (await service.check_space('archive-test'))['reason'] == 'automatic_run_needs_attention'
    # The existing manual compaction observer writes its terminal receipt first.
    async def verified():
        return {'status': 'ok', 'files_over_limit': 0}
    await queue.observe_manual_compaction('archive-test', 'manager', verified)
    resumed = await service.status('archive-test')
    assert resumed['pending_job'] is None
    assert (resumed['state'], resumed['reason']) == ('waiting', 'eligibility_not_checked')
    assert (await queue.get_space_summary('archive-test'))['manual_compaction']['status'] == 'succeeded'


@pytest.fixture
def engine_case(monkeypatch):
    settings = SimpleNamespace(mid_auto_compact=True, mid_auto_archive=True, mid_auto_archive_spaces=None,
                               bank_file_max_size=35000)
    engine = SimpleNamespace(write_sink=object(), compact_bank=AsyncMock())
    registry = SimpleNamespace(mid_engine=AsyncMock(return_value=engine))
    monkeypatch.setattr(mid_automation, 'get_settings', lambda: settings)
    monkeypatch.setattr(mid_automation, 'get_engine_registry', lambda: registry)
    return settings, engine, registry


@pytest.mark.asyncio
async def test_disabled_compaction_does_not_resolve_or_mutate(engine_case):
    settings, engine, registry = engine_case
    settings.mid_auto_compact = False
    assert (await mid_automation.compact_after_consolidation('space'))['status'] == 'disabled'
    registry.mid_engine.assert_not_awaited()
    engine.compact_bank.assert_not_awaited()


@pytest.mark.asyncio
async def test_shared_route_never_calls_compactor(engine_case):
    _, engine, _ = engine_case
    result = await mid_automation.compact_after_consolidation('space')
    assert result['status'] == 'not_applicable'
    assert result['reason'] == 'direct_local_route_required'
    engine.compact_bank.assert_not_awaited()


@pytest.mark.asyncio
async def test_existing_compactor_called_once_with_timestamped_result(engine_case):
    _, engine, _ = engine_case
    engine.write_sink = DirectLocalWriteSink(storage=object())
    engine.compact_bank.return_value = {'status': 'ok', 'files_over_limit': 1, 'preimage_id': 'capture'}
    result = await mid_automation.compact_after_consolidation('space')
    engine.compact_bank.assert_awaited_once_with('space', dry_run=False)
    assert result['status'] == 'ok' and result['preimage_id'] == 'capture'
    assert result['started_at'].endswith('+00:00') and result['finished_at'].endswith('+00:00')


@pytest.mark.asyncio
async def test_unknown_compactor_failure_never_claims_unchanged_bank(engine_case):
    _, engine, _ = engine_case
    engine.write_sink = DirectLocalWriteSink(storage=object())
    engine.compact_bank.side_effect = RuntimeError('secret completion')
    result = await mid_automation.compact_after_consolidation('space')
    assert result['status'] == 'error' and result['recovery_required'] is True
    assert 'secret' not in str(result)


async def two_space_case():
    """The existing one-space harness plus an identical second live space."""
    from live_mem.core.mid_archive import prepare_mid_archive
    from tests.test_mid_archive_projection import TEXT
    storage, docs, key, long, _, worker = await setup_case()
    meta = await storage.get_json('archive-test/_meta.json')
    await storage.put_json('archive-other/_meta.json', {**meta, 'space_id': 'archive-other'})
    preimage = 'archive-other/2026-09-16T10-00-00-' + 'b' * 32
    await storage.put('_backups/' + preimage + '/bank/nested/progress.md', TEXT)
    other = await prepare_mid_archive(storage, space_id='archive-other', preimage_id=preimage, documents=docs)
    return storage, {'archive-test': key, 'archive-other': other}, long, worker


@pytest.mark.asyncio
@pytest.mark.parametrize('switch,allowed,admitted,space_off', [
    (False, None, set(), None),                       # Historical global pause.
    (False, ['archive-test'], set(), None),           # The switch overrides any allowlist.
    (True, None, {'archive-test', 'archive-other'}, None),  # Absent list: unchanged behavior.
    (True, [], set(), None),                          # Explicit empty list: zero spaces.
    (True, ['archive-test'], {'archive-test'}, None),
    (True, ['archive-other'], {'archive-other'}, None),
    (True, ['Archive-test', 'archive', 'archive-other-x'], set(), None),  # Exact, case-sensitive.
    (True, None, {'archive-other'}, 'archive-test'),
    (False, ['archive-test'], set(), 'archive-test'),
])
async def test_archive_opt_out_retains_work_then_resumes(monkeypatch, switch, allowed, admitted, space_off):
    storage, keys, long, worker = await two_space_case()
    original = {space: await storage.get(key) for space, key in keys.items()}
    backups = {key: value for key, value in storage.snapshot().items() if key.startswith('_backups/')}
    listed = []
    list_objects = storage.list_objects
    async def spy(prefix, *args, **kwargs):
        listed.append(prefix)
        return await list_objects(prefix, *args, **kwargs)
    monkeypatch.setattr(storage, 'list_objects', spy)
    settings = get_settings()
    monkeypatch.setattr(settings, 'mid_auto_archive', switch)
    monkeypatch.setattr(settings, 'mid_auto_archive_spaces', allowed)
    from live_mem.core import mid_policy
    if space_off is not None:
        async def overrides(space, **kwargs):
            return (38000, False) if space == space_off else (None, True)
        monkeypatch.setattr(mid_policy, 'mid_overrides', overrides)
    for space in keys:
        policy = await mid_automation.automation_policy(space)
        assert policy['archive_enabled'] is (space in admitted)
        assert policy['archive_eligibility'] == ('eligible' if space in admitted
                                                 else 'global_pause' if not switch else 'space_disabled'
                                                 if space == space_off else 'not_allowlisted')
        assert policy['file_threshold_bytes'] == (38000 if space == space_off else settings.bank_file_max_size)
    # The automatic loop and the direct per-space entry point share the policy.
    await worker.run_once()
    for space in keys:
        await worker.run_space(space)
    assert {space for space, *_ in long.submissions} == admitted
    for space, key in keys.items():
        if space in admitted:
            assert await storage.get(key) is None
        else:  # Excluded work is never even listed; record bytes stay identical.
            assert await storage.get(key) == original[space]
            assert not any(prefix.startswith(space + '/') for prefix in listed)
    assert {key: value for key, value in storage.snapshot().items() if key.startswith('_backups/')} == backups
    # Resumption: once eligible, the existing verified path completes the rest.
    monkeypatch.setattr(settings, 'mid_auto_archive', True)
    monkeypatch.setattr(settings, 'mid_auto_archive_spaces', ['archive-test', 'archive-other'])
    space_off = None
    await worker.run_once()
    assert all([await storage.get(key) is None for key in keys.values()])
    assert sorted(space for space, *_ in long.submissions) == ['archive-other', 'archive-test']


@pytest.mark.asyncio
@pytest.mark.parametrize('status,notes,expected', [('ok', 1, True), ('ok', 0, False), ('partial', 1, False), ('error', 0, False)])
async def test_queue_automatic_stage_keeps_lock_and_consolidation_outcome(monkeypatch, engine_case, status, notes, expected):
    from live_mem.core import consolidation_queue as module
    _, engine, _ = engine_case
    locks = LockManager()
    monkeypatch.setattr(module, 'get_lock_manager', lambda: locks)
    monkeypatch.setattr(module, 'get_consolidator', lambda: SimpleNamespace(consolidate=AsyncMock(
        return_value={'status': status, 'notes_processed': notes})))
    engine.write_sink = DirectLocalWriteSink(storage=object())
    async def compact(*args, **kwargs):
        assert locks.consolidation('space').locked()
        return {'status': 'error', 'failure_reason': 'compaction_prepare_failed'}
    engine.compact_bank.side_effect = compact
    queue = ConsolidationQueueService()
    submitted = await queue.enqueue('space', '', 'test')
    await queue._workers['space']
    job = await queue.get_job(submitted['job_id'])
    assert engine.compact_bank.await_count == int(expected)
    assert job['status'] == ('succeeded' if status == 'ok' else 'failed')
    if expected:
        assert job['result']['auto_compaction']['status'] == 'error'


@pytest.mark.asyncio
async def test_cancelled_maintenance_preserves_successful_consolidation(monkeypatch, engine_case):
    import asyncio
    from live_mem.core import consolidation_queue as module
    _, engine, _ = engine_case
    monkeypatch.setattr(module, 'get_consolidator', lambda: SimpleNamespace(consolidate=AsyncMock(
        return_value={'status': 'ok', 'batch_size': 2, 'notes_total': 2,
                      'notes_processed': 1, 'batches_total': 1, 'batches_completed': 1})))
    engine.write_sink = DirectLocalWriteSink(storage=object())
    engine.compact_bank.side_effect = asyncio.CancelledError()
    queue = ConsolidationQueueService()
    submitted = await queue.enqueue('space', '', 'test')
    await queue._workers['space']
    job = await queue.get_job(submitted['job_id'])
    assert job['status'] == 'succeeded'
    assert job['result']['auto_compaction']['status'] == 'cancelled'
    assert job['result']['auto_compaction']['recovery_required'] is True
    assert job['progress']['phase'] == 'done'
    assert job['progress']['batch_size'] == 2
    assert job['progress']['notes_total'] == 2
    assert job['progress']['notes_done'] == 1
    assert job['progress']['batches_total'] == 1
    assert job['progress']['batches_done'] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('connected', [False, True])
async def test_status_reports_policy_and_backlog_even_when_unbound(monkeypatch, engine_case, connected):
    from live_mem.core import graph_bridge
    storage, _, _, _, _, _ = await setup_case()
    monkeypatch.setattr(graph_bridge, 'get_storage', lambda: storage)
    service = graph_bridge.GraphBridgeService()
    monkeypatch.setattr(service, '_connection_status', AsyncMock(
        return_value={'status': 'ok', 'connected': connected}))
    result = await service.status('archive-test')
    assert result['mid_automation']['compaction_enabled'] is True
    assert result['mid_automation']['archive_enabled'] is True
    assert result['mid_automation']['archive_eligibility'] == 'eligible'
    assert result['mid_archive_projection']['pending'] == 1
    # #1993: per-space status follows effective eligibility and names its cause,
    # without echoing the configured list; the pending backlog stays visible.
    settings = mid_automation.get_settings()
    settings.mid_auto_archive_spaces = ['other-space']
    excluded = await service.status('archive-test')
    assert excluded['mid_automation']['archive_enabled'] is False
    assert excluded['mid_automation']['archive_eligibility'] == 'not_allowlisted'
    assert 'other-space' not in repr(excluded) and excluded['mid_archive_projection']['pending'] == 1
    settings.mid_auto_archive = False
    paused = await service.status('archive-test')
    assert (paused['mid_automation']['archive_enabled'], paused['mid_automation']['archive_eligibility']) == (
        False, 'global_pause')


@pytest.mark.asyncio
async def test_cancelled_transaction_preserves_existing_recovery_receipt(engine_case):
    import asyncio
    _, engine, _ = engine_case
    engine.write_sink = DirectLocalWriteSink(storage=object())
    cancelled = asyncio.CancelledError()
    cancelled.compaction_preimage_id = 'space/preimage'
    cancelled.compaction_rollback_failures = ({'filename': 'facts.md', 'error': 'compaction_rollback_readback_unverified'},)
    engine.compact_bank.side_effect = cancelled
    with pytest.raises(asyncio.CancelledError) as caught:
        await mid_automation.compact_after_consolidation('space')
    result = caught.value.mid_auto_compaction_result
    assert result['preimage_id'] == 'space/preimage'
    assert result['recovery_required'] is True
    assert result['failures'][0]['error'] == 'compaction_rollback_readback_unverified'


@pytest.mark.asyncio
@pytest.mark.parametrize('browser', [False, True])
async def test_auto_followup_reuses_real_compactor_with_retained_source_and_pending_capture(monkeypatch, engine_case, browser):
    from dataclasses import replace
    from uuid import uuid4
    from live_mem.core import consolidator as module
    from live_mem.core.auth_maintenance import MaintenanceIdentity, current_maintenance
    from live_mem.core.mid_archive import projection_status
    from tests.test_consolidator_compaction import CompactionStorage, make_service
    _, engine, _ = engine_case
    storage = CompactionStorage()
    await storage.put('space-a/bank/facts.md', 'f' * 120)
    service = make_service(max_size=100)
    service._plan_single_file_compaction = AsyncMock(return_value=(
        'c' * 60, {'status': 'ok', 'action': 'edit', 'operation_reasons': ('Remove repetition.',)}))
    sink = DirectLocalWriteSink(storage)
    engine.write_sink = sink
    identity = MaintenanceIdentity(str(uuid4()), str(uuid4()), None, 'manage', 'consolidate') if browser else None
    expected_identity = replace(identity, purpose='compact') if identity is not None else None

    async def compact(space, dry_run):
        assert current_maintenance.get() == expected_identity
        return await service.compact_bank(space, dry_run=dry_run)

    engine.compact_bank = compact
    monkeypatch.setattr(module, 'get_storage', lambda: storage)
    monkeypatch.setattr(module, 'assert_space_not_reserved', AsyncMock())
    with module._direct_local_compaction_authority(module._issue_direct_local_compaction_authority('space-a', sink)):
        result = await mid_automation.compact_after_consolidation('space-a', native_identity=identity)
    assert result['status'] == 'ok', result
    assert current_maintenance.get() is None
    assert await storage.get('space-a/bank/facts.md') == 'c' * 60
    assert await storage.get('_backups/' + result['preimage_id'] + '/bank/facts.md') == 'f' * 120
    assert (await projection_status(storage, 'space-a'))['pending'] == 1
    assert result['files'][0]['compacted_size'] == 60
