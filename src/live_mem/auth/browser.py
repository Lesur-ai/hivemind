"""OIDC browser routes; cookies never become legacy agent/admin bearers."""
from hivemind_authority.loader import offload_read

import json
import logging
import re
from hivemind_authority.protocol import StoreError
from urllib.parse import urlsplit, parse_qsl
from .browser_transport import header, origin, cookie
from ..core.auth_native_values import normalize_display_name
from ..core.control_errors import ControlError
from ..core.auth_policy import RuntimeRefusal
from ..core.auth_oidc_secrets import SecretRefusal
from ..core.auth_oidc_transport import FetchRefusal
from hivemind_identity.values import IdentityValidationError, canonical_uuid
from hivemind_identity.strict_json import _decode_registry_document
from ..core.auth_browser import hashed
import hmac

PREFIX = "/api/auth17/browser"
# The Portal's whole-document reads are served through ResponseLimitMiddleware,
# which replaces a body over RESPONSE_MAX_BYTES by {"_truncated": true} and keeps
# status 200. Their one budget (#3290) is therefore that ceiling minus this
# margin: 450 000 bytes at the default 512 KiB ceiling.
RESPONSE_MARGIN = 74288


def response_budget():
    """Bytes one Portal read may take, measured as the default JSON encoding.

    The body is sent in the compact encoding, never larger than the measured
    one, so a read within the budget cannot be truncated by the middleware. A
    ceiling configured below twice the margin leaves half of itself.
    """
    from ..config import get_settings
    ceiling = get_settings().response_max_bytes
    return max(ceiling - RESPONSE_MARGIN, ceiling // 2)


def _json_bytes(value):
    return len(json.dumps(value).encode())


def bounded_response(route, result, reduce=None):
    """Keep one Portal read within ``response_budget()``, and say so once when it is not.

    ``reduce(result, budget)`` returns a smaller, explicitly marked result, or
    None when it cannot; without it, or when it gives up, the read is refused
    with ``control_capacity``. The warning names the route, byte sizes and the
    result's own lower-case field names: every other part is summed as
    ``other``, so no identifier and no value is logged.
    """
    budget = response_budget()
    size = _json_bytes(result)
    if size <= budget:
        return result
    reduced = reduce(result, budget) if reduce is not None else None
    if reduced is not None and _json_bytes(reduced) > budget:
        reduced = None  # A reduction that misses the budget is a refusal, never an oversized answer.
    fields = {key: _json_bytes(value) for key, value in (result.items() if type(result) is dict else ())
              if type(key) is str and re.fullmatch('[a-z_]{1,40}', key) and isinstance(value, (list, dict))}
    fields['other'] = size - sum(fields.values())
    logging.getLogger(__name__).warning(
        'browser response over budget route=%s bytes=%d cap=%d outcome=%s sizes=%s', route, size, budget,
        'refused' if reduced is None else 'reduced',
        ','.join(f'{key}={count}' for key, count in sorted(fields.items(), key=lambda item: (-item[1], item[0]))))
    if reduced is None:
        raise ControlError('control_capacity')
    return reduced


def _access_query(scope):
    """The single optional parameter of the access inventory, as (name, value), or None.

    ``grants_after`` is a grant cursor: printable ASCII without spaces, empty
    to start from the first grant. ``agent_rights`` is an agent identifier.
    """
    raw = scope.get('query_string', b'')
    if not raw:
        return None
    try:
        if len(raw) > 512:
            raise ValueError
        fields = parse_qsl(raw.decode('ascii'), keep_blank_values=True, strict_parsing=True, encoding='ascii',
                           errors='strict', max_num_fields=1)
    except (ValueError, UnicodeError):
        raise ControlError('control_input') from None
    shapes = {'grants_after': '[!-~]{0,128}', 'agent_rights': '[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}'}
    if len(fields) != 1 or fields[0][0] not in shapes or not re.fullmatch(shapes[fields[0][0]], fields[0][1]):
        raise ControlError('control_input')
    return fields[0]
COOKIE = "__Host-hivemind_session"
CSRF = "__Host-hivemind_csrf"
# Names of the retired #1571 operator overlay pair (#1592). They are never read;
# sign-in and logout only expire them so a stale browser keeps no dead cookie.
RETIRED_COOKIES = ("__Host-hivemind_operator", "__Host-hivemind_operator_csrf")
# Where a fresh login returns (#1264). Only the OAuth consent page may be named,
# so the cookie is navigation state, never authority: that page re-validates all.
RETURN = "__Host-hivemind_return"
# #2469: the OIDC flow correlation cookie is host-only on every path, so a cookie
# set for a parent domain or another path can never take its place at the callback.
FLOW_COOKIE = "__Host-auth17_enrollment"
RETURN_PREFIX = "/oauth/authorize?"
# Browsers drop a cookie whose name and value exceed 4096 bytes (Chromium
# net/cookies/parsed_cookie.h); a dropped return cookie would silently land
# the person on / after login. Bound the serialized cookie, with margin.
MAX_RETURN_COOKIE = 4000
# Largest target whose unpadded base64 cookie still fits.
MAX_RETURN = (MAX_RETURN_COOKIE - len(RETURN) - 1) * 3 // 4


def return_target(value):
    """A same-origin consent-page path, else ``None``."""
    if (
        type(value) is not str
        or not value.startswith(RETURN_PREFIX)
        or not len(RETURN_PREFIX) < len(value) <= MAX_RETURN
        or not value.isascii()
        or any(c in value for c in "\\#\r\n\t ")
        or not value.isprintable()
    ):
        return None
    return value


def provider_connections(rows, mapping, expected):
    """``(row, connection)`` for every active OIDC connection row.

    ``connection`` is ``None`` when the row's configuration is not loaded in this
    process. A loaded one is kept only when it is the stored client and calls
    back on ``expected``, this origin. ``/providers`` lists the result and the
    OAuth consent page offers the loaded ones (#2302), so both show the same set.
    """
    result = []
    for row in rows:
        if row["status"] != "active":
            continue
        connection = mapping.get(row["connection_id"])
        if connection is None:
            result.append((row, None))
        elif (
            connection.issuer == row["issuer"]
            and connection.client.client_id == row["client_id"]
            and connection.client.redirect_uri.startswith(expected + "/")
        ):
            result.append((row, connection))
    return result


def encode_return(value):
    import base64

    return base64.urlsafe_b64encode(value.encode("ascii")).rstrip(b"=").decode()


def decode_return(value):
    import base64
    import binascii

    if type(value) is not str or not 0 < len(value) <= 2 * MAX_RETURN:
        return None
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        return return_target(raw.decode("ascii"))
    except (binascii.Error, ValueError, UnicodeError):
        return None


def local_sign_in_available(runtime):
    return hasattr(getattr(runtime.native, 'human', None), 'store')


ROUTES = tuple(
    PREFIX + s
    for s in (
        "/providers",
        "/first-operator",
        "/login",
        "/session",
        "/rotate",
        "/activity",
        "/logout-all",
        "/logout",
        "/personal-space",
        "/personal-space/content",
        "/email-change",
        "/access",
        "/access/actions",
        "/access/agent-space",
        "/access/space",
        "/space-setup",
        "/operations",
        "/oauth-clients",
        "/step-up",
        "/tenants",
        "/tenant",
        "/claude-auto-connect",
    )
)

from .local_credentials import ROUTES as LOCAL_ROUTES
ROUTES += LOCAL_ROUTES


def public_browser(scope):
    return (
        scope.get("path") in ROUTES
        and scope.get("raw_path", b"") == scope["path"].encode()
    )


async def response(send, status, value, headers=()):
    body = json.dumps(value, separators=(",", ":")).encode()
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"cache-control", b"no-store"),
                (b"pragma", b"no-cache"),
                (b"referrer-policy", b"no-referrer"),
                (b"content-length", str(len(body)).encode()),
                *headers,
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


