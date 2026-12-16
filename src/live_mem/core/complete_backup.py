"""Manual, installed-profile space archives. Never protocol recovery authority."""
import asyncio
import base64
import contextvars
from contextlib import AsyncExitStack
from pathlib import Path
import hashlib
from datetime import datetime, timezone
from uuid import uuid4

import httpx

from hivemind_inference import selective_maintenance as sm
from hivemind_inference import maintenance as maintenance
from hivemind_inference.space_archive import (
    ArchiveError, require, canonical, load_json, sha256, encode_archive, decode_archive,
    MAX_ARCHIVE, MAX_EXPANDED, MAX_MEMBER, MAX_MEMBERS, MAX_JSON,
)
from hivemind_inference.space_archive_files import (
    Workspace, file_io, space, chunks, digest, size, small, copy_stream,
    encode_files, decode_files, settled, FORMAT as FILE_FORMAT,
)
# Internal request-local capability; never supplied through JSON/tool arguments.
TRANSFER = contextvars.ContextVar('backup_file_transfer', default=None)

from .storage import get_storage, inventory_object_size
from .memory_id import derive_memory_id, reserved_space_error
from .graph_bridge import GraphBridgeService
from .models import EMBEDDED_TOKEN_SENTINEL
from .core_catalog import catalog_mutation
from ..config import get_settings
import live_mem as _product

__version__ = _product.__version__


def now():
    return datetime.now(timezone.utc).isoformat()


def qualified():
    require(getattr(get_settings(), 'storage_backend', 's3') == 's3', 'backup_profile_unavailable')
    bound = sm.serving_gate('core')
    require(bound is not None, 'backup_profile_unavailable')
    gate, owner_id = bound
    require(gate._coverage() == 'verified_live', 'backup_profile_unavailable')
    owner = next(o for o in maintenance._FACTORY_OWNERS if o.role == 'core' and o.owner_id == owner_id)
    return gate, owner


def authorize(space_id, *, action='write'):
    from ..auth.context import check_access, check_admin_permission, is_browser, get_effective_token_info
    if is_browser(get_effective_token_info()):
        from ..auth.backup_authority import require_authority
        require_authority(space_id, action, operator=True)
        return
    require(not reserved_space_error(space_id), 'backup_namespace_refused')
    for result in (check_access(space_id), check_admin_permission()):
        require(result is None, 'backup_authority_refused')


async def read_object(storage, key, ceiling=MAX_MEMBER, *, workspace=None):
    """Keep bounded streaming body and close inside the actual owned SDK call."""
    def read():
        response = storage._client_data.get_object(Bucket=storage.bucket, Key=key)
        body = response['Body']
        try:
            size = response['ContentLength']
            require(type(size) is int and 0 <= size <= ceiling, 'backup_archive_capacity')
            if workspace is None:
                content = body.read(ceiling+1)
                require(len(content) == size, 'backup_object_changed')
            else:
                content = workspace.new()
                copy_stream(body, content, size, workspace=workspace.path)
                require(not body.read(1), 'backup_object_changed')
            return dict(content=content, content_type=response.get('ContentType', 'application/octet-stream'),
                        metadata=response.get('Metadata', {}))
        finally:
            body.close()
    return await settled(storage._run(read))


def graph_owned_namespaces():
    """#2914: on the SQLite profile Graph's LONG namespaces live in Graph's own store."""
    return getattr(get_settings(), 'storage_backend', 's3') == 'sqlite'


def writable(key, value):
    """The SQLite destination store's own write rule (key, size, content type,
    serialized metadata) for one object, without writing it (#2950 F1).
    No-op on S3."""
    if not graph_owned_namespaces():
        return
    from hivemind_storage.sqlite import StoreError, check_write
    try:
        check_write(key, size(value['content']), value['content_type'], value['metadata'])
    except StoreError as error:
        raise ArchiveError('backup_archive_capacity' if str(error) in ('store_limit', 'store_metadata')
                           else 'backup_archive_invalid') from None


_DROP, _KEEP = object(), object()


def activation_value(header, objects, origin, *, binding=_DROP):
    """The exact ``_meta.json`` a restore activates, built and checked against
    its destination before any effect; the restore writes these bytes (round 3
    F1). ``binding``: the store path drops an archived common binding
    (``_DROP``); the operator path keeps it (``_KEEP``) or sets its native one."""
    from .backup import restored_metadata
    activation = header['space_id']+'/_meta.json'
    metadata = restored_metadata(load_json(small(objects[activation]['content'])), origin)
    if binding is _DROP:
        metadata.pop('common_binding_id', None)
    elif binding is not _KEEP:
        metadata['common_binding_id'] = binding
    value = {**objects[activation], 'content': canonical(metadata)}
    writable(activation, value)
    return value


def require_destination_limits(header, objects):
    """#2914: on SQLite every restored object must fit its destination store.

    Runs during import admission, before any preparation, pause or write, so an
    archive a SQLite deployment cannot hold (an S3 archive, a crafted import)
    refuses with nothing changed instead of failing after its first effect.
    Core writes the ``<space>/`` objects; Graph receives each ``<memory>/``
    namespace framed; both stores are ``hivemind_storage.sqlite`` and apply
    ``check_write`` (#2950 rounds 1 and 2, F1).
    """
    if not graph_owned_namespaces():
        return
    from hivemind_inference.space_archive_frames import admissible
    sid = header['space_id']
    # Graph's own object transport on this profile keeps its count bound (#3762):
    # refuse here, before any target effect, rather than after Core's objects landed.
    for memory in header['namespaces'].values():
        require(sum(1 for key in objects if key.startswith(memory+'/')) <= MAX_MEMBERS, 'backup_archive_capacity')
    for key, value in objects.items():
        if key.startswith(sid+'/'):
            writable(key, value)
    for memory in header['namespaces'].values():
        for key, value in objects.items():
            if key.startswith(memory+'/'):
                writable(key, value)
                admissible(memory, key, size(value['content']), value['content_type'], value['metadata'])


