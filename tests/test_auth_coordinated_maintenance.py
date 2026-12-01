"""Real local deployment ownership; this is not backend non-effect qualification."""
import asyncio
import hashlib
import json
import os
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest


@pytest.fixture
def installation(tmp_path):
    from hivemind_inference import maintenance as m
    directory = tmp_path/'deployment'
    directory.mkdir(mode=0o700)
    storage = dict(endpoint='https://storage.invalid', bucket='test', root='_system/tokens.json',
                   region='test', signature_mode='sigv4', credential_id_sha256='a'*64)
    config = dict(version=1, deployment_id=str(uuid4()), directory=str(directory),
                  directory_device=directory.stat().st_dev, directory_inode=directory.stat().st_ino,
                  storage=storage, builds=dict(core='c'*64, graph='d'*64))
    path = tmp_path/'config.json'
    path.write_text(json.dumps(config)); path.chmod(0o600)
    value = m.Installation(path)
    value.initialize()
    yield value
    value.close()


def test_two_owners_distinct_clean_then_maintenance_restart_refused(installation):
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    owners = [m.ServingOwner(installation, role, ProcessWindowGate(service=role).new_window())
              for role in ('core', 'graph')]
    for owner in owners:
        owner.claim()
    assert owners[0].owner_id != owners[1].owner_id
    session = installation.maintenance(str(uuid4()))
    with pytest.raises(m.MaintenanceError, match='maintenance_pending'):
        session.acquire()
    for owner in owners:
        owner.release()
    session.acquire()
    try:
        with pytest.raises(m.MaintenanceError, match='maintenance_closed'):
            m.ServingOwner(installation, 'core', ProcessWindowGate(service='new').new_window()).claim()
    finally:
        session.close()
    # CLI death/lease release never clears the persistent maintenance state.
    with pytest.raises(m.MaintenanceError, match='maintenance_closed'):
        owners[0].claim()


@pytest.mark.asyncio
async def test_core_cancelled_sdk_call_is_drained_before_clients_close():
    from live_mem.core.storage import StorageService
    entered, release = threading.Event(), threading.Event()
    events = []
    class Client:
        def put_object(self, **kw):
            entered.set()
            assert release.wait(10)
            events.append(('put', kw['Body']))
        def close(self):
            events.append(('close', None))
    storage = StorageService.__new__(StorageService)
    storage._client_data = storage._client_meta = Client()
    caller = asyncio.create_task(storage._run(storage._client_data.put_object, Body=b'exact'))
    await asyncio.to_thread(entered.wait, 5)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    closing = asyncio.create_task(storage.close_legacy_io())
    try:
        await asyncio.sleep(.01)
        assert not closing.done() and events == []
    finally:
        release.set()
        await closing
    assert events == [('put', b'exact'), ('close', None)]


@pytest.mark.parametrize('corruption', ['extra', 'foreign_binding', 'foreign_role', 'owner'])
def test_corrupt_owner_cannot_become_clean_or_maintenance_proof(installation, corruption):
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    owners = [m.ServingOwner(installation, role, ProcessWindowGate(service=role).new_window()) for role in ('core', 'graph')]
    for owner in owners:
        owner.claim(); owner.release()
    path = installation.path/'graph.json'; value = json.loads(path.read_bytes())
    if corruption == 'extra': value['unexpected'] = True
    elif corruption == 'foreign_binding': value['binding'] = 'b'*64
    elif corruption == 'foreign_role': value['role'] = 'core'
    else: value['owner'] = 'not-a-uuid'
    path.write_bytes(json.dumps(value).encode())
    session = installation.maintenance(str(uuid4()))
    with pytest.raises((m.MaintenanceError, ValueError)):
        session.acquire()
    assert session.fd is None


