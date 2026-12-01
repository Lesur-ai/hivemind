"""PR765 ownership/recovery boundaries; no remote non-effect is inferred."""
import ast
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_auth_coordinated_maintenance import installation
from tests.test_p13_qdrant_backup_identity import (
    BACKUP_ID, MEMORY_ID, _artifact_set, _service, backup_module,
)


@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['delete', 'restore', 'create'])
async def test_backup_mutation_failures_are_owned_and_sealed(backup_module, route):
    from botocore.response import StreamingBody
    from io import BytesIO
    from tests.test_graph_archive_limits import archive_bytes
    service, _, objects = _service(backup_module, artifacts=_artifact_set(), memory_exists=route == 'create')
    events = []
    class Client:
        def get_object(self, **kw):
            data = objects[kw['Key']]
            return {'Body': StreamingBody(BytesIO(data), len(data))}
        def put_object(self, **kw):
            events.append(('put', kw['Key']))
            raise RuntimeError('ambiguous sent write')
        def delete_object(self, **kw):
            events.append(('delete', kw['Key']))
            raise RuntimeError('ambiguous sent delete')
        def close(self):
            events.append(('close', None))
    storage = service._storage
    storage._client = storage._client_v2 = storage._client_v4 = Client()
    if route == 'restore':
        result = await service.restore_from_archive(archive_bytes())
        assert result['s3_documents_uploaded'] == 0
    else:
        with pytest.raises(RuntimeError, match='ambiguous sent'):
            await (service.delete_backup(BACKUP_ID) if route == 'delete'
                   else service.create_backup(MEMORY_ID))
    with pytest.raises(RuntimeError, match='maintenance_storage_unknown'):
        await storage.close()
    assert storage._owned_calls.unknown and events[-1] == ('close', None)
    before = len(events)
    with pytest.raises(FileNotFoundError, match='maintenance_storage_closed'):
        await service.delete_backup(BACKUP_ID)
    assert len(events) == before


OWNER_PROCESS = '''import sys
from hivemind_inference.maintenance import Installation,ServingOwner
from hivemind_inference.process_window import ProcessWindowGate
installation=Installation(sys.argv[1])
owner=ServingOwner(installation,'core',ProcessWindowGate(service='core').new_window())
owner.claim()
print('claimed',flush=True)
command=sys.stdin.readline().strip()
if command=='release':
    owner.release()
installation.close()
'''


def test_fresh_process_serving_preserves_uncertain_receipt_and_exclusion(installation):
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    graph = m.ServingOwner(installation, 'graph', ProcessWindowGate(service='graph').new_window())
    graph.claim(); graph.release()
    config = str(installation.path.parent/'config.json')
    args = [sys.executable, '-u', '-c', OWNER_PROCESS, config]
    old = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    fresh = None
    try:
        assert old.stdout.readline().strip() == 'claimed'
        # A real second process cannot steal either role/deployment lease.
        rejected = subprocess.run(args, input='release\n', capture_output=True, text=True, timeout=30)
        assert rejected.returncode != 0 and 'BlockingIOError' in rejected.stderr
        original = (installation.path/'core.json').read_bytes()
        old.kill(); old.communicate(timeout=30)
        fresh = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        assert fresh.stdout.readline().strip() == 'claimed', fresh.stderr.read()
        assert (installation.path/'core.json').read_bytes() == original
        session = installation.maintenance('b3e8eeba-498f-4cf6-b041-e319e7393384')
        with pytest.raises(m.MaintenanceError, match='maintenance_pending'):
            session.acquire()
        output, error = fresh.communicate('release\n', timeout=30)
        assert fresh.returncode == 0, error
        assert (installation.path/'core.json').read_bytes() == original
        with pytest.raises(m.MaintenanceError, match='maintenance_unclean'):
            session.acquire()
        # No fresh serving process can cross durable maintenance, either.
        denied = subprocess.run(args, input='release\n', capture_output=True, text=True, timeout=30)
        assert denied.returncode != 0 and 'maintenance_closed' in denied.stderr
    finally:
        for process in (old, fresh):
            if process is not None and process.poll() is None:
                process.kill(); process.communicate(timeout=30)


def _owned_sdk_alias_state(scope, value, parents):
    if not isinstance(value, ast.Name):
        return False, False
    bindings = [node for node in ast.walk(scope)
                if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)
                and node.id == value.id]
    def is_owned(binding):
        assignment = parents.get(binding)
        return (isinstance(assignment, ast.Assign)
                and isinstance(assignment.value, ast.Call)
                and isinstance(assignment.value.func, ast.Attribute)
                and assignment.value.func.attr == '_owned_exact_client')
    owned = any(is_owned(binding) for binding in bindings)
    shadowed = any(isinstance(node, ast.arg) and node.arg == value.id
                   for node in ast.walk(scope))
    return owned, owned and (len(bindings) != 1 or shadowed)


