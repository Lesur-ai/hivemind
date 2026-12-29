"""OAuth HTTP surface: discovery, token and revocation (AUTH-5a, #1263) and the
consent page on the #707 browser session (AUTH-5b, #1264).

Absent policy keeps every route absent.
"""
from hivemind_authority.loader import offload_consent_read, offload_read
import asyncio
import html
import json
from urllib.parse import parse_qsl, quote, urlencode, urlsplit
from uuid import UUID, uuid4

from hivemind_identity.authority_values import ResourceCeilingValue
from hivemind_identity._directory_validation import endpoint_origin

PRM = '/.well-known/oauth-protected-resource'
PRM_MCP = PRM + '/mcp'
ASM = '/.well-known/oauth-authorization-server'
TOKEN, REVOKE, AUTHORIZE, REGISTER = '/oauth/token', '/oauth/revoke', '/oauth/authorize', '/oauth/register'
DOCUMENTS = (PRM, PRM_MCP, ASM)
PATHS = DOCUMENTS + (TOKEN, REVOKE, AUTHORIZE, REGISTER)
MAX_FORM = 16 * 1024
DCR_BODY_TIMEOUT = 5
DCR_CONCURRENT_REQUESTS = 4


def public(scope):
    """OAuth discovery and endpoints authenticate their own inputs, never a bearer."""
    return scope.get('type') == 'http' and scope.get('path') in PATHS


def authority():
    from ..core.auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    return None if runtime is None else getattr(runtime.native, 'oauth', None)


def challenge(token_presented):
    """``WWW-Authenticate`` for an unauthenticated ``/mcp`` request, or ``None`` when OAuth is off."""
    oauth = authority()
    if oauth is None:
        return None
    from ..core.auth_oauth_values import SCOPES
    value = 'Bearer resource_metadata="%s%s", scope="%s"' % (oauth.policy.issuer, PRM_MCP, ' '.join(sorted(SCOPES)))
    if token_presented:
        value += ', error="invalid_token"'
    return value.encode()


async def reply(send, status, value, extra=()):
    body = b'' if value is None else json.dumps(value, separators=(',', ':')).encode()
    headers = [(b'cache-control', b'no-store'), (b'pragma', b'no-cache'), (b'content-length', str(len(body)).encode())]
    if value is not None:
        headers.append((b'content-type', b'application/json'))
    await send({'type': 'http.response.start', 'status': status, 'headers': headers + list(extra)})
    await send({'type': 'http.response.body', 'body': body})


def secure(scope):
    from .middleware import _peer_is_trusted_proxy
    headers = scope.get('headers', ())
    forwarded = [v for k, v in headers if k == b'x-forwarded-proto']
    peer = scope.get('client')
    return scope.get('scheme') == 'https' or (len(forwarded) == 1 and forwarded[0] == b'https'
                                              and _peer_is_trusted_proxy(peer[0] if peer else None))


async def _request_body(scope, receive, media_type, max_bytes):
    headers = scope.get('headers', ())
    kinds = [v for k, v in headers if k == b'content-type']
    if (len(kinds) != 1 or kinds[0].split(b';')[0].strip().lower() != media_type
            or scope.get('query_string')):
        raise ValueError
    body = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ValueError
        chunk = message.get('body', b'')
        if len(body) + len(chunk) > max_bytes:
            raise ValueError
        body.extend(chunk)
        if not message.get('more_body', False):
            break
    return bytes(body)


async def form(scope, receive):
    """Exactly one urlencoded body (RFC 6749 §4.1.3); duplicates and secrets in the URL refuse."""
    body = await _request_body(scope, receive, b'application/x-www-form-urlencoded', MAX_FORM)
    pairs = parse_qsl(body.decode('ascii'), keep_blank_values=True, strict_parsing=bool(body))
    values = dict(pairs)
    if len(values) != len(pairs) or any(not v for v in values.values()):
        raise ValueError
    return values


