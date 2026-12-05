"""AUTH-5a OAuth authorization server on the authority store (#1263).

Authorization, consent, token exchange/refresh and revocation each commit in
one store transaction with their audit event. Bearer secrets are returned once
and only their hashes are stored. The interactive consent carrier (cookie,
CSRF, page) belongs to #707.
"""
from hivemind_authority.loader import offload_read
from .auth_policy import store_current_operator_grant
from dataclasses import asdict
from datetime import timedelta, timezone
from hashlib import sha256
import hmac
import secrets
from urllib.parse import urlsplit
from uuid import uuid4, uuid5

from hivemind_identity.authority_values import ResourceCeilingValue
from hivemind_identity.directory_values import NetworkFetchPolicy
from hivemind_identity.transient_values import pkce
from hivemind_identity.values import IdentityValidationError
from hivemind_identity._directory_validation import endpoint_origin, utc
from .auth_native_values import normalize_display_name
from .auth_oauth_values import (
    OAuthClientRegister, SCOPES, rules_for, redirect_allowed, scope_actions, scope_text,
    code_verifier, cimd_document, cimd_display_name, dcr_registration_metadata,
)
from .canonical_json import encode
from .control_errors import ControlError
from .auth_policy import RuntimeRefusal
from .auth_claude_exchange import CLAUDE_CLIENT, JWT_BEARER

ALWAYS = '%Y-%m-%dT%H:%M:%S.%fZ'
DCR_GRANTS = ('authorization_code', 'refresh_token')
# A consent code never outlives this bound after the session's IdP authentication
# (#1264): every new connection, including a reconnect after family expiry,
# rests on a fresh IdP login rather than on a long-lived browser session.
CONSENT_AUTHENTICATION_SECONDS = 600


def _store_revoke_oauth(q, now, record_kind, record_id, *, allowed_user=None):
    from .auth_policy import deny
    rows = q.scan('oauth_grants')
    if record_kind == 'credential':
        credential = q.get('credentials', (record_id,))
        claude = q.get('claude_access', (record_id,))
        if claude is not None:
            if (credential is None or credential['kind'] != 'oauth' or now < claude['issued_at']
                    or allowed_user is not None and allowed_user != claude['user_id']):
                deny()
            if credential['revoked_at'] is None:
                q.put('credentials', dict(credential) | {'revoked_at': now})
            return
        matches = [r for r in rows if r['kind'] == 'refresh' and r['resulting_credential_id'] == record_id]
        if credential is None or credential['kind'] != 'oauth' or len(matches) != 1:
            deny()
        target = matches[0]
    else:
        target = q.get('oauth_grants', (record_id,))
    if target is None:
        deny()
    family = q.get('oauth_grants', (target['family_id'],)) if target['family_id'] is not None else target
    if family is None or family['kind'] not in ('family', 'code'):
        deny()
    if allowed_user is not None and family['user_id'] != allowed_user:
        deny()
    selected = {family['grant_id']}
    while True:
        expanded = selected | {r['grant_id'] for r in rows if r['family_id'] in selected or r['parent_id'] in selected}
        if expanded == selected:
            break
        selected = expanded
    grants = [r for r in rows if r['grant_id'] in selected]
    if any((r['client_id'], r['agent_id'], r['user_id']) !=
           (family['client_id'], family['agent_id'], family['user_id']) or r['issued_at'] > now for r in grants):
        deny()
    credentials = {r['resulting_credential_id'] for r in grants if r['resulting_credential_id'] is not None}
    if any(r['grant_id'] not in selected and r['resulting_credential_id'] in credentials for r in rows):
        deny()
    for row in grants:
        if row['revoked_at'] is None:
            q.put('oauth_grants', dict(row) | {'revoked_at': now})
    for identifier in credentials:
        credential = q.get('credentials', (identifier,))
        if credential is None or credential['kind'] != 'oauth' or credential['principal_id'] != family['agent_id']:
            deny()
        if credential['revoked_at'] is None:
            q.put('credentials', dict(credential) | {'revoked_at': now})


def store_human_revoke_oauth(store, cookie, csrf, now, event_id, record_kind, record_id, *, retry=None):
    """Revoke an OAuth grant lineage under the owner's or operator's session."""
    from .auth_native import _store_human_transaction
    if record_kind not in ('credential', 'oauth_grant') or type(record_id) is not str:
        raise ControlError('control_input')
    def revoke(tx, session):
        operator = store_current_operator_grant(tx, session)
        allowed = None if operator is not None and operator['revoked_at'] is None else session['user_id']
        _store_revoke_oauth(tx.scoped(session['tenant_id']), now, record_kind, record_id, allowed_user=allowed)
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'oauth_grant_revoke',
                                    record_kind, record_id, revoke, retry=retry)


def _store_disable_client(q, now, client_id):
    from .auth_policy import deny
    client = q.get('oauth_clients', (client_id,))
    if client is None or client['status'] != 'active':
        deny()
    rows = q.scan('oauth_grants')
    selected = [row for row in rows if row['client_id'] == client_id]
    if any(row['issued_at'] > now for row in selected):
        deny()
    credentials = {row['resulting_credential_id'] for row in selected if row['resulting_credential_id'] is not None}
    if any(row['client_id'] != client_id and row['resulting_credential_id'] in credentials for row in rows):
        deny()
    q.put('oauth_clients', dict(client) | {'status': 'disabled'})
    for row in selected:
        if row['revoked_at'] is None:
            q.put('oauth_grants', dict(row) | {'revoked_at': now})
    for identifier in credentials:
        credential = q.get('credentials', (identifier,))
        if credential is None or credential['kind'] != 'oauth':
            deny()
        if credential['revoked_at'] is None:
            q.put('credentials', dict(credential) | {'revoked_at': now})


def store_disable_client(store, cookie, csrf, now, event_id, client_id, *, retry=None):
    """Disable one tenant's client and revoke its grants and credentials atomically."""
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    if type(client_id) is not str:
        raise ControlError('control_input')
    def disable(tx, session):
        operator = store_current_operator_grant(tx, session)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        _store_disable_client(tx.scoped(session['tenant_id']), now, client_id)

    return _store_human_transaction(store, cookie, csrf, now, event_id, 'oauth_client_disable',
                                    'oauth_client', client_id, disable, retry=retry)


def store_system_disable_client(store, bearer, now, event_id, client_id, *, retry=None):
    from .auth_native import _store_system_transaction
    if type(client_id) is not str:
        raise ControlError('control_input')
    return _store_system_transaction(store, bearer, now, event_id, 'oauth_client_disable', 'oauth_client', client_id,
                                     lambda q, identity, target: _store_disable_client(q, now, target), retry=retry)


