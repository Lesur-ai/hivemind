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


async def test_rotation_visits_every_space_over_successive_cycles_without_limited_sources(writer,monkeypatch):
    # #3752: a pass handles at most MAX_SPACES spaces; the next cycle (not the next hour) continues.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',2)
    names=['alpha','beta','gamma','delta','epsilon']
    for name in names[1:]:
        make_space(writer._storage,name)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=[n+'/' for n in sorted(names)]),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    visited=[]
    for _ in range(3):  # ceil(5 / 2) cycles of one minute
        before=len(writer._buffer)
        await worker.cycle()
        visited.append({r['space'] for r in list(writer._buffer)[before:] if r['kind']=='snapshot' and 'archive_pending' in r})
        writer._clock.advance(seconds=61)
    assert all(len(v)<=2 for v in visited)
    assert set().union(*visited)==set(names)
    assert not any(r.get('long_archive_source_limited') is True for r in writer._buffer if r['kind']=='snapshot')
    before=len(writer._buffer)
    await worker.cycle()  # the rotation is complete: nothing new until the hourly pass is due
    assert len(writer._buffer)==before


async def test_interrupted_rotation_resumes_at_the_first_unvisited_space_next_cycle(writer,monkeypatch):
    # #3752 round 1: the cursor moves only past a finished space; an interrupted pass retries at once.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',2)
    for name in ('beta','gamma'):
        make_space(writer._storage,name)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['alpha/','beta/','gamma/']),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    original=writer._storage.list_objects
    stall={'on':True}
    async def stalled(prefix,**kw):
        if stall['on'] and prefix.startswith('alpha/_mid_archive_pending/'):
            await asyncio.sleep(60)
        return await original(prefix,**kw)
    monkeypatch.setattr(writer._storage,'list_objects',stalled)
    monkeypatch.setattr(module,'CYCLE_SECONDS',.05)
    await worker.cycle()  # alpha is interrupted: nothing finished, the pass stays open for a retry
    assert worker._rotation_after is None
    stall['on']=False
    monkeypatch.setattr(module,'CYCLE_SECONDS',60)
    seen=set()
    for _ in range(3):
        writer._clock.advance(seconds=61)
        before=len(writer._buffer)
        await worker.cycle()
        seen|={r['space'] for r in list(writer._buffer)[before:] if r['kind']=='snapshot' and 'archive_pending' in r}
    assert seen=={'alpha','beta','gamma'}


@pytest.mark.parametrize('failures', [1, 2])
async def test_catalog_failure_between_batches_retries_next_cycle_and_keeps_earlier_observations(writer,monkeypatch,failures):
    # #3845 (#3752 ledger): a transient catalog read failure after a successful batch must not push the
    # rest of the rotation to the next hour, nor invalidate the spaces already observed.
    # Search for equivalents (grep rotation|interrupt|inventory in tests/test_analytics_*.py): the
    # interruption tests above stall a batch, none fails the catalog read between batches; extended here.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',2)
    names=['alpha','beta','gamma','delta']
    for name in names[1:]:
        make_space(writer._storage,name)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=[n+'/' for n in names]),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    await worker.cycle()  # alpha, beta observed; the rotation continues after beta
    assert worker._rotation_after=='beta' and not worker._pass_open
    original=writer.inventory.spaces
    outage={'left':failures}
    async def flaky():
        if outage['left']:
            outage['left']-=1
            raise ConnectionError('catalog outage')
        return await original()
    monkeypatch.setattr(writer.inventory,'spaces',flaky)
    for _ in range(failures):  # every failure is retried one minute later, not one hour later
        writer._clock.advance(seconds=61)
        await worker.cycle()
        assert worker._rotation_after=='beta'
        assert all(worker.samples[('space',name)][0].get('archive_inventory_available') is True
                   for name in ('alpha','beta'))  # earlier valid observations are preserved
    before=len(writer._buffer)
    writer._clock.advance(seconds=61)
    await worker.cycle()
    seen={r['space'] for r in list(writer._buffer)[before:] if r['kind']=='snapshot' and 'archive_pending' in r}
    assert seen=={'gamma','delta'} and worker._rotation_after is None
    assert all(worker.samples[('space',name)][0].get('archive_inventory_available') is True for name in names)


