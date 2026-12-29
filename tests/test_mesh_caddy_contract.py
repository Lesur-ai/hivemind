"""Frozen edge contract: the default-on Mesh namespace and the scoped WAF exclusions."""

from __future__ import annotations

import base64
import contextlib
import http.client
import http.server
import json
import os
import re
import socket
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import quote

import pytest


ROOT = Path(__file__).resolve().parents[1]
CADDYFILE = ROOT / "waf" / "Caddyfile"


def _source() -> str:
    return CADDYFILE.read_text(encoding="utf-8")


def test_mesh_guard_is_default_on_and_separately_rate_limited() -> None:
    source = _source()
    assert source.count('expression `{env.HIVEMIND_MESH_ENABLED} == "true"`') == 2
    assert source.count("path /mesh/v1*") == 2
    mesh_zone = source.split("\t\tzone mesh {", 1)[1].split(
        "\t\tzone mcp {", 1
    )[0]
    assert "events 120" in mesh_zone
    assert "window 1m" in mesh_zone
    assert "key {remote_host}" in mesh_zone


def _directives(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.strip().startswith("#")]


def test_rate_limit_zones_load_only_through_the_profile_selector() -> None:
    """#2883: the zones keep their values and load only via the enforcing selector.

    #2645 adds the oauth_registration zone (30 per minute on /oauth/register) to the same snippet.
    """
    source = _source()
    assert source.count("rate_limit {") == 1
    snippet = source.split("(hivemind_rate_limits) {\n", 1)[1].split("\n}\n", 1)[0]
    assert "rate_limit {" in snippet
    zones = dict(re.findall(r"\t\tzone (\w+) \{(.*?)\n\t\t\}", snippet, re.S))
    assert set(zones) == {"mesh", "mcp", "api", "oauth_registration", "global"}
    for name, events in {"mesh": 120, "mcp": 600, "api": 120, "oauth_registration": 30, "global": 1500}.items():
        assert f"events {events}\n" in zones[name]
        assert "window 1m" in zones[name] and "key {remote_host}" in zones[name]
    assert "match" not in zones["global"]
    assert "path /oauth/register\n" in zones["oauth_registration"]
    site = source.split("{$SITE_ADDRESS::8080} {", 1)[1]
    assert source.count("import rate-limits.caddy") == 1 and "\timport rate-limits.caddy\n" in site
    assert site.index("import rate-limits.caddy") < site.index("handle /mcp* {")
    # The enforcing selector imports the snippet and nothing else; the local one loads nothing.
    assert _directives(ROOT / "waf" / "rate-limits.caddy") == ["import hivemind_rate_limits"]
    assert _directives(ROOT / "waf" / "rate-limits.local.caddy") == []


def test_mesh_raw_body_limit_precedes_coraza_and_proxy() -> None:
    source = _source()
    assert "order coraza_waf after rate_limit" in source
    assert "order request_body before coraza_waf" in source
    mesh_handle = source.split("\thandle @mesh_enabled {", 1)[1].split("\n\t}", 1)[0]
    assert mesh_handle.count("max_size 256KiB") == 1
    assert mesh_handle.index("request_body {") < mesh_handle.index(
        "import hivemind_coraza"
    )
    assert mesh_handle.index("import hivemind_coraza") < mesh_handle.index(
        "reverse_proxy"
    )


def test_coraza_does_not_consume_the_guarded_mesh_stream() -> None:
    source = _source()
    # Coraza retains URI/header inspection. The downstream application/proxy
    # consumes the request_body-wrapped stream, preserving the typed 413 at +1.
    assert source.count('SecRule REQUEST_URI_RAW "@beginsWith /mesh/v1"') == 1
    assert source.count("id:900490") == 1
    # Mesh, /api/tool and the exact backup-archive stream exception (#1586).
    assert source.count("ctl:requestBodyAccess=Off") == 3
    mesh_import = (
        'import hivemind_coraza `SecRule REQUEST_URI_RAW "@beginsWith /mesh/v1" '
        '"id:900490,phase:1,pass,nolog,ctl:requestBodyAccess=Off"`'
    )
    assert mesh_import in source


