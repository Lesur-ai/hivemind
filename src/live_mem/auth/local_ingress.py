# -*- coding: utf-8 -*-
"""LOCAL-1 (#755) / LOCAL-2 (#756): ingress boundary for ``HIVEMIND_AUTH=off``.

Installed by ``create_app`` only when the local mode is selected; ``on`` never
constructs it. It implements AUTH_LOCAL_NONE_V170 §3, then (LOCAL-2) builds the
request's ``local_declared`` caller from ``X-Hivemind-Agent`` (§4) and forwards
only the classified data and static routes of §5. Every other route answers
``404`` before Auth, so AUTH17, OAuth, Graph rendezvous, Mesh and publication
namespaces are never reached under ``off``.

Locality is never inferred from a peer address behind a proxy or from a
forwarded header. Native ``loopback-bind`` checks the socket itself; the
container profile relies on the resolved host publication (deployment-owned,
see ``scripts/check_local_compose.py``). Rejections happen before any
downstream middleware runs and before the request body is read.
"""

from __future__ import annotations

import ipaddress
import json
import logging
from pathlib import Path
from urllib.parse import parse_qsl

from ..core.local_mode import LocalModeStartupError  # noqa: F401  (re-exported)
from ..middleware import current_request_id

audit_logger = logging.getLogger("live_mem.audit")

LOOPBACK_BIND = "loopback-bind"
CONTAINER_PROFILE = "container-loopback-publish"

# Public sanitized status routes; exempt from the Host rule only (§3.2).
STATUS_PATHS = frozenset({"/health", "/metrics"})
ALLOWED_METHODS = frozenset({"GET", "HEAD", "POST", "DELETE"})
DOCKER_MARKER = Path("/.dockerenv")
_COOKIE_NAME = b"livemem_auth"
_EXPIRED_COOKIE = b"livemem_auth=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0"
_EXPIRED_COOKIES = [
    (b'set-cookie', name + b'=; Path=/; HttpOnly; Secure; SameSite=Strict; Max-Age=0')
    for name in (b'__Host-hivemind_session', b'__Host-hivemind_csrf', b'__Host-hivemind_return',
                 b'__Host-hivemind_operator', b'__Host-hivemind_operator_csrf')
] + [(b'set-cookie', b'livemem_mode_epoch=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'),
     (b'set-cookie', _EXPIRED_COOKIE)]
_MAX_AUDIT_PATH = 256
_AGENT_HEADER = b"x-hivemind-agent"

# §5 routes forwarded under ``off`` (exact paths, then data-route shapes). The
# MCP endpoint and the REST data routes evaluate profile L downstream; static
# delivery stays public. Anything else is not served.
_FORWARDED_PATHS = frozenset({"/mcp", "/mcp/", "/", "/admin", "/admin/", "/live", "/live/",
                              "/favicon.ico"})
_NOT_APPLICABLE_PATHS = frozenset({"/api/login", "/api/logout"})
# #2914: complete-archive download and import. Its handler keeps the
# ``backup_download``/``backup_restore`` tool funnel and its own CSRF header;
# an import body is the archive itself, never JSON and never a multipart form.
_ARCHIVE_PATH = "/api/backups/archive"
_ARCHIVE_UPLOAD_TYPES = frozenset({"application/gzip", "application/octet-stream"})


def assert_container_profile_marker(profile: str, marker: Path = DOCKER_MARKER) -> None:
    """Refuse the container profile outside a Docker container.

    The container profile accepts any peer because the WAF is the only
    published service. A native process that claims it (for instance with the
    default all-address bind) would expose the local mode, so the profile is
    refused when the Docker runtime marker is absent.
    """
    if profile == CONTAINER_PROFILE and not marker.is_file():
        raise LocalModeStartupError(
            "HIVEMIND_LOCAL_INGRESS=container-loopback-publish is only supported "
            "inside the shipped Docker Compose local profile"
        )


async def assert_fresh_local_storage(storage) -> None:
    """The fresh-deployment condition of LOCAL-0 §7.2, read-only.

    LOCAL-2 checks it only when no mode record exists yet, before creating
    ``off``/epoch 1. Existing data needs the offline transition, never implicit
    conversion on startup. Nothing is written here.
    """
    from ..core.auth_runtime import read_store
    from ..core.models import INTERNAL_LONG_TOKEN_NAME

    prefixes = await storage.list_prefixes("")
    if any(prefix != "_system/" for prefix in prefixes):
        raise LocalModeStartupError(
            "HIVEMIND_AUTH=off refuses existing storage content; the explicit "
            "on->off transition is required"
        )
    store = await read_store(storage)
    if store is None:
        return
    tokens = store.get("tokens")
    if store.get("version") != 2 or not isinstance(tokens, list) or any(
        not isinstance(entry, dict) or entry.get("name") != INTERNAL_LONG_TOKEN_NAME
        for entry in tokens
    ):
        raise LocalModeStartupError(
            "HIVEMIND_AUTH=off refuses an existing credential registry; the "
            "explicit offline on->off transition is required"
        )