def _fail_catalog(writer,monkeypatch,failures):
    original=writer.inventory.spaces
    outage={'left':failures}
    async def flaky():
        if outage['left']:
            outage['left']-=1
            raise ConnectionError('catalog outage')
        return await original()
    monkeypatch.setattr(writer.inventory,'spaces',flaky)


def _rewound(worker,writer):
    return worker.last_snapshot<=writer._now()-module.timedelta(seconds=module.SNAPSHOT_SECONDS)


@pytest.mark.parametrize('stalled_space,size',[('alpha',2),('alpha',1)])
async def test_catalog_failure_after_an_interrupted_first_batch_retries_next_cycle(writer,monkeypatch,stalled_space,size):
    # #3845 round 1: the cursor is still None after an interrupted first batch (halved) and after a
    # skipped single space, yet the rotation is unfinished: a failed catalog read must be retried at once.
    # Search for equivalents (grep rotation|_pass_open|catalog in tests/test_analytics_*.py): only the
    # between-batches case above fails the catalog read; the interruption tests never do. Extended here.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',size)
    names=['alpha','beta','gamma']
    for name in names[1:]:
        make_space(writer._storage,name)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=[n+'/' for n in names]),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    original=writer._storage.list_objects
    stall={'on':True}
    async def stalled(prefix,**kw):
        if stall['on'] and prefix.startswith(stalled_space+'/_mid_archive_pending/'):
            await asyncio.sleep(60)
        return await original(prefix,**kw)
    monkeypatch.setattr(writer._storage,'list_objects',stalled)
    monkeypatch.setattr(module,'CYCLE_SECONDS',.05)
    await worker.cycle()  # the first batch expires: the cursor stays None, the rotation is unfinished
    assert worker._rotation_after is None and worker._rotation_open and not worker._pass_open
    stall['on']=False
    monkeypatch.setattr(module,'CYCLE_SECONDS',60)
    _fail_catalog(writer,monkeypatch,1)
    writer._clock.advance(seconds=61)
    await worker.cycle()  # the catalog read fails before any batch opens
    assert _rewound(worker,writer) and worker._rotation_open
    seen=set()
    for _ in range(4):  # healthy again: inventory resumes within cycles, not after an hour
        writer._clock.advance(seconds=61)
        before=len(writer._buffer)
        await worker.cycle()
        seen|={r['space'] for r in list(writer._buffer)[before:] if r['kind']=='snapshot' and 'archive_pending' in r}
    assert seen>={'beta','gamma'} and not worker._rotation_open


async def test_skipped_single_space_rotation_closes_and_keeps_the_hourly_schedule_after_a_catalog_failure(writer,monkeypatch):
    # #3845 round 1: a space that alone cannot finish is skipped; the rotation still ends, and a catalog
    # failure then (or on the very first cycle) keeps the hourly schedule.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['alpha/']),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    _fail_catalog(writer,monkeypatch,1)
    await worker.cycle()  # first-ever catalog failure: no rotation started
    assert not worker._rotation_open and not _rewound(worker,writer)
    original=writer._storage.list_objects
    async def stalled(prefix,**kw):
        if prefix.startswith('alpha/_mid_archive_pending/'):
            await asyncio.sleep(60)
        return await original(prefix,**kw)
    monkeypatch.setattr(writer._storage,'list_objects',stalled)
    monkeypatch.setattr(module,'CYCLE_SECONDS',.05)
    writer._clock.advance(seconds=module.SNAPSHOT_SECONDS)
    await worker.cycle()  # alpha alone expires: skipped, the rotation is unfinished
    assert worker._rotation_open and worker._skipped_spaces=={'alpha'}
    writer._clock.advance(seconds=61)
    await worker.cycle()  # empty batch: the rotation completes without alpha
    assert not worker._rotation_open and worker._rotation_after is None
    _fail_catalog(writer,monkeypatch,1)
    writer._clock.advance(seconds=module.SNAPSHOT_SECONDS)
    await worker.cycle()  # a failure after a finished rotation waits for the next hourly pass
    assert not worker._rotation_open and not _rewound(worker,writer)


