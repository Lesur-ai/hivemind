"""Missing #1419 oracles: online admission, durable drain, controller identity.

The offline real-owner fixture is reused; these are not copies of shutdown tests.
"""
import asyncio
from uuid import uuid4

import pytest

from tests.test_auth_coordinated_maintenance import installation  # noqa: F401


@pytest.fixture
def serving(installation):
    from hivemind_inference.maintenance import ServingOwner
    from hivemind_inference.process_window import ProcessWindowGate
    owners = [ServingOwner(installation, role, ProcessWindowGate(service=role).new_window())
              for role in ('core', 'graph')]
    for owner in owners:
        owner.claim()
    yield owners
    for owner in owners:
        from hivemind_inference.maintenance import MaintenanceError
        try:
            owner.release()
        except MaintenanceError as error:
            assert str(error) == 'maintenance_unclean'
            from hivemind_inference.selective_maintenance import SelectiveMaintenance
            with SelectiveMaintenance(installation)._state() as state:
                rows = [r for r in state['active'].values()
                        if r['role'] == owner.role and r['owner'] == (owner.unclean_owner or owner.owner_id)]
            assert rows and all(r['unknown'] for r in rows)
            # Model process death; never fabricate a clean owner certificate.
            import os
            for fd in owner.leases:
                os.close(fd)
            owner.leases.clear()
            owner.window.release()


@pytest.fixture
def installed_calls(serving, monkeypatch):
    from hivemind_inference import maintenance as m
    monkeypatch.setenv(m.CONFIG_ENV, 'installed-controlled-test')
    for owner in serving:
        m._FACTORY_OWNERS.add(owner)
    yield serving
    for owner in serving:
        m._FACTORY_OWNERS.discard(owner)


def test_online_pause_drains_admitted_children_keeps_reads_and_short(installation, serving):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    core, graph = serving
    accepted = gate.admit('core', core.owner_id, 'space-a', 'mutation')
    operation = str(uuid4())
    scopes = ['space-a', 'long-a']
    assert gate.pause(operation, scopes, 'background')['state'] == 'background_draining'
    with pytest.raises(MaintenanceError, match='maintenance_paused'):
        gate.admit('core', core.owner_id, 'space-a', 'mutation')
    reader = gate.admit('core', core.owner_id, 'space-a', 'read')
    short = gate.admit('core', core.owner_id, 'space-a', 'short')
    child = gate.admit('graph', graph.owner_id, 'long-a', 'mutation', parent=accepted)
    gate.finish(accepted)
    assert gate.status(operation)['state'] == 'background_draining'
    gate.finish(child)
    assert gate.status(operation)['state'] == 'background_paused'
    assert gate.pause(operation, scopes, 'all')['state'] == 'all_write_draining'
    with pytest.raises(MaintenanceError, match='maintenance_paused'):
        gate.admit('core', core.owner_id, 'space-a', 'short')
    other = gate.admit('core', core.owner_id, 'space-b', 'mutation')
    gate.finish(short)
    assert gate.status(operation)['state'] == 'read_only'
    gate.resume(operation)
    gate.finish(reader)
    gate.finish(other)
    assert gate.status()['state'] == 'normal'


def test_unknown_restart_and_stale_controller_never_reopen(installation, serving):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    core = serving[0]
    ticket = gate.admit('core', core.owner_id, 'space-a', 'mutation')
    gate.mark_submitted(ticket)
    op = str(uuid4())
    gate.pause(op, ['space-a'], 'all')
    gate.finish(ticket, unknown=True)
    restarted = SelectiveMaintenance(installation)
    assert restarted.status(op)['state'] == 'recovery_required'
    for supplied in (op, str(uuid4())):
        with pytest.raises(MaintenanceError):
            restarted.resume(supplied)
    with pytest.raises(MaintenanceError):
        restarted.admit('core', core.owner_id, 'space-a', 'mutation')
    assert restarted.status(op)['unknown'] == 1


def test_controller_identity_cutover_and_no_hidden_read_write(installation, serving):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    core = serving[0]
    first, second = str(uuid4()), str(uuid4())
    gate.pause(first, ['space-a'], 'all')
    with pytest.raises(MaintenanceError, match='maintenance_conflict'):
        gate.pause(second, ['space-a'], 'all')
    reader = gate.admit('core', core.owner_id, 'space-a', 'read')
    with pytest.raises(MaintenanceError, match='maintenance_paused'):
        gate.admit('core', core.owner_id, 'space-a', 'mutation', parent=reader)
    assert gate.pause(first, ['space-a'], 'cutover')['state'] == 'cutover_draining'
    with pytest.raises(MaintenanceError, match='maintenance_paused'):
        gate.admit('core', core.owner_id, 'space-a', 'read')
    gate.finish(reader)
    assert gate.status(first)['state'] == 'exclusive_cutover'
    gate.resume(first)
    gate.pause(second, ['space-a'], 'all')
    with pytest.raises(MaintenanceError, match='maintenance_conflict'):
        gate.resume(first)
    assert gate.status(second)['state'] == 'read_only'


def test_atomic_admission_controller_lock_and_corruption(installation, serving):
    import fcntl
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    core = serving[0]
    from concurrent.futures import ThreadPoolExecutor
    import threading
    started = threading.Event()
    def admit():
        started.set()
        return gate.admit('core', core.owner_id, 'space-a', 'mutation')
    with ThreadPoolExecutor(max_workers=1) as pool:
        lock = installation.file('control.lock')
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            pending = pool.submit(admit)
            assert started.wait(2) and not pending.done()
        finally:
            import os
            os.close(lock)
        gate.finish(pending.result(timeout=2))
    original = (installation.path/'admission.json').read_bytes()
    (installation.path/'admission.json').write_text('{corrupt')
    for call in (gate.status, lambda: gate.admit('core', core.owner_id, 'space-a', 'read')):
        with pytest.raises(MaintenanceError):
            call()
    work = (installation.path/'work.json').read_bytes()
    (installation.path/'work.json').unlink()
    with pytest.raises(MaintenanceError):
        gate._load_locked(repair_work=True)
    assert not (installation.path/'work.json').exists()
    import json
    installation.write('work.json', json.loads(work))
    (installation.path/'admission.json').write_bytes(original)


