"""Validate a Claude-issued ID-JAG after selecting current tenant trust."""
import asyncio
import base64
from collections import OrderedDict, deque
from dataclasses import dataclass
import re
from time import monotonic

import httpx2
from joserfc import jwk, jwt
from joserfc.errors import InvalidKeyIdError, JoseError
from joserfc.jws import JWSRegistry

from hivemind_identity._directory_validation import endpoint_origin, https, text
from hivemind_identity.directory_values import NetworkFetchPolicy
from hivemind_identity.values import IdentityValidationError

from .auth_oidc_transport import FetchRefusal, OidcTransport
from .auth_oidc_verifier import StrictClaims, decode_oidc


_CLAUDE_ORIGIN = 'https://identity.anthropic.com:443'
_ISSUER_PREFIX = 'https://identity.anthropic.com/issuers/'
_ISSUER_ID = re.compile(r'[A-Za-z0-9_-]{1,128}')
_COMPACT = re.compile(r'[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+')
_NETWORK = NetworkFetchPolicy((_CLAUDE_ORIGIN,), (), 0, 5, 64 * 1024)
_MAX_ASSERTION = 8 * 1024
_MAX_CACHED_ISSUERS = 64
_UNKNOWN_KEY_REFRESH_SECONDS = 10
_MAX_KEY_FETCHES_PER_SECOND = 8
_REGISTRY = JWSRegistry(algorithms=('ES256', 'RS256'))
_REGISTRY.max_header_length = _REGISTRY.max_payload_length = _MAX_ASSERTION
CLOCK_SKEW_SECONDS = 30


def valid_claude_issuer(value):
    return (type(value) is str and len(value) <= len(_ISSUER_PREFIX) + 128
            and value.startswith(_ISSUER_PREFIX) and _ISSUER_ID.fullmatch(value[len(_ISSUER_PREFIX):]) is not None)


@dataclass(frozen=True, slots=True, repr=False)
class ClaudeTrust:
    tenant_id: str
    issuer: str
    revision: int


@dataclass(frozen=True, slots=True, repr=False)
class ClaudeAssertion:
    trust: ClaudeTrust
    tenant_hint: str | None
    client_id: str
    subject: str
    email: str
    scope: str | None
    issued_at: int
    not_before: int
    expires_at: int
    jti: str


def _part(value):
    return decode_oidc(base64.urlsafe_b64decode(value + '=' * (-len(value) % 4)), _MAX_ASSERTION)


def claude_assertion_route(assertion):
    """Read candidate routing inputs. They confer no authority before signature verification."""
    if (type(assertion) is not str or len(assertion) > _MAX_ASSERTION
            or _COMPACT.fullmatch(assertion) is None):
        raise FetchRefusal()
    _, payload, _ = assertion.split('.')
    try:
        claims = _part(payload)
        if not valid_claude_issuer(claims.get('iss')):
            raise FetchRefusal()
        return claims['iss'], text(claims['aud_tenant'], 256) if 'aud_tenant' in claims else None
    except (ValueError, IdentityValidationError):
        raise FetchRefusal() from None


def _cache_lifetime(headers):
    directives = [part.strip().lower() for part in headers.get('Cache-Control', '').split(',')]
    if any(part.partition('=')[0].strip() in ('no-store', 'no-cache') for part in directives):
        return 0
    ages = [part.split('=', 1)[1] for part in directives if part.startswith('max-age=')]
    age = headers.get('Age', '0')
    if len(ages) != 1 or not all(re.fullmatch('[0-9]{1,10}', value) for value in (ages[0], age)):
        return 0
    return max(0, min(300, int(ages[0]) - int(age)))


def _key_set(document):
    keys = document.get('keys')
    if (type(keys) is not list or not 1 <= len(keys) <= 64
            or any(type(key) is not dict or set(key) & {'d', 'p', 'q', 'dp', 'dq', 'qi', 'oth', 'k'}
                   for key in keys)):
        raise FetchRefusal()
    ids = [text(key.get('kid'), 256) for key in keys]
    if len(ids) != len(set(ids)):
        raise FetchRefusal()
    return jwk.KeySet.import_key_set({'keys': keys})