def test_auth17_waf_exclusions_are_exact_scoped_and_have_unique_rule_ids() -> None:
    """#1570: install `secrets` and the Google callback `scope`, nothing broader."""
    source = _source()
    # 900510 stays the OAuth loopback exclusion; no rule id is declared twice.
    ids = re.findall(r"\bid:(\d+)", source)
    assert len(ids) == len(set(ids)), sorted(i for i in set(ids) if ids.count(i) > 1)
    flat = re.sub(r"\s+", " ", re.sub(r"\\\n\s*", " ", source))
    assert (
        'SecRule REQUEST_FILENAME "@rx ^/oauth/(?:authorize|token)$" "id:900510,phase:1,pass,nolog,'
        'ctl:ruleRemoveTargetById=931100;ARGS:redirect_uri,ctl:ruleRemoveTargetById=934110;ARGS:redirect_uri"'
    ) in flat
    # Method, exact path and exact argument: one chained rule per exclusion.
    assert (
        'SecRule REQUEST_METHOD "@streq POST" "id:900520,phase:1,pass,nolog,chain" '
        'SecRule REQUEST_FILENAME "@streq /api/auth17/oidc/install" '
        '"ctl:ruleRemoveTargetById=930120;ARGS_NAMES:/^json\\.secrets(?:\\.[0-9]+)?$/"'
    ) in flat
    assert (
        'SecRule REQUEST_METHOD "@streq GET" "id:900530,phase:1,pass,nolog,chain" '
        'SecRule REQUEST_FILENAME "@streq /auth/oidc/google/callback" '
        '"ctl:ruleRemoveTargetById=930120;ARGS:scope"'
    ) in flat
    # #1827: the Portal's own credential issuance route name, nothing broader.
    assert (
        'SecRule REQUEST_METHOD "@streq POST" "id:900541,phase:1,pass,nolog,chain" '
        'SecRule REQUEST_FILENAME "@streq /api/auth17/browser/access/actions" '
        '"ctl:ruleRemoveTargetById=930120;ARGS:json.route"'
    ) in flat
    # #1586: only the binary archive endpoint may remove CRS's MIME-type rule.
    archive_rule = (
        'SecRule REQUEST_URI_RAW "@rx ^/api/backups/archive(?:\\?|$)" '
        '"id:900540,phase:1,pass,nolog,ctl:requestBodyAccess=Off,'
        'ctl:responseBodyAccess=Off,ctl:ruleRemoveById=920420"'
    )
    assert flat.count(archive_rule) == 1
    # Keep three targeted LFI removals and the conservative removal check.
    assert source.count("ruleRemoveTargetById=930120") == 3
    assert not re.search(
        r"ruleRemoveById|SecRuleRemoveById|ruleRemoveByTag", flat.replace(archive_rule, "")
    ), 'unapproved Coraza rule exclusion or update'
    # Permit only the exact, separately asserted exclusions above. Coraza
    # directive names and ctl action keys can vary in case. Unknown forms are
    # conservatively refused even when Coraza itself would not load them.
    allowed_actions = (
        'ctl:ruleRemoveById=920420',
        'ctl:ruleRemoveTargetById=931100;ARGS:redirect_uri',
        'ctl:ruleRemoveTargetById=934110;ARGS:redirect_uri',
        r'ctl:ruleRemoveTargetById=930120;ARGS_NAMES:/^json\.secrets(?:\.[0-9]+)?$/',
        'ctl:ruleRemoveTargetById=930120;ARGS:scope',
        'ctl:ruleRemoveTargetById=930120;ARGS:json.route',
    )
    remainder = re.sub(r'\\[ \t]*\r?\n[ \t]*', '', source)
    for action in allowed_actions:
        assert remainder.count(action) == 1, action
        remainder = remainder.replace(action, '', 1)
    assert not re.search(
        r"\b(?:secrule(?:remove|update)|ctl\s*:\s*'?rule(?:remove|update))[a-z0-9_]*",
        remainder, re.IGNORECASE,
    ), 'unapproved Coraza rule exclusion or update'
    assert source.count("ctl:requestBodyAccess=Off") == 3
    # Qualify complete rule blocks too: an allowed action alone says nothing
    # about its scope, and allow/skip/setvar can evade a removal-only scan.
    from live_mem.core.upstream_configuration import _qualify_coraza
    policy = source.split('\t\tdirectives `', 1)[1].split('\n\t\t`', 1)[0]
    try:
        _qualify_coraza(policy.replace('{args[0]}', '# handle-specific Mesh rule'))
    except ValueError as exc:
        raise AssertionError('unapproved Coraza rule exclusion or update: policy') from exc


