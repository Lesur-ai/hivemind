"""Complete common-space restore using the existing store maintenance owner."""
import asyncio
import json
import re
from uuid import UUID, uuid4, uuid5

from hivemind_authority.loader import offload_read
from hivemind_authority.protocol import Audit, normalize_instant, same_instant
from hivemind_inference.space_archive import canonical, require
from hivemind_inference.space_archive_files import file_io, small
from . import complete_backup as full
from .store_space_backup import (ready, _run, _secret, _stage, DRAIN_TIMEOUT, resume as resume_maintenance, _holds_pause,
                                 actor, is_local_actor, local_window)
from .store_maintenance import (pause_and_drain, maintenance_status,
                                runtime_core_fence, _check_core_fence)

FIELDS = frozenset({'tenant_id', 'space_id', 'space_created_at', 'operation_id',
                    'memory_id', 'request_sha256', 'action'})


def preparation(q, row):
    """The retained store preparation, never an archive-supplied marker."""
    event = q.store._db.execute("SELECT * FROM audit_events WHERE action='space_prepare' "
        "AND target_kind='space' AND target_id=? AND outcome='success' ORDER BY seq DESC LIMIT 1",
        (row['space_id'],)).fetchone()
    if event is not None:
        detail = json.loads(event['detail'])
        if (((event['actor_kind'], event['credential_kind']) == ('user', 'session')
                 or (event['actor_kind'], event['credential_kind']) == ('system', 'local_declared')
                 and event['actor_id'] == event['credential_id'])
                and detail.get('reason') == 'backup.restore:'+row['created_at']
                and re.fullmatch('[a-f0-9]{64}', detail.get('object_digest', ''))):
            return dict(event)
    return None


def _same_preparer(saved, info):
    """Browser: the same user. Local: any local caller, who all hold profile L (#2914)."""
    if is_local_actor(info):
        return saved['credential_kind'] == 'local_declared'
    return saved['actor_kind'] == 'user' and saved['actor_id'] == info['user_id']


def _target(q, info, sid, now, incarnation=None, runtime=None, request_digest=None):
    from .auth_policy import store_browser_operator
    if is_local_actor(info):
        local_window(q, info)
    else:
        require(store_browser_operator(q, info, now, runtime), 'backup_authority_refused')
    tenant = q.scoped(info['tenant_id'])
    row = tenant.get('spaces', (sid,))
    grants = [g for g in tenant.scan('grants') if g['scope_kind'] == 'space' and g['scope_id'] == sid]
    if incarnation is None:
        if row is not None:
            # A retired (deleted) identifier has no restore preparation: refused.
            saved = preparation(q, row)
            require(saved is not None and _same_preparer(saved, info)
                    and (request_digest is None or json.loads(saved['detail'])['object_digest'] == request_digest),
                    'backup_restore_target')
            return _target(q, info, sid, now, row['created_at'], runtime=runtime)
        # Space IDs are deployment-wide, including another tenant's preparing
        # row with no objects yet. Refuse before creating any backup artifact.
        for tenant_row in q.scan('tenants'):
            view = q.scoped(tenant_row['tenant_id'])
            require(view.get('spaces', (sid,)) is None and not any(g['scope_kind'] == 'space'
                    and g['scope_id'] == sid for g in view.scan('grants')), 'backup_restore_target')
    else:
        require(row is not None and row['kind'] == 'common' and row['status'] == 'preparing'
                and same_instant(row['created_at'], incarnation) and not row.get('mesh_bound')
                and not row.get('mesh_transition_id'), 'backup_restore_target')
        if is_local_actor(info):
            # No grant exists under ``off``: the retained local restore preparation binds the row.
            saved = preparation(q, row)
            require(saved is not None and _same_preparer(saved, info) and not grants, 'backup_authority_refused')
            return row
        require(any(g['subject_kind'] == 'user' and g['subject_id'] == info['user_id']
                    and g['created_by'] == info['user_id'] and g['level'] == 'manage'
                    and g['revoked_at'] is None for g in grants), 'backup_authority_refused')
    return row


