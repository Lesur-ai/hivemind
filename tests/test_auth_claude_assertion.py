"""Claude ID-JAG claims and discovery through a deterministic HTTP peer."""
import asyncio
from dataclasses import replace

import httpx2
import pytest
from joserfc import jwk, jwt
from uuid import uuid4

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.protocol import Audit, StoreError
from live_mem.core.auth_claude_assertion import ClaudeAssertionVerifier, ClaudeTrust
from live_mem.core.auth_claude_trust import resolve_claude_trust
from live_mem.core.auth_oidc_transport import FetchRefusal


ISSUER = 'https://identity.anthropic.com/issuers/example'
AUDIENCE = 'https://memory.example'
CLIENT = 'https://claude.ai/oauth/mcp-oauth-client-metadata'
NOW = 1790000000


@pytest.fixture
def provider(monkeypatch):
    trust = ClaudeTrust('tenant-a', ISSUER, 7)
    old_key = jwk.ECKey.generate_key('P-256', parameters={'kid': 'old'})
    new_key = jwk.ECKey.generate_key('P-256', parameters={'kid': 'new'})
    keys = [old_key]
    calls = []
    discovery = dict(issuer=ISSUER, jwks_uri='https://identity.anthropic.com/keys')
    headers = {'Cache-Control': 'public, max-age=300'}

    def response(request):
        calls.append(str(request.url))
        if request.url.path.endswith('/.well-known/openid-configuration'):
            return httpx2.Response(200, headers=headers, json=discovery)
        assert str(request.url) == discovery['jwks_uri']
        return httpx2.Response(200, headers=headers, json={'keys': [key.as_dict(private=False) for key in keys]})

    def transport(policy, proxy_url):
        assert policy.allowed_origins == ('https://identity.anthropic.com:443',)
        assert policy.allowed_private_networks == ()
        assert policy.redirect_limit == 0
        assert proxy_url is None
        return httpx2.MockTransport(response)

    def assertion(*, key=old_key, header=None, **changes):
        header = {'alg': 'ES256', 'kid': key.kid, 'typ': 'oauth-id-jag+jwt'} | (header or {})
        claims = dict(iss=ISSUER, aud=[AUDIENCE], client_id=CLIENT, sub='member',
                      email='member+tag@example.org', iat=NOW, nbf=NOW-15, exp=NOW+45, jti='unique-id',
                      aud_tenant=trust.tenant_id, scope='hivemind:read')
        return jwt.encode(header, claims | changes, key)

    monkeypatch.setattr('live_mem.core.auth_claude_assertion.OidcTransport', transport)
    return ClaudeAssertionVerifier(), trust, assertion, calls, discovery, keys, new_key, headers


async def test_minimal_claude_discovery_cache_and_unknown_kid_rotation(provider, monkeypatch):
    verifier, trust, assertion, calls, _, keys, new_key, _ = provider
    elapsed = 100.0
    monkeypatch.setattr("live_mem.core.auth_claude_assertion.monotonic", lambda: elapsed)
    now = lambda: NOW
    result = await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, now)
    assert (result.trust, result.subject, result.email, result.scope, result.expires_at, result.jti) == (
        trust, 'member', 'member+tag@example.org', 'hivemind:read', NOW+45, 'unique-id')
    assert result.client_id == CLIENT
    assert len(calls) == 2

    await verifier.verify(assertion(aud=AUDIENCE), trust, AUDIENCE, CLIENT, now)
    assert len(calls) == 2
    keys[:] = [new_key]
    await verifier.verify(assertion(key=new_key), trust, AUDIENCE, CLIENT, now)
    assert len(calls) == 4
    with pytest.raises(FetchRefusal):
        await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, now)
    assert len(calls) == 4
    await verifier.verify(assertion(key=new_key), trust, AUDIENCE, CLIENT, now)
    assert len(calls) == 4
    elapsed += 10
    with pytest.raises(FetchRefusal):
        await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, now)
    assert len(calls) == 6


