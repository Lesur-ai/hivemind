"""Content-free operational observations for spaces of an admitted operator's tenant."""
import asyncio
import json
from datetime import datetime
import logging

from hivemind_authority.protocol import same_instant

from ..auth.context import graph_session_caller_scope
from ..auth.long_session import OPERATOR_HEALTH, OPERATOR_REBUILD
from .analytics.snapshots import MAX_PENDING_RECORD_BYTES
from .control_errors import ControlError
from .graph_bridge import (_embedding_collection_view, _REINDEX_ERROR_REASONS, get_graph_bridge)
from .mid_archive import ERRORS, INFERENCE_RETRY_LIMIT, pending_prefix, projection_paused, validate_record


def timestamp(value):
    try:
        if type(value) is str and len(value) <= 40 and datetime.fromisoformat(value.replace('Z', '+00:00')).tzinfo:
            return value
    except ValueError:
        pass
    return None


def count(value):
    return value if type(value) is int and value >= 0 else None


async def pinned_index(runtime, space, caller, *, rebuild=False, raw_meta=None):
    from .auth_native_values import validate_long_graph_block
    bridge = get_graph_bridge()
    sid = space['space_id']
    if raw_meta is None:
        raw_meta = await runtime.storage.get(sid + '/_meta.json')
    raw = json.loads(raw_meta) if raw_meta else None
    if not isinstance(raw, dict) or not same_instant(raw.get('created_at'), space['created_at']):
        raise ValueError('incarnation')
    block = raw.get('graph_memory')
    if block is None or block.get('binding') != 'embedded':
        if not await bridge._archive_pin_inventory_empty(sid):
            raise ValueError('unverified pin')
        return {'state': 'not_configured'}
    validate_long_graph_block(block, sid)
    if block['url'] != runtime._personal_long_url:
        raise ValueError('unexpected destination')
    config, binding, marker, error = await bridge._archive_context(sid, raw_meta=raw_meta)
    if error or not binding or not same_instant(binding.get('created_at'), space['created_at']):
        raise ValueError('archive binding')
    if marker is None:
        if not await bridge._archive_pin_inventory_empty(sid):
            raise ValueError('unverified pin')
        return {'state': 'not_configured'}
    memory = marker['memory_id']
    target = dict(caller, space_id=sid, memory_id=memory)
    with graph_session_caller_scope(dict(target, operation=OPERATOR_HEALTH, level='read')):
        client = bridge._make_bound_client(config, timeout=8)
        result = await client.call_tool('memory_embedding_status', {'memory_id': memory})
    inv = result.get('inventory')
    if result.get('status') != 'ok' or not isinstance(inv, dict) or not bridge._archive_destination_matches(marker, inv):
        raise ValueError('unverified remote archive')
    collection = _embedding_collection_view(result.get('embedding_collection'))
    running = timestamp(result.get('running_since'))
    if rebuild:
        if collection['state'] != 'reindex_required' or running:
            raise ControlError('control_conflict')
        if not await bridge._archive_pin_current(sid, binding, block, marker):
            raise ControlError('control_conflict')
        with graph_session_caller_scope(dict(target, operation=OPERATOR_REBUILD, level='manage')):
            return await bridge._dispatch_reindex(config, memory)
    return dict(collection, documents=count(inv.get('documents')), archive_bytes=count(inv.get('archive_bytes')),
                running_since=running, last_at=timestamp(inv.get('last_at')),
                last_status=inv.get('last_status') if inv.get('last_status') in ('ok', 'error') else None,
                last_reason=inv.get('last_reason') if inv.get('last_reason') in _REINDEX_ERROR_REASONS else None)


