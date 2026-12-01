"""Independent browser sessions, written only through authority-store transactions."""
from .auth_policy import store_current_operator_grant

from datetime import timedelta
from hashlib import sha256
import hmac
import secrets
from uuid import uuid4

from .control_errors import ControlError

ALWAYS = "%Y-%m-%dT%H:%M:%S.%fZ"
# Historical reader only: retained version-2 challenges carry the bound of the
# retired #1571 standard operator overlay. No new flow issues an overlay (#1592).
OPERATOR_STANDARD_SECONDS = 900
# Login context shapes: version 1 is strict recent IdP authentication (its
# historical meaning), version 2 the #1571 standard profile with its optional
# operator activation. Version 3 (#1592) introduced one
# login, strict or standard, that can never carry an operator activation.
# Version 4 adds the frozen absolute cap (#1660); profile proof semantics stay unchanged.
CONTEXT_FIELDS = {
    1: {"version", "session_seconds", "operator_parent"},
    2: {"version", "profile", "session_seconds", "operator_seconds", "operator_parent", "confirmation_parent"},
    3: {"version", "profile", "session_seconds", "confirmation_parent"},
    4: {"version", "profile", "session_seconds", "absolute_seconds", "confirmation_parent"},
}


def hashed(value):
    return "sha256:" + sha256(value.encode()).hexdigest()


def store_select_tenant(store, cookie, csrf, now, event_id, tenant_id):
    """Rotate a session into an active tenant where its user is a member."""
    from hivemind_authority.protocol import Audit, StoreError
    from .auth_policy import deny, store_admit, RuntimeRefusal
    from .auth_native import _store_audit_refusal
    if any(type(value) is not str or not value for value in (cookie, csrf, tenant_id)):
        deny()
    cookie_hash, csrf_hash = hashed(cookie), hashed(csrf)
    admitted = None

    def check(q):
        nonlocal admitted
        identity = store_admit(q, 'session', cookie_hash, now)
        current = (q if identity.tenant_id is None else q.scoped(identity.tenant_id)).get(
            'browser_sessions', (identity.credential_id,))
        if not hmac.compare_digest(current['csrf_hash'], csrf_hash):
            deny()
        admitted = identity
        target = q.get('tenants', (tenant_id,))
        if (current['updated_at'] > now or target is None or target['status'] != 'active'
                or q.scoped(tenant_id).get('tenant_members', (tenant_id, identity.principal_id)) is None):
            deny()
        return identity, dict(current)

    try:
        identity, current, version = store.read(None, lambda q: (*check(q), q.store_version))
    except RuntimeRefusal as error:
        if admitted is not None:
            _store_audit_refusal(store, now, 'user', admitted.principal_id, 'session', admitted.credential_id,
                                 'browser_tenant_select', 'tenant', tenant_id, error)
        raise
    next_id, next_cookie, next_csrf = str(uuid4()), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    personal_id = 'p_' + uuid4().hex
    audit = Audit(event_id, now, 'user', identity.principal_id, 'session', identity.credential_id,
                  'browser_tenant_select', 'tenant', tenant_id, 'success')
    def select(tx):
        live, row = check(tx)
        if live != identity:
            deny()
        source = tx if identity.tenant_id is None else tx.scoped(identity.tenant_id)
        source.put('browser_sessions', row | {'revoked_at': now, 'updated_at': now})
        scoped = tx.scoped(tenant_id)
        personal = next((s for s in scoped.scan('spaces') if s['kind'] == 'personal'
                         and s['owner_user_id'] == identity.principal_id), None)
        if personal is None:
            scoped.put('spaces', dict(space_id=personal_id, tenant_id=tenant_id, owner_user_id=identity.principal_id,
                kind='personal', status='preparing', created_at=now, status_changed_at=now, retired_at=None))
        scoped.put('browser_sessions', row | dict(session_id=next_id, tenant_id=tenant_id,
            cookie_hash=hashed(next_cookie), csrf_hash=hashed(next_csrf), issued_at=now, updated_at=now,
            revoked_at=None, parent_session_id=identity.credential_id))
        return personal is None or personal['status'] == 'preparing'
    try:
        for attempt in range(3):
            try:
                personal_prepare = store.transact(None, version, audit, select)
                break
            except StoreError as error:
                if str(error) != 'conflict' or attempt == 2:
                    raise
                admitted = None
                live, current, version = store.read(None, lambda q: (*check(q), q.store_version))
                if live != identity:
                    deny()
    except RuntimeRefusal as error:
        if admitted is not None:
            _store_audit_refusal(store, now, 'user', admitted.principal_id, 'session', admitted.credential_id,
                                 'browser_tenant_select', 'tenant', tenant_id, error)
        raise
    return dict(cookie=next_cookie, csrf=next_csrf, expires_at_utc=current['expires_at'],
                old_session_id=identity.credential_id, tenant_id=tenant_id, personal_prepare=personal_prepare)


