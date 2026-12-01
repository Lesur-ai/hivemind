"""Complete local common-space captures using the existing store write cut."""
import asyncio
from hashlib import sha256
from uuid import UUID, uuid4, uuid5

from hivemind_authority.loader import offload_read
from hivemind_authority.protocol import Audit, StoreError, same_instant
from hivemind_authority.snapshot_remote import _settle
from hivemind_inference.space_archive import canonical, require
from hivemind_inference.space_archive_files import Workspace, file_io, digest, size, small, encode_files, decode_files

from . import complete_backup as full
from .store_maintenance import maintenance_status, pause_and_drain, resume_operation, runtime_core_fence


FIELDS = frozenset({'tenant_id', 'space_id', 'space_created_at', 'operation_id', 'memory_id'})
# Same waiting horizon as the existing internal LONG archive transfer.
DRAIN_TIMEOUT = 1800


def is_local_actor(info):
    return type(info) is dict and info.get('type') == 'local'


def local_actor(runtime):
    """The store-bound ``off`` caller as a complete-backup actor (#2914).

    Its authority is profile L on an active common space of the default tenant
    (AUTH_LOCAL_NONE_V170 §5), never admin and never a user or session. The
    value pins the admitted mode window; every later read rechecks it.
    """
    from ..auth.context import get_local_caller
    from .local_mode import current_mode_state
    caller, state = get_local_caller(), current_mode_state()
    require(runtime is not None and getattr(runtime, '_store_only', False) and caller is not None
            and state is not None and state.store_bound and state.mode == 'off'
            and (caller.mode_epoch, caller.origin_instance_id) == (state.epoch, state.origin_instance_id),
            'backup_authority_refused')
    info = dict(type='local', tenant_id=None, local_actor_id=caller.local_actor_id,
                mode_epoch=state.epoch, origin_instance_id=state.origin_instance_id)
    def tenant(q):
        local_window(q, info)
        return q.default_tenant_id
    info['tenant_id'] = runtime.authority.read(None, tenant)
    return info


def local_window(q, info):
    """The store still serves the exact ``off`` window this actor was admitted in."""
    require((q.auth_mode, q.auth_mode_epoch, q.instance_id) == ('off', info['mode_epoch'], info['origin_instance_id'])
            and q.default_tenant_id is not None and len(q.scan('tenants')) == 1
            and info['tenant_id'] in (None, q.default_tenant_id), 'backup_authority_refused')


def actor(info):
    """Audit actor fields: the local declared actor, or the browser session."""
    if is_local_actor(info):
        return ('system', info['local_actor_id'], 'local_declared', info['local_actor_id'])
    return ('user', info['user_id'], 'session', info['session_id'])


def _local_off_admitted():
    from .local_mode import current_mode_state
    state = current_mode_state()
    return state is not None and state.store_bound and state.mode == 'off'


def common_space(runtime, info, space_id, *, action='read', operator=False):
    from ..auth.backup_authority import require_authority
    from ..auth.context import is_browser
    if is_local_actor(info):
        def read(q):
            local_window(q, info)
            row = q.scoped(info['tenant_id']).get('spaces', (space_id,))
            require(row is not None and row['kind'] == 'common' and row['status'] == 'active'
                    and not row.get('mesh_bound') and not row.get('mesh_transition_id'), 'backup_authority_refused')
            return row
        return runtime.authority.read(None, read)
    require(is_browser(info) and getattr(runtime, 'authority', None) is not None,
            'backup_profile_unavailable')
    row = runtime.authority_reader().scoped(info['tenant_id']).get('spaces', (space_id,))
    if row is not None and row['status'] == 'preparing' and action == 'read':
        # A native import has reserved its target but deliberately has not yet
        # activated it. Its current operator/creator can follow the real attempt.
        from .store_space_restore import _target
        runtime.authority.read(None, lambda q:_target(q,info,space_id,runtime.clock(),row['created_at'],runtime=runtime))
        return row
    require_authority(space_id, action, operator=operator, _identity=info, store_mode=True)
    require(row is not None and row['status'] == 'active' and row['kind'] == 'common'
            and not row.get('mesh_bound') and not row.get('mesh_transition_id'), 'backup_profile_unavailable')
    return row