def _static_client_registration(parent, policy, client_kind, redirect_uris, scope):
    """Validate one static client request; return its ID, row writer, retry receipt and result.

    Shared by the imported system operator and the human deployment operator so
    both callers write the same row under the same identifier and digest.
    """
    from uuid import UUID
    from .auth_policy import deny
    if type(redirect_uris) is not list:
        raise ControlError('control_input')
    try:
        identifier = str(uuid5(UUID(parent), 'oauth-client'))
        action = OAuthClientRegister(identifier, client_kind, tuple(redirect_uris), scope_actions(scope),
                                     policy.sha256, policy.resource)
    except (IdentityValidationError, TypeError, ValueError, ControlError):
        raise ControlError('control_input') from None
    metadata = static_metadata_sha256(action)
    model = _client_row({}, identifier, identifier, 'static', client_kind, action.redirect_uris,
                        action.actions, metadata, policy.sha256, policy.resource)

    def register(q, tenant_id):
        if q.get('oauth_clients', (identifier,)) is not None:
            deny()
        q.put('oauth_clients', dict(client_id=identifier, tenant_id=tenant_id, protocol_client_id=identifier,
              client_kind=client_kind, registration_mode='static', redirect_uris='\n'.join(action.redirect_uris),
              scope=scope_text(action.actions), resource_uri=policy.resource, policy_sha256=client_policy_sha256(model),
              metadata_sha256=metadata, revision=1, status='active'))
    request_digest = sha256(encode(['oauth-clients', client_kind, redirect_uris, scope])).hexdigest()
    import json
    public = json.dumps({'status': 'committed', 'target_id': identifier}, sort_keys=True, separators=(',', ':'))
    result = dict(status='committed', client_id=identifier, client_kind=client_kind,
                  redirect_uris=list(action.redirect_uris), scope=scope_text(action.actions))
    return identifier, register, (request_digest, public), result


def store_register_client(store, bearer, now, parent, policy, client_kind, redirect_uris, scope):
    """Register a static public client under the current imported operator."""
    from .auth_native import _store_system_transaction
    identifier, register, retry, result = _static_client_registration(parent, policy, client_kind, redirect_uris, scope)
    _store_system_transaction(store, bearer, now, parent, 'oauth_client_register', 'oauth_client', identifier,
                              lambda q, identity, target: register(q, identity.tenant_id), retry=retry,
                              admission_check=lambda: policy.static_clients)
    return result


def store_human_register_client(store, cookie, csrf, now, parent, policy, client_kind, redirect_uris, scope):
    """Register a static public client under the current deployment operator's session (#2645).

    A fresh installation has no imported system operator, so this is how it
    provisions the `web_public` clients that the `dcr` policy names.
    """
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    identifier, register, retry, result = _static_client_registration(parent, policy, client_kind, redirect_uris, scope)

    def command(tx, session):
        operator = store_current_operator_grant(tx, session)
        if operator is None or operator['revoked_at'] is not None or not policy.static_clients:
            deny()
        register(tx.scoped(session['tenant_id']), session['tenant_id'])
    _store_human_transaction(store, cookie, csrf, now, parent, 'oauth_client_register', 'oauth_client', identifier,
                             command, retry=retry)
    return result


def _active_dcr_profile(instance, tenant_id, resource, profiles):
    tenant = instance.get('tenants', (tenant_id,))
    if tenant is None or tenant['status'] != 'active':
        return None
    q = instance.scoped(tenant_id)
    for profile in profiles:
        client = q.get('oauth_clients', (profile.client_id,))
        if (client is None or client['status'] != 'active' or client['client_kind'] != 'web_public'
                or client['registration_mode'] != 'static' or client['protocol_client_id'] != profile.client_id
                or client['redirect_uris'] != profile.redirect_uri or client['resource_uri'] != resource
                or type(client['scope']) is not str):
            continue
        try:
            return profile, scope_actions(client['scope'])
        except ValueError:
            continue
    return None


def store_revoke_family(store, token, client_id, now):
    """Revoke a refresh family and its access credentials atomically."""
    from hivemind_authority.protocol import Audit, StoreError
    from .auth_policy import deny, RuntimeRefusal
    if type(token) is not str or len(token) > 512:
        return dict(status='ignored')
    digest = bearer_hash(token)

    def locate(instance):
        if token.startswith('hmr_'):
            item = instance.resolve('oauth_grant', digest)
            if item is None or item['kind'] != 'refresh':
                return None
            kind, presented_id = 'oauth_refresh', item['grant_id']
            q = instance.scoped(item['tenant_id'])
            refresh = item
        else:
            item = instance.resolve('credential', digest)
            if item is None or item['kind'] != 'oauth':
                return None
            kind, presented_id = 'credential', item['credential_id']
            q = instance.scoped(item['tenant_id'])
            claude = q.get('claude_access', (presented_id,))
            if claude is not None:
                client = q.get('oauth_clients', (claude['client_id'],))
                if client is None or client['protocol_client_id'] != client_id or item['revoked_at'] is not None:
                    return None
                return (item['tenant_id'], presented_id, item['principal_id'], 'claude_access', presented_id)
            matches = [row for row in q.scan('oauth_grants') if row['kind'] == 'refresh'
                       and row['resulting_credential_id'] == presented_id]
            if len(matches) != 1:
                return None
            refresh = matches[0]
        family = q.get('oauth_grants', (refresh['family_id'],)) if refresh['family_id'] else None
        if (family is None or family['kind'] != 'family' or family['revoked_at'] is not None
                or family['protocol_client_id'] != client_id or refresh['client_id'] != family['client_id']
                or refresh['agent_id'] != family['agent_id'] or refresh['user_id'] != family['user_id']):
            return None
        return (item['tenant_id'], family['grant_id'], family['agent_id'], kind, presented_id)

    found, version = store.read(None, lambda q: (locate(q), q.store_version))
    if found is None:
        return dict(status='ignored')
    tenant, family_id, agent_id, kind, presented_id = found
    is_claude = kind == 'claude_access'
    audit = Audit(str(uuid4()), now, 'agent', agent_id, 'credential' if is_claude else kind, presented_id,
                  'oauth_grant_revoke' if is_claude else 'oauth_family_revoke',
                  'credential' if is_claude else 'oauth_grant', family_id, 'success')

    def revoke(tx):
        if locate(tx) != found:
            deny()
        q = tx.scoped(tenant)
        if is_claude:
            _store_revoke_oauth(q, now, 'credential', presented_id)
            return dict(status='revoked')
        family = q.get('oauth_grants', (family_id,))
        q.put('oauth_grants', dict(family) | {'revoked_at': now})
        for row in q.scan('oauth_grants'):
            if row['kind'] != 'refresh' or row['family_id'] != family_id:
                continue
            if row['client_id'] != family['client_id'] or row['agent_id'] != agent_id or row['user_id'] != family['user_id']:
                deny()
            if row['revoked_at'] is None:
                q.put('oauth_grants', dict(row) | {'revoked_at': now})
            if row['resulting_credential_id'] is not None:
                credential = q.get('credentials', (row['resulting_credential_id'],))
                if credential is None or credential['kind'] != 'oauth' or credential['principal_id'] != agent_id:
                    deny()
                if credential['revoked_at'] is None:
                    q.put('credentials', dict(credential) | {'revoked_at': now})
        return dict(status='revoked')
    try:
        for attempt in range(3):
            try:
                return store.transact(None, version, audit, revoke)
            except StoreError as error:
                if str(error) != 'conflict' or attempt == 2:
                    raise
                current, version = store.read(None, lambda q: (locate(q), q.store_version))
                if current is None:
                    return dict(status='ignored')
                if current != found:
                    deny()
    except RuntimeRefusal as error:
        from .auth_native import _store_audit_refusal
        _store_audit_refusal(store, now, 'agent', agent_id, kind, presented_id,
                             'oauth_family_revoke', 'oauth_grant', family_id, error)
        raise