def store_revoke_session(store, cookie, csrf, now, event_id, session_id, *, retry=None):
    """Revoke a tenant session and its rotation descendants atomically."""
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    if type(session_id) is not str:
        raise ControlError('control_input')

    def revoke(tx, current):
        q = tx.scoped(current['tenant_id'])
        root = q.get('browser_sessions', (session_id,))
        operator = store_current_operator_grant(tx, current)
        if (root is None or not (root['user_id'] == current['user_id']
                                or operator is not None and operator['revoked_at'] is None)):
            deny()
        handles = [tx, *(tx.scoped(t['tenant_id']) for t in tx.scan('tenants'))]
        rows = [(handle, row) for handle in handles for row in handle.scan('browser_sessions')]
        selected = {session_id}
        while True:
            expanded = selected | {row['session_id'] for _, row in rows if row['parent_session_id'] in selected}
            if expanded == selected:
                break
            selected = expanded
        targets = [(handle, row) for handle, row in rows if row['session_id'] in selected]
        if any(row['user_id'] != root['user_id'] or row['updated_at'] > now for _, row in targets):
            deny()
        for handle, row in targets:
            if row['revoked_at'] is None:
                handle.put('browser_sessions', dict(row) | {'revoked_at': now, 'updated_at': now})
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'browser_session_revoke',
                                    'session', session_id, revoke, retry=retry)


def store_unrevoked_user_sessions(q, user_id):
    for handle in [q, *(q.scoped(row['tenant_id']) for row in q.scan('tenants'))]:
        for session in handle.scan('browser_sessions'):
            if session['user_id'] == user_id and session['revoked_at'] is None:
                yield handle, session


