"""STATS-3 source observations: real receipts, no inference/network required."""
import json

import pytest

from live_mem.core import analytics
from live_mem.core.analytics.activity import destination
from tests.analytics_history_support import Clock, FakeStorage, make_space, make_writer


@pytest.fixture
def writer(monkeypatch):
    storage, clock = FakeStorage(), Clock()
    make_space(storage)
    writer, registry = make_writer(storage, clock)
    monkeypatch.setattr(analytics, '_writer', writer)
    monkeypatch.setattr('live_mem.core.graph_bridge.get_storage', lambda: storage)
    return writer


def operations(writer, family):
    return [r for r in writer._buffer if r.get('family') == family]


def test_compaction_verified_subset_and_nulls(writer):
    from live_mem.core.analytics.activity import compaction
    result = dict(status='ok', files_total=3, files_over_limit=1,
                  total_size_before=100, total_size_after=80,
                  files=[dict(size=40, compacted_size=20, result_sha256='a' * 64),
                         dict(size=30), dict(size=30)])
    compaction('alpha', 'compact_1', result, origin='manual', started_at=writer.started_at)
    row, = operations(writer, 'compaction')
    assert row['state'] == 'succeeded'
    assert (row['files_compacted'], row['compacted_bytes_before'], row['compacted_bytes_after']) == (1, 40, 20)
    assert row['bank_bytes_before'] == 100
    compaction('alpha', 'compact_2', dict(status='partial', recovery_required=True), origin='manual')
    row = operations(writer, 'compaction')[-1]
    assert row['compacted_bytes_after'] is None
    assert row['reason'] == 'recovery_required'


@pytest.mark.parametrize('status,state,reason', [('disabled','skipped','policy_disabled'),
    ('not_applicable','skipped','route'), ('not_needed','no_action',None),
    ('cancelled','cancelled',None), ('error','failed',None)])
def test_auto_compaction_taxonomy_and_parent(writer, status, state, reason):
    from live_mem.core.analytics.activity import compaction
    compaction('alpha', 'consol_1:compact', dict(status=status), origin='automatic', parent='consol_1')
    row, = operations(writer, 'compaction')
    assert (row['state'],row['reason'],row['parent']) == (state,reason,'consol_1')


async def test_manual_real_observer_emits_and_exception_isolated(writer):
    from live_mem.core.consolidation_queue import ConsolidationQueueService
    queue = ConsolidationQueueService()
    async def apply():
        return dict(status='ok', files_over_limit=0, files_total=1, total_size_before=10, total_size_after=10)
    result = await queue.observe_manual_compaction('alpha', 'owner', apply)
    assert result['status'] == 'ok'
    row, = operations(writer, 'compaction')
    assert row['state'] == 'no_action'
    assert row['requested_by'] == 'owner'


async def test_manual_interruption_receipt(writer):
    from live_mem.core.consolidation_queue import ConsolidationQueueService
    async def apply():
        raise RuntimeError('SECRET provider content')
    with pytest.raises(RuntimeError):
        await ConsolidationQueueService().observe_manual_compaction('alpha','owner',apply)
    row, = operations(writer, 'compaction')
    assert row['state'] == 'partial'
    assert row['recovery_required'] is True
    assert 'SECRET' not in json.dumps(list(writer._buffer))


def config(memory='memory-1',url='http://graph/mcp'):
    from types import SimpleNamespace
    return SimpleNamespace(url=url,memory_id=memory,token='SECRET')


def submit(writer, space='alpha', *, job='ingest_1', state='queued', memory='memory-1', **requester):
    writer.long_activity.submitted(space,config(memory),
        [dict(source_path='PRIVATE/path',content_base64='aMOp')],
        dict(status='ok',items=[dict(status=state,job_id=job,source_path='PRIVATE/path')]),
        queued_at=writer.started_at, **requester)
    return operations(writer,'long_document')[-1]


def pages(job=None,total=0):
    return [dict(status='ok',total=total,jobs=[job] if job and i==0 else []) for i in range(5)]


def test_document_coalescing_destinations_and_measured_utf8(writer):
    first = submit(writer)
    submit(writer)
    assert len(operations(writer,'long_document')) == 1
    assert first['bytes_submitted'] == 3
    submit(writer,'beta')
    assert operations(writer,'long_document')[-1]['destination'] == first['destination']
    submit(writer,memory='memory-2')
    assert operations(writer,'long_document')[-1]['destination'] != first['destination']
    assert 'PRIVATE' not in json.dumps(list(writer._buffer))
    assert 'SECRET' not in json.dumps(list(writer._buffer))


