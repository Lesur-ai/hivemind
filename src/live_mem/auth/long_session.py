"""Operation-specific Portal LONG admission; the shared ticket engine is #1612's.

No login, credential, agent, SHORT payload or alternate commit engine lives here.
"""
import json
import logging
from live_mem.auth.context import read_authority
from hivemind_authority.loader import offload_read
from hivemind_authority.protocol import same_instant

from hivemind_identity.values import canonical_uuid, IdentityValidationError
from ..core.auth_policy import RuntimeRefusal
from ..core.control_errors import ControlError

ARCHIVE_REINDEX = 'long_archive_reindex'
OPERATOR_HEALTH = 'operator_archive_health'
OPERATOR_REBUILD = 'operator_archive_rebuild'
OPERATOR_LEVELS = {OPERATOR_HEALTH: 'read', OPERATOR_REBUILD: 'manage'}
ARCHIVE_OPERATIONS = frozenset({ARCHIVE_REINDEX, 'long_archive_ontology_set', *OPERATOR_LEVELS})
LEVELS = {'long_push': 'write', 'long_ingest_async': 'write',
          'long_ingest_cancel': 'write', 'long_reindex': 'manage', ARCHIVE_REINDEX: 'manage',
          'long_ontology_set': 'manage', 'long_archive_ontology_set': 'manage'}
ACTIONS = {'write': frozenset({'read', 'write'}),
           'manage': frozenset({'read', 'write', 'manage'})}
IDENTITY = ('session_id', 'user_id', 'binding_id')
FIELDS = {*IDENTITY, 'space_id', 'memory_id', 'operation', 'level'}


def ready(runtime):
    """Both shared adapters are required for the complete native LONG journey."""
    return runtime is not None and runtime.native_route_ready and runtime.mid.ready


async def capabilities(space, observation):
    """Presentation only; every handler and commit makes its own current decision."""
    from .context import get_effective_token_info, get_local_caller, is_browser
    from ..core.auth_runtime import get_auth_runtime
    from ..core.auth_native_values import validate_long_graph_block
    if get_local_caller() is not None:
        return _local_capabilities(observation)
    identity, runtime = get_effective_token_info(), get_auth_runtime()
    if not is_browser(identity):
        return None
    available, actions = ready(runtime), frozenset()
    try:
        if available:
            # The status view supports a legacy display fallback; the mutation
            # contract requires a qualified raw binding. Never infer that
            # eligibility from the normalized display or an external client.
            metadata = await runtime.storage.get_json(space + '/_meta.json')
            if type(metadata) is not dict:
                raise ControlError('control_input')
            block = metadata.get('graph_memory')
            if block is None:
                available = observation.get('embedded') is True and observation.get('bound') is False
            else:
                validate_long_graph_block(block, space)
                available = block['url'] == runtime._personal_long_url
            # Re-resolve current rights after the metadata observation awaits.
            actions = await offload_read(getattr(runtime, 'authority', None), runtime.browser_actions, identity, space) if available else frozenset()
    except (ControlError, RuntimeRefusal):
        available, actions = False, frozenset()
    return _actions(observation, lambda level: available and ACTIONS[level] <= actions)


def _local_capabilities(observation):
    """#2915: the LONG actions a local caller holds, from the handlers' own non-browser guards.

    A local caller (``HIVEMIND_AUTH=off``) never holds a browser session, so the
    ticket adapter above does not apply: each handler checks it with
    ``check_write_permission``/``check_manage_permission`` (profile L).
    """
    from .context import check_manage_permission, check_write_permission
    held = {'write': check_write_permission() is None, 'manage': check_manage_permission() is None}
    return _actions(observation, held.__getitem__)


def _actions(observation, holds):
    from ..core.mid_archive import archive_index_hold
    index = observation if observation.get('archive') is True else observation.get('mid_archive_index')
    result = {name: bool(holds(level)) for name, level in LEVELS.items()
              if name != 'long_archive_ontology_set'}
    result[ARCHIVE_REINDEX] &= bool(isinstance(index, dict) and archive_index_hold(index))
    return result


def info(caller, *, runtime=None, reader=None):
    """Resolve the tenant from the stored session, never from the Graph header."""
    if runtime is None:
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
    q = reader if reader is not None else runtime.authority_reader()
    session = next((row for tenant in q.scan('tenants') if (row := q.scoped(tenant['tenant_id']).get(
        'browser_sessions', (caller['session_id'],))) is not None), None)
    if (session is None or session['user_id'] != caller['user_id']
            or session['connection_id'] != caller['binding_id']):
        raise ControlError('control_authority')
    return dict(type='auth17', mode='browser', tenant_id=session['tenant_id'],
                **{key: caller[key] for key in IDENTITY})