def store_session_change(store, cookie, csrf, now, event_id, mode, ttl_seconds, *, profile_check=None):
    """Apply a browser session transition to a coherent authority-store view."""
    from datetime import datetime
    from hivemind_authority.protocol import Audit, StoreError, canonical_utc
    from .auth_policy import deny, RuntimeRefusal
    from .auth_native import _store_audit_refusal

    if (type(cookie) is not str or type(csrf) is not str or now is None or not canonical_utc(now)
            or mode not in ('logout', 'logout-all', 'renew', 'rotate') or type(ttl_seconds) is not int or ttl_seconds <= 0):
        deny()
    cookie_hash, csrf_hash = hashed(cookie), hashed(csrf)
    admitted = None

    def check(q, session):
        current = q.get('browser_sessions', (session['session_id'],))
        user = q.get('users', (session['user_id'],))
        if (current is None or user is None or user['status'] != 'active'
                or current['user_id'] != session['user_id']
                or current['cookie_hash'] != cookie_hash or not hmac.compare_digest(current['csrf_hash'], csrf_hash)
                or current['revoked_at'] is not None or not current['issued_at'] <= now < current['expires_at']
                or current['updated_at'] > now
                or mode == 'renew' and current['auth_profile'] == 'standard'
                   and (profile_check is None or not profile_check(current))
                or now >= current['original_not_after']):
            deny()
        return current

    def locate(q):
        nonlocal admitted
        from .auth_policy import store_admit
        identity = store_admit(q, 'session', cookie_hash, now)
        tenant = identity.tenant_id
        session = (q if tenant is None else q.scoped(tenant)).get('browser_sessions', (identity.credential_id,))
        if session is not None and hmac.compare_digest(session['csrf_hash'], csrf_hash):
            admitted = identity
        current = check(q if tenant is None else q.scoped(tenant), session)
        return dict(current), q.store_version

    try:
        session, version = store.read(None, locate)
    except RuntimeRefusal as error:
        if admitted is not None:
            _store_audit_refusal(store, now, 'user', admitted.principal_id, 'session', admitted.credential_id,
                'browser_revoke_all' if mode == 'logout-all' else 'browser_' + mode,
                'user' if mode == 'logout-all' else 'session',
                admitted.principal_id if mode == 'logout-all' else admitted.credential_id, error)
        raise
    end = min(datetime.fromisoformat(now) + timedelta(seconds=ttl_seconds),
              datetime.fromisoformat(session['original_not_after']))
    end_text = end.strftime(ALWAYS)
    if mode == 'renew' and ((datetime.fromisoformat(now) - datetime.fromisoformat(session['updated_at']))
                            < timedelta(seconds=min(21600, ttl_seconds / 4)) or end_text <= session['expires_at']):
        return dict(cookie=cookie, csrf=csrf, expires_at_utc=session['expires_at'])
    new_cookie, new_csrf = ((secrets.token_urlsafe(32), secrets.token_urlsafe(32)) if mode == 'rotate' else (None, None))
    successor = str(uuid4()) if mode == 'rotate' else None
    audit = Audit(event_id, now, 'user', session['user_id'], 'session', session['session_id'],
                  'browser_revoke_all' if mode == 'logout-all' else 'browser_' + mode,
                  'user' if mode == 'logout-all' else 'session',
                  session['user_id'] if mode == 'logout-all' else session['session_id'], 'success')

    def transition(q):
        current, _ = locate(q)
        if current['session_id'] != session['session_id']:
            deny()
        scoped = q if session['tenant_id'] is None else q.scoped(session['tenant_id'])
        if mode == 'logout-all':
            for handle, candidate in store_unrevoked_user_sessions(q, current['user_id']):
                if candidate['updated_at'] > now:
                    deny()
                handle.put('browser_sessions', dict(candidate) | {'revoked_at': now, 'updated_at': now})
            return
        if mode == 'renew':
            scoped.put('browser_sessions', dict(current) | {'expires_at': end_text, 'updated_at': now})
        else:
            scoped.put('browser_sessions', dict(current) | {'revoked_at': now, 'updated_at': now})
            if mode == 'rotate':
                scoped.put('browser_sessions', dict(current) | {'session_id': successor, 'cookie_hash': hashed(new_cookie),
                    'csrf_hash': hashed(new_csrf), 'issued_at': now, 'updated_at': now, 'revoked_at': None,
                    'parent_session_id': current['session_id']})

    try:
        for attempt in range(3):
            try:
                store.transact(None, version, audit, transition)
                break
            except StoreError as error:
                if str(error) != 'conflict' or attempt == 2:
                    raise
                admitted = None
                current, version = store.read(None, locate)
                if current['session_id'] != session['session_id']:
                    deny()
                if mode == 'renew' and (
                        datetime.fromisoformat(now) - datetime.fromisoformat(current['updated_at'])
                        < timedelta(seconds=min(21600, ttl_seconds / 4)) or end_text <= current['expires_at']):
                    return dict(cookie=cookie, csrf=csrf, expires_at_utc=current['expires_at'])
    except RuntimeRefusal as error:
        if admitted is not None:
            _store_audit_refusal(store, now, 'user', admitted.principal_id, 'session', admitted.credential_id,
                audit.action, audit.target_kind, audit.target_id, error)
        raise
    if mode == 'renew':
        return dict(cookie=cookie, csrf=csrf, expires_at_utc=end_text)
    if mode == 'rotate':
        return dict(cookie=new_cookie, csrf=new_csrf, expires_at_utc=session['expires_at'])
    return {}


