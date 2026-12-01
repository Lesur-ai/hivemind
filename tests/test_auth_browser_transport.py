"""Explicit proxy TLS attestation and exact browser headers (#707)."""

from types import SimpleNamespace
import pytest
from live_mem.auth.browser_transport import secure, origin, cookie
from live_mem.core.control_errors import ControlError


def scope(*, scheme="http", peer="203.0.113.1", headers=()):
    return dict(
        scheme=scheme,
        client=(peer, 1234),
        headers=[(b"host", b"memory.example"), *headers],
    )


@pytest.mark.parametrize(
    "value", [b"https,http", b"https, https", b"HTTPS", b"http", b"", b" https"]
)
def test_malformed_forwarded_transport_never_mints_native_cookie(monkeypatch, value):
    monkeypatch.setattr(
        "live_mem.config.get_settings",
        lambda: SimpleNamespace(auth_browser_trusted_proxies=["10.0.0.1/32"]),
    )
    with pytest.raises(ControlError):
        secure(scope(peer="10.0.0.1", headers=[(b"x-forwarded-proto", value)]))


def test_direct_https_explicit_proxy_and_untrusted_forwarding(monkeypatch):
    monkeypatch.setattr(
        "live_mem.config.get_settings",
        lambda: SimpleNamespace(auth_browser_trusted_proxies=["10.0.0.1/32"]),
    )
    assert secure(scope(scheme="https"))
    assert secure(scope(peer="10.0.0.1", headers=[(b"x-forwarded-proto", b"https")]))
    assert not secure(scope(peer="10.0.0.1"))
    for peer in ("203.0.113.1", "10.0.0.2", "127.0.0.1"):
        for scheme in ('http','https'):
            with pytest.raises(ControlError):
                secure(scope(scheme=scheme,peer=peer, headers=[(b"x-forwarded-proto", b"https")]))
    with pytest.raises(ControlError):
        secure(scope(scheme="https", headers=[(b"x-forwarded-proto", b"https")] * 2))


def test_duplicate_host_origin_cookie_and_cross_origin_are_refused():
    for extra in (
        [(b"host", b"foreign.example")],
        [(b"origin", b"https://foreign.example")],
        [(b"origin", b"https://memory.example")] * 2,
    ):
        with pytest.raises(ControlError):
            origin(scope(scheme="https", headers=extra))
    with pytest.raises(ControlError):
        cookie(scope(headers=[(b"cookie", b"session=a; session=b")]), "session")


@pytest.mark.parametrize(
    "peer,forwarded,expected",
    [
        ("10.0.0.1", b"https", True),
        ("203.0.113.1", b"https", True),
        ("10.0.0.1", None, False),
        ("10.0.0.1", b"https,http", True),
        ("172.18.0.5", b"http", False),
        ("172.18.0.5", b"http, https", True),
    ],
)
async def test_legacy_waf_login_always_delivers_cookie_and_forwarded_https_tightens_secure(
    monkeypatch, peer, forwarded, expected
):
    from live_mem.auth.middleware import StaticFilesMiddleware, AuthMiddleware

    monkeypatch.setattr(
        "live_mem.config.get_settings",
        lambda: SimpleNamespace(auth_browser_trusted_proxies=["10.0.0.1/32"]),
    )

    async def validate(self, token):
        return {"client_name": "test", "permissions": ["admin"], "type": "bootstrap"}

    monkeypatch.setattr(AuthMiddleware, "_validate_token", validate)
    request = scope(
        peer=peer,
        headers=[] if forwarded is None else [(b"x-forwarded-proto", forwarded)],
    )
    request.update(type="http", path="/api/login", method="POST")
    sent = []

    async def receive():
        return {"type": "http.request", "body": b'{"token":"test-only-legacy"}'}

    async def send(value):
        sent.append(value)

    await StaticFilesMiddleware(None)._api_login(request, receive, send)
    cookies = [
        v.decode() for m in sent for k, v in m.get("headers", ()) if k == b"set-cookie"
    ]
    # LOCAL-3 (#757) binds the session to the auth-mode epoch with a companion
    # cookie; both must carry the same transport attributes.
    assert sent[0]["status"] == 200 and len(cookies) == 2
    assert [c.split("=", 1)[0] for c in cookies] == ["livemem_auth", "livemem_mode_epoch"]
    assert [("Secure" in c.split("; ")) for c in cookies] == [expected, expected]


def test_browser_cidrs_and_independent_session_limits_validate_at_startup():
    from tests.test_config import _make_settings
    assert _make_settings(auth_browser_trusted_proxies=['10.0.0.1/32','2001:db8::/64']).auth_browser_trusted_proxies
    assert _make_settings().auth_oidc_standard_sso_connections == []  # Absent: every connection stays strict.
    for options in ({'auth_browser_trusted_proxies':['10.0.0.0/99']},
                    {'auth_browser_sessions_per_user':8,'auth_browser_sessions_total':8},
                    {'auth_browser_sessions_per_user':1},
                    # #1571: standard SSO names exact canonical connection IDs, once each.
                    {'auth_oidc_standard_sso_connections':['google']},
                    {'auth_oidc_standard_sso_connections':['00000000-0000-4000-8000-000000009200']*2}):
        with pytest.raises(ValueError):
            _make_settings(**options)