def test_document_terminal_real_creation_counts_and_missing_is_null(writer):
    # #3098: the tool layer's requester is written on the row and kept by its revisions.
    assert submit(writer, requested_by='codex')['requested_by'] == 'codex'
    row, = writer.long_activity.rows.values()
    job = dict(job_id='ingest_1',status='succeeded',created_entities=3,created_relations=2,
               started_at=writer.started_at,finished_at=writer.started_at)
    writer.long_activity._jobs([row],pages(job,total=1),[])
    terminal = operations(writer,'long_document')[-1]
    assert terminal['state']=='succeeded'
    assert (terminal['created_entities'],terminal['created_relations'])==(3,2)
    assert terminal['rev']==1
    assert terminal['requested_by']=='codex'
    # An unrecordable requester leaves the field empty; it never drops the operation.
    assert submit(writer, job='ingest_2', requested_by='bad\x00label')['requested_by'] is None
    assert submit(writer, job='ingest_3')['requested_by'] is None


def test_document_history_loss_and_persisted_proof(writer):
    submit(writer)
    row, = writer.long_activity.rows.values()
    writer.long_activity._jobs([row],pages(total=1),[])
    assert operations(writer,'long_document')[-1]['state']=='queued' # incomplete listing, no conclusion
    writer.long_activity._jobs([row],pages(total=0),[])
    assert operations(writer,'long_document')[-1]['reason']=='graph_history_lost'
    submit(writer,job='ingest_2')
    row = list(writer.long_activity.rows.values())[-1]
    proof=dict(status='ok',documents=[dict(last_ingest_job_id='ingest_2',ingestion_status='succeeded',
                                         ingested_at=writer.started_at)])
    writer.long_activity._jobs([row],pages(total=0),[proof])
    terminal=operations(writer,'long_document')[-1]
    assert terminal['state']=='succeeded'
    assert terminal['created_entities'] is None


def capture():
    return dict(preimage_id='alpha/capture',created_at='2026-10-12T09:00:00+00:00',
                documents=[dict(size_bytes=12)],failures=0,error=None)


def test_archive_attempts_survive_ack_retry_counter_reset(writer):
    worker=writer.long_activity
    record=capture()
    worker.archive('alpha',record)
    record.update(failures=1,error='projection_unavailable')
    worker.archive('alpha',record,failed=True)
    record.update(failures=0,error=None)
    worker.archive('alpha',record) # acknowledgement or manual retry reset
    record.update(failures=1,error='inference_timeout')
    worker.archive('alpha',record,failed=True)
    record.update(failures=0,error=None)
    worker.archive('alpha',record,state='succeeded')
    row=operations(writer,'long_archive')[-1]
    assert row['requested_by'] is None  # #3098: automatic captures keep no requester.
    assert row['attempts']==3
    assert row['failed_passes']==2
    assert row['documents']==1 and row['bytes']==12
    worker.archive('alpha',record,state='succeeded')
    assert len(operations(writer,'long_archive'))==5


async def test_restart_restores_active_only_current_generation(writer):
    from live_mem.core.analytics.long_activity import LongActivity
    submit(writer, requested_by='codex')
    await writer.registry.for_write('alpha')
    await writer._form()
    await writer._send(writer._now(),ignore_backoff=True)
    resumed=LongActivity(writer)
    await resumed.restore()
    row,=resumed.rows.values()
    assert row['state']=='queued'
    assert row['measures']['bytes_submitted']==3
    assert row['requested_by']=='codex'  # #3098: a Core restart keeps the requester.
    revised=resumed._revise(row,state='succeeded')
    assert revised['requested_by']=='codex' and operations(writer,'long_document')[-1]['requested_by']=='codex'
    await writer.registry.start_new('alpha','2026-10-13T00:00:00+00:00')
    resumed=LongActivity(writer)
    await resumed.restore()
    assert resumed.rows=={}


