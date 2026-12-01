"""Native admission of one retained MID capture, using the existing commit owners."""
import hashlib
import json

from .control_errors import ControlError

FIELDS = {'kind', 'space_id', 'preimage_id', 'capture_sha256', 'memory_id'}
KIND = 'mid_capture'


def reference(record):
    """Progress changes never give a queued job a different source corpus."""
    from .memory_id import derive_memory_id
    if record.get('version') != 2:
        raise ControlError('control_input')
    identity = {key: record[key] for key in (
        'version', 'space_id', 'preimage_id', 'created_at', 'space_created_at', 'documents')}
    for key in ('mode_context', 'submission'):
        if key in record:
            identity[key] = record[key]
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode()).hexdigest()
    return dict(kind=KIND, space_id=record['space_id'], preimage_id=record['preimage_id'],
                capture_sha256=digest, memory_id=derive_memory_id(record['space_id']))


def current(runtime, record, *, reader=None):
    """The store's closed background policy, never rights inferred from a file."""
    from hivemind_authority.protocol import same_instant
    from hivemind_identity.local_mode_values import job_mode
    q = reader if reader is not None else runtime.authority_reader()
    deployment = q.deployment()
    if runtime.state != 'ready' or not runtime.native_route_ready or deployment['auth_mode'] != 'on':
        raise ControlError('control_state')
    matches = [q.scoped(t['tenant_id']).get('spaces', (record['space_id'],)) for t in q.scan('tenants')
               if t['status'] == 'active']
    matches = [row for row in matches if row is not None]
    if (len(matches) != 1 or matches[0]['status'] != 'active' or matches[0]['retired_at'] is not None
            or not same_instant(matches[0]['created_at'], record['space_created_at'])
            or matches[0].get('mesh_bound') or matches[0].get('mesh_transition_id')
            or job_mode(record.get('submission') or record.get('mode_context')) != ('on', deployment['auth_mode_epoch'])):
        raise ControlError('control_authority')
    space = matches[0]
    from .store_maintenance import admit_memory_effect
    from .auth_policy import RuntimeRefusal
    try:
        admit_memory_effect(q, space['tenant_id'], space['space_id'], background=True)
    except RuntimeRefusal:
        raise ControlError('control_state') from None
    return space, deployment['auth_mode_epoch']


async def resolve(runtime, value):
    """Verify the retained source corpus and derive both existing namespaces."""
    from .mid_archive import capture_id, pending_prefix, validate_record, archive_bytes
    from .graph_bridge import get_graph_bridge, _with_submission
    from .models import EMBEDDED_TOKEN_SENTINEL
    from .auth_native_values import validate_long_graph_block
    try:
        if type(value) is not dict or set(value) != FIELDS or value['kind'] != KIND:
            raise ControlError('control_input')
        key = pending_prefix(value['space_id']) + capture_id(value['space_id'], value['preimage_id']) + '.json'
        record = validate_record(await runtime.storage.get_json(key), value['space_id'], key)
        if value != reference(record):
            raise ControlError('control_authority')
        meta = await runtime.storage.get_json(value['space_id'] + '/_meta.json')
        if type(meta) is not dict or meta.get('created_at') != record['space_created_at']:
            raise ControlError('control_authority')
        bridge = get_graph_bridge()
        setup = meta.get('ontology_setup') or {}
        primary = dict(binding='embedded', url=runtime._personal_long_url,
                       token=EMBEDDED_TOKEN_SENTINEL, memory_id=value['memory_id'],
                       ontology=('auto' if setup.get('mode') == 'automatic' else
                                 setup.get('name') if setup.get('mode') == 'named' else 'general'))
        block = meta.get('graph_memory')
        if block is not None:
            validate_long_graph_block(block, value['space_id'])
            if (block['url'] != primary['url'] or block['memory_id'] != primary['memory_id']
                    or block.get('binding') != 'embedded' or block.get('token') != EMBEDDED_TOKEN_SENTINEL):
                raise ControlError('control_authority')
        target = dict(meta, graph_memory=block or primary)
        archive = bridge._archive_memory_id(value['space_id'], target)
        from .engines import EngineRegistry
        from .write_sink import DirectLocalWriteSink
        if not isinstance(await EngineRegistry(storage=runtime.storage).resolve_sink(value['space_id']), DirectLocalWriteSink):
            raise ControlError('control_authority')
        for memory_id in (value['memory_id'], archive):
            if await bridge._local_memory_namespace_error(memory_id) is not None:
                raise ControlError('control_authority')
        from .mid_archive import space_identity
        if record['binding_sha256'] is not None and space_identity(meta, value['space_id'], archive=True)[1] != record['binding_sha256']:
            raise ControlError('control_authority')
        from .mid_archive_projection import MidArchiveProjector
        documents = []
        for document in record['documents']:
            raw = await archive_bytes(runtime.storage, record, document)
            payload = MidArchiveProjector._payload(record, document, raw)
            submitted, refusal = _with_submission([payload], record.get('submission'))
            if refusal is not None:
                raise ControlError('control_authority')
            payload = submitted[0]
            documents.append({key: payload[key] for key in ('filename', 'source_path', 'sha256', 'metadata')}
                             | {'size_bytes': len(raw)})
        current(runtime, record)
        primary_shell = dict(memory_id=value['memory_id'], name=f"Hivemind long — {value['space_id']}",
            description=f"Embedded long memory for Hivemind space '{value['space_id']}'", ontology='general')
        if setup:
            from .ontology_setup import OntologySetup
            chosen = OntologySetup.model_validate(setup)
            setup_id = hashlib.sha256((value['space_id'] + '\n' + meta['created_at'] + '\n' + chosen.model_dump_json()).encode()).hexdigest()
            primary_shell.update(ontology=chosen.name if chosen.mode == 'named' else 'general',
                ontology_setup_mode=chosen.mode, ontology_setup_id=setup_id,
                ontology_setup_yaml=chosen.content if chosen.mode == 'named' else None)
        creations = {value['memory_id']: primary_shell, archive: dict(memory_id=archive,
            name=f"MID archives — {value['space_id']}", description='Retained working-memory captures', ontology='general')}
        return record, target, dict(decision='allowed', memory_ids=[value['memory_id'], archive],
            job_access='own', documents=documents, creations=creations)
    except ControlError:
        raise
    except Exception:
        raise ControlError('control_authority') from None


