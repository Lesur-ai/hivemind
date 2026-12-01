# -*- coding: utf-8 -*-
"""
AuthMiddleware - Middleware ASGI pour l'authentification Bearer Token.

Vérifie le header Authorization et valide le token via TokenManager.
"""

import hmac
import json
import os
import sys
from typing import Optional

from ..config import get_settings
from .context import current_auth


class AuthMiddleware:
    """
    Middleware ASGI pour l'authentification.
    
    Vérifie le header `Authorization: Bearer <token>` et valide le token.
    Pour le bootstrap initial, accepte aussi ADMIN_BOOTSTRAP_KEY.
    """
    
    def __init__(self, app, debug: bool = False):
        """
        Initialise le middleware.
        
        Args:
            app: Application ASGI à wrapper
            debug: Mode debug (logs détaillés)
        """
        self.app = app
        self.debug = debug
        self._settings = get_settings()

    async def __call__(self, scope, receive, send):
        """Point d'entrée ASGI."""
        if scope["type"] != "http":
            # Passer directement pour WebSocket, lifespan, etc.
            await self.app(scope, receive, send)
            return
        
        path = scope.get("path", "")
        # This embedded backend has no browser or generic REST surface.
        # Reject retired/unknown paths before auth stores, lazy services or MCP.
        if path not in {
            "/mcp", "/mcp/", "/health", "/healthz", "/ready",
            "/internal/space-backup", "/internal/operator-configuration",
            "/internal/ontology-library",
        }:
            return await self._send_error(send, 404, "Not found")
        headers = dict(scope.get("headers", []))

        from .native_reader import AuthModeRefused, auth_mode
        try:
            auth_mode(self._settings)
        except AuthModeRefused:
            # #2776: an unbound or ambiguous Graph serves liveness only. It never
            # reaches 1.6 authentication, the bootstrap key or an internal route.
            if path in {"/health", "/healthz", "/ready"}:
                return await self.app(scope, receive, send)
            return await self._send_error(send, 503, "graph_auth_unbound")

        if path == '/internal/space-backup':
            from ..space_backup import endpoint
            return await endpoint(self, scope, receive, send)

        if path == '/internal/operator-configuration':
            from ..configuration import diagnostic
            return await diagnostic(self, scope, receive, send)

        if path == '/internal/ontology-library':
            from ..ontology_library import endpoint
            return await endpoint(self, scope, receive, send)

        from .native_reader import configured, get_native_reader, NativeReadRefusal
        if configured(self._settings):
            if path in {'/health','/healthz','/ready'}:
                return await self.app(scope, receive, send)
            method = scope.get('method')
            token, source = self._extract_token_with_source(scope)
            if source != 'header':
                return await self._send_error(send,401,'auth17_read_refused')
            from .native_reader import BRIDGE_HEADER, LEGACY_HEADER, SESSION_HEADER
            bridged, legacy = headers.get(BRIDGE_HEADER), headers.get(LEGACY_HEADER)
            session = headers.get(SESSION_HEADER)
            try:
                reader = get_native_reader()
                carried = [v for v in (bridged, legacy, session) if v is not None]
                if reader is None or len(carried) > 1 or (carried and path not in ('/mcp','/mcp/')):
                    raise NativeReadRefusal()
                # #1281: Core's bridge carries a bound managed caller; #1422: or a
                # read-only legacy/bootstrap caller. Any other AUTH17 bearer is a
                # direct, read-only caller.
                if carried and method == 'DELETE':
                    # #1704: closing an MCP session reads and writes no memory, so
                    # only Core's internal transport is proven, not the caller.
                    auth = await reader.close_session(token, bridged, legacy, session)
                elif bridged is not None:
                    auth = await reader.bridge(token, bridged)
                elif legacy is not None:
                    auth = await reader.legacy_bridge(token, legacy)
                elif session is not None:
                    # Hivemind #1592: a read-only browser session caller.
                    auth = await reader.session_bridge(token, session)
                else:
                    auth = await reader.check(token)
            except NativeReadRefusal:
                return await self._send_error(send,403,'auth17_read_refused')
            scope['auth'], scope['auth17_bearer'] = auth, token
            if bridged is not None:
                scope['auth17_bridge'] = bridged
            if legacy is not None:
                scope['auth17_legacy'] = legacy
            if session is not None:
                scope['auth17_session'] = session
            bound = current_auth.set(auth)
            try:
                return await self.app(scope, receive, send)
            finally:
                current_auth.reset(bound)

        from .core_authority import selected as local_authority, credential as authority_credential
        if local_authority(self._settings):
            # Hivemind #1433: the local backend admits only Core's machine
            # credential, validated against Core's own observed registry. No
            # bootstrap key, cookie, query token, login or loopback bypass.
            if path in {'/health','/healthz','/ready'}:
                return await self.app(scope, receive, send)
            from .native_reader import BRIDGE_HEADER
            if BRIDGE_HEADER in headers:
                return await self._send_error(send,403,'auth17_bridge_refused')
            token, source = self._extract_token_with_source(scope)
            if source != 'header':
                return await self._send_error(send, 401, "Authorization header required")
            from .s3_token_validator import get_s3_token_validator
            token_info = await get_s3_token_validator().validate_token(token, internal_only=True)
            if not token_info:
                return await self._send_error(send, 401, "Invalid or expired token")
            scope["auth"] = {"type": "token", "client_name": token_info.client_name,
                             "permissions": token_info.permissions,
                             "memory_ids": token_info.memory_ids, "token_hash": token_info.token_hash}
            # Request-scoped only: MCP handlers rebind it per RPC, jobs keep it in memory.
            scope["hivemind_machine_credential"] = token
            bound, machine = current_auth.set(scope["auth"]), authority_credential.set(token)
            try:
                return await self.app(scope, receive, send)
            finally:
                authority_credential.reset(machine)
                current_auth.reset(bound)

        if path in {"/health", "/healthz", "/ready"}:
            return await self.app(scope, receive, send)

        from .native_reader import BRIDGE_HEADER
        if BRIDGE_HEADER in headers:
            # #1281: a bound managed caller needs the native ticket barrier; a
            # legacy Graph would otherwise commit it without any Core ticket.
            return await self._send_error(send,403,'auth17_bridge_refused')
        reader = get_native_reader()
        if reader is not None:
            try:
                await reader.legacy_ready()
            except NativeReadRefusal:
                return await self._send_error(send,403,'auth17_read_refused')

        # Requêtes internes (localhost) : pas d'auth pour MCP Streamable HTTP
        # Sécurité v2.1.0 : bypass désactivable via LOCALHOST_AUTH_BYPASS=false
        # P7-4 (ADR-0019): default OFF — the embedded GM fails closed; the
        # localhost MCP bypass is an opt-in escape hatch, never the default.
        localhost_bypass = os.getenv("LOCALHOST_AUTH_BYPASS", "false").lower() == "true"
        client = scope.get("client", ("", 0))
        client_ip = client[0] if client else ""
        if localhost_bypass and client_ip in ("127.0.0.1", "::1") and path in ("/mcp", "/mcp/"):
            await self.app(scope, receive, send)
            return
        
        token, source = self._extract_token_with_source(scope)

        if not token:
            if self.debug:
                print(f"❌ [Auth] Missing Authorization header for {path}", file=sys.stderr)
            await self._send_error(send, 401, "Authorization header required")
            return

        # Vérifier si c'est la clé bootstrap admin
        # Sécurité v2.1.0 : comparaison constant-time (anti timing attack)
        bootstrap_key = self._settings.admin_bootstrap_key
        if bootstrap_key and hmac.compare_digest(token, bootstrap_key):
            if self.debug:
                print("✅ [Auth] Authenticated with the admin bootstrap key", file=sys.stderr)
            # Ajouter info d'auth au scope
            scope["auth"] = {
                "type": "bootstrap",
                "client_name": "admin",
                "permissions": ["admin", "read", "write"],
                "memory_ids": []  # Accès à toutes
            }
            # Propager le contexte d'auth pour les outils MCP
            # P7-4: reset the contextvar after the request (avoid cross-session bleed).
            _tok = current_auth.set(scope["auth"])
            try:
                await self.app(scope, receive, send)
            finally:
                current_auth.reset(_tok)
            return
        
        # Valider le token client
        try:
            # P7-4 (ADR-0019, Model B): validate against Hivemind's S3 token
            # store, NOT the local Neo4j token_manager — one token system
            # end-to-end. token_manager stays vendored-but-dormant for admin CRUD.
            from .s3_token_validator import get_s3_token_validator
            token_info = await get_s3_token_validator().validate_token(token)
            
            if not token_info:
                if self.debug:
                    print("❌ [Auth] Invalid or expired token", file=sys.stderr)
                await self._send_error(send, 401, "Invalid or expired token")
                return
            
            if self.debug:
                print(f"✅ [Auth] Client '{token_info.client_name}' authenticated", file=sys.stderr)
            
            # Ajouter info d'auth au scope
            scope["auth"] = {
                "type": "token",
                "client_name": token_info.client_name,
                "permissions": token_info.permissions,
                "memory_ids": token_info.memory_ids,
                "token_hash": token_info.token_hash
            }
            
            # Propager le contexte d'auth pour les outils MCP
            # P7-4: reset the contextvar after the request (avoid cross-session bleed).
            _tok = current_auth.set(scope["auth"])
            try:
                await self.app(scope, receive, send)
            finally:
                current_auth.reset(_tok)

        except Exception as e:
            if self.debug:
                print(f"❌ [Auth] Validation error: {e}", file=sys.stderr)
            await self._send_error(send, 500, "Authentication error")

    def _extract_token_with_source(self, scope) -> tuple[Optional[str], Optional[str]]:
        """Accept only an explicit bearer; browser credentials belong to Core."""
        headers = dict(scope.get("headers", []))
        auth_header = headers.get(b"authorization", b"").decode("utf-8")
        if auth_header.startswith("Bearer "):
            return auth_header[7:], "header"
        return None, None

    async def _send_error(self, send, status: int, message: str):
        """Envoie une réponse d'erreur HTTP."""
        body = json.dumps({"error": message}).encode()
        
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({
            "type": "http.response.body",
            "body": body,
        })


