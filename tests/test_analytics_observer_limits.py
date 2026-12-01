"""R1 finding-class proofs for real observer boundaries, no network or secrets."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from live_mem.core import analytics
from live_mem.core.analytics import long_activity as module
from live_mem.core.graph_bridge import GraphBridgeService
from live_mem.core.graph_secret_refs import ReferenceClient
from live_mem.core.models import GraphMemoryConfig
from tests.test_analytics_compaction_long import writer, operations, submit, pages, capture
from tests.analytics_history_support import make_space


def observed_client(job=None,total=0):
    return SimpleNamespace(_base_url='http://graph',call_tools_batch=AsyncMock(return_value=
        pages(job,total=total)+[dict(status='ok',documents=[]) for _ in range(5)]))


async def test_reference_client_terminal_and_gauge_resolution(writer,monkeypatch):
    worker=writer.long_activity
    worker.restored=True
    worker.last_snapshot=writer._now()
    submit(writer)
    raw=observed_client(dict(job_id='ingest_1',status='succeeded',created_entities=2,created_relations=1),1)
    cfg=GraphMemoryConfig(url='http://graph',memory_id='memory-1',secret_ref='private:test')
    cfg._reference_token='test-reference-bearer'
    bridge=GraphBridgeService(client_factory=lambda *a,**kw:raw)
    monkeypatch.setattr(bridge,'_load_gm_config',AsyncMock(return_value=(cfg,None)))
    monkeypatch.setattr(bridge,'_guard_url',lambda url:None)
    worker.bridge=bridge
    await worker.cycle()
    assert operations(writer,'long_document')[-1]['state']=='succeeded'
    assert raw.call_tools_batch.await_count==1
    assert 'test-reference-bearer' not in json.dumps(list(writer._buffer))


def test_mixed_batch_per_item_refusals_count_as_failed(writer):
    cfg=SimpleNamespace(url='http://graph',memory_id='memory-1')
    writer.long_activity.submitted('alpha',cfg,
        [dict(source_path='one',content_base64='YWJj'),dict(source_path='two',content_base64='YWJj')],
        dict(status='ok',items=[dict(job_id='ing_1',source_path='one',status='queued'),
                              dict(source_path='two',status='queue_full')]),queued_at=writer.started_at)
    rows=operations(writer,'long_document')
    assert len(rows)==2
    assert rows[-1]['state']=='failed' and rows[-1]['error']=='submission_refused'
    assert rows[-1]['documents_submitted']==1 and rows[-1]['bytes_submitted']==3
    assert writer._drops=={}


async def test_archive_resolution_is_once_per_space_and_has_no_hidden_session(writer,monkeypatch):
    worker=writer.long_activity
    worker.restored=True
    worker.last_snapshot=writer._now()
    cfg=GraphMemoryConfig(url='http://graph',memory_id='parent')
    marker=dict(memory_id='archive-memory',remote_created_at='2026-10-01T00:00:00+00:00',initial_preimage_id='alpha/one')
    client=SimpleNamespace(_base_url='http://graph',call_tool=AsyncMock(return_value=dict(status='ok',memories=[
        dict(memory_id='archive-memory',created_at=marker['remote_created_at'],ontology='general')])),
        call_tools_batch=AsyncMock(return_value=[dict(status='ok',memories=[dict(memory_id='archive-memory',
        created_at=marker['remote_created_at'],ontology='general')])]+pages(dict(job_id='ing_1',status='running'),1)))
    bridge=GraphBridgeService(client_factory=lambda *a,**kw:client)
    context=AsyncMock(return_value=(cfg,{},marker,None))
    monkeypatch.setattr(bridge,'_archive_context',context)
    worker.bridge=bridge
    record=capture();record['jobs']={'path':'ing_1'}
    worker.archive('alpha',record)
    record={**record,'preimage_id':'alpha/other'}
    worker.archive('alpha',record)
    await worker.cycle()
    assert context.await_count==1
    client.call_tool.assert_not_awaited()
    assert client.call_tools_batch.await_count==1


async def test_jobless_archive_does_not_resolve_graph(writer):
    worker=writer.long_activity;worker.restored=True;worker.last_snapshot=writer._now()
    worker.archive('alpha',capture())
    worker.bridge=SimpleNamespace(_resolve_archive_read_client_and_memory=AsyncMock(return_value=(None,None,{})),
        analytics_target=AsyncMock(return_value=None))
    await worker.cycle()
    worker.bridge._resolve_archive_read_client_and_memory.assert_not_awaited()
    worker.bridge.analytics_target.assert_not_awaited()


async def test_whole_observation_cycle_has_a_deadline(writer,monkeypatch):
    worker=writer.long_activity;worker.restored=True;worker.last_snapshot=writer._now()
    submit(writer)
    monkeypatch.setattr(module,'CYCLE_SECONDS',0.01,raising=False)
    async def slow(*args):
        await asyncio.sleep(3600)
    monkeypatch.setattr(worker,'_resolve',slow)
    await asyncio.wait_for(worker.cycle(),0.5)
    assert operations(writer,'long_document')[-1]['state']=='queued'


async def test_graph_prefixes_do_not_consume_real_space_cap(writer,monkeypatch):
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',2)
    make_space(writer._storage,'beta')
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['hm-a/','hm-b/','mid_x/','alpha/','beta/']),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    await worker.cycle()
    snapshots=[r for r in writer._buffer if r['kind']=='snapshot' and 'space' in r and 'archive_pending' in r]
    assert {r['space'] for r in snapshots}=={'alpha','beta'}


def pending(storage,i):
    name=f'2026-10-12T10-00-00-{i:032x}'
    record=dict(version=2,space_id='alpha',preimage_id='alpha/'+name,
        created_at='2026-10-12T10:00:00+00:00',space_created_at='2026-10-01T00:00:00+00:00',
        binding_sha256=None,documents=[dict(bank_path='a.md',sha256='a'*64,size_bytes=3)],
        jobs={},completed=[],next_attempt_at=0,failures=0,error=None)
    key='alpha/_mid_archive_pending/'+name+'.json'
    storage.objects[key]=json.dumps(record)
    return record


async def test_overflow_inventory_is_null_and_never_ends_tracked_capture(writer,monkeypatch):
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_PENDING',2,raising=False)
    for i in range(3):pending(writer._storage,i)
    worker.archive('alpha',pending(writer._storage,9))
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['alpha/']),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    await worker.cycle()
    gauges=[r for r in writer._buffer if r['kind']=='snapshot' and 'archive_pending' in r][-1]
    assert gauges['archive_pending'] is None
    assert gauges.get('archive_inventory_available') is False
    assert all(r['state']=='queued' for r in worker.rows.values())


async def test_missing_pending_inventory_cannot_preempt_projector_ack(writer,monkeypatch):
    worker=writer.long_activity;worker.restored=True
    record=capture();worker.archive('alpha',record)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['alpha/']),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    await worker.cycle() # models LIST after DELETE effect but before its response
    assert list(worker.rows.values())[0]['state']=='queued'
    worker.archive('alpha',record,state='succeeded')
    assert operations(writer,'long_archive')[-1]['state']=='succeeded'


async def test_large_history_missing_job_gets_scoped_status_lookup(writer,monkeypatch):
    worker=writer.long_activity;worker.restored=True;worker.last_snapshot=writer._now()
    submit(writer)
    client=observed_client(total=501)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=(operations(writer,'long_document')[0]['destination'],client,'memory-1')))
    await worker.cycle()
    writer._clock.advance(seconds=61)
    client.call_tools_batch.return_value=pages(total=501)+[dict(status='ok',documents=[]) for _ in range(5)]+[dict(status='not_found')]
    await worker.cycle()
    assert operations(writer,'long_document')[-1]['state']=='unknown'
    assert ('ingest_job_status',dict(job_id='ingest_1',expected_memory_id='memory-1')) in client.call_tools_batch.call_args.args[0]


async def test_source_outage_is_family_specific_not_buffer_loss(writer,monkeypatch):
    worker=writer.long_activity;worker.restored=True;worker.last_snapshot=writer._now()
    submit(writer)
    client=observed_client();client.call_tools_batch.side_effect=ConnectionError('private provider')
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=(operations(writer,'long_document')[0]['destination'],client,'memory-1')))
    await worker.cycle()
    assert writer._drops=={}
    rows=[r for r in writer._buffer if r['kind']=='snapshot' and 'space' in r]
    assert rows[-1]['long_document_source_available'] is False
    assert 'short_source_available' not in rows[-1]


async def test_observer_exception_cannot_skip_generation_close(writer,monkeypatch):
    async def consume():
        for task in list(analytics._background):await task
    def broken(*args):raise RuntimeError('observer defect')
    before=writer.registry.lifecycle_epoch('alpha')
    monkeypatch.setattr(writer.long_activity,'close_space',broken)
    analytics.close_generation('alpha')
    assert writer.registry.lifecycle_epoch('alpha')==before+1
    await consume()


async def test_archive_batch_verifies_remote_incarnation_before_counts(writer,monkeypatch):
    worker=writer.long_activity;worker.restored=True;worker.last_snapshot=writer._now()
    record=capture();record['jobs']={'path':'ing_1'};worker.archive('alpha',record)
    client=SimpleNamespace(call_tools_batch=AsyncMock(return_value=[dict(status='ok',memories=[
        dict(memory_id='archive-memory',created_at='new-incarnation',ontology='general')])]+
        pages(dict(job_id='ing_1',status='succeeded',created_entities=7,created_relations=8),1)))
    pin=dict(memory_id='archive-memory',remote_created_at='old-incarnation')
    from live_mem.core.analytics.activity import destination
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=(destination('http://graph','archive-memory'),client,'archive-memory',pin)))
    await worker.cycle()
    assert operations(writer,'long_archive')[-1]['created_entities'] is None
    assert operations(writer,'long_archive')[-1]['state']=='queued'
    assert writer._drops=={}
    assert [r for r in writer._buffer if r['kind']=='snapshot'][-1]['long_archive_source_available'] is False


async def test_valid_spaces_omitted_by_envelope_have_explicit_limited_source(writer,monkeypatch):
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',1)
    make_space(writer._storage,'beta')
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['hm-x/','alpha/','beta/']),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    await worker.cycle()
    beta=[r for r in writer._buffer if r.get('space')=='beta' and r['kind']=='snapshot']
    assert any(r.get('long_archive_source_limited') is True for r in beta)
    assert not any('archive_pending' in r for r in beta)
    assert any(r.get('archive_inventory_available') is False for r in beta)


async def test_late_positive_archive_receipt_corrects_observation_expiry(writer):
    worker=writer.long_activity;worker.restored=True;worker.last_snapshot=writer._now()
    record=capture();worker.archive('alpha',record)
    writer._clock.advance(days=63)
    worker.last_snapshot=writer._now()
    await worker.cycle()
    assert operations(writer,'long_archive')[-1]['state']=='unknown'
    worker.archive('alpha',record,state='succeeded')
    assert operations(writer,'long_archive')[-1]['state']=='succeeded'


async def test_broken_optional_binding_observer_cannot_refuse_ingestion(writer,monkeypatch):
    bridge=GraphBridgeService()
    cfg=GraphMemoryConfig(url='http://graph',memory_id='memory-1')
    monkeypatch.setattr(bridge,'_load_gm_config',AsyncMock(return_value=(cfg,None)))
    monkeypatch.setattr(bridge,'_guard_url',lambda url:None)
    client=SimpleNamespace(call_tool=AsyncMock(return_value=dict(status='ok',items=[dict(job_id='ing_1',status='queued')])))
    monkeypatch.setattr(bridge,'_make_bound_client',lambda *a,**kw:client)
    def broken(*args):raise RuntimeError('optional recorder defect')
    monkeypatch.setattr(writer.registry,'binding',broken)
    response=await bridge.ingest_async('alpha',documents=[dict(source_path='one',content_base64='YWJj')])
    assert response['status']=='ok'
    client.call_tool.assert_awaited_once()


async def test_family_samples_survive_durable_flush_at_identical_time(writer):
    from live_mem.core.analytics.store import load_segment_day
    worker=writer.long_activity;now=writer._now()
    worker._sample(('space','alpha'),now,dict(archive_pending=1,archive_inventory_available=True),space='alpha')
    worker._source('alpha','long_document',False)
    worker._source('alpha','long_archive',True)
    await writer._form()
    await writer._send(writer._now(),ignore_backoff=True)
    loaded=await load_segment_day(writer._storage,now.date())
    rows=[r for r in loaded.records.values() if r['kind']=='snapshot']
    assert len(rows)==3
    assert len({r['id'] for r in rows})==3
    assert any(r.get('long_document_source_available') is False for r in rows)
    assert any(r.get('archive_pending')==1 and r.get('archive_inventory_available') is True for r in rows)


def test_sample_namespace_keeps_legacy_ids_and_rejects_free_text():
    from live_mem.core.analytics import records as rec
    from tests.analytics_history_support import T0
    legacy=rec.finalize(rec.snapshot(as_of=T0,space='alpha',gauges={'mid_bytes':1}),writer='a'*32,gen='b'*32)
    assert legacy['id']==rec.record_id('snapshot','alpha','b'*32,rec.iso(T0))
    assert 'sample' not in legacy
    namespaced=rec.finalize(rec.snapshot(as_of=T0,space='alpha',sample='long_archive_backlog',gauges={'archive_pending':1}),writer='a'*32,gen='b'*32)
    assert namespaced['id']!=legacy['id']
    with pytest.raises(rec.RecordError):
        rec.snapshot(as_of=T0,space='alpha',sample='https://private.example/credential')
    namespaced.update(recorded_at=rec.iso(T0),sample='https://private.example/credential')
    with pytest.raises(rec.RecordError):
        rec.parse_stored_record(namespaced)


@pytest.mark.parametrize('failure', ['root', 'metadata', 'invalid_metadata', 'space_cap'])
async def test_idle_inventory_failure_replaces_previous_positive(writer, monkeypatch, failure):
    worker=writer.long_activity;worker.restored=True
    prefixes=AsyncMock(return_value=['alpha/'])
    monkeypatch.setattr(writer._storage,'list_prefixes',prefixes,raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    await worker.cycle()
    assert worker.samples[('space','alpha')][0].get('archive_inventory_available') is True
    assert not worker.rows  # no tracked job can be relied on to find this space
    for key in list(worker.samples):
        if key[0] in ('space','source') and key[1]=='alpha':
            worker.samples.pop(key)  # the dedup cache is not invalidation authority
    writer._clock.advance(hours=1)
    if failure=='root':
        # OP5: the bound applies to catalog spaces; Graph roots are not spaces.
        monkeypatch.setattr(module,'MAX_ROOT_PREFIXES',1)
        make_space(writer._storage,'hm-x')
        prefixes.return_value=['hm-x/','alpha/']
    elif failure=='metadata':
        writer._storage.fail_get.add('alpha/_meta.json')
    elif failure=='invalid_metadata':
        writer._storage.objects['alpha/_meta.json']='{}'
    else:
        monkeypatch.setattr(module,'MAX_SPACES',1)
        # The catalog pages in space-id order (as an S3 listing would).
        make_space(writer._storage,'0before')
        prefixes.return_value=['0before/','alpha/']
    await worker.cycle()
    assert worker.samples[('space','alpha')][0].get('archive_inventory_available') is False
    assert any(r.get('archive_inventory_available') is False for r in writer._buffer if r.get('space')=='alpha')