def session_cookies(result):
    from datetime import timezone
    from hivemind_identity._directory_validation import utc

    # Absolute expiry remains server-authoritative; HTTP Expires gives browsers
    # the same terminal boundary without depending on the response delivery time.
    expires = (
        utc(result["expires_at_utc"])
        .replace(tzinfo=timezone.utc)
        .strftime("%a, %d %b %Y %H:%M:%S GMT")
    )
    names = ((COOKIE, "cookie", "HttpOnly; "), (CSRF, "csrf", ""))
    return expired(RETIRED_COOKIES) + [
        (
            b"set-cookie",
            (
                name
                + "="
                + result[key]
                + "; Secure; "
                + http_only
                + "SameSite=Strict; Path=/; Expires="
                + expires
            ).encode(),
        )
        for name, key, http_only in names
    ]


def expired(names):
    return [
        (b"set-cookie", (n + "=; Secure; HttpOnly; SameSite=Strict; Path=/; Max-Age=0").encode())
        for n in names
    ]


async def store_session_route(runtime, scope, receive, send, path):
    """Store-backed session transitions on the existing browser routes."""
    from uuid import uuid4
    from ..core.auth_browser import store_evidence_current, store_session_change
    from ..core.auth_policy import store_admit, store_operator_sign_in_pending
    raw = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ControlError('control_input')
        raw.extend(message.get('body', b''))
        if len(raw) > 4 * MAX_RETURN:
            raise ControlError('control_input')
        if not message.get('more_body', False):
            break
    if header(scope, b'content-type', required=True) != b'application/json':
        raise ControlError('control_input')
    value = _decode_registry_document(bytes(raw))
    if type(value) is not dict or set(value) != ({'session_id'} if path.endswith('/activity') else set()):
        raise ControlError('control_input')
    secret = cookie(scope, COOKIE)
    csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
    mode = {'/rotate': 'rotate', '/activity': 'renew', '/logout-all': 'logout-all', '/logout': 'logout'}[path[len(PREFIX):]]
    def admit(q):
        identity = store_admit(q, 'session', hashed(secret), runtime.clock())
        if mode != 'renew':
            return identity, False
        if value['session_id'] != identity.credential_id:
            raise ControlError('control_authority')
        owner = q if identity.tenant_id is None else q.scoped(identity.tenant_id)
        return identity, store_operator_sign_in_pending(q, owner.get('browser_sessions', (identity.credential_id,)))
    try:
        identity, sign_in_required = await offload_read(runtime.authority, runtime.authority.read, None, admit)
        result = store_session_change(runtime.authority, secret, csrf, runtime.clock(), str(uuid4()), mode,
                                      runtime.browser_session_seconds, profile_check=lambda row: store_evidence_current(runtime, row))
    except RuntimeRefusal:
        raise ControlError('control_authority') from None
    if mode != 'renew':
        runtime.step_ups.clear(identity.credential_id)
    headers = session_cookies(result) if mode in ('rotate', 'renew') else expired(
        (COOKIE, CSRF, *RETIRED_COOKIES, 'livemem_auth', 'livemem_mode_epoch'))
    payload = dict(expires_at_utc=result['expires_at_utc'], operator_sign_in_required=sign_in_required) if mode == 'renew' else {}
    return await response(send, 200, dict(status='ok', **payload), headers)