async def put_object(storage, key, value):
    if graph_owned_namespaces():
        # One archive is one object of Core's SQLite store: refuse, never truncate.
        from hivemind_storage.sqlite import MAX_OBJECT_BYTES
        require(await file_io(size, value['content']) <= MAX_OBJECT_BYTES, 'backup_archive_capacity')
    if isinstance(value['content'], Path):
        from boto3.s3.transfer import TransferConfig
        await settled(storage._run(storage._client_data.upload_file,
            Filename=str(value['content']), Bucket=storage.bucket, Key=key,
            ExtraArgs=dict(ContentType=value['content_type'], Metadata=value['metadata'], **storage._sse_kwargs()),
            Config=TransferConfig(use_threads=False)))
    else:
        await storage._run(storage._client_data.put_object, Bucket=storage.bucket, Key=key,
            Body=value['content'], ContentType=value['content_type'], Metadata=value['metadata'],
            **storage._sse_kwargs())


async def verify_object(storage, key, value):
    expected_size, expected_hash = await file_io(size, value['content']), await file_io(digest, value['content'])
    def verify():
        response = storage._client_data.get_object(Bucket=storage.bucket, Key=key)
        body = response['Body']; hashed = hashlib.sha256(); count = 0
        try:
            require(response['ContentLength'] == expected_size
                    and response.get('ContentType', 'application/octet-stream') == value['content_type']
                    and response.get('Metadata', {}) == value['metadata'], 'backup_restore_readback_failed')
            while block := body.read(1024*1024):
                count += len(block); require(count <= expected_size, 'backup_restore_readback_failed'); hashed.update(block)
            require(count == expected_size and hashed.hexdigest() == expected_hash, 'backup_restore_readback_failed')
        finally: body.close()
    await settled(storage._run(verify))


async def _page_rows(storage, prefix, page=1000):
    """``(key, size)`` of every object under ``prefix``, a page of metadata at a time (#3762)."""
    after = ''
    while True:
        try:
            rows = await storage.list_objects(prefix, max_keys=page, start_after=after)
        except TypeError:  # an adapter that lists whole, as before
            if after:
                raise
            for row in await storage.list_objects(prefix):
                yield row['Key'], inventory_object_size(row)
            return
        for row in rows:
            yield row['Key'], inventory_object_size(row)
        if len(rows) < page:
            return
        after = rows[-1]['Key']


async def inventory(storage, namespaces, workspace=None):
    """Stage every object of the namespaces.

    With a ``workspace`` (every capture) each object is copied into a private
    file: no member-count or total-size ceiling, the disk headroom guard rechecks
    before every block and the size of one object is bounded only by USTAR.
    Without one the in-memory bounds of the compatibility codec apply.
    """
    result = {}; total = 0
    for namespace in namespaces:
        async for key, size in _page_rows(storage, namespace+'/'):
            require(key.startswith(namespace+'/') and key not in result)
            from hivemind_inference.space_archive_files import MAX_FILE
            require(size <= (MAX_FILE if workspace else MAX_MEMBER), 'backup_archive_capacity')
            if workspace is None:
                require(len(result) < MAX_MEMBERS and total+size <= MAX_EXPANDED, 'backup_archive_capacity')
            value = await read_object(storage, key, MAX_FILE if workspace else MAX_MEMBER, workspace=workspace)
            require((value['content'].stat().st_size if isinstance(value['content'], Path) else len(value['content'])) == size, 'backup_object_changed')
            total += size; result[key] = value
    return result


def bindings(space_id, meta, objects=None):
    """Only Core's existing embedded namespace grammar grants capture ownership."""
    settings = get_settings()
    bridge = GraphBridgeService()
    require(bool(settings.long_embedded_url), 'backup_long_unavailable')
    block = meta.get('graph_memory')
    if block is not None:
        require(type(block) is dict and block.get('token') == EMBEDDED_TOKEN_SENTINEL
                and block.get('binding') in (None, 'embedded') and 'secret_ref' not in block
                and bridge._canonical_url(block.get('url')) == bridge._canonical_url(settings.long_embedded_url)
                and block.get('memory_id') == derive_memory_id(space_id), 'backup_binding_unqualified')
    require(not meta.get('owner_user_id'), 'backup_binding_unqualified')
    result = {'documents': derive_memory_id(space_id)}
    if objects is not None and not block:
        require(not any(k.startswith(space_id+'/_mid_archive_bindings/') for k in objects), 'backup_binding_unqualified')
    if block:
        require(bridge._valid_incarnation(meta.get('created_at')), 'backup_binding_unqualified')
        archive_id = bridge._archive_memory_id(space_id, meta)
        if objects is not None:
            pins = [k for k in objects if k.startswith(space_id+'/_mid_archive_bindings/')]
            expected = bridge._archive_binding_key(space_id, meta)
            require(not pins or pins == [expected], 'backup_binding_unqualified')
            if pins:
                pin = load_json(small(objects[expected]['content']))
                # Reuse the exact pin validator, with no remote identity inference.
                require(type(pin) is dict and bridge._valid_archive_marker(pin, space_id, meta), 'backup_binding_unqualified')
                result['mid_archive'] = archive_id
    return result


