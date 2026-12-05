# -*- coding: utf-8 -*-
"""LOCAL-1 (#755): configuration refusals and loopback ingress under auth off.

Every refusal is asserted with its exact status and error, and rejected
requests are proven to reach neither the downstream application nor the
request body (``receive``). Contract: DESIGN/hivemind/AUTH_LOCAL_NONE_V170.md
§§2-3; PLAN: DESIGN/hivemind/plans/PLAN-local-ingress.md.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from live_mem.auth import local_ingress
from live_mem.auth.local_ingress import (
    LocalIngressMiddleware,
    LocalModeStartupError,
    assert_container_profile_marker,
    assert_fresh_local_storage,
)
from live_mem.config import Settings

PORT = 8080
HOST = f"localhost:{PORT}".encode()


# ─── ASGI harness ────────────────────────────────────────────────────────────


class _Downstream:
    def __init__(self):
        self.scopes = []

    async def __call__(self, scope, receive, send):
        self.scopes.append(scope)
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b"{}"})


def _scope(method="GET", path="/mcp", headers=(), *, client=("127.0.0.1", 50000),
           server=("127.0.0.1", PORT), query=b"", raw_path=None, host=HOST):
    all_headers = ([(b"host", host)] if host is not None else []) + list(headers)
    return {
        "type": "http", "method": method, "path": path,
        "raw_path": path.encode("latin-1") if raw_path is None else raw_path,
        "query_string": query, "headers": all_headers,
        "client": client, "server": server, "scheme": "http",
    }


def _call(scope, *, profile=local_ingress.LOOPBACK_BIND, port=PORT):
    downstream = _Downstream()
    middleware = LocalIngressMiddleware(downstream, profile=profile, port=port)
    sent = []
    body_reads = []

    async def receive():
        body_reads.append(True)
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message):
        sent.append(message)

    asyncio.run(middleware(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], dict(start["headers"]), body, downstream, body_reads


def _refused(scope, status, error, **kwargs):
    got_status, headers, body, downstream, body_reads = _call(scope, **kwargs)
    assert (got_status, json.loads(body)) == (status, {"error": error})
    assert downstream.scopes == []
    assert body_reads == []
    assert headers[b"cache-control"] == b"no-store"
    return headers


JSON = (b"content-type", b"application/json")


# ─── Admission and unwired routes ────────────────────────────────────────────


def test_admitted_status_route_reaches_downstream_without_cookie():
    status, headers, _, downstream, _ = _call(_scope(
        path="/health",
        headers=[(b"cookie", b"livemem_auth=secret; other=1")]))
    assert status == 200
    assert len(downstream.scopes) == 1
    forwarded = dict(downstream.scopes[0]["headers"])
    assert b"cookie" not in forwarded
    assert headers[b"set-cookie"].startswith(b"livemem_auth=;")
    assert b"Max-Age=0" in headers[b"set-cookie"]


@pytest.mark.parametrize("path", ["/health", "/metrics"])
def test_status_routes_skip_host_rule_for_container_probes(path):
    status, _, _, downstream, _ = _call(_scope(path=path, host=b"localhost:8002"))
    assert status == 200 and len(downstream.scopes) == 1


@pytest.mark.parametrize("method,path,headers", [
    ("POST", "/mcp", [JSON]),
    ("GET", "/mcp", []),
    ("GET", "/", []),
    ("DELETE", "/mcp", []),
    ("POST", "/api/tool", [JSON]),
    ("GET", "/api/spaces", []),
    ("GET", "/api/space/alpha", []),
    ("GET", "/api/bank/alpha/file.md", []),
    ("GET", "/api/bank/alpha/1.MEMORY_BANK/facts.md", []),  # Nested bank file (R1-F2).
    ("GET", "/api/bank/alpha", []),
    ("GET", "/admin", []),
    ("GET", "/static/js/app.js", []),
])
def test_forwarded_routes_refused_without_an_off_admission(method, path, headers):
    # LOCAL-2: forwarded routes need the caller, which only an ``off``
    # process (startup-admitted record) can build.
    _refused(_scope(method, path, headers), 503, "local_mode_unavailable")


@pytest.mark.parametrize("method,path,headers", [
    ("GET", "/_internal/auth17/check", []),
    ("POST", "/api/auth17/native/rotations", [JSON]),
    ("POST", "/api/maintenance", [JSON]),
    ("GET", "/api/auth17/browser/session", []),
    ("POST", "/oauth/token", [JSON]),
    ("POST", "/oauth/register", [JSON]),
    ("GET", "/mesh/v1/peer", []),
    ("GET", "/api/admin/mesh/state", []),
    ("GET", "/publications", []),
    ("GET", "/admin/portal-probe", []),
    ("GET", "/api/tool", []),
    ("POST", "/api/spaces", [JSON]),
    ("GET", "/api/space/alpha/extra", []),
    ("GET", "/api/bank/alpha/", []),
    ("GET", "/api/bank//file.md", []),
    ("GET", "/api/live/", []),
    ("GET", "/unknown", []),
])
def test_unclassified_routes_are_not_served(method, path, headers):
    _refused(_scope(method, path, headers), 404, "not_found")


@pytest.mark.parametrize("path", ["/api/login", "/api/logout"])
def test_login_routes_not_applicable(path):
    _refused(_scope("POST", path, [JSON]), 403, "not_applicable_in_local_mode")


@pytest.mark.parametrize("path", [
    "/.well-known/oauth-protected-resource",
    "/.well-known/oauth-authorization-server",
    "/.well-known/openid-configuration",
])
def test_oauth_discovery_is_not_served(path):
    _refused(_scope(path=path), 404, "not_found")


def test_status_route_with_encoded_raw_path_is_not_exempt():
    _refused(_scope(path="/health", raw_path=b"/%68ealth", host=b"evil.example:8080"),
             421, "local_host_rejected")


def test_websocket_closed_before_accept():
    downstream = _Downstream()
    middleware = LocalIngressMiddleware(downstream, profile="loopback-bind", port=PORT)
    sent = []

    async def send(message):
        sent.append(message)

    asyncio.run(middleware({"type": "websocket", "path": "/mcp", "headers": []},
                           None, send))
    assert sent == [{"type": "websocket.close", "code": 1008}]
    assert downstream.scopes == []


def test_lifespan_passes_through():
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["type"])

    middleware = LocalIngressMiddleware(app, profile="loopback-bind", port=PORT)
    asyncio.run(middleware({"type": "lifespan"}, None, None))
    assert seen == ["lifespan"]


# ─── Peer (native loopback-bind) ─────────────────────────────────────────────


@pytest.mark.parametrize("client,server", [
    (("192.168.1.20", 4000), ("127.0.0.1", PORT)),
    (("10.0.0.2", 4000), ("127.0.0.1", PORT)),
    (("172.17.0.1", 4000), ("127.0.0.1", PORT)),
    (("::1", 4000), ("127.0.0.1", PORT)),
    (("::ffff:127.0.0.1", 4000), ("127.0.0.1", PORT)),
    (None, ("127.0.0.1", PORT)),
    (("127.0.0.1", 4000), ("0.0.0.0", PORT)),
    (("127.0.0.1", 4000), ("192.168.1.5", PORT)),
    (("127.0.0.1", 4000), None),
])
def test_native_profile_refuses_non_loopback_socket(client, server):
    _refused(_scope(path="/health", client=client, server=server),
             403, "local_peer_rejected")


@pytest.mark.parametrize("forged", [
    (b"x-forwarded-for", b"127.0.0.1"),
    (b"x-forwarded-for", b"127.0.0.1, 10.0.0.9"),
    (b"x-real-ip", b"127.0.0.1"),
    (b"forwarded", b"for=127.0.0.1;host=localhost:8080"),
    (b"x-forwarded-host", b"localhost:8080"),
])
def test_forwarded_headers_never_prove_locality(forged):
    # Fake private proxy peer claiming a loopback client.
    _refused(_scope(path="/health", headers=[forged], client=("172.18.0.3", 4000)),
             403, "local_peer_rejected")
    # Container profile: the forged header cannot repair a hostile Host.
    _refused(_scope(headers=[forged], host=b"evil.example:8080"),
             421, "local_host_rejected", profile=local_ingress.CONTAINER_PROFILE)


def test_container_profile_accepts_bridge_peer_but_still_checks_host():
    _refused(_scope(client=("172.18.0.5", 4000), server=("172.18.0.4", 8002)),
             503, "local_mode_unavailable", profile=local_ingress.CONTAINER_PROFILE)


# ─── Host / DNS rebinding ────────────────────────────────────────────────────


@pytest.mark.parametrize("host", [
    b"evil.example:8080", b"localhost", b"localhost:8081", b"127.0.0.1",
    b"localhost.:8080", b"127.1:8080", b"2130706433:8080", b"0x7f.0.0.1:8080",
    b"[::1]:8080", b"[::ffff:127.0.0.1]:8080", b"192.168.1.5:8080",
    b"localhost:8080.evil.example", b"local\xc3\xa9host:8080", b"",
])
def test_hostile_host_refused(host):
    _refused(_scope(host=host), 421, "local_host_rejected")


def test_host_is_case_insensitive_ascii():
    _refused(_scope(host=b"LocalHost:8080"), 503, "local_mode_unavailable")
    _refused(_scope(host=b"127.0.0.1:8080"), 503, "local_mode_unavailable")


def test_missing_or_duplicate_host_refused():
    _refused(_scope(host=None), 421, "local_host_rejected")
    _refused(_scope(headers=[(b"host", HOST)]), 421, "local_host_rejected")


def test_absolute_form_target_refused():
    _refused(_scope(path="http://evil.example/mcp", raw_path=b"http://evil.example/mcp"),
             421, "local_host_rejected")
    _refused(_scope(path="/mcp", raw_path=b"http://evil.example/mcp"),
             421, "local_host_rejected")


# ─── Methods, credentials, Origin, content types ─────────────────────────────


@pytest.mark.parametrize("method", ["PUT", "PATCH", "OPTIONS", "TRACE", "CONNECT"])
def test_non_conforming_method_refused(method):
    _refused(_scope(method, headers=[JSON]), 405, "local_method_rejected")


@pytest.mark.parametrize("headers,query", [
    ([(b"authorization", b"Bearer abc")], b""),
    ([(b"authorization", b"Basic YWJj")], b""),
    ([(b"authorization", b"")], b""),
    ([], b"token=abc"),
    ([], b"a=1&token="),
    ([], b"%74oken=abc"),
])
def test_credentials_refused_without_validation(headers, query):
    _refused(_scope("GET", "/health", headers, query=query),
             400, "local_mode_rejects_credentials")


@pytest.mark.parametrize("origin", [
    b"null", b"http://evil.example", b"http://localhost:8081", b"https://localhost:8080",
    b"http://localhost", b"http://[::1]:8080", b"http://localhost:8080/",
])
def test_hostile_origin_refused(origin):
    _refused(_scope("POST", headers=[JSON, (b"origin", origin)]),
             403, "local_origin_rejected")


def test_same_origin_and_duplicate_origin():
    _refused(_scope("POST", headers=[JSON, (b"origin", b"http://localhost:8080")]),
             503, "local_mode_unavailable")
    _refused(_scope("POST", headers=[JSON, (b"origin", b"http://127.0.0.1:8080")]),
             503, "local_mode_unavailable")
    _refused(_scope("POST", headers=[
        JSON, (b"origin", b"http://localhost:8080"), (b"origin", b"http://localhost:8080")]),
        403, "local_origin_rejected")


@pytest.mark.parametrize("site", [b"cross-site", b"same-site", b"bogus"])
def test_cross_site_fetch_refused_without_origin(site):
    _refused(_scope("GET", headers=[(b"sec-fetch-site", site)]),
             403, "local_origin_rejected")


@pytest.mark.parametrize("site", [b"same-origin", b"none"])
def test_same_origin_fetch_admitted(site):
    _refused(_scope("GET", headers=[(b"sec-fetch-site", site)]),
             503, "local_mode_unavailable")


@pytest.mark.parametrize("headers", [
    [],
    [(b"content-type", b"text/plain")],
    [(b"content-type", b"application/x-www-form-urlencoded")],
    [(b"content-type", b"multipart/form-data; boundary=x")],
    [(b"content-type", b"application/json-seq")],
    [JSON, JSON],
])
def test_post_requires_single_json_content_type(headers):
    _refused(_scope("POST", headers=headers), 415, "local_content_type_rejected")


def test_json_with_parameters_is_admitted_and_delete_body_checked():
    _refused(_scope("POST", headers=[(b"content-type", b"Application/JSON; charset=utf-8")]),
             503, "local_mode_unavailable")
    _refused(_scope("DELETE", headers=[(b"content-length", b"5")]),
             415, "local_content_type_rejected")
    _refused(_scope("DELETE", headers=[(b"transfer-encoding", b"chunked")]),
             415, "local_content_type_rejected")
    _refused(_scope("DELETE", headers=[(b"content-length", b"0")]),
             503, "local_mode_unavailable")


def test_rejection_expires_session_cookie_and_audits(caplog):
    caplog.set_level("INFO", logger="live_mem.audit")
    headers = _refused(_scope(host=b"evil.example:8080",
                              headers=[(b"cookie", b"livemem_auth=secret")]),
                       421, "local_host_rejected")
    assert headers[b"set-cookie"].startswith(b"livemem_auth=;")
    events = [json.loads(r.getMessage()) for r in caplog.records
              if "local_ingress_rejected" in r.getMessage()]
    assert events and events[-1]["reason"] == "local_host_rejected"
    assert "secret" not in caplog.text and "evil.example" not in caplog.text


def test_unknown_profile_rejected():
    with pytest.raises(ValueError):
        LocalIngressMiddleware(_Downstream(), profile="lan", port=PORT)


# ─── Configuration refusals (LOCAL-0 §2) ─────────────────────────────────────


_LOCAL_ENV = ("HIVEMIND_AUTH", "HIVEMIND_LOCAL_INGRESS", "HIVEMIND_LOCAL_PORT",
              "HIVEMIND_MESH_ENABLED", "MCP_SERVER_HOST", "MCP_SERVER_PORT",
              "AUTH_RUNTIME_OIDC_INSTALL_FILE", "AUTH_RUNTIME_OAUTH_POLICY_FILE",
              "AUTH_OIDC_CONNECTIONS_FILE")


@pytest.fixture
def clean_env(monkeypatch):
    for name in _LOCAL_ENV:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def _settings(**overrides):
    return Settings(_env_file=None, **overrides)


def _off(**overrides):
    values = dict(hivemind_auth="off", hivemind_local_ingress="loopback-bind",
                  hivemind_local_port="8002", mcp_server_host="127.0.0.1",
                  mcp_server_port=8002, hivemind_mesh_enabled="false")
    values.update(overrides)
    return _settings(**values)


def test_default_is_on_and_valid_off_profiles_accepted(clean_env):
    assert _settings().hivemind_auth == "on"
    assert _off().hivemind_auth == "off"
    container = _off(hivemind_local_ingress="container-loopback-publish",
                     mcp_server_host="0.0.0.0", hivemind_local_port="8080")
    assert container.hivemind_local_port == "8080"


@pytest.mark.parametrize("value", ["", "OFF", "On", "false", "0", "disabled", " off", "off "])
def test_invalid_auth_mode_refuses_startup(clean_env, value):
    clean_env.setenv("HIVEMIND_AUTH", value)
    with pytest.raises(ValueError, match="HIVEMIND_AUTH must be exactly"):
        Settings(_env_file=None)


@pytest.mark.parametrize("overrides,message", [
    ({"hivemind_local_ingress": ""}, "HIVEMIND_LOCAL_INGRESS to be exactly"),
    ({"hivemind_local_ingress": "lan"}, "HIVEMIND_LOCAL_INGRESS to be exactly"),
    ({"hivemind_local_port": ""}, "HIVEMIND_LOCAL_PORT to be the"),
    ({"hivemind_local_port": "08002"}, "HIVEMIND_LOCAL_PORT to be the"),
    ({"hivemind_local_port": "70000"}, "HIVEMIND_LOCAL_PORT to be the"),
    ({"hivemind_local_port": " 8002"}, "HIVEMIND_LOCAL_PORT to be the"),
    ({"hivemind_local_port": "80", "mcp_server_port": 80}, "HIVEMIND_LOCAL_PORT=80"),
    ({"mcp_server_host": "0.0.0.0"}, "MCP_SERVER_HOST to be exactly 127.0.0.1"),
    ({"mcp_server_host": "localhost"}, "MCP_SERVER_HOST to be exactly 127.0.0.1"),
    ({"mcp_server_host": "::1"}, "MCP_SERVER_HOST to be exactly 127.0.0.1"),
    ({"mcp_server_host": "::"}, "MCP_SERVER_HOST to be exactly 127.0.0.1"),
    ({"mcp_server_host": "192.168.1.10"}, "MCP_SERVER_HOST to be exactly 127.0.0.1"),
    ({"mcp_server_host": "127.0.0.2"}, "MCP_SERVER_HOST to be exactly 127.0.0.1"),
    ({"hivemind_local_port": "8003"}, "HIVEMIND_LOCAL_PORT to equal MCP_SERVER_PORT"),
    ({"hivemind_mesh_enabled": "true"}, "Project Mesh to be disabled"),
    ({"auth_runtime_oidc_install_file": "/private/oidc.json"}, "requires no identity provider"),
    ({"auth_oidc_standard_sso_connections": ["00000000-0000-4000-8000-000000009200"]}, "requires no identity provider"),
    ({"auth_oidc_connections_file": "/private/oidc-connections.toml"}, "requires no identity provider"),
    ({"auth_runtime_oauth_policy_file": "/private/oauth.json"}, "exposes no OAuth authorization server"),
    ({"auth_browser_trusted_proxies": ["127.0.0.1/32"]}, "accepts no forwarded proxy trust"),
])
def test_incompatible_off_configuration_refuses_startup(clean_env, overrides, message):
    with pytest.raises(ValueError, match=message):
        _off(**overrides)


def test_mesh_default_refuses_off(clean_env):
    with pytest.raises(ValueError, match="Project Mesh to be disabled"):
        _settings(hivemind_auth="off", hivemind_local_ingress="loopback-bind",
                  hivemind_local_port="8002", mcp_server_host="127.0.0.1")


@pytest.mark.parametrize("overrides", [
    {"hivemind_local_ingress": "loopback-bind"},
    {"hivemind_local_port": "8080"},
])
def test_local_settings_refused_under_on(clean_env, overrides):
    with pytest.raises(ValueError, match="apply only with HIVEMIND_AUTH=off"):
        _settings(**overrides)


def test_no_unclassified_provider_or_proxy_trust_setting():
    """LOCAL-0 §2: a future IdP or forwarded-trust setting must refuse ``off``.

    Prepared OIDC installation and the AUTH-5a OAuth policy are classified and
    refuse ``off``. New settings
    must be classified here and refused in ``Settings._local_mode_errors``.
    """
    markers = ("oidc", "scim", "oauth", "jit", "trusted_prox", "forwarded", "proxy_header")
    found = sorted(name for name in Settings.model_fields
                   if any(marker in name for marker in markers))
    assert found == ["auth_browser_trusted_proxies", "auth_oidc_connections_file", "auth_oidc_standard_sso_connections",
                     "auth_runtime_oauth_policy_file", "auth_runtime_oidc_install_file"]


# ─── Startup admission ───────────────────────────────────────────────────────


def test_container_profile_requires_docker_marker(tmp_path):
    marker = tmp_path / ".dockerenv"
    with pytest.raises(LocalModeStartupError, match="Docker Compose local profile"):
        assert_container_profile_marker("container-loopback-publish", marker)
    marker.write_text("")
    assert_container_profile_marker("container-loopback-publish", marker)
    assert_container_profile_marker("loopback-bind", tmp_path / "absent")


class _Storage:
    def __init__(self, prefixes, registry=None):
        self.prefixes = prefixes
        self.registry = registry
        self.writes = 0

    async def list_prefixes(self, prefix):
        assert prefix == ""
        return list(self.prefixes)

    async def get(self, key):
        assert key == "_system/tokens.json"
        return None if self.registry is None else json.dumps(self.registry)

    async def put_json(self, *args, **kwargs):  # pragma: no cover - must not run
        self.writes += 1


def _registry(*names):
    from live_mem.core.models import TokensStore

    store = TokensStore.model_validate({"version": 2, "tokens": [
        {"hash": f"sha256:{index:064x}", "name": name, "permissions": ["read"],
         "space_ids": [], "created_at": "2026-10-13T00:00:00Z"}
        for index, name in enumerate(names, start=1)]})
    return store.model_dump()


def _admit(storage):
    asyncio.run(assert_fresh_local_storage(storage))


def test_fresh_storage_admitted(clean_env):
    for storage in (_Storage([]), _Storage(["_system/"]),
                    _Storage(["_system/"], _registry("internal-long"))):
        _admit(storage)
        assert storage.writes == 0


@pytest.mark.parametrize("prefixes", [["alpha/"], ["_system/", "alpha/"], ["_backups/"],
                                      ["_mid_archive_bindings/"]])
def test_existing_storage_content_refuses_off(clean_env, prefixes):
    with pytest.raises(LocalModeStartupError, match="existing storage content"):
        _admit(_Storage(prefixes))


def test_existing_credential_refuses_off(clean_env):
    with pytest.raises(LocalModeStartupError, match="existing credential registry"):
        _admit(_Storage(["_system/"], _registry("internal-long", "operator")))


def test_v3_installation_refuses_off(clean_env, monkeypatch):
    async def v3(storage, **kwargs):
        # Only the version distinguishes it from an admissible v2 registry.
        return {"version": 3, "tokens": [{"name": "internal-long"}]}

    monkeypatch.setattr("live_mem.core.auth_runtime.read_store", v3)
    with pytest.raises(LocalModeStartupError, match="existing credential registry"):
        _admit(_Storage(["_system/"]))


# ─── Application assembly ────────────────────────────────────────────────────


def _middleware_chain(app):
    seen = []
    node = app
    for _ in range(64):
        seen.append(type(node).__name__)
        node = getattr(node, "app", None)
        if node is None:
            break
    return seen


def _configure(monkeypatch, server, **values):
    monkeypatch.setattr(server, "_reject_weak_bootstrap_key", lambda _key: None)
    for name, value in values.items():
        monkeypatch.setattr(server.settings, name, value)


def _off_container_app(monkeypatch, tmp_path, storage):
    """Real create_app()/LifespanGuard under off with inert process hooks."""
    from live_mem import server
    from live_mem.core import storage as storage_module

    from live_mem.core.operational import initialize
    operational = tmp_path / 'operational'
    operational.mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setattr(server.settings, 'operational_directory', str(operational))
    initialize(server.settings)
    marker = tmp_path / ".dockerenv"
    marker.write_text("")
    monkeypatch.setattr(local_ingress.assert_container_profile_marker, "__defaults__",
                        (marker,))
    inner_started = []

    async def inner(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                message = await receive()
                phase = message["type"].rsplit(".", 1)[-1]
                if phase == "startup":
                    inner_started.append(True)
                await send({"type": f"lifespan.{phase}.complete"})
                if phase == "shutdown":
                    return
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"inner"})

    async def noop():
        return None

    async def start_owned_noop(*, serving_owner):
        assert serving_owner is None

    monkeypatch.setattr(server.mcp, "streamable_http_app", lambda **_kw: inner)
    for hook in ("_validate_inference_startup", "_start_auth_runtime",
                 "_start_mid_archive_projection", "_stop_mid_archive_projection",
                 "_close_auth_runtime", "_close_core_process_resources",
                 "_close_inference_runtime"):
        monkeypatch.setattr(server, hook, noop if hook != "_validate_inference_startup"
                            else (lambda: None))
    monkeypatch.setattr(server, "_start_auth_runtime", start_owned_noop)
    monkeypatch.setattr(storage_module, "get_storage", lambda: storage)
    _configure(monkeypatch, server, hivemind_mesh_enabled="false", hivemind_auth="off",
               hivemind_local_ingress="container-loopback-publish",
               hivemind_local_port="8080")
    return server.create_app(), inner_started


def test_on_assembly_has_no_local_ingress(monkeypatch):
    from live_mem import server

    _configure(monkeypatch, server, hivemind_mesh_enabled="false", hivemind_auth="on")
    chain = _middleware_chain(server.create_app())
    assert "LocalIngressMiddleware" not in chain


def test_off_assembly_places_ingress_before_auth(monkeypatch, tmp_path):
    from live_mem import server

    _configure(monkeypatch, server, hivemind_mesh_enabled="false", hivemind_auth="off",
               hivemind_local_ingress="loopback-bind", hivemind_local_port="8002",
               mcp_server_host="127.0.0.1", mcp_server_port=8002)
    chain = _middleware_chain(server.create_app())
    assert chain.index("RequestIdMiddleware") < chain.index("LocalIngressMiddleware")
    assert chain.index("LocalIngressMiddleware") + 1 == chain.index("AuthMiddleware")


def test_off_container_assembly_requires_marker(monkeypatch, tmp_path):
    from live_mem import server

    monkeypatch.setattr(local_ingress.assert_container_profile_marker, "__defaults__",
                        (tmp_path / "absent",))
    _configure(monkeypatch, server, hivemind_mesh_enabled="false", hivemind_auth="off",
               hivemind_local_ingress="container-loopback-publish",
               hivemind_local_port="8080")
    with pytest.raises(LocalModeStartupError):
        server.create_app()


@pytest.mark.parametrize("mode,expected", [("off", {"proxy_headers": False}), ("on", {"proxy_headers": False})])
def test_main_preserves_socket_peer_for_explicit_ingress_trust(monkeypatch, mode, expected):
    """uvicorn would otherwise rewrite the ASGI peer from X-Forwarded-For."""
    import uvicorn
    from live_mem import server

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kwargs: calls.append(kwargs))
    monkeypatch.setattr(server, "create_app", lambda: object())
    _configure(monkeypatch, server, hivemind_auth=mode)
    server.main()
    assert {k: v for k, v in calls[0].items() if k == "proxy_headers"} == expected


def test_off_harness_reuses_verified_operational_volume_on_restart(monkeypatch, tmp_path):
    # R1-1 sibling: the standalone local browser fixture reuses its directory
    # across server processes; preparing the new owner must preserve its store.
    from tests.test_local_declared import ExactMemoryStorage
    from live_mem.core.operational import MARKER, DATABASE
    _off_container_app(monkeypatch, tmp_path, ExactMemoryStorage())
    directory = tmp_path / 'operational'
    identity = (directory / MARKER).read_bytes()
    inode = (directory / DATABASE).stat().st_ino
    _off_container_app(monkeypatch, tmp_path, ExactMemoryStorage())
    assert (directory / MARKER).read_bytes() == identity
    assert (directory / DATABASE).stat().st_ino == inode