@pytest.mark.parametrize('change', [
    {'aud': [AUDIENCE, 'https://other.example']},
    {'client_id': 'other-client'},
    {'sub': ''},
    {'email': None},
    {'iat': NOW+31},
    {'nbf': NOW+31},
    {'exp': NOW-30, 'iat': NOW-50, 'nbf': NOW-60},
    {'exp': NOW+61},
    {'exp': True},
    {'jti': ''},
    # #2778: only a JSON true is believed; an absent claim stays accepted.
    {'email_verified': False},
    {'email_verified': 'true'},
    {'email_verified': None},
])
async def test_rejects_invalid_signed_claims(provider, change):
    verifier, trust, assertion, *_ = provider
    with pytest.raises(FetchRefusal):
        await verifier.verify(assertion(**change), trust, AUDIENCE, CLIENT, lambda: NOW)
    if 'email_verified' in change:
        verified = await verifier.verify(assertion(email_verified=True), trust, AUDIENCE, CLIENT, lambda: NOW)
        assert verified.email == 'member+tag@example.org'


@pytest.mark.parametrize('change', [
    {'iss': ISSUER + '/other'}, {'aud_tenant': 'tenant-b'}, {'aud_tenant': None},
])
async def test_issuer_and_tenant_mismatch_do_not_fetch_keys(provider, change):
    verifier, trust, assertion, calls, *_ = provider
    with pytest.raises(FetchRefusal):
        await verifier.verify(assertion(**change), trust, AUDIENCE, CLIENT, lambda: NOW)
    assert calls == []


async def test_discovery_must_return_exact_issuer_and_local_jwks(provider):
    verifier, trust, assertion, calls, discovery, *_ = provider
    discovery['issuer'] = ISSUER + '/other'
    with pytest.raises(FetchRefusal):
        await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, lambda: NOW)
    discovery.update(issuer=ISSUER, jwks_uri='https://outside.example/keys')
    with pytest.raises(FetchRefusal):
        await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, lambda: NOW)
    assert calls == [ISSUER + '/.well-known/openid-configuration'] * 2


async def test_strict_id_jag_signature_type_and_algorithm(provider):
    verifier, trust, assertion, _, _, _, _, _ = provider
    wrong_key = jwk.ECKey.generate_key('P-256', parameters={'kid': 'old'})
    hmac_key = jwk.OctKey.generate_key(256, parameters={'kid': 'old'})
    for token in (assertion(key=wrong_key), assertion(header={'typ': 'JWT'}),
                  assertion(key=hmac_key, header={'alg': 'HS256'})):
        with pytest.raises(FetchRefusal):
            await verifier.verify(token, trust, AUDIENCE, CLIENT, lambda: NOW)
    with pytest.raises(FetchRefusal):
        await verifier.verify(assertion(), replace(trust, issuer=ISSUER + '/other'), AUDIENCE, CLIENT, lambda: NOW)


async def test_no_store_and_age_expire_cached_keys(provider):
    verifier, trust, assertion, calls, _, _, _, headers = provider
    headers.update({'Cache-Control': 'public, max-age=60', 'Age': '60'})
    await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, lambda: NOW)
    headers['Cache-Control'] = 'max-age=60, no-store'
    await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, lambda: NOW)
    await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, lambda: NOW)
    assert len(calls) == 6


async def test_uncached_discovery_fetch_budget_is_bounded(provider, monkeypatch):
    verifier, trust, assertion, calls, _, _, _, headers = provider
    headers['Cache-Control'] = 'no-store'
    elapsed = 100.0
    monkeypatch.setattr("live_mem.core.auth_claude_assertion.monotonic", lambda: elapsed)
    for _ in range(8):
        await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, lambda: NOW)
    with pytest.raises(FetchRefusal):
        await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, lambda: NOW)
    assert len(calls) == 16
    elapsed += 1
    await verifier.verify(assertion(), trust, AUDIENCE, CLIENT, lambda: NOW)
    assert len(calls) == 18