def validate_contents(header, objects, snapshots, bucket=None):
    sid = header['space_id']
    meta = load_json(small(objects[sid+'/_meta.json']['content']))
    require(type(meta) is dict, 'backup_metadata_invalid')
    from .models import SpaceMeta
    require(SpaceMeta.model_validate(meta).space_id == sid, 'backup_metadata_invalid')
    require(bindings(sid, meta, objects) == header['namespaces'], 'backup_binding_changed')
    require(set(snapshots) == set(header['namespaces']), 'backup_long_incomplete')
    for role, snapshot in snapshots.items():
        memory = header['namespaces'][role]
        require(not any(k in (memory+'/_meta.json', memory+'/_rules.md')
                        or k.startswith((memory+'/live/', memory+'/bank/', memory+'/_hivemind/')) for k in objects), 'backup_namespace_refused')
        if isinstance(snapshot, Path):
            validate_record_objects(snapshot, memory, objects, bucket)
            continue
        require(snapshot.get('memory_id') == memory and (bucket is None or snapshot.get('bucket') == bucket), 'backup_binding_changed')
        graph = snapshot.get('graph')
        if graph is None:
            require(snapshot.get('state') == 'empty', 'backup_long_inconsistent')
            continue
        for doc in graph.get('documents', []):
            uri = doc.get('uri')
            if uri in (None, ''):
                continue  # Graph's legacy metadata-only document: no original to link.
            key = archived_key(memory, uri, snapshot['bucket'])
            require(key in objects and digest(objects[key]['content']) == doc.get('hash'), 'backup_original_invalid')
            doc_size = doc.get('size_bytes')
            require(doc_size is None or (type(doc_size) is int and doc_size == size(objects[key]['content'])), 'backup_original_invalid')
        # Retained text in the graph must be the same bytes stored in S3.
        for doc in graph.get('documents', []):
            if doc.get('extracted_text_json') is not None:
                record = load_json(doc['extracted_text_json'].encode())
                key = record.get('storage_ref')
                require(key in objects and digest(objects[key]['content']) == sha256(snapshot['texts'].get(doc['id'], '').encode()), 'backup_text_invalid')


def archived_key(memory, uri, bucket):
    """The Core object key of one archived document reference.

    An S3 capture writes ``s3://<bucket>/<key>``; a SQLite capture writes the
    backend-neutral ``hivemind-doc:<key>`` (#2914). Either form must resolve
    inside ``<memory>/documents/``; nothing is fetched or followed.
    """
    from hivemind_storage.references import DocumentReferenceResolver, LOGICAL_DOCUMENT_PREFIX
    require(type(uri) is str and type(bucket) is str and (uri.startswith('s3://'+bucket+'/')
            or uri.startswith(LOGICAL_DOCUMENT_PREFIX)), 'backup_original_missing')
    try:
        return DocumentReferenceResolver(native_bucket=bucket).key(memory, uri)
    except ValueError:
        raise ArchiveError('backup_original_missing') from None


def validate_record_objects(path, memory, objects, bucket):
    """Core owns namespace/originals, Graph owns the fully validated record schema."""
    header = None
    with path.open('rb') as source:
        while raw := source.readline(MAX_JSON+1):
            require(len(raw) <= MAX_JSON and raw.endswith(b'\n'), 'backup_record_capacity')
            row = load_json(raw)
            if header is None:
                require(row['kind'] == 'header'); header = row['value']
                require(header['memory_id'] == memory and (bucket is None or header['bucket'] == bucket), 'backup_binding_changed')
            elif row['kind'] == 'documents':
                doc, text = row['value']['document'], row['value']['text']
                if doc.get('uri') not in (None, ''):
                    key = archived_key(memory, doc['uri'], header['bucket'])
                    require(key in objects and digest(objects[key]['content']) == doc.get('hash'), 'backup_original_invalid')
                    require(doc.get('size_bytes') is None or (type(doc['size_bytes']) is int and size(objects[key]['content']) == doc['size_bytes']), 'backup_original_invalid')
                if doc.get('extracted_text_json') is not None:
                    record = load_json(doc['extracted_text_json'].encode())
                    key = record.get('storage_ref')
                    require(key in objects and type(text) is str and digest(objects[key]['content']) == sha256(text.encode()), 'backup_text_invalid')
    require(header is not None, 'backup_long_incomplete')


async def long_call(action, memory_id, operation, snapshot=None, *, workspace=None, native=None):
    from .embedded_secret import resolve_embedded_token
    settings = get_settings()
    url = GraphBridgeService._canonical_url(settings.long_embedded_url)
    token = resolve_embedded_token(settings, generate=False)
    require(bool(token), 'backup_long_unavailable')
    headers = {'Authorization':'Bearer '+token}
    if native is None:
        current = sm.CURRENT.get()
        require(current is not None and not current.closed, 'backup_parent_refused')
        headers[sm.PARENT_HEADER] = current.identifier
    else:
        require(action in ('export', 'preflight', 'restore') and workspace is not None,
                'backup_transport_refused')
        require((action == 'export') == (snapshot is None), 'backup_transport_refused')
    streamed = workspace is not None or isinstance(snapshot, Path)
    if native is not None and isinstance(snapshot, dict):
        streamed = False  # Existing v1 JSON snapshots retain their bounded transport.
    if streamed:
        headers['X-Hivemind-Records'] = '1'
        payload = canonical(dict(action=action+'_records', memory_id=memory_id, operation_id=operation, snapshot=native))+b'\n'
        async def request_body():
            yield payload
            if isinstance(snapshot, Path):
                with snapshot.open('rb') as source:
                    while block := await file_io(source.read, 1024*1024): yield block
        async with httpx.AsyncClient(timeout=httpx.Timeout(1800, connect=30), follow_redirects=False, trust_env=False) as client:
            async with client.stream('POST', url+'/internal/space-backup', headers=headers, content=request_body()) as response:
                require(response.status_code == 200, 'backup_long_refused')
                if action == 'export':
                    target = workspace.new()
                    with target.open('wb') as output:
                        async for chunk in response.aiter_bytes(1024*1024):
                            space(workspace.path, len(chunk)); await file_io(output.write, chunk)
                    return dict(status='ok', snapshot=target)
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    require(len(body)+len(chunk) <= 65536); body.extend(chunk)
                result = load_json(bytes(body), 65536)
                require(result.get('status') == 'ok', 'backup_long_refused')
                return result
    async with httpx.AsyncClient(timeout=180, follow_redirects=False, trust_env=False) as client:
        async with client.stream('POST', url+'/internal/space-backup', headers=headers,
                content=canonical(dict(action=action, memory_id=memory_id, operation_id=operation, snapshot=snapshot,
                    **({'native':native} if native is not None else {})))) as response:
            require(response.status_code == 200, 'backup_long_refused')
            body = bytearray()
            async for chunk in response.aiter_bytes():
                require(len(chunk) <= MAX_JSON+65536-len(body), 'backup_archive_capacity')
                body.extend(chunk)
    result = load_json(bytes(body), MAX_JSON+65536)
    require(type(result) is dict and result.get('status') == 'ok', 'backup_long_refused')
    return result


