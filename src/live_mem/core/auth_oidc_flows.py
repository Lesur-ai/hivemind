"""Bounded, disposable pre-authentication evidence; never registry authority."""
from .auth_policy import store_current_operator_grant
from hivemind_inference.selective_maintenance import spawn_owned

import os
import fcntl
from threading import RLock
from uuid import UUID, uuid4, uuid5
from dataclasses import asdict
from hashlib import sha256
from datetime import timedelta
from calendar import timegm
import secrets

from hivemind_identity._directory_validation import utc, text
from .auth_oidc_secrets import PrivateOidcStore, SecretRefusal, no_symlinks, encoded
from .auth_oidc_verifier import OidcVerifier, decode_oidc
from .control_errors import ControlError

MAX_FLOWS = 32
# Concurrent provider round trips being prepared (formerly auth_human.MAX_BEGIN_TASKS).
MAX_BEGIN_TASKS = 4


def identifier(transaction, role):
    """Stable private-record identifier of one flow transaction role."""
    return str(uuid5(UUID(transaction), "auth17:" + role))


class TenantMembershipRequired(ControlError):
    """An authenticated active user needs an operator-assigned membership."""

    def __init__(self):
        super().__init__('control_authority')










def _check_store_sealed(content, digest, state, browser, nonce, verifier, issuer, connection_id, redirect_uri):
    from .auth_oidc_transport import FetchRefusal
    from .auth_browser import validate_login_context
    from .auth_policy import deny
    if type(content) is not bytes or sha256(content).hexdigest() != digest:
        deny()
    try:
        sealed = decode_oidc(content, 1024 * 1024)
    except FetchRefusal:
        deny()
    if (any(sealed.get(key) != value for key, value in
            (('state', state), ('browser', browser), ('nonce', nonce), ('verifier', verifier)))
            or type(sealed.get('connection')) is not dict or sealed['connection'].get('issuer') != issuer
            or sealed['connection'].get('oidc_connection_id') != connection_id
            or type(sealed['connection'].get('client')) is not dict
            or sealed['connection']['client'].get('redirect_uri') != redirect_uri
            or type(sealed['connection']['client'].get('client_id')) is not str):
        deny()
    context = sealed.get('login_context')
    try:
        validate_login_context(context)
    except (ControlError, ValueError, TypeError, KeyError):
        deny()
    if context['version'] != 4 or context['confirmation_parent'] is not None and context['profile'] != 'standard':
        deny()
    return sealed['connection']['client']['client_id'], context


def store_begin_oidc_challenge(store, now, event_id, challenge_id, connection_id, state, browser, nonce, verifier,
                               sealed_ref, sealed_sha256, issuer, redirect_uri, expires_at, *, sealed_content):
    """Record hashes and a sealed private flow reference after provider validation."""
    import re
    from hivemind_authority.protocol import Audit, canonical_utc
    from .auth_browser import hashed
    from .auth_policy import deny
    if (any(type(x) is not str or not x or len(x) > 4096 for x in
            (challenge_id, connection_id, state, browser, nonce, verifier, sealed_ref, issuer, redirect_uri))
            or type(sealed_sha256) is not str or not re.fullmatch('[a-f0-9]{64}', sealed_sha256)
            or now is None or expires_at is None or not canonical_utc(now) or not canonical_utc(expires_at)
            or not utc(now) < utc(expires_at) <= utc(now) + timedelta(minutes=5)):
        deny()
    client_id, _ = _check_store_sealed(sealed_content, sealed_sha256, state, browser, nonce, verifier, issuer, connection_id, redirect_uri)
    def validate(q):
        connection = q.get('oidc_connections', (connection_id,))
        if (connection is None or connection['status'] != 'active' or connection['issuer'] != issuer or connection['client_id'] != client_id
                or q.resolve('oidc_challenge', hashed(state)) is not None):
            deny()
        return q.store_version
    version = store.read(None, validate)
    audit = Audit(event_id, now, 'system', connection_id, 'oidc_connection', connection_id,
                  'oidc_challenge_begin', 'oidc_challenge', challenge_id, 'success')
    def begin(tx):
        validate(tx)
        tx.put('oidc_challenges', dict(challenge_id=challenge_id, connection_id=connection_id, state_hash=hashed(state),
            nonce_hash=hashed(nonce), browser_hash=hashed(browser), code_verifier_hash=hashed(verifier),
            sealed_ref=sealed_ref, sealed_sha256=sealed_sha256, issuer=issuer, redirect_uri=redirect_uri,
            created_at=now, expires_at=expires_at, consumed_at=None, revoked_at=None, resulting_session_id=None))
    store.transact(None, version, audit, begin)