async def test_uncached_key_fetch_serves_concurrent_waiters(provider, monkeypatch):
    verifier, trust, assertion, calls, _, _, new_key, headers = provider
    headers['Cache-Control'] = 'no-store'
    fetching = asyncio.Event()
    release = asyncio.Event()
    original = httpx2.MockTransport.handle_async_request

    async def overlap(transport, request):
        fetching.set()
        await release.wait()
        return await original(transport, request)

    monkeypatch.setattr(httpx2.MockTransport, 'handle_async_request', overlap)

    async def verify(token):
        return await verifier.verify(token, trust, AUDIENCE, CLIENT, lambda: NOW)

    first = asyncio.create_task(verify(assertion(key=new_key)))
    await fetching.wait()
    second = asyncio.create_task(verify(assertion()))
    await asyncio.sleep(0)
    release.set()
    with pytest.raises(FetchRefusal):
        await first
    assert (await second).trust == trust
    assert len(calls) == 2
    assert (await verify(assertion())).trust == trust
    assert len(calls) == 4


async def test_routing_requires_exactly_one_active_trust_and_valid_signed_hint(provider):
    verifier, _, assertion, calls, *_ = provider
    deployment = str(uuid4())
    store = FakeAuthority(deployment)
    at = '2026-11-13T00:00:00.000000Z'

    def setup(tx):
        for tenant in ('tenant-a', 'tenant-b'):
            tx.put('tenants', dict(tenant_id=tenant, name=tenant, status='active'))

    store.transact(None, 0, Audit(str(uuid4()), at, 'system', deployment, 'system', deployment,
                                  'setup', 'deployment', deployment, 'success'), setup)

    def set_trust(tenant, issuer, revision):
        audit = Audit(str(uuid4()), at, 'user', 'user', 'session', 'session',
                      'claude_trust_set', 'tenant', tenant, 'success')
        store.transact(tenant, store.store_version, audit, lambda q: q.put(
            'claude_tenant_trust', dict(tenant_id=tenant, issuer=issuer, revision=revision)))

    def route(token):
        return store.read(None, lambda q: resolve_claude_trust(q, token))

    with pytest.raises(FetchRefusal):
        route(assertion())
    set_trust('tenant-a', ISSUER, 1)
    version = store.store_version
    tail = store.verify_audit()
    with pytest.raises(StoreError, match='constraint'):
        set_trust('tenant-a', None, 1)
    assert (store.store_version, store.verify_audit()) == (version, tail)
    set_trust('tenant-b', ISSUER + '-other', 1)
    with pytest.raises(FetchRefusal):
        route(assertion(aud_tenant='tenant-b'))

    # Omitting the hint invokes issuer-only selection.
    claims = dict(iss=ISSUER, aud=AUDIENCE, client_id=CLIENT, sub='member',
                  email='member@example.org', iat=NOW, exp=NOW+45, jti='unhinted')
    key = provider[5][0]
    unhinted = jwt.encode({'alg': 'ES256', 'kid': key.kid, 'typ': 'oauth-id-jag+jwt'}, claims, key)
    assert route(unhinted) == ClaudeTrust('tenant-a', ISSUER, 1)
    set_trust('tenant-b', ISSUER, 2)
    with pytest.raises(FetchRefusal):
        route(unhinted)
    hinted = assertion(aud_tenant='tenant-b')
    trust = route(hinted)
    assert calls == []
    assert (await verifier.verify(hinted, trust, AUDIENCE, CLIENT, lambda: NOW)).trust.tenant_id == 'tenant-b'
    set_trust('tenant-b', None, 3)
    with pytest.raises(FetchRefusal):
        route(hinted)
    assert route(unhinted).tenant_id == 'tenant-a'