async def long_hold(action, memory_id, operation, *, native):
    """#2962: hold or release one LONG namespace for the whole of a local capture.

    ``capture_hold`` makes Graph keep that namespace's exclusive maintenance
    (with an idle ingestion queue) until ``capture_release`` or its bound, so
    no Graph write lands between Core's inventory and the namespace's exports.
    A hold Graph refuses (busy namespace or queue) is the retryable
    ``backup_capture_not_ready``.
    """
    from .embedded_secret import resolve_embedded_token
    require(action in ('capture_hold', 'capture_release') and type(native) is dict, 'backup_transport_refused')
    settings = get_settings()
    url = GraphBridgeService._canonical_url(settings.long_embedded_url)
    token = resolve_embedded_token(settings, generate=False)
    require(bool(token), 'backup_long_unavailable')
    async with httpx.AsyncClient(timeout=180, follow_redirects=False, trust_env=False) as client:
        response = await client.post(url+'/internal/space-backup', headers={'Authorization': 'Bearer '+token},
            content=canonical(dict(action=action, memory_id=memory_id, operation_id=operation,
                                   snapshot=native, native=native)))
    require(response.status_code != 409, 'backup_capture_not_ready')
    require(response.status_code == 200 and len(response.content) <= 65536, 'backup_long_refused')
    require(load_json(response.content, 65536).get('status') == 'ok', 'backup_long_refused')


async def require_core_namespaces_absent(storage, memories):
    """On SQLite Core's own store never holds a LONG namespace; any object fails closed."""
    for memory in memories:
        require(not await storage.list_objects(memory+'/', max_keys=1), 'backup_namespace_refused')


async def long_objects(action, memory_id, operation, *, workspace, native, objects=None):
    """#2914: one Graph-owned LONG namespace on the SQLite profile.

    ``export`` returns ``{key: object}`` streamed by Graph from its own store;
    ``restore`` sends exactly the archive objects under ``<memory>/``. Same
    transport, credential, proofs and bounds as the record stream.
    """
    from hivemind_inference.space_archive_frames import end, frame, read_frames
    from .embedded_secret import resolve_embedded_token
    require(action in ('export', 'restore') and workspace is not None and type(native) is dict
            and (action == 'restore') == (objects is not None), 'backup_transport_refused')
    settings = get_settings()
    url = GraphBridgeService._canonical_url(settings.long_embedded_url)
    token = resolve_embedded_token(settings, generate=False)
    require(bool(token), 'backup_long_unavailable')
    headers = {'Authorization': 'Bearer '+token, 'X-Hivemind-Records': '1'}
    payload = canonical(dict(action=action+'_objects', memory_id=memory_id, operation_id=operation,
                             snapshot=native))+b'\n'
    source = None
    if action == 'restore':
        source = workspace.new()
        owned = sorted(k for k in objects if k.startswith(memory_id+'/'))
        def write():
            with source.open('wb') as output:
                for key in owned:
                    value = objects[key]
                    output.write(frame(memory_id, key, small(value['content'], 64*1024*1024),
                                       value['content_type'], value['metadata']))
                output.write(end(len(owned)))
        await file_io(write)
    async def request_body():
        yield payload
        if source is not None:
            with source.open('rb') as stream:
                while block := await file_io(stream.read, 1024*1024): yield block
    async with httpx.AsyncClient(timeout=httpx.Timeout(1800, connect=30), follow_redirects=False, trust_env=False) as client:
        async with client.stream('POST', url+'/internal/space-backup', headers=headers, content=request_body()) as response:
            require(response.status_code == 200, 'backup_long_refused')
            if action == 'export':
                target = workspace.new()
                with target.open('wb') as output:
                    async for chunk in response.aiter_bytes(1024*1024):
                        space(workspace.path, len(chunk)); await file_io(output.write, chunk)
            else:
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    require(len(body)+len(chunk) <= 65536); body.extend(chunk)
    if action == 'restore':
        result = load_json(bytes(body), 65536)
        require(type(result) is dict and result.get('status') == 'ok'
                and result.get('result') == dict(objects=len(owned)), 'backup_long_refused')
        return result
    received = {}
    def keep(row, content):
        path = workspace.new(); space(workspace.path, len(content)); path.write_bytes(content)
        received[row['key']] = dict(content=path, content_type=row['content_type'], metadata=row['metadata'])
    await file_io(read_frames, target, memory_id, sink=keep)
    return received


def artifact_prefix(backup_id):
    from .backup_ids import parse_backup_id
    sid, suffix, error = parse_backup_id(backup_id)
    require(not error and suffix.startswith('full-'), 'backup_identifier_refused')
    return '_backups/'+backup_id+'/'


async def save_attempt(storage, attempt):
    await storage.put_json(artifact_prefix(attempt['backup_id'])+'attempt.json', attempt)


def owned_job(owner, coroutine, backup_id):
    """Detached control work has no caller mutation root; shutdown retains it."""
    context = contextvars.copy_context()
    context.run(sm.CURRENT.set, None)
    context.run(sm.REMOTE_PARENT.set, None)
    context.run(TRANSFER.set, None)
    task = asyncio.create_task(coroutine, context=context, name='backup:'+backup_id)
    owner.tasks.add(task)
    def finished(done):
        owner.tasks.discard(done)
        if not done.cancelled():
            done.exception()
    task.add_done_callback(finished)
    return task


