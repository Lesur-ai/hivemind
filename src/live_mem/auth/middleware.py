# -*- coding: utf-8 -*-
"""
Middlewares ASGI : authentification, logging, fichiers statiques.

Pile d'exécution (ordre) :
    AuthMiddleware → LoggingMiddleware → StaticFilesMiddleware → mcp.streamable_http_app()

L'AuthMiddleware :
    1. Extrait le Bearer token du header Authorization (ou query string)
    2. Vérifie d'abord le bootstrap key (accès admin direct)
    3. Sinon, valide le token via TokenService (lookup SHA-256 dans S3)
    4. Injecte les infos du token dans les contextvars
"""
from live_mem.auth.context import read_authority

import hmac
import ipaddress
import json
import logging
import re
import time
from typing import Optional
from urllib.parse import parse_qs
from .context import (
    REQUEST_TOKEN_INFO_STATE_KEY,
    current_token_info,
    check_access,
    mcp_session_user,
    update_fresh_token,
    _get_effective_token_info,
    request_token_info_snapshot,
    safe_error,
)
from ..config import get_settings, redact_proxy_secrets as _redact_proxy_secrets
from ..core.audit_ring import record_event
from ..middleware import current_request_id

logger = logging.getLogger("live_mem.auth")
audit_logger = logging.getLogger("live_mem.audit")


def _audit_auth_rejection(scope):
    method = scope.get("method", "?")
    audit_entry = {
        "event": "auth_rejected",
        "request_id": current_request_id.get(),
        "method": method,
        "path": scope.get("path", ""),
        "status": 401,
        "client": "unauthenticated",
        "auth_type": "none",
        "reason": "missing_or_invalid_token",
        # LM2-17 fix : utiliser X-Forwarded-For si présent
        "client_ip": _client_ip_from_scope(scope),
    }
    audit_logger.info(json.dumps(audit_entry, ensure_ascii=False))
    record_event(
        event="auth_rejected",
        client="unauthenticated",
        auth_type="none",
    )


# LM2-04 fix : nom du cookie d'authentification du front web.
# Émis par /api/login (HttpOnly, SameSite=Strict), supprimé par /api/logout.
# Les agents MCP continuent d'utiliser le header Authorization Bearer.
AUTH_COOKIE_NAME = "livemem_auth"


def _epoch_cookie_value(token, epoch):
    """Bind the legacy cookie to a deployment epoch without changing its bearer."""
    from hashlib import sha256
    payload = f'legacy-browser-mode:v1\0{epoch}\0{token}'.encode()
    signature = hmac.new(get_settings().admin_bootstrap_key.encode(), payload, sha256).hexdigest()
    return f'{epoch}.{signature}'


def _peer_is_trusted_proxy(peer_ip: Optional[str]) -> bool:
    """HM-13 : le peer TCP immédiat est-il un proxy de confiance ?

    Par défaut, on ne fait confiance à ``X-Forwarded-For`` / ``X-Real-IP`` que
    si le socket peer est une IP privée (RFC1918) ou loopback — c.-à-d. le WAF
    Caddy sur le réseau Docker interne, ou un reverse proxy amont co-localisé.
    Un client venant directement d'Internet (peer public) ne peut donc PAS
    forger son IP d'audit via ces headers.
    """
    if not peer_ip:
        return False
    try:
        ip = ipaddress.ip_address(peer_ip)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def _client_ip_from_scope(scope: dict) -> str:
    """
    LM2-17 / HM-13 : extrait l'IP cliente réelle.

    Quand live-mem est derrière le WAF Caddy (ou tout reverse proxy),
    ``scope["client"]`` contient l'IP du proxy, pas du client réel. On lit
    alors ``X-Forwarded-For`` (premier IP = client originel) ou ``X-Real-IP``.

    HM-13 fix : ces headers ne sont lus QUE si le peer immédiat est un proxy de
    confiance (``_peer_is_trusted_proxy``). Sans cette garde, tout client
    atteignant l'app (dev, port 8002 exposé, misconfig) pouvait forger l'IP
    enregistrée dans les events d'audit ``auth_rejected`` / ``login_failed``
    (poisoning IDS / corrélation rate-limit). Ce helper est utilisé de façon
    IDENTIQUE par AuthMiddleware, LoggingMiddleware et AuditMiddleware.
    """
    client = scope.get("client")
    peer_ip = client[0] if client and len(client) > 0 else None

    if _peer_is_trusted_proxy(peer_ip):
        headers = dict(scope.get("headers", []))

        xff = headers.get(b"x-forwarded-for", b"").decode().strip()
        if xff:
            # Format : "client-ip, proxy1, proxy2" → on prend le premier
            first = xff.split(",")[0].strip()
            if first:
                return first

        xri = headers.get(b"x-real-ip", b"").decode().strip()
        if xri:
            return xri

    # Peer non fiable OU pas de header : IP du socket TCP (non forgeable).
    return peer_ip or "unknown"


