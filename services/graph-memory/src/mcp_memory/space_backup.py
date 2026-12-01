"""Private Core-to-LONG snapshot transport for the installed backup profile."""
from contextlib import AsyncExitStack
from .core.maintenance import MaintenanceAdmissionError
from hivemind_inference import selective_maintenance as sm
from hivemind_inference.maintenance import MaintenanceError, operation_id
from hivemind_inference.space_archive import ArchiveError, canonical, load_json, require, MAX_JSON

PATH = '/internal/space-backup'
# #2962: bound of one capture's hold if Core never releases it (crash, timeout).
CAPTURE_HOLD_SECONDS = 1800


def _parent(gate, scope):
    values = [v for k,v in scope.get('headers', []) if k.lower() == sm.PARENT_HEADER.lower().encode()]
    require(len(values) == 1, 'backup_parent_refused')
    identifier = values[0].decode('ascii'); operation_id(identifier)
    with gate._state() as state:
        row = state['active'].get(identifier)
        require(row is not None and row['role'] == 'core' and row['references'] > 0
                and not row['unknown'], 'backup_parent_refused')
        gate._owner('core', row['owner'])
        require(gate._coverage() == 'verified_live', 'backup_profile_unavailable')
    return identifier


def _capture(gate, operation, memory):
    status = gate.status(operation)
    require(status['capture_ready'] and memory in status['scopes'], 'backup_capture_not_ready')


def restore_ready(gate, operation, parent):
    """Only this already admitted Core root may actuate an EMPTY target cut."""
    operation_id(operation)
    with gate._state() as state:
        controller = state['controllers'].get(operation)
        root = state['active'].get(parent)
        require(controller is not None and controller['mode'] == 'all'
                and controller['scopes'] == ['*'], 'backup_restore_not_ready')
        require(root is not None and root['role'] == 'core' and root['kind'] == 'mutation'
                and '*' in root['scopes'] and root['references'] > 0 and not root['unknown'], 'backup_restore_not_ready')
        require(gate._coverage() == 'verified_live', 'backup_profile_unavailable')
        require(not any(identifier != parent and row['kind'] != 'read'
                        for identifier, row in state['active'].items()), 'backup_restore_not_ready')