def prove_incarnation(runtime, info, expected, *, action='read'):
    from ..auth.context import is_local
    current = (local_spaces(runtime, expected['space_id']).get(expected['space_id']) if is_local(info)
               else common_space(runtime, info, expected['space_id'], action=action))
    require(current is not None, 'backup_authority_refused')
    require(current['created_at'] == expected['created_at']
            and current['status_changed_at'] == expected['status_changed_at'], 'backup_authority_refused')


def local_backup_runtime():
    from ..auth.context import get_local_caller
    from .auth_runtime import get_auth_runtime
    from .local_mode import current_mode_state
    state = current_mode_state()
    if get_local_caller() is None or state is None or not state.store_bound:
        return None
    runtime = get_auth_runtime()
    require(runtime is not None and getattr(runtime, '_store_only', False), 'backup_authority_refused')
    return runtime


def local_spaces(runtime, space_id='', *, restoring=False):
    """Active common spaces under ``off``; with ``restoring``, also a target a
    local import reserved and has not activated yet, so its attempt stays
    observable (#2950 round 1 F2). Only a preparation bound to an audited local
    restore qualifies, never an arbitrary preparing row."""
    from ..auth.context import get_local_caller
    from .local_mode import current_mode_state
    caller, state = get_local_caller(), current_mode_state()

    def listed(q, row):
        if (row is None or row['kind'] != 'common' or row.get('mesh_bound')
                or row.get('mesh_transition_id')):
            return False
        if row['status'] == 'active':
            return True
        if restoring and row['status'] == 'preparing':
            from .store_space_restore import preparation
            event = preparation(q, row)
            return event is not None and event['credential_kind'] == 'local_declared'
        return False

    def read(q):
        require(caller is not None and state is not None and state.store_bound
                and (q.auth_mode, q.auth_mode_epoch, q.instance_id) == ('off', caller.mode_epoch, caller.origin_instance_id)
                and (state.mode, state.epoch, state.origin_instance_id) == ('off', caller.mode_epoch, caller.origin_instance_id)
                and q.default_tenant_id is not None, 'backup_authority_refused')
        scoped = q.scoped(q.default_tenant_id)
        candidates = (scoped.get('spaces', (space_id,)),) if space_id else scoped.scan('spaces')
        return {row['space_id']: row for row in candidates if listed(q, row)}
    return runtime.authority.read(None, read)


async def visible_incarnation(runtime, rows, spaces):
    """Discard unrelated rows before their metadata reaches a caller."""
    from .backup_incarnation import matches_attempt, matches_metadata, matches_restore
    storage = runtime.storage
    visible = []
    metadata = {}
    for row in rows:
        backup_id = row['backup_id']
        sid, stamp = backup_id.split('/', 1)
        space = spaces.get(sid)
        if space is None:
            continue
        if stamp.startswith('full-'):
            if (not matches_attempt(row, backup_id, space) or row.get('kind') == 'restore'
                    and not await matches_restore(storage, runtime, row, space)):
                continue
        else:
            try:
                if sid not in metadata:
                    metadata[sid] = await storage.get_json(f'{sid}/_meta.json')
                meta = await storage.get_json(f'_backups/{backup_id}/_meta.json')
            except (OSError, ValueError, TypeError):
                continue
            if metadata[sid] is None or not matches_metadata(meta, space, metadata[sid]):
                continue
        visible.append(row)
    return visible


def browser_row_actions(row, *, read, manage, q=None):
    """Presentation hint for one listed row (#1994); never an authority.

    Every action re-proves current authority at its own boundary. A hint may
    be conservative but is never true where that boundary, in the same
    authority state, refuses: ``restore`` stays unavailable in browser
    sessions (D2), delete needs current source ``manage`` (D1). ``q`` is
    the same authority view as the rights: the delete boundary refuses a
    store attempt whose operation still holds its maintenance pause.
    """
    stamp, state = row['backup_id'].split('/', 1)[1], row.get('state')
    if not stamp.startswith('full-'):
        from .backup import _COMPACTION_BACKUP_TIMESTAMP
        legacy = state == 'legacy'
        download = read and legacy
        delete = manage and legacy and not _COMPACTION_BACKUP_TIMESTAMP.fullmatch(stamp.split('/', 1)[0])
    else:
        # complete_backup.download refuses a non-manager when the archived
        # meta carries a restore authorizer; only an attested absence lets
        # a reader see the action.
        download = read and state == 'complete' and (manage or row.get('restore_authorizer') is False)
        # The Installation gate is unbound on store deployments: only store
        # attempts have a browser delete protection owner.
        delete = (manage and row.get('authority') == 'store'
                  and state in ('complete', 'failed', 'restored') and not _pause_held(q, row))
    return dict(download=download is True, delete=delete is True, restore=False)


