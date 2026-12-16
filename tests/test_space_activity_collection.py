"""STATS-2: reconcile real admission/queue boundaries with durable history."""
import asyncio
import json
from unittest.mock import AsyncMock

import pytest

from live_mem.auth.context import current_token_info
from live_mem.core import analytics, consolidation_queue as queue_module
from live_mem.core.analytics import records as rec
from live_mem.core.live import LiveService
from tests.analytics_history_support import Clock, FakeStorage, make_space, make_writer, records_of
from tests.test_engine_short import LiveFakeStorage


@pytest.fixture
def collected(monkeypatch):
    storage, clock = FakeStorage(), Clock()
    make_space(storage)
    writer, registry = make_writer(storage, clock)
    monkeypatch.setattr(analytics, '_writer', writer)
    return storage, clock, writer, registry


async def drain(collected):
    storage, clock, writer, _ = collected
    clock.advance(seconds=1)
    await writer._form()
    await writer._send(clock())
    return [r for r in records_of(storage) if r['kind'] != 'lifecycle']


def split_automatic_compaction(rows):
    """Separate STATS-3 (#696) automatic compaction children from consolidation.

    The queue receipts its follow-up compaction as a distinct child operation.
    Consolidation reconciliation excludes it, but no other family may appear.
    """
    ops = [r for r in rows if r['kind'] == 'operation']
    consolidation = [r for r in ops if r['family'] == 'consolidation']
    children = [r for r in ops if r['family'] != 'consolidation']
    assert all(r['family'] == 'compaction' and r['origin'] == 'automatic'
               and r['op'] == r['parent'] + ':compact' for r in children)
    assert {r['parent'] for r in children} <= {r['op'] for r in consolidation}
    return consolidation, children


async def test_admission_is_after_put_and_utf8_bytes_exact(monkeypatch, collected):
    storage = LiveFakeStorage()
    storage.objects['alpha/_meta.json'] = '{}'
    monkeypatch.setattr('live_mem.core.live.get_storage', lambda: storage)
    monkeypatch.setattr('live_mem.core.reservation_guard.assert_space_not_reserved', AsyncMock())
    monkeypatch.setattr('live_mem.core.live.assert_space_not_reserved', AsyncMock())
    monkeypatch.setattr('live_mem.core.reservation_guard.assert_direct_local_allowed', AsyncMock())
    from live_mem.core.hivemind.lifecycle import WriteRoute
    monkeypatch.setattr('live_mem.core.hivemind.lifecycle.resolve_write_route', AsyncMock(return_value=WriteRoute.DIRECT_LOCAL))
    original = storage.put
    entered, release = asyncio.Event(), asyncio.Event()
    async def gated(key, content):
        entered.set()
        await release.wait()
        await original(key, content)
    monkeypatch.setattr(storage, 'put', gated)
    info = {'client_name': 'agent-é', 'permissions': ['write']}
    token = current_token_info.set(info)
    try:
        task = asyncio.create_task(LiveService().write_note('alpha', 'decision', 'secret note é'))
        await entered.wait()
        assert not [r for r in collected[2]._buffer if r['kind'] == 'admission']
        release.set()
        result = await task
    finally:
        current_token_info.reset(token)
    rows = await drain(collected)
    assert len(rows) == 1
    row = rows[0]
    assert row['kind'] == 'admission' and row['agent'] == info['client_name']
    assert row['agent_display_name'] == 'agent-é'
    assert row['agent_id'] == info.get('agent_id')
    assert row['bytes'] == result['size'] == len(storage.objects['alpha/live/' + result['filename']].encode())
    assert 'secret note' not in json.dumps(row) and 'filename' not in row