async def store_session_view(runtime, scope, send):
    from types import SimpleNamespace
    from ..core.auth_policy import store_admit, store_current_operator_grant, store_operator_sign_in_pending
    secret = cookie(scope, COOKIE)

    def read(q):
        identity = store_admit(q, 'session', hashed(secret), runtime.clock())
        tenant = identity.tenant_id
        scoped = q if tenant is None else q.scoped(tenant)
        session = scoped.get('browser_sessions', (identity.credential_id,))
        user = scoped.get('users', (identity.principal_id,))
        operator = store_current_operator_grant(q, session, runtime)
        connection = None if session['connection_id'] is None else q.get('oidc_connections', (session['connection_id'],))
        tenant_row = None if tenant is None else q.get('tenants', (tenant,))
        membership = None if tenant is None else scoped.get('tenant_members', (tenant, identity.principal_id))
        manages_tenant = membership is not None and (membership['role'] == 'manager'
                           or operator is not None and operator['revoked_at'] is None)
        personal = None if tenant is None else next((row for row in scoped.scan('spaces')
            if row['kind'] == 'personal' and row['owner_user_id'] == identity.principal_id), None)
        personal_state = personal['status'] if personal is not None and personal['status'] in ('active', 'retired') else 'none'
        return (dict(session), dict(user), operator is not None and operator['revoked_at'] is None, connection,
                tenant_row, personal_state, store_operator_sign_in_pending(q, session), manages_tenant)

    session, user, operator, connection, tenant, personal_state, sign_in_required, manages_tenant = (
        await offload_read(runtime.authority, runtime.authority.read, None, read))
    values = dict(session_id=session['session_id'], user_id=session['user_id'], expires_at_utc=session['expires_at'])
    if connection is None:
        values['local_credential_id'] = user['user_id']
    step_up = runtime.step_ups.view(SimpleNamespace(**values), runtime.clock())
    return await response(send, 200, dict(user_id=user['user_id'], session_id=session['session_id'],
        activity_interval_seconds=min(300, runtime.browser_session_seconds // 4), email=user['email'],
        display_name=user['display_name'],
        email_authority='local' if connection is None else 'profile',
        email_verifier=None if connection is None else connection['issuer'], expires_at_utc=session['expires_at'],
        connection_id=session['connection_id'], operator_available=operator, step_up=step_up,
        operator_sign_in_required=sign_in_required,
        operator_scope='deployment_operator' if operator else 'none', permissions=['read'],
        tenant_id=session['tenant_id'], tenant_name=None if tenant is None else tenant['name'],
        tenant_admin=manages_tenant, personal_space=personal_state))


async def store_tenant_route(runtime, scope, receive, send):
    import hmac
    from types import SimpleNamespace
    from uuid import uuid4
    from ..core.auth_native import store_tenant_change
    from ..core.auth_policy import store_admit, store_current_operator_grant
    from ..core.auth_stepup import require
    secret = cookie(scope, COOKIE)

    def identify(q):
        identity = store_admit(q, 'session', hashed(secret), runtime.clock())
        session = (q if identity.tenant_id is None else q.scoped(identity.tenant_id)).get(
            'browser_sessions', (identity.credential_id,))
        if scope['method'] != 'GET':
            csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
            if not hmac.compare_digest(hashed(csrf), session['csrf_hash']):
                raise ControlError('control_authority')
        operator = store_current_operator_grant(q, session, runtime)
        if (operator is None or operator['revoked_at'] is not None
                or scope['method'] == 'GET' and identity.tenant_id is None):
            return identity, dict(session), None
        members = [] if scope['method'] != 'GET' else [dict(user_id=row['user_id'], role=row['role'])
            for row in q.scoped(identity.tenant_id).scan('tenant_members')]
        return identity, dict(session), dict(tenants=[dict(row) for row in q.scan('tenants')],
                                             tenant_id=identity.tenant_id, members=members)

    identity, session, inventory = (await offload_read(runtime.authority, runtime.authority.read, None, identify))
    if inventory is None:
        from ..core.auth_native import _store_audit_refusal
        error = ControlError('control_authority')
        _store_audit_refusal(runtime.authority, runtime.clock(), 'user', identity.principal_id, 'session',
            identity.credential_id, 'tenant_list' if scope['method'] == 'GET' else 'tenant_admin',
            'tenant', identity.tenant_id or identity.principal_id, error)
        raise error
    if scope['method'] == 'GET':
        return await response(send, 200, inventory)
    fields = dict(session_id=identity.credential_id, user_id=identity.principal_id, expires_at_utc=session['expires_at'])
    if session['connection_id'] is None:
        fields['local_credential_id'] = identity.principal_id
    require(runtime, SimpleNamespace(**fields))
    body = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ControlError('control_input')
        body.extend(message.get('body', b''))
        if len(body) > 4 * MAX_RETURN:
            raise ControlError('control_input')
        if not message.get('more_body', False):
            break
    if header(scope, b'content-type', required=True) != b'application/json':
        raise ControlError('control_input')
    value = _decode_registry_document(bytes(body))
    if type(value) is not dict or set(value) != {'operation', 'tenant_id', 'name'}:
        raise ControlError('control_input')
    csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
    store_tenant_change(runtime.authority, secret, csrf, runtime.clock(), str(uuid4()),
                        value['operation'], value['tenant_id'], value['name'])
    return await response(send, 200, {'status': 'ok'})


async def store_claude_trust_route(runtime, scope, receive, send):
    from types import SimpleNamespace
    from uuid import uuid4
    from ..core.auth_claude_trust import store_claude_trust_status, store_set_claude_trust
    from ..core.auth_stepup import StepUpRequired

    secret = cookie(scope, COOKIE)
    if scope['method'] == 'GET':
        result = await offload_read(runtime.authority, runtime.authority.read, None,
                                   lambda q: store_claude_trust_status(q, secret, runtime.clock()))
        return await response(send, 200, result)
    if header(scope, b'content-type', required=True) != b'application/json':
        raise ControlError('control_input')
    csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
    data = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ControlError('control_input')
        data.extend(message.get('body', b''))
        if len(data) > 1024:
            raise ControlError('control_input')
        if not message.get('more_body', False):
            break
    value = _decode_registry_document(bytes(data))
    if type(value) is not dict or set(value) != {'tenant_id', 'issuer', 'expected_revision'}:
        raise ControlError('control_input')

    def confirmed(_q, session):
        fields = dict(session_id=session['session_id'], user_id=session['user_id'],
                      expires_at_utc=session['expires_at'])
        if session['connection_id'] is None:
            fields['local_credential_id'] = session['user_id']
        if runtime.step_ups.current(SimpleNamespace(**fields), runtime.clock()) is None:
            raise StepUpRequired()
        return True

    result = store_set_claude_trust(runtime.authority, secret, csrf, runtime.clock(), str(uuid4()), **value, confirmed=confirmed)
    return await response(send, 200, result)


async def store_tenant_selection(runtime, scope, receive, send):
    from uuid import uuid4
    from ..core.auth_browser import store_select_tenant
    from ..core.auth_policy import store_admit
    secret = cookie(scope, COOKIE)
    if scope['method'] == 'GET':
        def options(q):
            identity = store_admit(q, 'session', hashed(secret), runtime.clock())
            return [dict(tenant_id=t['tenant_id'], name=t['name']) for t in q.scan('tenants')
                    if t['status'] == 'active' and q.scoped(t['tenant_id']).get(
                        'tenant_members', (t['tenant_id'], identity.principal_id)) is not None]
        return await response(send, 200, {'tenants': (await offload_read(runtime.authority, runtime.authority.read, None, options))})
    body = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ControlError('control_input')
        body.extend(message.get('body', b''))
        if len(body) > 4 * MAX_RETURN:
            raise ControlError('control_input')
        if not message.get('more_body', False):
            break
    if header(scope, b'content-type', required=True) != b'application/json':
        raise ControlError('control_input')
    value = _decode_registry_document(bytes(body))
    if type(value) is not dict or set(value) != {'tenant_id'}:
        raise ControlError('control_input')
    csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
    result = store_select_tenant(runtime.authority, secret, csrf, runtime.clock(), str(uuid4()), value['tenant_id'])
    runtime.step_ups.clear(result['old_session_id'])
    await response(send, 200, {'status': 'ok', 'tenant_id': result['tenant_id']}, session_cookies(result))
    human = getattr(getattr(runtime, 'native', None), 'human', None)
    if human is not None:
        from ..core.auth_oidc_flows import store_schedule_personal
        store_schedule_personal(human, result)


async def _portal_json(scope, receive, maximum=4 * 1024 * 1024):
    body = bytearray()
    while True:
        message = await receive()
        if message['type'] != 'http.request':
            raise ControlError('control_input')
        body.extend(message.get('body', b''))
        if len(body) > maximum:
            raise ControlError('control_input')
        if not message.get('more_body', False):
            break
    if header(scope, b'content-type', required=True) != b'application/json':
        raise ControlError('control_input')
    return _decode_registry_document(bytes(body))


async def store_space_access_view(runtime, scope, receive, send):
    from ..core.auth_oidc_flows import _store_call
    from ..core.auth_space_access import space_access_view
    from ..core.space import SPACE_ID_REGEX

    request = await _portal_json(scope, receive, maximum=4096)
    required = {'space_id', 'session_id'}
    if (type(request) is not dict or set(request) not in (required, required | {'query'})
            or type(request['space_id']) is not str or not SPACE_ID_REGEX.fullmatch(request['space_id'])):
        raise ControlError('control_input')
    session_id = canonical_uuid(request['session_id'])
    query = request.get('query')
    if 'query' in request and (type(query) is not str or not 2 <= len(query) <= 100 or query != query.strip()
                               or any(ord(char) < 32 for char in query)):
        raise ControlError('control_input')
    secret = cookie(scope, COOKIE)
    csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
    try:
        result = await _store_call(runtime.authority, space_access_view, runtime, secret, csrf, request['space_id'], session_id, query)
    except RuntimeRefusal:
        raise ControlError('control_authority') from None
    return await response(send, 200, bounded_response('access/space', result))


# Portal grant actions, sorted, to the stored grant level.
_GRANT_LEVELS = {('read',): 'read', ('read', 'write'): 'write', ('manage', 'read', 'write'): 'manage'}


async def store_portal_action(runtime, scope, receive, send):
    from types import SimpleNamespace
    from uuid import UUID, uuid5
    from ..core.auth_native import (store_space_grant, store_project_rebind, store_create_resource,
                                    store_group_member, store_owned_agent, store_revoke_credential,
                                    store_rotate_credential, store_operator_grant,
                                    store_operator_create_agent)
    from ..core.auth_policy import store_admit
    from ..core.auth_stepup import GUARDED_ROUTES, require
    secret = cookie(scope, COOKIE)
    csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
    def identify(q):
        identity = store_admit(q, 'session', hashed(secret), runtime.clock())
        if identity.tenant_id is None:
            raise ControlError('control_authority')
        session = q.scoped(identity.tenant_id).get('browser_sessions', (identity.credential_id,))
        if not hmac.compare_digest(hashed(csrf), session['csrf_hash']):
            raise ControlError('control_authority')
        return identity, dict(session)
    identity, session = (await offload_read(runtime.authority, runtime.authority.read, None, identify))
    fields = dict(session_id=identity.credential_id, user_id=identity.principal_id, expires_at_utc=session['expires_at'])
    if session['connection_id'] is None:
        fields['local_credential_id'] = identity.principal_id
    value = await _portal_json(scope, receive)
    if (type(value) is not dict or set(value) != {'parent_request_id', 'route', 'request'}
            or type(value['route']) is not str):
        raise ControlError('control_input')
    if value['route'] in GUARDED_ROUTES:
        require(runtime, SimpleNamespace(**fields))
    parent = canonical_uuid(value['parent_request_id'])
    request = value['request']
    from hashlib import sha256
    from ..core.canonical_json import encode
    request_digest = sha256(encode([value['route'], request])).hexdigest()
    if value['route'] == 'operator-archive-rebuild':
        from ..core.operator_health import request_rebuild
        try:
            result = await request_rebuild(runtime, secret, csrf, parent, request, request_digest, session)
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(result, parent_request_id=parent))
    if value['route'] == 'agents':
        if type(request) is not dict or set(request) != {'display_name', 'association_kind', 'associated_principal_id', 'delegations'}:
            raise ControlError('control_input')
        identifier = str(uuid5(UUID(parent), 'agent'))
        try:
            result = store_operator_create_agent(runtime.authority, secret, csrf, runtime.clock(), parent, identifier,
                request['display_name'], request['association_kind'], request['associated_principal_id'],
                request['delegations'], retry=request_digest)
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(result, parent_request_id=parent))
    if value['route'] in ('credentials', 'self.credentials'):
        operator_only = value['route'] == 'credentials'
        resource_field, flags_field, expiry_field = (
            ('resource_ceiling', 'capability_flags', 'expires_at_utc') if operator_only
            else ('resources', 'flags', 'expires'))
        credential_fields = {'agent_id', resource_field, flags_field}
        if (type(request) is not dict or set(request) - {'description'} not in (
                credential_fields | {expiry_field}, credential_fields | {'expires_in_days'})
                or type(request['agent_id']) is not str or request[resource_field] != [] or request[flags_field] != []):
            raise ControlError('control_input')
        duration = request.get('expires_in_days')
        if 'expires_in_days' in request and duration is None:
            raise ControlError('control_input')
        identifier = str(uuid5(UUID(parent), 'credential'))
        try:
            result = issue_portal_credential(runtime, secret, csrf, session, parent, request['agent_id'], identifier,
                request.get(expiry_field), request_digest, operator_only=operator_only, expires_in_days=duration,
                description=request.get('description'))
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(result, status='committed', parent_request_id=parent))
    if value['route'] == 'self.rotations':
        if (type(request) is not dict or set(request) != {'credential_id', 'resources', 'flags', 'expires'}
                or type(request['credential_id']) is not str or request['resources'] != [] or request['flags'] != []):
            raise ControlError('control_input')
        from hivemind_authority.protocol import canonical_utc
        if not canonical_utc(request['expires']):
            raise ControlError('control_input')
        identifier = str(uuid5(UUID(parent), 'credential'))
        try:
            result = store_rotate_credential(runtime.authority, secret, csrf, runtime.clock(), parent,
                request['credential_id'], identifier, expected_not_after=request['expires'], retry=request_digest)
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(result, status='committed', parent_request_id=parent))
    if value['route'] == 'self.revocations':
        if type(request) is not dict or set(request) != {'credential_id'} or type(request['credential_id']) is not str:
            raise ControlError('control_input')
        try:
            store_revoke_credential(runtime.authority, secret, csrf, runtime.clock(), parent, request['credential_id'],
                                    retry=(request_digest, '{"status":"committed"}'))
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, {'status': 'committed', 'parent_request_id': parent})
    if value['route'] == 'self.agents':
        if type(request) is not dict or set(request) != {'name', 'resources'} or type(request['resources']) is not list:
            raise ControlError('control_input')
        identifier = str(uuid5(UUID(parent), 'agent'))
        try:
            result = store_owned_agent(runtime.authority, secret, csrf, runtime.clock(), parent,
                                       identifier, request['name'], request['resources'], retry=request_digest)
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(result, status='committed', agent_status=result['status'],
            display_name=normalize_display_name(request['name']), association_kind='user',
            associated_principal_id=identity.principal_id))
    if value['route'] in ('self.agents.rename', 'self.agents.delete'):
        from ..core.auth_user import store_manage_owned_agent
        operation = value['route'].removeprefix('self.agents.')
        fields = {'agent_id', 'expected_revision'} | ({'name'} if operation == 'rename' else set())
        if type(request) is not dict or set(request) != fields:
            raise ControlError('control_input')
        try:
            agent_id = canonical_uuid(request['agent_id'])
        except IdentityValidationError:
            raise ControlError('control_input') from None
        try:
            store_manage_owned_agent(runtime.authority, secret, csrf, runtime.clock(), parent, agent_id,
                request['expected_revision'], operation, name=request.get('name'),
                retry=(request_digest, '{"status":"committed"}'))
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, {'status': 'committed', 'parent_request_id': parent})
    if value['route'] == 'space.access-grant':
        from hivemind_authority.protocol import canonical_utc
        from ..core.auth_oidc_flows import _store_call
        from ..core.auth_space_access import change_space_access
        from ..core.space import SPACE_ID_REGEX

        required = {'space_id', 'space_incarnation', 'session_id', 'recipient_kind', 'recipient_id',
                    'expected_revision', 'previous_level', 'level'}
        levels = (None, 'read', 'write', 'manage')
        if (type(request) is not dict or set(request) != required
                or request['recipient_kind'] not in ('agent', 'user', 'group')
                or type(request['space_id']) is not str or not SPACE_ID_REGEX.fullmatch(request['space_id'])
                or type(request['space_incarnation']) is not str or not canonical_utc(request['space_incarnation'])
                or request['previous_level'] not in levels or request['level'] not in levels
                or request['previous_level'] == request['level']):
            raise ControlError('control_input')
        revision = request['expected_revision']
        if (request['recipient_kind'] == 'agent' and (type(revision) is not int or revision < 1)
                or request['recipient_kind'] != 'agent' and revision is not None):
            raise ControlError('control_input')
        try:
            request['recipient_id'] = canonical_uuid(request['recipient_id'])
            request['session_id'] = canonical_uuid(request['session_id'])
        except IdentityValidationError:
            raise ControlError('control_input') from None
        try:
            await _store_call(runtime.authority, change_space_access, runtime, secret, csrf, parent, **request,
                              retry=(request_digest, '{"status":"committed"}'))
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, {'status': 'committed', 'parent_request_id': parent})
    if value['route'] == 'self.agents.space-grant':
        from hivemind_authority.protocol import canonical_utc
        from ..core.auth_native import store_owned_agent_space_grant
        from ..core.space import SPACE_ID_REGEX

        fields = {'agent_id', 'expected_revision', 'space_id', 'space_incarnation', 'previous_level', 'level'}
        levels = (None, 'read', 'write', 'manage')
        if (type(request) is not dict or set(request) != fields
                or type(request['expected_revision']) is not int or request['expected_revision'] < 1
                or type(request['space_id']) is not str or not SPACE_ID_REGEX.fullmatch(request['space_id'])
                or type(request['space_incarnation']) is not str or not canonical_utc(request['space_incarnation'])
                or request['previous_level'] not in levels or request['level'] not in levels
                or request['previous_level'] == request['level']):
            raise ControlError('control_input')
        try:
            request['agent_id'] = canonical_uuid(request['agent_id'])
        except IdentityValidationError:
            raise ControlError('control_input') from None
        try:
            store_owned_agent_space_grant(runtime.authority, secret, csrf, runtime.clock(), parent, **request,
                                          retry=(request_digest, '{"status":"committed"}'))
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, {'status': 'committed', 'parent_request_id': parent})
    if value['route'] in ('groups', 'projects'):
        if (type(request) is not dict or set(request) != {'display_name', 'purpose'}
                or type(request['purpose']) is not str or not request['purpose'].strip()):
            raise ControlError('control_input')
        kind = 'group' if value['route'] == 'groups' else 'project'
        identifier = str(uuid5(UUID(parent), kind))
        from hashlib import sha256
        from ..core.canonical_json import encode
        retry = (sha256(encode([value['route'], request])).hexdigest(), '{"status":"committed"}')
        try:
            store_create_resource(runtime.authority, secret, csrf, runtime.clock(), parent,
                                  kind, identifier, request['display_name'], retry=retry)
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(status='committed', parent_request_id=parent,
            **{kind: {kind + '_id': identifier, 'display_name': normalize_display_name(request['display_name']), 'status': 'active'}}))
    if value['route'] == 'oauth-clients':
        # #2645: the current deployment operator provisions a static client; a
        # fresh installation has no imported system operator for the native route.
        if type(request) is not dict or set(request) != {'client_kind', 'redirect_uris', 'scope'}:
            raise ControlError('control_input')
        oauth = getattr(runtime.native, 'oauth', None)
        if oauth is None:
            return await response(send, 503, {'error': 'auth_runtime_adapter'})
        from ..core.auth_oauth import store_human_register_client
        try:
            result = store_human_register_client(runtime.authority, secret, csrf, runtime.clock(), parent, oauth.policy,
                                                 request['client_kind'], request['redirect_uris'], request['scope'])
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(result, parent_request_id=parent))
    if value['route'] == 'oauth-dcr':
        # #2655: the session tenant's hosted DCR profile; the tenant is never taken from the request.
        oauth = getattr(runtime.native, 'oauth', None)
        if oauth is None:
            return await response(send, 503, {'error': 'auth_runtime_adapter'})
        from ..core.auth_oauth import store_set_dcr_profile
        try:
            result = store_set_dcr_profile(runtime.authority, secret, csrf, runtime.clock(), parent, oauth.policy,
                                           identity.tenant_id, request, retry=(request_digest, '{"status":"committed"}'))
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(result, parent_request_id=parent))
    if value['route'] == 'deployment-grants':
        if (type(request) is not dict or set(request) != {'target_kind', 'target_id', 'purpose'}
                or request['target_kind'] != 'user' or type(request['target_id']) is not str
                or type(request['purpose']) is not str or not request['purpose'].strip()):
            raise ControlError('control_input')
        try:
            grant_id = store_operator_grant(runtime.authority, secret, csrf, runtime.clock(), parent,
                                            request['target_id'], operation='create',
                                            retry=(request_digest, '{"status":"committed"}'))
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(status='committed', parent_request_id=parent,
            deployment_grant=dict(deployment_grant_id=grant_id, target_kind='user',
                                  target_id=request['target_id'], capability='deployment_operator', status='active')))
    if value['route'] == 'members':
        if (type(request) is not dict or set(request) != {'group_id', 'member_kind', 'member_id',
                'expected_association_revision', 'purpose'} or request['member_kind'] != 'user'
                or request['expected_association_revision'] is not None or type(request['purpose']) is not str
                or not request['purpose'].strip()):
            raise ControlError('control_input')
        from hashlib import sha256
        from ..core.canonical_json import encode
        retry = (sha256(encode([value['route'], request])).hexdigest(), '{"status":"committed"}')
        try:
            membership = store_group_member(runtime.authority, secret, csrf, runtime.clock(), parent,
                                            request['group_id'], request['member_id'], retry=retry)
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(status='committed', parent_request_id=parent,
            membership=dict(membership_id=membership, group_id=request['group_id'], member_kind='user',
                            member_id=request['member_id'], status='active')))
    if value['route'] == 'space-settings':
        # ACCESS-6b (#2196): a current operator, without a grant on the space.
        from ..core.auth_operator_settings import store_operator_space_settings
        try:
            result = store_operator_space_settings(runtime.authority, secret, csrf, runtime.clock(), parent, request,
                                                   retry_digest=request_digest)
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, dict(result, parent_request_id=parent))
    if value['route'] == 'reductions' and type(request) is dict:
        tag = request.get('tag')
        try:
            if tag in ('tenant_member_add', 'tenant_member_remove'):
                from ..core.auth_user import store_tenant_member, tenant_member_action
                store_tenant_member(runtime.authority, secret, csrf, runtime.clock(), parent,
                    **tenant_member_action(request), retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'group_delete' and set(request) == {'tag', 'group_id'}:
                from hashlib import sha256
                from ..core.canonical_json import encode
                from ..core.auth_native import store_delete_group
                retry = (sha256(encode([value['route'], request])).hexdigest(), '{"status":"committed"}')
                store_delete_group(runtime.authority, secret, csrf, runtime.clock(), parent, request['group_id'], retry=retry)
            elif tag == 'user_email_set' and set(request) == {'tag', 'user_id', 'email', 'expected_revision'}:
                from hashlib import sha256
                from ..core.canonical_json import encode
                from ..core.auth_email import store_human_email
                retry = (sha256(encode([value['route'], request])).hexdigest(), '{"status":"committed"}')
                store_human_email(runtime.authority, secret, csrf, runtime.clock(), parent, request['user_id'],
                                  request['email'], request['expected_revision'], retry=retry)
            elif tag == 'user_display_name_set' and set(request) == {'tag', 'user_id', 'display_name', 'expected_revision'}:
                from ..core.auth_user import store_human_display_name
                store_human_display_name(runtime.authority, secret, csrf, runtime.clock(), parent,
                    request['user_id'], request['display_name'], request['expected_revision'],
                    retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'user_merge' and set(request) == {'tag', 'user_id', 'into_user_id', 'expected_revision',
                                                          'expected_into_user_id'}:
                from ..core.auth_user import store_merge_user
                store_merge_user(runtime.authority, secret, csrf, runtime.clock(), parent, request['user_id'],
                                 request['into_user_id'], request['expected_revision'], request['expected_into_user_id'],
                                 retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'principal_reduce' and set(request) == {'tag', 'principal_kind', 'principal_id', 'terminal_status'}:
                if request['terminal_status'] not in ('suspended', 'deleted'):
                    raise ControlError('control_input')
                from ..core.auth_user import store_suspend_principal
                store_suspend_principal(runtime.authority, secret, csrf, runtime.clock(), parent,
                                        request['principal_kind'], request['principal_id'], terminal_status=request['terminal_status'],
                                        retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'association_change' and set(request) == {'tag', 'agent_id', 'expected_association_revision', 'new_kind', 'new_principal_id'}:
                if request['new_kind'] != 'user':
                    raise ControlError('control_input')
                from ..core.auth_native import store_association_change
                store_association_change(runtime.authority, secret, csrf, runtime.clock(), parent, request['agent_id'],
                    request['expected_association_revision'], request['new_principal_id'], retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'resource_reassign' and set(request) == {'tag', 'resource_kind', 'resource_id', 'successor_grants'}:
                from ..core.auth_native import store_resource_reassign
                store_resource_reassign(runtime.authority, secret, csrf, runtime.clock(), parent, request['resource_kind'],
                    request['resource_id'], request['successor_grants'], retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'client_disable' and set(request) == {'tag', 'client_id'}:
                from ..core.auth_oauth import store_disable_client
                store_disable_client(runtime.authority, secret, csrf, runtime.clock(), parent, request['client_id'],
                                     retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'connection_disable' and set(request) == {'tag', 'connection_kind', 'connection_id'}:
                if request['connection_kind'] != 'oidc':
                    raise ControlError('control_input')
                from ..core.auth_oidc_flows import store_disable_connection
                store_disable_connection(runtime.authority, secret, csrf, runtime.clock(), parent, request['connection_id'],
                                         retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'record_revoke' and set(request) == {'tag', 'record_kind', 'record_id'}:
                if request['record_kind'] == 'session':
                    from ..core.auth_browser import store_revoke_session
                    store_revoke_session(runtime.authority, secret, csrf, runtime.clock(), parent, request['record_id'],
                                         retry=(request_digest, '{"status":"committed"}'))
                elif request['record_kind'] == 'credential':
                    credential = (await offload_read(runtime.authority, runtime.authority.read, identity.tenant_id, lambda q: q.get('credentials', (request['record_id'],))))
                    if credential is not None and credential['kind'] == 'oauth':
                        from ..core.auth_oauth import store_human_revoke_oauth
                        store_human_revoke_oauth(runtime.authority, secret, csrf, runtime.clock(), parent,
                                                 'credential', request['record_id'], retry=(request_digest, '{"status":"committed"}'))
                    else:
                        store_revoke_credential(runtime.authority, secret, csrf, runtime.clock(), parent, request['record_id'],
                                                retry=(request_digest, '{"status":"committed"}'))
                elif request['record_kind'] == 'oauth_grant':
                    from ..core.auth_oauth import store_human_revoke_oauth
                    store_human_revoke_oauth(runtime.authority, secret, csrf, runtime.clock(), parent,
                                             'oauth_grant', request['record_id'], retry=(request_digest, '{"status":"committed"}'))
                else:
                    raise ControlError('control_input')
            elif (tag == 'grant_remove' and set(request) in ({'tag', 'grant_kind', 'grant_id'}, {'tag', 'grant_kind', 'grant_id', 'expected'})
                    and request['grant_kind'] == 'resource'):
                from hashlib import sha256
                from ..core.canonical_json import encode
                if 'expected' in request:
                    # The grant the operator saw (#2301). A revoked grant regranted
                    # later reuses its row and ID, so the reloaded row may be a
                    # replacement; the store refuses unless the active row still
                    # matches these values.
                    seen = request['expected']
                    if (type(request['grant_id']) is not str or type(seen) is not dict
                            or set(seen) != {'recipient_kind', 'recipient_id', 'resource_kind', 'resource_id', 'actions'}
                            or seen['recipient_kind'] not in ('user', 'agent', 'group') or type(seen['recipient_id']) is not str
                            or seen['resource_kind'] not in ('space', 'project') or type(seen['resource_id']) is not str
                            or type(seen['actions']) is not list or not all(type(action) is str for action in seen['actions'])):
                        raise ControlError('control_input')
                    level = _GRANT_LEVELS.get(tuple(sorted(seen['actions'])))
                    if level is None:
                        raise ControlError('control_input')
                    grant = dict(grant_id=request['grant_id'], subject_kind=seen['recipient_kind'], subject_id=seen['recipient_id'],
                                 scope_kind=seen['resource_kind'], scope_id=seen['resource_id'], level=level)
                else:
                    grant = (await offload_read(runtime.authority, runtime.authority.read, identity.tenant_id, lambda q: q.get('grants', (request['grant_id'],))))
                if grant is None or grant['scope_kind'] not in ('space', 'project'):
                    raise ControlError('control_authority')
                store_space_grant(runtime.authority, secret, csrf, runtime.clock(), parent, grant['grant_id'],
                    grant['subject_kind'], grant['subject_id'], grant['scope_id'], grant['level'],
                    operation='remove', scope_kind=grant['scope_kind'],
                    retry=sha256(encode([value['route'], request])).hexdigest())
            elif tag == 'grant_remove' and set(request) == {'tag', 'grant_kind', 'grant_id'} and request['grant_kind'] == 'deployment':
                store_operator_grant(runtime.authority, secret, csrf, runtime.clock(), parent,
                                     request['grant_id'], operation='remove', retry=(request_digest, '{"status":"committed"}'))
            elif tag == 'membership_remove' and set(request) == {'tag', 'membership_id'}:
                from hashlib import sha256
                from ..core.canonical_json import encode
                from ..core.auth_native import store_remove_group_member
                retry = (sha256(encode([value['route'], request])).hexdigest(), '{"status":"committed"}')
                store_remove_group_member(runtime.authority, secret, csrf, runtime.clock(), parent,
                                          request['membership_id'], retry=retry)
            elif tag == 'space_project_rebind' and set(request) in (
                    {'tag', 'space_id', 'expected_binding_id', 'new_project_id'},
                    {'tag', 'space_id', 'expected_binding_id', 'new_project_id', 'space_incarnation'}):
                from hashlib import sha256
                from hivemind_authority.protocol import canonical_utc
                from ..core.canonical_json import encode
                incarnation = request.get('space_incarnation')
                if 'space_incarnation' in request and (type(incarnation) is not str or not canonical_utc(incarnation)):
                    raise ControlError('control_input')
                new_id = None if request['new_project_id'] is None else str(uuid5(UUID(parent), 'binding'))
                retry = (sha256(encode([value['route'], request])).hexdigest(), '{"status":"committed"}')
                store_project_rebind(runtime.authority, secret, csrf, runtime.clock(), parent, request['space_id'],
                                     request['expected_binding_id'], request['new_project_id'], new_id, retry=retry,
                                     space_incarnation=incarnation)
            else:
                raise ControlError('control_input')
        except RuntimeRefusal:
            raise ControlError('control_authority') from None
        return await response(send, 200, {'status': 'committed', 'parent_request_id': parent})
    if value['route'] != 'grants':
        raise ControlError('control_input')
    required = {'recipient_kind', 'recipient_id', 'resource', 'purpose'}
    if type(request) is not dict or set(request) not in (required, required | {'space_incarnation'}):
        raise ControlError('control_input')
    resource = request['resource']
    if (type(resource) is not dict or set(resource) != {'resource_kind', 'resource_id', 'actions'}
            or resource['resource_kind'] not in ('space', 'project') or type(resource['actions']) is not list
            or type(request['purpose']) is not str or not request['purpose'].strip()):
        raise ControlError('control_input')
    level = _GRANT_LEVELS.get(tuple(sorted(resource['actions'])))
    if level is None:
        raise ControlError('control_input')
    incarnation = request.get('space_incarnation')
    if 'space_incarnation' in request:
        from hivemind_authority.protocol import canonical_utc
        if type(incarnation) is not str or not canonical_utc(incarnation) or resource['resource_kind'] != 'space':
            raise ControlError('control_input')
    grant_id = str(uuid5(UUID(parent), 'grant'))
    from hashlib import sha256
    from ..core.canonical_json import encode
    request_digest = sha256(encode([value['route'], request])).hexdigest()
    try:
        grant_id = store_space_grant(runtime.authority, secret, csrf, runtime.clock(), parent, grant_id,
                                     request['recipient_kind'], request['recipient_id'], resource['resource_id'], level,
                                     scope_kind=resource['resource_kind'], retry=request_digest, space_incarnation=incarnation)
    except RuntimeRefusal:
        raise ControlError('control_authority') from None
    return await response(send, 200, dict(status='committed', parent_request_id=parent,
        grant=dict(grant_id=grant_id, recipient_kind=request['recipient_kind'], recipient_id=request['recipient_id'],
                   resource_kind=resource['resource_kind'], resource_id=resource['resource_id'], actions=sorted(resource['actions']))))


def issue_portal_credential(runtime, secret, csrf, session, parent, agent_id, identifier, expires, digest, *,
                            operator_only=False, expires_in_days=None, description=None):
    from datetime import timedelta
    from hivemind_authority.protocol import canonical_utc
    from hivemind_identity._directory_validation import utc
    from ..core.auth_native import store_issue_credential
    if not canonical_utc(expires):
        raise ControlError('control_input')
    now = runtime.clock()
    if expires is None and expires_in_days is None:
        expires = min(utc(session['expires_at']), utc(now) + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    return store_issue_credential(runtime.authority, secret, csrf, now, parent, agent_id, identifier, expires,
                                  retry=digest, operator_only=operator_only, expires_in_days=expires_in_days,
                                  description=description)


async def redirect_flow(send, result, selected, *, json_redirect=False, target=None, step_up=False):
    # Every fresh login sets or clears the consent return target (#1264), so an
    # older consent attempt can never hijack where another login lands.
    returned = (RETURN + '=' + encode_return(target) + '; Max-Age=300' if target is not None
                else RETURN + '=; Max-Age=0')
    body = {'redirect': result['redirect']} if json_redirect else {}
    if step_up:
        body['flow_id'] = result['transaction_id']
    return await response(send, 200 if json_redirect else 303, body, [
        (b'location', result['redirect'].encode()),
        (b'set-cookie', (FLOW_COOKIE + '=' + result['browser']
            + '; Secure; HttpOnly; SameSite=Lax; Path=/; Max-Age=300').encode()),
        (b'set-cookie', (returned + '; Secure; HttpOnly; SameSite=Lax; Path=/').encode()),
    ])


def has_cookie(scope, name):
    """Whether the request names ``name``; any malformed value is still validated."""
    prefix = name.encode() + b"="
    return any(k == b"cookie" and prefix in v for k, v in scope.get("headers", ()))


class BrowserRouter:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith(PREFIX):
            return await self.app(scope, receive, send)
        path = scope.get("path")
        if not public_browser(scope):
            return await response(send, 404, {"error": "auth_runtime_route"})
        get = path in (PREFIX + "/providers", PREFIX + "/first-operator", PREFIX + "/session", PREFIX + '/access', PREFIX + '/space-setup',
                       PREFIX + '/access/agent-space', PREFIX + '/operations', PREFIX + '/oauth-clients') or (
            path in (PREFIX + '/tenants', PREFIX + '/tenant', PREFIX + '/claude-auto-connect') and scope.get('method') == 'GET')
        if scope.get("method") != ("GET" if get else "POST"):
            return await response(send, 405, {"error": "auth_runtime_route"})
        from ..core.auth_runtime import get_auth_runtime

        runtime = get_auth_runtime()
        if runtime is None or runtime.state != "ready":
            return await response(send, 503, {"error": "auth_runtime_state"})
        try:
            expected = origin(scope, required=not get)
            if path in LOCAL_ROUTES:
                if not local_sign_in_available(runtime):
                    return await response(send, 503, {'error': 'auth_runtime_adapter'})
                from .local_credentials import handle
                return await handle(runtime, scope, receive, send)
            if path == PREFIX + '/access/space':
                return await store_space_access_view(runtime, scope, receive, send)
            if path == PREFIX + '/access/agent-space':
                from ..core.auth_portal import owned_agent_space_notes
                from ..core.live import MAX_LIVE_READ_LIMIT
                from ..core.space import SPACE_ID_REGEX

                raw = scope.get('query_string', b'')
                try:
                    if len(raw) > 512:
                        raise ValueError
                    fields = parse_qsl(raw.decode('ascii'), strict_parsing=True, keep_blank_values=True, errors='strict')
                    params = dict(fields)
                    required = {'agent', 'space', 'limit'}
                    if len(fields) != len(params) or set(params) not in (required, required | {'offset'}):
                        raise ValueError
                    agent = canonical_uuid(params['agent'])
                    space, size = params['space'], params['limit']
                    if not SPACE_ID_REGEX.fullmatch(space) or not (size.isascii() and size.isdecimal() and len(size) <= 3):
                        raise ValueError
                    raw_offset = params.get('offset', '0')
                    if not (raw_offset.isascii() and raw_offset.isdecimal() and len(raw_offset) <= 9):
                        raise ValueError
                    limit, offset = int(size), int(raw_offset)
                    if limit > MAX_LIVE_READ_LIMIT or (limit == 0 and offset):
                        raise ValueError
                except (ValueError, IdentityValidationError):
                    raise ControlError('control_input') from None
                try:
                    result = await owned_agent_space_notes(runtime, cookie(scope, COOKIE), agent, space, limit, offset)
                except RuntimeRefusal:
                    raise ControlError('control_authority') from None
                return await response(send, 200, result)
            if path == PREFIX + '/space-setup':
                from urllib.parse import parse_qs
                from ..core.auth_portal import space_setup_options
                from ..core.space import SPACE_ID_REGEX
                raw = scope.get('query_string', b'')
                if len(raw) > 1024:
                    raise ControlError('control_input')
                parameters = parse_qs(raw.decode('ascii'), strict_parsing=True, keep_blank_values=True, errors='strict')
                if not parameters:
                    # #3314: the create-space wizard reads its agent inventory before any
                    # space id exists; the space-less answer keeps the same shape.
                    query, space_id = None, None
                elif set(parameters) == {'q'} and len(parameters['q']) == 1 and 2 <= len(parameters['q'][0].strip()) <= 100:
                    query, space_id = parameters['q'][0].strip(), None
                elif set(parameters) == {'space'} and len(parameters['space']) == 1 and SPACE_ID_REGEX.fullmatch(parameters['space'][0]):
                    query, space_id = None, parameters['space'][0]
                else:
                    raise ControlError('control_input')
                result = await offload_read(runtime.authority, space_setup_options, runtime, cookie(scope, COOKIE), query, space_id)
                if result.pop('_automatic_space', None) is not None:
                    from ..core.auth_portal import space_automatic_state
                    result['automatic_consolidation'] = await space_automatic_state(space_id)
                return await response(send, 200, result)
            if path == PREFIX + '/operations':
                from ..core.auth_portal import (OPERATION_WINDOWS, OPERATOR_HEALTH_BATCH,
                                                operator_health_batch, operator_memory_overview)
                from ..core.space import SPACE_ID_REGEX
                raw = scope.get('query_string', b'')
                try:
                    if len(raw) > 1024:
                        raise ValueError
                    fields = parse_qsl(raw.decode('ascii'), strict_parsing=True, keep_blank_values=True,
                                       errors='strict', max_num_fields=OPERATOR_HEALTH_BATCH)
                except (ValueError, UnicodeError):
                    raise ControlError('control_input') from None
                try:
                    if len(fields) == 1 and fields[0][0] == 'health_after':
                        after = fields[0][1]
                        if after and not SPACE_ID_REGEX.fullmatch(after):
                            raise ControlError('control_input')
                        result = await operator_health_batch(runtime, cookie(scope, COOKIE), after=after)
                    elif fields and all(k == 'health_space' for k, _ in fields):
                        ids = [v for _, v in fields]
                        if len(set(ids)) != len(ids) or not all(SPACE_ID_REGEX.fullmatch(v) for v in ids):
                            raise ControlError('control_input')
                        result = await operator_health_batch(runtime, cookie(scope, COOKIE), ids)
                    else:
                        params = dict(fields)
                        after = params.get('page_after')
                        window = params.get('window', '7d')
                        if (len(params) != len(fields) or set(params) - {'window', 'page_after'}
                                or window not in OPERATION_WINDOWS or after and (
                                    after.count('~') != 1 or after == '~' or any(
                                        part and not SPACE_ID_REGEX.fullmatch(part) for part in after.split('~')))):
                            raise ControlError('control_input')
                        result = await operator_memory_overview(runtime, cookie(scope, COOKIE), window, after)
                except RuntimeRefusal:
                    raise ControlError('control_authority') from None
                return await response(send, 200, bounded_response('operations', result))
            if path == PREFIX + '/oauth-clients':
                # #2655: the deployment operator's OAuth clients and hosted DCR screen.
                from ..core.auth_oauth import store_oauth_clients_view
                oauth = getattr(runtime.native, 'oauth', None)
                if oauth is None:
                    return await response(send, 503, {'error': 'auth_runtime_adapter'})
                secret = cookie(scope, COOKIE)
                raw, after = scope.get('query_string', b''), None
                if raw:
                    # The single optional parameter: the client after which the next page of clients starts.
                    try:
                        if len(raw) > 256:
                            raise ValueError
                        fields = parse_qsl(raw.decode('ascii'), keep_blank_values=True, strict_parsing=True,
                                           encoding='ascii', errors='strict', max_num_fields=1)
                    except (ValueError, UnicodeError):
                        raise ControlError('control_input') from None
                    if len(fields) != 1 or fields[0][0] != 'clients_after' or not re.fullmatch(r'[!-~]{1,128}', fields[0][1]):
                        raise ControlError('control_input')
                    after = fields[0][1]
                # The whole answer is cut to the read budget (#2655 R1-F2), refusals and client page included.
                budget = response_budget()
                try:
                    result = await offload_read(runtime.authority, runtime.authority.read, None, lambda q: store_oauth_clients_view(
                        q, secret, runtime.clock(), oauth.policy, oauth.refused, clients_after=after, budget=budget,
                        measure=_json_bytes))
                except RuntimeRefusal:
                    raise ControlError('control_authority') from None
                return await response(send, 200, bounded_response('oauth-clients', result))
            if path == PREFIX + '/access':
                from ..core.auth_portal import fit_inventory, grants_page, store_inventory
                from ..core.auth_oidc_flows import _store_call
                name, value = _access_query(scope) or (None, None)
                oauth = getattr(runtime.native, 'oauth', None)
                policy = None if oauth is None else oauth.policy
                result = await _store_call(runtime.authority, store_inventory, runtime.authority, cookie(scope, COOKIE), runtime.clock(),
                                         issuer=None if policy is None else policy.issuer,
                                         audience=None if policy is None else policy.resource, runtime=runtime,
                                         grants_only=name == 'grants_after',
                                         agent_rights=value if name == 'agent_rights' else None)
                if name == 'grants_after':
                    # A following grant page (#3290) is cut to the budget by construction: it is not an incident.
                    return await response(send, 200, grants_page(result['grants'], value, response_budget()))
                if name == 'agent_rights':
                    # One agent's derived rights, for a reader whose inventory came without them (#3290).
                    if result['effective_rights'] is None:
                        raise ControlError('control_authority')
                    return await response(send, 200, bounded_response('access', result))
                return await response(send, 200, bounded_response('access', result, fit_inventory))
            if scope.get("query_string"):
                raise ControlError("control_input")
            if path == PREFIX + '/providers':
                from ..core.auth_oidc_flows import _store_call
                mapping = getattr(runtime, 'oidc_connections', None)
                if mapping is None:
                    return await response(send, 503, {'error': 'auth_runtime_adapter'})
                rows = await _store_call(runtime.authority, runtime.authority.read, None, lambda q: q.scan('oidc_connections'))
                providers = [dict(connection_id=row['connection_id'], issuer=row['issuer']) if connection is not None
                             else dict(connection_id=row['connection_id'], issuer=row['issuer'], available=False)
                             for row, connection in provider_connections(rows, mapping, expected)]
                return await response(send, 200, {'providers': providers})
            if path == PREFIX + '/first-operator':
                # One anonymous fact for the first-operator page (#3323), a hint and not a control: the installation
                # capability's own routes are unchanged. No count, identity or time is ever returned.
                from ..core.auth_oidc_flows import _store_call
                from ..core.auth_policy import store_first_operator_open
                return await response(send, 200, {'open': await _store_call(runtime.authority, runtime.authority.read, None, store_first_operator_open)})
            if path == PREFIX + '/login':
                human = runtime.native.human
                if human is None:
                    raise ControlError('control_state')
                data = bytearray()
                while True:
                    message = await receive()
                    if message['type'] != 'http.request':
                        raise ControlError('control_input')
                    data.extend(message.get('body', b''))
                    if len(data) > 4 * MAX_RETURN:
                        raise ControlError('control_input')
                    if not message.get('more_body', False):
                        break
                content_type = header(scope, b'content-type', required=True)
                if content_type == b'application/json':
                    value = _decode_registry_document(bytes(data))
                elif content_type == b'application/x-www-form-urlencoded':
                    pairs = parse_qsl(data.decode('ascii'), keep_blank_values=True, strict_parsing=True)
                    value = dict(pairs)
                    if len(pairs) != len(value):
                        raise ControlError('control_input')
                else:
                    raise ControlError('control_input')
                if (type(value) is not dict or not {'connection_id'} <= set(value) <= {'connection_id', 'return_to'}
                        or type(value['connection_id']) is not str or not 1 <= len(value['connection_id']) <= 128):
                    raise ControlError('control_input')
                target = return_target(value['return_to']) if 'return_to' in value else None
                if 'return_to' in value and target is None:
                    raise ControlError('control_input')
                selected = getattr(runtime, 'oidc_connections', {}).get(value['connection_id'])
                if selected is None or not selected.client.redirect_uri.startswith(expected + '/'):
                    raise ControlError('control_input')
                from ..core.auth_oidc_flows import store_flow_begin, store_flow_owned
                confirmation = cookie(scope, COOKIE, required=False)
                result = await store_flow_owned(human, store_flow_begin(human, value['connection_id'], confirmation_cookie=confirmation))
                return await redirect_flow(send, result, selected, json_redirect=content_type == b'application/json', target=target)
            if path == PREFIX + '/personal-space':
                data = bytearray()
                while True:
                    message = await receive()
                    if message['type'] != 'http.request':
                        raise ControlError('control_input')
                    data.extend(message.get('body', b''))
                    if len(data) > 8192:
                        raise ControlError('control_input')
                    if not message.get('more_body', False):
                        break
                if header(scope, b'content-type', required=True) != b'application/json' or _decode_registry_document(bytes(data)) != {}:
                    raise ControlError('control_input')
                secret = cookie(scope, COOKIE)
                csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
                from ..core.auth_personal import store_initialize_personal
                from ..core.auth_oidc_flows import store_flow_owned
                human = runtime.native.human
                if human is None:
                    raise ControlError('control_state')
                result = await store_flow_owned(human, store_initialize_personal(runtime, secret, csrf))
                return await response(send, 200, result)
            if path == PREFIX + '/step-up':
                data = bytearray()
                while True:
                    message = await receive()
                    if message['type'] != 'http.request':
                        raise ControlError('control_input')
                    data.extend(message.get('body', b''))
                    if len(data) > 8192:
                        raise ControlError('control_input')
                    if not message.get('more_body', False):
                        break
                if header(scope, b'content-type', required=True) != b'application/json' or _decode_registry_document(bytes(data)) != {}:
                    raise ControlError('control_input')
                secret = cookie(scope, COOKIE)
                csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii')
                from ..core.auth_policy import store_admit
                from ..core.auth_oidc_flows import store_flow_begin, store_flow_owned, _store_call
                def connection_for(q):
                    store_admit(q, 'session', hashed(secret), runtime.clock())
                    return q.resolve('session', hashed(secret))['connection_id']
                connection_id = await _store_call(runtime.authority, runtime.authority.read, None, connection_for)
                selected = getattr(runtime, 'oidc_connections', {}).get(connection_id)
                human = runtime.native.human
                if human is None or selected is None or not selected.client.redirect_uri.startswith(expected + '/'):
                    raise ControlError('control_authority')
                result = await store_flow_owned(human, store_flow_begin(human, connection_id, step_up_cookie=secret, step_up_csrf=csrf))
                return await redirect_flow(send, result, selected, json_redirect=True, step_up=True)
            if (path in
                    {PREFIX + '/rotate', PREFIX + '/activity', PREFIX + '/logout', PREFIX + '/logout-all'}):
                return await store_session_route(runtime, scope, receive, send, path)
            if path == PREFIX + '/session':
                return await store_session_view(runtime, scope, send)
            if path == PREFIX + '/access/actions':
                return await store_portal_action(runtime, scope, receive, send)
            if path == PREFIX + '/tenants':
                return await store_tenant_route(runtime, scope, receive, send)
            if path == PREFIX + '/claude-auto-connect':
                return await store_claude_trust_route(runtime, scope, receive, send)
            if path == PREFIX + '/tenant':
                return await store_tenant_selection(runtime, scope, receive, send)
            # Routes without a store transaction stay unavailable; there is no other path.
            return await response(send, 503, {'error': 'auth_runtime_adapter'})
        except StoreError as error:
            if str(error) == 'input':
                return await response(send, 400, {'error': 'control_input'})
            return await response(send, 503, {'error': 'auth_runtime_state'})
        except (
            ControlError,
            IdentityValidationError,
            RuntimeRefusal,
            SecretRefusal,
            FetchRefusal,
            ValueError,
            UnicodeError,
            TypeError,
            KeyError,
        ) as error:
            if path == PREFIX + '/claude-auto-connect':
                from ..core.auth_stepup import StepUpRequired, REQUIRED
                if isinstance(error, StepUpRequired):
                    return await response(send, 403, {'error': REQUIRED})
                code = str(error)
                if code == 'control_conflict':
                    return await response(send, 409, {'error': code})
                if isinstance(error, (IdentityValidationError, UnicodeError)) or code == 'control_input':
                    return await response(send, 400, {'error': 'control_input'})
                if isinstance(error, (RuntimeRefusal, ControlError)):
                    return await response(send, 403, {'error': 'control_authority'})
            if path == PREFIX + '/tenants':
                from ..core.auth_stepup import StepUpRequired, refusal
                if isinstance(error, StepUpRequired):
                    return await response(send, 403, refusal())
            if path in (PREFIX + '/access', PREFIX + '/access/actions', PREFIX + '/access/agent-space',
                        PREFIX + '/personal-space/content', PREFIX + '/space-setup', PREFIX + '/operations',
                        PREFIX + '/access/space', PREFIX + '/oauth-clients'):
                # A failed read or result projection is not evidence that an
                # admitted operation was refused. Only closed parsing failures
                # may turn a non-ControlError into a definitive input error.
                from ..core.auth_stepup import StepUpRequired, REQUIRED
                if isinstance(error, StepUpRequired):
                    return await response(send, 403, {'error': REQUIRED})
                code = str(error) if isinstance(error, ControlError) else 'control_state'
                if code not in ('control_input', 'control_authority', 'control_epoch', 'control_capacity', 'control_conflict', 'control_state'):
                    code = 'control_state'
                status = 400 if code == 'control_input' else 403 if code == 'control_authority' else 503
                return await response(send, status, {'error': code})
            if path in (PREFIX + '/activity', PREFIX + '/logout-all') and isinstance(error, (ControlError, RuntimeRefusal)):
                code = str(error)
                return await response(send, 403 if code == 'control_authority' else 400 if code == 'control_input' else 503,
                                      {'error': code})
            if isinstance(error, (TypeError, KeyError)):
                raise  # Preserve programming failures outside the finite Portal API.
            return await response(send, 403, {"error": "browser_auth_refused"})