def _stage_event_id(operation_id, state, outcome):
    return str(uuid5(UUID(operation_id), state+':'+outcome))


def _annotate_requesters(runtime, info, q, now, readable, rows):
    """Project only names backed by the original capture audit event."""
    from .auth_policy import store_browser_operator
    from .auth_user import normalize_user_display_name

    candidates = [row for row in rows if row.get('authority') == 'store'
                  and row.get('kind') != 'restore' and row.get('space_id') in readable]
    if not candidates:
        return

    def read(audit):
        # Bind the audit lookup to the same authority version that admitted
        # these rows. A concurrent grant or identity change suppresses names.
        if audit.store_version != q.store_version:
            return {}
        tenant_id = info['tenant_id']
        scoped = q.scoped(tenant_id)
        operator = store_browser_operator(q, info, now, runtime)
        names = {}
        for row in candidates:
            sid = row['space_id']
            backup_id = row['backup_id']
            space = scoped.get('spaces', (sid,))
            if (row.get('tenant_id') != tenant_id or backup_id.split('/', 1)[0] != sid
                    or space is None or not same_instant(row.get('space_created_at'), space['created_at'])):
                continue
            operation = row.get('operation_id')
            try:
                event_id = _stage_event_id(operation, 'preparing', 'committed') if isinstance(operation, str) else None
            except ValueError:
                continue
            if event_id is None:
                continue
            event = audit.audit_event(event_id)
            if (event is None or event['action'] != 'backup.capture' or event['outcome'] != 'committed'
                    or event['target_kind'] != 'backup' or event['target_id'] != backup_id
                    or event['actor_kind'] != 'user' or event['credential_kind'] != 'session'
                    or event['at_utc'] < space['created_at']):
                continue
            actor = event['actor_id']
            if actor != info['user_id'] and not operator:
                continue
            member = scoped.get('tenant_members', (tenant_id, actor))
            user = scoped.get('users', (actor,))
            if (member is not None and member['revoked_at'] is None
                    and user is not None and user['status'] in ('active', 'pending')
                    and (name := normalize_user_display_name(user.get('display_name')))):
                names[backup_id] = name
        return names

    try:
        names = runtime.authority.read(None, read)
    except Exception:
        # Attribution is optional. Do not discard an otherwise readable list.
        return
    for row in candidates:
        if row['backup_id'] in names:
            row['requested_by'] = names[row['backup_id']]


def annotate_scoped(runtime, info, space_id, result):
    """Per-row hints for the scoped list, from one current-rights read."""
    from .auth_policy import store_browser_actions
    try:
        q, now = runtime.authority_reader(), runtime.clock()
        row = q.scoped(info['tenant_id']).get('spaces', (space_id,))
        active = (row is not None and row['status'] == 'active' and row['kind'] == 'common'
                  and not row.get('mesh_bound') and not row.get('mesh_transition_id'))
        actions = store_browser_actions(q, info, now, space_id, ('manage', 'read')) if active else frozenset()
    except Exception:
        q, actions = None, frozenset()
    for backup in result.get('backups', ()):
        backup['browser_actions'] = browser_row_actions(
            backup, read='read' in actions, manage='manage' in actions, q=q)
    if 'read' in actions:
        _annotate_requesters(runtime, info, q, now, {space_id}, result['backups'])
    return result


def ready(runtime):
    # The browser route is ready only under ``on``; a store-bound ``off``
    # deployment serves the same store cut to its local actor (#2914).
    require(runtime.state == 'ready' and (runtime.native_route_ready or _local_off_admitted()),
            'backup_profile_unavailable')
    runtime._core_lease.lease.check(*runtime_core_fence(runtime), runtime.clock())