class LoggingMiddleware:
    """
    Middleware ASGI pour le logging des requêtes (mode debug).
    """
    
    def __init__(self, app, debug: bool = False):
        self.app = app
        self.debug = debug
    
    async def __call__(self, scope, receive, send):
        if not self.debug or scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        
        path = scope.get("path", "")
        method = scope.get("method", "?")
        query = scope.get("query_string", b"").decode()
        
        full_path = f"{path}?{query}" if query else path
        
        # Sécurité v2.1.0 : masquer les headers sensibles dans les logs (M7)
        headers = dict(scope.get("headers", []))
        auth_h = headers.get(b"authorization", b"").decode("utf-8", errors="ignore")
        if auth_h:
            masked = "***"  # A credential suffix remains secret, including public paths.
            print(f"📥 [HTTP] {method} {full_path} [Auth: {masked}]", file=sys.stderr)
        else:
            print(f"📥 [HTTP] {method} {full_path}", file=sys.stderr)
        
        # Wrapper pour logger la réponse
        status_code = [None]
        
        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status_code[0] = message.get("status")
            await send(message)
        
        await self.app(scope, receive, send_wrapper)
        
        if status_code[0]:
            emoji = "✅" if status_code[0] < 400 else "❌"
            print(f"{emoji} [HTTP] {method} {path} -> {status_code[0]}", file=sys.stderr)