async def inspect_space(runtime, space, caller):
    from .core_catalog import get_core_catalog
    sid = space['space_id']
    health = dict(complete=False, incidents=[])
    async def archive_index(raw_meta):
        index = await pinned_index(runtime, space, caller, raw_meta=raw_meta)
        health['index'] = index
        state = index['state']
        can_rebuild = space['_can_rebuild'] and not space['settings']['maintenance']['paused']
        if index.get('running_since'):
            health['incidents'].append(dict(kind='rebuilding', since=index['running_since']))
        elif state == 'reindex_required':
            failed = index.get('last_status') == 'error'
            reason = index.get('last_reason') if failed else index.get('reason')
            health['incidents'].append(dict(kind='rebuild_failed' if failed else 'needs_rebuild',
                reason=reason, since=index.get('last_at') if failed else None,
                rebuild=can_rebuild, inspect_first=reason == 'source_object_mismatch'))
        elif state == 'unavailable' or state == 'missing' and index.get('documents') != 0:
            health['incidents'].append(dict(kind='index_unavailable', reason=index.get('reason')))
        return state in ('ready', 'not_configured', 'reindex_required') or state == 'missing' and index.get('documents') == 0

    async def captures():
        prefix = pending_prefix(sid)
        entries = await runtime.storage.list_objects(prefix, max_keys=26)
        blocked = []
        for item in entries[:25]:
            if (not isinstance(item.get('Key'), str) or not item['Key'].startswith(prefix)
                    or count(item.get('Size')) is None or item['Size'] > MAX_PENDING_RECORD_BYTES):
                raise ValueError('unverified capture')
            record = validate_record(await runtime.storage.get_json(item['Key']), sid, item['Key'])
            if not same_instant(record['space_created_at'], space['created_at']):
                raise ValueError('unverified capture incarnation')
            # A transient model error is still retried by the projection worker.
            error = record.get('error')
            persistent = error is not None and record['failures'] >= INFERENCE_RETRY_LIMIT
            if projection_paused(record) or persistent or error in (
                    'invalid_record', 'identity_changed', 'route_refused', 'archive_unverified', 'document_unverified'):
                blocked.append(record)
        if blocked:
            oldest = min(blocked, key=lambda r: r['created_at'])
            reason = oldest.get('error')
            health['incidents'].append(dict(kind='capture_blocked', since=timestamp(oldest['created_at']),
                reason=reason if reason in ERRORS else None))
        return len(entries) <= 25

    async def live_activity():
        from .operational_observers import observed
        graph, lane = await observed(sid)
        if lane.freshness == 'fresh':
            health['running'] = lane.running
            health['queued'] = lane.queued
        # Personal and sealed spaces deliberately have no background Graph probe.
        if graph.freshness != 'fresh':
            return False
        if graph.state == 'unavailable' and graph.reason == 'unobservable':
            health['graph_probe'] = 'not_applicable'
            return True
        if graph.state == 'unavailable':
            health['incidents'].append(dict(kind='graph_unavailable', reason=graph.reason))
        return graph.state in ('known', 'not_connected', 'unavailable')

    async def sizes():
        catalog = get_core_catalog()
        if catalog:
            gauges = await catalog.core_gauges(sid)
            if gauges.get('short_available') and gauges.get('mid_available'):
                health['memory_bytes'] = gauges['short_bytes'] + gauges['mid_bytes']
    async def inspect():
        raw_meta = await runtime.storage.get(sid + '/_meta.json')
        meta = json.loads(raw_meta) if raw_meta else None
        if not isinstance(meta, dict) or not same_instant(space['created_at'], meta.get('created_at')):
            return
        # Each unavailable source affects only its own readings.
        index, pending, graph, _ = await asyncio.gather(archive_index(raw_meta), captures(), live_activity(), sizes(),
                                                         return_exceptions=True)
        health['complete'] = index is True and pending is True and graph is True
        if isinstance(index, Exception):
            health['incidents'].append(dict(kind='index_unavailable'))

    try:
        await asyncio.wait_for(inspect(), timeout=10)
    except Exception:
        logging.getLogger(__name__).debug('Space health observation incomplete')
    return health


async def enrich(runtime, spaces, caller):
    # At most four concurrent probes; a slow service cannot monopolize a tenant page.
    for space in spaces:
        space['health'] = dict(complete=False, incidents=[])
    limit = asyncio.Semaphore(4)
    async def read(space):
        async with limit:
            space['health'] = await inspect_space(runtime, space, caller)
    await asyncio.gather(*(read(s) for s in spaces))


async def request_rebuild(runtime, secret, csrf, parent, request, digest, session):
    from .auth_oidc_flows import _store_call
    from .auth_native import _store_human_transaction
    from .auth_policy import store_current_operator_grant
    from .space import SPACE_ID_REGEX
    if (type(request) is not dict or set(request) != {'space_id', 'created_at'}
            or not isinstance(request['space_id'], str) or not SPACE_ID_REGEX.fullmatch(request['space_id'])
            or timestamp(request['created_at']) is None):
        raise ControlError('control_input')
    sid = request['space_id']
    def allowed(q, current):
        grant = store_current_operator_grant(q, current, runtime)
        tenant = current['tenant_id']
        scoped = q.scoped(tenant)
        row = scoped.get('spaces', (sid,))
        if scoped.get('space_maintenance', (tenant, sid)) or scoped.get('tenant_maintenance', (tenant,)):
            return False
        return (grant is not None and grant['revoked_at'] is None and row is not None
                and row['status'] == 'active' and row['retired_at'] is None and row['kind'] == 'common'
                and not row['mesh_bound'] and row['mesh_transition_id'] is None and row['created_at'] == request['created_at'])
    # A replay returns the public receipt, never a second Graph dispatch.
    first = await _store_call(runtime.authority, _store_human_transaction, runtime.authority, secret, csrf,
        runtime.clock(), parent, 'operator_archive_rebuild_request', 'space', sid,
        lambda q, current: {'dispatch': True}, session_check=allowed, retry=(digest, '{"status":"committed"}'))
    if not first.get('dispatch'):
        return {'status': 'unconfirmed'}
    caller = dict(user_id=session['user_id'], session_id=session['session_id'], binding_id=session['connection_id'])
    try:
        result = await pinned_index(runtime, request, caller, rebuild=True)
    except (ValueError, OSError):
        raise ControlError('control_state') from None
    return {'status': 'completed' if result.get('phase') == 'verified' and result.get('activated') else 'unconfirmed'}