def test_actual_process_death_is_not_a_clean_receipt(installation):
    import subprocess
    import sys
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    graph = m.ServingOwner(installation, 'graph', ProcessWindowGate(service='graph').new_window())
    graph.claim(); graph.release()
    operation = str(uuid4())
    code = '''import os,sys
from hivemind_inference.maintenance import Installation,ServingOwner
from hivemind_inference.process_window import ProcessWindowGate
owner=ServingOwner(Installation(sys.argv[1]),'core',ProcessWindowGate(service='core').new_window())
owner.claim()
from hivemind_inference.selective_maintenance import SelectiveMaintenance
SelectiveMaintenance(owner.installation).pause(sys.argv[2], ['*'], 'all')
os._exit(0)
'''
    result = subprocess.run([sys.executable, '-c', code, str(installation.path.parent/'config.json'), operation],
                            capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert installation.document('core.json')['status'] == 'active'
    # #1419: the new serving owner observes the crash without clearing the old
    # receipt, and turns abandoned admissions into explicit recovery-required.
    successor = m.ServingOwner(installation, 'core', ProcessWindowGate(service='successor').new_window())
    successor.claim()
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    online = SelectiveMaintenance(installation)
    assert online.status(operation)['state'] == 'recovery_required'
    with pytest.raises(m.MaintenanceError, match='maintenance_unclean'):
        online.resume(operation)
    successor.release()
    session = installation.maintenance(str(uuid4()))
    with pytest.raises(m.MaintenanceError, match='maintenance_unclean'):
        session.acquire()


def test_directory_replacement_refuses_existing_and_new_handles(installation):
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    original = installation.path
    original.rename(original.with_name('old'))
    original.mkdir(mode=0o700)
    with pytest.raises(m.MaintenanceError, match='maintenance_binding'):
        installation.file('deployment.lock')
    with pytest.raises(m.MaintenanceError, match='maintenance_binding'):
        m.Installation(original.parent/'config.json')


@pytest.mark.asyncio
async def test_graph_actual_mutations_and_cancelled_dispatch_drain(monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core.storage import StorageService
    from botocore.response import StreamingBody
    from io import BytesIO
    entered, release = threading.Event(), threading.Event()
    objects, events = {}, []
    class Client:
        def put_object(self, **kw):
            entered.set()
            assert release.wait(10)
            objects[kw['Key']] = kw['Body']; events.append('put')
        def get_object(self, **kw):
            data = objects[kw['Key']]
            return {'Body':StreamingBody(BytesIO(data),len(data))}
        def delete_object(self, **kw):
            objects.pop(kw['Key'],None); events.append('delete')
        def close(self):
            events.append('close')
    storage = StorageService.__new__(StorageService)
    storage._client = storage._client_v2 = storage._client_v4 = Client()
    storage._bucket, storage._endpoint_url = 'bucket','https://storage.invalid'
    call = asyncio.create_task(storage.upload_document('ordinary','note.txt',b'exact',content_type='text/plain; charset=utf-8'))
    assert await asyncio.to_thread(entered.wait, 5)
    call.cancel()
    with pytest.raises(asyncio.CancelledError): await call
    closing = asyncio.create_task(storage.close())
    try:
        await asyncio.sleep(.01)
        assert not closing.done() and events == []
    finally:
        release.set(); await closing
    assert events == ['put','close'] and list(objects.values()) == [b'exact']
    with pytest.raises(RuntimeError, match='maintenance_storage_closed'):
        await storage.delete_document('ordinary',next(iter(objects)))
    # Fresh real Graph adapter exercises single/batch DELETE and diagnostic PUT/GET/DELETE.
    storage = StorageService.__new__(StorageService)
    storage._client = storage._client_v2 = storage._client_v4 = Client()
    storage._bucket, storage._endpoint_url = 'bucket','https://storage.invalid'
    assert (await storage.test_connection())['status'] == 'ok'
    await storage.delete_document('ordinary',next(iter(objects)))
    assert (await storage.delete_objects(['ordinary/documents/x.txt']))['deleted_count'] == 1
    await storage.close()
    assert events == ['put','close','put','delete','delete','delete','close']


@pytest.mark.asyncio
@pytest.mark.parametrize('operation', ['put_text', 'read_text', 'delete_text', 'delete_text_prefix', 'legacy_read'])
async def test_graph_retained_text_and_legacy_reads_stay_owned_through_close(monkeypatch, operation):
    """#1082 R1: main's retained-text (T04b) and legacy-read paths join the owned dispatch.

    The blocked SDK call must leave the event loop free, a timed-out caller must
    not cancel it, and close() must wait for it and close the legacy client once.
    """
    import time
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core import temporal
    from mcp_memory.core.storage import StorageService
    from botocore.response import StreamingBody
    from io import BytesIO
    text_key = 'ordinary/extracted_text/doc-a.txt'
    legacy_key = 'ordinary/documents/legacy.txt'
    entered, release = threading.Event(), threading.Event()
    objects, events = {text_key: b'exact', legacy_key: b'legacy'}, []
    blocked = {'put_text': 'put', 'read_text': 'get', 'delete_text': 'delete',
               'delete_text_prefix': 'delete', 'legacy_read': 'legacy-get'}[operation]
    def block(name):
        if name == blocked:
            entered.set()
            assert release.wait(5)
        events.append(name)
    def body(key):
        data = objects[key]
        return {'Body': StreamingBody(BytesIO(data), len(data)), 'ContentLength': len(data), 'Metadata': {}}
    class Client:
        def put_object(self, **kw):
            block('put'); objects[kw['Key']] = kw['Body']
        def get_object(self, **kw):
            block('get'); return body(kw['Key'])
        def delete_object(self, **kw):
            block('delete'); objects.pop(kw['Key'], None)
        def list_objects_v2(self, **kw):
            return {'Contents': [{'Key': k, 'Size': len(v), 'LastModified': 'now'}
                                 for k, v in objects.items() if k.startswith(kw['Prefix'])]}
        def close(self):
            events.append('close')
    class Legacy:
        def get_object(self, **kw):
            block('legacy-get'); return body(kw['Key'])
        def close(self):
            events.append('legacy-close')
    monkeypatch.setattr(temporal, 'check_text_record', lambda record, *_: record)
    storage = StorageService.__new__(StorageService)
    storage._client = storage._client_v2 = storage._client_v4 = Client()
    storage._legacy_client = Legacy()
    storage._bucket, storage._endpoint_url = 'bucket', 'https://storage.invalid'
    record = {'storage_ref': text_key, 'sha256': hashlib.sha256(b'exact').hexdigest()}
    call = {
        'put_text': lambda: storage.put_extracted_text('ordinary', 'doc-a', 'new'),
        'read_text': lambda: storage.read_extracted_text('ordinary', 'doc-a', record),
        'delete_text': lambda: storage.delete_extracted_text('ordinary', 'doc-a'),
        'delete_text_prefix': lambda: storage.delete_extracted_text_prefix('ordinary'),
        'legacy_read': lambda: storage.read_legacy_document(
            'ordinary', legacy_key, hashlib.sha256(b'legacy').hexdigest(), 64, time.monotonic() + 30),
    }[operation]
    caller = asyncio.create_task(call())
    closing = None
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        # The loop stays responsive while the SDK call is blocked.
        await asyncio.wait_for(asyncio.sleep(0), 1)
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(caller, 0.02)
        closing = asyncio.create_task(storage.close())
        await asyncio.sleep(.01)
        assert not closing.done() and events == [], 'close returned before the owned SDK worker'
    finally:
        release.set()
        if closing is not None:
            await closing
    assert events == [blocked, 'close', 'legacy-close']
    assert (text_key in objects) is (operation not in {'delete_text', 'delete_text_prefix'})
    with pytest.raises(RuntimeError, match='maintenance_storage_closed'):
        await call()


@pytest.mark.asyncio
async def test_unknown_mutation_and_failed_client_close_do_not_skip_other_client():
    from hivemind_inference.owned_calls import OwnedCalls
    calls = OwnedCalls(); events = []
    class Client:
        def put_object(self): raise RuntimeError('ambiguous backend')
        def close(self): events.append('first'); raise RuntimeError('close')
    class Other:
        def close(self): events.append('second')
    client = Client()
    with pytest.raises(RuntimeError): await calls.call(client.put_object)
    with pytest.raises(RuntimeError): await calls.close((client,Other()))
    assert calls.unknown and calls.sealed and events == ['first','second']


@pytest.mark.asyncio
async def test_cancelled_closer_still_owns_put_and_clients():
    from hivemind_inference.owned_calls import OwnedCalls
    entered, release = threading.Event(), threading.Event()
    events = []
    class Client:
        def put_object(self): entered.set(); release.wait(10); events.append('put')
        def close(self): events.append('close')
    calls=OwnedCalls(); client=Client()
    writer=asyncio.create_task(calls.call(client.put_object))
    assert await asyncio.to_thread(entered.wait,5)
    closing=asyncio.create_task(calls.close((client,)))
    await asyncio.sleep(0); closing.cancel()
    try:
        await asyncio.sleep(.01)
        assert not closing.done() and calls.closing is not None and events==[]
    finally:
        release.set(); await writer
        with pytest.raises(asyncio.CancelledError): await closing
    assert events==['put','close']


@pytest.mark.asyncio
async def test_failed_owned_read_during_close_is_not_mutation_uncertainty():
    from hivemind_inference.owned_calls import OwnedCalls
    entered,release=threading.Event(),threading.Event()
    events=[]
    class Client:
        def get_object(self):
            entered.set()
            assert release.wait(10)
            raise RuntimeError('READ unavailable')
        def close(self):events.append('close')
    client=Client();calls=OwnedCalls()
    caller=asyncio.create_task(calls.call(client.get_object))
    assert await asyncio.to_thread(entered.wait,5)
    closing=asyncio.create_task(calls.close((client,)))
    try:
        await asyncio.sleep(.01)
        assert not closing.done() and not calls.unknown and events==[]
    finally:
        release.set()
        with pytest.raises(RuntimeError,match='READ unavailable'):await caller
        await closing
    assert calls.sealed and not calls.unknown and events==['close']


@pytest.mark.asyncio
async def test_graph_close_drains_registration_then_actual_worker(monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core import ingest_queue as module
    registered,allow_registration,worker_started,allow_worker=(asyncio.Event() for _ in range(4))
    count=0
    async def resolve(*args):
        nonlocal count
        count+=1
        if count==1:
            registered.set();await allow_registration.wait()
        return dict(action='ingest',existing={},norm_source_path='note',reason='new')
    async def pipeline(**kwargs):
        worker_started.set();await allow_worker.wait()
        return {'status':'ok'}
    monkeypatch.setattr(module,'resolve_ingestion',resolve)
    monkeypatch.setattr(module,'run_ingest_pipeline',pipeline)
    queue=module.IngestQueueService()
    caller=asyncio.create_task(queue.submit(memory_id='ordinary',content=b'exact',filename='note',
        sha256='a'*64,source_path='note',replace_existing=False))
    closing=None
    try:
        await asyncio.wait_for(registered.wait(),5)
        closing=asyncio.create_task(queue.close());await asyncio.sleep(.01)
        assert queue._sealed and not closing.done(), 'close lost a pre-worker registration'
        allow_registration.set();result=await caller
        await asyncio.wait_for(worker_started.wait(),5)
        assert not closing.done(), 'close returned before the accepted worker'
        allow_worker.set();await closing
        assert queue._jobs[result['job_id']].status=='succeeded'
        with pytest.raises(RuntimeError,match='maintenance_queue_closed'):
            await queue.submit(memory_id='ordinary',content=b'new',filename='next',sha256='b'*64,source_path='next',replace_existing=False)
        assert count==2 and not queue._workers
    finally:
        allow_registration.set();allow_worker.set()
        await asyncio.gather(caller,*([] if closing is None else [closing]),return_exceptions=True)
        await asyncio.gather(*tuple(queue._workers.values()),return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('service',['core','graph'])
async def test_failed_worker_does_not_skip_other_owned_worker(service,monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    # Each real queue shares the same lifecycle obligation; workers are isolated here.
    if service=='core':
        from live_mem.core.consolidation_queue import ConsolidationQueueService
        queue=ConsolidationQueueService()
    else:
        apply_graph_memory_baseline_env(monkeypatch)
        from mcp_memory.core.ingest_queue import IngestQueueService
        queue=IngestQueueService()
    entered,release=asyncio.Event(),asyncio.Event()
    async def failed():raise RuntimeError('failed worker')
    async def owned():entered.set();await release.wait()
    a,b=asyncio.create_task(failed()),asyncio.create_task(owned())
    queue._workers={'first':a,'other':b}
    closing=None
    try:
        await entered.wait()
        closing=asyncio.create_task(queue.close());await asyncio.sleep(.01)
        assert not closing.done() and not b.done(), 'failed worker orphaned a sibling'
        release.set()
        with pytest.raises(RuntimeError,match='failed worker'):await closing
        assert a.done() and b.done() and queue._sealed
    finally:
        release.set()
        await asyncio.gather(a,b,*([] if closing is None else [closing]),return_exceptions=True)


def test_factory_binding_failure_closes_installation_directory(installation,monkeypatch):
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    seen=[]
    original=m.Installation
    class Tracked(original):
        def __init__(self,path):
            super().__init__(path);seen.append(self)
    monkeypatch.setattr(m,'Installation',Tracked)
    monkeypatch.setenv(m.CONFIG_ENV,str(installation.path.parent/'config.json'))
    settings=SimpleNamespace(s3_endpoint_url='foreign',s3_bucket_name='test',
        hivemind_tokens_s3_key='_system/tokens.json',s3_region_name='test',s3_access_key_id='test')
    with pytest.raises(m.MaintenanceError,match='maintenance_binding'):
        m.factory_owner(ProcessWindowGate(service='core').new_window(),'core',settings,__file__)
    assert len(seen)==1 and seen[0].fd is None


@pytest.mark.asyncio
@pytest.mark.parametrize('length',[True,1.0,1])
async def test_retained_source_length_keeps_strict_integer_and_closes_body(length,monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from io import BytesIO
    from mcp_memory.core.storage import StorageService
    body=BytesIO(b'a')
    class Client:
        def get_object(self,**kwargs):return {'Body':body,'ContentLength':length}
        def close(self):pass
    storage=StorageService.__new__(StorageService)
    storage._client=storage._client_v2=storage._client_v4=Client()
    storage._bucket='test'
    try:
        if type(length) is int:
            assert await storage.read_reindex_object('ordinary','ordinary/documents/a.txt',1)==b'a'
        else:
            with pytest.raises(RuntimeError,match='invalid source object response'):
                await storage.read_reindex_object('ordinary','ordinary/documents/a.txt',1)
        assert body.closed
    finally:
        await storage.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('sdk_name', ['put_object','upload_file'])
async def test_failed_mutation_keeps_unknown_after_all_clients_close(sdk_name):
    from hivemind_inference.owned_calls import OwnedCalls
    events=[]
    class Client:
        def put_object(self):raise RuntimeError('ambiguous mutation')
        def close(self):events.append('close')
    Client.put_object.__name__=sdk_name
    calls=OwnedCalls();client=Client()
    with pytest.raises(RuntimeError,match='ambiguous mutation'):await calls.call(client.put_object)
    with pytest.raises(RuntimeError,match='maintenance_storage_unknown'):await calls.close((client,))
    assert calls.unknown and calls.sealed and events==['close']