def _values(headers, name: bytes) -> list[bytes]:
    return [value for key, value in headers if key == name]


def _ascii_lower(value: bytes) -> str | None:
    try:
        text = value.decode("ascii")
    except UnicodeDecodeError:
        return None
    return text.lower()


def _is_loopback_ipv4(host) -> bool:
    if not isinstance(host, str):
        return False
    try:
        return ipaddress.IPv4Address(host).is_loopback
    except ValueError:
        return False


def _media_type(value: bytes) -> str | None:
    text = _ascii_lower(value)
    if text is None:
        return None
    return text.split(";", 1)[0].strip()


def _forwarded(path: str, method: str) -> bool:
    """Whether ``path`` is a §5 route served under ``off``."""
    if path in _FORWARDED_PATHS or path.startswith("/static/"):
        return True
    if path == "/api/tool":
        return method == "POST"
    if path == _ARCHIVE_PATH:
        return method in {"GET", "POST"}
    if method not in {"GET", "HEAD"}:
        return False
    if path == "/api/spaces":
        return True
    for prefix in ("/api/space/", "/api/live/"):
        if path.startswith(prefix):
            space = path[len(prefix):]
            return bool(space) and "/" not in space
    if path.startswith("/api/bank/"):
        # A space ID, optionally followed by a non-empty relative bank path
        # (nested files exist); the handler keeps its traversal validation.
        space, separator, filename = path[len("/api/bank/"):].partition("/")
        return bool(space) and (not separator or bool(filename))
    return False


def _has_body(headers) -> bool:
    if _values(headers, b"transfer-encoding"):
        return True
    return any(value.strip() != b"0" for value in _values(headers, b"content-length"))