class OAuthRouter:
    def __init__(self, app):
        self.app = app
        self._dcr_slots = asyncio.Semaphore(DCR_CONCURRENT_REQUESTS)
        self._dcr_probe = None

    async def _registration_available(self, oauth):
        if not oauth.policy.static_clients:
            return False
        pending = self._dcr_probe
        if pending is None or pending[0] is not oauth or pending[1] is not oauth.policy or pending[2].done():
            # Coalesce concurrent discovery reads without caching a completed authority check.
            pending = (oauth, oauth.policy, asyncio.create_task(oauth.dcr_registration_available()))
            self._dcr_probe = pending
        return await asyncio.shield(pending[2])

    async def __call__(self, scope, receive, send):
        if scope['type'] != 'http' or scope.get('path') not in PATHS:
            return await self.app(scope, receive, send)
        from ..core.auth_oauth import OAuthError
        path, method = scope['path'], scope.get('method')
        oauth = authority()
        if oauth is None or scope.get('raw_path', path.encode()) != path.encode():
            return await reply(send, 404, {'error': 'not_found'})
        if path in DOCUMENTS:
            if method != 'GET':
                return await reply(send, 405, {'error': 'invalid_request'})
            if path != ASM:
                return await reply(send, 200, oauth.resource_metadata())
            available = await self._registration_available(oauth)
            return await reply(send, 200, oauth.metadata(registration_available=available))
        if path == AUTHORIZE:
            return await authorize_page(scope, receive, send, oauth)
        if path == REGISTER:
            return await self._register(scope, receive, send, oauth)
        if method != 'POST':
            return await reply(send, 405, {'error': 'invalid_request'})
        if not secure(scope):
            return await reply(send, 400, {'error': 'invalid_request'})
        if any(k == b'authorization' for k, _ in scope.get('headers', ())):
            # Only public clients are registered; never accept a bearer or client secret here.
            return await reply(send, 401, {'error': 'invalid_client'}, [(b'www-authenticate', b'Basic realm="hivemind"')])
        try:
            values = await form(scope, receive)
        except (ValueError, UnicodeError):
            return await reply(send, 400, {'error': 'invalid_request'})
        try:
            if path == TOKEN:
                return await reply(send, 200, await oauth.token(values))
            await oauth.revoke(values)
            return await reply(send, 200, None)
        except OAuthError as error:
            return await reply(send, error.status, {'error': error.error})

    async def _register(self, scope, receive, send, oauth):
        from ..core.auth_oauth import OAuthError
        from ..core.auth_oauth_values import MAX_DCR_BYTES

        if not oauth.policy.static_clients:
            return await reply(send, 404, {'error': 'not_found'})
        if self._dcr_slots.locked():
            return await reply(send, 503, {'error': 'temporarily_unavailable'})
        async with self._dcr_slots:
            # #2655: the profile lives in the store and changes without restart, so whether the
            # endpoint exists is read per request, before the method and the body are considered.
            try:
                if not await oauth.dcr_served():
                    return await reply(send, 404, {'error': 'not_found'})
            except OAuthError as error:
                return await reply(send, error.status, {'error': error.error})
            if scope.get('method') != 'POST':
                return await reply(send, 405, {'error': 'invalid_request'}, [(b'allow', b'POST')])
            if not secure(scope) or any(k == b'authorization' for k, _ in scope.get('headers', ())):
                return await reply(send, 400, {'error': 'invalid_client_metadata'})
            try:
                async with asyncio.timeout(DCR_BODY_TIMEOUT):
                    body = await _request_body(scope, receive, b'application/json', MAX_DCR_BYTES)
            except TimeoutError:
                return await reply(send, 408, {'error': 'invalid_request'})
            except ValueError:
                return await reply(send, 400, {'error': 'invalid_client_metadata'})
            agent = next((value for key, value in scope.get('headers', ()) if key == b'user-agent'), None)
            try:
                data = await oauth.dcr_register(body, user_agent=agent)
            except OAuthError as error:
                return await reply(send, error.status, {'error': error.error})
        return await reply(send, 201, data)


# ─── Consent page on the #707 browser session (AUTH-5b, #1264) ─────────────
#
# ``GET /oauth/authorize`` renders and ``POST /oauth/authorize`` decides. The
# page never trusts identifiers from the browser: it requires the #707 session
# cookie, a double-submit CSRF value whose hash matches the session, and an IdP
# authentication younger than ``CONSENT_AUTHENTICATION_SECONDS`` (otherwise it
# starts a fresh IdP login and comes back). The AUTH-5a authority re-validates
# the request and commits the consent in B1; this code only shapes the choice.
#
# Errors found before the client and its redirect are validated render a page
# and never redirect (RFC 6749 §4.1.2.1). The page needs no script: forms only,
# under a page-specific CSP whose ``form-action`` names the exact redirect
# origin and the configured IdP origins, because browsers apply it to redirects.