async def list_visible(runtime, info):
    """The existing Portal catalogue, scoped to current common-space rights."""
    from ..auth.context import is_browser
    from .auth_policy import store_browser_actions, store_browser_operator
    from .backup import get_backup_service
    require(is_browser(info), 'backup_authority_refused')
    await offload_read(runtime.authority, ready, runtime)
    def visible(q, now):
        operator = store_browser_operator(q, info, now, runtime)
        readable, writable, managers, active = set(), set(), set(), set()
        for row in q.scoped(info['tenant_id']).scan('spaces'):
            sid = row['space_id']
            if row['kind'] != 'common' or row.get('mesh_bound') or row.get('mesh_transition_id'):
                continue
            if row['status'] == 'active':
                actions = store_browser_actions(q, info, now, sid, ('manage','read','write'))
                if 'read' in actions: readable.add(sid); active.add(sid)
                if operator and 'write' in actions: writable.add(sid)
                if 'manage' in actions: managers.add(sid)
            elif row['status'] == 'preparing' and operator:
                from .store_space_restore import _target
                try:
                    _target(q,info,sid,now,row['created_at'],runtime=runtime)
                except Exception:
                    continue
                readable.add(sid)
        return readable, writable, operator, managers, active
    def initial_visibility():
        q = runtime.authority_reader()
        scoped = q.scoped(info['tenant_id'])
        return {sid: scoped.get('spaces', (sid,)) for sid in visible(q, runtime.clock())[0]}
    initial = await offload_read(runtime.authority, initial_visibility)
    entries = []
    for sid in sorted(initial):
        result = await get_backup_service().list_backups(sid)
        require(result.get('status') == 'ok', 'backup_status_unverifiable')
        entries.extend(result['backups'])
    rows = await visible_incarnation(runtime, await full.enrich(entries), initial)
    # All storage awaits precede the final current-rights/private projection.
    def publish():
        from .models import backup_origin_view
        q, now = runtime.authority_reader(), runtime.clock()
        readable, writable, operator, managers, active = visible(q, now)
        scoped = q.scoped(info['tenant_id'])
        still_readable = {sid for sid in readable & initial.keys()
                          if scoped.get('spaces', (sid,)) == initial[sid]}
        selected = [dict(row) for row in rows if row['backup_id'].split('/',1)[0] in still_readable]
        for row in selected:
            sid = row['backup_id'].split('/',1)[0]
            if row.get('catalog_restore_origin') is not None:
                row['catalog_restore_origin'] = backup_origin_view(row['catalog_restore_origin'],
                    include_authorizer=sid in managers)
            # A preparing import target is followable, never actionable.
            row['browser_actions'] = browser_row_actions(row, read=sid in active, manage=sid in managers, q=q)
        _annotate_requesters(runtime, info, q, now, active, selected)
        return dict(status='ok',backups=selected,total=len(selected),browser_backup=dict(
            can_import=operator,create_spaces=sorted(writable)))
    return await offload_read(runtime.authority, publish)


async def _run(runtime, call, *args, **kwargs):
    return await _settle(asyncio.create_task(offload_read(runtime.authority, call, *args, **kwargs)))


async def _bindings(runtime, tenant_id, sid, incarnation):
    row = (await offload_read(runtime.authority, runtime.authority_reader)).scoped(tenant_id).get('spaces', (sid,))
    require(row is not None and row['kind'] == 'common' and row['status'] == 'active'
            and not row.get('mesh_bound') and not row.get('mesh_transition_id')
            and same_instant(row['created_at'], incarnation), 'backup_binding_changed')
    storage = full.get_storage()
    meta = await storage.get_json(sid+'/_meta.json')
    require(type(meta) is dict and same_instant(meta.get('created_at'), incarnation), 'backup_binding_changed')
    objects = {}
    pins = await storage.list_objects(sid+'/_mid_archive_bindings/', max_keys=3)
    require(len(pins) <= 1, 'backup_binding_unqualified')
    for pin in pins:
        objects[pin['Key']] = await full.read_object(storage, pin['Key'], full.MAX_JSON)
    namespaces = full.bindings(sid, meta, objects)
    for memory in namespaces.values():
        require(await full.GraphBridgeService()._local_memory_namespace_error(memory) is None,
                'backup_namespace_refused')
    archive = row['mid_archive_enabled']
    policy = dict(mid_file_threshold_bytes=row['mid_file_threshold_bytes'],
                  mid_archive_enabled=None if archive is None else bool(archive))
    return meta, namespaces, policy