async def test_interruption_while_observing_graph_targets_redoes_the_batch_next_cycle(writer,monkeypatch):
    # #3752 round 2: progress is kept only once the batch's Graph observations are done.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',2)
    for name in ('beta','gamma'):
        make_space(writer._storage,name)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['alpha/','beta/','gamma/']),raising=False)
    target=SimpleNamespace(call_tools_batch=AsyncMock(),_base_url='http://graph')
    monkeypatch.setattr(worker,'_target',AsyncMock(return_value=('t',target,'m',None)))
    async def stuck(calls):
        await asyncio.sleep(60)
    target.call_tools_batch.side_effect=stuck
    monkeypatch.setattr(module,'CYCLE_SECONDS',.05)
    await worker.cycle()  # the first batch (alpha, beta) discovers, then expires in the Graph call
    assert worker._rotation_after is None and worker._pass_open is False
    assert worker.last_snapshot<=writer._now()-module.timedelta(seconds=module.SNAPSHOT_SECONDS)
    target.call_tools_batch.side_effect=None
    target.call_tools_batch.return_value=[dict(status='ok') for _ in range(20)]
    monkeypatch.setattr(module,'CYCLE_SECONDS',60)
    seen=set()
    for _ in range(5):  # the interrupted batch is redone, smaller, until the rotation completes
        writer._clock.advance(seconds=61)
        before=len(writer._buffer)
        await worker.cycle()
        seen|={r['space'] for r in list(writer._buffer)[before:] if r['kind']=='snapshot' and 'archive_pending' in r}
    assert seen=={'alpha','beta','gamma'} and not worker._pass_open
    assert target.call_tools_batch.await_count>=3


async def test_interrupted_discovery_on_a_later_space_redoes_the_earlier_graph_observations(writer,monkeypatch):
    # #3752 round 3: alpha's queued Graph observation is lost with the cycle, so the batch is redone.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',3)
    for name in ('beta','gamma'):
        make_space(writer._storage,name)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=['alpha/','beta/','gamma/']),raising=False)
    clients={name:SimpleNamespace(call_tools_batch=AsyncMock(return_value=[dict(status='ok') for _ in range(20)]),_base_url='http://graph')
             for name in ('alpha','beta','gamma')}
    async def target(space,archive):
        return (f't-{space}',clients[space],f'm-{space}',None)
    monkeypatch.setattr(worker,'_target',target)
    original=writer._storage.list_objects
    stall={'on':True}
    async def stalled(prefix,**kw):
        if stall['on'] and prefix.startswith('beta/_mid_archive_pending/'):
            await asyncio.sleep(60)
        return await original(prefix,**kw)
    monkeypatch.setattr(writer._storage,'list_objects',stalled)
    monkeypatch.setattr(module,'CYCLE_SECONDS',.05)
    await worker.cycle()  # alpha is discovered, beta expires: alpha's queued observation is lost
    clients['alpha'].call_tools_batch.assert_not_awaited()
    stall['on']=False
    monkeypatch.setattr(module,'CYCLE_SECONDS',60)
    for _ in range(4):  # the batch is redone smaller until every space is observed
        writer._clock.advance(seconds=61)
        await worker.cycle()
    for client in clients.values():
        client.call_tools_batch.assert_awaited()