def admit_operator(runtime, info, sid, request_digest=None):
    from .memory_id import reserved_space_error
    require(runtime is not None and type(sid) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', sid)
            and not reserved_space_error(sid), 'backup_restore_target')
    ready(runtime)
    require(is_local_actor(info) or runtime.browser_operator(info), 'backup_authority_refused')
    def read(q):
        row = _target(q, info, sid, runtime.clock(), runtime=runtime, request_digest=request_digest)
        tenant = q.scoped(info['tenant_id'])
        require(not tenant.scan('tenant_maintenance') and not tenant.scan('space_maintenance'), 'backup_restore_not_ready')
        from hivemind_authority.export import unsettled_scopes
        require(not unsettled_scopes(q.store, {s['space_id'] for s in tenant.scan('spaces')}), 'backup_restore_not_ready')
        return row
    return runtime.authority.read(None, read)


def _event_id(operation):
    return str(uuid5(UUID(operation), 'restore'))


def _cut(runtime, info, attempt, *, admitted=False):
    ready(runtime)
    state = maintenance_status(runtime.authority, _secret(), info['tenant_id'],
        at=runtime.clock(), operation_id=attempt['operation_id'])
    require(state['scopes'] == ['*'] and state['mode'] == 'all'
            and state['pending'] == int(admitted), 'backup_restore_not_ready')
    runtime.authority.read(None, lambda q: _target(q, info, attempt['space_id'],
                        runtime.clock(), attempt['space_created_at'], runtime=runtime))


def _detail(info, attempt, header):
    common = dict(space_id=attempt['space_id'], space_created_at=attempt['space_created_at'],
        operation_id=attempt['operation_id'], request_sha256=attempt['request_sha256'],
        namespaces=header['namespaces'], tenant_id=info['tenant_id'])
    if is_local_actor(info):
        return dict(common, local_actor_id=info['local_actor_id'], mode_epoch=info['mode_epoch'],
                    origin_instance_id=info['origin_instance_id'])
    return dict(common, user_id=info['user_id'], session_id=info['session_id'])


def _audit(runtime, info, attempt, header, outcome):
    # Audit detail has a closed scalar grammar. Keep the exact restore binding
    # in its existing canonical reason field, rather than widening that grammar.
    detail = dict(space_id=attempt['space_id'], operation_id=attempt['operation_id'],
        object_digest=attempt['request_sha256'], reason=canonical(_detail(info, attempt, header)).decode())
    base = _event_id(attempt['operation_id'])
    identifier = base if outcome == 'committed' else str(uuid5(UUID(base), outcome))
    if outcome != 'committed':
        detail['settles_event_id'] = base
    fence = runtime_core_fence(runtime)
    if outcome == 'attempted':
        detail.update(core_instance_id=fence[0], core_term=fence[1])
    at = runtime.clock()
    event = Audit(identifier, at, *actor(info),
                  'backup.restore', 'space', attempt['space_id'], outcome, canonical(detail).decode())
    if outcome == 'attempted':
        _cut(runtime, info, attempt)
        version = runtime.authority.store_version
        def admitted(q):
            _check_core_fence(q, fence, at)
            _target(q, info, attempt['space_id'], at, attempt['space_created_at'], runtime=runtime)
            row = q.scoped(info['tenant_id']).get('tenant_maintenance', (info['tenant_id'],))
            require(row is not None and row['operation_id'] == attempt['operation_id']
                    and row['mode'] == 'all', 'backup_restore_not_ready')
        runtime.authority.transact(None, version, event, admitted)
    elif outcome == 'committed':
        if is_local_actor(info):
            return _local_activate(runtime, info, attempt, event, fence, at)
        from .auth_spaces import store_activate_space
        store_activate_space(runtime.authority, None, None, at, event.event_id,
            attempt['space_id'], attempt['space_created_at'], info=info, restore_audit=event, core_fence=fence)
    else:
        runtime.authority.append_audit(event)