def _secret():
    from .embedded_secret import resolve_embedded_token
    value = resolve_embedded_token(full.get_settings(), generate=False)
    require(bool(value), 'backup_long_unavailable')
    return value


def _status(runtime, tenant_id, sid, operation):
    ready(runtime)
    state = maintenance_status(runtime.authority, _secret(), tenant_id,
                               at=runtime.clock(), operation_id=operation)
    require(state['scopes'] == [sid] and state['mode'] == 'all', 'backup_capture_not_ready')
    return state


def _cut(runtime, tenant_id, sid, operation):
    state = _status(runtime, tenant_id, sid, operation)
    require(state['capture_ready'] and not state['pending'], 'backup_capture_not_ready')
    return state


async def _wait_for_cut(runtime, tenant_id, sid, operation):
    deadline = asyncio.get_running_loop().time() + DRAIN_TIMEOUT
    delay = .25
    while True:
        state = await offload_read(runtime.authority, _status, runtime, tenant_id, sid, operation)
        if state['capture_ready'] and not state['pending']:
            return
        remaining = deadline - asyncio.get_running_loop().time()
        require(remaining > 0, 'backup_capture_not_ready')
        await asyncio.sleep(min(delay, remaining))
        delay = min(delay * 2, 5)


async def authorize_export(runtime, value):
    """READ proof for one Core-derived namespace under its exact source cut."""
    require(type(value) is dict and set(value) == FIELDS, 'backup_transport_refused')
    from .control_errors import ControlError
    try:
        require(str(UUID(value['operation_id'])) == value['operation_id'])
        await offload_read(runtime.authority, _cut, runtime, value['tenant_id'],
                           value['space_id'], value['operation_id'])
        _, namespaces, _ = await _bindings(runtime, value['tenant_id'], value['space_id'], value['space_created_at'])
        require(value['memory_id'] in namespaces.values(), 'backup_namespace_refused')
        snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
        return dict(decision='allowed', memory_ids=[value['memory_id']],
                    auth_mode=snapshot.deployment['auth_mode'], auth_mode_epoch=snapshot.deployment['auth_mode_epoch'])
    except Exception:
        raise ControlError('control_authority') from None


async def _stage(runtime, info, attempt, state):
    """Record the existing artifact lifecycle without changing source objects."""
    attempt['state'] = state
    detail = canonical(dict(space_id=attempt['space_id'], operation_id=attempt['operation_id'],
                            reason=state, object_digest=sha256(canonical(attempt)).hexdigest())).decode()
    async def save():
        # "attempted" is reserved for protocol effects and pins source drains.
        # These are accepted archive-progress writes, never source mutations.
        for outcome in ('accepted', 'committed'):
            audit = Audit(_stage_event_id(attempt['operation_id'], state, outcome), runtime.clock(),
                          *actor(info),
                          'backup.restore.progress' if attempt.get('kind') == 'restore' else 'backup.capture',
                          'backup', attempt['backup_id'], outcome, detail)
            await _run(runtime, runtime.authority.append_audit, audit)
            if outcome == 'accepted':
                await full.save_attempt(full.get_storage(), attempt)
                require(await full.get_storage().get_json(full.artifact_prefix(attempt['backup_id'])+'attempt.json')
                        == attempt, 'backup_restore_readback_failed')
    await _settle(asyncio.create_task(save()))


async def create(runtime, info, sid, description=''):
    row = common_space(runtime, info, sid, action='write', operator=True)
    ready(runtime)
    # Graph-owned LONG namespaces (SQLite) are captured for the local actor
    # only; authenticated SQLite deployments keep their refusal (#2914).
    require(getattr(full.get_settings(), 'storage_backend', 's3') == 's3' or is_local_actor(info),
            'backup_profile_unavailable')
    await _bindings(runtime, info['tenant_id'], sid, row['created_at'])
    attempt = dict(backup_id=sid+'/full-'+uuid4().hex, space_id=sid, tenant_id=info['tenant_id'],
        space_created_at=row['created_at'], timestamp=full.now(), description=description[:1000],
        space_active_since=row['status_changed_at'],
        authority='store', coverage='SHORT/MID/LONG', operation_id=str(uuid4()),
        format=full.FILE_FORMAT, product_version=full.__version__)
    await _stage(runtime, info, attempt, 'preparing')
    full.owned_job(runtime.remote, capture(runtime, dict(info), dict(attempt)), attempt['backup_id'])
    return dict(status='accepted', **attempt)


