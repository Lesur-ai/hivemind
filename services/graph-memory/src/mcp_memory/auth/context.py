# -*- coding: utf-8 -*-
"""
Auth Context - Propagation du contexte d'authentification.

Utilise contextvars pour propager les infos d'auth du middleware ASGI
vers les outils MCP (qui n'ont pas accès au scope ASGI).

Usage dans le middleware:
    from .context import current_auth
    current_auth.set({"client_name": "example-client", "memory_ids": ["legal"]})

Usage dans les outils:
    from .auth.context import current_auth
    auth = current_auth.get()  # None si pas d'auth (localhost, public paths)
"""

import contextvars
from typing import Optional, Dict, Any

# ContextVar initialisé à None (pas d'auth = accès libre, cas localhost)
current_auth: contextvars.ContextVar[Optional[Dict[str, Any]]] = contextvars.ContextVar(
    'current_auth', default=None
)

# P7-4 (ADR-0019, Hivemind): explicit deny sentinel for list helpers when there
# is NO auth context. Distinct from None (admin/bootstrap = unrestricted) so a
# missing/rejected credential can never be conflated with admin and silently
# list everything (fail-closed).
DENY_ALL = object()


PROTOCOL_ONLY = frozenset({'initialize', 'ping'})


async def bind_mcp_auth(context, call_next):
    """Use the current validated HTTP identity, never a legacy session copy."""
    request = context.request
    scope = getattr(request, "scope", {})
    auth = scope.get("auth") if isinstance(scope, dict) else None
    # #1704: every data-bearing RPC is proven again at dispatch, after its
    # HTTP admission. Protocol messages that return no memory data and have no
    # memory effect (initialize, ping, notifications) rely on the admission
    # proof of their own request; the reader must still be serving.
    method = getattr(context, 'method', None)
    proven = method in PROTOCOL_ONLY or (type(method) is str and method.startswith('notifications/'))
    if isinstance(auth,dict) and auth.get('type') == 'auth17-session-close':
        # Session termination only: no RPC is ever served under it.
        return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_read_refused"}'}],'isError':True}
    if isinstance(auth,dict) and auth.get('type') == 'local-internal':
        from .native_reader import get_native_reader, NativeReadRefusal
        try:
            reader = get_native_reader()
            if reader is None:
                raise NativeReadRefusal()
            auth = await reader.check(scope.get('auth17_bearer'))
        except NativeReadRefusal:
            return {'content':[{'type':'text','text':'{"status":"error","message":"local_transport_refused"}'}],'isError':True}
    elif isinstance(auth, dict) and auth.get('type') == 'auth17-long-observer':
        from .native_reader import get_native_reader, NativeReadRefusal, OBSERVER_TOOLS

        params = context.params
        try:
            reader = get_native_reader()
            if reader is None or not reader.started:
                raise NativeReadRefusal()
            if not proven:
                # The SDK reads the static tool schemas to validate call results.
                if method not in ('tools/call', 'tools/list') or (method == 'tools/call'
                        and (type(params) is not dict or params.get('name') not in OBSERVER_TOOLS)):
                    raise NativeReadRefusal()
                auth = await reader.bridge(scope.get('auth17_bearer'), scope.get('auth17_bridge'))
                if auth.get('type') != 'auth17-long-observer':
                    raise NativeReadRefusal()
        except NativeReadRefusal:
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_read_refused"}'}],'isError':True}
    elif isinstance(auth,dict) and auth.get('type') == 'auth17-bridge':
        # #1281: Core's bridge is proven for every RPC; only the bridged tools.
        from .native_reader import get_native_reader, NativeReadRefusal, BRIDGE_TOOLS, PERSONAL_READ_TOOLS
        method, params = context.method, context.params
        capture = auth['caller'].get('kind') == 'mid_capture'
        if capture:
            from .capture_writer import TOOLS
            allowed = TOOLS
        else:
            allowed = PERSONAL_READ_TOOLS if auth['caller']['level'] == 'read' else BRIDGE_TOOLS | {'memory_create'}
        if method == 'tools/call' and (type(params) is not dict or params.get('name') not in allowed):
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_bridge_refused"}'}],'isError':True}
        try:
            reader = get_native_reader()
            if reader is None:
                raise NativeReadRefusal()
            if not proven:
                auth = await reader.bridge(scope.get('auth17_bearer'), scope.get('auth17_bridge'))
            elif not reader.started:
                raise NativeReadRefusal()
        except NativeReadRefusal:
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_bridge_refused"}'}],'isError':True}
        if capture and method == 'tools/call':
            from .capture_writer import permitted
            if not permitted(auth, params):
                return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_bridge_refused"}'}],'isError':True}
    elif isinstance(auth,dict) and auth.get('type') == 'auth17-legacy-bridge':
        # #1422: read tools only, the legacy caller proven with Core for every RPC.
        from .native_reader import get_native_reader, NativeReadRefusal, READ_TOOLS
        method, params = context.method, context.params
        if method == 'tools/call' and (type(params) is not dict or params.get('name') not in READ_TOOLS):
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_read_refused"}'}],'isError':True}
        try:
            reader = get_native_reader()
            if reader is None:
                raise NativeReadRefusal()
            if not proven:
                auth = await reader.legacy_bridge(scope.get('auth17_bearer'), scope.get('auth17_legacy'))
            elif not reader.started:
                raise NativeReadRefusal()
        except NativeReadRefusal:
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_read_refused"}'}],'isError':True}
    elif isinstance(auth,dict) and auth.get('type') == 'auth17-session-bridge':
        # Hivemind #1592: read tools, including ingestion-job reads (memory-scoped
        # by check_memory_access), the session proven with Core for every RPC.
        from .native_reader import get_native_reader, NativeReadRefusal, PERSONAL_READ_TOOLS
        from .session_writer import OPERATIONS
        method, params = context.method, context.params
        operation = auth['caller'].get('operation')
        allowed = OPERATIONS.get(operation, frozenset()) if operation else PERSONAL_READ_TOOLS
        if method == 'tools/call' and (type(params) is not dict or params.get('name') not in allowed):
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_read_refused"}'}],'isError':True}
        try:
            reader = get_native_reader()
            if reader is None:
                raise NativeReadRefusal()
            if not proven:
                auth = await reader.session_bridge(scope.get('auth17_bearer'), scope.get('auth17_session'))
            elif not reader.started:
                raise NativeReadRefusal()
        except NativeReadRefusal:
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_read_refused"}'}],'isError':True}
    elif isinstance(auth,dict) and auth.get('type') == 'auth17':
        from .native_reader import get_native_reader, NativeReadRefusal, READ_TOOLS
        method, params = context.method, context.params
        if method == 'tools/call' and (type(params) is not dict or params.get('name') not in READ_TOOLS):
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_read_refused"}'}],'isError':True}
        try:
            reader = get_native_reader()
            if reader is None:
                raise NativeReadRefusal()
            if not proven:
                auth = await reader.check(scope.get('auth17_bearer'))
            elif not reader.started:
                raise NativeReadRefusal()
        except NativeReadRefusal:
            return {'content':[{'type':'text','text':'{"status":"error","message":"auth17_read_refused"}'}],'isError':True}
    token = current_auth.set(auth if isinstance(auth, dict) else None)
    from hivemind_inference.selective_maintenance import REMOTE_PARENT, PARENT_HEADER
    from hivemind_inference.maintenance import operation_id, MaintenanceError
    parents = [v for k, v in scope.get('headers', []) if k == PARENT_HEADER.lower().encode()]
    raw_parent = parents[0] if parents else None
    parent = None
    if raw_parent is not None:
        try:
            # Only the authenticated Core transport may inherit a Core root.
            # This capability does not replace ordinary Graph permissions.
            trusted = isinstance(auth, dict) and auth.get('type') in {'auth17-bridge', 'auth17-legacy-bridge',
                                                                     'auth17-session-bridge', 'local-internal'}
            if isinstance(auth, dict) and auth.get('type') == 'token':
                from .s3_token_validator import get_s3_token_validator
                headers = [v for k, v in scope.get('headers', []) if k == b'authorization']
                if len(headers) == 1 and headers[0].startswith(b'Bearer '):
                    identity = await get_s3_token_validator().validate_token(
                        headers[0][7:].decode('utf8'), internal_only=True)
                    trusted = (identity is not None and
                               identity.token_hash == auth.get('token_hash') and
                               identity.token_hash.startswith('hivemind:sha256:'))
            if not trusted or len(parents) != 1:
                raise MaintenanceError('maintenance_binding')
            parent = raw_parent.decode('ascii')
            operation_id(parent)
        except Exception:
            current_auth.reset(token)
            return {'content':[{'type':'text','text':'{"status":"error","code":"maintenance_binding"}'}], 'isError':True}
        except BaseException:
            current_auth.reset(token)
            raise
    inherited = REMOTE_PARENT.set(parent)
    # Hivemind #1433: the machine bearer of THIS request, for Core observations.
    from .core_authority import credential
    machine = credential.set(scope.get('hivemind_machine_credential') if isinstance(scope, dict) else None)
    try:
        return await call_next(context)
    finally:
        credential.reset(machine)
        REMOTE_PARENT.reset(inherited)
        current_auth.reset(token)