def _local_prepare(runtime, info, sid, incarnation, request_digest, policy):
    """Reserve a never-used identifier for a local import (#2914).

    The ``off`` counterpart of ``store_prepare_space`` for a restore: no grant
    exists under ``off``, so the audited preparation (local actor, restore
    reason, archive digest) is what binds the row; ``preparation()`` reads it
    and the startup reconciler leaves the row and its cut alone.
    """
    from hivemind_authority.protocol import Audit, canonical_utc
    from .auth_spaces import encode, _slug_reserved
    require(canonical_utc(incarnation) and incarnation <= runtime.clock(), 'backup_metadata_invalid')
    policy = dict(policy)
    threshold, archive = policy.get('mid_file_threshold_bytes'), policy.get('mid_archive_enabled')
    require(set(policy) <= {'mid_file_threshold_bytes', 'mid_archive_enabled'}, 'backup_metadata_invalid')
    now = runtime.clock()
    def prepare(q):
        local_window(q, info)
        _target(q, info, sid, now, runtime=runtime)
        require(not _slug_reserved(q, sid), 'backup_restore_target')
        q.scoped(info['tenant_id']).put('spaces', dict(space_id=sid, tenant_id=info['tenant_id'], owner_user_id=None,
            kind='common', status='preparing', created_at=incarnation, status_changed_at=now, retired_at=None,
            mid_file_threshold_bytes=threshold, mid_archive_enabled=None if archive is None else int(archive)))
    detail = encode(dict(space_id=sid, object_digest=request_digest, reason='backup.restore:'+incarnation)).decode()
    runtime.authority.transact(None, runtime.authority.store_version, Audit(str(uuid4()), now, *actor(info),
        'space_prepare', 'space', sid, 'success', detail), prepare)


def _local_activate(runtime, info, attempt, event, fence, at):
    """Activate a local import with its committed restore audit, in one transaction."""
    from hivemind_authority.core_lease import check_in_transaction
    from .auth_spaces import _apply_space_transition
    def change(q):
        check_in_transaction(q.store._db, *fence, at)
        row = _target(q, info, attempt['space_id'], at, attempt['space_created_at'], runtime=runtime)
        require(row['status_changed_at'] <= at, 'backup_restore_target')
        _apply_space_transition(q.scoped(info['tenant_id']), row, 'space_activate', at)
    runtime.authority.transact(None, runtime.authority.store_version, event, change)


async def authorize(runtime, value):
    """Core's current proof of one admitted archive and virgin destination."""
    from .control_errors import ControlError
    try:
        require(type(value) is dict and set(value) == FIELDS)
        operation = value['operation_id']
        require(str(UUID(operation)) == operation and value['action'] in ('preflight', 'restore'))
        base = _event_id(operation)
        def read(q):
            row = q.audit_event(str(uuid5(UUID(base), 'attempted')))
            require(row is not None and row['action'] == 'backup.restore' and row['outcome'] == 'attempted'
                    and q.audit_event(base) is None and q.audit_event(str(uuid5(UUID(base), 'refused'))) is None)
            event_detail = json.loads(row['detail'])
            require((event_detail.get('core_instance_id'), event_detail.get('core_term')) == runtime_core_fence(runtime))
            detail = json.loads(event_detail['reason'])
            for name in ('tenant_id', 'space_id', 'space_created_at', 'request_sha256', 'operation_id'):
                require(value[name] == detail[name])
            require(value['memory_id'] in detail['namespaces'].values())
            if 'local_actor_id' in detail:
                info = dict(type='local', tenant_id=detail['tenant_id'], local_actor_id=detail['local_actor_id'],
                            mode_epoch=detail['mode_epoch'], origin_instance_id=detail['origin_instance_id'])
            else:
                info = dict(type='auth17', mode='browser', tenant_id=detail['tenant_id'],
                    user_id=detail['user_id'], session_id=detail['session_id'], binding_id=None)
            require((row['actor_kind'], row['actor_id'], row['credential_kind'], row['credential_id']) == actor(info))
            return info, detail
        info, detail = await offload_read(runtime.authority, runtime.authority.read, None, read)
        await offload_read(runtime.authority, _cut, runtime, info, detail, admitted=True)
        snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
        return dict(decision='allowed', memory_ids=[value['memory_id']],
            auth_mode=snapshot.deployment['auth_mode'], auth_mode_epoch=snapshot.deployment['auth_mode_epoch'])
    except Exception:
        raise ControlError('control_authority') from None