@pytest.mark.parametrize(('source', 'expected'), [
    ('def f(self):\n client = self._owned_exact_client()\n client.put_object()', (True, False)),
    ('def f(self):\n client = self._owned_exact_client()\n client = self._client_data\n client.put_object()', (True, True)),
    ('def f(self):\n client = self._owned_exact_client()\n (lambda client: client.put_object())(self._client_data)', (True, True)),
])
def test_owned_sdk_alias_reassignment_and_shadowing_are_unsafe(source, expected):
    tree = ast.parse(source)
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    effect = next(node for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                  and node.attr == 'put_object')
    assert _owned_sdk_alias_state(tree.body[0], effect.value, parents) == expected


def test_direct_sdk_mutation_inventory_is_linked_to_retained_owners():
    root = Path(__file__).resolve().parents[1]
    violations = []
    exact_sites = []
    for folder in ('src/live_mem', 'services/graph-memory/src/mcp_memory'):
        for path in (root/folder).rglob('*.py'):
            tree = ast.parse(path.read_text())
            parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
            for node in ast.walk(tree):
                if not isinstance(node, ast.Attribute) or node.attr not in {
                        'put_object', 'delete_object', 'copy_object', 'delete_objects'}:
                    continue
                # Exact operations bind their owned SDK client to a local name
                # before invoking it from the worker-effect closure.
                scope = node
                while scope in parents and not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    scope = parents[scope]
                owned_alias, ambiguous_alias = _owned_sdk_alias_state(scope, node.value, parents)
                if ambiguous_alias:
                    violations.append((str(path.relative_to(root)), node.lineno))
                    continue
                sdk = any(isinstance(v, ast.Attribute) and v.attr.startswith('_client')
                          for v in ast.walk(node.value)) or any(
                          isinstance(v, ast.Call) and isinstance(v.func, ast.Attribute)
                          and v.func.attr == '_owned_exact_client' for v in ast.walk(node.value)) or owned_alias
                if not sdk:
                    continue  # StorageService wrapper methods are not direct SDK effects.
                parent = parents.get(node)
                if isinstance(parent, ast.Call) and node in parent.args and isinstance(parent.func, ast.Attribute):
                    if parent.func.attr in {'_run', '_dispatch'}:
                        continue
                if isinstance(parent, ast.Call) and parent.func is node:
                    cursor = parent
                    while cursor in parents and not isinstance(cursor, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        cursor = parents[cursor]
                    enclosing = parents.get(cursor)
                    if (isinstance(cursor, ast.FunctionDef) and (cursor.name, node.attr) in {('put','put_object'),('delete','delete_object')}
                            and isinstance(enclosing, ast.FunctionDef)
                            and (cursor.name,enclosing.name) in {('put','_begin_exact_put'),('delete','begin_conditional_delete')}):
                        submit = [n for n in ast.walk(enclosing) if isinstance(n, ast.Call)
                                  and isinstance(n.func, ast.Attribute) and n.func.attr == '_submit_exact'
                                  and any(isinstance(a, ast.Name) and a.id == cursor.name for a in n.args)]
                        if len(submit) == 1:
                            exact_sites.append(str(path.relative_to(root))); continue
                violations.append((str(path.relative_to(root)), node.lineno))
    assert violations == [], f'unowned SDK mutation sites: {violations}'
    assert exact_sites == ['src/live_mem/core/storage.py'] * 2
    exact_tree=ast.parse((root/'src/live_mem/core/storage.py').read_text())
    submit=next(n for n in ast.walk(exact_tree) if isinstance(n,ast.FunctionDef) and n.name=='_submit_exact')
    assert any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='run_in_executor' for n in ast.walk(submit))
    assert any(isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='add'
               and isinstance(n.func.value,ast.Attribute) and n.func.value.attr=='_exact_pending' for n in ast.walk(submit))
    for path, method, owner in [('src/live_mem/core/storage.py', '_run', '_legacy_calls'),
                                ('services/graph-memory/src/mcp_memory/core/storage.py', '_dispatch', '_owned_calls')]:
        tree = ast.parse((root/path).read_text())
        function = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == method)
        assert any(isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr == 'call'
                   and isinstance(n.func.value, ast.Attribute) and n.func.value.attr == owner for n in ast.walk(function))