class AuthMiddleware:
    """
    Middleware ASGI d'authentification par Bearer token.

    Supporte trois modes de validation :
    1. Bootstrap key (variable d'env) → admin total
    2. Tokens S3 (via TokenService) → permissions granulaires
    3. Cookie HttpOnly (LM2-04 fix, web UI uniquement) — émis par /api/login

    Sources du token (prioritaire → fallback) :
    1. Header ``Authorization: Bearer <token>`` (agents MCP, API REST)
    2. Cookie ``livemem_auth=<token>`` (web UI, jamais en JS via HttpOnly)
    3. Query string ``?token=<token>`` (legacy, déconseillé)
    """

    # Routes qui ne nécessitent pas d'authentification
    # /api/login est public (sinon on ne peut jamais se connecter)
    PUBLIC_PATHS = {
        "/health",
        "/metrics",
        "/favicon.ico",
        "/live",
        "/live/",
        "/",
        "/admin",
        "/admin/",
        # Static delivery witness only; StaticFilesMiddleware independently
        # gates both aliases and the complete subtree with exact opt-in.
        "/admin/portal-probe",
        "/admin/portal-probe/",
        "/api/login",
        "/api/logout",
    }

    # Préfixes de routes publiques (fichiers statiques)
    PUBLIC_PREFIXES = ("/static/",)

    def __init__(self, app, *, peer_namespace=None):
        self.app = app
        # P10-2: optional, explicitly-installed peer HTTP namespace. The
        # default remains ``None`` so explicitly disabled Mesh startup and
        # every existing caller keep the exact bearer-auth path. The callback receives the
        # complete ASGI scope (including raw_path) and must reserve malformed
        # namespace variants as well as the five canonical routes.
        self._peer_namespace = peer_namespace

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)

        # LOCAL-2 (#756): the ``off`` ingress admitted this request and built
        # its caller. No credential exists to extract (the ingress refused them
        # and stripped cookies) and only classified routes were forwarded.
        from .context import local_caller_from_request
        if local_caller_from_request(scope) is not None:
            return await self.app(scope, receive, send)

        path = scope.get("path", "")

        # Project Mesh authenticates peers with its signed Ed25519 envelope,
        # never with an MCP/admin Bearer token. This bypass exists only when
        # create_app explicitly installs the Mesh namespace router; it is not a
        # public path and it does not bypass request-id, metrics, audit, logging,
        # response limits, or the peer router's own fail-closed validation.
        if self._peer_namespace is not None and self._peer_namespace(scope):
            return await self.app(scope, receive, send)

        from .native import namespace as native_namespace, bearer as native_bearer, respond as native_respond
        if scope['type'] == 'http' and native_namespace(scope):
            from ..core.auth_runtime import get_auth_runtime
            try:
                runtime = get_auth_runtime()
                if runtime is None:
                    raise ValueError
                # Native routes authorize the bearer themselves in their store transaction.
                info = await runtime.token_info(native_bearer(scope), legacy=False)
            except (ValueError, RuntimeError, UnicodeError):
                _audit_auth_rejection(scope)
                return await native_respond(send, 401, {'error':'auth_runtime_authority'})
            scope.setdefault('state', {})[REQUEST_TOKEN_INFO_STATE_KEY] = request_token_info_snapshot(info)
            tok = current_token_info.set(info)
            try:
                return await self.app(scope, receive, send)
            finally:
                current_token_info.reset(tok)

        from .graph_read import namespace, respond, PATH, TICKETS
        if namespace(scope):
            from ..core.auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
            header = dict(scope.get('headers', [])).get(b'authorization', b'')
            try:
                if runtime is None or not header.startswith(b'Bearer '):
                    raise ValueError
                token = header[7:].decode('utf8')
                route = scope.get('path', '')
                if route in (PATH, TICKETS+'session-read', TICKETS+'long-observer-authorize'):
                    from ..core.authority_reads import bearer_admission
                    bearer_admission(runtime, token)
                else:
                    await runtime.authenticate(token, internal=True)
            except (ValueError, RuntimeError):
                _audit_auth_rejection(scope)
                return await respond(send,401,{'error':'auth_runtime_authority'})
            scope['auth17_transport_bearer'] = token
            tok = current_token_info.set({'type':'auth17-internal','client_name':'internal-long','permissions':[]})
            try:
                return await self.app(scope, receive, send)
            finally:
                current_token_info.reset(tok)

        # Routes publiques → pas d'auth
        from .human import public_begin, public_callback
        from .browser import public_browser
        from .cli_login import public_cli
        if public_begin(scope) or public_callback(scope) or public_browser(scope) or public_cli(scope):
            return await self.app(scope,receive,send)
        from .oauth import public as oauth_public
        if oauth_public(scope):
            return await self.app(scope, receive, send)
        from .publication_page import public as publication_public
        if publication_public(scope):
            return await self.app(scope, receive, send)
        if path in self.PUBLIC_PATHS:
            return await self.app(scope, receive, send)
        if any(path.startswith(p) for p in self.PUBLIC_PREFIXES):
            return await self.app(scope, receive, send)

        # #1592: the single browser session is the Portal identity on Portal API
        # routes. An explicit Bearer keeps its meaning (agents, CLI, legacy).
        from .portal_session import portal_route, has_bearer, portal_identity
        if scope["type"] == "http" and portal_route(scope) and not has_bearer(scope):
            admitted = await portal_identity(scope)
            if admitted is not None:
                status, value = admitted
                if status != 200:
                    from .browser import response as browser_response
                    _audit_auth_rejection(scope)
                    return await browser_response(send, status, value)
                state = scope.setdefault("state", {})
                state[REQUEST_TOKEN_INFO_STATE_KEY] = request_token_info_snapshot(value)
                tok = current_token_info.set(value)
                try:
                    return await self.app(scope, receive, send)
                finally:
                    current_token_info.reset(tok)

        # Extraire le Bearer token
        token = self._extract_token(scope)
        token_info = None

        if token:
            # Valider le token (bootstrap key puis TokenService S3)
            token_info = await self._validate_token(token)

        # Managed native credentials never inherit the legacy cookie/query carriers.
        if token_info and token_info.get('type') == 'auth17' and token_info.get('mode') == 'managed':
            headers = [v for k, v in scope.get('headers', ()) if k == b'authorization']
            if len(headers) != 1 or headers[0] != b'Bearer ' + token.encode():
                token_info = None

        # A caller without a session principal would share the unbound MCP sessions.
        session_user = None if token_info is None else mcp_session_user(token_info)
        if session_user is None and path in ("/mcp", "/mcp/"):
            token_info = None

        # Bloquer si pas de token valide sur route non-publique
        if token_info is None:
            body = json.dumps({"error": "Authorization header required"}).encode()
            headers = [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
            ]
            if path in ("/mcp", "/mcp/"):
                # AUTH-5a: RFC 9728 discovery pointer, only when OAuth is configured.
                from .oauth import challenge
                value = challenge(token is not None)
                if value is not None:
                    headers.append((b"www-authenticate", value))
            await send({"type": "http.response.start", "status": 401, "headers": headers})
            await send({"type": "http.response.body", "body": body})

            # Audit log pour les rejets d'auth (AuditMiddleware ne voit pas
            # les 401 car Auth court-circuite avant de l'atteindre)
            _audit_auth_rejection(scope)
            return

        # Mettre à jour le store global (visible par les session tasks MCP)
        update_fresh_token(token_info)

        # P10-1: identity bound to this exact HTTP request.  MCP 1.27 carries
        # the Starlette Request (and its scope state) into each low-level tool
        # handler even when the session task's contextvars are stale.
        state = scope.setdefault("state", {})
        if not isinstance(state, dict):
            raise RuntimeError("ASGI request state must be a dictionary")
        state[REQUEST_TOKEN_INFO_STATE_KEY] = request_token_info_snapshot(token_info)

        # The MCP SDK binds each session to this principal (GET, POST and DELETE).
        if session_user is not None:
            scope["user"] = session_user

        # Injecter dans le contextvar
        tok = current_token_info.set(token_info)
        try:
            await self.app(scope, receive, send)
        finally:
            current_token_info.reset(tok)

    def _extract_token(self, scope) -> Optional[str]:
        """
        Extrait le token depuis Authorization, cookie HttpOnly ou query string.

        Priorité (LM2-04 fix) :
        1. Header ``Authorization: Bearer <token>`` (agents MCP, CLI)
        2. Cookie ``livemem_auth`` HttpOnly (web UI, jamais lisible par JS)
        3. Query string ``?token=<token>`` (legacy, navigateurs sans cookie)
        """
        headers = dict(scope.get("headers", []))
        auth = headers.get(b"authorization", b"").decode()
        if auth.startswith("Bearer "):
            return auth[7:]

        # LM2-04 fix : extraire le cookie d'authentification.
        # HttpOnly côté serveur ⇒ inaccessible à un XSS, contrairement à
        # localStorage qui était exfiltrable trivialement (api.js historique).
        cookie_header = headers.get(b"cookie", b"").decode()
        if cookie_header:
            from ..core.local_mode import mode_fields
            epoch = mode_fields()['mode_epoch']
            epochs = [part.strip().partition('=')[2] for part in cookie_header.split(';')
                      if part.strip().partition('=')[0] == 'livemem_mode_epoch']
            for raw in cookie_header.split(";"):
                pair = raw.strip().split("=", 1)
                if len(pair) == 2 and pair[0].strip() == AUTH_COOKIE_NAME:
                    val = pair[1].strip()
                    if val:
                        if epoch and (len(epochs) != 1 or not hmac.compare_digest(
                                epochs[0], _epoch_cookie_value(val, epoch))):
                            return None
                        return val

        # Fallback: query string ?token=xxx (pour les navigateurs)
        qs = scope.get("query_string", b"").decode()
        for param in qs.split("&"):
            if param.startswith("token="):
                return param[6:]
        return None

    async def _validate_token(self, token: str) -> Optional[dict]:
        """
        Valide un token et retourne ses infos.

        Deux modes de validation :
        1. Bootstrap key → admin total (pour le premier démarrage)
        2. TokenService → lookup SHA-256 dans _system/tokens.json sur S3

        Args:
            token: Token brut (ex: "lm_a1B2c3..." ou bootstrap key)

        Returns:
            Dict {client_name, permissions, allowed_resources} ou None
        """
        settings = get_settings()

        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        if runtime is not None:
            try:
                return await runtime.token_info(token)
            except RuntimeError:
                return None

        # Mode 1 : Bootstrap key → admin total
        # VULN-04 fix : comparaison constant-time pour éviter les timing attacks
        if hmac.compare_digest(token, settings.admin_bootstrap_key):
            return {
                "type": "bootstrap",
                "client_name": "admin",
                "permissions": ["admin", "read", "write"],
                "allowed_resources": [],  # admin bypass ; [] n'est pas un wildcard
                "token_hash": None,  # bootstrap n'a pas de hash S3
            }

        # Mode 2 : Validation via TokenService (tokens stockés sur S3)
        try:
            from ..core.tokens import get_token_service

            token_info = await get_token_service().validate_token(token)
            if token_info:
                return token_info
        except Exception as e:
            # Si S3 n'est pas configuré ou tokens.json n'existe pas,
            # on continue silencieusement (le token sera invalide)
            logger.warning("TokenService error: %s", e)

        return None  # Token invalide