async def create(space_id, description=''):
    authorize(space_id)
    gate, owner = qualified()
    storage = get_storage()
    meta = await storage.get_json(space_id+'/_meta.json')
    require(type(meta) is dict, 'backup_space_missing')
    bindings(space_id, meta)
    attempt = dict(backup_id=space_id+'/full-'+uuid4().hex, space_id=space_id,
        timestamp=now(), description=description[:1000], state='preparing',
        coverage='SHORT/MID/LONG', operation_id=str(uuid4()), format=FILE_FORMAT, product_version=__version__)
    # Persist before scheduling; a restart leaves a visible unfinished attempt.
    async with sm.operation('core', '_backups', 'mutation'):
        await save_attempt(storage, attempt)
    owned_job(owner, capture(storage, gate, attempt), attempt['backup_id'])
    return dict(status='accepted', **attempt)


async def capture(storage, gate, attempt):
    sid, operation = attempt['space_id'], attempt['operation_id']
    paused = False
    workspace = Workspace()
    async def stage(state):
        attempt['state'] = state
        async with sm.operation('core', '_backups', 'mutation'):
            await save_attempt(storage, attempt)
    try:
        authorize(sid)
        # Pin ownership can change before closure: re-read under the final cut.
        initial = {sid+'/_meta.json': await read_object(storage, sid+'/_meta.json', MAX_JSON)}
        pins = await storage.list_objects(sid+'/_mid_archive_bindings/', max_keys=3)
        require(len(pins) <= 1, 'backup_binding_unqualified')
        for row in pins:
            initial[row['Key']] = await read_object(storage, row['Key'], MAX_JSON)
        meta = load_json(initial[sid+'/_meta.json']['content'])
        namespaces = bindings(sid, meta, initial)
        for memory in namespaces.values():
            require(await GraphBridgeService()._local_memory_namespace_error(memory) is None, 'backup_namespace_refused')
        scopes = [sid, *namespaces.values()]
        await asyncio.to_thread(gate.pause, operation, scopes, 'all'); paused = True
        await stage('draining')
        while True:
            state = await asyncio.to_thread(gate.status, operation)
            require(not state['unknown'] and state['producer_coverage'] == 'verified_live', 'backup_recovery_required')
            if state['capture_ready']:
                break
            await asyncio.sleep(.25)
        await stage('capturing')
        objects = await inventory(storage, scopes, workspace)
        frozen_meta = load_json(small(objects[sid+'/_meta.json']['content']))
        require(bindings(sid, frozen_meta, objects) == namespaces, 'backup_binding_changed')
        require(sid+'/_rules.md' in objects, 'backup_rules_unavailable')
        snapshots = {}
        # This read root must not inherit artifact mutation scopes.
        async with sm.operation('core', sid, 'read'):
            for role, memory in namespaces.items():
                snapshots[role] = (await long_call('export', memory, operation, workspace=workspace))['snapshot']
        header = dict(space_id=sid, product_version=__version__, captured_at=now(),
                      deployment_id=gate.installation.config['deployment_id'], namespaces=namespaces)
        await file_io(validate_contents, header, objects, snapshots, storage.bucket)
        blob = await file_io(encode_files, header, objects, snapshots, workspace)
        # Validation stages into an independently owned directory; source files
        # are never overwritten by the verifier and all workers settle first.
        check_workspace = Workspace()
        try:
            await file_io(decode_files, blob, check_workspace, expected_version=__version__, metadata_only=True)
        finally: check_workspace.close()
        authorize(sid)
        require(gate.status(operation)['capture_ready'], 'backup_capture_not_ready')
        await stage('verifying')
        key = artifact_prefix(attempt['backup_id'])+'archive.tar.gz'
        async with sm.operation('core', '_backups', 'mutation'):
            authorize(sid)
            await put_object(storage, key, dict(content=blob, content_type='application/gzip', metadata={}))
            await verify_object(storage, key, dict(content=blob, content_type='application/gzip', metadata={}))
        await stage('resuming')
        await asyncio.to_thread(gate.resume, operation); paused = False
        try:
            restore_constraints(header, objects)
            restore_reason = None
        except ArchiveError as error:
            restore_reason = str(error)
        attempt.update(restore_reason=restore_reason, product_version=__version__, format=FILE_FORMAT, size=size(blob), sha256=await file_io(digest, blob), files_count=len(objects), namespaces=namespaces,
                       captured_at=header['captured_at'], completed_at=now())
        authorize(sid)
        await stage('complete')
    except Exception:
        # A read/export failure does not itself imply a source mutation. Only
        # ordinary proven settlement allows reopening; unknown keeps the cut.
        if paused:
            try:
                await asyncio.to_thread(gate.resume, operation); paused = False
            except maintenance.MaintenanceError:
                pass
        attempt['reason'] = 'backup_recovery_required' if paused else 'backup_capture_failed'
        try:
            await stage('recovery_required' if paused else 'failed')
        except Exception:
            pass  # Last durable phase plus controller remains truthful on restart.

    finally:
        workspace.close()


def attempt_status(attempt):
    """Derive restart status without requiring the other producer to be live."""
    if attempt.get('authority') == 'store' and attempt.get('kind') == 'restore':
        from .auth_runtime import get_auth_runtime
        from .store_space_backup import interrupted_status
        return interrupted_status(get_auth_runtime(), attempt)
    if attempt.get('state') in ('complete','failed','recovery_required','restored'):
        return attempt
    if attempt.get('authority') == 'store':
        try:
            from .auth_runtime import get_auth_runtime
            from .store_space_backup import interrupted_status
            return interrupted_status(get_auth_runtime(), attempt)
        except Exception:
            return dict(attempt, state='unverified', reason='backup_status_unverifiable')
    tasks = [t for o in maintenance._FACTORY_OWNERS for t in o.tasks
             if not t.done() and t.get_name() == 'backup:'+attempt['backup_id']]
    if tasks:
        return attempt
    try:
        bound = sm.serving_gate('core')
        require(bound is not None)
        with bound[0]._state() as state:
            held = attempt['operation_id'] in state['controllers']
        return dict(attempt, state='recovery_required' if held else 'failed', reason='backup_interrupted')
    except Exception:
        return dict(attempt, state='unverified', reason='backup_status_unverifiable')


