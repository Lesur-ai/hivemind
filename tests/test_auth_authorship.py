"""Consumed SHORT authorship and exact historical association predicates."""

import json
import pytest
from tests.exact_storage_fixtures import backend


def uid(n):
    return f"00000000-0000-4000-8000-{n:012x}"


def test_standalone_historical_epoch_is_not_nullable_or_reset():
    from dataclasses import replace
    from live_mem.core.auth_authorship import NoteAuthor
    from live_mem.core.control_errors import ControlError
    first = NoteAuthor(2,uid(58150),uid(58151),'agent',uid(58151),uid(58152),'none',None,0,'Claude')
    linked = replace(first,association_kind='user',associated_principal_id=uid(58153),association_revision=1)
    returned = replace(first,association_revision=2)
    assert first.context() != linked.context() != returned.context() != first.context()
    with pytest.raises(ControlError,match='^control_input$'):
        replace(returned,association_revision=None)


def test_source_envelope_is_exact_bounded_and_server_owned():
    from dataclasses import asdict
    from hashlib import sha256
    from live_mem.core.auth_authorship import NoteAuthor, source_reference, label_note, union_sources, decorate_sources, read_sources, strip_sources, prior_sources
    from live_mem.core.control_errors import ControlError
    author=NoteAuthor(2,uid(58400),uid(58401),'agent',uid(58401),uid(58402),'none',None,0,'Claude')
    raw=label_note('---\nagent: "Claude"\n---\nbody  \n',author)
    ref=source_reference('ordinary/live/note.md',raw)
    assert ref['author']==asdict(author) and ref['content_sha256']==sha256(raw.encode()).hexdigest()
    old=prior_sources('ordinary/bank/old.md','# old\n')
    merged=union_sources(old,[ref],[ref])
    value=decorate_sources('# Facts\n',merged)
    assert read_sources(value)==merged and strip_sources(value)=='# Facts\n'
    assert prior_sources('ordinary/bank/renamed.md',value)==merged
    empty=decorate_sources('# Empty\n',[])
    assert prior_sources('ordinary/bank/empty.md',empty)==[]
    with pytest.raises(ControlError,match='^control_input$'):
        decorate_sources(value,[ref])  # Untrusted candidate copied a different envelope.
    assert read_sources(decorate_sources(value,[ref],expected=merged))==[ref]
    with pytest.raises(ControlError,match='^control_conflict$'):
        union_sources([ref],[dict(ref,content_sha256='a'*64)])
    with pytest.raises(ControlError,match='^control_capacity$'):
        union_sources([dict(kind='unclaimed',key='ordinary/live/'+str(i),origin_instance_id=None,content_sha256='a'*64) for i in range(513)])

    # A run is not one persisted envelope: keep every selected reference, while
    # writes still refuse the exact same union if it exceeds their byte budget.
    from dataclasses import replace
    from live_mem.core.auth_authorship import MAX_SOURCE_BYTES
    from live_mem.core.auth_mid import MidStorage
    refs=[]
    for i in range(513):
        note=replace(author,note_id=uid(60000+i))
        key=f'ordinary/live/20000101T000000_{note.agent_id}_observation_{note.note_id}.md'
        refs.append(source_reference(key,label_note('---\nagent: "Claude"\n---\nbody\n',note)))
    bulk=refs[:450]
    assert len(json.dumps(bulk).encode())>MAX_SOURCE_BYTES
    with pytest.raises(ControlError,match='^control_capacity$'):
        union_sources(bulk)
    with pytest.raises(ControlError,match='^control_capacity$'):
        decorate_sources('# Too much persisted provenance\n',bulk)
    sink=object.__new__(MidStorage)
    sink.note_sources={ref['key']:ref for ref in bulk}
    sink.capture_selection(list(sink.note_sources))
    assert sink.provenance_result([1],[450])==dict(selected_sources=bulk,
        applied_sources=bulk[:1],discarded_sources=bulk[-1:])
    conflict=dict(bulk[0],key='ordinary/live/copied-identity.md')
    sink.note_sources[conflict['key']]=conflict
    with pytest.raises(ControlError,match='^control_conflict$'):
        sink.capture_selection(list(sink.note_sources))
    sink.note_sources={ref['key']:ref for ref in refs}
    with pytest.raises(ControlError,match='^control_capacity$'):
        sink.capture_selection(list(sink.note_sources))

    # The journal variant stays bounded independently of cumulative source count.
    from live_mem.core.auth_authorship import journal_reference, read_envelope
    link = journal_reference('a'*64, 'ordinary/bank/facts.md')
    linked = decorate_sources('# Facts\n', [link], version=2)
    assert read_envelope(linked) == dict(version=2, sources=[link])
    assert strip_sources(linked) == '# Facts\n'
    assert len(linked.encode()) < 256
    with pytest.raises(ControlError, match='^control_input$'):
        decorate_sources(linked, [link], version=2)  # Model cannot invent a link.
    assert read_sources(decorate_sources(linked, [link], expected=[link], version=2)) == [link]
    for bad in ([dict(link, extra=True)], [dict(link, consolidation_id='x'*64)],
                [dict(link, key='ordinary/bank/../foreign.md')], [dict(link, kind='note')],
                [link, link], []):
        with pytest.raises(ControlError, match='^control_input$'):
            decorate_sources('# Facts\n', bad, version=2)