MAX_QUERY = 8192
# The consent form re-posts the request plus one ``share`` per eligible space
# and the agent choice. Its worst-case serialization is checked at render time
# against this bound, so a displayed consent can always be submitted.
CONSENT_MAX_FORM = 32 * 1024
# Authorization request parameters forwarded to the authority; others are
# ignored as RFC 6749 §3.1 requires for unrecognized parameters.
OAUTH_FIELDS = ('response_type', 'client_id', 'redirect_uri', 'code_challenge', 'code_challenge_method',
                'state', 'scope', 'resource')
FORM_FIELDS = set(OAUTH_FIELDS) | {'csrf', 'request_id', 'decision', 'agent', 'new_agent_name', 'share'}
# Render consent only when the user still has time to click before the B1 bound.
ERRORS = {
    'invalid_client': 'This application is not allowed to connect to this Hivemind server. '
                      'Ask your Hivemind operator to approve it.',
    'invalid_request': 'The application sent an incomplete or invalid connection request.',
    'invalid_scope': 'The application asked for access that Hivemind does not grant.',
    'invalid_target': 'The application asked to connect to a different Hivemind server.',
    'temporarily_unavailable': 'Hivemind cannot accept new connections right now. Try again in a moment.',
    'login_required': 'Sign in again before connecting this application.',
    'issuer': 'This connection page must be opened on the Hivemind server address itself.',
    'session': 'Your sign-in changed while this page was open. Return to your application and start again.',
    'providers': 'No sign-in method is available on this Hivemind server.',
    'agent': 'The selected agent cannot be used for this connection. Choose another agent or create a new one.',
    'resources': 'Select at least one space this connection may use.',
    'agent_name': "Agent names can't contain @ or invisible characters. Go back and choose another name.",
    'processed': 'This connection request was already answered. Return to your application.',
    'too_long': 'This connection request is too long to resume after signing in. '
                'Return to your application and try again.',
}
class Refusal(Exception):
    def __init__(self, reason, status=400):
        super().__init__(reason)
        self.reason, self.status = reason, status


def esc(value):
    return html.escape(str(value), quote=True)


def origin_of(uri):
    parsed = urlsplit(uri)
    return parsed.scheme + '://' + parsed.netloc


def csp(targets=()):
    actions = " ".join(["'self'", *sorted(set(targets))])
    return ("default-src 'none'; style-src 'self'; font-src 'self'; img-src 'self'; "
            "form-action " + actions + "; frame-ancestors 'none'; base-uri 'none'").encode()


async def page(send, status, title, body, targets=(), extra=()):
    """One self-contained page on the default Portal sign-in card (admin.css §2.3.3)."""
    document = ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<title>' + esc(title) + ' · Hivemind</title>'
                '<link rel="icon" href="/static/img/hivemind-favicon.svg">'
                '<link rel="stylesheet" href="/static/css/admin.css"></head>'
                '<body class="oauth-consent"><div id="loginOverlay" class="login-overlay">'
                '<main class="login-card" aria-labelledby="oauth-consent-title">'
                '<img src="/static/img/hivemind-mark-dark.svg" alt="" class="login-logo" height="64">'
                '<div class="brand-wordmark login-wordmark">hivemind</div>'
                '<h1 id="oauth-consent-title" class="login-title">' + esc(title) + '</h1>'
                '<div class="oauth-consent-body">' + body + '</div></main></div></body></html>').encode()
    await send({'type': 'http.response.start', 'status': status, 'headers': [
        (b'content-type', b'text/html; charset=utf-8'), (b'content-length', str(len(document)).encode()),
        (b'cache-control', b'no-store'), (b'pragma', b'no-cache'),
        (b'content-security-policy', csp(targets)), (b'x-frame-options', b'DENY'),
        # same-origin, not no-referrer: browsers then send ``Origin: null`` on the
        # page's own form POSTs, which the Origin checks rightly refuse.
        (b'x-content-type-options', b'nosniff'), (b'referrer-policy', b'same-origin'),
        (b'permissions-policy', b'camera=(), microphone=(), geolocation=(), payment=()'), *extra]})
    await send({'type': 'http.response.body', 'body': document})


async def redirect(send, location, extra=()):
    await send({'type': 'http.response.start', 'status': 303, 'headers': [
        (b'location', location.encode('ascii')), (b'content-length', b'0'),
        (b'cache-control', b'no-store'), (b'referrer-policy', b'no-referrer'), *extra]})
    await send({'type': 'http.response.body', 'body': b''})