def refused(stage, operation, error):
    # No bearer, cookie, content, SDK exception or personal identifier in logs.
    code = str(error)
    if code == 'auth_runtime_state':
        code = 'control_state'
    if code not in ('control_authority', 'control_state', 'control_input'):
        code = 'control_authority'
    logging.getLogger(__name__).warning('long_session_refused stage=%s operation=%s code=%s',
        stage, operation if operation in LEVELS else 'unknown', code)


def authorize(runtime, caller, *, reader=None, archive_incarnation=None):
    """Pure current-store decision for one operation-bound session caller."""
    from ..core.memory_id import derive_memory_id
    if runtime.state != 'ready' or not runtime.native_route_ready:
        raise ControlError('control_state')
    try:
        if type(caller) is not dict or set(caller) != FIELDS:
            raise ValueError
        for key in IDENTITY:
            if key != 'binding_id' or caller[key] is not None:
                canonical_uuid(caller[key])
        if caller['operation'] in OPERATOR_LEVELS:
            if caller['level'] != OPERATOR_LEVELS[caller['operation']]:
                raise ValueError
        elif (caller['operation'] not in LEVELS or caller['level'] not in ACTIONS
                or LEVELS[caller['operation']] == 'manage' and caller['level'] != 'manage'
                or (caller['operation'] not in ARCHIVE_OPERATIONS
                    and caller['memory_id'] != derive_memory_id(caller['space_id']))):
            raise ValueError
    except (ValueError, KeyError, TypeError, IdentityValidationError):
        raise ControlError('control_input') from None
    try:
        from ..core.auth_policy import store_browser_actions
        q = reader if reader is not None else runtime.authority_reader()
        identity = info(caller, runtime=runtime, reader=q)
        if caller['operation'] in OPERATOR_LEVELS:
            from ..core.auth_policy import store_browser_identity, store_current_operator_grant
            admitted = store_browser_identity(q, identity, runtime.clock())
            tenant = q.scoped(admitted.tenant_id)
            session = tenant.get('browser_sessions', (admitted.credential_id,))
            grant = store_current_operator_grant(q, session, runtime)
            space = tenant.get('spaces', (caller['space_id'],))
            if (grant is None or grant['revoked_at'] is not None or space is None
                    or space['status'] != 'active' or space['retired_at'] is not None
                    or archive_incarnation is None or space['created_at'] != archive_incarnation):
                raise ControlError('control_authority')
            if caller['operation'] == OPERATOR_REBUILD and (
                    space['kind'] != 'common' or space['mesh_bound'] or space['mesh_transition_id'] is not None):
                raise ControlError('control_authority')
            return {'decision': 'allowed', 'memory_ids': [caller['memory_id']], 'job_access': 'own'}
        actions = store_browser_actions(q, identity, runtime.clock(),
                                        caller['space_id'], ('read', 'write', 'manage'))
        if caller['operation'] in ARCHIVE_OPERATIONS:
            space = q.scoped(identity['tenant_id']).get('spaces', (caller['space_id'],))
            if archive_incarnation is None or space is None or space['created_at'] != archive_incarnation:
                raise ControlError('control_authority')
    except (ControlError, RuntimeRefusal):
        raise ControlError('control_authority') from None
    if not ACTIONS[caller['level']] <= actions:
        raise ControlError('control_authority')
    return {'decision': 'allowed', 'memory_ids': [caller['memory_id']],
            'job_access': 'manage' if ACTIONS['manage'] <= actions else 'own'}


async def prove_archive_target(runtime, caller, *, reader):
    """Prove the exact embedded archive against the same space incarnation as the grants."""
    from ..core.graph_bridge import get_graph_bridge
    from ..core.auth_native_values import validate_long_graph_block
    identity = info(caller, runtime=runtime, reader=reader)
    space_id = caller['space_id']
    space = reader.scoped(identity['tenant_id']).get('spaces', (space_id,))
    if space is None:
        raise ControlError('control_authority')
    incarnation = space['created_at']
    authorize(runtime, caller, reader=reader, archive_incarnation=incarnation)
    try:
        raw = await runtime.storage.get(f'{space_id}/_meta.json')
        meta = json.loads(raw)
        block = meta['graph_memory']
        validate_long_graph_block(block, space_id)
        if (block['url'] != runtime._personal_long_url
                or not same_instant(meta['created_at'], incarnation)):
            raise ValueError
        _, _, marker, error = await get_graph_bridge()._archive_context(space_id, raw_meta=raw)
        initializing = caller['operation'] == 'long_archive_ontology_set' and marker is not None and marker.get('initial_preimage_id') == 'ontology_setup'
        if error is not None or marker is None or not marker.get('remote_created_at') and not initializing:
            raise ValueError
        if marker['memory_id'] != caller['memory_id']:
            raise ValueError
    except Exception:
        raise ControlError('control_authority') from None
    return incarnation


