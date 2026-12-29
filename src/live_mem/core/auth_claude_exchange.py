"""Native Claude assertion exchange, admission and audited agent provisioning."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import secrets
from uuid import uuid4, uuid5, NAMESPACE_URL

from hivemind_authority.claude import claude_agent_id
from hivemind_authority.protocol import Audit, StoreError
from hivemind_identity._directory_validation import utc
from hivemind_identity.email import same_email_key
from hivemind_identity.values import IdentityValidationError

from .auth_browser import hashed
from .auth_claude_assertion import CLOCK_SKEW_SECONDS
from .auth_claude_domains import claude_domain_admitted
from .auth_claude_trust import current_claude_trust
from .auth_email import CLAUDE_RECORDED_EMAIL_ORIGINS, normalized_email
from .auth_oauth_values import SCOPES, scope_actions, scope_text
from .auth_oidc_transport import FetchRefusal
from .auth_policy import RuntimeRefusal, deny
from .canonical_json import encode


CLAUDE_CLIENT = 'https://claude.ai/oauth/mcp-oauth-client-metadata'
JWT_BEARER = 'urn:ietf:params:oauth:grant-type:jwt-bearer'
CLAUDE_AGENT_NAME = 'claude-auto-connect'
MAX_ACCESS_SECONDS = 900
STAMP = '%Y-%m-%dT%H:%M:%S.%fZ'


def _verified_member(instance, q, user):
    if user['status'] != 'active':
        deny()
    provisioned = q.get('claude_provisioned_users', (user['user_id'],))
    if provisioned is not None:
        if q.get('tenant_members', (provisioned['tenant_id'], user['user_id'])) is None:
            deny()
        return provisioned
    # Local creation and the 1.6 import carry the operator's recorded address.
    if user['origin'] in CLAUDE_RECORDED_EMAIL_ORIGINS:
        return None
    evidence = instance.get('claude_verified_emails', (user['user_id'],))
    if evidence is None or not same_email_key(evidence['email_normalized'], user['email_normalized']):
        deny()
    connection = instance.get('oidc_connections', (evidence['connection_id'],))
    binding = instance.get('oidc_bindings', (evidence['connection_id'], evidence['subject']))
    if (connection is None or connection['status'] != 'active' or binding is None
            or binding['status'] != 'active' or binding['user_id'] != user['user_id']):
        deny()
    return None


def _merged_member(instance, q, tenant, user_id):
    """#2747: whether the account a retired address was merged into can be admitted through it.

    The operator's merge vouches for the address, so no verified-email evidence is asked. The account must
    still be an active member that can sign in by itself: disabling its sign-in ends this path too.
    """
    user = q.get('users', (user_id,))
    member = q.get('tenant_members', (tenant, user_id))
    return (user is not None and user['status'] == 'active' and member is not None and member['revoked_at'] is None
            and (user['origin'] in CLAUDE_RECORDED_EMAIL_ORIGINS
                 or q.get('claude_provisioned_users', (user_id,)) is not None
                 or instance.user_has_sign_in(user_id)))


def _merged_access(instance, q, tenant, user_id, agent_id):
    """#2747: whether one address merged into this account still admits its Claude access."""
    if not _merged_member(instance, q, tenant, user_id):
        return False
    trust = q.get('claude_tenant_trust', (tenant,))
    if trust is None or trust['issuer'] is None:
        return False
    for source in q.claude_merged_sources(agent_id):
        provisioned = q.get('claude_provisioned_users', (source['user_id'],))
        if (claude_domain_admitted(q, tenant, source['email_normalized'])
                and (provisioned is None or trust['issuer'] == provisioned['issuer'])):
            return True
    return False