async def authorize(runtime, value):
    return (await resolve(runtime, value))[2]


async def put_metadata(key, before, value):
    """Only the existing binding/pin writes; use MID's audited conditional owner."""
    from ..auth.context import graph_caller
    from .auth_runtime import get_auth_runtime
    from .auth_mid import StoreMidPayload, LIMIT
    from .graph_bridge import get_graph_bridge
    from .short_event import store_audit_event_id
    from hivemind_authority.protocol import Audit
    from uuid import uuid4
    runtime, caller = get_auth_runtime(), graph_caller()
    if runtime is None or not runtime.mid.ready or caller is None:
        raise ControlError('control_authority')
    record, meta, _ = await resolve(runtime, caller)
    space, epoch = current(runtime, record)
    bridge = get_graph_bridge()
    if key == record['space_id'] + '/_meta.json':
        if type(before) is not dict or value != dict(before, graph_memory=meta['graph_memory']):
            raise ControlError('control_input')
    elif key == bridge._archive_binding_key(record['space_id'], meta):
        if (not bridge._valid_archive_marker(value, record['space_id'], meta)
                or value['initial_preimage_id'] != (before['initial_preimage_id'] if before else record['preimage_id'])
                or before and before.get('remote_created_at') and value.get('remote_created_at') != before['remote_created_at']):
            raise ControlError('control_input')
    else:
        raise ControlError('control_input')
    observed = await runtime.storage.read_exact_observation(key, max_bytes=LIMIT)
    preimage = None if observed is None else observed.content.decode('utf8')
    if (None if preimage is None else json.loads(preimage)) != before:
        raise ControlError('control_conflict')
    content = json.dumps(value, ensure_ascii=False, indent=2)
    payload = StoreMidPayload('', key, 'put', content, 'application/json', str(uuid4()),
                              None if observed is None else observed.etag, preimage)
    deployment = runtime.authority.deployment_id
    event = store_audit_event_id(deployment, record['space_id'], key,
        hashlib.sha256(content.encode()).hexdigest(), 'mid', payload.if_match,
        operation='put', attempt_id=payload.attempt_id)
    audit = Audit(event, runtime.clock(), 'system', deployment, 'system', deployment,
                  'mid.write', 'object', key, 'committed')
    async def write():
        with runtime.short.path(record['space_id']) as lock:
            async with lock:
                current(runtime, record)
                await runtime.mid._store_effect(record['space_id'], payload, audit, mode_epoch=epoch,
                                               revalidate=lambda: current(runtime, record))
    await runtime.mid._run_owned(write(), record['space_id'])