def _requested_actions(policy, params):
    """Tenant-independent request checks; the requested actions, else ``OAuthError``."""
    if (type(params) is not dict or any(type(v) is not str for v in params.values())
            or params.get('response_type') != 'code' or params.get('code_challenge_method') != 'S256'
            or not all(params.get(k) for k in ('client_id', 'redirect_uri', 'code_challenge'))):
        raise OAuthError(400, 'invalid_request')
    try:
        pkce('S256', params['code_challenge'])
    except IdentityValidationError:
        raise OAuthError(400, 'invalid_request') from None
    if params.get('resource', policy.resource) != policy.resource:
        raise OAuthError(400, 'invalid_target')
    try:
        requested = frozenset(scope_actions(params.get('scope')))
    except ValueError:
        raise OAuthError(400, 'invalid_scope') from None
    return requested


def _tenant_authorization(instance, tenant_id, policy, params, document, requested):
    """The request checked against one tenant's clients, inside the caller's read."""
    from .auth_oauth_values import CimdClient
    tenant = instance.get('tenants', (tenant_id,))
    if tenant is None or tenant['status'] != 'active':
        raise OAuthError(400, 'invalid_client')
    q = instance.scoped(tenant_id)
    rows = [r for r in q.scan('oauth_clients') if r['protocol_client_id'] == params['client_id']]
    client = rows[0] if len(rows) == 1 else None
    if document is not None:
        entry = policy.cimd(params['client_id'])
        if (type(document) is not CimdClient or entry is None or document.document_uri != params['client_id']
                or document.client_kind != entry.client_kind
                or client is not None and (client['registration_mode'] != 'cimd' or client['status'] != 'active')):
            raise OAuthError(400, 'invalid_client')
        kind, uris, allowed = document.client_kind, document.redirect_uris, frozenset(('read', 'write'))
        record_id = None if client is None else client['client_id']
        mode = 'cimd'
    else:
        if (client is None or client['status'] != 'active' or client['registration_mode'] != 'static'
                or not policy.static_clients or client['resource_uri'] != policy.resource):
            raise OAuthError(400, 'invalid_client')
        try:
            allowed = frozenset(scope_actions(client['scope']))
        except ValueError:
            raise OAuthError(400, 'invalid_client') from None
        kind, uris, record_id, mode = client['client_kind'], tuple(client['redirect_uris'].splitlines()), client['client_id'], 'static'
    try:
        rules = rules_for(uris, kind)
    except (ValueError, IdentityValidationError):
        raise OAuthError(400, 'invalid_client') from None
    if not redirect_allowed(rules, kind, params['redirect_uri']):
        raise OAuthError(400, 'invalid_request')
    granted = tuple(sorted(requested & allowed))
    if not granted:
        raise OAuthError(400, 'invalid_scope')
    dcr = getattr(policy, 'dcr', None)
    client_name = None
    if (mode == 'static' and kind == 'web_public' and dcr is not None and dcr.tenant_id == tenant_id
            and record_id == params['client_id'] and uris == (params['redirect_uri'],)
            and any(profile.client_id == record_id and profile.redirect_uri == uris[0] for profile in dcr.clients)):
        # Consent identifies the operator-approved destination without trusting the registration body.
        client_name = urlsplit(uris[0]).hostname
    return dict(client_record_id=record_id, client_document=document, client_kind=kind,
                redirect_uri=params['redirect_uri'], code_challenge=params['code_challenge'], actions=granted,
                state=params.get('state'), loopback_only=all(r.kind == 'native_loopback' for r in rules),
                client_id=params['client_id'], client_name=client_name, registration_mode=mode)


def store_oauth_authorization(store, tenant_id, policy, params, *, document=None):
    """Validate a request against one tenant without registering or mutating it."""
    requested = _requested_actions(policy, params)
    return store.read(None, lambda instance: _tenant_authorization(instance, tenant_id, policy, params, document, requested))


def store_oauth_preflight(store, policy, params, *, document=None):
    """Validate a request before any browser session exists (#2302); read only.

    No tenant is known before sign-in, so the request passes when at least one
    active tenant would accept it. The result only decides whether the consent
    page may offer sign-in; consent validates the request again against the
    session's own tenant, so this is never authority. When no tenant accepts,
    the first refusal that is not ``invalid_client`` wins (the client exists but
    the request does not fit it), else ``invalid_client``.
    """
    requested = _requested_actions(policy, params)
    def read(instance):
        refusal = None
        for tenant in instance.scan('tenants'):
            if tenant['status'] != 'active':
                continue
            try:
                return _tenant_authorization(instance, tenant['tenant_id'], policy, params, document, requested)
            except OAuthError as error:
                if refusal is None or refusal.error == 'invalid_client':
                    refusal = error
        raise refusal or OAuthError(400, 'invalid_client')
    return store.read(None, read)