class LocalIngressMiddleware:
    """ASGI boundary of the local mode (AUTH_LOCAL_NONE_V170 §3)."""

    def __init__(self, app, *, profile: str, port: int):
        if profile not in {LOOPBACK_BIND, CONTAINER_PROFILE}:
            raise ValueError("unsupported local ingress profile")
        self.app = app
        self.profile = profile
        self.hosts = frozenset({f"localhost:{port}", f"127.0.0.1:{port}"})
        self.origins = frozenset(f"http://{host}" for host in self.hosts)

    async def __call__(self, scope, receive, send):
        kind = scope.get("type")
        if kind == "lifespan":
            return await self.app(scope, receive, send)
        if kind != "http":
            # No websocket route exists; close before accepting the handshake.
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return None

        headers = list(scope.get("headers") or ())
        expire_cookie = any(any(name + b'=' in value.replace(b' ', b'') for name in (
            _COOKIE_NAME, b'livemem_mode_epoch', b'__Host-hivemind_session', b'__Host-hivemind_csrf', b'__Host-hivemind_return',
            b'__Host-hivemind_operator', b'__Host-hivemind_operator_csrf'))
            for value in _values(headers, b'cookie'))
        refusal = self._refusal(scope, headers)
        if refusal is not None:
            status, error = refusal
            self._audit(scope, status, error)
            return await _respond(send, status, error, expire_cookie)

        path = scope.get("path", "")
        if path in STATUS_PATHS:
            # Nothing downstream may see a session cookie under ``off``.
            forwarded = dict(scope)
            forwarded["headers"] = [(k, v) for k, v in headers if k != b"cookie"]
            if not expire_cookie:
                return await self.app(forwarded, receive, send)

            async def send_expiring(message):
                if message.get("type") == "http.response.start":
                    message = dict(message)
                    message["headers"] = list(message.get("headers") or ()) + _EXPIRED_COOKIES
                return await send(message)

            return await self.app(forwarded, receive, send_expiring)

        if path in _NOT_APPLICABLE_PATHS:
            status, error = 403, "not_applicable_in_local_mode"
        elif not _forwarded(path, scope.get("method", "")):
            status, error = 404, "not_found"
        else:
            from ..core.local_mode import LocalModeError, admit_caller
            from hivemind_identity.local_mode_values import LocalModeValueError

            try:
                caller = admit_caller(_values(headers, _AGENT_HEADER))
            except LocalModeValueError:
                status, error = 400, "invalid_local_agent_declaration"
            except LocalModeError:
                # The process did not admit ``off`` at startup: serve nothing.
                status, error = 503, "local_mode_unavailable"
            else:
                return await self._forward(scope, receive, send, headers, caller, expire_cookie)
        self._audit(scope, status, error)
        return await _respond(send, status, error, expire_cookie)

    async def _forward(self, scope, receive, send, headers, caller, expire_cookie):
        """Forward one admitted request with its caller and without any cookie."""
        from .context import LOCAL_CALLER_STATE_KEY, local_caller_scope

        forwarded = dict(scope)
        forwarded["headers"] = [(k, v) for k, v in headers if k != b"cookie"]
        state = dict(scope.get("state") or {})
        state[LOCAL_CALLER_STATE_KEY] = caller
        forwarded["state"] = state
        target = send
        if expire_cookie:
            async def target(message):
                if message.get("type") == "http.response.start":
                    message = dict(message)
                    message["headers"] = list(message.get("headers") or ()) + _EXPIRED_COOKIES
                return await send(message)
        with local_caller_scope(caller):
            return await self.app(forwarded, receive, target)

    def _refusal(self, scope, headers) -> tuple[int, str] | None:
        if self.profile == LOOPBACK_BIND:
            client = scope.get("client")
            server = scope.get("server")
            if (
                not client
                or not _is_loopback_ipv4(client[0])
                or not server
                or server[0] != "127.0.0.1"
            ):
                return 403, "local_peer_rejected"

        path = scope.get("path", "")
        raw_path = scope.get("raw_path")
        if not isinstance(path, str) or not path.startswith("/"):
            return 421, "local_host_rejected"
        if raw_path is not None and not bytes(raw_path).startswith(b"/"):
            return 421, "local_host_rejected"

        method = scope.get("method", "")
        status_route = (
            path in STATUS_PATHS
            and method in {"GET", "HEAD"}
            and (raw_path is None or bytes(raw_path) == path.encode("ascii"))
        )
        if not status_route:
            hosts = _values(headers, b"host")
            if len(hosts) != 1 or _ascii_lower(hosts[0]) not in self.hosts:
                return 421, "local_host_rejected"

        if method not in ALLOWED_METHODS:
            return 405, "local_method_rejected"

        if _values(headers, b"authorization"):
            return 400, "local_mode_rejects_credentials"
        query = bytes(scope.get("query_string") or b"").decode("latin-1")
        if any(name == "token" for name, _ in parse_qsl(query, keep_blank_values=True)):
            return 400, "local_mode_rejects_credentials"

        origins = _values(headers, b"origin")
        if len(origins) > 1 or (
            origins and _ascii_lower(origins[0]) not in self.origins
        ):
            return 403, "local_origin_rejected"
        fetch_sites = _values(headers, b"sec-fetch-site")
        if len(fetch_sites) > 1 or (
            fetch_sites
            and _ascii_lower(fetch_sites[0]) not in {"same-origin", "none"}
        ):
            return 403, "local_origin_rejected"

        if method == "POST" or (method == "DELETE" and _has_body(headers)):
            types = _values(headers, b"content-type")
            allowed = (_ARCHIVE_UPLOAD_TYPES if method == "POST" and path == _ARCHIVE_PATH
                       else {"application/json"})
            if len(types) != 1 or _media_type(types[0]) not in allowed:
                return 415, "local_content_type_rejected"
        return None

    @staticmethod
    def _audit(scope, status: int, error: str) -> None:
        path = scope.get("path", "")
        audit_logger.info(json.dumps({
            "event": "local_ingress_rejected",
            "request_id": current_request_id.get(),
            "method": str(scope.get("method", "?"))[:16],
            "path": path[:_MAX_AUDIT_PATH] if isinstance(path, str) else "",
            "status": status,
            "reason": error,
        }, ensure_ascii=False))


async def _respond(send, status: int, error: str, expire_cookie: bool) -> None:
    body = json.dumps({"error": error}, separators=(",", ":")).encode()
    response_headers = [
        (b"content-type", b"application/json"),
        (b"cache-control", b"no-store"),
        (b"content-length", str(len(body)).encode()),
    ]
    if expire_cookie:
        response_headers.extend(_EXPIRED_COOKIES)
    await send({"type": "http.response.start", "status": status,
                "headers": response_headers})
    await send({"type": "http.response.body", "body": body})