async def test_observer_groups_shared_destination_and_minute_bound(writer):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    worker=writer.long_activity
    worker.restored=True
    worker.last_snapshot=writer._now()
    submit(writer)
    submit(writer,'beta')
    client=SimpleNamespace(_base_url='http://graph',call_tools_batch=AsyncMock(return_value=
        pages(dict(job_id='ingest_1',status='succeeded',created_entities=5),total=1)+
        [dict(status='ok',documents=[]) for _ in range(5)]))
    worker.bridge=SimpleNamespace(analytics_target=AsyncMock(return_value=(destination('http://graph','memory-1'),client,'memory-1',None)))
    await worker.cycle()
    assert client.call_tools_batch.await_count==1
    assert len(client.call_tools_batch.call_args.args[0])==10
    terminals=[r for r in operations(writer,'long_document') if r['state']=='succeeded']
    assert len(terminals)==2
    assert len({(r['destination'],r['op']) for r in terminals})==1
    await worker.cycle()
    assert client.call_tools_batch.await_count==1


async def test_observer_generation_changes_during_io_never_emit(writer):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    worker=writer.long_activity
    worker.restored=True
    worker.last_snapshot=writer._now()
    submit(writer)
    async def batch(calls):
        writer.registry.close_in_memory('alpha')
        return pages(dict(job_id='ingest_1',status='succeeded'),total=1)+[dict(status='ok',documents=[]) for _ in range(5)]
    client=SimpleNamespace(_base_url='http://graph',call_tools_batch=batch)
    worker.bridge=SimpleNamespace(analytics_target=AsyncMock(return_value=(destination('http://graph','memory-1'),client,'memory-1',None)))
    await worker.cycle()
    assert worker.bridge.analytics_target.await_count==1
    assert writer.registry.lifecycle_epoch('alpha')==1
    assert all(r['state']=='queued' for r in operations(writer,'long_document'))


async def test_broken_writer_never_changes_compaction_result(writer,monkeypatch):
    from live_mem.core.consolidation_queue import ConsolidationQueueService
    from unittest.mock import Mock
    monkeypatch.setattr(writer,'emit',Mock(side_effect=RuntimeError('SECRET')))
    async def apply():
        return dict(status='ok')
    assert (await ConsolidationQueueService().observe_manual_compaction('alpha','owner',apply))['status']=='ok'


async def test_archive_real_projector_failure_then_success(writer):
    from tests.test_mid_archive_projection import setup_case, SPACE
    storage, docs, key, long, now, projector = await setup_case()
    long.fail = True
    await projector.run_space(SPACE)
    assert operations(writer,'long_archive')[-1]['state']=='blocked'
    assert operations(writer,'long_archive')[-1]['attempts']==1
    long.fail = False
    now[0] += 4000
    await projector.run_space(SPACE)
    assert await storage.get(key) is None
    terminal=operations(writer,'long_archive')[-1]
    assert terminal['state']=='succeeded' and terminal['attempts']==2
    assert terminal['bytes']==sum(d['size_bytes'] for d in docs)
    assert operations(writer,'long_document')==[]


async def test_submission_real_bridge_records_receipt_not_paths(writer,monkeypatch):
    from live_mem.core.graph_bridge import GraphBridgeService
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    bridge=GraphBridgeService()
    monkeypatch.setattr(bridge,'_load_gm_config',AsyncMock(return_value=(config(),None)))
    monkeypatch.setattr(bridge,'_guard_url',lambda url:None)
    client=SimpleNamespace(call_tool=AsyncMock(return_value=dict(status='ok',items=[
        dict(job_id='ingest_1',status='queued',source_path='PRIVATE/path')])) )
    monkeypatch.setattr(bridge,'_make_bound_client',lambda *args,**kwargs:client)
    result=await bridge.ingest_async('alpha',documents=[dict(source_path='PRIVATE/path',content_base64='aMOp')],
                                     requested_by='codex')
    assert result['status']=='ok'
    assert operations(writer,'long_document')[0]['bytes_submitted']==3
    assert operations(writer,'long_document')[0]['requested_by']=='codex'  # #3098
    # The requester is recorded by Core only: Graph receives no requester argument.
    assert 'codex' not in json.dumps(client.call_tool.await_args.args, default=str)
    assert 'PRIVATE' not in json.dumps(list(writer._buffer))