async def error_page(send, reason, status=400):
    message = ERRORS.get(reason, ERRORS['invalid_request'])
    body = ('<p class="oauth-consent-error" role="alert">' + esc(message) + '</p>'
            '<p class="oauth-consent-muted">Reference: <code>' + esc(reason) + '</code></p>'
            '<p class="oauth-consent-muted">You can close this window and return to your application.</p>')
    await page(send, status, 'This connection cannot be completed', body)


def client_error(request, error):
    """Redirect for an error after the client and redirect were validated (RFC 6749 §4.1.2.1)."""
    query = dict(error=error, iss=request['issuer'])
    if request.get('state') is not None:
        query['state'] = request['state']
    separator = '&' if '?' in request['redirect_uri'] else '?'
    return request['redirect_uri'] + separator + urlencode(query)


def strict_pairs(raw, limit, repeated=()):
    """Exactly-once ASCII pairs; only ``repeated`` names may occur more than once."""
    if len(raw) > limit:
        raise Refusal('invalid_request')
    try:
        pairs = parse_qsl(raw.decode('ascii'), keep_blank_values=True, strict_parsing=bool(raw))
    except (UnicodeError, ValueError):
        raise Refusal('invalid_request') from None
    values, lists = {}, {}
    for key, value in pairs:
        if key in repeated:
            lists.setdefault(key, []).append(value)
        elif key in values:
            raise Refusal('invalid_request')
        else:
            values[key] = value
    return values, lists


async def body_of(receive):
    body = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise Refusal('invalid_request')
        body.extend(message.get('body', b''))
        if len(body) > CONSENT_MAX_FORM:
            raise Refusal('invalid_request')
        if not message.get('more_body', False):
            return bytes(body)


def destination(uri):
    parsed = urlsplit(uri)
    if parsed.scheme == 'http':
        return 'an application on this computer (port ' + str(parsed.port) + ')'
    return parsed.hostname


def hidden(name, value):
    return '<input type="hidden" name="' + esc(name) + '" value="' + esc(value) + '">'


def idp_targets(connections):
    """A login POST redirects to the IdP: its origin must be a ``form-action`` target.

    The issuer origin is used; providers whose authorization endpoint lives on
    another origin need it added here (documented limit).
    """
    return {endpoint_origin(c.issuer).removesuffix(':443') for c in connections}


def label(request):
    """Name a verified client, with a generic fallback for other static clients."""
    if request.get('client_name'):
        return request['client_name']
    return 'an application' if request['registration_mode'] == 'static' else urlsplit(request['client_id']).hostname


def provider_name(issuer):
    """The name a person knows: Google for its documented issuer, else the issuer host."""
    host = urlsplit(issuer).hostname
    return 'Google' if host == 'accounts.google.com' else host


def local_sign_in_link(target):
    # The fragment does not send the authorization query to the Portal root.
    href = '/#/oauth-local-login/' + quote(target, safe='')
    return ('<p><a class="btn btn-secondary oauth-consent-button" referrerpolicy="no-referrer" href="'
            + esc(href) + '">Sign in with email</a></p>')


async def sign_in(send, runtime, oauth, params):
    """Offer local sign-in and the configured providers without a session.

    Validate the client before offering either method, and verify that the
    OAuth request can be resumed after login. The offer sets no cookie and
    writes no state.
    """
    from .browser import local_sign_in_available, provider_connections, return_target
    request = await oauth.preflight(params)
    target = return_target('/oauth/authorize?' + urlencode(params))
    if target is None:
        raise Refusal('too_long')
    rows = await offload_read(runtime.authority, runtime.authority.read, None, lambda q: q.scan('oidc_connections'))
    mapping = getattr(runtime, 'oidc_connections', None) or {}
    connections = [c for _, c in provider_connections(rows, mapping, oauth.policy.issuer) if c is not None]
    local = local_sign_in_available(runtime)
    if not connections and not local:
        raise Refusal('providers', 503)
    client = label(request)
    forms = ''.join(
        '<form method="post" action="/api/auth17/browser/login" class="oauth-consent-actions">'
        + hidden('connection_id', c.oidc_connection_id) + hidden('return_to', target)
        + '<button type="submit" class="btn btn-primary oauth-consent-button">Continue with '
        + esc(provider_name(c.issuer)) + '</button></form>' for c in connections)
    body = ('<p>' + esc(client[:1].upper() + client[1:]) + ' wants to connect to your Hivemind memory.</p>'
            + forms + (local_sign_in_link(target) if local else '')
            + '<p class="oauth-consent-muted">Use your Hivemind account to continue. Hivemind never receives '
            'your Claude or OpenAI credentials.</p>')
    return await page(send, 200, 'Sign in to connect ' + client, body, idp_targets(connections))