class ClaudeAssertionVerifier:
    def __init__(self, proxy_url=None):
        self._proxy_url = proxy_url
        self._keys = OrderedDict()
        self._unknown_refreshes = OrderedDict()
        self._fetching = {}
        self._fetch_starts = deque()

    async def verify(self, assertion, trust, audience, client_id, clock):
        try:
            issuer, tenant_hint = claude_assertion_route(assertion)
            if issuer != trust.issuer or tenant_hint is not None and tenant_hint != trust.tenant_id:
                raise FetchRefusal()
            header = _part(assertion.split('.', 1)[0])
            kid = text(header.get('kid'), 256)
            if header.get('alg') not in ('ES256', 'RS256'):
                raise FetchRefusal()
            keys, cached = await self._issuer_keys(issuer)
            try:
                key = keys.get_by_kid(kid)
            except InvalidKeyIdError:
                if not cached:
                    # The issuer was already contacted for this assertion.
                    self._mark_unknown_refresh(issuer, monotonic())
                    raise
                key = (await self._issuer_keys(issuer, refresh=True))[0].get_by_kid(kid)
            token = jwt.decode(assertion, key, registry=_REGISTRY, decoder_cls=StrictClaims)
            return self._verified(token, trust, tenant_hint, audience, client_id, clock())
        except (JoseError, httpx2.HTTPError, OSError, TimeoutError, ValueError, IdentityValidationError):
            raise FetchRefusal() from None

    @staticmethod
    def _verified(token, trust, tenant_hint, audience, client_id, now):
        claims = token.claims
        aud = claims.get('aud')
        if (token.header.get('typ') != 'oauth-id-jag+jwt' or claims.get('iss') != trust.issuer
                or claims.get('aud_tenant') != tenant_hint or aud not in (audience, [audience])
                or claims.get('client_id') != client_id
                # #2778: an issuer that says the address is unverified is believed.
                or 'email_verified' in claims and claims['email_verified'] is not True):
            raise FetchRefusal()
        issued = claims.get('iat')
        expires = claims.get('exp')
        starts = claims.get('nbf', issued)
        if (any(type(stamp) is not int for stamp in (issued, expires, starts))
                or not 0 < expires - issued <= 60 or not 0 < starts < expires
                or max(issued, starts) > now + CLOCK_SKEW_SECONDS
                or expires + CLOCK_SKEW_SECONDS <= now):
            raise FetchRefusal()
        scope = text(claims['scope'], 512) if 'scope' in claims else None
        return ClaudeAssertion(trust, tenant_hint, client_id, text(claims.get('sub'), 255),
                              text(claims.get('email'), 254), scope, issued, starts, expires, text(claims.get('jti'), 256))

    def _mark_unknown_refresh(self, issuer, now):
        self._unknown_refreshes[issuer] = now
        self._unknown_refreshes.move_to_end(issuer)
        if len(self._unknown_refreshes) > _MAX_CACHED_ISSUERS:
            self._unknown_refreshes.popitem(last=False)

    async def _issuer_keys(self, issuer, *, refresh=False):
        now = monotonic()
        cached = self._keys.get(issuer)
        if not refresh and cached is not None and now < cached[0]:
            self._keys.move_to_end(issuer)
            return cached[1], True

        pending = self._fetching.get(issuer)
        if pending is None:
            while self._fetch_starts and now - self._fetch_starts[0] >= 1:
                self._fetch_starts.popleft()
            if len(self._fetching) >= 16 or len(self._fetch_starts) >= _MAX_KEY_FETCHES_PER_SECOND:
                raise FetchRefusal()
            if refresh:
                last_refresh = self._unknown_refreshes.get(issuer)
                if last_refresh is not None and now - last_refresh < _UNKNOWN_KEY_REFRESH_SECONDS:
                    raise FetchRefusal()
                # Only the extra fetch driven by an unsigned kid spends the cooldown.
                self._mark_unknown_refresh(issuer, now)
            self._fetch_starts.append(now)
            pending = asyncio.create_task(self._fetch_issuer_keys(issuer, now))
            self._fetching[issuer] = pending
            pending.add_done_callback(self._observe_fetch_result)
        # One cancelled OAuth request must not cancel the shared fetch.
        return await asyncio.shield(pending), False

    @staticmethod
    def _observe_fetch_result(task):
        if not task.cancelled():
            task.exception()

    async def _fetch_issuer_keys(self, issuer, now):
        try:
            async with asyncio.timeout(10), httpx2.AsyncClient(
                transport=OidcTransport(_NETWORK, self._proxy_url), trust_env=False, follow_redirects=False,
                headers={'Accept': 'application/json'},
            ) as client:
                discovery = await client.get(issuer + '/.well-known/openid-configuration')
                discovery.raise_for_status()
                metadata = decode_oidc(discovery.content, _NETWORK.max_response_bytes)
                url = metadata.get('jwks_uri')
                if metadata.get('issuer') != issuer or not url:
                    raise FetchRefusal()
                https(url, query=False)
                if endpoint_origin(url) != _CLAUDE_ORIGIN:
                    raise FetchRefusal()
                response = await client.get(url)
                response.raise_for_status()
                keys = _key_set(decode_oidc(response.content, _NETWORK.max_response_bytes))
        finally:
            self._fetching.pop(issuer, None)
        # Start freshness before the request so network delay cannot extend trust.
        lifetime = min(_cache_lifetime(discovery.headers), _cache_lifetime(response.headers))
        if lifetime:
            self._keys[issuer] = (now + lifetime, keys)
            self._keys.move_to_end(issuer)
            if len(self._keys) > _MAX_CACHED_ISSUERS:
                self._keys.popitem(last=False)
        else:
            self._keys.pop(issuer, None)
        return keys