async def resume(runtime, attempt):
    tenant, operation = attempt['tenant_id'], attempt['operation_id']
    from .auth_policy import RuntimeRefusal
    deadline = asyncio.get_running_loop().time() + DRAIN_TIMEOUT
    delay = .25
    while True:
        try:
            await _run(runtime, resume_operation, runtime.authority, _secret(), tenant,
                       at=runtime.clock(), event_id=str(uuid4()), operation_id=operation,
                       core_fence=runtime_core_fence(runtime))
            return
        except (RuntimeRefusal, StoreError) as error:
            remaining = deadline - asyncio.get_running_loop().time()
            if (str(error) not in ('maintenance_unsettled', 'maintenance_conflict', 'conflict')
                    or remaining <= 0 or not await _run(runtime, _holds_pause, runtime, attempt)):
                raise
            await asyncio.sleep(min(delay, remaining))
            delay = min(delay * 2, 5)

async def capture(runtime, info, attempt):
    sid, tenant, operation = attempt['space_id'], attempt['tenant_id'], attempt['operation_id']
    workspace, paused = Workspace(), False
    storage = full.get_storage()
    try:
        common_space(runtime, info, sid, action='write', operator=True)
        ready(runtime)
        # Mark ownership before awaiting: cancellation cannot forget a landed pause.
        paused = True
        await pause_and_drain(runtime, _secret(), tenant, [sid], operation_id=operation,
                              mode='all', reason='complete space backup')
        from .local_mode import local_inflight, local_mode_active
        local = local_mode_active()
        # #2962: a local effect admitted before the pause and still running
        # after the drain could land during the capture: refuse, retryable.
        require(not (local and local_inflight(sid)), 'backup_capture_not_ready')
        await _stage(runtime, info, attempt, 'draining')
        await _wait_for_cut(runtime, tenant, sid, operation)
        meta, namespaces, policy = await _bindings(runtime, tenant, sid, attempt['space_created_at'])
        await _stage(runtime, info, attempt, 'capturing')
        context = dict(tenant_id=tenant, space_id=sid, space_created_at=attempt['space_created_at'])
        graph_owned = full.graph_owned_namespaces()
        held = []
        try:
            if local:
                # #2962: Graph's own writers (queued ingestion) do not obey the
                # Core pause; each LONG namespace stays exclusive from before
                # the inventory to after its last export.
                for memory in namespaces.values():
                    await full.long_hold('capture_hold', memory, operation, native=context)
                    held.append(memory)
            if graph_owned:
                # SQLite: Core holds only the space namespace; Graph streams its own.
                await full.require_core_namespaces_absent(storage, namespaces.values())
                objects = await full.inventory(storage, [sid], workspace)
                for memory in namespaces.values():
                    objects.update(await full.long_objects('export', memory, operation,
                                                           workspace=workspace, native=context))
            else:
                objects = await full.inventory(storage, [sid, *namespaces.values()], workspace)
            frozen_meta = full.load_json(small(objects[sid+'/_meta.json']['content']))
            require(frozen_meta == meta, 'backup_binding_changed')
            snapshots = {}
            for role, memory in namespaces.items():
                snapshots[role] = (await full.long_call('export', memory, operation,
                                    workspace=workspace, native=context))['snapshot']
            # A release proves each hold lasted from before the inventory to
            # here; Graph refuses one that expired or was lost (#2971 round 2).
            while held:
                await full.long_hold('capture_release', held[0], operation, native=context)
                held.pop(0)
        finally:
            for memory in held:
                try:
                    await full.long_hold('capture_release', memory, operation, native=context)
                except Exception:
                    pass  # Graph ends an unreleased hold at its bound.
        header = dict(space_id=sid, product_version=full.__version__, captured_at=full.now(),
                      deployment_id=runtime.authority.deployment_id, namespaces=namespaces)
        # Preserve explicit Off. The archive describes the captured policy, while
        # the destination's prepared authority row owns it after restore.
        if any(value is not None for value in policy.values()):
            header['mid_policy'] = policy
        await file_io(full.validate_contents, header, objects, snapshots, None if graph_owned else storage.bucket)
        blob = await file_io(encode_files, header, objects, snapshots, workspace)
        verifier = Workspace()
        try:
            await file_io(decode_files, blob, verifier, expected_version=full.__version__, metadata_only=True)
        finally:
            verifier.close()
        common_space(runtime, info, sid, action='write', operator=True)
        require((await _bindings(runtime, tenant, sid, attempt['space_created_at'])) == (meta, namespaces, policy),
                'backup_binding_changed')
        await offload_read(runtime.authority, _cut, runtime, tenant, sid, operation)
        await _stage(runtime, info, attempt, 'verifying')
        value = dict(content=blob, content_type='application/gzip', metadata={})
        await full.put_object(storage, full.artifact_prefix(attempt['backup_id'])+'archive.tar.gz', value)
        await full.verify_object(storage, full.artifact_prefix(attempt['backup_id'])+'archive.tar.gz', value)
        common_space(runtime, info, sid, action='write', operator=True)
        await _stage(runtime, info, attempt, 'resuming')
        await resume(runtime, attempt); paused = False
        try:
            full.restore_constraints(header, objects)
            restore_reason = None
        except full.ArchiveError as error:
            restore_reason = str(error)
        # Same predicate as complete_backup.download's authorizer refusal, so
        # the browser hint can attest a reader-downloadable archive (#1994).
        origin = frozen_meta.get('catalog_restore_origin')
        attempt.update(restore_authorizer=isinstance(origin, dict) and 'authorized_by' in origin)
        attempt.update(restore_reason=restore_reason, size=size(blob), sha256=await file_io(digest, blob),
                       files_count=len(objects), namespaces=namespaces, captured_at=header['captured_at'],
                       completed_at=full.now())
        common_space(runtime, info, sid, action='write', operator=True)
        await _stage(runtime, info, attempt, 'complete')
    except BaseException:
        if paused:
            try:
                await resume(runtime, attempt); paused = False
            except Exception:
                try:
                    paused = await _run(runtime, _holds_pause, runtime, attempt)
                except Exception:
                    pass  # An unreadable store cannot prove this cut is absent.
        attempt['reason'] = 'backup_recovery_required' if paused else 'backup_capture_failed'
        try:
            await _stage(runtime, info, attempt, 'recovery_required' if paused else 'failed')
        except Exception:
            pass  # Durable phase plus store operation remains visible after restart.
        raise
    finally:
        workspace.close()