class HealthMiddleware:
    """Serve backend liveness/readiness; MCP owns the remaining transport."""

    def __init__(self, app):
        self.app = app
        self._graph_service = None

    @property
    def graph_service(self):
        """Lazy-load GraphService."""
        if self._graph_service is None:
            from ..core.graph import get_graph_service
            self._graph_service = get_graph_service()
        return self._graph_service


    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path") in {"/health", "/healthz", "/ready"}:
            return await self._api_health(send, require_readiness=scope["path"] == "/ready")
        return await self.app(scope, receive, send)

    def _read_version(self) -> str:
        """Lit la version depuis le fichier VERSION."""
        try:
            # auth/middleware.py → auth → mcp_memory → src → project root
            version_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(__file__)))),
                "VERSION"
            )
            if os.path.exists(version_path):
                with open(version_path) as f:
                    return f.read().strip()
        except Exception:
            pass
        return "unknown"


    async def _api_health(self, send, *, require_readiness: bool = False):
        """Return stable liveness or the value-free mutation readiness gate."""
        version = self._read_version()
        try:
            ready = True
            if require_readiness:
                from ..core.maintenance import get_maintenance_coordinator

                schema = self.graph_service.document_schema_status()
                maintenance = get_maintenance_coordinator().health_status()
                ready = (
                    schema.get("status") == "ok"
                    and maintenance.get("status") == "ok"
                )
            data = {
                "status": "healthy" if ready else "error",
                "service": "graph-memory",
                "version": version,
                "transport": "streamable-http",
            }
            await self._send_json(send, data, 200 if ready else 503)
        except Exception:
            await self._send_json(send, {
                "status": "error",
                "service": "graph-memory",
                "version": version,
                "transport": "streamable-http",
            }, 503 if require_readiness else 500)


    async def _send_json(self, send, data: dict, status: int = 200):
        """Envoie une réponse JSON."""
        import json
        body = json.dumps(data, ensure_ascii=False, default=str).encode('utf-8')
        await send({
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json; charset=utf-8"),
                (b"content-length", str(len(body)).encode()),
            ],
        })
        await send({"type": "http.response.body", "body": body})