async def admit(runtime, info, authorization, header, objects, snapshots, request_digest, workspace):
    sid = header['space_id']
    row = await offload_read(runtime.authority, admit_operator, runtime, info, sid, request_digest)
    await file_io(full.validate_contents, header, objects, snapshots)
    await file_io(full.require_destination_limits, header, objects)
    meta = full.restore_constraints(header, objects)
    require(sid+'/_rules.md' in objects and all(
        sid+'/'+key in objects and small(objects[sid+'/'+key]['content']) == b''
        for key in ('live/.keep', 'bank/.keep')), 'backup_metadata_invalid')
    try:
        incarnation = normalize_instant(meta['created_at'])
    except (ValueError, KeyError, TypeError):
        raise full.ArchiveError('backup_metadata_invalid') from None
    marker = dict(space_id=sid, created_at=incarnation, request_digest=request_digest)
    require(row is None or same_instant(row['created_at'], incarnation), 'backup_restore_target')
    await full.target_empty(full.get_storage(), header, scoped=True, preparation=marker if row is not None else None)
    from .backup import backup_restore_origin
    attempt = dict(backup_id=sid+'/full-'+uuid4().hex, space_id=sid, tenant_id=info['tenant_id'],
        space_created_at=incarnation, request_sha256=request_digest, operation_id=str(uuid4()),
        timestamp=full.now(), state='restore_preparing', kind='restore', authority='store',
        coverage='SHORT/MID/LONG', format=header['format'], product_version=full.__version__,
        catalog_restore_origin=backup_restore_origin('sha256:'+request_digest, authorization,
                                                   captured_at=header['captured_at']))
    # Round 3 F1: the rewritten activation is built and checked against its
    # destination before any preparation or pause; the restore writes it as is.
    activation = await file_io(full.activation_value, header, objects, attempt['catalog_restore_origin'])
    from .auth_spaces import store_prepare_space
    from .locks import get_lock_manager
    policy = header.get('mid_policy', {})
    async with get_lock_manager().space_lifecycle(sid):
        row = await offload_read(runtime.authority, admit_operator, runtime, info, sid, request_digest)
        await full.target_empty(full.get_storage(), header, scoped=True, preparation=marker if row is not None else None)
        if row is None and is_local_actor(info):
            await _run(runtime, _local_prepare, runtime, info, sid, incarnation, request_digest, policy)
        elif row is None:
            await _run(runtime, store_prepare_space, runtime.authority, None, None, runtime.clock(),
                str(uuid4()), sid, info=info, restore_incarnation=incarnation, restore_digest=request_digest,
                **policy)
        else:
            require(all(row[key] == policy.get(key) for key in ('mid_file_threshold_bytes', 'mid_archive_enabled')),
                    'backup_restore_target')
        await _stage(runtime, info, attempt, 'restore_preparing')
    full.owned_job(runtime.remote, restore(runtime, dict(info), attempt, header, objects, snapshots, workspace,
                                           activation_ready=activation), attempt['backup_id'])
    return dict(status='accepted', **attempt)