async def enrich(entries):
    storage = get_storage()
    result = []
    for entry in entries:
        if not entry['backup_id'].split('/',1)[-1].startswith('full-'):
            row = dict(entry, coverage='legacy_unverified', state='legacy')
        else:
            try:
                attempt = await storage.get_json(artifact_prefix(entry['backup_id'])+'attempt.json')
                require(type(attempt) is dict and attempt.get('backup_id') == entry['backup_id'])
                from ..auth.context import read_authority
                row = await read_authority(attempt_status, attempt)
                if row.get('authority') == 'store' and row.get('restore_reason') == 'backup_profile_unavailable':
                    # Old native points recorded the capability missing at
                    # capture time. Their archive constraints were already
                    # checked; current code now owns the restore profile.
                    row = dict(row, restore_reason=None)
            except Exception:
                row = dict(entry, state='unverified', coverage='unverified', reason='backup_status_unverifiable')
        # Requester names are projected from the authority audit, not storage.
        row = dict(row)
        row.pop('requested_by', None)
        result.append(row)
    def project():
        for row in result:
            if row.get('catalog_restore_origin') is not None:
                try:
                    from .models import backup_origin_view
                    from .backup import can_view_restore_authorizer
                    sid = row['backup_id'].split('/', 1)[0]
                    row['catalog_restore_origin'] = backup_origin_view(row['catalog_restore_origin'],
                        include_authorizer=can_view_restore_authorizer(sid))
                except (ValueError, TypeError):
                    row.pop('catalog_restore_origin', None)
                    row.update(state='unverified', coverage='unverified', reason='backup_status_unverifiable')
        return result
    from ..auth.context import read_authority
    return await read_authority(project)


async def download(backup_id, *, space=None):
    from .backup import can_view_restore_authorizer
    from .backup_incarnation import matches_attempt, matches_metadata
    sid = backup_id.split('/', 1)[0]
    authority_before_read = can_view_restore_authorizer(sid)
    storage = get_storage()
    prefix = artifact_prefix(backup_id)
    row = await storage.get_json(prefix+'attempt.json')
    require(type(row) is dict and row.get('state') == 'complete', 'backup_incomplete')
    if space is not None:
        require(row.get('kind') != 'restore' and matches_attempt(row, backup_id, space), 'backup_authority_refused')
    transfer = TRANSFER.get()
    if transfer is not None and transfer.get('check'):
        return dict(status='ok', backup_id=backup_id)
    if transfer is None and row.get('size',0) > MAX_ARCHIVE:
        require(False, 'backup_binary_transfer_required')
    workspace = transfer['workspace'] if transfer is not None else Workspace()
    try:
        blob = (await read_object(storage, prefix+'archive.tar.gz',
                    2**63-1 if transfer is not None else MAX_ARCHIVE, workspace=workspace))['content']
        require(await file_io(digest, blob) == row['sha256'], 'backup_archive_corrupt')
        header, objects, _ = await file_io(decode_files, blob, workspace, expected_version=row['product_version'], metadata_only=True)
        meta = load_json(small(objects[header['space_id']+'/_meta.json']['content']))
        if space is not None:
            current = await storage.get_json(f'{sid}/_meta.json')
            require(header['space_id'] == sid and current is not None and matches_metadata(meta, space, current),
                    'backup_authority_refused')
        origin = meta.get('catalog_restore_origin')
        if isinstance(origin, dict) and 'authorized_by' in origin:
            require(authority_before_read and can_view_restore_authorizer(sid), 'backup_authority_refused')
        if transfer is not None:
            transfer['download'] = blob
            return dict(status='ok', backup_id=backup_id, size=size(blob))
        # MCP compatibility is still bounded by its JSON transport; large
        # archives use the binary route, never an unbounded base64 response.
        content = await file_io(small, blob, MAX_ARCHIVE)
        return dict(status='ok', backup_id=backup_id, archive_base64=base64.b64encode(content).decode(), size=len(content))
    finally:
        if transfer is None: workspace.close()


def restore_constraints(header, objects):
    from .models import SpaceMeta
    from .short_event import NAMESPACE_DIR, blocks_restore
    sid = header['space_id']
    meta = load_json(small(objects[sid+'/_meta.json']['content']))
    parsed = SpaceMeta.model_validate(meta)
    require(parsed.space_id == sid, 'backup_metadata_invalid')
    receipts = sid+'/'+NAMESPACE_DIR+'/'
    require(not any(k.startswith(receipts) and blocks_restore(k[len(receipts):]) for k in objects),
            'short_write_receipts_restore_unsupported')
    require(not any(k.startswith(sid+'/_hivemind/') for k in objects), 'backup_mesh_recovery_required')
    return meta


async def target_empty(storage, header, *, scoped=False, preparation=None):
    """Destination eligibility, checked before the global cut and again under it.

    ``scoped`` is the native path only: its B1 lifecycle owner has reserved a
    virgin, never-deleted identifier for this initiator, so only the target
    space and its LONG namespaces must be empty (#1532). The legacy path has no
    such registry proof and keeps the whole empty recovery instance.
    """
    from .reservation_guard import assert_space_not_reserved, assert_direct_local_allowed
    sid = header['space_id']
    await assert_space_not_reserved(sid)
    await assert_direct_local_allowed(sid)
    marker = None
    if preparation is not None:
        require(scoped and preparation['space_id'] == sid, 'backup_restore_target')
        marker = sid+'/_prepare/'+preparation['created_at']+'.json'
    for namespace in (sid, *header['namespaces'].values()):
        rows = await storage.list_objects(namespace+'/', max_keys=2 if marker else 1)
        require(not rows or namespace == sid and marker is not None
                and all(r['Key'] == marker for r in rows)
                and await storage.get(marker) == canonical(preparation).decode(), 'backup_restore_target')
    if scoped:
        return
    # Restore owns a deployment-wide cut, so reject a populated recovery
    # instance BEFORE pausing it, then repeat under the cut. Only platform
    # state and previous backup attempts may exist in this fresh bucket.
    root = await storage._run(storage._client_meta.list_objects_v2,
        Bucket=storage.bucket, Prefix='', Delimiter='/', MaxKeys=1000)
    require(root.get('IsTruncated') is False and not root.get('Contents')
            and type(root.get('CommonPrefixes', [])) is list
            and all(type(p) is dict and p.get('Prefix') in ('_system/','_backups/','_health_check/')
                    for p in root.get('CommonPrefixes', [])), 'backup_restore_target')
    # Graph's fixed write/read/delete health probe is platform state, not a space.
    probes = await storage.list_objects('_health_check/', max_keys=2)
    require(all(p.get('Key') == '_health_check/test.txt' and p.get('Size') == len(b'health check')
                for p in probes), 'backup_restore_target')