async def test_submission_inflight_delete_preserves_original_binding(writer,monkeypatch):
    from live_mem.core.graph_bridge import GraphBridgeService
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    bridge=GraphBridgeService()
    monkeypatch.setattr(bridge,'_load_gm_config',AsyncMock(return_value=(config(),None)))
    monkeypatch.setattr(bridge,'_guard_url',lambda url:None)
    before=writer.registry.binding('alpha')
    async def call(*args):
        writer.registry.close_in_memory('alpha')
        return dict(status='ok',items=[dict(job_id='ingest_1',status='queued')])
    monkeypatch.setattr(bridge,'_make_bound_client',lambda *args,**kwargs:SimpleNamespace(call_tool=call))
    await bridge.ingest_async('alpha',documents=[])
    row,=operations(writer,'long_document')
    assert row['_bind']==before


def test_legacy_archive_bridge_submission_is_not_document_activity(writer):
    from live_mem.core.analytics.activity import archive_submission, submitted
    token=archive_submission.set(True)
    try:
        submitted('alpha',config(),[],dict(status='error'),queued_at=writer.started_at)
    finally:
        archive_submission.reset(token)
    assert operations(writer,'long_document')==[]


async def test_hourly_backlog_and_shared_destination_gauge_are_once(writer,monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    worker=writer.long_activity
    worker.restored=True
    make_space(writer._storage,'beta')
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['alpha/','beta/','_system/']),raising=False)
    client=SimpleNamespace(_base_url='http://graph',call_tools_batch=AsyncMock(return_value=[dict(
        status='ok',document_count=7,entity_count=9,relation_count=2)]))
    worker.bridge=SimpleNamespace(analytics_target=AsyncMock(side_effect=lambda space,archive=False:
        None if archive else (destination('http://graph','memory-1'),client,'memory-1',None)))
    await worker.cycle()
    snapshots=[r for r in writer._buffer if r['kind']=='snapshot']
    assert {r['space'] for r in snapshots if 'space' in r}=={'alpha','beta'}
    target=[r for r in snapshots if 'destination' in r]
    assert len(target)==1 and target[0]['entities']==9
    assert client.call_tools_batch.call_args.args[0]==[('memory_stats',{'memory_id':'memory-1'})]
    await worker.cycle()
    assert client.call_tools_batch.await_count==1


async def test_unchanged_daily_samples_and_missing_source_are_honest(writer,monkeypatch):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    worker=writer.long_activity
    worker.restored=True
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['alpha/']),raising=False)
    worker.bridge=SimpleNamespace(analytics_target=AsyncMock(return_value=None))
    await worker.cycle()
    assert [r for r in writer._buffer if r['kind']=='snapshot'][0]['archive_pending']==0
    assert [r for r in writer._buffer if r['kind']=='snapshot'][0].get('archive_inventory_available') is True
    writer._clock.advance(hours=1)
    await worker.cycle()
    assert len([r for r in writer._buffer if r['kind']=='snapshot' and 'archive_pending' in r])==1
    writer._storage.fail_all=True
    writer._clock.advance(hours=1)
    await worker.cycle() # explicit null on unavailable LIST, never observed zero
    snapshots=[r for r in writer._buffer if r['kind']=='snapshot']
    assert snapshots[-1]['archive_pending'] is None
    assert snapshots[-1].get('archive_inventory_available') is False


def test_archive_creation_observation_cannot_reopen_completed_capture(writer):
    worker=writer.long_activity
    record=capture()
    record['jobs']={'private/path':'ing_1'}
    worker.archive('alpha',record,started=True)
    old=list(worker.rows.values())[0]
    record['jobs']={}
    worker.archive('alpha',record,state='succeeded')
    worker._archive_creations([old],pages(dict(job_id='ing_1',status='succeeded',created_entities=2,created_relations=1),total=1))
    latest=operations(writer,'long_archive')[-1]
    assert latest['state']=='succeeded'
    assert latest['created_entities']==2 and latest['created_relations']==1
    assert latest['finished_at'] is not None


async def test_archive_restart_merges_new_failure_into_durable_attempt_baseline(writer):
    from live_mem.core.analytics.long_activity import LongActivity
    worker=writer.long_activity
    record=capture()
    record.update(failures=2,error='inference_timeout')
    worker.archive('alpha',record)
    await writer.registry.for_write('alpha')
    await writer._form()
    await writer._send(writer._now(),ignore_backoff=True)
    resumed=LongActivity(writer)
    record.update(failures=0,error=None)
    resumed.archive('alpha',record)
    record.update(failures=1,error='inference_timeout')
    resumed.archive('alpha',record,failed=True)
    record.update(failures=0,error=None)
    resumed.archive('alpha',record,state='succeeded')
    await resumed.restore()
    latest=operations(writer,'long_archive')[-1]
    assert latest['state']=='succeeded' and latest['attempts']==4
    assert latest['failed_passes']==3