async def restore(runtime, info, attempt, header, objects, snapshots, workspace, *, activation_ready):
    from .auth_spaces import store_prepare_marker
    from .locks import get_lock_manager
    from . import analytics
    storage, sid = full.get_storage(), attempt['space_id']
    operation, tenant = attempt['operation_id'], info['tenant_id']
    paused = admitted = effected = False
    async def resume():
        await resume_maintenance(runtime, attempt)
    try:
        async with get_lock_manager().space_lifecycle(sid):
            ready(runtime)
            await offload_read(runtime.authority, runtime.authority.read, None,
                lambda q:_target(q,info,sid,runtime.clock(),attempt['space_created_at'],runtime=runtime))
            paused = True
            await pause_and_drain(runtime, _secret(), tenant, ['*'], operation_id=operation,
                                   mode='all', reason='complete space restore')
            deadline = asyncio.get_running_loop().time()+DRAIN_TIMEOUT
            while True:
                state = await offload_read(runtime.authority, maintenance_status, runtime.authority,
                    _secret(), tenant, at=runtime.clock(), operation_id=operation)
                if state['capture_ready'] and not state['pending']: break
                require(asyncio.get_running_loop().time() < deadline, 'backup_restore_not_ready')
                await asyncio.sleep(.25)
            await full.target_empty(storage, header, scoped=True, preparation=dict(
                space_id=sid, created_at=attempt['space_created_at'], request_digest=attempt['request_sha256']))
            await full.settled(store_prepare_marker(storage, sid, attempt['space_created_at'],
                                                   request_digest=attempt['request_sha256']))
            await _run(runtime, _audit, runtime, info, attempt, header, 'attempted'); admitted = True
            context = {key:attempt[key] for key in ('tenant_id','space_id','space_created_at','request_sha256')}
            for role,memory in header['namespaces'].items():
                await full.long_call('preflight', memory, operation, snapshots[role],
                                     workspace=workspace, native=context)
            await _stage(runtime, info, attempt, 'restoring')
            await offload_read(runtime.authority, _cut, runtime, info, attempt, admitted=True)
            effected = True
            activation = sid+'/_meta.json'
            # SQLite: Graph owns the LONG namespaces; Core writes only its own (#2914).
            graph_owned = full.graph_owned_namespaces()
            for key,value in objects.items():
                if key in (activation,sid+'/_catalog_transition.json') or key.startswith(sid+'/_prepare/'):
                    continue
                if graph_owned and not key.startswith(sid+'/'):
                    continue
                await offload_read(runtime.authority, _cut, runtime, info, attempt, admitted=True)
                await full.settled(full.put_object(storage, key, value))
                await full.verify_object(storage, key, value)
            for role,memory in header['namespaces'].items():
                if graph_owned:
                    await offload_read(runtime.authority, _cut, runtime, info, attempt, admitted=True)
                    await full.long_objects('restore', memory, operation, workspace=workspace,
                                            native=context, objects=objects)
                await full.long_call('restore', memory, operation, snapshots[role], workspace=workspace, native=context)
            await offload_read(runtime.authority, _cut, runtime, info, attempt, admitted=True)
            await full.settled(full.put_object(storage, activation, activation_ready))
            await full.verify_object(storage, activation, activation_ready)
            await _run(runtime, _audit, runtime, info, attempt, header, 'committed'); admitted = False
            from .space_agents import forget
            forget(sid)  # #2243: the restored incarnation starts without remembered agents.
            analytics.space_changed(sid)
        await resume(); paused = False
        await _stage(runtime, info, attempt, 'restored')
    except BaseException as error:
        attempt['reason'] = (str(error) if isinstance(error, full.ArchiveError) else
            'backup_restore_interrupted' if isinstance(error, asyncio.CancelledError) else 'backup_restore_failed')
        if paused:
            try:
                paused = await _run(runtime, _holds_pause, runtime, attempt)
            except Exception:
                pass
        if not effected:
            try:
                if admitted:
                    await _run(runtime, _audit, runtime, info, attempt, header, 'refused'); admitted = False
                if paused:
                    await resume(); paused = False
            except Exception:
                pass
        try:
            await _stage(runtime, info, attempt, 'recovery_required' if paused else 'failed')
        except Exception:
            pass
        raise
    finally:
        workspace.close()