def epoch_utc(value):
    from datetime import datetime, timezone

    return datetime.fromtimestamp(value, timezone.utc).strftime(ALWAYS)


def current_profile(runtime, connection_id):
    """Current policy only; retained evidence keeps the profile it was issued under."""
    return "standard" if connection_id in runtime.standard_sso_connections else "strict"


def context_profile(context):
    validate_login_context(context)
    if context["version"] in (3, 4):
        return context["profile"]
    return "standard" if context["version"] == 2 else "strict"


def authorization_parameters(context):
    """A new verified exchange keeps the chosen profile’s authentication contract."""
    if context is None or context_profile(context) == "standard":
        return {}
    return {"prompt": "login", "max_age": 0}


def store_evidence_current(runtime, session):
    """Standard evidence stops satisfying a provider switched to strict."""
    profile = session['auth_profile']
    return (profile == 'local' or profile == 'strict' or profile == 'standard'
            and current_profile(runtime, session['connection_id']) == 'standard')


def store_session_capacity(q, user_id, now, per_user, total):
    """Reclaim only the same user's oldest live session when a limit is full."""
    if type(per_user) is not int or type(total) is not int or min(per_user, total) <= 0:
        raise ControlError('control_input')
    scopes = [q, *(q.scoped(t['tenant_id']) for t in q.scan('tenants'))]
    live = [(scope, dict(row)) for scope in scopes for row in scope.scan('browser_sessions')
            if row['revoked_at'] is None and row['issued_at'] <= now < row['expires_at']]
    own = [(scope, row) for scope, row in live if row['user_id'] == user_id]
    if len(live) < total and len(own) < per_user:
        return
    if not own:
        raise ControlError('control_capacity')
    scope, row = min(own, key=lambda item: (item[1]['updated_at'], item[1]['issued_at'], item[1]['session_id']))
    scope.put('browser_sessions', row | {'revoked_at': now, 'updated_at': now})


    # Ordinary browser logout does not revoke agent or OAuth-family credentials.
    # The browser has no refresh bearer; consumed callbacks and rotated/revoked
    # cookies cannot reconnect it. Security revocation uses the fenced reducer.


def validate_login_context(context):
    from hivemind_identity.values import canonical_uuid

    if (
        type(context) is not dict
        or type(context.get("version")) is not int
        or set(context) != CONTEXT_FIELDS.get(context["version"])
        or type(context["session_seconds"]) is not int
        or not 300 <= context["session_seconds"] <= (31536000 if context["version"] == 4 else 86400)
        or context["version"] == 4 and (type(context["absolute_seconds"]) is not int
            or not context["session_seconds"] <= context["absolute_seconds"] <= 31536000)
        or context["version"] == 2 and (
            context["profile"] != "standard"
            or type(context["operator_seconds"]) is not int
            or not 60 <= context["operator_seconds"] <= OPERATOR_STANDARD_SECONDS)
        or context["version"] in (3, 4) and context["profile"] not in ("strict", "standard")
    ):
        raise ControlError("control_input")
    parents = [context.get("operator_parent"), context.get("confirmation_parent")]
    if all(p is not None for p in parents):
        raise ControlError("control_input")  # Operator activation or reconfirmation, never both.
    for parent in parents:
        if parent is None:
            continue
        if type(parent) is not dict or set(parent) != {
            "session_id",
            "user_id",
            "binding_id",
            "subject",
            "issuer",
        }:
            raise ControlError("control_input")
        for name in ("session_id", "user_id", "binding_id"):
            canonical_uuid(parent[name])
        if any(
            type(parent[n]) is not str or not parent[n] for n in ("issuer", "subject")
        ):
            raise ControlError("control_input")