def restore_ready(gate, operation, parent):
    with gate._state() as state:
        controller = state['controllers'].get(operation)
        row = state['active'].get(parent)
        require(controller is not None and controller['mode'] == 'all' and controller['scopes'] == ['*']
                and row is not None and row['role'] == 'core' and row['kind'] == 'mutation'
                and '*' in row['scopes'] and row['references'] > 0 and not row['unknown'], 'backup_restore_not_ready')
        require(gate._coverage() == 'verified_live', 'backup_profile_unavailable')
        require(not any(k != parent and r['kind'] != 'read' for k,r in state['active'].items()), 'backup_restore_not_ready')


async def import_archive(blob, expected_space):
    workspace = Workspace()
    try:
        if not isinstance(blob, Path):
            require(type(blob) is bytes and len(blob) <= MAX_ARCHIVE, 'backup_archive_capacity')
            path = workspace.new(); await file_io(path.write_bytes, blob); blob = path
        return await _import_archive(blob, expected_space, workspace)
    except BaseException:
        workspace.close()
        raise


async def import_authority(expected_space):
    """Destination authority, resolved before reading any supplied archive."""
    from ..auth.context import get_effective_token_info, is_browser
    from ..auth.backup_authority import restore_refusal
    info = get_effective_token_info()
    from .store_space_backup import local_backup_runtime, local_actor
    if (local := local_backup_runtime()) is not None:
        # #2914: a store-bound ``off`` deployment imports as its local actor
        # through the store path; admission checks a never-used identifier.
        from ..auth.context import read_authority
        from .backup import restore_authorization
        return await read_authority(local_actor, local), await restore_authorization(), None, local.remote
    if is_browser(info):
        from ..auth.context import read_authority
        require(await read_authority(restore_refusal, expected_space) is None, 'backup_authority_refused')
    else:
        authorize(expected_space, action='manage')
    from .backup import restore_authorization
    authorization = await restore_authorization()
    if is_browser(info):
        from .auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        return info, authorization, None, runtime.remote
    gate, owner = qualified()
    return info, authorization, gate, owner


async def _import_archive(blob, expected_space, workspace):
    info, authorization, gate, owner = await import_authority(expected_space)
    header, objects, snapshots = await file_io(decode_files, blob, workspace, expected_version=__version__)
    require(header['space_id'] == expected_space, 'backup_identity_mismatch')
    if gate is None:
        from .auth_runtime import get_auth_runtime
        from .store_space_restore import admit
        return await admit(get_auth_runtime(), info, authorization, header, objects, snapshots,
                           await file_io(digest, blob), workspace)
    return await admit_import(info, authorization, gate, owner, header, objects, snapshots,
                              await file_io(digest, blob), workspace)


async def admit_import(info, authorization, gate, owner, header, objects, snapshots, request_digest,
                       workspace, *, source=None):
    """The one admission of a supplied archive; `source` only describes its adaptation."""
    from ..auth.context import is_browser
    from ..auth.backup_authority import NativeRestore
    from .backup import backup_restore_origin
    expected_space = header['space_id']
    native_restore = None
    require('mid_policy' not in header, 'backup_profile_unavailable')
    await file_io(validate_contents, header, objects, snapshots)
    await file_io(require_destination_limits, header, objects)
    restore_constraints(header, objects)
    storage = get_storage()
    await target_empty(storage, header, scoped=is_browser(info))
    async with sm.operation('core', expected_space, 'read'):
        for role, memory in header['namespaces'].items():
            await long_call('preflight', memory, str(uuid4()), snapshots[role])
    if is_browser(info):
        native_restore = NativeRestore(info, expected_space, request_digest)
        await native_restore.reserve()
    attempt = dict(backup_id=expected_space+'/full-'+uuid4().hex, space_id=expected_space,
        timestamp=now(), state='restore_preparing', operation_id=str(uuid4()), kind='restore',
        coverage='SHORT/MID/LONG', format=header['format'])
    if source is not None:
        attempt['import_source'] = source
    if native_restore is not None:
        attempt['native_target'] = native_restore.arguments()
    attempt['catalog_restore_origin'] = backup_restore_origin('sha256:'+request_digest,
        authorization, captured_at=header['captured_at'])
    async with sm.operation('core', '_backups', 'mutation'):
        await save_attempt(storage, attempt)
    async def owned_restore():
        try: await restore(storage, gate, attempt, header, objects, snapshots, native_restore=native_restore)
        finally:
            if workspace is not None: workspace.close()
    owned_job(owner, owned_restore(), attempt['backup_id'])
    return dict(status='accepted', **attempt)


async def restore(storage, gate, attempt, header, objects, snapshots, *, native_restore=None):
    from .models import BackupRestoreOrigin
    origin = BackupRestoreOrigin.model_validate(attempt['catalog_restore_origin']).model_dump(mode='json')
    require(origin['authorized_by'] is not None, 'backup_authorizer_unavailable')
    return await _restore_owned(storage, gate, attempt, header, objects, snapshots,
                                space_id=header['space_id'], origin=origin, native_restore=native_restore)