@pytest.mark.parametrize('marker',['authorship_sources','authorship_sources_version'])
def test_bare_source_marker_never_becomes_an_empty_prior_envelope(marker):
    from live_mem.core.auth_authorship import read_sources,has_sources,prior_sources
    from live_mem.core.control_errors import ControlError
    raw='---\n'+marker+'\n---\nretained prior body'
    assert has_sources(raw)
    for consume in (read_sources,lambda value:prior_sources('ordinary/bank/facts.md',value)):
        with pytest.raises(ControlError,match='^control_input$'):
            consume(raw)


@pytest.mark.parametrize('version', [1, 2])
def test_raw_live_and_archive_projection_preserve_public_authorship(version):
    from live_mem.core.auth_authorship import NoteAuthor,label_note,source_reference,decorate_sources
    from live_mem.core.live import _parse_note
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    from dataclasses import asdict
    from hashlib import sha256
    import base64
    author=NoteAuthor(2,uid(58420),uid(58421),'agent',uid(58421),uid(58422),'user',uid(58423),7,'Claude')
    raw=label_note('---\nagent: "Claude"\n---\nbody',author)
    parsed=_parse_note('ordinary/live/n.md',raw)
    assert all(parsed[k]==v for k,v in asdict(author).items())
    refs=[source_reference('ordinary/live/n.md',raw)]
    if version == 2:
        from live_mem.core.auth_authorship import journal_reference
        refs=[journal_reference('a'*64, 'ordinary/bank/facts.md')]
    bank=decorate_sources('# Facts\n',refs,version=version).encode()
    record=dict(preimage_id=uid(58424),created_at='2026-01-01T00:00:00Z',space_id='ordinary')
    document=dict(bank_path='ordinary/bank/facts.md',sha256=sha256(bank).hexdigest(),size_bytes=len(bank))
    payload=MidArchiveProjector._payload(record,document,bank)
    assert base64.b64decode(payload['content_base64'])==bank
    assert payload['metadata']['authorship_sources']==refs
    assert 'token_hash' not in json.dumps(payload) and 'credential_id' not in json.dumps(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize('version', [1, 2])
async def test_graph_push_and_backup_preserve_exact_provenance(monkeypatch,version):
    import base64
    from live_mem.core.auth_authorship import NoteAuthor, label_note, source_reference, decorate_sources
    from live_mem.core.backup import BackupService
    from tests.test_graph_push_volatile_tool import FakeStorage, _wire, _meta_connected, _graph_push_fn, _set_token, _token
    author=NoteAuthor(2,uid(58610),uid(58611),'agent',uid(58611),uid(58612),'none',None,3,'Claude')
    note=label_note('---\nagent: "Claude"\n---\nexact note',author)
    refs=[source_reference('space-a/live/n.md',note)]
    if version == 2:
        from live_mem.core.auth_authorship import journal_reference
        refs=[journal_reference('a'*64, 'space-a/bank/facts.md')]
    raw=decorate_sources('# Durable facts\n',refs,version=version)
    storage=FakeStorage()
    await storage.put_json('space-a/_meta.json',_meta_connected())
    await storage.put('space-a/bank/facts.md',raw)
    patches,storage_patch,factory=_wire(storage)
    reset=_set_token(_token('writer',['read','write']))
    try:
        with patches,storage_patch:
            result=await _graph_push_fn()(space_id='space-a')
    finally:
        reset()
    assert result['status']=='ok' and result['pushed']==1,result
    args=factory.instances[-1].args_for('memory_ingest')
    assert len(args)==1 and base64.b64decode(args[0]['content_base64'])==raw.encode()
    assert args[0]['metadata']=={'authorship_sources':refs}
    # The existing byte-copy backup primitive preserves the server envelope.
    from tests.test_write_sink import WriteSinkFakeStorage
    backup_storage=WriteSinkFakeStorage()
    backup_storage.objects={'space-a/_meta.json':'{}','space-a/bank/facts.md':raw}
    backup=await BackupService().create('space-a',operation_id='c'*32,storage=backup_storage)
    assert backup['status']=='created',backup
    assert backup_storage.objects['_backups/'+backup['backup_id']+'/bank/facts.md']==raw


@pytest.mark.asyncio
async def test_legacy_gc_keeps_unknown_full_uuid_but_selects_legacy_eight_hex(monkeypatch):
    from live_mem.core import gc
    from tests.test_gc_safety import GCStorage,_old_key,_seed_space
    storage=GCStorage()
    legacy=_old_key('ordinary','legacy')
    unknown=legacy.rsplit('_',1)[0]+'_'+uid(58621)+'.md'
    _seed_space(storage,'ordinary',legacy,unknown)
    monkeypatch.setattr(gc,'get_storage',lambda:storage)
    before=dict(storage.objects)
    notes=await gc.GCService().scan_old_notes('ordinary')
    assert notes['spaces']['ordinary']['keys']==[legacy]
    assert storage.objects==before and storage.put_calls==0 and storage.delete_calls==0


@pytest.mark.asyncio
async def test_engine_forwards_current_mid_storage_without_substitution():
    from live_mem.core.engines.mid import MidEngine
    from live_mem.core.write_sink import DirectLocalWriteSink
    from tests.test_write_sink import WriteSinkFakeStorage
    captured=[]
    class Consumer:
        async def consolidate(self,space_id,**kwargs):
            captured.append((space_id,kwargs));return {'status':'captured'}
    facade=object();backend=WriteSinkFakeStorage()
    engine=MidEngine(consolidator=Consumer(),queue=object(),write_sink=DirectLocalWriteSink(backend))
    result=await engine.consolidate('ordinary',storage=facade)
    assert result=={'status':'captured'}
    assert captured[0][0]=='ordinary' and captured[0][1]['storage'] is facade


@pytest.mark.parametrize('header',['','---\ntitle: legacy\n---\n'])
@pytest.mark.asyncio
async def test_graph_large_plain_legacy_files_keep_exact_bytes(monkeypatch,header):
    import base64
    from tests.test_graph_push_volatile_tool import FakeStorage,_wire,_meta_connected,_graph_push_fn,_set_token,_token
    storage=FakeStorage();raw=header+'x'*(1024*1024+129)
    await storage.put_json('space-a/_meta.json',_meta_connected())
    await storage.put('space-a/bank/large.md',raw)
    await storage.put('space-a/bank/small.md','small legacy')
    patches,storage_patch,factory=_wire(storage);reset=_set_token(_token('writer',['read','write']))
    try:
        with patches,storage_patch:result=await _graph_push_fn()(space_id='space-a')
    finally:reset()
    assert result['status']=='ok' and result['pushed']==2 and result['errors']==0,result
    sent={v['filename']:v for v in factory.instances[-1].args_for('memory_ingest')}
    assert base64.b64decode(sent['large.md']['content_base64'])==raw.encode()
    assert 'metadata' not in sent['large.md'] and await storage.get('space-a/bank/large.md')==raw


@pytest.mark.parametrize('bad',['---\nauthorship_sources_version: 1\nauthorship_sources: malformed\n---\nprivate bad',
    '---\nauthorship_sources_version: 1\nauthorship_sources: []\n---\n'+'x'*(1024*1024+1),
    '---\nauthorship_sources\n---\nretained prior body',
    '---\nauthorship_sources_version\n---\nretained prior body'],
    ids=['malformed','oversized-envelope','bare-sources','bare-version'])
@pytest.mark.asyncio
async def test_graph_invalid_authorship_isolated_without_mirror_delete_or_watermark(monkeypatch,bad):
    from live_mem.core.graph_bridge import GraphBridgeService
    from tests.test_graph_push_volatile_tool import FakeStorage,_wire,_meta_connected,_graph_push_fn,_set_token,_token
    storage=FakeStorage();meta=_meta_connected()
    meta['graph_memory'].update(bank_mirror=['bad.md','gone.md'],bank_version=7,commit_id=uid(58910),term=1)
    await storage.put_json('space-a/_meta.json',meta)
    await storage.put('space-a/bank/bad.md',bad);await storage.put('space-a/bank/good.md','good legacy')
    async def newer(self,sid):return 8,uid(58911),1
    monkeypatch.setattr(GraphBridgeService,'_read_committed_coords',newer)
    patches,storage_patch,factory=_wire(storage,responses={'document_list':{'status':'ok','documents':[
        {'filename':'bad.md','id':'bad-id','source_path':None},
        {'filename':'gone.md','id':'gone-id','source_path':None}]}})
    reset=_set_token(_token('writer',['read','write']))
    try:
        with patches,storage_patch:result=await _graph_push_fn()(space_id='space-a')
    finally:reset()
    assert result['status']=='ok' and result['pushed_files']==['good.md'] and result['errors']==1,result
    assert result['skipped_authorship']==['bad.md']
    assert [v['filename'] for v in factory.instances[-1].args_for('memory_ingest')]==['good.md']
    assert [v['document_id'] for v in factory.instances[-1].args_for('document_delete')]==['gone-id']
    after=await storage.get_json('space-a/_meta.json')
    assert set(after['graph_memory']['bank_mirror'])=={'bad.md','good.md'}
    assert after['graph_memory']['bank_version']==7 and after['graph_memory']['flagged'] is True
    assert await storage.get('space-a/bank/bad.md')==bad and bad not in json.dumps(result)


@pytest.mark.asyncio
async def test_graph_entirely_invalid_authorship_has_no_client_or_write():
    from tests.test_graph_push_volatile_tool import FakeStorage,_wire,_meta_connected,_graph_push_fn,_set_token,_token
    storage=FakeStorage();await storage.put_json('space-a/_meta.json',_meta_connected())
    await storage.put('space-a/bank/bad.md','---\nauthorship_sources_version: 1\nauthorship_sources: invalid\n---\nretained')
    before=storage.snapshot();patches,storage_patch,factory=_wire(storage);reset=_set_token(_token('writer',['read','write']))
    try:
        with patches,storage_patch:result=await _graph_push_fn()(space_id='space-a')
    finally:reset()
    assert result['pushed']==0 and result['errors']==1 and result['skipped_authorship']==['bad.md'],result
    assert not factory.instances and storage.snapshot()==before


async def _archive_authorship_case(raw,mode):
    from hashlib import sha256
    from live_mem.core.mid_archive import prepare_mid_archive
    from tests.test_mid_archive_projection import setup_case,SPACE,PREIMAGE
    from tests.test_mid_archive_auto_projection import ArchiveLongDouble
    storage,docs,key,long,now,worker=await setup_case();await storage.delete(key)
    await storage.put('_backups/'+PREIMAGE+'/bank/'+docs[0]['bank_path'],raw)
    docs[0].update(sha256=sha256(raw.encode()).hexdigest(),size_bytes=len(raw.encode()))
    await storage.put('_backups/'+PREIMAGE+'/bank/good.md','good archive')
    docs.append(dict(bank_path='good.md',sha256=sha256(b'good archive').hexdigest(),size_bytes=12))
    key=await prepare_mid_archive(storage,space_id=SPACE,preimage_id=PREIMAGE,documents=docs)
    if mode=='auto':long=ArchiveLongDouble();worker.long_engine=long
    return storage,key,long,worker


@pytest.mark.parametrize('mode',['frozen','auto'])
@pytest.mark.asyncio
async def test_actual_archive_projects_large_plain_legacy(mode):
    import base64
    from tests.test_mid_archive_projection import SPACE,PREIMAGE
    raw='---\ntitle: large legacy\n---\n'+'z'*(1024*1024+37)
    storage,key,long,worker=await _archive_authorship_case(raw,mode)
    await worker.run_space(SPACE)
    assert await storage.get(key) is None
    batches=[v[0] for v in long.archive_submissions] if mode=='auto' else [v[1] for v in long.submissions]
    sent=[d for batch in batches for d in batch]
    assert len(sent)==2 and any(base64.b64decode(d['content_base64'])==raw.encode() for d in sent)
    assert all('authorship_sources' not in d['metadata'] for d in sent)
    assert await storage.get('_backups/'+PREIMAGE+'/bank/nested/progress.md')==raw


@pytest.mark.parametrize('mode',['frozen','auto'])
@pytest.mark.parametrize('marker',['authorship_sources_version: 1\nauthorship_sources: invalid',
    'authorship_sources','authorship_sources_version'],ids=['malformed','bare-sources','bare-version'])
@pytest.mark.asyncio
async def test_archive_invalid_envelope_retained_without_partial_auto_bootstrap(mode,marker):
    from tests.test_mid_archive_projection import SPACE,PREIMAGE
    raw='---\n'+marker+'\n---\nretained archive'
    storage,key,long,worker=await _archive_authorship_case(raw,mode)
    await worker.run_space(SPACE)
    record=await storage.get_json(key)
    assert record is not None and record['error']=='projection_unavailable'
    if mode=='auto':assert long.archive_submissions==[] and record['completed']==[]
    else:
        assert len(long.submissions)==1 and long.submissions[0][1][0]['filename']=='good.md'
        assert len(record['completed'])==1
    assert await storage.get('_backups/'+PREIMAGE+'/bank/nested/progress.md')==raw


@pytest.mark.asyncio
async def test_partial_invalid_authorship_preserves_failed_cycle_counters():
    from tests.test_mid_archive_projection import SPACE,PREIMAGE
    raw='---\nauthorship_sources_version: 1\nauthorship_sources: invalid\n---\nretained archive'
    storage,key,long,worker=await _archive_authorship_case(raw,'frozen')
    long.complete_immediately=False
    record=await storage.get_json(key)
    record.update(failures=2,invalid_output_failures=1,error='invalid_output',
                  rejection_reason='malformed_json')
    await storage.put_json(key,record)
    await worker.run_space(SPACE)
    after=await storage.get_json(key)
    assert after['failures']==2 and after['invalid_output_failures']==1
    assert after['error']=='projection_unavailable' and after['completed']==[]
    assert after['next_attempt_at']==worker.clock()+30
    assert len(long.submissions)==1 and long.submissions[0][1][0]['filename']=='good.md'
    assert await storage.get('_backups/'+PREIMAGE+'/bank/nested/progress.md')==raw