def store_oidc_bound_signin(store, now, event_id, state, browser, nonce, verifier, redirect_uri, claims, ttl_seconds, **kwargs):
    """Audit an identified verifier-backed refusal after its transaction rolls back."""
    from .auth_native import _store_audit_refusal
    from .auth_policy import RuntimeRefusal
    admitted = []
    try:
        return _store_oidc_bound_signin(store, now, event_id, state, browser, nonce, verifier, redirect_uri,
                                        claims, ttl_seconds, _admitted=admitted, **kwargs)
    except (RuntimeRefusal, ControlError) as error:
        if admitted:
            user_id, challenge_id = admitted[0]
            _store_audit_refusal(store, now, 'user', user_id, 'oidc_challenge', challenge_id,
                                 'browser_login', 'user', user_id, error)
        raise


def _store_oidc_bound_signin(store, now, event_id, state, browser, nonce, verifier, redirect_uri, claims, ttl_seconds, *,
                             absolute_seconds, sealed_content, configured_profile, pending_user_connections=None,
                             pending_domain_connections=None, per_user=32, total=1024, clock=None, _admitted):
    """Consume a challenge and sign in a verifier-attested subject.

    ``claims`` must be produced by the OIDC verifier, never by request JSON.
    """
    from datetime import timedelta
    from hivemind_authority.protocol import Audit, StoreError, canonical_utc
    from .auth_browser import hashed, epoch_utc
    from .auth_email import apply_verified_oidc_email, normalized_email
    from .auth_policy import deny
    from hivemind_identity.email import legacy_email_key, rows_with_email, select_email_row
    from hivemind_identity.values import IdentityValidationError
    import json
    new_user_id = str(uuid4())
    personal_id = 'p_' + uuid4().hex
    from uuid import NAMESPACE_URL
    if (any(type(x) is not str or not x or len(x) > 4096 for x in (state, browser, nonce, verifier, redirect_uri))
            or now is None or not canonical_utc(now) or type(ttl_seconds) is not int or ttl_seconds <= 0
            or type(absolute_seconds) is not int or not ttl_seconds <= absolute_seconds <= 31536000
            or type(claims) is not dict or claims.get('email_verified') is not True
            or any(type(claims.get(k)) is not str for k in ('issuer', 'subject', 'email'))
            or type(sealed_content) is not bytes or configured_profile not in ('strict', 'standard')):
        deny()
    def validate(q):
        challenge = q.resolve('oidc_challenge', hashed(state))
        actual = now if clock is None else clock()
        if (challenge is None or challenge['revoked_at'] is not None or challenge['consumed_at'] is not None
                or type(actual) is not str or not canonical_utc(actual) or actual < now or not challenge['created_at'] <= actual < challenge['expires_at']
                or challenge['browser_hash'] != hashed(browser) or challenge['nonce_hash'] != hashed(nonce)
                or challenge['code_verifier_hash'] != hashed(verifier) or challenge['redirect_uri'] != redirect_uri
                or challenge['issuer'] != claims['issuer']):
            deny()
        client_id, context = _check_store_sealed(sealed_content, challenge['sealed_sha256'], state, browser, nonce, verifier,
                                        claims['issuer'], challenge['connection_id'], redirect_uri)
        if ((context['session_seconds'], context['absolute_seconds']) != (ttl_seconds, absolute_seconds)
                or context['profile'] != configured_profile):
            deny()
        proof_at = claims.get('auth_time' if context['profile'] == 'strict' else 'confirmed_at')
        if type(proof_at) is not int:
            deny()
        try:
            authenticated = epoch_utc(proof_at)
        except (ValueError, OverflowError, OSError):
            deny()
        if not utc(challenge['created_at']) - timedelta(seconds=30) <= utc(authenticated) <= utc(now) + timedelta(seconds=30):
            deny()
        connection = q.get('oidc_connections', (challenge['connection_id'],))
        if (connection is None or connection['status'] != 'active' or connection['issuer'] != claims['issuer'] or connection['client_id'] != client_id):
            deny()
        try:
            normalized = normalized_email(claims['email'])
        except ValueError:
            deny()
        binding = q.get('oidc_bindings', (challenge['connection_id'], claims['subject']))
        users = q.scan('users')
        if binding is not None:
            user = q.get('users', (binding['user_id'],))
            if user is not None and not _admitted:
                _admitted.append((user['user_id'], challenge['challenge_id']))
            if binding['status'] != 'active' or user is None or user['status'] not in ('active', 'pending') or user['updated_at'] > now:
                deny()
            mode = 'bound'
        else:
            if normalized.rsplit('@', 1)[1] not in json.loads(connection['allowed_email_domains']):
                deny()
            # ADR-0038: case-insensitive first link. Two accounts that differ
            # only by case (stores written before the rule) are ambiguous.
            try:
                user = select_email_row(users, normalized, claims['email'])
            except IdentityValidationError:
                deny()
            if user is not None:
                if user['status'] != 'pending' or user['updated_at'] > now:
                    deny()
                if user['origin'] not in ('import_1_6', 'install'):
                    deny()
                # One authorized connection per pending account (#2464): its
                # own entry, else its address domain's rule (#3702).
                from .auth_oidc_secrets import pending_connection_for
                if pending_connection_for(user['user_id'], user['email_normalized'], pending_user_connections,
                                          pending_domain_connections) != challenge['connection_id']:
                    deny()
                if any(row['user_id'] == user['user_id'] for row in q.scan('oidc_bindings')):
                    deny()
                if not _admitted:
                    _admitted.append((user['user_id'], challenge['challenge_id']))
                mode = 'pending'
            else:
                user = dict(user_id=new_user_id, status='active', origin='oidc', email=claims['email'],
                            email_normalized=normalized, created_at=now, updated_at=now)
                mode = 'jit'
        # Another live account with this address in any case: never link both.
        # A deleted one is already refused by select_email_row when no live
        # account matches, and must not block the live one forever.
        # An account written before ADR-0038 under exactly the claimed spelling
        # keeps its former first link despite a case twin; any other spelling
        # with a twin never links (select_email_row already refused it).
        if (any(row['user_id'] != user['user_id'] and row['status'] != 'deleted'
                for row in rows_with_email(users, normalized))
                and user['email_normalized'] != legacy_email_key(claims['email'])):
            deny()
        memberships = [t for t in q.scan('tenants')
                       if q.scoped(t['tenant_id']).get('tenant_members', (t['tenant_id'], user['user_id'])) is not None]
        default = None
        if not memberships:
            if mode != 'jit' and (user['status'] != 'pending' or q.has_membership_history(user['user_id'])):
                raise TenantMembershipRequired()
            default = q.default_tenant_id
            default_row = None if default is None else q.get('tenants', (default,))
            if default_row is None or default_row['status'] != 'active':
                deny()
            memberships.append(default_row)
        tenant_id = memberships[0]['tenant_id'] if len(memberships) == 1 and memberships[0]['status'] == 'active' else None
        personal = None if tenant_id is None else next((s for s in q.scoped(tenant_id).scan('spaces')
            if s['kind'] == 'personal' and s['owner_user_id'] == user['user_id']), None)
        parent = context['confirmation_parent']
        confirmed = None
        if (parent is not None and mode == 'bound' and parent['user_id'] == user['user_id']
                and parent['subject'] == claims['subject'] and parent['issuer'] == claims['issuer']
                and parent['binding_id'] == str(uuid5(NAMESPACE_URL, challenge['connection_id'] + ':' + claims['subject']))):
            from .auth_policy import store_admit, RuntimeRefusal
            rows = [dict(s) for scope in (q, *(q.scoped(t['tenant_id']) for t in q.scan('tenants')))
                    for s in scope.scan('browser_sessions')]
            descendants = {parent['session_id']}
            while True:
                expanded = descendants | {s['session_id'] for s in rows if s['parent_session_id'] in descendants}
                if expanded == descendants:
                    break
                descendants = expanded
            candidates = [s for s in rows if s['session_id'] in descendants and s['user_id'] == user['user_id']
                          and s['connection_id'] == challenge['connection_id'] and s['subject'] == claims['subject']
                          and s['revoked_at'] is None and s['issued_at'] <= actual < s['expires_at']]
            if len(candidates) > 1:
                deny()
            if candidates:
                try:
                    store_admit(q, 'session', candidates[0]['cookie_hash'], actual)
                except RuntimeRefusal:
                    pass
                else:
                    confirmed = (candidates[0]['expires_at'], candidates[0]['original_not_after'])
        return dict(challenge), dict(user), authenticated, context['profile'], tenant_id, mode, default, None if personal is None else dict(personal), confirmed
    (challenge, user, authenticated, profile, tenant_id, mode, default, personal, confirmed), version = store.read(None, lambda q: (validate(q), q.store_version))
    session_id, cookie, csrf = str(uuid4()), secrets.token_urlsafe(32), secrets.token_urlsafe(32)
    absolute = (utc(now) + timedelta(seconds=absolute_seconds)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    expires = min(utc(authenticated if profile == 'strict' else now) + timedelta(seconds=ttl_seconds),
                  utc(absolute)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    if confirmed is not None:
        expires, absolute = min(expires, confirmed[0]), min(absolute, confirmed[1])
    if expires <= now:
        deny()
    audit = Audit(event_id, now, 'user', user['user_id'], 'oidc_challenge', challenge['challenge_id'],
                  'browser_login', 'user', user['user_id'], 'success')
    def commit(tx):
        current, live_user, live_authenticated, live_profile, live_tenant, live_mode, live_default, live_personal, live_confirmed = validate(tx)
        actual = now if clock is None else clock()
        if (current != challenge or live_user != user
                or live_authenticated != authenticated or live_profile != profile or live_tenant != tenant_id
                or live_mode != mode or live_default != default or live_personal != personal or live_confirmed != confirmed
                or type(actual) is not str or not canonical_utc(actual) or actual < now
                or actual >= current['expires_at'] or expires <= actual):
            deny()
        if mode == 'jit':
            tx.put('users', user)
        if default is not None:
            tx.scoped(default).put('tenant_members', dict(tenant_id=default, user_id=user['user_id'], role='member'))
        if mode != 'bound':
            tx.put('oidc_bindings', dict(connection_id=challenge['connection_id'], subject=claims['subject'],
                                         user_id=user['user_id'], status='active', linked_at=now))
        apply_verified_oidc_email(tx, challenge['connection_id'], user['user_id'], claims, now)
        from .auth_user import normalize_user_display_name
        current_user = tx.get('users', (user['user_id'],))
        updates = {}
        if current_user['status'] == 'pending':
            updates['status'] = 'active'
        if current_user['display_name'] is None and (mode == 'jit' or user['updated_at'] < now):
            name = normalize_user_display_name(claims.get('display_name'))
            if name is not None:
                updates['display_name'] = name
        if updates:
            tx.put('users', dict(current_user) | updates | {'updated_at': now})
        if personal is None and tenant_id is not None:
            tx.scoped(tenant_id).put('spaces', dict(space_id=personal_id, tenant_id=tenant_id, owner_user_id=user['user_id'],
                kind='personal', status='preparing', created_at=now, status_changed_at=now, retired_at=None))
        from .auth_browser import store_session_capacity
        store_session_capacity(tx, user['user_id'], now, per_user, total)
        scoped = tx if tenant_id is None else tx.scoped(tenant_id)
        scoped.put('browser_sessions', dict(session_id=session_id, tenant_id=tenant_id, user_id=user['user_id'],
            cookie_hash=hashed(cookie), csrf_hash=hashed(csrf), connection_id=challenge['connection_id'], subject=claims['subject'], auth_profile=profile,
            authentication_at=authenticated, issued_at=now, expires_at=expires, original_not_after=absolute,
            updated_at=now, revoked_at=None, parent_session_id=None))
        tx.put('oidc_challenges', challenge | {'consumed_at': now, 'resulting_session_id': session_id})
    for attempt in range(3):
        try:
            store.transact(None, version, audit, commit)
            break
        except StoreError as error:
            if str(error) != 'conflict' or attempt == 2:
                raise
            # A consumed challenge is refused; an unrelated commit is retried
            # against a newly read version and rechecked inside commit.
            _, version = store.read(None, lambda q: (validate(q), q.store_version))
    return dict(cookie=cookie, csrf=csrf, expires_at_utc=expires, user_id=user['user_id'], session_id=session_id,
                personal_prepare=tenant_id is not None and (personal is None or personal['status'] == 'preparing'))



async def _store_call(store, operation, *args, **kwargs):
    """Keep durable backend I/O off the event loop; the fake is thread-bound."""
    import asyncio
    if not hasattr(store, 'aread'):
        return operation(*args, **kwargs)
    task = asyncio.create_task(asyncio.to_thread(operation, *args, **kwargs))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await task
        raise


async def store_flow_owned(human, work):
    """Keep code exchange and its committed outcome owned after disconnect."""
    import asyncio
    task = spawn_owned(work)
    human.tasks.add(task)
    task.add_done_callback(lambda t: (human.tasks.discard(t), None if t.cancelled() else t.exception()))
    return await asyncio.shield(task)


async def store_flow_begin(human, connection_id, *, confirmation_cookie=None, step_up_cookie=None, step_up_csrf=None):
    """Create a sealed challenge and commit its public hashes before redirect."""
    import asyncio
    if len(human.begins) >= MAX_BEGIN_TASKS:
        raise ControlError('control_capacity')
    task = asyncio.current_task()
    human.begins.add(task)
    try:
        return await _store_flow_begin(human, connection_id, confirmation_cookie=confirmation_cookie,
                                       step_up_cookie=step_up_cookie, step_up_csrf=step_up_csrf)
    finally:
        human.begins.discard(task)


async def _store_flow_begin(human, connection_id, *, confirmation_cookie=None, step_up_cookie=None, step_up_csrf=None):
    from .auth_browser import current_profile, authorization_parameters, hashed
    runtime, store = human.runtime, human.runtime.authority
    connection = getattr(runtime, 'oidc_connections', {}).get(connection_id)
    if connection is None:
        raise ControlError('control_authority')
    def check(q):
        row = q.get('oidc_connections', (connection_id,))
        if (row is None or row['status'] != 'active' or row['issuer'] != connection.issuer
                or row['client_id'] != connection.client.client_id):
            raise ControlError('control_authority')
    await _store_call(store, store.read, None, check)
    profile = current_profile(runtime, connection_id)
    parent = None
    step_up = None
    if step_up_cookie is not None:
        import hmac
        from .auth_policy import store_admit
        from .auth_browser import store_evidence_current
        def held(q):
            identity = store_admit(q, 'session', hashed(step_up_cookie), runtime.clock())
            session = q.resolve('session', hashed(step_up_cookie))
            if (session['connection_id'] != connection_id or session['subject'] is None
                    or not hmac.compare_digest(session['csrf_hash'], hashed(step_up_csrf))
                    or not store_evidence_current(runtime, session)):
                raise ControlError('control_authority')
            return dict(session_id=identity.credential_id, user_id=identity.principal_id,
                        cookie_hash=session['cookie_hash'], subject=session['subject'])
        step_up = await _store_call(store, store.read, None, held)
    if profile == 'standard' and type(confirmation_cookie) is str:
        from uuid import NAMESPACE_URL
        from .auth_policy import store_admit, RuntimeRefusal
        def confirm(q):
            identity = store_admit(q, 'session', hashed(confirmation_cookie), runtime.clock())
            session = q.resolve('session', hashed(confirmation_cookie))
            if session['connection_id'] != connection_id or session['subject'] is None:
                return None
            return dict(session_id=session['session_id'], user_id=identity.principal_id,
                        binding_id=str(uuid5(NAMESPACE_URL, connection_id + ':' + session['subject'])),
                        subject=session['subject'], issuer=connection.issuer)
        try:
            parent = await _store_call(store, store.read, None, confirm)
        except (RuntimeRefusal, ValueError):
            parent = None
    context = dict(version=4, profile=profile, session_seconds=runtime.browser_session_seconds,
                   absolute_seconds=runtime.browser_session_absolute_seconds, confirmation_parent=parent)
    verifier = OidcVerifier(connection, proxy_url=human.proxy_url, discovery_only=True)
    try:
        endpoints = await verifier.endpoints()
        state, nonce, browser, pkce = (secrets.token_urlsafe(32) for _ in range(4))
        redirect, _ = verifier.client.create_authorization_url(endpoints['authorization_endpoint'],
            state=state, nonce=nonce, code_verifier=pkce, **authorization_parameters(context))
    finally:
        await verifier.close()
    now = runtime.clock()
    end = (utc(now) + timedelta(minutes=5)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    transaction = human.flows.transaction(state)
    challenge = dict(version=1, transaction_id=transaction, connection=asdict(connection), state=state,
        browser=browser, nonce=nonce, verifier=pkce, redirect=redirect, login_context=context,
        flow_context=dict(issued_at_utc=now, expires_at_utc=end,
                          issuer_required=endpoints.get('authorization_response_iss_parameter_supported', False)))
    if step_up is not None:
        challenge['store_step_up'] = step_up
    content = encoded(challenge)
    async with human.flow_lock:
        count = await human.private_call(human.flows.collect, now, frozenset(human.active_flows))
        if count >= MAX_FLOWS:
            raise ControlError('control_capacity')
        await human.private_call(human.flows.publish, human.flows.ref(transaction, 'oidc_login_transaction'), transaction, content)
        await _store_call(store, store_begin_oidc_challenge, store, now, str(uuid4()), transaction, connection_id,
            state, browser, nonce, pkce, transaction, sha256(content).hexdigest(), connection.issuer,
            connection.client.redirect_uri, end, sealed_content=content)
    return dict(redirect=redirect, browser=browser, transaction_id=transaction)


def store_confirm_oidc_step_up(store, now, state, browser, nonce, verifier, uri, claims, content, profile, parent, *, clock=None):
    """Close the one-shot challenge while checking the exact held session and binding."""
    from hivemind_authority.protocol import Audit, StoreError, canonical_utc
    from .auth_browser import epoch_utc, hashed
    from .auth_policy import deny, store_admit, RuntimeRefusal
    from .auth_native import _store_audit_refusal
    sealed = decode_oidc(content, 1024 * 1024)
    if (sealed.get('store_step_up') != parent or type(parent) is not dict
            or set(parent) != {'session_id', 'user_id', 'cookie_hash', 'subject'}
            or claims.get('email_verified') is not True):
        deny()
    admitted = []
    def validate(q):
        challenge = q.resolve('oidc_challenge', hashed(state))
        actual = now if clock is None else clock()
        if (challenge is None or challenge['revoked_at'] is not None or challenge['consumed_at'] is not None
                or type(actual) is not str or not canonical_utc(actual) or actual < now
                or not challenge['created_at'] <= actual < challenge['expires_at']
                or challenge['browser_hash'] != hashed(browser) or challenge['nonce_hash'] != hashed(nonce)
                or challenge['code_verifier_hash'] != hashed(verifier) or challenge['redirect_uri'] != uri
                or challenge['issuer'] != claims.get('issuer')):
            deny()
        client_id, context = _check_store_sealed(content, challenge['sealed_sha256'], state, browser, nonce,
                                                 verifier, claims['issuer'], challenge['connection_id'], uri)
        if context['profile'] != profile:
            deny()
        connection = q.get('oidc_connections', (challenge['connection_id'],))
        if connection is None or connection['status'] != 'active' or (connection['issuer'], connection['client_id']) != (claims['issuer'], client_id):
            deny()
        identity = store_admit(q, 'session', parent['cookie_hash'], actual)
        session = q.resolve('session', parent['cookie_hash'])
        if (identity.credential_id != parent['session_id'] or identity.principal_id != parent['user_id']
                or session['connection_id'] != challenge['connection_id'] or session['subject'] != parent['subject']):
            deny()
        admitted[:] = [identity, challenge['challenge_id']]
        binding = q.get('oidc_bindings', (challenge['connection_id'], claims.get('subject')))
        if (claims.get('subject') != parent['subject'] or binding is None or binding['status'] != 'active'
                or binding['user_id'] != parent['user_id']):
            deny()
        proof_at = claims.get('auth_time' if profile == 'strict' else 'confirmed_at')
        if type(proof_at) is not int:
            deny()
        try:
            authenticated = epoch_utc(proof_at)
        except (ValueError, OverflowError, OSError):
            deny()
        if not utc(challenge['created_at']) - timedelta(seconds=30) <= utc(authenticated) <= utc(now) + timedelta(seconds=30):
            deny()
        return dict(challenge), dict(session), authenticated
    try:
        (challenge, session, authenticated), version = store.read(None, lambda q: (validate(q), q.store_version))
        identity = admitted[0]
        audit = Audit(str(uuid4()), now, 'user', identity.principal_id, 'session', identity.credential_id,
                      'oidc_stepup', 'session', identity.credential_id, 'success')
        def close(tx):
            live, held, proof_time = validate(tx)
            if (live, held, proof_time) != (challenge, session, authenticated):
                deny()
            # The repository reserves consumed_at for challenges that create a
            # session. Revocation closes a confirmation challenge without one.
            tx.put('oidc_challenges', live | {'revoked_at': now})
        for attempt in range(3):
            try:
                store.transact(None, version, audit, close)
                break
            except StoreError as error:
                if str(error) != 'conflict' or attempt == 2:
                    raise
                _, version = store.read(None, lambda q: (validate(q), q.store_version))
        return session, authenticated
    except (RuntimeRefusal, ControlError) as error:
        if admitted:
            identity, _ = admitted
            _store_audit_refusal(store, now, 'user', identity.principal_id, 'session', identity.credential_id,
                                 'oidc_stepup', 'session', identity.credential_id, error)
        raise


async def store_flow_callback(human, state, browser, code, uri, issuer):
    """Exchange a code once, verify its signed proof and commit a store session."""
    from .auth_browser import hashed, current_profile
    from .auth_oidc_verifier import verified
    try:
        from .auth_oidc_secrets import ResolvedOidcSecrets
    except ImportError:
        # The store-only OIDC resolver arrives with #1760.
        raise ControlError('control_state') from None
    for value, maximum in ((state, 128), (browser, 128), (code, 4096)):
        text(value, maximum)
    runtime, store = human.runtime, human.runtime.authority
    transaction = human.flows.transaction(state)
    row = await _store_call(store, store.read, None, lambda q: q.resolve('oidc_challenge', hashed(state)))
    now = runtime.clock()
    if (row is None or row['challenge_id'] != transaction or row['sealed_ref'] != transaction
            or row['consumed_at'] is not None or row['revoked_at'] is not None
            or not row['created_at'] <= now < row['expires_at'] or row['browser_hash'] != hashed(browser)
            or row['redirect_uri'] != uri):
        raise ControlError('control_authority')
    ref = human.flows.ref(transaction, 'oidc_login_transaction')
    content = await human.private_call(human.flows.resolve, ref, transaction)
    challenge = decode_oidc(content, 1024 * 1024)
    connection = getattr(runtime, 'oidc_connections', {}).get(row['connection_id'])
    if (connection is None or challenge.get('connection') != decode_oidc(encoded(asdict(connection)), 1024 * 1024)
            or challenge.get('state') != state or challenge.get('browser') != browser
            or issuer not in (None, connection.issuer)
            or challenge['flow_context']['issuer_required'] and issuer is None):
        raise ControlError('control_authority')
    _check_store_sealed(content, row['sealed_sha256'], state, browser, challenge['nonce'], challenge['verifier'],
                        row['issuer'], row['connection_id'], uri)
    refs = (connection.client.authentication_secret, connection.client.id_token_symmetric_secret)
    resolved = getattr(runtime, 'oidc_secrets', {}).get(row['connection_id'])
    if type(resolved) is not ResolvedOidcSecrets:
        raise ControlError('control_state')
    material = (resolved.authentication_secret, resolved.id_token_symmetric_secret)
    if (any((ref is None) != (value is None) or value is not None and (type(value) is not str or not value)
                   for ref, value in zip(refs, material))):
        raise ControlError('control_state')
    start_ref = human.flows.ref(transaction, 'oidc_exchange_start')
    async with human.flow_lock:
        if len(human.active_flows) >= 4 or await human.private_call(human.flows.exists, start_ref):
            raise ControlError('control_conflict')
        await human.private_call(human.flows.publish, start_ref, transaction,
            encoded(dict(version=1, transaction_id=transaction, code_sha256=sha256(code.encode()).hexdigest())))
        human.active_flows.add(transaction)
    try:
        verifier = OidcVerifier(connection, *material, human.proxy_url)
        try:
            endpoints = await verifier.endpoints()
            proof = decode_oidc(await verifier.exchange(endpoints, code, challenge['nonce'], challenge['verifier'],
                lambda: timegm(utc(runtime.clock()).utctimetuple())), 4 * 1024 * 1024)
        finally:
            await verifier.close()
        profile = current_profile(runtime, row['connection_id'])
        claims = verified(connection, proof, material[1], fresh_since=timegm(utc(row['created_at']).utctimetuple()) if profile == 'strict' else None)
        # The verifier accepts only the provider's explicitly configured
        # issuer variants. Store bindings use the canonical connection issuer.
        claims['issuer'] = connection.issuer
        claims['confirmed_at'] = proof['at']
        if 'store_step_up' in challenge:
            from types import SimpleNamespace
            from .auth_browser import epoch_utc
            from .auth_policy import store_admit, RuntimeRefusal
            from .auth_native import _store_audit_refusal
            parent = challenge['store_step_up']
            stamp = runtime.clock()
            def current(q):
                identity = store_admit(q, 'session', parent['cookie_hash'], stamp)
                session = q.resolve('session', parent['cookie_hash'])
                if identity.credential_id != parent['session_id'] or identity.principal_id != parent['user_id']:
                    raise ControlError('control_authority')
                return dict(session)
            try:
                held_row = await _store_call(store, store.read, None, current)
            except RuntimeRefusal:
                raise ControlError('control_authority') from None
            held = SimpleNamespace(session_id=held_row['session_id'], user_id=held_row['user_id'], expires_at_utc=held_row['expires_at'])
            authenticated = epoch_utc(claims['auth_time'] if profile == 'strict' else claims['confirmed_at'])
            try:
                runtime.step_ups.reserve(held, 'oidc', authenticated, stamp)
            except ControlError as error:
                await _store_call(store, _store_audit_refusal, store, stamp, 'user', held.user_id, 'session', held.session_id,
                                  'oidc_stepup', 'session', held.session_id, error)
                raise
            try:
                session, authenticated = await _store_call(store, store_confirm_oidc_step_up, store, stamp,
                    state, browser, challenge['nonce'], challenge['verifier'], uri, claims, content, profile, parent,
                    clock=runtime.clock)
                held = SimpleNamespace(session_id=session['session_id'], user_id=session['user_id'], expires_at_utc=session['expires_at'])
                confirmed = runtime.step_ups.record(held, 'oidc', authenticated, stamp)
            finally:
                runtime.step_ups.release(parent['session_id'])
            return dict(step_up='confirmed', confirmed_until_utc=confirmed.until_utc, flow_id=transaction)
        result = await _store_call(store, store_oidc_bound_signin, store, runtime.clock(), str(uuid4()), state,
            browser, challenge['nonce'], challenge['verifier'], uri, claims, runtime.browser_session_seconds,
            absolute_seconds=runtime.browser_session_absolute_seconds, sealed_content=content, configured_profile=profile,
            pending_user_connections=getattr(runtime, 'oidc_pending_user_connections', None),
            pending_domain_connections=getattr(runtime, 'oidc_pending_domain_connections', None),
            per_user=getattr(runtime, 'browser_sessions_per_user', 32), total=getattr(runtime, 'browser_sessions_total', 1024), clock=runtime.clock)
        return result
    finally:
        async with human.flow_lock:
            human.active_flows.discard(transaction)


def store_schedule_personal(human, result):
    """After delivery, finish the reservation under an owned lifecycle task."""
    if not result.get('personal_prepare'):
        return
    import logging
    from .auth_personal import store_initialize_personal
    async def prepare():
        try:
            await store_initialize_personal(human.runtime, result['cookie'], result['csrf'])
        except Exception:
            logging.getLogger(__name__).warning('personal space preparation deferred to reconciler')
    task = spawn_owned(prepare())
    human.tasks.add(task)
    task.add_done_callback(lambda t: (human.tasks.discard(t), None if t.cancelled() else t.exception()))


def _store_disable_connection(tx, now, connection_id):
    from .auth_policy import deny
    connection = tx.get('oidc_connections', (connection_id,))
    if connection is None or connection['status'] != 'active':
        deny()
    handles = [tx, *(tx.scoped(t['tenant_id']) for t in tx.scan('tenants'))]
    sessions = [(q, row) for q in handles for row in q.scan('browser_sessions')
                if row['connection_id'] == connection_id]
    challenges = [row for row in tx.scan('oidc_challenges') if row['connection_id'] == connection_id
                  and row['consumed_at'] is None and row['revoked_at'] is None]
    if any(row['updated_at'] > now for _, row in sessions) or any(row['created_at'] > now for row in challenges):
        deny()
    session_ids = {row['session_id'] for _, row in sessions}
    tx.put('oidc_connections', dict(connection) | {'status': 'disabled'})
    for binding in tx.scan('oidc_bindings'):
        if binding['connection_id'] == connection_id and binding['status'] == 'active':
            tx.put('oidc_bindings', dict(binding) | {'status': 'disabled'})
    for row in challenges:
        tx.put('oidc_challenges', dict(row) | {'revoked_at': now})
    for q, row in sessions:
        if row['revoked_at'] is None:
            q.put('browser_sessions', dict(row) | {'revoked_at': now, 'updated_at': now})
    for q in handles[1:]:
        rows = q.scan('oauth_grants')
        selected = {r['grant_id'] for r in rows if r['session_id'] in session_ids}
        while True:
            expanded = selected | {r['grant_id'] for r in rows
                                   if r['family_id'] in selected or r['parent_id'] in selected}
            if expanded == selected:
                break
            selected = expanded
        grants = [r for r in rows if r['grant_id'] in selected]
        if any(row['issued_at'] > now for row in grants):
            deny()
        credentials = {r['resulting_credential_id'] for r in grants if r['resulting_credential_id'] is not None}
        if any(r['grant_id'] not in selected and r['resulting_credential_id'] in credentials for r in rows):
            deny()
        for row in grants:
            if row['revoked_at'] is None:
                q.put('oauth_grants', dict(row) | {'revoked_at': now})
        for identifier in credentials:
            credential = q.get('credentials', (identifier,))
            if credential is None or credential['kind'] != 'oauth':
                deny()
            if credential['revoked_at'] is None:
                q.put('credentials', dict(credential) | {'revoked_at': now})


def store_disable_connection(store, cookie, csrf, now, event_id, connection_id, *, retry=None):
    """Disable an instance provider and its dependent sessions in one transaction."""
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    if type(connection_id) is not str:
        raise ControlError('control_input')
    def disable(tx, session):
        operator = store_current_operator_grant(tx, session)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        _store_disable_connection(tx, now, connection_id)
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'oidc_connection_disable',
                                    'oidc_connection', connection_id, disable, retry=retry)


def store_system_disable_connection(store, bearer, now, event_id, connection_id, *, retry=None):
    from .auth_native import _store_system_transaction
    if type(connection_id) is not str:
        raise ControlError('control_input')
    return _store_system_transaction(store, bearer, now, event_id, 'oidc_connection_disable', 'oidc_connection', connection_id,
        lambda tx, identity, target: _store_disable_connection(tx, now, target), instance_command=True, retry=retry)


class OidcFlowStore(PrivateOidcStore):
    """Reuse exclusive encrypted publication with a separate AEAD domain/directory.

    No Root can refer here. Expiring a start-only flow means abandoning admission,
    never retrying its possibly consumed code or inferring absence of IdP effects.
    The permanent store lock owns both stores for the installed process lifetime.
    """

    def __init__(self, permanent):
        self.fd = self.lock = None
        self._mutex = RLock()
        self._verified = {}
        self.directory = permanent.directory.with_name(
            permanent.directory.name + ".flows"
        )
        try:
            no_symlinks(self.directory)
            self.directory.mkdir(mode=0o700, exist_ok=True)
            self.fd = os.open(
                self.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
            )
            from hivemind_inference.maintenance import private

            private(self.fd, directory=True)
            try:
                fd = os.open(
                    "owner.lock",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                    0o600,
                    dir_fd=self.fd,
                )
                os.close(fd)
                os.fsync(self.fd)
            except FileExistsError:
                pass
            self.lock = os.open("owner.lock", os.O_RDWR | os.O_NOFOLLOW, dir_fd=self.fd)
            private(self.lock)
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.deployment_id, self.store_id = (
                permanent.deployment_id,
                permanent.store_id,
            )
            self.cipher = permanent.cipher
            self._inventory()
        except Exception:
            self.close()
            raise SecretRefusal() from None

    def _binding(self, ref, operation_id):
        return dict(super()._binding(ref, operation_id), scope="uncommitted_oidc_flow")

    def _inventory(self):
        result = super()._inventory()
        if result[1] > 1 + MAX_FLOWS * 6:
            raise SecretRefusal()
        return result

    def transaction(self, state):
        return str(uuid5(UUID(self.store_id), "uncommitted-flow:" + state))

    def ref(self, transaction, purpose):
        from hivemind_identity.resource_values import SoftwareSecretReference

        return SoftwareSecretReference(
            "encrypted_storage",
            self.store_id,
            transaction,
            identifier(transaction, purpose),
            purpose,
        )

    def collect(self, stamp, active):
        # The entire inventory is independently bounded to 32 five-minute flows.
        # Never scan/decrypt permanent history on an anonymous request.
        with self._mutex:
            self._inventory()
            challenges = {}
            from hivemind_identity.strict_json import _decode_registry_document

            for name in os.listdir(self.fd):
                if not name.endswith((".sealed", ".pending")):
                    continue
                frame = self._file(name)
                value = _decode_registry_document(frame)
                if value["purpose"] != "oidc_login_transaction":
                    continue
                transaction = value["secret_id"]
                ref = self.ref(transaction, "oidc_login_transaction")
                challenges[transaction] = decode_oidc(
                    self._decode(frame, self._binding(ref, transaction)), 1024 * 1024
                )
            for transaction, challenge in tuple(challenges.items()):
                if transaction in active or utc(stamp) < utc(
                    challenge["flow_context"]["expires_at_utc"]
                ):
                    continue
                for purpose in (
                    "oidc_admission_proof",
                    "oidc_exchange_start",
                    "oidc_login_transaction",
                ):
                    self.retire(self.ref(transaction, purpose), transaction)
                del challenges[transaction]
            return len(challenges)