async def test_a_pass_longer_than_the_deadline_shrinks_until_the_rotation_advances(writer,monkeypatch):
    # #3752 round 4: repeated deadlines must not rewind the same batch forever.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',4)
    names=['alpha','beta','gamma','delta','epsilon','zeta']
    for name in names[1:]:
        make_space(writer._storage,name)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=[n+'/' for n in sorted(names)]),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    original=writer._storage.list_objects
    async def slow(prefix,**kw):
        if '/_mid_archive_pending/' in prefix:
            await asyncio.sleep(.05)
        return await original(prefix,**kw)
    monkeypatch.setattr(writer._storage,'list_objects',slow)
    worker.rows[('alpha','long_document','op-1')]=dict(space='alpha',family='long_document',op='op-1',state='succeeded',measures={},destination=None)
    monkeypatch.setattr(worker,'_current',lambda row: True)  # a retained terminal row in an early healthy batch
    monkeypatch.setattr(module,'CYCLE_SECONDS',.15)  # four spaces need .2 s, two need .1 s
    seen=set()
    for cycles in range(1,13):
        writer._clock.advance(seconds=61)
        before=len(writer._buffer)
        await worker.cycle()
        seen|={r['space'] for r in list(writer._buffer)[before:] if r['kind']=='snapshot' and 'archive_pending' in r}
        if seen==set(names):
            break
    assert seen==set(names) and cycles<=8
    for _ in range(4):  # let the rotation finish; healthy spaces observed earlier must stay available
        if worker._rotation_after is None and not worker._pass_open:
            break
        writer._clock.advance(seconds=61)
        await worker.cycle()
    assert all(worker.samples[('space',name)][0].get('archive_inventory_available') is True for name in names)


async def test_a_later_batch_timeout_keeps_earlier_healthy_spaces_available_despite_retained_rows(writer,monkeypatch):
    # #3752 round 6: a retained terminal operation row of an early healthy space is not a reason to
    # invalidate its inventory when a later batch times out.
    worker=writer.long_activity;worker.restored=True
    monkeypatch.setattr(module,'MAX_SPACES',2)
    names=['alpha','beta','gamma','delta','epsilon','zeta']
    for name in names[1:]:
        make_space(writer._storage,name)
    monkeypatch.setattr(writer._storage,'list_prefixes',AsyncMock(return_value=[n+'/' for n in sorted(names)]),raising=False)
    monkeypatch.setattr(worker,'_resolve',AsyncMock(return_value=None))
    worker.rows[('alpha','long_document','op-1')]=dict(space='alpha',family='long_document',op='op-1',state='succeeded',measures={},destination=None)
    monkeypatch.setattr(worker,'_current',lambda row: True)
    original=writer._storage.list_objects
    stall={'on':True}
    async def stalled(prefix,**kw):
        if stall['on'] and prefix.startswith('epsilon/_mid_archive_pending/'):
            await asyncio.sleep(60)
        return await original(prefix,**kw)
    monkeypatch.setattr(writer._storage,'list_objects',stalled)
    monkeypatch.setattr(module,'CYCLE_SECONDS',.1)
    for _ in range(3):  # alpha, beta | gamma, delta | epsilon expires
        writer._clock.advance(seconds=61)
        await worker.cycle()
    assert worker.samples[('space','alpha')][0].get('archive_inventory_available') is True
    stall['on']=False
    for _ in range(6):
        writer._clock.advance(seconds=61)
        await worker.cycle()
    assert all(worker.samples[('space',name)][0].get('archive_inventory_available') is True for name in names)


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


@pytest.mark.parametrize('failure', ['metadata', 'invalid_metadata'])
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
    if failure=='metadata':
        writer._storage.fail_get.add('alpha/_meta.json')
    elif failure=='invalid_metadata':
        writer._storage.objects['alpha/_meta.json']='{}'
    await worker.cycle()
    assert worker.samples[('space','alpha')][0].get('archive_inventory_available') is False
    assert any(r.get('archive_inventory_available') is False for r in writer._buffer if r.get('space')=='alpha')