@pytest.mark.parametrize("directive", [
    'SecRuleRemoveByTag attack-sqli',
    'secruleremovebytag attack-sqli',
    'SecRuleRemoveByMsg attack-sqli',
    'SecRuleUpdateTargetByTag attack-sqli "!ARGS"',
    'ctl:ruleRemoveTargetByTag=attack-sqli;ARGS',
    'CTL:RULEREMOVEBYID=942100',
    'SecAction "id:999993,phase:1,pass,CTL:ruleRemoveById=942100"',
    'SecRu\\\nleRemoveByTag attack-sqli',
    "SecAction \"id:999991,phase:1,pass,ctl:'ruleRemoveTargetByTag=attack-sqli;ARGS'\"",
    'SecAction "id:999992,phase:1,pass,ctl:rule\\\nRemoveById=942100"',
    'SecAction "id:999994,phase:1,allow"',
    'SecAction "id:999994,phase:1,pass,skipAfter:END-REQUEST-949-BLOCKING-EVALUATION"',
    'SecAction "id:999994,phase:1,pass,setvar:tx.inbound_anomaly_score_threshold=10000"',
    'SecAction "id:999994,phase:1,pass,ctl:requestBodyLimit=1"',
    '# note \\\nSecRuleEngine Off',
    '# note \\\nSecAction "id:999995,phase:1,allow"',
    pytest.param('#' + 'x' * 65534, id='scanner-byte-limit'),
])
def test_rule_exclusion_guard_rejects_unapproved_variants(monkeypatch, directive: str) -> None:
    source = _source()
    monkeypatch.setattr(__import__(__name__, fromlist=['_source']), '_source',
                        lambda: source.replace('\n\t\t`', '\n' + directive + '\n\t\t`', 1))
    with pytest.raises(AssertionError, match='unapproved Coraza rule exclusion or update'):
        test_auth17_waf_exclusions_are_exact_scoped_and_have_unique_rule_ids()


def test_disabled_fallback_retains_historical_coraza_body_inspection() -> None:
    source = _source()
    assert "{args[0]}" in source
    assert (
        "import hivemind_coraza `# Mesh feature explicitly disabled: request body "
        "inspection remains enabled.`"
    ) in source


def test_compose_propagates_only_the_strict_mesh_feature_flag_to_waf() -> None:
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert (
        "HIVEMIND_MESH_ENABLED=${HIVEMIND_MESH_ENABLED:-true}" in compose
    )


