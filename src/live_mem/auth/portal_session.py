"""The single browser session as the Portal identity on Portal API routes (#1592).

Only these HTTP surfaces of the Portal admit the session; MCP, native agent and
graph routes never do, so browser authority cannot become agent authority.
The identity is a native one: rights per resource are re-read from the current
Root on every decision, operator capability stays on the native operator
routes, and no token, agent or legacy administrator is ever minted. MID writes use their own session commit tickets (#1612); lifecycle (#1614)
and backup (#1616) handlers enforce their current authority and recovery
contracts. SHORT authoring stays agent-only.
"""
from hivemind_authority.loader import offload_read

from ..core.control_errors import ControlError

PORTAL_ROUTES = frozenset({"/api/tool", "/api/spaces", "/api/backups/archive"})
PORTAL_PREFIXES = ("/api/admin/mesh/",)
SAFE_METHODS = frozenset({"GET", "HEAD"})


def portal_route(scope):
    path = scope.get("path", "")
    return (scope.get("raw_path", path.encode()) == path.encode()
            and (path in PORTAL_ROUTES or any(path.startswith(p) for p in PORTAL_PREFIXES)))


def has_bearer(scope):
    return any(k == b"authorization" for k, _ in scope.get("headers", ()))


async def portal_identity(scope):
    """``None`` without a browser session cookie (legacy carriers then apply),
    else ``(200, identity)`` or ``(status, refusal)``.

    A state-changing request needs the session's own CSRF header and a
    same-origin ``Origin``, exactly as the browser routes do.
    """
    from .browser import COOKIE, has_cookie
    from ..core.auth_runtime import get_auth_runtime
    from ..core.auth_policy import RuntimeRefusal
    from hivemind_authority.protocol import StoreError
    from hivemind_identity.values import IdentityValidationError

    if not has_cookie(scope, COOKIE):
        return None
    runtime = get_auth_runtime()
    if runtime is None or runtime.state != "ready":
        return 503, {"error": "auth_runtime_state"}
    unsafe = scope.get("method", "GET") not in SAFE_METHODS
    try:
        from .browser_transport import origin
        origin(scope, required=unsafe)
        import hmac
        from .browser_transport import cookie, header
        from ..core.auth_browser import hashed
        from ..core.auth_policy import store_admit
        secret = cookie(scope, COOKIE)
        csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii') if unsafe else None
        def read(q):
            who = store_admit(q, 'session', hashed(secret), runtime.clock())
            scoped = q if who.tenant_id is None else q.scoped(who.tenant_id)
            session = scoped.get('browser_sessions', (who.credential_id,))
            if unsafe and not hmac.compare_digest(hashed(csrf), session['csrf_hash']):
                raise ControlError('control_authority')
            user = scoped.get('users', (who.principal_id,))
            return dict(type='auth17', mode='browser', session_id=who.credential_id, user_id=who.principal_id,
                        tenant_id=who.tenant_id, binding_id=session['connection_id'], client_name=user['email'], email=user['email'],
                        permissions=['read'], allowed_resources=[], token_hash=None)
        return 200, (await offload_read(runtime.authority, runtime.authority.read, None, read))
    except StoreError:
        return 503, {'error': 'auth_runtime_state'}
    except (ControlError, RuntimeRefusal, IdentityValidationError, ValueError, UnicodeError, StopIteration) as error:
        if isinstance(error, ControlError) and str(error) == "control_state":
            return 503, {"error": "auth_runtime_state"}
        # Same refusal whether the cookie is absent, expired, revoked or forged.
        return 401, {"error": "browser_session_required"}