def interrupted_status(runtime, attempt):
    if attempt.get('kind') == 'restore':
        from .store_space_restore import _event_id
        committed = runtime.authority.read(None, lambda q:q.audit_event(_event_id(attempt['operation_id'])))
        if committed is not None and committed['action'] == 'backup.restore' and committed['outcome'] == 'committed':
            held = _holds_pause(runtime,attempt)
            return dict(attempt, state='recovery_required' if held else 'restored',
                        reason='backup_resume_required' if held else None)
        if attempt.get('state') in ('failed','recovery_required'):
            return dict(attempt, state='failed', reason='backup_restore_refused') if (
                attempt['state']=='recovery_required' and not _holds_pause(runtime,attempt)) else attempt
    if any(not task.done() and task.get_name() == 'backup:'+attempt['backup_id']
           for task in tuple(runtime.remote.tasks)):
        return attempt
    return dict(attempt, state='recovery_required' if _holds_pause(runtime, attempt) else 'failed',
                reason='backup_interrupted')


def _holds_pause(runtime, attempt):
    return _holds_pause_in(runtime.authority_reader(), attempt)


def _pause_held(q, attempt):
    """Hint view of ``_holds_pause``: an unreadable or malformed hold is held."""
    try:
        return _holds_pause_in(q, attempt)
    except Exception:
        return True


def _holds_pause_in(q, attempt):
    table = 'tenant_maintenance' if attempt.get('kind') == 'restore' else 'space_maintenance'
    key = (attempt['tenant_id'],) if table == 'tenant_maintenance' else (attempt['tenant_id'], attempt['space_id'])
    row = q.scoped(attempt['tenant_id']).get(table, key)
    return row is not None and row['operation_id'] == attempt['operation_id']