def check_memory_access(memory_id: str) -> Optional[dict]:
    """
    Vérifie si le contexte d'auth actuel autorise l'accès à une mémoire.
    
    Sécurité v2.1.0 : valide aussi le format de memory_id (anti injection).
    
    Règles :
    - Format memory_id invalide → refusé (ValueError)
    - Pas d'auth (localhost, public) → autorisé
    - Auth avec memory_ids vide → accès à toutes les mémoires
    - Auth avec memory_ids renseigné → accès restreint
    - Permission "admin" → toujours autorisé
    
    Args:
        memory_id: ID de la mémoire à vérifier
        
    Returns:
        None si autorisé, dict d'erreur si refusé
    """
    # P7-4 (ADR-0019, Hivemind): fail-closed FIRST — no auth context => DENY
    # (was: allow). Checked before format validation so the no-auth path never
    # depends on importing the validators/core stack, and a missing/rejected
    # credential is denied before any other work.
    auth = current_auth.get()
    if auth is None:
        return {"status": "error", "message": "Authentication required"}

    # Sécurité v2.1.0 : valider le format de memory_id avant tout accès
    # Empêche les injections Cypher/S3/Qdrant via memory_id malveillant
    try:
        from ..core.validators import validate_memory_id
        validate_memory_id(memory_id)
    except ValueError as e:
        return {"status": "error", "message": str(e)}

    if auth.get('type') in ('auth17', 'auth17-bridge', 'auth17-legacy-bridge', 'auth17-session-bridge',
                            'auth17-session-close', 'auth17-long-observer'):
        return None if memory_id in auth.get('memory_ids',[]) else {'status':'error','message':'auth17_read_refused'}

    # Admin = accès total
    if "admin" in auth.get("permissions", []):
        return None
    
    # Bootstrap key = accès total
    if auth.get("type") == "bootstrap":
        return None
    
    # memory_ids vide = accès à toutes les mémoires
    memory_ids = auth.get("memory_ids", [])
    if not memory_ids:
        return None
    
    # Vérifier que la mémoire est dans la liste autorisée
    if memory_id not in memory_ids:
        client = auth.get("client_name", "unknown")
        return {
            "status": "error",
            "message": (
                f"Access denied: token for client '{client}' is not allowed "
                f"to access memory '{memory_id}'. Allowed memories: {memory_ids}"
            )
        }
    
    return None  # Autorisé