async def endpoint(middleware, scope, receive, send):
    """Complete archive transport under the installed or store-backed owner."""
    from .configuration import internal_authorized
    from .auth.native_reader import (configured, get_native_reader, NativeReadRefusal,
                                     BRIDGE_HEADER, LEGACY_HEADER, SESSION_HEADER)
    from .auth.s3_token_validator import get_s3_token_validator
    from .auth.context import current_auth
    from .core.space_snapshot import (export_snapshot, preflight_snapshot, restore_snapshot,
                                      empty_projection_target, empty_memory_target)
    from . import server
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    auth_token = parent_token = None
    workspace = index = None
    started = False
    try:
        headers = scope.get('headers', [])
        authorization = [v for k,v in headers if k.lower() == b'authorization']
        require(scope['method'] == 'POST' and len(authorization) == 1
                and authorization[0].startswith(b'Bearer ')
                and not any(k.lower() in (BRIDGE_HEADER, LEGACY_HEADER, SESSION_HEADER)
                            for k,v in headers), 'backup_transport_refused')
        bearer = authorization[0][7:].decode('utf-8')
        native = configured(middleware._settings)
        validator, reader = (None if native else get_s3_token_validator()), get_native_reader()
        async def authorized():
            try:
                return await internal_authorized(middleware._settings, bearer, reader=reader, validator=validator)
            except NativeReadRefusal:
                return False
        require(await authorized(), 'backup_transport_refused')
        identity = None
        if not native:
            identity = await validator.validate_token(bearer, internal_only=True)
            require(identity is not None and identity.token_hash.startswith('hivemind:sha256:'), 'backup_transport_refused')
        store = native and getattr(reader, 'store', False)
        gate = parent = None
        if not store:
            bound = sm.serving_gate('graph')
            require(bound is not None, 'backup_profile_unavailable')
            gate, _owner = bound
            mode = gate.installation.mode()
            require(native == (mode is not None and mode['mode'] == 'native'), 'backup_profile_unavailable')
            parent = _parent(gate, scope)
        from hivemind_inference.space_archive_files import Workspace, file_io, space
        streamed = [v for k,v in headers if k.lower() == b'x-hivemind-records'] == [b'1']
        input_path = None
        if streamed:
            workspace = Workspace(); input_path = workspace.new()
            # First line is bounded control data, never archive-directed paths.
            control = bytearray(); payload = None
            with input_path.open('wb') as output:
                async for chunk in Request(scope, receive).stream():
                    if payload is None:
                        before, separator, after = chunk.partition(b'\n')
                        require(len(control)+len(before) <= 65536)
                        control.extend(before)
                        if not separator: continue
                        payload = load_json(bytes(control), 65536)
                        chunk = after
                    space(workspace.path, len(chunk))
                    await file_io(output.write, chunk)
            require(payload is not None)
        else:
            body = bytearray()
            async for chunk in Request(scope, receive).stream():
                require(len(chunk) <= MAX_JSON+65536-len(body), 'backup_archive_capacity')
                body.extend(chunk)
            payload = load_json(bytes(body), MAX_JSON+65536)
        require(type(payload) is dict and set(payload) == ({'action', 'memory_id', 'operation_id', 'snapshot'}
                | ({'native'} if store and 'native' in payload else set())))
        action, memory, operation = payload['action'], payload['memory_id'], payload['operation_id']
        require(action in ('export', 'preflight', 'restore', 'export_records', 'preflight_records', 'restore_records',
                           'describe', 'export_objects', 'restore_objects', 'capture_hold', 'capture_release'))
        require(streamed == action.endswith(('_records', '_objects')))
        # #2914: Graph-owned LONG namespace objects exist only on the store path.
        require(store or not action.endswith('_objects'), 'backup_profile_unavailable')
        # #2962: a capture's hold across its requests is store-backed only.
        require(store or action not in ('capture_hold', 'capture_release'), 'backup_profile_unavailable')
        from .core.validators import VALID_MEMORY_ID
        require(type(memory) is str and VALID_MEMORY_ID.fullmatch(memory))
        require(await authorized(), 'backup_transport_refused')
        if store:
            native_context = payload.get('native', payload['snapshot'])
            require(action in ('export_records', 'preflight_records', 'restore_records', 'preflight', 'restore',
                               'export_objects', 'restore_objects', 'capture_hold', 'capture_release')
                    and (action.endswith(('_records', '_objects')) == ('native' not in payload))
                    and type(native_context) is dict
                    and set(native_context) == ({'tenant_id', 'space_id', 'space_created_at'}
                        | (set() if action in ('export_records', 'export_objects', 'capture_hold', 'capture_release')
                           else {'request_sha256'})),
                    'backup_transport_refused')
        async def destination_ready():
            if store:
                proof = await reader.ticket('backup-restore-authorize', dict(native_context,
                    memory_id=memory, operation_id=operation, action=action.removesuffix('_records').removesuffix('_objects')))
                require(proof['decision'] == 'allowed' and proof['memory_ids'] == [memory], 'backup_restore_not_ready')
            else:
                restore_ready(gate, operation, parent)
        capture_mode = {}
        async def capture_ready():
            if store:
                proof = await reader.ticket('backup-authorize', dict(payload['snapshot'],
                    memory_id=memory, operation_id=operation))
                require(proof['decision'] == 'allowed' and proof['memory_ids'] == [memory], 'backup_capture_not_ready')
                # #2971 round 3: Core's verified mode of this very capture.
                capture_mode['auth_mode'] = proof.get('auth_mode')
            else:
                _capture(gate, operation, memory)
        # Native proof carries no agent/token identity. The qualified Core root
        # and the existing archive cut authorize this private recovery path.
        auth_token = current_auth.set(None if native else dict(type='token', client_name=identity.client_name,
            token_hash=identity.token_hash, permissions=identity.permissions, memory_ids=identity.memory_ids))
        parent_token = sm.REMOTE_PARENT.set(parent)
        if action in ('export', 'export_records', 'export_objects', 'capture_hold'):
            require(store or payload['snapshot'] is None)
            await capture_ready()
        elif action in ('restore', 'restore_records', 'restore_objects'):
            await destination_ready()
        elif store and action in ('preflight_records', 'preflight'):
            await destination_ready()
        if action not in ('export', 'export_records', 'preflight_records', 'restore_records',
                          'export_objects', 'restore_objects', 'capture_hold', 'capture_release'):
            require(type(payload['snapshot']) is dict and payload['snapshot'].get('memory_id') == memory)
        if action in ('capture_hold', 'capture_release'):
            # #2962: Core holds each LONG namespace exclusive from before its
            # inventory to after its last export, so a queued ingestion cannot
            # land between two requests of one capture. Acquisition requires an
            # idle ingestion queue for this memory, as maintenance already does.
            from .core.maintenance import get_maintenance_coordinator
            from .core.ingest_queue import get_ingest_queue
            coordinator = get_maintenance_coordinator()
            if action == 'capture_hold':
                queue = get_ingest_queue()
                await coordinator.hold(memory, operation, ttl=CAPTURE_HOLD_SECONDS,
                                       idle_check=lambda: queue.is_idle_for_memory(memory))
            else:
                # A hold that expired or was lost cannot be released: the capture fails.
                require(await coordinator.release(memory, operation), 'backup_capture_not_ready')
            require(await authorized(), 'backup_transport_refused')
            return await JSONResponse(dict(status='ok'), headers={'Cache-Control': 'no-store'})(scope, receive, send)
        # #2962: a local capture exports only under its own continuous hold;
        # a missing, expired or lost hold fails it, never a fresh admission.
        from .core.maintenance import get_maintenance_coordinator
        coordinator = get_maintenance_coordinator()
        # The capture's own backup proof says whether it is local (``off``), on
        # SQLite or S3 alike; storage selection plays no part (#2971 round 3).
        local_capture = (store and action in ('export_records', 'export_objects')
                         and capture_mode.get('auth_mode') == 'off')
        def still_held():
            require(not local_capture or coordinator.held(memory, operation), 'backup_capture_not_ready')
        async with AsyncExitStack() as physical:
            await physical.enter_async_context(sm.operation('graph', memory,
                'mutation' if action in ('restore', 'restore_records', 'restore_objects') else 'read'))
            if local_capture:
                still_held()
            elif store:
                await physical.enter_async_context(coordinator.maintenance(memory))
            graph, vectors, storage = server.get_graph(), server.get_vector_store(), server.get_storage()
            ontology_reader = server._memory_snapshot_ontology if native else server._memory_default_ontology
            async def eligible():
                # Native Core proves a B1-reserved virgin destination; only this
                # memory must be empty. Legacy keeps the empty recovery service.
                if native:
                    await empty_memory_target(graph, vectors, memory)
                else:
                    await empty_projection_target(graph, vectors)
            async def objects_empty():
                # #2914: on Graph's own SQLite store the destination namespace
                # objects are Graph's; Core cannot see them, so Graph proves them absent.
                from .core.storage import SQLiteStorageService
                if store and isinstance(storage, SQLiteStorageService):
                    from .core.space_snapshot_objects import require_empty
                    await file_io(require_empty, storage._store, memory)
            if store and action in ('restore', 'restore_records', 'restore_objects'):
                await eligible()
            if action.endswith('_objects'):
                from .core.space_snapshot_objects import local_store, export_objects, restore_objects
                objects_store = local_store(storage)
                if action == 'export_objects':
                    output_path = workspace.new()
                    await file_io(export_objects, objects_store, memory, output_path)
                    still_held()  # Continuous from before the read to after it.
                    await capture_ready()
                    require(await authorized(), 'backup_transport_refused')
                    await send(dict(type='http.response.start', status=200, headers=[
                        (b'content-type',b'application/octet-stream'),(b'cache-control',b'no-store')]))
                    started = True
                    with output_path.open('rb') as source:
                        while chunk := await file_io(source.read, 1024*1024):
                            await send(dict(type='http.response.body', body=chunk, more_body=True))
                    return await send(dict(type='http.response.body', body=b''))
                await destination_ready()
                response = dict(status='ok', result=dict(objects=await file_io(
                    restore_objects, objects_store, memory, input_path)))
            elif streamed:
                from .core.space_snapshot_records import export_records, LongIndex
                if action == 'export_records':
                    output_path = workspace.new()
                    await export_records(output_path, graph, vectors, storage, memory, ontology_reader)
                    index = LongIndex(output_path, workspace)
                    await file_io(index.validate, expected_memory=memory)
                    still_held()  # Continuous from before the read to after it.
                    await capture_ready()
                    require(await authorized(), 'backup_transport_refused')
                    await send(dict(type='http.response.start', status=200, headers=[
                        (b'content-type',b'application/x-ndjson'),(b'cache-control',b'no-store')]))
                    started = True
                    with output_path.open('rb') as source:
                        while chunk := await file_io(source.read, 1024*1024):
                            await send(dict(type='http.response.body', body=chunk, more_body=True))
                    return await send(dict(type='http.response.body', body=b''))
                index = LongIndex(input_path, workspace)
                await file_io(index.validate, expected_memory=memory)
                if action == 'preflight_records':
                    await eligible(); await objects_empty()
                await index.preflight(graph, vectors)
                if action == 'restore_records':
                    await destination_ready()
                    response = dict(status='ok', result=await index.restore(graph, vectors, storage))
                else:
                    response = dict(status='ok')
            elif action == 'export':
                result = await export_snapshot(graph, vectors, storage, memory, ontology_reader)
                _capture(gate, operation, memory)
                response = dict(status='ok', snapshot=result)
            elif action == 'preflight':
                await eligible(); await objects_empty()
                await preflight_snapshot(payload['snapshot'], graph, vectors, storage)
                response = dict(status='ok')
            elif action == 'describe':
                # Read-only adaptation context for a supplied 1.6 LONG archive:
                # the target's embedding identity and one library catalogue,
                # frozen by Core into the snapshot that preflight then validates.
                request = payload['snapshot']
                require(set(request) == {'memory_id', 'ontology'}
                        and (request['ontology'] is None or type(request['ontology']) is str))
                page = await vectors.export_snapshot_page(memory)
                ontology = None if request['ontology'] is None else await server._library_snapshot_ontology(request['ontology'])
                response = dict(status='ok', identity=page['identity'], ontology=ontology)
            else:
                response = dict(status='ok', result=await restore_snapshot(payload['snapshot'], graph, vectors, storage))
        require(await authorized(), 'backup_transport_refused')
        if store and action != 'export_records':
            await destination_ready()
        data = canonical(response)
        require(len(data) <= MAX_JSON+65536, 'backup_archive_capacity')
        return await JSONResponse(response, headers={'Cache-Control':'no-store'})(scope, receive, send)
    except (ArchiveError, MaintenanceError, MaintenanceAdmissionError):
        if started: raise
        return await middleware._send_error(send, 409, 'backup_snapshot_refused')
    except Exception:
        if started: raise
        return await middleware._send_error(send, 400, 'backup_snapshot_refused')
    finally:
        if index is not None:
            index.close()
        if workspace is not None:
            workspace.close()
        if parent_token is not None:
            sm.REMOTE_PARENT.reset(parent_token)
        if auth_token is not None:
            current_auth.reset(auth_token)