@pytest.mark.asyncio
async def test_sdk_cancellation_retains_actual_effect_until_completion(installation, serving):
    import threading
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    core = serving[0]
    entered, released = threading.Event(), threading.Event()
    def actual_put():
        entered.set()
        assert released.wait(5)
    ticket = gate.admit('core', core.owner_id, 'space-a', 'mutation')
    future = asyncio.get_running_loop().run_in_executor(None, actual_put)
    gate.own(ticket, future)
    await asyncio.to_thread(entered.wait, 2)
    async def caller():
        return await asyncio.shield(future)
    task = asyncio.create_task(caller())
    await asyncio.sleep(0)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    gate.finish(ticket)
    op = str(uuid4())
    assert gate.pause(op, ['space-a'], 'all')['state'] == 'all_write_draining'
    released.set()
    await future
    await asyncio.sleep(0)
    assert gate.status(op)['state'] == 'read_only'
    gate.resume(op)


@pytest.mark.asyncio
async def test_real_storage_sdk_dispatch_cannot_bypass_pause(installation, installed_calls):
    """Unlike the gate-only oracle, execute the actual Core storage seam."""
    import threading
    from live_mem.core.storage import StorageService
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    entered, released = threading.Event(), threading.Event()
    effects = []
    class Client:
        def put_object(self, **kwargs):
            entered.set()
            assert released.wait(5)
            effects.append(kwargs['Body'])
        def close(self):
            effects.append('closed')
    storage = StorageService.__new__(StorageService)
    storage._client_data = storage._client_meta = Client()
    caller = asyncio.create_task(storage._run(storage._client_data.put_object, Key='space-a/live/note', Body=b'exact'))
    await asyncio.to_thread(entered.wait, 2)
    op = str(uuid4())
    assert gate.pause(op, ['space-a'], 'all')['state'] == 'all_write_draining'
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    with pytest.raises(MaintenanceError, match='maintenance_paused'):
        await storage._run(storage._client_data.put_object, Key='space-a/live/late', Body=b'late')
    assert effects == []
    released.set()
    await asyncio.gather(*storage._legacy_calls.pending)
    await asyncio.sleep(0)
    assert effects == [b'exact']
    assert gate.status(op)['state'] == 'read_only'
    # Selective pause left the actual read-serving client open.
    gate.resume(op)
    await storage.close_legacy_io()
    assert effects == [b'exact', 'closed']


@pytest.mark.asyncio
async def test_real_graph_coordinator_and_hidden_write_do_not_bypass(installation, installed_calls):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance, operation
    from hivemind_inference.maintenance import MaintenanceError
    from mcp_memory.core.maintenance import MaintenanceCoordinator
    gate = SelectiveMaintenance(installation)
    coordinator = MaintenanceCoordinator()
    op = str(uuid4())
    gate.pause(op, ['long-a'], 'all')
    async with operation('graph', 'long-a', 'read'):
        with pytest.raises(MaintenanceError, match='maintenance_paused'):
            async with coordinator.ordinary('long-a'):
                pytest.fail('read-side mutation reached its effect')
    async with coordinator.ordinary('long-b'):
        pass
    assert gate.status(op)['state'] == 'read_only'
    gate.resume(op)


@pytest.mark.asyncio
async def test_short_registry_sdk_effect_remains_short_until_final_freeze(installation, installed_calls):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance, operation
    from hivemind_inference.owned_calls import OwnedCalls
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    op = str(uuid4())
    gate.pause(op, ['space-a'], 'background')
    seen = []
    def put_object(**kw):
        seen.append(kw['Key'])
    async with operation('core', 'space-a', 'short'):
        await OwnedCalls(role='core').call(put_object, Key='_system/tokens.json')
    assert seen == ['_system/tokens.json']
    gate.pause(op, ['space-a'], 'all')
    with pytest.raises(MaintenanceError, match='maintenance_paused'):
        async with operation('core', 'space-a', 'short'):
            pytest.fail('SHORT root crossed the final freeze')
    # A different space's logical write may still update the shared registry.
    async with operation('core', 'space-b', 'short'):
        await OwnedCalls(role='core').call(put_object, Key='_system/tokens.json')
    gate.resume(op)


def test_unstarted_participant_cannot_certify_a_quiescent_deployment(installation):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    assert gate.status()['producer_coverage'] == 'unverified'
    assert gate.status()['state'] == 'recovery_required'
    with pytest.raises(MaintenanceError, match='maintenance_unclean'):
        gate.pause(str(uuid4()), ['space-a'], 'all')
    assert gate.status()['operations'] == []