async def authorize_page(scope, receive, send, oauth):
    """Serve ``/oauth/authorize`` for one request; ``oauth`` is the active authority."""
    from ..core.auth_runtime import get_auth_runtime
    method = scope.get('method')
    if method not in ('GET', 'POST'):
        return await error_page(send, 'invalid_request', 405)
    runtime = get_auth_runtime()
    if runtime is None or runtime.state != 'ready':
        return await error_page(send, 'temporarily_unavailable', 503)
    return await store_authorize_page(scope, receive, send, oauth, runtime)


async def store_authorize_page(scope, receive, send, oauth, runtime):
    """Render and submit a tenant-scoped consent using the current store view."""
    import hmac
    from hivemind_authority.protocol import StoreError
    from ..core.auth_browser import hashed, store_evidence_current, store_select_tenant
    from ..core.auth_oauth import OAuthError, CONSENT_AUTHENTICATION_SECONDS
    from ..core.auth_policy import RuntimeRefusal, store_admit, store_agent_actions, store_user_actions
    from ..core.auth_portal import _InventoryQueries
    from ..core.control_errors import ControlError
    from hivemind_identity._directory_validation import utc
    from .browser import COOKIE, CSRF, local_sign_in_available, return_target, session_cookies
    from .browser_transport import cookie, origin
    from datetime import timedelta
    method = scope.get('method')
    if method not in ('GET', 'POST'):
        return await error_page(send, 'invalid_request', 405)
    try:
        if origin(scope, required=method == 'POST') != oauth.policy.issuer:
            raise Refusal('issuer', 403)
        if method == 'GET':
            values, lists = strict_pairs(scope.get('query_string', b''), MAX_QUERY, repeated=('share',))
        else:
            kinds = [v for k, v in scope.get('headers', ()) if k == b'content-type']
            if (len(kinds) != 1 or kinds[0].split(b';')[0].strip().lower() != b'application/x-www-form-urlencoded'
                    or scope.get('query_string')):
                raise Refusal('invalid_request')
            values, lists = strict_pairs(await body_of(receive), CONSENT_MAX_FORM, repeated=('share',))
            if not set(values) | set(lists) <= FORM_FIELDS | {'tenant_id'}:
                raise Refusal('invalid_request')
        params = {k: values[k] for k in OAUTH_FIELDS if k in values}
        # A duplicated session or CSRF cookie still raises here: ``session`` 403.
        secret = cookie(scope, COOKIE, required=False)
        csrf = values.get('csrf') if method == 'POST' else cookie(scope, CSRF, required=False)
        if secret is None:
            # No Portal session yet (#2302): a GET may only offer sign-in; a POST
            # is a decision and still needs the session and its CSRF value.
            if method == 'GET':
                return await sign_in(send, runtime, oauth, params)
            raise Refusal('session', 403)
        now = runtime.clock()
        def current(q):
            identity = store_admit(q, 'session', hashed(secret), now)
            session = (q if identity.tenant_id is None else q.scoped(identity.tenant_id)).get(
                'browser_sessions', (identity.credential_id,))
            if type(csrf) is not str or not csrf or not hmac.compare_digest(hashed(csrf), session['csrf_hash']):
                raise Refusal('session', 403)
            return identity, dict(session)
        try:
            identity, session = (await offload_read(runtime.authority, runtime.authority.read, None, current))
        except (RuntimeRefusal, Refusal):
            if method == 'POST':
                raise
            # A session the store refuses (unknown, expired, revoked) or a missing
            # or mismatched CSRF cookie is signed out on GET, as on the #1264 page
            # (#2302, pilot decision under delegation). Sign-in carries no CSRF
            # value and grants nothing, so the POST checks lose no strength.
            return await sign_in(send, runtime, oauth, params)
        if identity.tenant_id is None:
            if method == 'POST':
                if values.get('decision') != 'select-tenant' or type(values.get('tenant_id')) is not str:
                    raise Refusal('session', 403)
                selected = store_select_tenant(runtime.authority, secret, csrf, now, str(uuid4()), values['tenant_id'])
                runtime.step_ups.clear(selected['old_session_id'])
                return await redirect(send, '/oauth/authorize?' + urlencode(params), session_cookies(selected))
            def options(q):
                live = store_admit(q, 'session', hashed(secret), now)
                if live != identity:
                    raise Refusal('session', 403)
                return [dict(t) for t in q.scan('tenants') if t['status'] == 'active' and
                        q.scoped(t['tenant_id']).get('tenant_members', (t['tenant_id'], identity.principal_id)) is not None]
            tenants = (await offload_read(runtime.authority, runtime.authority.read, None, options))
            fields = ''.join(hidden(k, v) for k, v in params.items()) + hidden('csrf', csrf) + hidden('decision', 'select-tenant')
            choices = ''.join('<button class="btn btn-secondary oauth-consent-button" type="submit" name="tenant_id" value="'
                              + esc(t['tenant_id']) + '">' + esc(t['name']) + '</button>' for t in tenants)
            return await page(send, 200, 'Choose a tenant', '<p>Choose the tenant for this connection.</p>'
                '<form method="post" action="/oauth/authorize">' + fields + choices + '</form>')
        if (not store_evidence_current(runtime, session) or
                not utc(session['authentication_at']) <= utc(now) < utc(session['authentication_at']) + timedelta(seconds=CONSENT_AUTHENTICATION_SECONDS)):
            target = return_target('/oauth/authorize?' + urlencode(params))
            connection = getattr(runtime, 'oidc_connections', {}).get(session['connection_id'])
            if (target is not None and connection is not None and connection.client.redirect_uri.startswith(oauth.policy.issuer + '/')):
                form = ('<p class="oauth-consent-muted">login_required: Sign in again to approve this connection.</p>'
                    '<form method="post" action="/api/auth17/browser/login" class="oauth-consent-actions">'
                    + hidden('connection_id', connection.oidc_connection_id) + hidden('return_to', target)
                    + '<button type="submit" class="btn btn-primary oauth-consent-button">Continue with '
                    + esc(provider_name(connection.issuer)) + '</button></form>')
                return await page(send, 503, 'Sign in again', form, idp_targets([connection]))
            if session['auth_profile'] == 'local' and local_sign_in_available(runtime):
                await oauth.authorization(params, tenant_id=identity.tenant_id)
                if target is None:
                    raise Refusal('too_long')
                body = ('<p>Sign in again to approve this connection.</p>'
                        '<p class="oauth-consent-muted">Reference: <code>login_required</code></p>'
                        + local_sign_in_link(target))
                return await page(send, 503, 'Sign in again', body)
            raise Refusal('login_required', 503)
        request = await oauth.authorization(params, tenant_id=identity.tenant_id)
        request['issuer'] = oauth.policy.issuer
        def inventory(q):
            q = _InventoryQueries(q)  # #4104: each right is computed once per page, not once per agent and space
            live = store_admit(q, 'session', hashed(secret), now)
            if live != identity:
                raise Refusal('session', 403)
            scoped = q.scoped(identity.tenant_id)
            user = scoped.get('users', (identity.principal_id,))
            spaces = []
            for row in scoped.scan('spaces'):
                actions = store_user_actions(scoped, identity.principal_id, row['space_id']) & set(request['actions'])
                if actions:
                    spaces.append((row['space_id'], tuple(sorted(actions))))
            agents = []
            for agent in scoped.scan('agents'):
                if agent['kind'] != 'owned' or agent['status'] != 'active' or agent['owner_user_id'] != identity.principal_id:
                    continue
                rights = [(sid, tuple(sorted(store_agent_actions(q, identity.tenant_id, agent['agent_id'], sid) & set(actions))))
                          for sid, actions in spaces]
                rights = [(sid, actions) for sid, actions in rights if actions]
                if rights:
                    agents.append((dict(agent), rights))
            return dict(user), spaces, agents
        user, available, agents = await offload_consent_read(runtime.authority, runtime.authority.read, None, inventory)
        allowed = dict(available)
        if method == 'POST':
            if values.get('decision') == 'deny':
                return await redirect(send, client_error(request, 'access_denied'))
            if values.get('decision') != 'allow':
                raise Refusal('session', 403)
            try:
                parent = str(UUID(values.get('request_id', '')))
            except (ValueError, TypeError):
                raise Refusal('invalid_request') from None
            choice = values.get('agent', '')
            if choice == 'new':
                # #2759: the name rule people's names follow, refused here with its reason, not as a silent denial.
                from ..core.auth_native_values import normalize_display_name
                name = normalize_display_name(values.get('new_agent_name', ''), 128)
                if name is None:
                    raise Refusal('agent_name')
                selection = {'new_agent_name': name}
                shares = lists.get('share', [])
                if not shares or len(shares) != len(set(shares)):
                    raise Refusal('resources')
                resources = []
                for share in shares:
                    kind, _, identifier = share.partition(':')
                    if kind != 'space' or identifier not in allowed:
                        raise Refusal('resources')
                    resources.append(ResourceCeilingValue('space', identifier, allowed[identifier]))
            else:
                identifier, _, revision = choice.partition(':')
                agent = next((a for a, _ in agents if a['agent_id'] == identifier), None)
                if agent is None or revision != str(agent['revision']) or lists.get('share'):
                    raise Refusal('agent')
                selection = {'agent_id': identifier, 'expected_association_revision': agent['revision']}
                resources = []
            result = await oauth.consent(parent, secret, params, selection, tuple(resources), csrf=csrf,
                                         profile_check=lambda tx, row: store_evidence_current(runtime, row))
            if result.get('redirect') is None:
                raise Refusal('processed', 409)
            return await redirect(send, result['redirect'])
        fields = ''.join(hidden(k, v) for k, v in params.items()) + hidden('csrf', csrf)
        new_fields = fields + hidden('request_id', str(uuid4())) + hidden('agent', 'new')
        worst = urlencode(list(params.items()) + [('csrf', csrf), ('request_id', str(uuid4())), ('decision', 'allow'),
                          ('agent', 'new'), ('new_agent_name', '\U0010ffff' * 128)] +
                          [('share', 'space:' + sid) for sid, _ in available])
        if len(worst.encode('ascii')) > CONSENT_MAX_FORM:
            raise Refusal('too_long')
        retained = {sid for sid, _ in available} & {s.removeprefix('space:') for s in lists.get('share', []) if s.startswith('space:')}
        rows = ''.join('<label class="oauth-consent-option"><input type="checkbox" name="share" value="space:'
            + esc(sid) + '"' + (' checked' if not retained or sid in retained else '') + '><span>'
            + esc(sid) + ' · ' + esc(', '.join(actions)) + '</span></label>'
            for sid, actions in available)
        body = ('<p>Signed in as <strong>' + esc(user['email']) + '</strong></p>'
            '<p>Connect ' + esc(label(request)) + ' to ' + esc(destination(request['redirect_uri'])) + '.</p>'
            '<form method="post" action="/oauth/authorize">' + new_fields
            + '<label>New agent <input type="text" name="new_agent_name" maxlength="128" required value="MCP client"></label>'
            + '<fieldset><legend>Spaces</legend>' + rows + '</fieldset>'
            + '<button type="submit" name="decision" value="allow" class="btn btn-primary"'
            + ('' if rows else ' disabled') + '>Allow</button>'
            + '<button type="submit" name="decision" value="deny" formnovalidate class="btn btn-secondary">Deny</button></form>')
        for agent, rights in agents:
            readonly = ', '.join(sid + ' (' + ', '.join(actions) + ')' for sid, actions in rights)
            body += ('<form method="post" action="/oauth/authorize">' + fields
                + hidden('request_id', str(uuid4())) + hidden('agent', agent['agent_id'] + ':' + str(agent['revision']))
                + '<p><strong>' + esc(agent['name']) + '</strong>: ' + esc(readonly) + '</p>'
                + '<button type="submit" name="decision" value="allow" class="btn btn-secondary">Use this agent</button></form>')
        body += ('<p class="oauth-consent-muted">Signing out of the Hivemind Portal does not disconnect this application. '
                 'Revoke it from the application or ask your Hivemind operator.</p>')
        return await page(send, 200, 'Connect ' + label(request) + ' to Hivemind', body, {origin_of(request['redirect_uri'])})
    except OAuthError as error:
        return await error_page(send, error.error, error.status)
    except StoreError:
        return await error_page(send, 'temporarily_unavailable', 503)
    except (Refusal, ControlError, RuntimeRefusal, ValueError, UnicodeError, TypeError, KeyError) as error:
        return await error_page(send, error.reason, error.status) if isinstance(error, Refusal) else await error_page(send, 'session', 403)