@catalog_mutation(lifecycle=True)
async def _restore_owned(storage, gate, attempt, header, objects, snapshots, *, space_id, origin, native_restore=None):
    """No automatic rollback or timeout reset after any target effect."""
    from . import analytics
    paused = effected = False
    operation, sid = attempt['operation_id'], header['space_id']
    def authorize_target():
        if native_restore is not None:
            native_restore.check()
        else:
            authorize(sid, action='manage')
    async def stage(state):
        attempt['state'] = state
        await save_attempt(storage, attempt)
    try:
        async with AsyncExitStack() as physical:
            if native_restore is not None:
                await physical.enter_async_context(native_restore.physical_scope())
            # This is a new detached root admitted before closing target writes.
            async with sm.operation('core', '*', 'mutation') as root:
                try:
                    authorize_target()
                    await asyncio.to_thread(gate.pause, operation, ['*'], 'all'); paused = True
                    while True:
                        with gate._state() as state:
                            require(not any(r['unknown'] for r in state['active'].values()), 'backup_recovery_required')
                            pending = any(k != root.identifier and r['kind'] != 'read' for k,r in state['active'].items())
                        if not pending:
                            break
                        await asyncio.sleep(.25)
                    restore_ready(gate, operation, root.identifier)
                    await target_empty(storage, header, scoped=native_restore is not None)
                    # All embedding/text/graph preflight repeats under the target cut.
                    for role, memory in header['namespaces'].items():
                        await long_call('preflight', memory, operation, snapshots[role])
                    restore_constraints(header, objects)
                    activation = sid+'/_meta.json'
                    activation_ready = await file_io(activation_value, header, objects, origin,
                        binding=_KEEP if native_restore is None else native_restore.binding_id)
                    authorize_target()
                    async def created_at():
                        return load_json(small(objects[sid+'/_meta.json']['content'])).get('created_at')
                    effected = True
                    await asyncio.to_thread(root.gate.mark_submitted, root)
                    require(await analytics.require_new_generation(sid, created_at), 'analytics_generation_unavailable')
                    await stage('restoring')
                    # Retained originals/text/receipts precede Graph and final Core
                    # activation. The old local deletion receipt is retired.
                    # Target namespace was entirely absent.
                    for key, value in objects.items():
                        if key not in (activation, sid+'/_catalog_transition.json'):
                            authorize_target()
                            await put_object(storage, key, value)
                            await verify_object(storage, key, value)
                    for role, memory in header['namespaces'].items():
                        authorize_target()
                        await long_call('restore', memory, operation, snapshots[role])
                    restore_ready(gate, operation, root.identifier)
                    authorize_target()
                    await put_object(storage, activation, activation_ready)
                    await verify_object(storage, activation, activation_ready)
                    if native_restore is not None:
                        await physical.aclose()
                        await native_restore.activate()
                    analytics.space_changed(sid)
                except BaseException:
                    if effected:
                        # Composite activation cannot be certified even when each
                        # known individual SDK call returned successfully.
                        try:
                            await stage('recovery_required')
                        finally:
                            await asyncio.to_thread(root.gate.record_unknown, root)
                    raise
        # Ordinary resume requires our own actual mutation root to have retired.
        await asyncio.to_thread(gate.resume, operation); paused = False
        async with sm.operation('core', '_backups', 'mutation'):
            attempt['completed_at'] = now()
            await stage('restored')
    except BaseException:
        if paused and not effected:
            try:
                await asyncio.to_thread(gate.resume, operation); paused = False
            except maintenance.MaintenanceError:
                pass
        # No destination cleanup. Held controller plus last phase is an explicit
        # operator-recovery state, even if artifact storage is now unavailable.
        try:
            async with sm.operation('core', '_backups', 'mutation'):
                await stage('recovery_required' if paused else 'failed')
        except Exception:
            pass


async def delete(backup_id, *, runtime=None, prove=None, space=None):
    """Delete one terminal artifact.

    ``runtime``/``prove`` are passed only by the browser store path (#1994):
    a store attempt is then protected by the store's own pause evidence (the
    Installation gate is unbound there), and ``prove`` re-proves current
    source ``manage`` on an active common space before every storage effect.
    """
    storage = get_storage()
    prefix = artifact_prefix(backup_id)
    row = await storage.get_json(prefix+'attempt.json')
    require(type(row) is dict and row.get('backup_id') == backup_id, 'backup_attempt_protected')
    if space is not None:
        from .backup_incarnation import matches_attempt, matches_restore
        require(matches_attempt(row, backup_id, space), 'backup_authority_refused')
        if row.get('kind') == 'restore':
            require(await matches_restore(storage, runtime, row, space), 'backup_authority_refused')
    row = attempt_status(row)
    require(row.get('state') in ('complete','failed','restored'), 'backup_attempt_protected')
    if runtime is not None and row.get('authority') == 'store':
        from hivemind_authority.loader import offload_read
        from .store_space_backup import _holds_pause
        require(not await offload_read(runtime.authority, _holds_pause, runtime, row), 'backup_attempt_protected')
    else:
        bound = sm.serving_gate('core')
        require(bound is not None, 'backup_attempt_protected')
        with bound[0]._state() as state:
            require(row.get('operation_id') not in state['controllers'], 'backup_attempt_protected')
    keys = [obj['Key'] for obj in await storage.list_objects(prefix, max_keys=4)]
    require(all(key in (prefix+'attempt.json', prefix+'archive.tar.gz') for key in keys), 'backup_attempt_protected')
    # Validate everything before effects, and keep the attempt if payload delete fails.
    for key in sorted(keys, key=lambda key: key == prefix+'attempt.json'):
        if prove is not None:
            prove()
        else:
            from ..auth.backup_authority import require_authority
            require_authority(backup_id.split('/', 1)[0], 'manage', store_mode=True)
        await storage.delete(key)
    return dict(status='ok', backup_id=backup_id)