def store_oauth_consent(store, cookie, csrf, now, parent, policy, request, selection, spaces, *, profile_check=None, document=None):
    """Issue a code and any new owned agent/grants in one selected-tenant transaction.

    OIDC sessions require a caller-supplied check of the persisted proof profile
    against the current provider configuration. A missing check fails closed.
    CIMD metadata must be produced by the policy-bound verified fetcher.
    """
    import json
    from uuid import UUID
    from .auth_native import _store_human_transaction
    from .auth_policy import deny, store_agent_actions, store_user_actions
    if (type(request) is not dict or set(request) != {'client_id', 'redirect_uri', 'code_challenge', 'scope'}
            or any(type(v) is not str for v in request.values()) or type(selection) is not dict
            or set(selection) not in ({'new_agent_name'}, {'agent_id', 'expected_association_revision'})
            or type(spaces) is not tuple or any(type(s) is not str or not s for s in spaces)
            or len(spaces) > 64 or len(spaces) != len(set(spaces))
            or profile_check is not None and not callable(profile_check)):
        deny()
    try:
        parent_uuid = UUID(parent)
        if str(parent_uuid) != parent:
            deny()
        pkce('S256', request['code_challenge'])
        requested = frozenset(scope_actions(request['scope']))
    except (ValueError, TypeError, IdentityValidationError):
        deny()
    new = 'new_agent_name' in selection
    if new:
        name = normalize_display_name(selection['new_agent_name'], 128)
        if name is None or not spaces:
            deny()
        agent_id = str(uuid5(parent_uuid, 'oauth-agent'))
    else:
        agent_id = selection['agent_id']
        if (type(agent_id) is not str or type(selection['expected_association_revision']) is not int
                or selection['expected_association_revision'] < 1 or spaces):
            deny()
    code_id = str(uuid5(parent_uuid, 'oauth-code'))
    code = 'hmc_' + secrets.token_urlsafe(32)
    from .auth_oauth_values import CimdClient
    if document is not None and (type(document) is not CimdClient or document.document_uri != request['client_id']):
        deny()
    request_digest = sha256(encode([request, selection, list(spaces), asdict(document) if document else None])).hexdigest()
    def eligible(tx, session):
        return (utc(session['authentication_at']) <= utc(now) < utc(session['authentication_at']) + timedelta(seconds=CONSENT_AUTHENTICATION_SECONDS)
                and (session['connection_id'] is None or profile_check is not None and profile_check(tx, session)))
    def issue(tx, session):
        q = tx.scoped(session['tenant_id'])
        clients = [c for c in q.scan('oauth_clients') if c['protocol_client_id'] == request['client_id']]
        client = clients[0] if len(clients) == 1 else None
        if document is not None:
            entry = policy.cimd(document.document_uri)
            if (entry is None or entry.client_kind != document.client_kind
                    or client is not None and (client['registration_mode'] != 'cimd' or client['status'] != 'active')):
                deny()
            identifier = client['client_id'] if client else str(uuid5(parent_uuid, 'oauth-cimd-client'))
            model = _client_row({}, identifier, document.document_uri, 'cimd', document.client_kind,
                                document.redirect_uris, ('read', 'write'), document.metadata_sha256,
                                policy.sha256, policy.resource)
            desired = dict(client_id=identifier, tenant_id=session['tenant_id'], protocol_client_id=document.document_uri,
                client_kind=document.client_kind, registration_mode='cimd', redirect_uris='\n'.join(document.redirect_uris),
                scope=scope_text(('read', 'write')), resource_uri=policy.resource, policy_sha256=client_policy_sha256(model),
                metadata_sha256=document.metadata_sha256, revision=1 if client is None else client['revision'], status='active')
            if client is None or dict(client) != desired:
                if client is not None:
                    desired['revision'] += 1
                q.put('oauth_clients', desired)
            client = desired
        elif client is not None and client['registration_mode'] == 'cimd':
            deny()  # A current fetched and validated document is required.
        candidate = dict(redirect_uri=request['redirect_uri'], scope=request['scope'])
        if (client is None or client['status'] != 'active' or not _store_client_permitted(policy, client, candidate)):
            deny()
        if new:
            if q.get('agents', (agent_id,)) is not None:
                deny()
            q.put('agents', dict(agent_id=agent_id, tenant_id=session['tenant_id'], name=name, revision=1,
                                 kind='owned', status='active', owner_user_id=session['user_id']))
            for space_id in spaces:
                allowed = store_user_actions(q, session['user_id'], space_id) & requested
                level = 'write' if 'write' in allowed else 'read' if 'read' in allowed else None
                if level is None:
                    deny()
                q.put('grants', dict(grant_id=str(uuid5(parent_uuid, 'oauth-space:' + space_id)),
                    tenant_id=session['tenant_id'], subject_kind='agent', subject_id=agent_id,
                    scope_kind='space', scope_id=space_id, level=level, created_by=session['user_id'], revoked_at=None))
        else:
            agent = q.get('agents', (agent_id,))
            if (agent is None or agent['kind'] != 'owned' or agent['status'] != 'active'
                    or agent['owner_user_id'] != session['user_id']
                    or agent['revision'] != selection['expected_association_revision']
                    or not any(store_agent_actions(tx, session['tenant_id'], agent_id, s['space_id']) & requested
                               for s in q.scan('spaces'))):
                deny()
        end = min(utc(now) + timedelta(seconds=policy.code_lifetime_seconds), utc(session['expires_at']),
                  utc(session['authentication_at']) + timedelta(seconds=CONSENT_AUTHENTICATION_SECONDS)).strftime(ALWAYS)
        if end <= now:
            deny()
        q.put('oauth_grants', dict(grant_id=code_id, tenant_id=session['tenant_id'], client_id=client['client_id'],
            user_id=session['user_id'], agent_id=agent_id, kind='code', secret_hash=bearer_hash(code),
            session_id=session['session_id'], family_id=None, parent_id=None, replacement_id=None,
            redirect_uri=request['redirect_uri'], code_challenge=request['code_challenge'], scope=scope_text(tuple(sorted(requested))),
            resource_uri=policy.resource, issuer=policy.issuer, audience=policy.resource,
            protocol_client_id=client['protocol_client_id'], policy_sha256=client['policy_sha256'],
            client_revision=client['revision'], issued_at=now, expires_at=end, original_not_after=end,
            consumed_at=None, revoked_at=None, resulting_credential_id=None))
        return dict(status='committed', agent_id=agent_id, code=code)
    def public(result):
        return json.dumps({'status': result['status'], 'agent_id': result['agent_id']}, sort_keys=True, separators=(',', ':'))
    return _store_human_transaction(store, cookie, csrf, now, parent, 'oauth_consent', 'oauth_grant', code_id,
                                    issue, retry=(request_digest, public), session_check=eligible)


def _store_client_permitted(policy, client, grant):
    """Apply the current server policy to an already registered client."""
    try:
        if client['resource_uri'] != policy.resource:
            return False
        if client['registration_mode'] == 'static':
            if not policy.static_clients:
                return False
        elif client['registration_mode'] == 'cimd':
            entry = policy.cimd(client['protocol_client_id'])
            if entry is None or entry.client_kind != client['client_kind']:
                return False
        else:
            return False
        return (redirect_allowed(rules_for(tuple(client['redirect_uris'].splitlines()), client['client_kind']),
                                 client['client_kind'], grant['redirect_uri'])
                and set(scope_actions(grant['scope'])) <= set(scope_actions(client['scope'])))
    except (ValueError, IdentityValidationError):
        return False