def _merged_successor(instance, q, tenant, merged, identity):
    """#2747: the account an operator merged this address into. A Claude subject bound to either stays required."""
    user_id = merged['user_id']
    source, own = (q.get('claude_provisioned_users', (key,)) for key in (merged['source_user_id'], user_id))
    bound = [(row['issuer'], row['subject']) for row in (source, own) if row is not None]
    if (not _merged_member(instance, q, tenant, user_id) or source is not None and bound[0] != identity
            or identity not in bound and instance.claude_provisioned_subject(*identity)
            or own is None and not q.claude_member_has_readable_space(user_id)):
        deny()
    return user_id


def claude_scope(requested, signed):
    def actions(value):
        if value is None:
            return None
        if set(value.split(' ')) - SCOPES.keys():
            raise ValueError('scope')
        return frozenset(scope_actions(value))

    allowed, selected = actions(signed), actions(requested)
    if selected is not None and allowed is not None and not selected <= allowed:
        raise ValueError('scope')
    return selected or allowed or frozenset({'read', 'write'})


def _assertion_time(q, proof, now):
    seconds = utc(now).replace(tzinfo=timezone.utc).timestamp()
    floor = q.claude_replay_clock()
    cutoff = max(seconds, datetime.fromisoformat(floor).timestamp()) if floor else seconds
    restored = q.get('audit_bindings', ('current',))
    if (proof.expires_at + CLOCK_SKEW_SECONDS <= cutoff
            or max(proof.issued_at, proof.not_before) > seconds + CLOCK_SKEW_SECONDS
            or restored is not None and proof.issued_at <= datetime.fromisoformat(restored['restored_at']).timestamp() + CLOCK_SKEW_SECONDS):
        raise FetchRefusal()


def _configured_client(q, tenant, policy, document):
    from .auth_oauth import _client_row, client_policy_sha256
    existing = next((row for row in q.scan('oauth_clients') if row['protocol_client_id'] == CLAUDE_CLIENT), None)
    if existing is not None and (existing['registration_mode'] != 'cimd' or existing['status'] != 'active'):
        deny()
    identifier = (str(uuid5(NAMESPACE_URL, tenant + ':' + CLAUDE_CLIENT)) if existing is None else existing['client_id'])
    model = _client_row({}, identifier, CLAUDE_CLIENT, 'cimd', document.client_kind, document.redirect_uris,
                        ('read', 'write'), document.metadata_sha256, policy.sha256, policy.resource)
    client = dict(client_id=identifier, tenant_id=tenant, protocol_client_id=CLAUDE_CLIENT, registration_mode='cimd',
                  client_kind=document.client_kind, redirect_uris='\n'.join(document.redirect_uris),
                  scope=scope_text(('read', 'write')), resource_uri=policy.resource, policy_sha256=client_policy_sha256(model),
                  metadata_sha256=document.metadata_sha256, revision=1 if existing is None else existing['revision'], status='active')
    if existing != client:
        client['revision'] += int(existing is not None)
        q.put('oauth_clients', client)
    return client