def test_compaction_dry_run_and_conflict_are_not_operations(writer):
    from live_mem.core.analytics.activity import compaction
    compaction('alpha','compact_1',dict(status='ok',dry_run=True),origin='manual')
    compaction('alpha','compact_2',dict(status='conflict'),origin='manual')
    assert operations(writer,'compaction')==[]


def test_automatic_receipt_from_real_queue_keeps_consolidation_parent(writer):
    from live_mem.core.consolidation_queue import ConsolidationQueueService, ConsolidationJob
    queue=ConsolidationQueueService()
    job=ConsolidationJob('consol_1','alpha','','owner',result=dict(status='ok',auto_compaction=dict(status='disabled')))
    queue._jobs[job.job_id]=job
    queue._finish_active_locked('alpha',job.job_id)
    row,=operations(writer,'compaction')
    assert row['parent']=='consol_1' and row['origin']=='automatic'
    assert row['state']=='skipped' and row['reason']=='policy_disabled'


def test_tracking_cap_is_visible_and_does_not_raise(writer,monkeypatch):
    from live_mem.core.analytics import long_activity as module
    monkeypatch.setattr(module,'MAX_TRACKED',1)
    submit(writer)
    submit(writer,job='ingest_2')
    assert len(writer.long_activity.rows)==1
    assert sum(writer._drops.values())==1


async def test_observer_outage_never_turns_business_job_into_failure(writer):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    worker=writer.long_activity
    worker.restored=True
    worker.last_snapshot=writer._now()
    submit(writer)
    client=SimpleNamespace(_base_url='http://graph',call_tools_batch=AsyncMock(side_effect=RuntimeError('SECRET')))
    worker.bridge=SimpleNamespace(analytics_target=AsyncMock(return_value=(destination('http://graph','memory-1'),client,'memory-1',None)))
    await worker.cycle()
    assert operations(writer,'long_document')[-1]['state']=='queued'
    assert writer._drops=={}
    assert [r for r in writer._buffer if r['kind']=='snapshot'][-1]['long_document_source_available'] is False
    assert 'SECRET' not in json.dumps(list(writer._buffer))


async def test_observer_changed_destination_stops_old_job_without_query(writer):
    from unittest.mock import AsyncMock
    from types import SimpleNamespace
    worker=writer.long_activity
    worker.restored=True
    worker.last_snapshot=writer._now()
    submit(writer)
    client=SimpleNamespace(_base_url='http://graph',call_tools_batch=AsyncMock())
    worker.bridge=SimpleNamespace(analytics_target=AsyncMock(return_value=(destination('http://graph','another-memory'),client,'another-memory',None)))
    await worker.cycle()
    assert operations(writer,'long_document')[-1]['state']=='unknown'
    assert operations(writer,'long_document')[-1]['reason']=='destination_changed'
    client.call_tools_batch.assert_not_awaited()


async def test_delete_receipt_is_cancelled_before_generation_close(writer):
    record=capture()
    writer.long_activity.archive('alpha',record)
    analytics.close_generation('alpha')
    assert operations(writer,'long_archive')[-1]['state']=='cancelled'
    assert operations(writer,'long_archive')[-1]['reason']=='space_deleted'
    for task in list(analytics._background):
        await task


def test_archive_creations_accumulate_unique_jobs_across_projection_passes(writer):
    worker=writer.long_activity
    record=capture()
    record['jobs']={'one':'ing_1'}
    worker.archive('alpha',record)
    row=list(worker.rows.values())[0]
    worker._archive_creations([row],pages(dict(job_id='ing_1',status='succeeded',created_entities=2,created_relations=1),total=1))
    record['jobs']={'two':'ing_2'}
    worker.archive('alpha',record)
    worker.archive('alpha',record,state='succeeded')
    row=list(worker.rows.values())[0]
    worker._archive_creations([row],pages(dict(job_id='ing_2',status='succeeded',created_entities=3,created_relations=4),total=1))
    latest=operations(writer,'long_archive')[-1]
    assert latest['created_entities']==5 and latest['created_relations']==5