def store_exchange_code(store, form, now, policy):
    """Exchange a PKCE-bound code once; proven reuse closes its family."""
    from hivemind_authority.protocol import Audit, StoreError
    from .auth_policy import deny
    if 'scope' in form:
        raise OAuthError(400, 'invalid_request')
    code = form['code']
    challenge = code_verifier(form['code_verifier'])
    if len(code) > 512 or not code.startswith('hmc_') or challenge is None:
        raise OAuthError(400, 'invalid_grant')
    admitted = None
    def inspect(instance):
        nonlocal admitted
        row = instance.resolve('oauth_grant', bearer_hash(code))
        if (row is None or row['kind'] != 'code' or row['protocol_client_id'] != form['client_id']
                or row['redirect_uri'] != form['redirect_uri'] or row['code_challenge'] is None
                or not hmac.compare_digest(row['code_challenge'], challenge)):
            raise OAuthError(400, 'invalid_grant')
        q = instance.scoped(row['tenant_id'])
        if row['consumed_at'] is not None:
            return dict(row), True
        tenant, client = instance.get('tenants', (row['tenant_id'],)), q.get('oauth_clients', (row['client_id'],))
        agent, user = q.get('agents', (row['agent_id'],)), q.get('users', (row['user_id'],))
        if (tenant is None or tenant['status'] != 'active'
                or user is None or user['status'] != 'active' or agent is None or agent['status'] != 'active'
                or agent['kind'] != 'owned' or agent['owner_user_id'] != row['user_id']
                or row['revoked_at'] is not None or not row['issued_at'] <= now < row['expires_at']):
            raise OAuthError(400, 'invalid_grant')
        admitted = (row['agent_id'], row['grant_id'])
        if (client is None or client['status'] != 'active'
                or row['issuer'] != policy.issuer or row['audience'] != policy.resource
                or row['resource_uri'] != policy.resource or client['resource_uri'] != policy.resource
                or row['protocol_client_id'] != client['protocol_client_id']
                or row['client_revision'] != client['revision'] or row['policy_sha256'] != client['policy_sha256']):
            raise OAuthError(400, 'invalid_grant')
        if not _store_client_permitted(policy, client, row):
            raise OAuthError(400, 'invalid_grant')
        families, own = q.oauth_live_family_counts(row['agent_id'], now)
        if families >= policy.max_active_families or own >= policy.max_active_families_per_agent:
            raise OAuthError(503, 'temporarily_unavailable')
        return dict(row), False
    def read_checked():
        nonlocal admitted
        admitted = None
        try:
            return store.read(None, lambda q: (inspect(q), q.store_version))
        except OAuthError as error:
            if admitted is not None:
                from .auth_native import _store_audit_refusal
                _store_audit_refusal(store, now, 'agent', admitted[0], 'oauth_code', admitted[1],
                                     'oauth_exchange', 'oauth_grant', admitted[1], error, reason=error.error)
            raise
    (row, replay), version = read_checked()
    if replay:
        family_id = row['replacement_id']
        family = store.read(row['tenant_id'], lambda q: q.get('oauth_grants', (family_id,))) if family_id is not None else None
        if family is not None and family['kind'] == 'family' and family['revoked_at'] is None:
            audit = Audit(str(uuid4()), now, 'agent', row['agent_id'], 'oauth_code', row['grant_id'],
                          'oauth_family_revoke', 'oauth_grant', family_id, 'success')
            def revoke(tx):
                live, repeated = inspect(tx)
                if not repeated or live != row:
                    deny()
                family = tx.scoped(row['tenant_id']).get('oauth_grants', (family_id,))
                if (family is None or family['kind'] != 'family' or any(family[k] != row[k] for k in ('client_id', 'agent_id', 'user_id'))):
                    deny()
                if family['revoked_at'] is None:
                    _store_revoke_oauth(tx.scoped(row['tenant_id']), now, 'oauth_grant', family_id)
            try:
                store.transact(None, version, audit, revoke)
            except (StoreError, RuntimeRefusal):
                raise OAuthError(503, 'temporarily_unavailable') from None
        raise OAuthError(400, 'invalid_grant')
    family_id, refresh_id, credential_id = (str(uuid4()) for _ in range(3))
    access, refresh = 'hm_' + secrets.token_urlsafe(32), 'hmr_' + secrets.token_urlsafe(32)
    family_end = later(now, policy.family_lifetime_seconds)
    access_end = min(utc(later(now, policy.access_lifetime_seconds)), utc(family_end)).strftime(ALWAYS)
    audit = Audit(str(uuid4()), now, 'agent', row['agent_id'], 'oauth_code', row['grant_id'],
                  'oauth_exchange', 'oauth_grant', row['grant_id'], 'success')
    def exchange(tx):
        current, repeated = inspect(tx)
        if repeated or current != row:
            deny()
        q = tx.scoped(row['tenant_id'])
        q.put('credentials', dict(credential_id=credential_id, tenant_id=row['tenant_id'], kind='oauth',
            principal_kind='agent', principal_id=row['agent_id'], secret_hash=bearer_hash(access), not_after=access_end, revoked_at=None))
        family = row | dict(grant_id=family_id, kind='family', secret_hash=None, family_id=None, parent_id=row['grant_id'],
            replacement_id=None, code_challenge=None, issued_at=now, expires_at=family_end, original_not_after=family_end,
            consumed_at=None, resulting_credential_id=None)
        q.put('oauth_grants', family)
        q.put('oauth_grants', family | dict(grant_id=refresh_id, kind='refresh', secret_hash=bearer_hash(refresh),
            family_id=family_id, parent_id=None, resulting_credential_id=credential_id))
        q.put('oauth_grants', row | {'consumed_at': now, 'replacement_id': family_id})
    for attempt in range(3):
        try:
            store.transact(None, version, audit, exchange)
            break
        except StoreError as error:
            if str(error) != 'conflict' or attempt == 2:
                raise OAuthError(503, 'temporarily_unavailable') from None
            (current, repeated), version = read_checked()
            if repeated:
                return store_exchange_code(store, form, now, policy)
            if current != row:
                error = OAuthError(400, 'invalid_grant')
                from .auth_native import _store_audit_refusal
                _store_audit_refusal(store, now, 'agent', row['agent_id'], 'oauth_code', row['grant_id'],
                                     'oauth_exchange', 'oauth_grant', row['grant_id'], error, reason=error.error)
                raise error
        except RuntimeRefusal:
            raise OAuthError(503, 'temporarily_unavailable') from None
        except OAuthError as error:
            if admitted is not None:
                from .auth_native import _store_audit_refusal
                _store_audit_refusal(store, now, 'agent', admitted[0], 'oauth_code', admitted[1],
                                     'oauth_exchange', 'oauth_grant', admitted[1], error, reason=error.error)
            raise
    return dict(access_token=access, refresh_token=refresh, token_type='Bearer',
                expires_in=max(0, int((utc(access_end) - utc(now)).total_seconds())), scope=row['scope'])