class LoggingMiddleware:
    """
    Middleware ASGI de logging des requêtes HTTP.

    Emits structured JSON log lines to stderr with:
    request_id, method, path, status, latency_ms, client identity.
    """

    # Paths not worth logging (high-frequency probes)
    _QUIET_PATHS = {"/health", "/metrics"}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        path = scope.get("path", "")
        method = scope.get("method", "?")
        t0 = time.monotonic()
        status_code = 0

        async def send_wrapper(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message.get("status", 0)
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            elapsed = round((time.monotonic() - t0) * 1000, 1)
            # Skip health/metrics probes to reduce noise
            if path not in self._QUIET_PATHS:
                token_info = current_token_info.get()
                entry = {
                    "request_id": current_request_id.get(),
                    "method": method,
                    "path": path,
                    "status": status_code,
                    "latency_ms": elapsed,
                }
                if token_info:
                    entry["client"] = token_info.get("client_name", "anonymous")
                # LM2-17 fix : utiliser X-Forwarded-For pour avoir l'IP réelle
                # du client derrière le WAF (au lieu de l'IP du WAF lui-même)
                entry["client_ip"] = _client_ip_from_scope(scope)
                logger.info(json.dumps(entry, ensure_ascii=False))


class StaticFilesMiddleware:
    """
    Middleware ASGI pour servir l'interface web et l'API REST.

    Routes interceptées :
    - GET /live           → Redirection vers l'Overview de l'espace dans le Portal
    - GET /static/*       → Fichiers statiques (CSS, JS, images)
    - GET /api/spaces     → Liste des espaces (JSON)
    - GET /api/space/{id} → Info complète d'un espace (JSON)
    - GET /api/live/{id}  → Notes live d'un espace (JSON)
    - GET /api/bank/{id}  → Liste des fichiers bank (JSON)
    - GET /api/bank/{id}/{filename} → Contenu d'un fichier bank (JSON)

    Toutes les autres routes passent au handler suivant (MCP Streamable HTTP).
    """

    # Fixed compiled Portal output, grouped by the startup choice that admits it.
    _PORTAL_PROBE_FILES = frozenset({"probe.html", "portal.js", "portal.css"})
    _PORTAL_SHELL_FILES = frozenset({"shell.js", "shell-react.js", "shell-ui.js", "shell-runtime.js", "shell-space.js", "shell.css"})
    _PORTAL_SHARED_FILES = frozenset({
        "manifest.json", "InstrumentSans.woff2", "InstrumentSans-Italic.woff2",
        "THIRD_PARTY_NOTICES.txt",
    })
    _PORTAL_FILES = _PORTAL_PROBE_FILES | _PORTAL_SHELL_FILES | _PORTAL_SHARED_FILES
    # All fixed scripts fit the ordinary 512 KiB cap, including Space's partition.
    PORTAL_RESPONSE_LIMITS = {'/static/portal/shell.js': 512 * 1024,
                              '/api/backups/archive': None}  # exact disk-backed streaming route
    def __init__(self, app):
        import os

        self.app = app
        self._static_dir = os.path.join(
            os.path.dirname(os.path.dirname(__file__)), "static"
        )
        # UI-FOUNDATION is an isolated delivery witness, never a default UI.
        # Capture the explicit opt-in at process startup; no session/API owner.
        self._portal_probe_enabled = os.environ.get("HIVEMIND_PORTAL_PROBE") == "1"
        if "HIVEMIND_PORTAL_SHELL" in os.environ:
            logger.warning("HIVEMIND_PORTAL_SHELL is retired; serving the React Portal at /")

    def _portal_file_allowed(self, name: str) -> bool:
        if name in self._PORTAL_PROBE_FILES:
            return self._portal_probe_enabled
        if name in self._PORTAL_SHELL_FILES:
            return True
        if name in self._PORTAL_SHARED_FILES:
            return True
        return False

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        method = scope.get("method", "GET")

        if path in ("/admin/portal-probe", "/admin/portal-probe/"):
            if self._portal_probe_enabled:
                await self._serve_file(send, "portal/probe.html", "text/html; charset=utf-8")
            else:
                await self._send_static_404(send)
            return

        # Transitional compatibility path for 1.7.x. A constant destination
        # keeps this a same-origin redirect; the browser carries any fragment
        # from the old URL across the redirect without sending it to the server.
        if path in ("/admin", "/admin/"):
            await send({"type": "http.response.start", "status": 301, "headers": [
                (b"location", b"/"),
                (b"content-length", b"0"),
                (b"cache-control", b"no-cache"),
                *self._html_security_headers(),
            ]})
            await send({"type": "http.response.body", "body": b""})
            return

        # Cover the static HTML alias too: gating only /admin/portal-probe
        # would leave an unqualified public feature reachable through /static.
        if path == "/static/portal" or path.startswith("/static/portal/"):
            name = path.removeprefix("/static/portal/")
            if not self._portal_file_allowed(name):
                await self._send_static_404(send)
                return

        # Health check — réponse directe (pas de MCP, pas d'auth)
        if path == "/health":
            await self._handle_health(send)
            return

        # Old viewer bookmarks enter the authenticated Portal. Only a single,
        # valid space identifier can be interpolated into the fixed fragment.
        if path in ("/live", "/live/"):
            try:
                query = parse_qs(scope.get("query_string", b"").decode("ascii"), max_num_fields=32, keep_blank_values=True)
                spaces = query.get("space", [])
            except (ValueError, UnicodeError):
                spaces = []
            location = "/#/spaces"
            if len(spaces) == 1 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", spaces[0]):
                # #2157: the former Supervisor mode is the Space Overview.
                location += f"/{spaces[0]}"
            await send({"type": "http.response.start", "status": 302, "headers": [
                (b"location", location.encode("ascii")),
                (b"content-length", b"0"),
                (b"cache-control", b"no-cache"),
                *self._html_security_headers(),
            ]})
            await send({"type": "http.response.body", "body": b""})
            return

        # The React Portal is the only Hivemind shell and owns the site root.
        if path == "/":
            await self._serve_file(send, "admin-react.html", "text/html; charset=utf-8")
            return

        # Fichiers statiques (CSS, JS, images)
        if path.startswith("/static/"):
            rel_path = path[len("/static/") :]
            if (
                rel_path
                and not rel_path.startswith(("/", "\\"))
                and ".." not in rel_path
            ):
                ct = self._guess_content_type(rel_path)
                await self._serve_file(send, rel_path, ct)
            else:
                # Fail closed: any rejected /static/ path is a generic 404,
                # never a silent fallthrough to the MCP handler below
                # (P8-1a, static-serving hardening).
                await self._send_static_404(send)
            return

        if path == '/api/backups/archive':
            from .backup_archive import endpoint
            return await endpoint(self, scope, receive, send)

        # API REST — Tool proxy (admin console)
        if path == "/api/tool" and method == "POST":
            await self._api_tool_call(receive, send, scope=scope)
            return

        # API REST — Login (LM2-04 fix : émet un cookie HttpOnly)
        if path == "/api/login" and method == "POST":
            await self._api_login(scope, receive, send)
            return

        # API REST — Logout (efface le cookie HttpOnly)
        if path == "/api/logout" and method == "POST":
            await self._api_logout(send)
            return

        # API REST — Liste des espaces
        if path == "/api/spaces" and method == "GET":
            await self._api_spaces(scope, send)
            return

        # API REST — Info d'un espace
        if path.startswith("/api/space/") and method == "GET":
            space_id = path[len("/api/space/") :]
            if space_id and "/" not in space_id:
                await self._api_space_info(send, space_id)
                return

        # API REST — Notes live
        if path.startswith("/api/live/") and method == "GET":
            space_id = path[len("/api/live/") :]
            if space_id and "/" not in space_id:
                qs = scope.get("query_string", b"").decode()
                await self._api_live_notes(send, space_id, qs)
                return

        # API REST — Bank (liste ou fichier)
        if path.startswith("/api/bank/") and method == "GET":
            remainder = path[len("/api/bank/") :]
            parts = remainder.split("/", 1)
            if len(parts) == 1 and parts[0]:
                await self._api_bank_list(send, parts[0])
                return
            elif len(parts) == 2 and parts[0] and parts[1]:
                await self._api_bank_file(send, parts[0], parts[1])
                return

        # Passer au handler suivant (MCP Streamable HTTP)
        await self.app(scope, receive, send)

    # ─────────────────── Health Check ───────────────────

    async def _handle_health(self, send):
        """
        Endpoint /health — reads the shared dependency heartbeat, never probes.

        Returns 200 + {"status": "healthy"} when all dependencies are reachable,
        200 + {"status": "degraded"} when some are down,
        or 503 + {"status": "unhealthy"} when critical deps fail.
        """
        import json
        from pathlib import Path

        version_file = Path(__file__).parent.parent.parent.parent / "VERSION"
        version = version_file.read_text().strip() if version_file.exists() else "dev"

        # AUTH17 route readiness is safe to report on this already-public
        # discovery endpoint: expose only a finite state, never configuration
        # values, paths, identities, or credentials. The upgrade runner uses
        # it to distinguish an intentional disabled gate from a ready Core.
        from ..core.auth_runtime import get_auth_runtime

        auth_runtime = get_auth_runtime()
        if auth_runtime is None or auth_runtime.state != "ready":
            native_auth_routes = "unavailable"
        elif not auth_runtime.native_route_ready:
            native_auth_routes = "disabled"
        else:
            native_auth_routes = "ready"

        from ..core.service_health import overall_status, service_health_snapshot

        snapshot = service_health_snapshot()
        overall = overall_status(snapshot)
        status_code = 503 if overall == "unhealthy" else 200

        result = {
            "status": overall,
            "service": "hivemind",
            "version": version,
            "transport": "streamable-http",
            "native_auth_routes": native_auth_routes,
            **snapshot,
        }
        # LOCAL-2 (§7.5): the UI invalidates state from another mode epoch.
        from ..core.local_mode import mode_fields
        result.update(mode_fields())

        body = json.dumps(result).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status_code,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    # ─────────────────── API Handlers ───────────────────

    async def _api_tool_call(self, receive, send, *, scope=None):
        """
        POST /api/tool — proxies tool calls from the admin web UI.

        Accepts ``{"tool": "tool_name", "arguments": {...}}`` and calls
        the MCP tool directly via the tool registry. Auth context is
        already set by AuthMiddleware (cookie HttpOnly).

        Each tool enforces its own permissions internally.

        Security (ADM-* fixes from audit 2026-05-16):
        - ADM-06 (amended v1.7.0, #598): write permission minimum, except the
          frozen read-only Portal allowlist for read-tier tokens
        - ADM-05: Request body limited to api_tool_max_body_bytes
        - ADM-08: Audit log includes tool name and argument keys
        - ADM-02: Exception messages use safe_error() (no leakage)
        """
        try:
            # ADM-06, amended for v1.7.0 (#598, contract §7.1.4). An
            # unauthenticated request is refused before its body is read; the
            # permission tier is decided below, after the body is received.
            from ..auth.context import get_effective_token_info, write_permission_error
            from ..auth.portal_access import portal_read_only_tool_allowed

            if get_effective_token_info() is None:
                await self._send_json(send, write_permission_error(None), 403)
                return

            # ADM-05 fix: limit request body size to prevent memory exhaustion.
            from ..config import get_settings as _adm_gs
            max_body = _adm_gs().api_tool_max_body_bytes

            body_chunks: list[bytes] = []
            total_len = 0
            more_body = True
            while more_body:
                message = await receive()
                if message["type"] == "http.request":
                    chunk = message.get("body", b"")
                    total_len += len(chunk)
                    if total_len > max_body:
                        await self._send_json(
                            send,
                            {"status": "error", "message": "Request body too large"},
                            413,
                        )
                        return
                    body_chunks.append(chunk)
                    more_body = message.get("more_body", False)
                else:
                    break
            raw_body = b"".join(body_chunks)

            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except (json.JSONDecodeError, UnicodeDecodeError):
                await self._send_json(
                    send, {"status": "error", "message": "Invalid JSON body"}, 400
                )
                return
            if not isinstance(payload, dict):
                await self._send_json(
                    send, {"status": "error", "message": "Invalid JSON body"}, 400
                )
                return

            # One fresh identity snapshot, taken after the whole body was
            # received and with no await before dispatch, decides the tier:
            # a revocation, downgrade or promotion during the receive loop
            # applies here (PR #725 R1 F1). Write, manage and admin keep the
            # historical path; any other token is limited to the read-only
            # Portal allowlist, and every refusal reuses one body so existing
            # and unknown tools look alike.
            route_token = get_effective_token_info()
            route_err = write_permission_error(route_token)
            from .context import is_browser, is_managed
            tool = payload.get("tool")
            native_space_dispatch = (is_browser(route_token) and tool in ("space_create", "space_delete")
                                     or is_managed(route_token) and tool in ("space_create", "space_personal"))
            if route_err and not native_space_dispatch and (
                route_token is None
                or not portal_read_only_tool_allowed(route_token, payload.get("tool"), payload.get("arguments"))
            ):
                from .context import is_browser, session_unavailable
                if is_browser(route_token):
                    # #1592: a function, not a right, is missing for the session.
                    route_err = session_unavailable(str(payload.get("tool") or "tool"))
                await self._send_json(send, route_err, 403)
                return

            tool_name = (payload.get("tool") or "").strip()
            arguments = payload.get("arguments", {})

            if not tool_name:
                await self._send_json(
                    send, {"status": "error", "message": "Missing 'tool' field"}, 400
                )
                return

            # ADM-08 fix: audit log with tool name before execution.
            # Only argument keys are logged (not values, which may be sensitive).
            # LOCAL-2: a local caller is audited by its declared label and kind.
            from .context import get_local_caller
            local_caller = get_local_caller()
            token_info = (local_caller.token_view() if local_caller is not None
                          else current_token_info.get())
            audit_logger.info(
                json.dumps(
                    {
                        "event": "admin_tool_call",
                        "request_id": current_request_id.get(),
                        "tool": tool_name,
                        "arguments_keys": list(arguments.keys()),
                        "client": token_info.get("client_name", "?")
                        if token_info
                        else "?",
                    },
                    ensure_ascii=False,
                )
            )
            record_event(
                event="admin_tool_call",
                tool=tool_name,
                arguments=arguments,
                client=(token_info.get("client_name") if token_info else None),
                auth_type=(token_info.get("type") if token_info else None),
            )

            from ..tools import call_tool_direct

            result = await call_tool_direct(tool_name, arguments)
            if (scope is not None and tool_name == 'long_document_get'
                    and arguments.get('include_content') is True
                    and isinstance(result, dict) and result.get('status') == 'ok'
                    and any(isinstance(result.get(field), str)
                            for field in ('content', 'content_base64'))):
                # The document engine already owns the admitted content size.
                # Preserve the compatibility JSON without a second, smaller cap.
                scope['hivemind.full_document_response'] = True
            await self._send_json(send, result)
        except Exception as e:
            # ADM-02 fix: use safe_error() to prevent exception message leakage.
            # The full exception is logged server-side, but the client only
            # sees a generic message (unless MCP_SERVER_DEBUG=true).
            logger.exception("/api/tool error")
            from ..auth.context import safe_error
            await self._send_json(send, safe_error(e, "/api/tool"), 500)

    async def _api_login(self, scope, receive, send):
        """
        LM2-04 fix : authentification web via cookie HttpOnly.

        Reçoit ``POST /api/login`` avec ``{"token": "lm_..."}`` ou
        ``{"token": "<bootstrap_key>"}``. Valide via le pipeline standard
        (TokenService + bootstrap), puis émet un cookie ``livemem_auth``
        avec les flags ``HttpOnly`` (anti-XSS), ``SameSite=Strict`` (anti-CSRF)
        et ``Secure`` (HTTPS-only, sauf en HTTP local pour le développement).

        Le cookie est inaccessible au JavaScript (différence majeure avec
        l'ancien stockage ``localStorage`` qui était trivialement exfiltrable
        par un XSS comme LM2-01).

        Returns:
            ``{"status": "ok", "client_name": ..., "permissions": ...}``
            avec ``Set-Cookie`` header. ``401`` si token invalide.

        #3123: with the authority runtime (every serving authenticated
        deployment) an agent token cannot open a Portal session: the runtime
        admits only managed credentials, and those are accepted in an
        ``Authorization: Bearer`` header only. The route refuses before reading
        the body and sets no cookie. People sign in with their own account.
        """
        from ..core.auth_runtime import get_auth_runtime
        if get_auth_runtime() is not None:
            audit_logger.info(json.dumps({
                "event": "login_failed", "request_id": current_request_id.get(), "path": "/api/login",
                "status": 403, "reason": "portal_token_sign_in_unavailable"}, ensure_ascii=False))
            # The audit log stream records the refusal; the in-memory audit ring keeps its
            # four approved emit sites (ADMIN_CONSOLE_DESIGN.md §6.1, #3138).
            await self._send_json(send, {
                "status": "error", "error": "portal_token_sign_in_unavailable",
                "message": "Agent access tokens cannot open a Portal session. Sign in with your account."}, 403)
            return
        try:
            # Lire le body (1 chunk suffit pour un payload {"token": "..."})
            body_chunks: list[bytes] = []
            more_body = True
            while more_body:
                message = await receive()
                if message["type"] == "http.request":
                    body_chunks.append(message.get("body", b""))
                    more_body = message.get("more_body", False)
                else:
                    break
            raw_body = b"".join(body_chunks)

            try:
                payload = json.loads(raw_body.decode("utf-8")) if raw_body else {}
            except (json.JSONDecodeError, UnicodeDecodeError):
                await self._send_json(
                    send,
                    {"status": "error", "message": "Invalid JSON body"},
                    400,
                )
                return

            token = (payload.get("token") or "").strip()
            if not token:
                await self._send_json(
                    send,
                    {"status": "error", "message": "The 'token' field is required"},
                    400,
                )
                return

            # Réutilise la pile d'auth standard (bootstrap + TokenService).
            # On instancie un AuthMiddleware just-in-time pour ne pas dupliquer
            # la logique de validation (single source of truth).
            auth = AuthMiddleware(None)
            token_info = await auth._validate_token(token)

            if token_info is None:
                # Audit log explicite (cohérent avec le rejet middleware)
                audit_logger.info(
                    json.dumps(
                        {
                            "event": "login_failed",
                            "request_id": current_request_id.get(),
                            "path": "/api/login",
                            "status": 401,
                            "reason": "invalid_token",
                        },
                        ensure_ascii=False,
                    )
                )
                record_event(event="login_failed")
                await self._send_json(
                    send,
                    {"status": "error", "message": "Invalid token"},
                    401,
                )
                return

            # Construire les flags du cookie. ``Secure`` n'est ajouté qu'en HTTPS
            # détecté via l'en-tête X-Forwarded-Proto (cas WAF Caddy en prod)
            # ou via le scheme ASGI direct. En dev HTTP pur on l'omet sinon
            # le navigateur ignore le cookie.
            # This flag can only tighten cookie delivery; it does not attest a
            # native identity or authorize forwarded ingress. Preserve bundled
            # Caddy HTTP development and upstream-TLS deployment modes.
            is_https = scope.get("scheme") == "https" or any(
                any(part.strip().lower() == b"https" for part in value.split(b","))
                for name, value in scope.get("headers", ())
                if name == b"x-forwarded-proto"
            )

            cookie_parts = [
                f"{AUTH_COOKIE_NAME}={token}",
                "Path=/",
                "HttpOnly",
                "SameSite=Strict",
            ]
            if is_https:
                cookie_parts.append("Secure")
            # Pas de Max-Age : cookie de session (s'efface à la fermeture du navigateur).
            # L'expiration applicative est gérée par le TokenService (expires_at).
            cookie_value = "; ".join(cookie_parts)
            from ..core.local_mode import mode_fields
            epoch_cookie = '; '.join([
                f"livemem_mode_epoch={_epoch_cookie_value(token, mode_fields()['mode_epoch'])}", *cookie_parts[1:]])

            audit_logger.info(
                json.dumps(
                    {
                        "event": "login_success",
                        "request_id": current_request_id.get(),
                        "client": token_info.get("client_name", "?"),
                        "auth_type": token_info.get("type", "?"),
                    },
                    ensure_ascii=False,
                )
            )
            record_event(
                event="login_success",
                client=token_info.get("client_name"),
                auth_type=token_info.get("type"),
            )

            body = json.dumps(
                {
                    "status": "ok",
                    "client_name": token_info.get("client_name", "?"),
                    "permissions": token_info.get("permissions", []),
                    "allowed_resources": token_info.get("allowed_resources", []),
                },
                ensure_ascii=False,
            ).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 200,
                    "headers": [
                        (b"content-type", b"application/json; charset=utf-8"),
                        (b"content-length", str(len(body)).encode()),
                        (b"set-cookie", cookie_value.encode()),
                        (b"set-cookie", epoch_cookie.encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
        except Exception as e:
            logger.exception("/api/login error")
            from ..auth.context import safe_error

            await self._send_json(send, safe_error(e, "/api/login"), 500)

    async def _api_logout(self, send):
        """
        Efface le cookie d'authentification HttpOnly (LM2-04 fix).

        Envoie un cookie ``Max-Age=0`` qui force le navigateur à
        l'oublier immédiatement. Note : ce ne révoque PAS le token
        côté serveur (le token reste valide pour les agents MCP qui
        l'utilisent en Bearer header) — pour une révocation effective
        utiliser ``admin_revoke_token``.
        """
        expired_cookie = (
            f"{AUTH_COOKIE_NAME}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
        )
        body = json.dumps({"status": "ok"}).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                    (b"set-cookie", expired_cookie.encode()),
                    (b"set-cookie", b"livemem_mode_epoch=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def _api_spaces(self, scope, send):
        """Liste des espaces."""
        try:
            from ..core.space import get_space_service

            # HM-03 fix : logique 3-branches IDENTIQUE à l'outil MCP space_list,
            # via le store FRAIS. Ne JAMAIS collapser allowed_resources=[] en None.
            # Pour un token NON-admin, [] signifie « aucun accès » (v1.5.0), pas
            # « tous ». L'ancien `allowed if allowed else None` traitait la liste
            # vide (falsy) comme None → list_spaces renvoyait TOUS les espaces à un
            # token muté (fuite de métadonnée inter-espaces, fail-open).
            token_info = _get_effective_token_info()
            if token_info is None:
                await self._send_json(
                    send,
                    {"status": "error", "message": "Authentication required"},
                    401,
                )
                return

            from .context import listable_space_ids

            # admin v2 → tous les espaces ; legacy v3 → liste courante filtrée.
            allowed_ids = (await read_authority(listable_space_ids, token_info))

            result = await get_space_service().list_spaces(allowed_space_ids=allowed_ids)
            fresh = _get_effective_token_info()
            if fresh is None or (await read_authority(listable_space_ids, fresh)) != allowed_ids:
                result = {"status": "error", "code": "cursor_invalid",
                          "message": "Space access changed; refresh the list"}
            await self._send_json(send, result)
        except Exception as e:
            logger.exception("/api/spaces error")
            from ..auth.context import safe_error

            await self._send_json(send, safe_error(e, "/api/spaces"), 500)

    async def _api_space_info(self, send, space_id: str):
        """Info complète d'un espace (meta + rules + stats)."""
        try:
            # VULN-02 fix : vérifier l'accès à l'espace
            access_err = (await read_authority(check_access, space_id))
            if access_err:
                await self._send_json(send, access_err, 403)
                return

            from ..core.models import GRAPH_TOKEN_MASK
            from ..core.space import get_space_service
            from ..core.storage import get_storage

            svc = get_space_service()
            info = await svc.get_info(space_id)
            if info.get("status") != "ok":
                await self._send_json(send, info)
                return

            # Ajouter les rules
            rules_result = await svc.get_rules(space_id)
            info["rules"] = rules_result.get("rules", "")

            # Ajouter les métadonnées complètes (pour graph_memory, etc.)
            storage = get_storage()
            meta = await storage.get_json(f"{space_id}/_meta.json")
            if meta:
                info["total_notes_processed"] = meta.get("total_notes_processed", 0)
                if meta.get("graph_memory"):
                    # VULN-12 fix : masquer le token Graph Memory dans la réponse
                    gm = dict(meta["graph_memory"])
                    if gm.get("token"):
                        gm["token"] = GRAPH_TOKEN_MASK
                    info["graph_memory"] = gm

            await self._send_json(send, info)
        except Exception as e:
            logger.exception("/api/space/<id> error")
            from ..auth.context import safe_error

            await self._send_json(send, safe_error(e, "/api/space/<id>"), 500)

    async def _api_live_notes(self, send, space_id: str, query_string: str):
        """Notes live avec filtres optionnels."""
        try:
            # VULN-02 fix : vérifier l'accès à l'espace
            access_err = (await read_authority(check_access, space_id))
            if access_err:
                await self._send_json(send, access_err, 403)
                return

            from ..core.live import get_live_service
            from urllib.parse import parse_qs

            params = parse_qs(query_string)
            result = await get_live_service().read_notes(
                space_id=space_id,
                limit=int(params.get("limit", ["500"])[0]),
                category=params.get("category", [""])[0],
                agent=params.get("agent", [""])[0],
                since=params.get("since", [""])[0],
            )
            await self._send_json(send, result)
        except Exception as e:
            logger.exception("/api/live_notes error")
            from ..auth.context import safe_error

            await self._send_json(send, safe_error(e, "/api/live_notes"), 500)

    async def _api_bank_list(self, send, space_id: str):
        """Liste des fichiers bank."""
        try:
            # VULN-02 fix : vérifier l'accès à l'espace
            access_err = (await read_authority(check_access, space_id))
            if access_err:
                await self._send_json(send, access_err, 403)
                return

            from ..core.storage import get_storage, inventory_object_size

            storage = get_storage()

            # Vérifier l'existence de l'espace
            if not await storage.exists(f"{space_id}/_meta.json"):
                await self._send_json(
                    send,
                    {
                        "status": "not_found",
                        "message": f"Space '{space_id}' not found",
                    },
                )
                return

            # Lister les fichiers bank
            # VULN-11 fix : utiliser bank_relpath au lieu de split("/")[-1]
            from ..core.storage import bank_relpath

            objects = await storage.list_objects(f"{space_id}/bank/")
            files = []
            for obj in objects:
                key = obj["Key"]
                if key.endswith(".keep"):
                    continue
                filename = bank_relpath(key, space_id)
                files.append(
                    {
                        "filename": filename,
                        "size": inventory_object_size(
                            obj, missing_as_zero=True
                        ),
                        "last_modified": obj.get("LastModified", ""),
                    }
                )

            await self._send_json(
                send,
                {
                    "status": "ok",
                    "space_id": space_id,
                    "files": files,
                    "total": len(files),
                },
            )
        except Exception as e:
            logger.exception("/api/bank_list error")
            from ..auth.context import safe_error

            await self._send_json(send, safe_error(e, "/api/bank_list"), 500)

    async def _api_bank_file(self, send, space_id: str, filename: str):
        """Contenu d'un fichier bank."""
        try:
            # VULN-02 fix : vérifier l'accès à l'espace
            access_err = (await read_authority(check_access, space_id))
            if access_err:
                await self._send_json(send, access_err, 403)
                return

            from ..core.storage import get_storage
            from urllib.parse import unquote

            storage = get_storage()
            filename = unquote(filename)

            # VULN-09 fix : valider le filename contre path traversal
            if ".." in filename or filename.startswith("/"):
                await self._send_json(
                    send, {"status": "error", "message": "Invalid filename"}, 400
                )
                return

            key = f"{space_id}/bank/{filename}"
            content = await storage.get(key)
            if content is None:
                await self._send_json(
                    send,
                    {
                        "status": "not_found",
                        "message": f"File '{filename}' not found",
                    },
                )
                return

            await self._send_json(
                send,
                {
                    "status": "ok",
                    "space_id": space_id,
                    "filename": filename,
                    "content": content,
                    "size": len(content.encode("utf-8")),
                },
            )
        except Exception as e:
            logger.exception("/api/bank_file error")
            from ..auth.context import safe_error

            await self._send_json(send, safe_error(e, "/api/bank_file"), 500)

    # ─────────────────── Utilitaires ───────────────────

    async def _send_json(self, send, data: dict, status: int = 200):
        """Envoie une réponse JSON."""
        import json

        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode()),
                    # VULN-17 fix : CORS supprimé — l'interface web est servie
                    # par le même serveur (même origine), pas besoin de CORS.
                    # Les agents MCP utilisent /mcp, pas /api/*.
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def _serve_file(self, send, filename: str, content_type: str):
        """Sert un fichier statique."""
        import os

        filepath = os.path.join(self._static_dir, filename)

        # P8-1a defense-in-depth: independent containment check (in addition
        # to the route matcher's rel_path guard), so any current or future
        # caller of _serve_file with an unsanitized filename still fails
        # closed instead of reading outside _static_dir (os.path.join
        # silently discards its first argument when filename is absolute).
        static_root = os.path.realpath(self._static_dir) + os.sep
        resolved = os.path.realpath(filepath)
        if not resolved.startswith(static_root):
            await self._send_static_404(send)
            return

        # The resolved target owns the feature boundary, independently of URL
        # spelling or future callers: dot/empty segments, symlink aliases and
        # case-insensitive filesystems must not bypass the default-off gate.
        portal_root = os.path.realpath(os.path.join(self._static_dir, "portal")).casefold()
        is_portal = resolved.casefold() == portal_root or resolved.casefold().startswith(portal_root + os.sep)
        if is_portal and (
            not filename.startswith("portal/")
            or not self._portal_file_allowed(filename.removeprefix("portal/"))
        ):
            await self._send_static_404(send)
            return
        if not os.path.exists(filepath):
            await self._send_static_404(send)
            return

        with open(filepath, "rb") as f:
            body = f.read()

        if filename == "admin-react.html":
            from ..core.local_mode import mode_fields
            context = mode_fields()
            attributes = f' data-hivemind-auth="{context["auth_mode"]}" data-hivemind-epoch="{context["mode_epoch"]}"'
            body = body.replace(b'<html', b'<html' + attributes.encode('ascii'), 1)

        headers = [
            (b"content-type", content_type.encode()),
            (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-cache"),
        ]

        # ADM-03 fix: defense-in-depth security headers on HTML pages.
        # These duplicate what the WAF Caddy sets, but protect against
        # direct access on port 8002 (dev, debug, misconfigured deploy).
        if "text/html" in content_type:
            headers.extend(self._html_security_headers())

        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    def _html_security_headers() -> list[tuple[bytes, bytes]]:
        """En-têtes de sécurité partagés par toutes les réponses HTML,
        y compris le 404 statique générique (P8-1a)."""
        return [
            (
                b"content-security-policy",
                # HM-14 fix : form-action 'self' ajouté. form-action ne retombe
                # PAS sur default-src (spec CSP) : sans elle, un <form> injecté
                # (HTML brut dans une note rendue, ou bypass DOMPurify) pouvait
                # POSTer vers une origine externe.
                b"default-src 'self'; script-src 'self'; "
                b"style-src 'self' 'unsafe-inline'; "
                b"img-src 'self' data:; connect-src 'self'; "
                b"font-src 'self'; "
                b"frame-ancestors 'none'; object-src 'none'; "
                b"form-action 'self'; base-uri 'self'",
            ),
            (b"x-frame-options", b"DENY"),
            (b"x-content-type-options", b"nosniff"),
            (b"referrer-policy", b"strict-origin-when-cross-origin"),
            (
                b"permissions-policy",
                b"camera=(), microphone=(), geolocation=(), payment=()",
            ),
        ]

    async def _send_static_404(self, send):
        """404 générique pour /static/* : ne reflète jamais le chemin
        demandé et porte les mêmes en-têtes de sécurité que les réponses
        HTML 200 (P8-1a, §6.3 items 8-9)."""
        body = b"<h1>404 Not Found</h1>"
        headers = [
            (b"content-type", b"text/html"),
            (b"content-length", str(len(body)).encode()),
        ]
        headers.extend(self._html_security_headers())
        await send(
            {
                "type": "http.response.start",
                "status": 404,
                "headers": headers,
            }
        )
        await send({"type": "http.response.body", "body": body})

    @staticmethod
    def _guess_content_type(filename: str) -> str:
        """Devine le content-type à partir de l'extension."""
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
        return {
            "html": "text/html; charset=utf-8",
            "css": "text/css; charset=utf-8",
            "js": "application/javascript; charset=utf-8",
            "json": "application/json",
            "txt": "text/plain; charset=utf-8",
            "png": "image/png",
            "svg": "image/svg+xml",
            "ico": "image/x-icon",
            "woff2": "font/woff2",
        }.get(ext, "application/octet-stream")