@pytest.mark.asyncio
async def test_read_side_effect_promotion_stays_owned_across_sdk_gap(installation, installed_calls):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance, operation
    from hivemind_inference.owned_calls import OwnedCalls
    gate = SelectiveMaintenance(installation)
    calls = OwnedCalls(role='core')
    effects = []
    def put_object(**kw):
        effects.append(kw['Body'])
    op = str(uuid4())
    async with operation('core', 'space-a', 'read'):
        await calls.call(put_object, Key='space-a/cache/first', Body='first')
        await asyncio.sleep(0)
        # The first SDK future already completed, but the root has been
        # promoted: a controller cannot mistake this inter-write gap for idle.
        assert gate.pause(op, ['space-a'], 'all')['state'] == 'all_write_draining'
        await calls.call(put_object, Key='space-a/cache/second', Body='second')
    await asyncio.sleep(0)
    assert effects == ['first', 'second']
    assert gate.status(op)['capture_ready'] is True
    gate.resume(op)
    # A handler error after successful SDK settlement is not an unknown
    # remote effect, even when the original read was promoted.
    with pytest.raises(RuntimeError, match='injected partial operation'):
        async with operation('core', 'space-a', 'read'):
            await calls.call(put_object, Key='space-a/cache/partial', Body='partial')
            raise RuntimeError('injected partial operation')
    failed = str(uuid4())
    assert gate.pause(failed, ['space-a'], 'all')['capture_ready'] is True
    assert gate.status(failed)['unknown'] == 0
    gate.resume(failed)


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['closed_at_dispatch', 'foreign_binding'])
async def test_exact_effect_outliving_its_dispatching_handle_is_owned_by_the_live_root(installation, installed_calls, case):
    """#1505: a lane item returns an unawaited put handle, then closes its ticket.

    The worker admits the effect only afterwards. A one-worker executor forces
    that order. The root, not the closed handle, decides admission.
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    from live_mem.core.storage import StorageService
    from hivemind_inference.selective_maintenance import SelectiveMaintenance, CURRENT, Ticket
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    loop = asyncio.get_running_loop()
    pool = ThreadPoolExecutor(max_workers=1)
    loop.set_default_executor(pool)
    hold, held, entered, released = (threading.Event() for _ in range(4))
    effects = []
    def put():
        entered.set()
        assert released.wait(5)
        effects.append('space-a/live/note')
    async def until(event):
        # Never through to_thread: the only worker is the one being held.
        for _ in range(500):
            if event.is_set():
                return True
            await asyncio.sleep(0.01)
        return False
    storage = StorageService.__new__(StorageService)
    storage._exact_closing = False
    storage._exact_pending = set()
    blocker = loop.run_in_executor(None, lambda: (held.set(), hold.wait(5)))
    assert await until(held)
    root = gate.admit('core', installed_calls[0].owner_id, 'space-a', 'mutation')
    token = CURRENT.set(root)
    try:
        # #1731: the registry-lane dispatch cases (root_live, sealed, root_released)
        # went with the ledger lane; the handle cases below need no lane.
        if case == 'foreign_binding':
            handle = Ticket(SimpleNamespace(installation=SimpleNamespace(binding='f'*64)),
                            root.identifier, 'mutation', 'space-a')
        else:
            handle = gate.retain(root)
            gate.finish(handle)
        # admit itself still refuses this handle; only dispatch may resolve it.
        with pytest.raises(MaintenanceError, match='^maintenance_binding$'):
            gate.admit('core', installed_calls[0].owner_id, 'space-a', 'mutation', parent=handle)
        CURRENT.set(handle)
        future = storage._submit_exact(put, mutation_key='space-a/live/note')
        # Open at dispatch, closed before its worker admits the effect.
        handle.closed = True
        hold.set()
        await blocker
        with pytest.raises(MaintenanceError, match='^maintenance_binding$'):
            await future
        assert effects == [] and not entered.is_set()
    finally:
        installed_calls[0].sealed = False
        CURRENT.reset(token)
        hold.set(); released.set()
        if not root.closed:
            gate.finish(root)
        pool.shutdown(wait=True)
    op = str(uuid4())
    assert gate.pause(op, ['space-a'], 'all')['capture_ready'] is True
    assert gate.status(op)['unknown'] == 0
    gate.resume(op)


def test_admitted_work_is_visible_to_a_different_controller_process(installation):
    import subprocess
    import sys
    from hivemind_inference.maintenance import ServingOwner
    from hivemind_inference.process_window import ProcessWindowGate
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    graph = ServingOwner(installation, 'graph', ProcessWindowGate(service='graph').new_window())
    graph.claim()
    code = '''import sys
from hivemind_inference.maintenance import Installation, ServingOwner
from hivemind_inference.process_window import ProcessWindowGate
from hivemind_inference.selective_maintenance import SelectiveMaintenance
i=Installation(sys.argv[1])
owner=ServingOwner(i,'core',ProcessWindowGate(service='core').new_window())
owner.claim()
gate=SelectiveMaintenance(i)
root=gate.admit('core',owner.owner_id,'space-a','mutation')
print('ADMITTED',flush=True)
assert sys.stdin.readline().strip()=='finish'
child=gate.admit('core',owner.owner_id,'space-a','mutation',parent=root)
gate.finish(root)
gate.finish(child)
owner.release()
i.close()
'''
    process = subprocess.Popen([sys.executable, '-c', code, str(installation.path.parent/'config.json')],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    gate = SelectiveMaintenance(installation)
    try:
        import select
        assert select.select([process.stdout], [], [], 5)[0], 'child admission did not become ready'
        assert process.stdout.readline().strip() == 'ADMITTED'
        op = str(uuid4())
        assert gate.pause(op, ['space-a'], 'all')['state'] == 'all_write_draining'
        output, errors = process.communicate('finish\n', timeout=10)
        assert process.returncode == 0, errors
        # The process closed cleanly; the control plane knows its absence.
        row = gate.status(op)
        assert row['state'] == 'read_only' and row['pending'] == row['unknown'] == 0
        assert row['capture_ready'] is False and row['reads_available'] is False
        gate.resume(op)
    finally:
        if process.poll() is None:
            process.communicate('finish\n', timeout=10)
        graph.release()


def test_uncertain_counter_write_never_allows_a_second_release(installation, serving, monkeypatch):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    from hivemind_inference.maintenance import MaintenanceError
    gate = SelectiveMaintenance(installation)
    root = gate.admit('core', serving[0].owner_id, 'space-a', 'mutation')
    child = gate.retain(root)
    gate.mark_submitted(root)
    original = installation.write_work
    def uncertain(value):
        original(value)
        raise OSError('injected after-replace reply error')
    with monkeypatch.context() as patch:
        patch.setattr(installation, 'write_work', uncertain)
        with pytest.raises(OSError):
            gate.finish(root)
    assert root.closed is True
    with pytest.raises(MaintenanceError, match='maintenance_binding'):
        gate.finish(root)
    op = str(uuid4())
    assert gate.pause(op, ['space-a'], 'all')['capture_ready'] is False
    assert gate.status(op)['pending'] == 1
    gate.finish(child)
    assert gate.status(op)['capture_ready'] is True
    gate.resume(op)


@pytest.mark.asyncio
async def test_internal_graph_parent_is_authenticated_scoped_and_reset(installation, installed_calls, monkeypatch):
    from types import SimpleNamespace
    from hivemind_inference.selective_maintenance import SelectiveMaintenance, REMOTE_PARENT, PARENT_HEADER, operation
    from mcp_memory.auth.context import bind_mcp_auth
    gate = SelectiveMaintenance(installation)
    root = gate.admit('core', installed_calls[0].owner_id, 'space-a', 'mutation')
    op = str(uuid4())
    gate.pause(op, ['space-a', 'long-a'], 'all')
    header = [(PARENT_HEADER.lower().encode(), root.identifier.encode()), (b'authorization', b'Bearer test-internal')]
    identity_hash = 'hivemind:sha256:' + 'a' * 64
    class Validator:
        async def validate_token(self, raw, *, internal_only):
            assert raw == 'test-internal' and internal_only is True
            return SimpleNamespace(token_hash=identity_hash)
    monkeypatch.setattr('mcp_memory.auth.s3_token_validator.get_s3_token_validator', lambda: Validator())
    calls = []
    async def following(context):
        async with operation('graph', 'long-a', 'mutation'):
            calls.append(REMOTE_PARENT.get())
        return {'accepted': True}
    def context(auth):
        return SimpleNamespace(request=SimpleNamespace(scope={'auth': auth, 'headers': header}),
                               method='tools/call', params={'name': 'memory_update'})
    result = await bind_mcp_auth(context({'type': 'token', 'client_name': 'ordinary-agent'}), following)
    assert result['isError'] is True and calls == []
    result = await bind_mcp_auth(context({'type': 'token', 'client_name': 'internal-long'}), following)
    assert result['isError'] is True and calls == []
    result = await bind_mcp_auth(context({'type': 'token', 'client_name': 'internal-long', 'token_hash': identity_hash}), following)
    assert result == {'accepted': True} and calls == [root.identifier]
    duplicate = context({'type': 'token', 'client_name': 'internal-long', 'token_hash': identity_hash})
    duplicate.request.scope['headers'] = header + header
    result = await bind_mcp_auth(duplicate, following)
    assert result['isError'] is True and calls == [root.identifier]
    assert REMOTE_PARENT.get() is None
    gate.finish(root)
    assert gate.status(op)['capture_ready'] is True
    gate.resume(op)


def test_bridge_never_forwards_parent_capability_to_external_long(installation, serving, monkeypatch):
    from types import SimpleNamespace
    from hivemind_inference.selective_maintenance import SelectiveMaintenance, CURRENT, PARENT_HEADER
    from live_mem.core import graph_bridge
    gate = SelectiveMaintenance(installation)
    root = gate.admit('core', serving[0].owner_id, 'space-a', 'mutation')
    monkeypatch.setattr(graph_bridge, 'get_settings', lambda: SimpleNamespace(long_embedded_url='http://embedded/mcp'))
    monkeypatch.setattr(graph_bridge, 'resolve_embedded_token', lambda *a, **k: 'test-embedded-transport')
    context = CURRENT.set(root)
    try:
        embedded = graph_bridge.GraphMemoryClient('http://embedded', 'test-embedded-transport')
        external = graph_bridge.GraphMemoryClient('https://external.invalid', 'test-external-transport')
        assert embedded._headers[PARENT_HEADER] == root.identifier
        assert PARENT_HEADER not in external._headers
    finally:
        CURRENT.reset(context)
        gate.finish(root)


@pytest.mark.asyncio
async def test_exact_condition_refusal_does_not_fabricate_unknown_effect(installation, serving):
    from live_mem.core.exact_io import ExactStorageIOError
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    root = gate.admit('core', serving[0].owner_id, 'space-a', 'mutation')
    async def conditional_write():
        raise ExactStorageIOError('exact_io_condition_failed')
    future = asyncio.create_task(conditional_write())
    gate.own(root, future)
    with pytest.raises(ExactStorageIOError):
        await future
    await asyncio.sleep(0)
    gate.finish(root)
    op = str(uuid4())
    assert gate.pause(op, ['space-a'], 'all')['capture_ready'] is True
    gate.resume(op)


@pytest.mark.asyncio
async def test_startup_retains_the_whole_factory_and_has_no_immortal_bypass(installation):
    from hivemind_inference.maintenance import ServingOwner, MaintenanceError
    from hivemind_inference.process_window import ProcessWindowGate
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    core = ServingOwner(installation, 'core', ProcessWindowGate(service='core').new_window())
    graph = ServingOwner(installation, 'graph', ProcessWindowGate(service='graph').new_window())
    # Unit exercise of the real factory-only branch. Actual ASGI readiness and
    # authenticated reads are covered by test_auth_coordinated_maintenance.
    core._root_factory = ('installed-test', (), None)
    core.claim(); graph.claim()
    gate = SelectiveMaintenance(installation)
    try:
        op = str(uuid4())
        assert gate.pause(op, ['space-a'], 'all')['state'] == 'all_write_draining'
        admitted = gate.admit('core', core.owner_id, 'space-a', 'mutation', parent=core.startup_ticket)
        core.ready()
        with pytest.raises(MaintenanceError, match='maintenance_paused'):
            gate.admit('core', core.owner_id, 'space-a', 'mutation')
        assert gate.status(op)['pending'] == 1
        gate.finish(admitted)
        assert gate.status(op)['capture_ready'] is True
        gate.resume(op)
    finally:
        core.release(); graph.release()


@pytest.mark.asyncio
async def test_detached_short_job_keeps_the_gap_between_actual_writes_owned(installation, installed_calls):
    """Whole-job ownership, beyond the existing cancelled single-SDK oracle."""
    from hivemind_inference.selective_maintenance import SelectiveMaintenance, spawn_owned
    from hivemind_inference.maintenance import MaintenanceError
    from live_mem.core.storage import StorageService
    gate = SelectiveMaintenance(installation)
    first, proceed = asyncio.Event(), asyncio.Event()
    effects = []
    class Client:
        def put_object(self, **kwargs):
            effects.append(kwargs['Body'])
        def close(self):
            pass
    storage = StorageService.__new__(StorageService)
    storage._client_data = storage._client_meta = Client()
    async def commit():
        await storage._run(storage._client_data.put_object, Key='space-a/live/first', Body=b'first')
        first.set()
        await proceed.wait()
        await storage._run(storage._client_data.put_object, Key='space-a/live/second', Body=b'second')
    background = str(uuid4())
    gate.pause(background, ['space-a'], 'background')
    worker = spawn_owned(commit(), scope='space-a', kind='short')
    async def wait():
        return await asyncio.shield(worker)
    caller = asyncio.create_task(wait())
    await asyncio.wait_for(first.wait(), 2)
    caller.cancel()
    with pytest.raises(asyncio.CancelledError):
        await caller
    assert not worker.done() and effects == [b'first']
    assert gate.pause(background, ['space-a'], 'all')['state'] == 'all_write_draining'
    with pytest.raises(MaintenanceError, match='maintenance_paused'):
        spawn_owned(commit(), scope='space-a', kind='short')
    assert gate.status(background)['capture_ready'] is False
    proceed.set()
    await worker
    assert effects == [b'first', b'second']
    assert gate.status(background)['capture_ready'] is True
    gate.resume(background)
    await storage.close_legacy_io()


@pytest.mark.asyncio
async def test_normal_serving_survives_unknown_sdk_but_capture_cannot_be_certified(installation, installed_calls):
    from hivemind_inference.selective_maintenance import SelectiveMaintenance, operation
    from hivemind_inference.owned_calls import OwnedCalls
    gate = SelectiveMaintenance(installation)
    def put_object(**kw):
        raise ConnectionError('test-only unknown SDK outcome')
    async with operation('graph', 'space-y', 'read'):
        with pytest.raises(ConnectionError):
            await OwnedCalls(role='graph').call(put_object, Key='space-y/document.txt')
    async with operation('core', 'space-unrelated', 'short'):
        pass
    from hivemind_inference.maintenance import MaintenanceError
    assert gate.status()['unknown'] == 1
    assert installation.document('graph.json')['status'] == 'active'
    # Retired uncertainty must not exhaust normal admission after 128 failures.
    for _ in range(130):
        ticket = gate.admit('core', installed_calls[0].owner_id, 'space-unrelated', 'mutation')
        gate.mark_submitted(ticket)
        gate.finish(ticket, unknown=True)
    async with operation('core', 'space-unrelated', 'read'):
        pass
    op = str(uuid4())
    before = (installation.path/'admission.json').read_bytes()
    with pytest.raises(MaintenanceError, match='maintenance_unclean'):
        gate.pause(op, ['space-unrelated'], 'all')
    assert (installation.path/'admission.json').read_bytes() == before
    assert gate.status()['operations'] == []
    async with operation('core', 'space-unrelated', 'short'):
        pass


@pytest.mark.asyncio
async def test_optional_graph_session_timeout_before_dispatch_does_not_invent_unknown(installation, installed_calls, monkeypatch):
    from contextlib import asynccontextmanager
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core.graph import GraphService
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    graph = GraphService.__new__(GraphService)
    @asynccontextmanager
    async def session():
        yield object()
    graph._session = session
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01):
            async with graph.session():
                await asyncio.sleep(1)
    gate = SelectiveMaintenance(installation)
    assert gate.status()['unknown'] == 0
    class DelayedIndex:
        async def run(self, *args, **kwargs):
            await asyncio.sleep(1)
    @asynccontextmanager
    async def index_session():
        yield DelayedIndex()
    graph._session = index_session
    graph._schema_query_timeout_seconds = 1
    await graph.ensure_document_lookup_index()
    graph._fulltext_index_ready = False
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01):
            await graph.ensure_fulltext_index()
    assert gate.status()['unknown'] == 0
    checked = str(uuid4())
    assert gate.pause(checked, ['space-a'], 'all')['capture_ready'] is True
    gate.resume(checked)
    class FailedCommit:
        async def consume(self):
            raise ConnectionError('test-only unknown Neo4j commit')
    class MutatingSession:
        async def run(self, *args, **kwargs):
            return FailedCommit()
    @asynccontextmanager
    async def mutation_session():
        yield MutatingSession()
    graph._session = mutation_session
    with pytest.raises(ConnectionError):
        async with graph.session() as source:
            result = await source.run('CREATE (n:Document)')
            await result.consume()
    from hivemind_inference.maintenance import MaintenanceError
    with pytest.raises(MaintenanceError, match='maintenance_unclean'):
        gate.pause(str(uuid4()), ['space-a'], 'all')


@pytest.mark.asyncio
async def test_operation_registration_and_settlement_io_run_off_the_event_loop(installation, installed_calls, monkeypatch):
    import threading
    from hivemind_inference.selective_maintenance import operation
    main_thread = threading.get_ident()
    original = installation.file
    seen = []
    def file(name, *args, **kwargs):
        if name == 'control.lock':
            seen.append(threading.get_ident())
            assert threading.get_ident() != main_thread
        return original(name, *args, **kwargs)
    monkeypatch.setattr(installation, 'file', file)
    async with operation('core', 'space-a', 'read'):
        await asyncio.sleep(0)
    assert len(seen) >= 2
    monkeypatch.setattr(installation, 'file', original)


@pytest.mark.asyncio
@pytest.mark.parametrize('lost_work', ['intact', 'empty', 'missing'])
async def test_unclean_owner_keeps_reads_but_never_certifies_capture(installation, monkeypatch, lost_work):
    import os
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    from hivemind_inference.selective_maintenance import operation, SelectiveMaintenance
    old_owners = [m.ServingOwner(installation, role, ProcessWindowGate(service=role+'-old').new_window())
                  for role in ('core', 'graph')]
    for old in old_owners:
        old.claim()
    held = str(uuid4())
    SelectiveMaintenance(installation).pause(held, ['paused-space'], 'all')
    controller_before = (installation.path/'admission.json').read_bytes()
    for old in old_owners:
        for fd in old.leases:
            os.close(fd)
        old.leases.clear(); old.window.release()
    if lost_work == 'empty':
        (installation.path/'work.json').write_bytes(b'')
    elif lost_work == 'missing':
        (installation.path/'work.json').unlink()
    owners = [m.ServingOwner(installation, role, ProcessWindowGate(service=role).new_window())
              for role in ('core', 'graph')]
    for owner in owners:
        owner.claim(); m._FACTORY_OWNERS.add(owner)
    monkeypatch.setenv(m.CONFIG_ENV, 'test-controlled-installation')
    try:
        async with operation('core', 'space-a', 'read'):
            pass
        async with operation('core', 'space-a', 'short'):
            pass
        gate = SelectiveMaintenance(installation)
        import json
        durable = json.loads((installation.path/'admission.json').read_bytes())
        assert durable['controllers'] == json.loads(controller_before)['controllers']
        assert durable['active'] and all(r['unknown'] for r in durable['active'].values())
        assert gate.status(held)['capture_ready'] is False
        # A real cold Graph factory must verify an already initialized schema
        # through reads, rather than replay DDL into the held pause.
        from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
        apply_graph_memory_baseline_env(monkeypatch)
        from mcp_memory.core.graph import GraphService, DocumentSchemaUnavailable
        from hivemind_inference.selective_maintenance import CURRENT
        graph = GraphService.__new__(GraphService)
        graph._doc_constraints_lock = asyncio.Lock()
        graph._doc_constraints_ready = graph._doc_source_normalization_done = graph._doc_migration_marker_ready = False
        checked = []
        async def verify(**kwargs):
            assert CURRENT.get().kind == 'read'
            checked.append(kwargs)
        async def marker():
            assert CURRENT.get().kind == 'read'
            return True
        async def write_forbidden():
            raise AssertionError('schema write during frozen restart')
        graph._verify_node_uniqueness_constraint_locked = verify
        graph._read_document_migration_marker_locked = marker
        graph._ensure_document_migration_marker_constraint_locked = write_forbidden
        await graph.initialize_document_schema()
        assert graph.document_schema_status() == {'status': 'ok', 'ready': True}
        assert [row['label'] for row in checked] == ['HivemindSchemaMigration', 'Document']
        graph._doc_constraints_ready = graph._doc_source_normalization_done = graph._doc_migration_marker_ready = False
        async def missing_marker():
            return False
        graph._read_document_migration_marker_locked = missing_marker
        with pytest.raises(DocumentSchemaUnavailable):
            await graph.initialize_document_schema()
        assert graph.document_schema_status()['ready'] is False
        from hivemind_inference.maintenance import MaintenanceError
        with pytest.raises(MaintenanceError, match='maintenance_unclean'):
            gate.pause(str(uuid4()), ['space-a'], 'all')
        owners[0].release()
        assert installation.document('core.json')['status'] == 'active'
    finally:
        for owner in owners:
            m._FACTORY_OWNERS.discard(owner)
            if owner.role == 'graph':
                owner.release()
            else:
                for fd in owner.leases:
                    os.close(fd)
                owner.leases.clear()
                if owner.window.owns():
                    owner.window.release()


def test_two_processes_read_without_contention_refusals_or_durable_work_flushes(installation):
    import json
    import select
    import subprocess
    import sys
    child = '''import sys, time, json, os
from hivemind_inference.maintenance import Installation, ServingOwner
from hivemind_inference.process_window import ProcessWindowGate
from hivemind_inference.selective_maintenance import SelectiveMaintenance
i=Installation(sys.argv[1]);role=sys.argv[2]
o=ServingOwner(i,role,ProcessWindowGate(service=role).new_window());o.claim()
g=SelectiveMaintenance(i)
# A normal read may not invoke the durable controller writer.
def durable_forbidden(*args):raise AssertionError('read fsync path')
g._commit=durable_forbidden
print('READY',flush=True);sys.stdin.readline()
original_fsync=os.fsync
os.fsync=durable_forbidden
start=time.perf_counter()
for _ in range(200):g.finish(g.admit(role,o.owner_id,'space-a','read'))
print(json.dumps(dict(role=role,count=200,seconds=time.perf_counter()-start)),flush=True)
os.fsync=original_fsync
sys.stdin.readline();o.release();i.close()
'''
    processes = []
    results = []
    try:
        for role in ('core', 'graph'):
            process = subprocess.Popen([sys.executable, '-c', child,
                str(installation.path.parent/'config.json'), role], stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            processes.append(process)
            assert select.select([process.stdout], [], [], 8)[0]
            assert process.stdout.readline().strip() == 'READY'
        for process in processes:
            process.stdin.write('go\n'); process.stdin.flush()
        for process in processes:
            assert select.select([process.stdout], [], [], 12)[0]
            results.append(json.loads(process.stdout.readline()))
        assert [r['count'] for r in results] == [200, 200]
        print('Core/Graph concurrent read latency measurement:', results)
    finally:
        for process in processes:
            out, errors = process.communicate('end\n', timeout=15)
            assert process.returncode == 0, errors


@pytest.mark.asyncio
async def test_qdrant_incomplete_ack_remains_unknown_without_disabling_reads(installation, installed_calls, monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core.vector_store import VectorStoreService, EmbeddingCollectionUnavailable
    from hivemind_inference.selective_maintenance import operation, SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    async with operation('graph', 'long-a', 'mutation'):
        assert VectorStoreService._source_effect(lambda: True) is True
    with pytest.raises(EmbeddingCollectionUnavailable):
        async with operation('graph', 'long-a', 'mutation'):
            VectorStoreService._source_effect(lambda: False)
    async with operation('graph', 'long-a', 'read'):
        pass
    from hivemind_inference.maintenance import MaintenanceError
    with pytest.raises(MaintenanceError, match='maintenance_unclean'):
        gate.pause(str(uuid4()), ['long-a'], 'all')


@pytest.mark.asyncio
async def test_failed_graph_health_probe_does_not_poison_memory_or_client_close(installation, installed_calls, monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core.storage import StorageService
    from hivemind_inference.selective_maintenance import operation, SelectiveMaintenance
    class Client:
        def put_object(self, **kwargs):
            assert kwargs['Key'] == '_health_check/test.txt'
            raise ConnectionError('test-only health probe outage')
        def close(self):
            pass
    storage = StorageService.__new__(StorageService)
    storage._client_v2 = storage._client_v4 = Client()
    storage._bucket, storage._endpoint_url = 'test', 'https://storage.invalid'
    async with operation('graph', '*', 'read'):
        with pytest.raises(ConnectionError):
            await storage.test_connection()
    gate = SelectiveMaintenance(installation)
    assert gate.status()['unknown'] == 0
    op = str(uuid4())
    assert gate.pause(op, ['space-a'], 'all')['capture_ready'] is True
    async with operation('graph', '*', 'read'):
        from hivemind_inference.maintenance import MaintenanceError
        with pytest.raises(MaintenanceError, match='maintenance_paused'):
            await storage.test_connection()
    assert gate.status(op)['capture_ready'] is True
    gate.resume(op)
    with pytest.raises(MaintenanceError, match='maintenance_input'):
        await storage._dispatch(storage._client_v2.put_object, Key='space-a/data', _memory_effect=False)
    await storage.close()


def test_scoped_unknown_survives_clean_restart_without_globalizing(installation):
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    def owner(role):
        value = m.ServingOwner(installation, role, ProcessWindowGate(service=role).new_window())
        value.claim()
        return value
    core, graph = owner('core'), owner('graph')
    try:
        t = gate.admit('core', core.owner_id, 'space-y', 'mutation')
        gate.mark_submitted(t); gate.finish(t, unknown=True)
        core.release()
        assert installation.document('core.json')['status'] == 'clean'
        graph.release()
        # Retired uncertainty is durable independently of the volatile file.
        (installation.path/'work.json').unlink()
        core, graph = owner('core'), owner('graph')
        unrelated = str(uuid4())
        assert gate.pause(unrelated, ['space-x'], 'all')['capture_ready'] is True
        gate.resume(unrelated)
        with pytest.raises(m.MaintenanceError, match='maintenance_unclean'):
            gate.pause(str(uuid4()), ['space-y'], 'all')
        core.release(); graph.release()
        session = installation.maintenance(str(uuid4()))
        try:
            with pytest.raises(m.MaintenanceError, match='maintenance_unclean'):
                session.acquire()
        finally:
            session.close()
    finally:
        import os
        for value in (core, graph):
            for fd in value.leases:
                os.close(fd)
            value.leases.clear()
            if value.window.owns():
                value.window.release()


@pytest.mark.parametrize('lost_work', [False, True])
def test_operator_recovery_is_stopped_bound_audited_and_preserves_pause(installation, monkeypatch, lost_work):
    import os
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    owners = [m.ServingOwner(installation, role, ProcessWindowGate(service=role).new_window())
              for role in ('core', 'graph')]
    for value in owners:
        value.claim()
    op = str(uuid4())
    assert gate.pause(op, ['paused-space'], 'all')['capture_ready']
    with pytest.raises(m.MaintenanceError, match='maintenance_pending'):
        gate.recovery_inventory()
    for value in owners:
        for fd in value.leases:
            os.close(fd)
        value.leases.clear(); value.window.release()
    if lost_work:
        (installation.path/'work.json').unlink()
    before = (installation.path/'admission.json').read_bytes()
    inventory = gate.recovery_inventory()
    evidence = dict(version=1, inventory_sha256=inventory['inventory_sha256'],
                    verified_repaired=True, evidence='Independent backend repair verified; incident TEST-1419')
    recovery = str(uuid4())
    for changes in ({'inventory_sha256': '0'*64}, {'verified_repaired': False}, {'evidence': ''}, {'extra': True}):
        with pytest.raises(m.MaintenanceError):
            gate.recover(recovery, dict(evidence, **changes))
        assert (installation.path/'admission.json').read_bytes() == before
        assert not (installation.path/('recovery-'+recovery+'.json')).exists()
    write = installation.write
    def failing_audit(name, value):
        if name.startswith('recovery-'):
            raise OSError('test-only audit failure')
        return write(name, value)
    monkeypatch.setattr(installation, 'write', failing_audit)
    with pytest.raises(OSError):
        gate.recover(recovery, evidence)
    assert (installation.path/'admission.json').read_bytes() == before
    monkeypatch.setattr(installation, 'write', write)
    assert gate.recover(recovery, evidence)['state'] == 'recovered_restart_required'
    import json
    audit = json.loads((installation.path/('recovery-'+recovery+'.json')).read_bytes())
    assert audit['inventory_sha256'] == inventory['inventory_sha256']
    assert audit['evidence'] == evidence['evidence']
    assert audit['before']['controllers'][op] == {'scopes': ['paused-space'], 'mode': 'all'}
    assert (installation.path/'admission.json').read_bytes() == before
    assert all(installation.document(role+'.json')['status'] == 'unused' for role in ('core', 'graph'))
    assert not gate.status(op)['capture_ready']
    with pytest.raises(m.MaintenanceError):
        gate.recover(recovery, evidence)
    # A changed state cannot be adjudicated with the old evidence or a new UUID.
    with pytest.raises(m.MaintenanceError, match='maintenance_conflict'):
        gate.recover(str(uuid4()), evidence)
    restarted = [m.ServingOwner(installation, role, ProcessWindowGate(service=role+'-new').new_window())
                 for role in ('core', 'graph')]
    try:
        for value in restarted:
            value.claim()
        assert gate.status(op)['capture_ready']
        with pytest.raises(m.MaintenanceError, match='maintenance_paused'):
            gate.admit('core', restarted[0].owner_id, 'paused-space', 'short')
        with pytest.raises(m.MaintenanceError):
            gate.resume(recovery)
        gate.resume(op)
        ticket = gate.admit('core', restarted[0].owner_id, 'paused-space', 'short')
        gate.finish(ticket)
    finally:
        for value in restarted:
            if value.window.owns():
                value.release()


def test_interrupted_operator_recovery_never_forges_a_clean_receipt(installation, monkeypatch):
    from hivemind_inference import maintenance as m
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    # Stopped unclean roles and an existing frozen scope, as in the process-death oracle.
    for role in ('core', 'graph'):
        installation.write(role+'.json', installation.role_record(role, str(uuid4()), 'active'))
    operation = str(uuid4())
    installation.write('admission.json', dict(version=1, controllers={operation: dict(scopes=['space-a'], mode='all')}, active={}))
    inventory = gate.recovery_inventory()
    evidence = dict(version=1, inventory_sha256=inventory['inventory_sha256'],
                    verified_repaired=True, evidence='Independent repair verified; TEST-1419 interrupted apply')
    decision = str(uuid4())
    write = installation.write
    def fail_last_role(name, value):
        if name == 'graph.json':
            raise OSError('test-only crash before last role reset')
        return write(name, value)
    monkeypatch.setattr(installation, 'write', fail_last_role)
    with pytest.raises(OSError):
        gate.recover(decision, evidence)
    monkeypatch.setattr(installation, 'write', write)
    assert (installation.path/('recovery-'+decision+'.json')).exists()
    assert installation.document('core.json')['status'] == 'unused'
    assert installation.document('graph.json')['status'] == 'active'
    assert gate.status(operation)['capture_ready'] is False
    with pytest.raises(m.MaintenanceError):
        gate.resume(operation)
    with pytest.raises(m.MaintenanceError):
        gate.recover(decision, evidence)
    # A fresh explicit inventory/attestation can settle the remaining stopped
    # state. The prior decision and its audit never get overwritten/replayed.
    current = gate.recovery_inventory()
    gate.recover(str(uuid4()), dict(evidence, inventory_sha256=current['inventory_sha256']))
    assert all(installation.document(r+'.json')['status'] == 'unused' for r in ('core', 'graph'))
    assert not gate.status(operation)['capture_ready']


@pytest.mark.parametrize('corruption', ['controller', 'role', 'pending'])
def test_operator_recovery_never_adjudicates_corrupt_critical_records(installation, corruption):
    from hivemind_inference import maintenance as m
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    installation.write('core.json', installation.role_record('core', str(uuid4()), 'active'))
    inventory = gate.recovery_inventory()
    evidence = dict(version=1, inventory_sha256=inventory['inventory_sha256'],
                    verified_repaired=True, evidence='Independent repair verified; TEST critical guard')
    filename = {'controller': 'admission.json', 'role': 'core.json', 'pending': 'admission.pending'}[corruption]
    (installation.path/filename).write_bytes(b'critical state is not valid')
    before = {p.name: p.read_bytes() for p in installation.path.iterdir() if p.is_file()}
    for call in (gate.recovery_inventory, lambda: gate.recover(str(uuid4()), evidence)):
        with pytest.raises(m.MaintenanceError):
            call()
        assert {p.name: p.read_bytes() for p in installation.path.iterdir() if p.is_file()} == before


def test_refused_offline_request_can_be_adjudicated_but_acquired_operation_cannot(installation):
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    # A refused request on never-started roles must also have a supported exit;
    # no clean role receipt or source effect is invented by that adjudication.
    unstarted = installation.maintenance(str(uuid4()))
    with pytest.raises(m.MaintenanceError, match='maintenance_unclean'):
        unstarted.acquire()
    first = gate.recovery_inventory()
    gate.recover(str(uuid4()), dict(version=1, inventory_sha256=first['inventory_sha256'],
        verified_repaired=True, evidence='Independent verification; TEST-1419 roles never started'))
    unstarted.close()
    assert all(installation.document(r+'.json')['status'] == 'unused' for r in ('core','graph'))
    owners = [m.ServingOwner(installation, r, ProcessWindowGate(service=r).new_window()) for r in ('core','graph')]
    for owner in owners:
        owner.claim()
    # Exercise the race too: request closes normal ingress, THEN an admitted
    # mutation becomes uncertain during drain and the clean processes stop.
    ticket = gate.admit('core', owners[0].owner_id, 'space-y', 'mutation')
    gate.mark_submitted(ticket)
    session = installation.maintenance(str(uuid4()))
    gate.finish(ticket, unknown=True)
    for owner in owners:
        owner.release()
    with pytest.raises(m.MaintenanceError, match='maintenance_unclean'):
        session.acquire()
    inventory = gate.recovery_inventory()
    evidence = dict(version=1, inventory_sha256=inventory['inventory_sha256'], verified_repaired=True,
                    evidence='Independent repair verified; TEST-1419 refused offline request')
    lifecycle = installation.document('state.json')
    installation.write('state.json', dict(status='serving', preparation_id=None))
    with pytest.raises(m.MaintenanceError, match='maintenance_conflict'):
        gate.recover(str(uuid4()), evidence)
    installation.write('state.json', lifecycle)
    gate.recover(str(uuid4()), evidence)
    assert installation.document('state.json') == dict(status='serving', preparation_id=None, binding=installation.binding)
    restarted = [m.ServingOwner(installation, r, ProcessWindowGate(service=r+'-new').new_window()) for r in ('core','graph')]
    try:
        for owner in restarted:
            owner.claim()
        operation = str(uuid4())
        assert gate.pause(operation, ['space-y'], 'all')['capture_ready']
        gate.resume(operation)
    finally:
        for owner in restarted:
            owner.release()
    acquired = installation.maintenance(str(uuid4()))
    acquired.acquire(); acquired.close()
    # After exclusive offline work could have started, selective recovery must
    # never abandon its own recovery/authority protocol, even after CLI death.
    with pytest.raises(m.MaintenanceError, match='maintenance_closed'):
        gate.recovery_inventory()
    with pytest.raises(m.MaintenanceError):
        gate.recover(str(uuid4()), evidence)
    acquired.acquire(); acquired.reopen('legacy'); acquired.close()
    before = (installation.path/'state.json').read_bytes()
    with pytest.raises(m.MaintenanceError, match='maintenance_conflict'):
        installation.maintenance(acquired.preparation_id)
    assert (installation.path/'state.json').read_bytes() == before
    session.close()


def test_uncertainty_only_durable_write_death_is_recoverable_without_controller_marker(installation, monkeypatch):
    import os
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    core = m.ServingOwner(installation, 'core', ProcessWindowGate(service='core').new_window())
    core.claim()
    write = installation.write
    def die_before_control_replace(name, value):
        if name == 'admission.json':
            raise OSError('test-only interrupted durable uncertainty write')
        return write(name, value)
    monkeypatch.setattr(installation, 'write', die_before_control_replace)
    # A plain clean shutdown must not even enter the controller writer.
    core.release()
    assert not (installation.path/'admission.pending').exists()
    core.claim()
    ticket = gate.admit('core', core.owner_id, 'space-y', 'mutation')
    gate.mark_submitted(ticket)
    with pytest.raises(OSError):
        gate.finish(ticket, unknown=True)
    # Model process death, leaving ACTIVE as the durable boundary.
    for fd in core.leases:
        os.close(fd)
    core.leases.clear(); core.window.release()
    assert not (installation.path/'admission.pending').exists()
    # Inherited global uncertainty uses the same idempotent write, not the
    # controller transaction marker. Death there must not create another trap.
    core = m.ServingOwner(installation, 'core', ProcessWindowGate(service='core-new').new_window())
    with pytest.raises(OSError):
        core.claim()
    assert not (installation.path/'admission.pending').exists()
    monkeypatch.setattr(installation, 'write', write)
    inventory = gate.recovery_inventory()
    evidence = dict(version=1, inventory_sha256=inventory['inventory_sha256'], verified_repaired=True,
                    evidence='Independent repair verified; TEST-1419 uncertainty write death')
    gate.recover(str(uuid4()), evidence)
    core.claim(); core.release()
    assert installation.document('core.json')['status'] == 'clean'


def test_clean_process_receipt_requires_positive_durability_for_retired_unknown(installation, monkeypatch):
    import os
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    from hivemind_inference.selective_maintenance import SelectiveMaintenance
    gate = SelectiveMaintenance(installation)
    owner = m.ServingOwner(installation, 'core', ProcessWindowGate(service='core').new_window())
    owner.claim()
    ticket = gate.admit('core', owner.owner_id, 'space-y', 'mutation')
    gate.mark_submitted(ticket); gate.finish(ticket, unknown=True)
    inode = (installation.path/'admission.json').stat().st_ino
    sync = os.fsync
    def failed_sync(fd):
        if os.fstat(fd).st_ino == inode:
            raise OSError('test-only uncertain durability of retired state')
        return sync(fd)
    monkeypatch.setattr(os, 'fsync', failed_sync)
    try:
        with pytest.raises(OSError):
            owner.release()
        assert installation.document('core.json')['status'] == 'active'
        assert not (installation.path/'admission.pending').exists()
    finally:
        monkeypatch.setattr(os, 'fsync', sync)
        owner.release()
    assert installation.document('core.json')['status'] == 'clean'
    assert gate.status()['unknown'] == 1


def test_strict_acquisition_retry_requires_positive_receipt_flush(installation, monkeypatch):
    import os
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    for role in ('core', 'graph'):
        owner = m.ServingOwner(installation, role, ProcessWindowGate(service=role).new_window())
        owner.claim(); owner.release()
    prep = str(uuid4())
    session = installation.maintenance(prep)
    receipt = installation.path/('maintenance-acquired-'+prep+'.json')
    sync = os.fsync
    def fail_after_replace(fd):
        if receipt.exists():
            raise OSError('test-only acquisition durability remains uncertain')
        return sync(fd)
    monkeypatch.setattr(os, 'fsync', fail_after_replace)
    try:
        with pytest.raises(OSError):
            session.acquire()
        assert receipt.exists() and session.fd is None
        with pytest.raises(OSError):
            session.acquire()
        assert session.fd is None
    finally:
        monkeypatch.setattr(os, 'fsync', sync)
        session.acquire(); session.close()