async def put_archive_marker(space, key, expected, value):
    """Use the existing session MID sink for the derived namespace pin as well."""
    from .context import graph_session_caller
    from ..core.auth_runtime import get_auth_runtime
    from ..core.auth_native_values import session_archive_pin
    from ..core.write_sink import DirectLocalWriteSink
    runtime, caller = get_auth_runtime(), graph_session_caller()
    if caller is None or caller.get('operation') != 'long_ontology_set' or not ready(runtime):
        raise ControlError('control_authority')
    authorize(runtime, caller)
    session_archive_pin(key, space, expected, value)
    sink = runtime.mid.write_sink(info(caller), space, 'manage',
        DirectLocalWriteSink(storage=runtime.storage, space_id=space))
    sink.expect(key, expected)
    return await sink.put_json(key, value)


async def put_metadata(space, expected, value):
    """CAS metadata through the shared session sink, never an unguarded PUT.

    Reuse #1612's session MID sink, including its exact preimage and route guard.
    """
    from .context import graph_session_caller
    from ..core.auth_runtime import get_auth_runtime
    runtime, caller = get_auth_runtime(), graph_session_caller()
    if caller is None or not ready(runtime):
        raise ControlError('control_state')
    authorize(runtime, caller)
    from ..core.auth_native_values import long_metadata_delta, validate_long_graph_block
    from ..core.write_sink import DirectLocalWriteSink
    from ..config import get_settings
    if (type(expected) is not dict or type(value) is not dict
            or {k:v for k,v in expected.items() if k != 'graph_memory'}
               != {k:v for k,v in value.items() if k != 'graph_memory'}):
        raise ControlError('control_input')
    block = value.get('graph_memory')
    validate_long_graph_block(block, space)
    long_metadata_delta(expected, value, space)
    if block['url'] != get_settings().long_embedded_url:
        raise ControlError('control_input')
    sink = runtime.mid.write_sink(info(caller), space, caller['level'],
        DirectLocalWriteSink(storage=runtime.storage, space_id=space))
    key = space + '/_meta.json'
    sink.expect(key, expected)
    return await sink.put_json(key, value)


def permitted(space, level, *, operation=None):
    """Handler guard: only a matching operation-bound call can use the adapter."""
    from .context import get_effective_token_info, is_browser, graph_session_caller, ACCESS_DENIED
    from ..core.auth_runtime import get_auth_runtime
    identity = get_effective_token_info()
    if not is_browser(identity):
        from .context import check_manage_permission, check_write_permission
        return check_manage_permission() if level == 'manage' else check_write_permission()
    caller, runtime = graph_session_caller(), get_auth_runtime()
    try:
        if (runtime is None or caller is None or caller.get('space_id') != space
                or caller.get('operation') not in LEVELS or caller.get('level') not in ACTIONS
                or (operation is not None and caller.get('operation') != operation)
                or not ACTIONS[level] <= ACTIONS[caller['level']]
                or any(caller.get(key) != identity.get(key) for key in IDENTITY)):
            raise ControlError('control_authority')
        from ..core.memory_id import derive_memory_id
        if caller['operation'] in ARCHIVE_OPERATIONS:
            if not ACTIONS[level] <= runtime.browser_actions(identity, space):
                raise ControlError('control_authority')
        else:
            authorize(runtime, {**caller, 'memory_id': derive_memory_id(space)})
    except (ControlError, RuntimeRefusal) as error:
        refused('handler', None if caller is None else caller.get('operation'), error)
        return {'status': 'error', 'code': ACCESS_DENIED, 'message': 'LONG action is not permitted for this session.'}
    return None


async def call(handler, name, space, args, kwargs):
    from .context import get_effective_token_info, graph_session_caller_scope, ACCESS_DENIED, session_unavailable
    from ..core.auth_runtime import get_auth_runtime
    runtime, identity = get_auth_runtime(), get_effective_token_info()
    if not ready(runtime):
        refused('admission', name, 'control_state')
        return session_unavailable(name)
    level = 'manage' if kwargs.get('include_volatile') is True else LEVELS[name]
    try:
        actions = (await read_authority(runtime.browser_actions, identity, space))
        if name == 'long_ingest_cancel' and ACTIONS['manage'] <= actions:
            level = 'manage'
        if not ACTIONS[level] <= actions:
            raise ControlError('control_authority')
    except (ControlError, RuntimeRefusal) as error:
        refused('admission', name, error)
        return {'status': 'error', 'code': ACCESS_DENIED, 'message': 'LONG action is not permitted for this session.'}
    caller = {key: identity[key] for key in IDENTITY}
    with graph_session_caller_scope(dict(caller, space_id=space, operation=name, level=level)):
        return await handler(*args, **kwargs)