def store_refresh_token(store, form, now, policy):
    """Rotate one refresh token, rejecting a proven replay by closing its family."""
    from hivemind_authority.protocol import Audit, StoreError
    from .auth_policy import store_oauth_scope
    token = form['refresh_token']
    if len(token) > 512 or not token.startswith('hmr_'):
        raise OAuthError(400, 'invalid_grant')
    try:
        requested = frozenset(scope_actions(form['scope'])) if 'scope' in form else None
    except ValueError:
        raise OAuthError(400, 'invalid_scope') from None
    digest = bearer_hash(token)
    admitted = None

    def inspect(instance):
        nonlocal admitted
        row = instance.resolve('oauth_grant', digest)
        if row is None or row['kind'] != 'refresh' or row['family_id'] is None:
            raise OAuthError(400, 'invalid_grant')
        tenant = instance.get('tenants', (row['tenant_id'],))
        q = instance.scoped(row['tenant_id'])
        family = q.get('oauth_grants', (row['family_id'],))
        if (family is None or family['kind'] != 'family' or family['protocol_client_id'] != form['client_id']
                or family['client_id'] != row['client_id'] or family['agent_id'] != row['agent_id']
                or family['user_id'] != row['user_id']):
            raise OAuthError(400, 'invalid_grant')
        if row['consumed_at'] is not None and family['revoked_at'] is None:
            return dict(row), dict(family), None, True
        client = q.get('oauth_clients', (row['client_id'],))
        agent = q.get('agents', (row['agent_id'],))
        user = q.get('users', (row['user_id'],))
        if (tenant is None or tenant['status'] != 'active'
                or user is None or user['status'] != 'active' or agent is None or agent['status'] != 'active'
                or agent['kind'] != 'owned' or agent['owner_user_id'] != row['user_id']
                or row['revoked_at'] is not None or family['revoked_at'] is not None
                or now >= row['expires_at'] or now >= family['expires_at'] or now >= family['original_not_after']):
            raise OAuthError(400, 'invalid_grant')
        admitted = (row['agent_id'], row['grant_id'])
        if (client is None or client['status'] != 'active'
                or family['issuer'] != policy.issuer or family['audience'] != policy.resource
                or family['resource_uri'] != policy.resource or family['protocol_client_id'] != client['protocol_client_id']
                or family['client_revision'] != client['revision'] or family['policy_sha256'] != client['policy_sha256']
                or not _store_client_permitted(policy, client, family)
                or any(row[key] != family[key] for key in ('issuer', 'audience', 'resource_uri',
                       'protocol_client_id', 'client_revision', 'policy_sha256'))):
            raise OAuthError(400, 'invalid_grant')
        try:
            store_oauth_scope(q, row, family, client)
            allowed = frozenset(scope_actions(family['scope']))
        except RuntimeRefusal:
            raise OAuthError(400, 'invalid_grant') from None
        if requested is not None and not requested <= allowed:
            raise OAuthError(400, 'invalid_scope')
        return dict(row), dict(family), allowed if requested is None else requested, False

    def read_checked():
        nonlocal admitted
        admitted = None
        try:
            return store.read(None, lambda q: (inspect(q), q.store_version))
        except OAuthError as error:
            if admitted is not None:
                from .auth_native import _store_audit_refusal
                _store_audit_refusal(store, now, 'agent', admitted[0], 'oauth_refresh', admitted[1],
                                     'oauth_refresh', 'oauth_grant', admitted[1], error, reason=error.error)
            raise

    (row, family, actions, replay), version = read_checked()
    if replay:
        try:
            store_revoke_family(store, token, form['client_id'], now)
        except (StoreError, RuntimeRefusal):
            raise OAuthError(503, 'temporarily_unavailable') from None
        raise OAuthError(400, 'invalid_grant')
    access_end = min(utc(later(now, policy.access_lifetime_seconds)), utc(family['original_not_after']),
                     utc(family['expires_at'])).strftime(ALWAYS)
    access, refresh = 'hm_' + secrets.token_urlsafe(32), 'hmr_' + secrets.token_urlsafe(32)
    credential_id, refresh_id = str(uuid4()), str(uuid4())
    audit = Audit(str(uuid4()), now, 'agent', row['agent_id'], 'oauth_refresh', row['grant_id'],
                  'oauth_refresh', 'oauth_grant', row['grant_id'], 'success')

    def rotate(tx):
        current, current_family, current_actions, current_replay = inspect(tx)
        if current != row or current_family != family or current_actions != actions or current_replay:
            raise OAuthError(400, 'invalid_grant')
        q = tx.scoped(row['tenant_id'])
        q.put('credentials', dict(credential_id=credential_id, tenant_id=row['tenant_id'], kind='oauth',
            principal_kind='agent', principal_id=row['agent_id'], secret_hash=bearer_hash(access),
            not_after=access_end, revoked_at=None))
        child = dict(row) | dict(grant_id=refresh_id, secret_hash=bearer_hash(refresh), parent_id=row['grant_id'],
            replacement_id=None, scope=scope_text(tuple(sorted(actions))), issued_at=now,
            expires_at=family['expires_at'], consumed_at=None, revoked_at=None, resulting_credential_id=credential_id)
        q.put('oauth_grants', child)
        q.put('oauth_grants', dict(row) | {'consumed_at': now, 'replacement_id': refresh_id})
    for attempt in range(3):
        try:
            store.transact(None, version, audit, rotate)
            break
        except StoreError as error:
            if str(error) != 'conflict' or attempt == 2:
                raise OAuthError(503, 'temporarily_unavailable') from None
            try:
                (current, current_family, current_actions, replay), version = read_checked()
                if replay:
                    store_revoke_family(store, token, form['client_id'], now)
                    error = OAuthError(400, 'invalid_grant')
                    from .auth_native import _store_audit_refusal
                    _store_audit_refusal(store, now, 'agent', row['agent_id'], 'oauth_refresh', row['grant_id'],
                                         'oauth_refresh', 'oauth_grant', row['grant_id'], error, reason=error.error)
                    raise error
                if current != row or current_family != family or current_actions != actions:
                    error = OAuthError(400, 'invalid_grant')
                    from .auth_native import _store_audit_refusal
                    _store_audit_refusal(store, now, 'agent', row['agent_id'], 'oauth_refresh', row['grant_id'],
                                         'oauth_refresh', 'oauth_grant', row['grant_id'], error, reason=error.error)
                    raise error
            except (StoreError, RuntimeRefusal):
                raise OAuthError(503, 'temporarily_unavailable') from None
        except RuntimeRefusal:
            raise OAuthError(503, 'temporarily_unavailable') from None
        except OAuthError as error:
            if admitted is not None:
                from .auth_native import _store_audit_refusal
                _store_audit_refusal(store, now, 'agent', admitted[0], 'oauth_refresh', admitted[1],
                                     'oauth_refresh', 'oauth_grant', admitted[1], error, reason=error.error)
            raise
    return dict(access_token=access, refresh_token=refresh, token_type='Bearer',
                expires_in=max(0, int((utc(access_end) - utc(now)).total_seconds())),
                scope=scope_text(tuple(sorted(actions))))


class OAuthError(Exception):
    """Protocol refusal surfaced by the HTTP adapter with an RFC error code."""

    def __init__(self, status, error):
        super().__init__(error)
        self.status, self.error = status, error


def later(stamp, seconds):
    return (utc(stamp) + timedelta(seconds=seconds)).strftime(ALWAYS)


def bearer_hash(secret):
    return 'sha256:' + sha256(secret.encode()).hexdigest()


def client_policy_sha256(row):
    """Fingerprint of the admission-relevant client policy at one revision."""
    row = row if type(row) is dict else asdict(row)
    keys = ('client_kind', 'auth_method', 'redirect_rules', 'resources', 'allowed_scopes', 'pkce_method')
    return sha256(encode(dict({k: row[k] for k in keys},
                              metadata_sha256=row['metadata_source']['metadata_sha256']))).hexdigest()


def static_metadata_sha256(action):
    return sha256(encode(dict(client_kind=action.client_kind, redirect_uris=list(action.redirect_uris),
                              actions=list(action.actions)))).hexdigest()


def _scopes(actions):
    return dict(actions=list(actions), capability_flags=[], operator_scope='none')