@pytest.mark.optional
@pytest.mark.skipif(
    not os.environ.get("HIVEMIND_TEST_CADDY_BIN"),
    reason="set HIVEMIND_TEST_CADDY_BIN to a Caddy+Coraza+ratelimit binary",
)
@pytest.mark.parametrize("enabled", ["false", "true"])
def test_real_caddy_adapts_both_feature_states(enabled: str) -> None:
    binary = os.environ["HIVEMIND_TEST_CADDY_BIN"]
    completed = subprocess.run(
        [
            binary,
            "adapt",
            "--config",
            os.fspath(CADDYFILE),
            "--adapter",
            "caddyfile",
            "--validate",
        ],
        cwd=ROOT,
        env={
            **os.environ,
            "SITE_ADDRESS": ":18080",
            "HIVEMIND_MESH_ENABLED": enabled,
        },
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr


class _Upstream(http.server.BaseHTTPRequestHandler):
    """Recording stand-in for Hivemind: a request that reaches it passed the WAF."""

    seen: list = []

    def _record(self) -> None:
        self.rfile.read(int(self.headers.get("content-length") or 0))
        type(self).seen.append((self.command, self.path))
        self.send_response(200)
        self.send_header("content-length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    do_GET = do_POST = _record

    def log_message(self, *args) -> None:
        pass


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@contextlib.contextmanager
def _real_waf(selector: str = "rate-limits.caddy"):
    """The shipped Caddyfile on a real Caddy+Coraza, upstream replaced by a recording stub.

    ``HIVEMIND_TEST_CADDY_BIN`` runs a host binary; ``HIVEMIND_TEST_WAF_IMAGE`` runs the
    same plugin set from a container image (for a host whose binary is not native).
    ``selector`` is the shipped ``waf/`` file placed at ``rate-limits.caddy`` (#2883).
    The yielded ``call`` also exposes ``call.port`` for raw header checks.
    """
    binary, image = os.environ.get("HIVEMIND_TEST_CADDY_BIN"), os.environ.get("HIVEMIND_TEST_WAF_IMAGE")
    _Upstream.seen = []
    upstream = http.server.ThreadingHTTPServer(("0.0.0.0", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    port, front = upstream.server_address[1], _free_port()
    target = f"host.docker.internal:{port}" if image else f"127.0.0.1:{port}"
    process = name = None
    with tempfile.TemporaryDirectory() as directory:
        config = Path(directory) / "Caddyfile"
        config.write_text(_source().replace("hivemind:8002", target), encoding="utf-8")
        limits = Path(directory) / "rate-limits.caddy"
        limits.write_text((ROOT / "waf" / selector).read_text(encoding="utf-8"), encoding="utf-8")
        try:
            if binary:
                env = {**os.environ, "SITE_ADDRESS": f"127.0.0.1:{front}", "HIVEMIND_MESH_ENABLED": "true"}
                process = subprocess.Popen([binary, "run", "--config", os.fspath(config), "--adapter", "caddyfile"],
                                           env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                name = f"hivemind-waf-contract-{uuid.uuid4().hex[:8]}"
                subprocess.run(["docker", "run", "-d", "--rm", "--name", name, "--add-host", "host.docker.internal:host-gateway",
                                "-p", f"127.0.0.1:{front}:8080", "-e", "SITE_ADDRESS=:8080", "-e", "HIVEMIND_MESH_ENABLED=true",
                                "-v", f"{config}:/etc/caddy/Caddyfile:ro",
                                "-v", f"{limits}:/etc/caddy/rate-limits.caddy:ro", image, "caddy", "run", "--config",
                                "/etc/caddy/Caddyfile", "--adapter", "caddyfile"], check=True, capture_output=True)
            for _ in range(120):
                # A published port accepts before Caddy runs: wait for an HTTP answer.
                with contextlib.suppress(OSError, http.client.HTTPException):
                    probe = http.client.HTTPConnection("127.0.0.1", front, timeout=2)
                    probe.request("GET", "/", headers={"Host": "hivemind.example"})
                    probe.getresponse().read()
                    probe.close()
                    break
                time.sleep(0.25)

            def call(method: str, path: str, body: object = None) -> tuple[int, bool]:
                before = len(_Upstream.seen)
                connection = http.client.HTTPConnection("127.0.0.1", front, timeout=15)
                # A string is an already encoded form, bytes are raw JSON; anything else is sent as JSON.
                form = isinstance(body, str)
                connection.request(method, path, body if form or body is None or isinstance(body, bytes) else json.dumps(body),
                                   {"Host": "hivemind.example", "Content-Type":
                                    "application/x-www-form-urlencoded" if form else "application/json"})
                status = connection.getresponse().status
                connection.close()
                return status, len(_Upstream.seen) > before

            call.port = front
            yield call
        finally:
            if process:
                process.terminate()
                process.wait(timeout=10)
            if name:
                subprocess.run(["docker", "rm", "-f", name], capture_output=True)
            upstream.shutdown()


@pytest.mark.optional
@pytest.mark.skipif(
    not (os.environ.get("HIVEMIND_TEST_CADDY_BIN") or os.environ.get("HIVEMIND_TEST_WAF_IMAGE")),
    reason="set HIVEMIND_TEST_CADDY_BIN (Caddy+Coraza+ratelimit binary) or HIVEMIND_TEST_WAF_IMAGE",
)
def test_real_coraza_admits_the_scoped_auth17_requests_and_still_blocks_everything_else() -> None:
    """#1570 through the actual WAF: the install and the Google callback pass, attacks do not."""
    from tests.test_auth_directory_config import fixture, google

    raw = google(fixture(jit=True))
    secret = base64.b64encode(b"GOCSPX-abcdefghijklmnopqrstuvwxyz12").decode()
    install = {"parent_request_id": str(uuid.uuid4()), "domain": raw["trust_domains"][0],
               "connection": raw["oidc_connections"][0], "secrets": [secret]}
    scope = ("email profile https://www.googleapis.com/auth/userinfo.email "
             "https://www.googleapis.com/auth/userinfo.profile openid")

    def query(**values: str) -> str:
        return "?" + "&".join(f"{key}={quote(value, safe='')}" for key, value in values.items())

    callback = "/auth/oidc/google/callback"
    valid = query(state="abc_DEF-123", code="4/0AX4XfWh-example", scope=scope, authuser="0",
                  hd="example.org", prompt="consent", iss="https://accounts.google.com")
    markup = {"q": "<script>alert(1)</script>"}
    admitted = [
        ("POST", "/api/auth17/oidc/install", install),
        # #4362: ordinary project text stays accepted (CRS 4.31 refuses these file names).
        ("POST", "/api/example", {"text": "Update pyproject.toml and go.mod, see .claude/settings.json"}),
        # The body exclusions on their own paths.
        ("POST", "/api/tool", markup),
        ("POST", "/api/backups/archive?space_id=a", markup),
        ("GET", callback + valid, None),
        # The pre-existing OAuth loopback exclusion (900510) is untouched.
        ("GET", "/oauth/authorize" + query(redirect_uri="http://127.0.0.1:43117/callback", response_type="code"), None),
    ]
    blocked = [
        # #4362: Coraza 3.9 decodes REQUEST_URI; a body exclusion must not follow it to an encoded path.
        ("tool exclusion on an encoded path", "POST", "/api/%74ool", markup),
        ("archive exclusion on an encoded query mark", "POST", "/api/backups/archive%3Fx", markup),
        ("secrets on another route", "POST", "/api/other", {"secrets": [secret]}),
        ("secrets on another auth17 route", "POST", "/api/auth17/human/setup", {"secrets": [secret]}),
        ("file path in another install field", "POST", "/api/auth17/oidc/install",
         {**install, "domain": {**install["domain"], "display_name": "/etc/passwd"}}),
        ("file path in a secrets value", "POST", "/api/auth17/oidc/install", {**install, "secrets": ["../../etc/passwd"]}),
        ("scope on another callback path", "GET", "/auth/oidc/other/callback" + query(state="a", code="c", scope=scope), None),
        ("scope on an API route", "GET", "/api/x" + query(scope=scope), None),
        ("traversal in code", "GET", callback + query(state="a", code="../../etc/passwd", scope=scope), None),
        ("traversal in scope", "GET", callback + query(state="a", code="c", scope="../../etc/passwd"), None),
        # Only the LFI rule objects to these: it must stay active outside the exact target.
        ("OS file name in another callback argument", "GET", callback + query(state="a", code=".profile", scope=scope), None),
        ("secrets-named argument on the wrong method", "GET", "/api/auth17/oidc/install" + query(**{"json.secrets": "x"}), None),
        ("scope on the wrong method", "POST", callback + query(state="a", code="c", scope=scope), {}),
    ]
    with _real_waf() as call:
        for method, path, body in admitted:
            assert call(method, path, body) == (200, True), (method, path.split("?")[0])
        for label, method, path, body in blocked:
            assert call(method, path, body) == (403, False), label


@pytest.mark.optional
@pytest.mark.skipif(
    not (os.environ.get("HIVEMIND_TEST_CADDY_BIN") or os.environ.get("HIVEMIND_TEST_WAF_IMAGE")),
    reason="set HIVEMIND_TEST_CADDY_BIN (Caddy+Coraza+ratelimit binary) or HIVEMIND_TEST_WAF_IMAGE",
)
def test_real_waf_never_forwards_arguments_it_did_not_inspect() -> None:
    """#4294 (CVE-2026-41510) through the actual WAF: an attack padded beyond
    the argument limit is refused in every source, and a request at the limit
    still passes."""
    limit = 1000
    attack = "<script>alert(1)</script>' OR '1'='1"

    def pairs(count: int, *extra: str) -> str:
        return "&".join([*(f"a{index}=1" for index in range(count)), *extra])

    hidden = f"q={quote(attack, safe='')}"
    values = {f"a{index}": 1 for index in range(limit)}
    with _real_waf() as call:
        # Control: the same attack is caught by CRS when nothing hides it.
        assert call("GET", "/api/example?" + hidden) == (403, False)
        assert call("POST", "/api/example", {"q": attack}) == (403, False)
        assert call("POST", "/api/example", hidden) == (403, False)
        # At the limit, everything was inspected: an ordinary request passes.
        assert call("GET", "/api/example?" + pairs(limit)) == (200, True)
        assert call("POST", "/api/example", values) == (200, True)
        assert call("POST", "/api/example", pairs(limit)) == (200, True)
        # Beyond it, the dropped arguments were never inspected: refused.
        assert call("GET", "/api/example?" + pairs(limit + 500, hidden)) == (400, False)
        assert call("POST", "/api/example", {**values, "q": attack}) == (400, False)
        assert call("POST", "/api/example", pairs(limit, hidden)) == (400, False)


@pytest.mark.optional
@pytest.mark.skipif(
    not (os.environ.get("HIVEMIND_TEST_CADDY_BIN") or os.environ.get("HIVEMIND_TEST_WAF_IMAGE")),
    reason="set HIVEMIND_TEST_CADDY_BIN (Caddy+Coraza+ratelimit binary) or HIVEMIND_TEST_WAF_IMAGE",
)
def test_real_waf_survives_deeply_nested_json() -> None:
    """#4294 (CVE-2026-107826): 13 MB of opening brackets stopped Coraza 3.7.0."""
    with _real_waf() as call:
        assert call("POST", "/api/example", b"[" * 13_000_000) == (400, False)
        assert call("GET", "/health") == (200, True)


@pytest.mark.optional
@pytest.mark.skipif(
    not (os.environ.get("HIVEMIND_TEST_CADDY_BIN") or os.environ.get("HIVEMIND_TEST_WAF_IMAGE")),
    reason="set HIVEMIND_TEST_CADDY_BIN (Caddy+Coraza+ratelimit binary) or HIVEMIND_TEST_WAF_IMAGE",
)
@pytest.mark.parametrize("selector", ["rate-limits.caddy", "rate-limits.local.caddy"])
def test_real_waf_rate_limits_follow_the_mounted_selector(selector: str) -> None:
    """#2883: one burst above the api, mcp and global zones from a single address.

    The enforcing selector refuses beyond today's values; the local one refuses
    nothing and still sends the security headers.
    """
    phases = [("api", "GET", "/api/example", None, 160, 120),
              ("mcp", "POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"}, 650, 600),
              # The global zone counts every request, readiness probes included: 810+ before this phase.
              ("global", "GET", "/health", None, 760, 650)]
    with _real_waf(selector) as call:
        refused = {}
        for name, method, path, body, count, admitted_first in phases:
            statuses = [call(method, path, body)[0] for _ in range(count)]
            # 502 is the stdlib stub dropping a reused upstream connection, never the limiter.
            assert set(statuses) <= {200, 429, 502}, (name, sorted(set(statuses)))
            refused[name] = statuses.count(429)
            assert 429 not in statuses[:admitted_first], name
        connection = http.client.HTTPConnection("127.0.0.1", call.port, timeout=15)
        connection.request("GET", "/", headers={"Host": "hivemind.example"})
        response = connection.getresponse()
        response.read()
        connection.close()
    if selector == "rate-limits.caddy":
        assert all(refused.values()), refused
        # The global window is still exhausted: the check request is refused too.
        assert response.status == 429
    else:
        assert refused == {"api": 0, "mcp": 0, "global": 0}
        assert response.status == 200
        assert "script-src 'self'" in response.getheader("Content-Security-Policy", "")
        assert response.getheader("X-Frame-Options") == "DENY"