@pytest.mark.parametrize('result,state', [
    ({'status': 'ok', 'notes_total': 0}, 'no_action'),
    ({'status': 'ok', 'notes_total': 3, 'notes_processed': 3, 'notes_discarded_count': 1}, 'succeeded'),
    ({'status': 'partial', 'notes_total': 3, 'notes_processed': 1}, 'partial'),
    ({'status': 'partial', 'failure_reason': 'consolidation_cancelled'}, 'cancelled'),
    ({'status': 'error', 'message': 'secret provider detail'}, 'failed'),
])
async def test_queue_terminal_taxonomy_and_reconciliation(monkeypatch, collected, result, state):
    monkeypatch.setattr(queue_module, 'assert_space_not_reserved', AsyncMock())
    class Runner:
        async def consolidate(self, space_id, **kw):
            cb = kw['progress_callback']
            await cb({'llm_attempt_started': True})
            await cb({'llm_attempt_started': True})
            return result
    monkeypatch.setattr(queue_module, 'get_consolidator', Runner)
    monkeypatch.setattr('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(return_value={'status': 'error'}))
    q = queue_module.ConsolidationQueueService()
    reply = await q.enqueue('alpha', '', 'agent')
    await q.close()
    rows = await drain(collected)
    ops, children = split_automatic_compaction(rows)
    assert [r['parent'] for r in children] == ([reply['job_id']] if state == 'succeeded' else [])
    assert {r['op'] for r in ops} == {reply['job_id']}
    assert [r['state'] for r in ops][:2] == ['queued', 'running']
    winner = max(ops, key=rec.revision_key)
    assert winner['state'] == state and winner['attempts'] == 0  # this double dispatches no provider calls
    assert winner['llm_prompt_tokens'] is None
    assert 'secret provider' not in json.dumps(ops)
    assert all(r['family'] == 'consolidation' for r in ops)
    assert winner['notes_processed'] == result.get('notes_processed')


async def test_snapshot_excludes_placeholders_and_sidecars(monkeypatch, collected):
    from live_mem.core.analytics.snapshots import SpaceSampler
    storage, clock, writer, registry = collected
    async def prefixes(*args, **kwargs):
        return ['_system/', 'alpha/']
    monkeypatch.setattr(storage, 'list_prefixes', prefixes, raising=False)
    original = storage.list_objects
    calls = []
    async def listing(prefix, **kwargs):
        calls.append((prefix, kwargs))
        return await original(prefix)
    monkeypatch.setattr(storage, 'list_objects', listing)
    storage.objects.update({'alpha/live/.keep': '', 'alpha/live/_origin/x.json': 'private',
        'alpha/live/20261012T090000_agent_decision_abcd.md': 'é',
        'alpha/bank/.keep': '', 'alpha/bank/a.md': 'abc',
        'alpha/bank/MANIFEST.json': '{}', 'alpha/bank/_meta.json': '{}',
        'alpha/bank/_internal/x.md': 'private', 'alpha/live/.hidden.md': 'private',
        'alpha/live/not-a-note.json': '{}'})
    sampler = SpaceSampler(writer)
    await sampler.sample()
    rows = await drain(collected)
    row = next(r for r in rows if r['kind'] == 'snapshot')
    assert row['short_pending'] == 1 and row['short_bytes'] == 2
    assert row['mid_files'] == 1 and row['mid_bytes'] == 3
    assert row['oldest_pending_at'].startswith('2026-10-12T09:00:00')
    assert row['archive_pending'] == 0
    assert len(calls) == 3 and all(kw['max_keys'] == 1000 for _, kw in calls)  # #3752: paged, no refusal
    await sampler.sample()
    assert not [r for r in writer._buffer if r['kind'] == 'snapshot']
    clock.advance(days=1)
    await sampler.sample()
    assert len([r for r in writer._buffer if r['kind'] == 'snapshot']) == 1


async def test_queue_coalesces_pending_and_records_actual_wait(monkeypatch, collected):
    monkeypatch.setattr(queue_module, 'assert_space_not_reserved', AsyncMock())
    entered, release = asyncio.Event(), asyncio.Event()
    class Runner:
        async def consolidate(self, space_id, **kw):
            entered.set()
            await release.wait()
            return {'status': 'ok', 'notes_total': 0}
    monkeypatch.setattr(queue_module, 'get_consolidator', Runner)
    q = queue_module.ConsolidationQueueService()
    first = await q.enqueue('alpha', '', 'agent')
    await entered.wait()
    second = await q.enqueue('alpha', 'narrow', 'agent')
    duplicate = await q.enqueue('alpha', 'narrow', 'agent')
    assert second['job_id'] == duplicate['job_id']
    release.set()
    await q.close()
    rows = [r for r in await drain(collected) if r['kind'] == 'operation']
    assert {r['op'] for r in rows} == {first['job_id'], second['job_id']}
    terminals = [r for r in rows if r['state'] in rec.TERMINAL_STATES]
    assert len(terminals) == 2
    assert all(rec.parse_time(r['started_at']) >= rec.parse_time(r['queued_at']) for r in terminals)


@pytest.mark.parametrize('fault,expected', [('cancel', 'cancelled'), ('crash', 'failed'), ('maintenance', 'succeeded')])
async def test_queue_exceptions_preserve_consolidation_outcome(monkeypatch, collected, fault, expected):
    monkeypatch.setattr(queue_module, 'assert_space_not_reserved', AsyncMock())
    class Runner:
        async def consolidate(self, space_id, **kw):
            if fault == 'cancel':
                raise asyncio.CancelledError()
            if fault == 'crash':
                raise RuntimeError('private exception')
            return {'status': 'ok', 'notes_total': 1, 'notes_processed': 1}
    monkeypatch.setattr(queue_module, 'get_consolidator', Runner)
    monkeypatch.setattr('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(side_effect=RuntimeError('private maintenance')))
    q = queue_module.ConsolidationQueueService()
    await q.enqueue('alpha', '', 'agent')
    await q.close()
    rows = [r for r in await drain(collected) if r['kind'] == 'operation']
    assert max(rows, key=rec.revision_key)['state'] == expected
    assert 'private ' not in json.dumps(rows)


async def test_real_corrective_completions_are_attempts_not_operations(monkeypatch, collected):
    from tests.test_consolidation_invalid_response_recovery import _setup
    from tests.test_consolidation_recoverable_stops import _completion
    from tests.test_note_disposition import SPACE, _plan, _edit
    storage, notes, service = _setup(monkeypatch)
    make_space(collected[0], SPACE)
    service._complete_chat = AsyncMock(side_effect=[
        _completion(_plan([_edit([1, 2])]), finish='length'),
        _completion(_plan([_edit([1, 2])]))])
    monkeypatch.setattr(queue_module, 'get_consolidator', lambda: service)
    monkeypatch.setattr(queue_module, 'assert_space_not_reserved', AsyncMock())
    monkeypatch.setattr('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(return_value={'status': 'disabled'}))
    q = queue_module.ConsolidationQueueService()
    await q.enqueue(SPACE, '', 'agent')
    await q.close()
    rows, children = split_automatic_compaction(await drain(collected))
    assert [r['state'] for r in children] == ['skipped']
    final = max(rows, key=rec.revision_key)
    assert final['state'] == 'succeeded' and final['attempts'] == service._complete_chat.await_count == 2
    assert final['llm_prompt_tokens'] == 18 and final['llm_completion_tokens'] == 2
    assert final['notes_processed'] == 2 and final['batches_completed'] == 1
    assert len({r['op'] for r in rows}) == 1
    assert all(k not in storage.objects for k in notes)


async def test_gc_has_own_operation_and_not_an_admission(monkeypatch, collected):
    from tests.test_gc_exact_deleted_keys import _run, _ExactKeysConsolidator
    result, keys, selected = await _run(monkeypatch, 'alpha', _ExactKeysConsolidator(), 'a', 'b')
    assert result['consolidated'] == 2
    rows = await drain(collected)
    assert not [r for r in rows if r['kind'] == 'admission']
    final = max(rows, key=rec.revision_key)
    assert final['origin'] == 'gc' and final['state'] == 'succeeded'
    assert final['notes_processed'] == 3  # two original notes and the GC notice


async def test_snapshot_failed_and_missing_sizes_remain_null(monkeypatch, collected):
    from live_mem.core.analytics.snapshots import SpaceSampler
    storage, _, writer, _ = collected
    monkeypatch.setattr(storage, 'list_prefixes', AsyncMock(return_value=['alpha/']), raising=False)
    async def listing(prefix, **kwargs):
        if '/live/' in prefix:
            raise RuntimeError('partial listing')
        if '/bank/' in prefix:
            return [{'Key': 'alpha/bank/a.md', 'Size': None}]
        return []
    monkeypatch.setattr(storage, 'list_objects', listing)
    await SpaceSampler(writer).sample()
    row = next(r for r in await drain(collected) if r['kind'] == 'snapshot')
    assert row['short_pending'] is None and row['short_bytes'] is None
    assert row['mid_files'] is None and row['mid_bytes'] is None
    assert row['short_available'] is False and row['mid_available'] is False
    assert row['archive_pending'] == 0 and row['archive_available'] is True


async def test_snapshot_does_not_cross_lifecycle_epoch(monkeypatch, collected):
    from live_mem.core.analytics.snapshots import SpaceSampler
    storage, _, writer, registry = collected
    monkeypatch.setattr(storage, 'list_prefixes', AsyncMock(return_value=['alpha/']), raising=False)
    sampler = SpaceSampler(writer)
    async def gauges(space):
        registry.close_in_memory(space)
        return {'short_pending': 10}
    monkeypatch.setattr(sampler, 'gauges', gauges)
    await sampler.sample()
    assert not [r for r in await drain(collected) if r['kind'] == 'snapshot']


async def test_snapshot_page_bound_uses_real_storage_paginator():
    from tests.test_storage_bounded_inventory import _storage_with_pages
    from live_mem.core.storage import StorageInventoryLimitError
    storage, calls = _storage_with_pages([{'Contents': [{'Key': 'alpha/live/n.md', 'Size': 1}],
        'IsTruncated': True, 'NextContinuationToken': 'next'}])
    with pytest.raises(StorageInventoryLimitError):
        await storage.list_objects('alpha/live/', max_pages=1)
    assert len(calls) == 1


@pytest.mark.parametrize('fault', [None, 'page', 'record', 'cancel'])
async def test_archive_snapshot_reconciles_blocked_retrying_and_corruption(monkeypatch, collected, fault):
    # #3901: each read is healthy, but two pages and GETs outlive one deadline.
    from live_mem.core.analytics import snapshots
    monkeypatch.setattr(snapshots, 'PAGE_ROWS', 1)
    monkeypatch.setattr(snapshots, 'SPACE_TIMEOUT_SECONDS', 0.1)
    from live_mem.core.analytics.snapshots import SpaceSampler
    from live_mem.core.mid_archive import capture_id, pending_prefix
    storage, _, writer, _ = collected
    monkeypatch.setattr(storage, 'list_prefixes', AsyncMock(return_value=['alpha/']), raising=False)
    storage.objects.update({'alpha/live/20261012T090000_agent_decision_abcd.md': 'é',
                            'alpha/bank/a.md': 'abc'})
    original = storage.list_objects
    async def listing(prefix, **kwargs):
        if fault == 'page' and '/_mid_archive_pending/' in prefix and kwargs.get('start_after'):
            await asyncio.Future()
        rows = [r for r in await original(prefix) if r['Key'] > kwargs.get('start_after', '')]
        return rows[:kwargs.get('max_keys', len(rows))]
    monkeypatch.setattr(storage, 'list_objects', listing)
    original_get = storage.get_json
    reads = []
    async def delayed_get(key):
        if '/_mid_archive_pending/' in key:
            if reads and fault in ('record', 'cancel'):
                if fault == 'cancel':
                    raise asyncio.CancelledError()
                await asyncio.Future()
            await asyncio.sleep(0.06)
            reads.append(key)
        return await original_get(key)
    monkeypatch.setattr(storage, 'get_json', delayed_get)
    paths = []
    for n, failures in enumerate((0, 1)):
        preimage = f'alpha/2026-10-12T09-00-0{n}-' + 'a'*32
        key = pending_prefix('alpha') + capture_id('alpha', preimage) + '.json'
        paths.append(key)
        storage.objects[key] = json.dumps(dict(version=1, space_id='alpha', preimage_id=preimage,
            binding_sha256=None, space_created_at='2026-10-01T00:00:00+00:00',
            created_at=f'2026-10-12T09:00:0{n}+00:00', next_attempt_at=0, failures=failures,
            error='projection_unavailable' if failures else None, jobs={}, completed=[],
            documents=[dict(bank_path='a.md', sha256='a'*64, size_bytes=3)]))
    sampler = SpaceSampler(writer)
    if fault == 'cancel':
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(sampler.sample(), 1)
        assert not [r for r in writer._buffer if r['kind'] == 'snapshot']
        return
    await asyncio.wait_for(sampler.sample(), 1)
    row = next(r for r in await drain(collected) if r['kind'] == 'snapshot')
    assert row['short_pending'] == 1 and row['short_bytes'] == 2
    assert row['mid_files'] == 1 and row['mid_bytes'] == 3
    if fault:
        assert reads == [paths[0]]  # the completed first record must never become a partial count
        assert row['archive_available'] is False
        assert all(row[k] is None for k in ('archive_pending', 'archive_blocked',
                                            'archive_retrying', 'archive_oldest_at'))
        return
    assert reads == paths
    assert row['archive_available'] is True and row['archive_pending'] == 2
    assert row['archive_blocked'] == row['archive_retrying'] == 1
    assert row['archive_oldest_at'].startswith('2026-10-12T09:00:00')
    storage.objects[paths[0]] = 'broken'
    await sampler.sample()
    row = next(r for r in await drain(collected) if r['kind'] == 'snapshot' and not r['archive_available'])
    assert row['archive_pending'] is None and row['archive_blocked'] is None


async def test_sampler_shutdown_drains_owned_task(collected):
    _, _, writer, _ = collected
    entered, stopped = asyncio.Event(), asyncio.Event()
    async def pending():
        entered.set()
        try:
            await asyncio.Future()
        finally:
            stopped.set()
    writer._sampling = asyncio.create_task(pending())
    await entered.wait()
    await writer.stop()
    assert stopped.is_set() and writer._sampling.done()


@pytest.mark.parametrize('fail_put', [False, True])
async def test_analytics_failure_never_changes_admission_result(monkeypatch, collected, fail_put):
    storage = LiveFakeStorage()
    storage.objects['alpha/_meta.json'] = '{}'
    monkeypatch.setattr('live_mem.core.live.get_storage', lambda: storage)
    monkeypatch.setattr('live_mem.core.live.assert_space_not_reserved', AsyncMock())
    monkeypatch.setattr('live_mem.core.reservation_guard.assert_direct_local_allowed', AsyncMock())
    from live_mem.core.hivemind.lifecycle import WriteRoute
    monkeypatch.setattr('live_mem.core.hivemind.lifecycle.resolve_write_route', AsyncMock(return_value=WriteRoute.DIRECT_LOCAL))
    if fail_put:
        monkeypatch.setattr(storage, 'put', AsyncMock(side_effect=RuntimeError('put refused')))
    else:
        monkeypatch.setattr(rec, 'admission', lambda **kw: (_ for _ in ()).throw(ValueError('invalid record')))
    token = current_token_info.set({'client_name': 'agent', 'permissions': ['write']})
    try:
        if fail_put:
            with pytest.raises(RuntimeError, match='put refused'):
                await LiveService().write_note('alpha', 'observation', 'note')
        else:
            result = await LiveService().write_note('alpha', 'observation', 'note')
            assert result['status'] == 'created' and storage.objects['alpha/live/' + result['filename']].endswith('note')
    finally:
        current_token_info.reset(token)
    assert not [r for r in collected[2]._buffer if r['kind'] == 'admission']


async def test_writer_hourly_sampling_never_overlaps(monkeypatch, collected):
    from live_mem.core.analytics import writer as writer_module
    _, clock, writer, _ = collected
    monkeypatch.setattr(writer_module, 'POLL_SECONDS', 0.01)
    entered, release, second = asyncio.Event(), asyncio.Event(), asyncio.Event()
    calls = 0
    async def sample():
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            await release.wait()
        else:
            second.set()
    monkeypatch.setattr(writer._space_sampler, 'sample', sample)
    task = asyncio.create_task(writer.run())
    try:
        await asyncio.wait_for(entered.wait(), 1)
        clock.advance(hours=1)
        await asyncio.sleep(0.04)
        assert calls == 1
        release.set()
        await asyncio.wait_for(second.wait(), 1)
        assert calls == 2
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await writer.stop()


@pytest.mark.parametrize('entry', ['queue', 'gc'])
async def test_operation_revisions_never_join_restored_generation(monkeypatch, collected, entry):
    from live_mem.core.analytics.activity import observe_gc_consolidation
    storage, _, writer, registry = collected
    old = await registry.for_write('alpha')
    entered, release = asyncio.Event(), asyncio.Event()
    class Runner:
        async def consolidate(self, space_id, **kw):
            entered.set()
            await release.wait()
            await kw['progress_callback']({'notes_total': 5, 'notes_done': 2})
            return {'status': 'partial', 'notes_total': 5, 'notes_processed': 2}
    monkeypatch.setattr(queue_module, 'assert_space_not_reserved', AsyncMock())
    monkeypatch.setattr(queue_module, 'get_consolidator', Runner)
    if entry == 'queue':
        q = queue_module.ConsolidationQueueService()
        await q.enqueue('alpha', '', 'old caller')
        task = asyncio.create_task(q.close())
    else:
        task = asyncio.create_task(observe_gc_consolidation(Runner(), 'alpha'))
    await entered.wait()
    registry.close_in_memory('alpha')
    created = '2026-10-12T10:00:01+00:00'
    make_space(storage, 'alpha', created)
    new = await registry.start_new('alpha', created)
    assert old != new
    release.set()
    await task
    rows = [r for r in await drain(collected) if r['kind'] == 'operation']
    assert rows and {r['gen'] for r in rows} == {old}
    assert not [r for r in rows if r['gen'] == new]


@pytest.mark.parametrize('entry', ['queue', 'gc'])
async def test_progress_volume_has_only_three_operation_revisions(monkeypatch, collected, entry):
    from live_mem.core.analytics.activity import observe_gc_consolidation
    class Runner:
        async def consolidate(self, space_id, **kw):
            for batch in range(67):
                await kw['progress_callback']({'phase': 'batch_running', 'notes_done': batch})
                await kw['progress_callback']({'phase': 'batch_done', 'notes_done': batch+1})
            return {'status': 'ok', 'notes_total': 67, 'notes_processed': 67}
    monkeypatch.setattr(queue_module, 'assert_space_not_reserved', AsyncMock())
    monkeypatch.setattr(queue_module, 'get_consolidator', Runner)
    monkeypatch.setattr('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(return_value={'status': 'disabled'}))
    if entry == 'queue':
        q = queue_module.ConsolidationQueueService()
        await q.enqueue('alpha', '', 'agent')
        await q.close()
    else:
        await observe_gc_consolidation(Runner(), 'alpha')
    rows, children = split_automatic_compaction(await drain(collected))
    assert [r['state'] for r in children] == (['skipped'] if entry == 'queue' else [])
    assert [r['state'] for r in rows] == ['queued', 'running', 'succeeded']
    assert rows[-1]['notes_processed'] == 67


@pytest.mark.parametrize('missing_usage', [False, True])
async def test_real_dedup_attempt_and_incomplete_usage_are_reconciled(monkeypatch, collected, missing_usage):
    from dataclasses import replace
    from hivemind_inference.records import ChatResult
    from tests.test_consolidation_invalid_response_recovery import _setup
    from tests.test_consolidation_recoverable_stops import _completion
    from tests.test_note_disposition import SPACE, _plan
    storage, notes, service = _setup(monkeypatch)
    make_space(collected[0], SPACE)
    plan = _plan([dict(filename='dup.md', action='create', reason='Facts from both notes', notes=[1, 2],
        content='# Dup\n\n## Same\n\none.\n\n## Same\n\ntwo.\n')])
    first = _completion(plan)
    if missing_usage:
        first = replace(first, input_tokens=None, output_tokens=None, total_tokens=None)
    second = ChatResult(text='one.\n\ntwo.\n', configured_model='test-model', model_evidence='configured_only',
        finish_reason='stop', input_tokens=5, output_tokens=2, total_tokens=7)
    service._complete_chat = AsyncMock(side_effect=[first, second])
    monkeypatch.setattr(queue_module, 'get_consolidator', lambda: service)
    monkeypatch.setattr(queue_module, 'assert_space_not_reserved', AsyncMock())
    monkeypatch.setattr('live_mem.core.mid_automation.compact_after_consolidation', AsyncMock(return_value={'status': 'disabled'}))
    q = queue_module.ConsolidationQueueService()
    await q.enqueue(SPACE, '', 'agent')
    await q.close()
    rows = [r for r in await drain(collected) if r['kind'] == 'operation']
    final = max(rows, key=rec.revision_key)
    assert final['state'] == 'succeeded'
    assert service._complete_chat.await_count == 2
    assert storage.objects[f'{SPACE}/bank/dup.md'].count('## Same') == 1
    assert all(k not in storage.objects for k in notes)
    assert final['attempts'] == 2
    assert final['llm_prompt_tokens'] == (None if missing_usage else 14)
    assert final['llm_completion_tokens'] == (None if missing_usage else 3)


async def test_secondary_maintenance_llm_is_not_a_consolidation_attempt(monkeypatch, collected):
    from hivemind_inference.records import ChatResult
    from tests.test_consolidation_invalid_response_recovery import _setup
    from tests.test_consolidation_recoverable_stops import _completion
    from tests.test_note_disposition import SPACE, _plan, _edit
    _, _, service = _setup(monkeypatch)
    make_space(collected[0], SPACE)
    service._complete_chat = AsyncMock(side_effect=[
        _completion(_plan([_edit([1, 2])]), finish='length'),
        _completion(_plan([_edit([1, 2])])),
        ChatResult(text='merged maintenance', configured_model='test-model', model_evidence='configured_only',
            finish_reason='stop', input_tokens=99, output_tokens=99, total_tokens=198)])
    async def maintenance(space, *, native_identity=None):
        assert native_identity is None
        assert await service._merge_sections_via_llm('## Maintenance', ['one', 'two']) == 'merged maintenance'
        return {'status': 'ok'}
    monkeypatch.setattr(queue_module, 'get_consolidator', lambda: service)
    monkeypatch.setattr(queue_module, 'assert_space_not_reserved', AsyncMock())
    monkeypatch.setattr('live_mem.core.mid_automation.compact_after_consolidation', maintenance)
    q = queue_module.ConsolidationQueueService()
    await q.enqueue(SPACE, '', 'agent')
    await q.close()
    rows = [r for r in await drain(collected) if r['kind'] == 'operation']
    final = max(rows, key=rec.revision_key)
    assert service._complete_chat.await_count == 3
    assert final['attempts'] == 2 and final['llm_prompt_tokens'] == 18 and final['llm_completion_tokens'] == 2


async def test_a_space_with_three_thousand_pending_notes_shows_its_gauges(monkeypatch, collected):
    # #3752: the cold-catalog listing is paged (1,000 rows a page) instead of refused above 1,000.
    from live_mem.core.analytics.snapshots import SpaceSampler
    storage, clock, writer, registry = collected
    monkeypatch.setattr(storage, 'list_prefixes', AsyncMock(return_value=['alpha/']), raising=False)
    original = storage.list_objects
    pages = []
    async def listing(prefix, max_keys=0, start_after='', **kwargs):
        rows = [r for r in await original(prefix) if r['Key'] > start_after]
        pages.append(prefix)
        return rows[:max_keys] if max_keys else rows
    monkeypatch.setattr(storage, 'list_objects', listing)
    for n in range(3000):
        storage.objects[f'alpha/live/20261012T09{n // 60:02d}{n % 60:02d}_agent_decision_{n:04d}.md'] = 'x'
    await SpaceSampler(writer).sample()
    row = next(r for r in await drain(collected) if r['kind'] == 'snapshot')
    assert row['short_pending'] == 3000 and row['short_bytes'] == 3000
    assert [p for p in pages if p == 'alpha/live/'] == ['alpha/live/'] * 4  # 3 full pages, then the empty one


@pytest.mark.parametrize('overlap', ['repeated_key', 'unordered', 'not_advancing'])
async def test_malformed_paging_keeps_gauges_unavailable(monkeypatch, collected, overlap):
    # #3752 round 1: overlapping, unordered or non-advancing pages are never counted.
    from live_mem.core.analytics.snapshots import SpaceSampler
    storage, clock, writer, registry = collected
    monkeypatch.setattr(storage, 'list_prefixes', AsyncMock(return_value=['alpha/']), raising=False)
    page = [{'Key': f'alpha/live/20261012T090000_agent_decision_{n:04d}.md', 'Size': 1, 'LastModified': ''} for n in range(1000)]
    calls = []
    async def listing(prefix, max_keys=0, start_after='', **kwargs):
        if prefix != 'alpha/live/':
            return []
        calls.append(start_after)
        if overlap == 'unordered':
            return list(reversed(page))
        if not start_after:
            return page
        return page[-2:] if overlap == 'repeated_key' else page[:5]
    monkeypatch.setattr(storage, 'list_objects', listing)
    await SpaceSampler(writer).sample()
    row = next(r for r in await drain(collected) if r['kind'] == 'snapshot')
    assert row['short_available'] is False and row['short_pending'] is None


@pytest.mark.parametrize('stalled', ['catalog', 'observation', 'tombstones'])
async def test_snapshot_core_reads_keep_their_deadlines(monkeypatch, collected, stalled):
    # #3901 search: cold catalogue tests cover lifecycle validity, not stuck reads.
    from types import SimpleNamespace
    from live_mem.core.analytics import snapshots
    from live_mem.core import core_catalog, memory_inventory
    storage, _, writer, _ = collected
    monkeypatch.setattr(snapshots, 'SPACE_TIMEOUT_SECONDS', 0.02)
    unknown = dict(short_available=False, mid_available=False)
    async def core_gauges(space):
        if stalled == 'catalog':
            await asyncio.Future()
        return unknown
    async def sample_current(space, collect):
        if stalled == 'observation':
            await asyncio.Future()
        return await collect()
    async def tombstones(storage, space):
        await asyncio.Future()
    monkeypatch.setattr(core_catalog, 'get_core_catalog', lambda: SimpleNamespace(
        core_gauges=core_gauges, sample_current=sample_current))
    monkeypatch.setattr(memory_inventory, 'sample_tombstones', tombstones)
    result = await asyncio.wait_for(snapshots.SpaceSampler(writer).gauges('alpha'), 0.5)
    assert result['short_available'] is False and result['mid_available'] is False
    assert result['short_pending'] is None and result['mid_files'] is None
    assert result['archive_available'] is True and result['archive_pending'] == 0