def _client_row(common, record_id, protocol_id, mode, kind, uris, actions, metadata_sha256, policy_sha256, resource):
    return dict(common, client_record_id=record_id, protocol_client_id=protocol_id, status='active',
        registration_mode=mode, client_kind=kind, auth_method='none', auth_secret_ref=None,
        public_verification=None, redirect_rules=[asdict(r) for r in rules_for(uris, kind)],
        resources=[resource], allowed_scopes=_scopes(actions), pkce_method='S256',
        metadata_source=dict(kind=mode, metadata_sha256=metadata_sha256,
            document_uri=protocol_id if mode == 'cimd' else None, registration_operation_id=None),
        operator_registration_policy_sha256=policy_sha256)


class OAuthAuthority:
    def __init__(self, runtime, policy, proxy_url=None, *, fetch=None):
        from .auth_claude_assertion import ClaudeAssertionVerifier
        self.runtime, self.policy, self.proxy_url = runtime, policy, proxy_url
        self.fetch = fetch or self._fetch
        self.claude_verifier = ClaudeAssertionVerifier(proxy_url)
        runtime.native.oauth = self

    @property
    def native(self):
        return self.runtime.native

    def now(self):
        return self.runtime.clock()

    # ---------------------------------------------------------------- operations

    async def authorization(self, params, *, tenant_id=None):
        """Validate an authorization request and resolve its client; no write."""
        self._checked(params)
        if getattr(self.runtime, 'authority', None) is not None:
            if type(tenant_id) is not str:
                raise OAuthError(400, 'invalid_client')
            return await self._resolved(params, lambda document: store_oauth_authorization(
                self.runtime.authority, tenant_id, self.policy, params, document=document))
        raise OAuthError(503, 'temporarily_unavailable')

    async def preflight(self, params):
        """Validate a request before any browser session exists (#2302); no write.

        The same checks as ``authorization`` in the same order, but against any
        active tenant (``store_oauth_preflight``): it only lets the consent page
        offer sign-in, and consent validates again against the session's tenant.
        """
        self._checked(params)
        if getattr(self.runtime, 'authority', None) is not None:
            return await self._resolved(params, lambda document: store_oauth_preflight(
                self.runtime.authority, self.policy, params, document=document))
        raise OAuthError(503, 'temporarily_unavailable')

    def _checked(self, params):
        p = self.policy
        if (type(params) is not dict or any(type(v) is not str for v in params.values())
                or params.get('response_type') != 'code' or params.get('code_challenge_method') != 'S256'
                or not all(k in params for k in ('client_id', 'redirect_uri', 'code_challenge'))):
            raise OAuthError(400, 'invalid_request')
        try:
            pkce('S256', params['code_challenge'])
        except IdentityValidationError:
            raise OAuthError(400, 'invalid_request') from None
        if params.get('resource', p.resource) != p.resource:
            raise OAuthError(400, 'invalid_target')
        try:
            scope_actions(params.get('scope'))
        except ValueError:
            raise OAuthError(400, 'invalid_scope') from None

    async def _resolved(self, params, validate):
        """Fetch a listed CIMD document through the pinned transport, then ``validate`` in the store."""
        entry, document, name = self.policy.cimd(params['client_id']), None, None
        if entry is not None:
            try:
                body = await self.fetch(entry)
                document, name = cimd_document(entry, body), cimd_display_name(body)
            except (ControlError, IdentityValidationError):
                raise OAuthError(400, 'invalid_client') from None
        from hivemind_authority.protocol import StoreError
        try:
            # The validation read runs off the event loop (#2302 R1-F1): a cookie-less
            # GET reaches it before any authentication, and a slow store must not
            # stall unrelated requests on this worker.
            result = await offload_read(self.runtime.authority, validate, document)
        except StoreError:
            raise OAuthError(503, 'temporarily_unavailable') from None
        if name is not None:
            result['client_name'] = name
        return result

    async def consent(self, parent, secret, params, selection, resources, *, csrf=None, profile_check=None):
        """#707 supplies the session secret after its carrier/CSRF checks; never IDs alone.

        Returns the redirect carrying ``code``, ``state`` and ``iss`` exactly once.
        """
        from urllib.parse import urlencode
        if getattr(self.runtime, 'authority', None) is not None:
            from hivemind_authority.protocol import StoreError
            from .auth_policy import store_admit
            if (type(secret) is not str or type(csrf) is not str or type(resources) is not tuple
                    or type(selection) is not dict or set(selection) not in
                    ({'agent_id', 'expected_association_revision'}, {'new_agent_name'})):
                raise OAuthError(400, 'access_denied')
            try:
                identity = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: store_admit(q, 'session', bearer_hash(secret), self.runtime.clock())))
                if identity.tenant_id is None:
                    raise OAuthError(400, 'login_required')
                authorized = await self.authorization(params, tenant_id=identity.tenant_id)
                if any(type(item) is not ResourceCeilingValue or item.resource_kind != 'space' for item in resources):
                    raise OAuthError(400, 'invalid_request')
                spaces = tuple(item.resource_id for item in resources) if 'new_agent_name' in selection else ()
                request = dict(client_id=authorized['client_id'], redirect_uri=authorized['redirect_uri'],
                               code_challenge=authorized['code_challenge'], scope=scope_text(authorized['actions']))
                result = store_oauth_consent(self.runtime.authority, secret, csrf, self.runtime.clock(), parent,
                    self.policy, request, selection, spaces, profile_check=profile_check, document=authorized['client_document'])
            except (ControlError, RuntimeRefusal, IdentityValidationError):
                raise OAuthError(400, 'access_denied') from None
            except StoreError:
                raise OAuthError(503, 'temporarily_unavailable') from None
            code = result.get('code')
            if code is None:
                return dict(result, redirect=None)
            query = dict(code=code, iss=self.policy.issuer)
            if authorized['state'] is not None:
                query['state'] = authorized['state']
            separator = '&' if '?' in authorized['redirect_uri'] else '?'
            return dict(status=result['status'], agent_id=result['agent_id'], secret=None,
                        redirect=authorized['redirect_uri'] + separator + urlencode(query))
        raise OAuthError(503, 'temporarily_unavailable')

    async def token(self, form):
        """RFC 6749 token endpoint for public clients (PKCE, rotation, no client secret)."""
        grant = form.get('grant_type')
        if grant == JWT_BEARER and self._claude_client() is not None:
            return await self._claude_token(form)
        if grant == 'authorization_code':
            fields = {'grant_type', 'code', 'redirect_uri', 'client_id', 'code_verifier'}
        elif grant == 'refresh_token':
            fields = {'grant_type', 'refresh_token', 'client_id'}
        else:
            raise OAuthError(400, 'invalid_request' if grant is None else 'unsupported_grant_type')
        if not fields <= set(form) or not set(form) <= fields | {'resource', 'scope'}:
            raise OAuthError(400, 'invalid_request')
        if form.get('resource', self.policy.resource) != self.policy.resource:
            raise OAuthError(400, 'invalid_target')
        if getattr(self.runtime, 'authority', None) is not None:
            handler = store_refresh_token if grant == 'refresh_token' else store_exchange_code
            from hivemind_authority.protocol import StoreError
            try:
                return handler(self.runtime.authority, form, self.runtime.clock(), self.policy)
            except StoreError:
                raise OAuthError(503, 'temporarily_unavailable') from None
        raise OAuthError(503, 'temporarily_unavailable')

    def _claude_client(self):
        entry = self.policy.cimd(CLAUDE_CLIENT)
        return entry if entry is not None and entry.client_kind == 'web_public' else None

    async def _claude_token(self, form):
        from hivemind_authority.protocol import StoreError
        from .auth_claude_exchange import claude_scope, store_exchange_claude
        from .auth_claude_trust import resolve_claude_trust
        from .auth_oidc_flows import _store_call
        from .auth_oidc_transport import FetchRefusal
        required = {'grant_type', 'client_id', 'assertion'}
        if not required <= form.keys() or not form.keys() <= required | {'scope', 'resource'}:
            raise OAuthError(400, 'invalid_request')
        if form['client_id'] != CLAUDE_CLIENT:
            raise OAuthError(400, 'invalid_client')
        if form.get('resource', self.policy.resource) != self.policy.resource:
            raise OAuthError(400, 'invalid_target')
        store = getattr(self.runtime, 'authority', None)
        if store is None:
            raise OAuthError(503, 'temporarily_unavailable')
        try:
            trust = await offload_read(store, store.read, None, lambda q: resolve_claude_trust(q, form['assertion']))
            proof = await self.claude_verifier.verify(form['assertion'], trust, self.policy.issuer, CLAUDE_CLIENT,
                                                      lambda: utc(self.now()).replace(tzinfo=timezone.utc).timestamp())
            try:
                actions = claude_scope(form.get('scope'), proof.scope)
            except ValueError:
                raise OAuthError(400, 'invalid_scope') from None
            entry = self._claude_client()
            document = cimd_document(entry, await self.fetch(entry))
            return await _store_call(store, store_exchange_claude, store, proof, document, self.policy, actions, self.now)
        except (FetchRefusal, RuntimeRefusal):
            raise OAuthError(400, 'invalid_grant') from None
        except StoreError:
            raise OAuthError(503, 'temporarily_unavailable') from None
        except (ControlError, IdentityValidationError):
            raise OAuthError(400, 'invalid_client') from None

    async def revoke(self, form):
        """RFC 7009: possession of a refresh or access token closes its whole family."""
        fields = {'token', 'client_id'}
        if not fields <= set(form) or not set(form) <= fields | {'token_type_hint'}:
            raise OAuthError(400, 'invalid_request')
        token = form['token']
        if getattr(self.runtime, 'authority', None) is not None:
            from hivemind_authority.protocol import StoreError
            try:
                return store_revoke_family(self.runtime.authority, token, form['client_id'], self.runtime.clock())
            except (StoreError, RuntimeRefusal):
                raise OAuthError(503, 'temporarily_unavailable') from None
        raise OAuthError(503, 'temporarily_unavailable')

    @property
    def dcr_enabled(self):
        return self.policy.static_clients and getattr(self.policy, 'dcr', None) is not None

    async def _dcr_profile(self, policy, profiles):
        from hivemind_authority.protocol import StoreError

        store = getattr(self.runtime, 'authority', None)
        if store is None:
            raise OAuthError(503, 'temporarily_unavailable')
        try:
            return await offload_read(store, store.read, None, lambda instance: _active_dcr_profile(
                instance, policy.dcr.tenant_id, policy.resource, profiles))
        except (StoreError, RuntimeRefusal):
            raise OAuthError(503, 'temporarily_unavailable') from None

    async def dcr_registration_available(self):
        if not self.dcr_enabled:
            return False
        policy = self.policy
        try:
            return await self._dcr_profile(policy, policy.dcr.clients) is not None
        except OAuthError:
            return False  # Discovery can still describe the established OAuth modes.

    async def dcr_register(self, body):
        if not self.dcr_enabled:
            raise OAuthError(404, 'not_found')
        policy = self.policy
        try:
            request = dcr_registration_metadata(body)
        except ValueError as error:
            raise OAuthError(400, str(error)) from None
        if (request.token_endpoint_auth_method not in (None, 'none')
                or 'authorization_code' not in request.grant_types or not set(request.grant_types) <= set(DCR_GRANTS)
                or request.response_types != ('code',)):
            raise OAuthError(400, 'invalid_client_metadata')
        profiles = tuple(profile for profile in policy.dcr.clients if (profile.redirect_uri,) == request.redirect_uris)
        found = await self._dcr_profile(policy, profiles) if profiles else None
        if found is None:
            raise OAuthError(400, 'invalid_redirect_uri')
        profile, actions = found
        if request.scope is not None:
            try:
                requested_actions = scope_actions(request.scope)
            except ValueError:
                raise OAuthError(400, 'invalid_client_metadata') from None
            # This public client is shared. Advertise only its durable scope ceiling.
            if requested_actions != actions:
                raise OAuthError(400, 'invalid_client_metadata')
        return dict(client_id=profile.client_id, redirect_uris=[profile.redirect_uri],
            token_endpoint_auth_method='none', grant_types=list(DCR_GRANTS), response_types=['code'],
            scope=scope_text(actions))

    def metadata(self, *, registration_available=False):
        p = self.policy
        grants = list(DCR_GRANTS)
        if self._claude_client() is not None:
            grants.append(JWT_BEARER)
        metadata = dict(issuer=p.issuer, authorization_endpoint=p.issuer + '/oauth/authorize',
            token_endpoint=p.issuer + '/oauth/token', revocation_endpoint=p.issuer + '/oauth/revoke',
            response_types_supported=['code'], grant_types_supported=grants,
            code_challenge_methods_supported=['S256'], token_endpoint_auth_methods_supported=['none'],
            revocation_endpoint_auth_methods_supported=['none'], scopes_supported=sorted(SCOPES),
            client_id_metadata_document_supported=bool(p.cimd_documents),
            authorization_response_iss_parameter_supported=True)
        if registration_available:
            metadata['registration_endpoint'] = p.issuer + '/oauth/register'
        return metadata

    def resource_metadata(self):
        p = self.policy
        return dict(resource=p.resource, authorization_servers=[p.issuer], scopes_supported=sorted(SCOPES),
                    bearer_methods_supported=['header'])

    async def _fetch(self, entry):
        import httpx2
        from .auth_oidc_transport import OidcTransport, FetchRefusal
        policy = NetworkFetchPolicy((endpoint_origin(entry.client_id),), (), 0, 5, 64 * 1024)
        try:
            async with httpx2.AsyncClient(transport=OidcTransport(policy, self.proxy_url),
                                          trust_env=False, follow_redirects=False) as client:
                response = await client.get(entry.client_id, headers={'Accept': 'application/json'})
        except (FetchRefusal, httpx2.HTTPError, OSError):
            raise ControlError('control_input') from None
        kind = response.headers.get('content-type', '').split(';')[0].strip().lower()
        if response.status_code != 200 or kind != 'application/json':
            raise ControlError('control_input')
        return response.content
