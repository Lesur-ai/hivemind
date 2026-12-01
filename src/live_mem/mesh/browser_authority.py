"""Native browser authority for the existing Mesh control plane (#1617).

This grants no content authority and creates no agent/legacy-admin projection.
Commands admitted here retain MeshPairingService's durable recovery semantics.
"""
from ..auth.context import check_admin_permission, get_effective_token_info, is_browser


def authority():
    """Return (error, operator attribution), re-reading current session/grants.

    The caller checks again after receiving a POST body. Once admitted, a Mesh
    command keeps its existing safe completion/recovery behavior; removing a
    grant denies the next command rather than tearing down a durable prefix.
    """
    info = get_effective_token_info()
    if not is_browser(info):
        from ..auth.context import is_managed
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        if is_managed(info) and runtime is not None and getattr(runtime, 'authority', None) is not None:
            try:
                if runtime.managed_operator(dict(info)):
                    credential = runtime.authority.read(info['tenant_id'], lambda q: q.get('credentials', (info['credential_id'],)))
                    if credential is None or credential['kind'] != 'agent':
                        raise ValueError('public operator credential required')
                    return None, 'agent:' + info['agent_id']
            except Exception:
                pass
            return {'status': 'error', 'code': 'access_denied', 'message': 'Current operator authority is required'}, None
        return check_admin_permission(), None
    from ..core.auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    operator = None
    if runtime is not None:
        try:
            if getattr(runtime, 'authority', None) is not None:
                from ..core.auth_policy import store_browser_identity, store_browser_operator
                if runtime.state != 'ready':
                    raise ValueError('runtime unavailable')
                def read(q):
                    identity = store_browser_identity(q, dict(info), runtime.clock())
                    if identity.tenant_id is None or not store_browser_operator(q, dict(info), runtime.clock(), runtime):
                        raise ValueError('operator required')
                    return 'user:' + identity.principal_id
                return None, runtime.authority.read(None, read)
        except Exception:
            # No stale identity/capability fallback when the Root is unservable.
            pass
    return {'status': 'error', 'code': 'access_denied',
            'message': 'Current deployment operator authority is required for Mesh'}, operator


def resource_authority(space_id, required):
    """Intersect current user grants, session ceiling, fences and resource policy."""
    error, operator = authority()
    if error is not None or operator is None:
        return error, operator
    from ..core.auth_runtime import get_auth_runtime
    try:
        info = dict(get_effective_token_info())
        runtime = get_auth_runtime()
        actions = runtime.browser_actions(info, space_id) if is_browser(info) else runtime.managed_actions(info, space_id)
        if set(required) <= actions:
            return None, operator
    except Exception:
        pass
    return {'status': 'error', 'code': 'access_denied',
            'message': 'Current space authority is required for this Mesh action'}, operator


def preview_authority(preview):
    """Only a genuinely absent target may precede its native creation/grant."""
    error, operator = authority()
    if error is not None or operator is None:
        return error, operator
    from ..core.auth_runtime import get_auth_runtime
    try:
        runtime = get_auth_runtime()
        target = preview['target']
        if not is_browser(get_effective_token_info()):
            return resource_authority(target['space_id'], ('write', 'manage'))
        from ..core.auth_policy import store_browser_identity
        def absent(q):
            who = store_browser_identity(q, dict(get_effective_token_info()), runtime.clock())
            return who.tenant_id is not None and q.scoped(who.tenant_id).get('spaces', (target['space_id'],)) is None
        if target['exists'] is False and target['can_create_and_accept'] is True and runtime.authority.read(None, absent):
            return None, operator
        return resource_authority(target['space_id'], ('write', 'manage'))
    except Exception:
        return {'status':'error', 'code':'access_denied',
                'message':'Current space authority is required for this Mesh action'}, operator