@pytest.mark.parametrize(('old', 'new'), [
    ('client = self._owned_exact_client()\n                from .job_fence import run_worker_effect\n                run_worker_effect(lambda: client.put_object(',
     'client = self._owned_exact_client()\n                client = self._client_data\n                from .job_fence import run_worker_effect\n                run_worker_effect(lambda: client.put_object('),
    ('run_worker_effect(lambda: client.put_object(',
     'run_worker_effect(lambda client=self._client_data: client.put_object('),
])
def test_sdk_inventory_rejects_ambiguous_owned_client_at_exact_site(tmp_path, monkeypatch, old, new):
    root = Path(__file__).resolve().parents[1]
    storage = tmp_path / 'src/live_mem/core/storage.py'
    storage.parent.mkdir(parents=True)
    (tmp_path / 'services/graph-memory/src/mcp_memory').mkdir(parents=True)
    source = (root / 'src/live_mem/core/storage.py').read_text()
    assert source.count(old) == 1
    storage.write_text(source.replace(old, new))
    monkeypatch.setitem(globals(), '__file__', str(tmp_path / 'tests/test_guard.py'))
    with pytest.raises(AssertionError, match='unowned SDK mutation sites'):
        test_direct_sdk_mutation_inventory_is_linked_to_retained_owners()


@pytest.mark.parametrize('field', ['owner', 'binding'])
def test_uncertain_owner_or_binding_changed_during_serving_refuses_release(installation, field):
    from uuid import uuid4
    original = installation.document('core.json')
    installation.write('core.json', dict(role='core', owner=str(uuid4()), status='active'))
    config = str(installation.path.parent/'config.json')
    process = subprocess.Popen([sys.executable, '-u', '-c', OWNER_PROCESS, config],
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert process.stdout.readline().strip() == 'claimed'
        row = installation.document('core.json')
        row[field] = str(uuid4()) if field == 'owner' else 'b'*64
        (installation.path/'core.json').write_text(json.dumps(row))
        _, error = process.communicate('release\n', timeout=30)
        assert process.returncode != 0
        assert ('maintenance_conflict' if field == 'owner' else 'maintenance_binding') in error
        assert json.loads((installation.path/'core.json').read_bytes())['status'] == 'active'
    finally:
        if process.poll() is None:
            process.kill(); process.communicate(timeout=30)


@pytest.mark.parametrize('native_field', ['auth_runtime_install_file', 'hivemind_auth_core_url',
                                          'hivemind_auth_deployment_id', 'hivemind_auth_transport_token'])
def test_native_maintenance_combination_refuses_before_owner_receipt(installation, monkeypatch, native_field):
    from types import SimpleNamespace
    from hivemind_inference import maintenance as m
    from hivemind_inference.process_window import ProcessWindowGate
    monkeypatch.setenv(m.CONFIG_ENV, str(installation.path.parent/'config.json'))
    settings = SimpleNamespace(s3_endpoint_url='https://storage.invalid', s3_bucket_name='test',
        hivemind_tokens_s3_key='_system/tokens.json', s3_region_name='test',
        s3_signature_mode='sigv4', s3_access_key_id='installed-test-id', **{native_field:'configured'})
    config = dict(installation.config, storage=m.storage_binding(settings),
                  builds=dict(core=m.build_binding(__file__), graph='d'*64))
    (installation.path.parent/'config.json').write_text(json.dumps(config))
    before = (installation.path/'core.json').read_bytes()
    with pytest.raises(m.MaintenanceError, match='maintenance_native_unqualified'):
        m.factory_owner(ProcessWindowGate(service='core').new_window(), 'core', settings, __file__)
    assert (installation.path/'core.json').read_bytes() == before


@pytest.mark.asyncio
async def test_backup_cancelled_read_retains_body_until_transport_close(backup_module):
    from threading import Event
    service, _, _ = _service(backup_module, artifacts=_artifact_set(), memory_exists=False)
    entered, release = Event(), Event()
    events = []
    class Body:
        def read(self):
            entered.set()
            assert release.wait(30), 'test did not release retained READ'
            return b'{"kept":"exact"}'
        def close(self):
            events.append('body-close')
    class Client:
        def get_object(self, **kw):
            return {'Body': Body()}
        def close(self):
            events.append('client-close')
    storage = service._storage
    storage._client = storage._client_v2 = storage._client_v4 = Client()
    caller = asyncio.create_task(service._download_json('manifest.json'))
    closing = None
    try:
        assert await asyncio.to_thread(entered.wait, 10)
        caller.cancel()
        with pytest.raises(asyncio.CancelledError):
            await caller
        assert storage._owned_calls.pending
        closing = asyncio.create_task(storage.close())
        await asyncio.sleep(0)
        assert not closing.done() and not events
        release.set()
        await asyncio.wait_for(asyncio.shield(closing), 30)
        assert events == ['body-close', 'client-close']
        assert not storage._owned_calls.unknown and not storage._owned_calls.pending
    finally:
        release.set()
        await asyncio.gather(caller, return_exceptions=True)
        if closing is not None:
            await asyncio.gather(closing, return_exceptions=True)
        else:
            await storage.close()