def store_exchange_claude(store, proof, document, policy, actions, clock):
    """Spend one issuer-wide assertion and commit one scoped access credential."""
    tenant = proof.trust.tenant_id
    try:
        normalized = normalized_email(proof.email)
        email = normalized.lower()
    except IdentityValidationError:
        raise FetchRefusal() from None
    replay = sha256(encode([proof.trust.issuer, proof.jti])).hexdigest()
    try:
        replay_end = datetime.fromtimestamp(proof.expires_at + CLOCK_SKEW_SECONDS, timezone.utc).strftime(STAMP)
    except (ValueError, OverflowError, OSError):
        raise FetchRefusal() from None
    new_user_id, credential_id = str(uuid4()), str(uuid4())
    secret = 'hma_' + secrets.token_urlsafe(32)
    ttl = min(MAX_ACCESS_SECONDS, policy.access_lifetime_seconds)

    for attempt in range(3):
        now = clock()
        expires = (utc(now) + timedelta(seconds=ttl)).strftime(STAMP)
        def select(instance):
            _assertion_time(instance, proof, now)
            if (current_claude_trust(instance, proof.trust.issuer, proof.tenant_hint) != proof.trust
                    or instance.get('claude_replays', (replay,)) is not None):
                raise FetchRefusal()
            q = instance.scoped(tenant)
            # #2778: an address outside the tenant's Claude domains neither matches nor creates.
            if not claude_domain_admitted(q, tenant, email):
                deny()
            new_user = False
            matches = q.claude_members_by_email(email)
            if len(matches) > 1:
                deny()
            if matches:
                user, = matches
                user_id = user['user_id']
                provisioned = _verified_member(instance, q, user)
                if provisioned is not None and ((provisioned['issuer'], provisioned['subject']) != (proof.trust.issuer, proof.subject)
                        or not same_email_key(provisioned['email_normalized'], user['email_normalized'])):
                    deny()
            else:
                merged = q.claude_merged_account(email)
                if merged is not None:
                    user_id = _merged_successor(instance, q, tenant, merged, (proof.trust.issuer, proof.subject))
                # A global email collision never imports an existing account into this tenant.
                elif (instance.claude_user_by_email(normalized) is not None or proof.tenant_hint != tenant
                        or instance.claude_provisioned_subject(proof.trust.issuer, proof.subject)):
                    deny()
                else:
                    user_id, new_user = new_user_id, True
                provisioned = None
            agent_id = claude_agent_id(tenant, user_id)
            agent = q.get('agents', (agent_id,))
            if (agent is not None and (agent['status'] != 'active' or agent['kind'] != 'owned'
                                      or agent['owner_user_id'] != user_id)
                    or q.active_claude_access(agent_id, now) >= 16
                    or matches and provisioned is None and not q.claude_member_has_readable_space(user_id)):
                deny()
            binding = q.get('claude_agent_bindings', (tenant, user_id))
            return user_id, agent_id, agent, binding, new_user

        (user_id, agent_id, agent, binding, new_user), version = store.read(None, lambda q: (select(q), q.store_version))
        audit = Audit(str(uuid4()), now, 'agent', agent_id, 'credential', credential_id,
                      'claude_oauth_issue', 'credential', credential_id, 'success')

        def issue(tx):
            if select(tx) != (user_id, agent_id, agent, binding, new_user):
                raise FetchRefusal()
            actual = clock()
            _assertion_time(tx, proof, actual)
            if actual < now or expires <= actual:
                raise FetchRefusal()
            q = tx.scoped(tenant)
            if new_user:
                tx.put('users', dict(user_id=user_id, status='active', origin='oidc', email=proof.email,
                                     email_normalized=normalized, created_at=now, updated_at=now))
                q.put('tenant_members', dict(tenant_id=tenant, user_id=user_id, role='member'))
                q.put('claude_provisioned_users', dict(tenant_id=tenant, user_id=user_id,
                    issuer=proof.trust.issuer, subject=proof.subject, email_normalized=normalized))
                q.put('spaces', dict(space_id='p_' + uuid4().hex, tenant_id=tenant, owner_user_id=user_id,
                    kind='personal', status='preparing', created_at=now, status_changed_at=now, retired_at=None))
            agent_revision = 1 if agent is None else agent['revision']
            if agent is None:
                q.put('agents', dict(agent_id=agent_id, tenant_id=tenant, name=CLAUDE_AGENT_NAME,
                                      kind='owned', status='active', owner_user_id=user_id, revision=agent_revision))
            if (binding is None or binding['agent_id'] != agent_id or binding['enabled'] != 1
                    or binding['agent_revision'] != agent_revision):
                binding_revision = 1 if binding is None else binding['revision'] + 1
                q.put('claude_agent_bindings', dict(tenant_id=tenant, user_id=user_id, agent_id=agent_id,
                      agent_revision=agent_revision, revision=binding_revision, enabled=1))
            else:
                binding_revision = binding['revision']
            client = _configured_client(q, tenant, policy, document)
            tx.put('claude_replays', dict(replay_digest=replay, expires_at=replay_end))
            q.put('credentials', dict(credential_id=credential_id, tenant_id=tenant, kind='oauth',
                principal_kind='agent', principal_id=agent_id, secret_hash=hashed(secret),
                not_after=expires, revoked_at=None))
            q.put('claude_access', dict(credential_id=credential_id, tenant_id=tenant, user_id=user_id,
                agent_id=agent_id, client_id=client['client_id'], client_revision=client['revision'],
                binding_revision=binding_revision, trust_revision=proof.trust.revision,
                issuer=policy.issuer, resource_uri=policy.resource, scope=scope_text(actions),
                issued_at=now, expires_at=expires))
        try:
            store.transact(None, version, audit, issue)
            return dict(access_token=secret, token_type='Bearer', expires_in=ttl, scope=scope_text(actions))
        except StoreError as error:
            if str(error) != 'conflict' or attempt == 2:
                raise