def check_admin_permission() -> Optional[dict]:
    """
    Vérifie si le contexte d'auth actuel a la permission admin.
    
    Règles :
    - Pas d'auth (localhost, public) → autorisé (accès libre)
    - Permission "admin" → autorisé
    - Bootstrap key → autorisé
    - Sinon → refusé
    
    Returns:
        None si autorisé, dict d'erreur si refusé
    """
    auth = current_auth.get()
    
    # P7-4 (ADR-0019, Hivemind): fail-closed — no auth context => DENY (was: allow).
    if auth is None:
        return {"status": "error", "message": "Authentication required"}

    # Bootstrap = admin
    if auth.get("type") == "bootstrap":
        return None
    
    permissions = auth.get("permissions", [])
    if "admin" in permissions:
        return None
    
    client = auth.get("client_name", "unknown")
    return {
        "status": "error",
        "message": (
            f"Access denied: token for client '{client}' "
            "does not have the 'admin' permission. "
            "This operation is restricted to administrators."
        )
    }


def get_allowed_memory_ids() -> Optional[list]:
    """
    Retourne la liste des memory_ids autorisés pour le contexte d'auth actuel.
    
    Returns:
        DENY_ALL si pas d'auth (fail-closed — les helpers de liste ne montrent rien)
        None si admin/bootstrap (= pas de restriction)
        [] si memory_ids vide dans le token (= toutes les mémoires autorisées)
        ["A", "B"] si restriction à des mémoires spécifiques
    """
    auth = current_auth.get()

    # P7-4 (ADR-0019): fail-closed — no auth context => DENY (distinct from None
    # so list callers never conflate "no auth" with "admin/bootstrap").
    if auth is None:
        return DENY_ALL

    # Admin ou bootstrap = accès total (pas de filtrage)
    if auth.get("type") == "bootstrap":
        return None
    if "admin" in auth.get("permissions", []):
        return None
    
    # Retourner la liste (peut être [] = toutes)
    return auth.get("memory_ids", [])


def check_write_permission() -> Optional[dict]:
    """
    Vérifie si le contexte d'auth actuel a la permission d'écriture.
    
    Règles :
    - Pas d'auth (localhost, public) → autorisé (accès libre)
    - Permission "admin" ou "write" → autorisé
    - Bootstrap key → autorisé
    - Sinon → refusé
    
    Returns:
        None si autorisé, dict d'erreur si refusé
    """
    auth = current_auth.get()
    
    # P7-4 (ADR-0019, Hivemind): fail-closed — no auth context => DENY (was: allow).
    if auth is None:
        return {"status": "error", "message": "Authentication required"}

    # Admin ou bootstrap = accès total
    if auth.get("type") == "bootstrap":
        return None
    
    permissions = auth.get("permissions", [])
    if "admin" in permissions or "write" in permissions:
        return None
    
    client = auth.get("client_name", "unknown")
    return {
        "status": "error",
        "message": (
            f"Access denied: token for client '{client}' "
            "does not have the 'write' permission. "
            f"Current permissions: {permissions}"
        )
    }