def claude_access_scope(instance, q, access, credential, agent, now, issuer, resource, *, durable=False):
    """Admit one Claude access; a durable job's admission skips only the access's own lifetime (#2925)."""
    from .auth_policy import store_authorization_ended
    if (access['issuer'] != issuer or access['resource_uri'] != resource
            or agent['kind'] != 'owned'
            or not durable and (instance.claude_replay_clock() >= access['expires_at']
                                or not now < access['expires_at'])
            or not access['issued_at'] <= now
            or access['agent_id'] != agent['agent_id'] or access['user_id'] != agent['owner_user_id']
            or credential['not_after'] != access['expires_at']):
        deny()
    restored = instance.get('audit_bindings', ('current',))
    if restored is not None and access['issued_at'] <= restored['restored_at']:
        deny()
    tenant, user_id = access['tenant_id'], access['user_id']
    user = q.get('users', (user_id,))
    if agent['agent_id'] != claude_agent_id(tenant, user_id) or user is None:
        deny()
    merged = False
    try:
        provisioned = _verified_member(instance, q, user)
        if provisioned is None:
            matches = q.claude_members_by_email(user['email_normalized'].lower())
            if len(matches) != 1 or matches[0]['user_id'] != user_id:
                deny()
    except RuntimeRefusal:
        if not _merged_access(instance, q, tenant, user_id, agent['agent_id']):
            raise
        provisioned, merged = None, True
    trust = q.get('claude_tenant_trust', (tenant,))
    binding = q.get('claude_agent_bindings', (tenant, user_id))
    client = q.get('oauth_clients', (access['client_id'],))
    # Organization trust removed or revised, binding disabled or revised, client
    # disabled or revised: none of them is ever undone in place.
    if (trust is None or trust['issuer'] is None or trust['revision'] != access['trust_revision']
            or binding is None or binding['enabled'] != 1 or binding['revision'] != access['binding_revision']
            or binding['agent_revision'] != agent['revision'] or binding['agent_id'] != agent['agent_id']
            or client is not None and (client['status'] != 'active' or client['revision'] != access['client_revision'])):
        store_authorization_ended(durable, 'authorization_revoked')
    # #2778: a member whose domain the tenant no longer admits is refused on every request.
    # An operator can add the domain back, so this is the generic, retryable refusal.
    own = claude_domain_admitted(q, tenant, user['email_normalized']) and (
        provisioned is None or trust['issuer'] == provisioned['issuer']
        and same_email_key(user['email_normalized'], provisioned['email_normalized']))
    if not merged and not own and not _merged_access(instance, q, tenant, user_id, agent['agent_id']):
        deny()
    if (client is None or client['protocol_client_id'] != CLAUDE_CLIENT or client['resource_uri'] != resource):
        deny()
    try:
        return claude_scope(access['scope'], client['scope'])
    except ValueError:
        deny()
