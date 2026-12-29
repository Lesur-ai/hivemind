"""Current authority-store admission and rights; no ambient identity or native route activation."""
from dataclasses import dataclass


class RuntimeRefusal(RuntimeError):
    """Fixed refusal without bearer, object or backend diagnostics."""


def deny():
    raise RuntimeRefusal('auth_runtime_authority')


def _refresh_grants(q, credential_id):
    indexed = getattr(q, 'refresh_grants_for_credential', None)
    return (indexed(credential_id) if indexed is not None else tuple(
        grant for grant in q.scan('oauth_grants')
        if grant['kind'] == 'refresh' and grant['resulting_credential_id'] == credential_id))


def long_ingest_permission(include_volatile):
    """An explicit volatile-file opt-in requires manage even when no file matches."""
    return 'manage' if include_volatile else 'write'


@dataclass(frozen=True, slots=True)
class StoreIdentity:
    kind: str
    tenant_id: str | None
    principal_id: str
    credential_id: str
    association_revision: int | None = None


@dataclass(frozen=True, slots=True)
class InternalIdentity:
    tenant_id: str
    principal_id: str
    credential_id: str
    mode: str = 'internal'


def store_internal_admit(instance, digest, now):
    """Admit only the reserved, active Graph transport credential."""
    from hivemind_authority.protocol import canonical_utc
    if type(digest) is not str or type(now) is not str or not canonical_utc(now):
        deny()
    row = instance.resolve('credential', digest)
    if (row is None or row['kind'] != 'internal' or row['revoked_at'] is not None
            or row['not_after'] is not None and now >= row['not_after']):
        deny()
    tenant = instance.get('tenants', (row['tenant_id'],))
    agent = instance.scoped(row['tenant_id']).get('agents', (row['principal_id'],))
    if (tenant is None or tenant['status'] != 'active' or agent is None
            or agent['kind'] != 'system' or agent['status'] != 'active'):
        deny()
    return InternalIdentity(row['tenant_id'], agent['agent_id'], row['credential_id'])


def store_internal_operator(instance, digest, now):
    """Require an active operator grant for an internal transport credential."""
    identity = store_internal_admit(instance, digest, now)
    grant = instance.get('agent_operator_grants', (identity.principal_id,))
    if grant is None or grant['origin'] not in ('install', 'import_1_6') or grant['revoked_at'] is not None:
        deny()
    return identity


def store_admit(instance, kind, digest, now, *, issuer=None, audience=None):
    """Authenticate a bearer or session in one coherent store read view."""
    from hivemind_authority.protocol import canonical_utc
    if kind not in ('credential', 'session') or type(digest) is not str or now is None or not canonical_utc(now):
        deny()
    row = instance.resolve(kind, digest)
    if row is None or row['revoked_at'] is not None:
        deny()
    tenant = row['tenant_id']
    if tenant is not None:
        tenant_row = instance.get('tenants', (tenant,))
        if tenant_row is None or tenant_row['status'] != 'active':
            deny()
        q = instance.scoped(tenant)
    else:
        q = instance
    if kind == 'session':
        user = q.get('users', (row['user_id'],))
        if (user is None or user['status'] != 'active' or not row['issued_at'] <= now < row['expires_at']
                or row['updated_at'] > now
                or now >= row['original_not_after']):
            deny()
        if row['connection_id'] is not None:
            connection = instance.get('oidc_connections', (row['connection_id'],))
            binding = instance.get('oidc_bindings', (row['connection_id'], row['subject']))
            if (connection is None or connection['status'] != 'active' or binding is None
                    or binding['status'] != 'active' or binding['user_id'] != row['user_id']):
                deny()
        return StoreIdentity('user', tenant, row['user_id'], row['session_id'])
    if row['kind'] not in ('agent', 'oauth') or tenant is None or row['not_after'] is not None and now >= row['not_after']:
        deny()
    return _store_agent_credential(instance, q, row, now, issuer, audience, durable=False)


# #2925, owner decision of 22 November 2026: a durable job stops when the
# authorization it was requested under is revoked, not when a credential is.
# A static ``agent`` credential is only a proof of the agent, which is the
# authorization: neither its expiry nor its revocation or rotation (the store
# cannot tell those apart) stops a queued job; disabling the agent or removing
# its grants does. An ``oauth`` credential is never revoked by a rotation (a
# refresh or a Claude re-exchange leaves it unrevoked): its revocation stops the
# job, as do its grant family's revocation or end and a revised client, Claude
# trust or binding. Residual risk accepted by the owner: jobs queued with a
# leaked static credential still run after it is revoked; disable the agent.
JOB_AUTHORIZATION_CAUSES = frozenset(('authorization_revoked', 'authorization_expired'))


class JobAuthorizationEnded(RuntimeRefusal):
    """The authorization a durable job was requested under is revoked or expired.

    Raised only from rows observed in one store view, never from a failure; its
    message stays the fixed refusal, ``cause`` is a closed job diagnostic cause.
    """

    def __init__(self, cause):
        super().__init__('auth_runtime_authority')
        self.cause = cause if cause in JOB_AUTHORIZATION_CAUSES else None


def store_authorization_ended(durable, cause):
    """Refuse; a durable job's admission also names the closed cause."""
    if durable:
        raise JobAuthorizationEnded(cause)
    deny()


def store_job_admit(instance, identity, now, *, issuer=None, audience=None):
    """Admit the agent of a durable job under the authorization its request used (#2925).

    The agent is the identity; the credential the job names only says which
    authorization the request was made under. Everything ``store_admit`` checks
    is checked again, except the lifetime of that one bearer (its ``not_after``,
    a Claude access's ``expires_at`` and replay clock) and, for a static agent
    credential, its revocation. The credential's principal and the agent's
    association revision must still be the job's.
    """
    from hivemind_authority.protocol import canonical_utc
    if (type(identity) is not RequestIdentity or identity.mode != 'job' or now is None
            or type(now) is not str or not canonical_utc(now)):
        deny()
    row = instance.resolve('credential', identity.token_hash)
    if (row is None or row['credential_id'] != identity.credential_id or row['principal_id'] != identity.agent_id
            or row['kind'] not in ('agent', 'oauth') or row['tenant_id'] is None):
        deny()
    if row['kind'] == 'oauth' and row['revoked_at'] is not None:
        store_authorization_ended(True, 'authorization_revoked')
    tenant = instance.get('tenants', (row['tenant_id'],))
    if tenant is None or tenant['status'] != 'active':
        deny()
    q = instance.scoped(row['tenant_id'])
    agent = q.get('agents', (identity.agent_id,))
    # Every change to an agent, a suspension included, grows its revision.
    if agent is not None and agent['revision'] != identity.association_revision:
        store_authorization_ended(True, 'authorization_revoked')
    actual = _store_agent_credential(instance, q, row, now, issuer, audience, durable=True)
    if actual.association_revision != identity.association_revision:
        deny()
    return actual


def _store_agent_credential(instance, q, row, now, issuer, audience, *, durable):
    """The agent part of an admission: shared by live bearers and durable jobs."""
    tenant = row['tenant_id']
    agent = q.get('agents', (row['principal_id'],))
    if agent is None or agent['status'] != 'active':
        deny()
    if agent['kind'] == 'owned':
        owner = q.get('users', (agent['owner_user_id'],))
        if owner is None or owner['status'] not in ('active', 'pending'):
            deny()
    if row['kind'] == 'oauth':
        claude = q.get('claude_access', (row['credential_id'],))
        if claude is not None:
            from .auth_claude_exchange import claude_access_scope
            claude_access_scope(instance, q, claude, row, agent, now, issuer, audience, durable=durable)
            return StoreIdentity('agent', tenant, agent['agent_id'], row['credential_id'], agent['revision'])
        issued = _refresh_grants(q, row['credential_id'])
        if len(issued) != 1 or issued[0]['family_id'] is None:
            deny()
        family = q.get('oauth_grants', (issued[0]['family_id'],))
        client = q.get('oauth_clients', (issued[0]['client_id'],))
        user = None if family is None else q.get('users', (family['user_id'],))
        if family is None or family['kind'] != 'family':
            deny()
        # Each of these only moves one way: a revocation is never cleared, time
        # passes, a disabled client has its grants revoked and a revision grows.
        if family['revoked_at'] is not None or issued[0]['revoked_at'] is not None:
            store_authorization_ended(durable, 'authorization_revoked')
        if now >= family['expires_at'] or now >= family['original_not_after']:
            store_authorization_ended(durable, 'authorization_expired')
        if client is not None and (client['status'] != 'active' or family['client_revision'] != client['revision']
                                   or family['policy_sha256'] != client['policy_sha256']):
            store_authorization_ended(durable, 'authorization_revoked')
        if (user is None or user['status'] != 'active' or agent['kind'] != 'owned'
                or agent['owner_user_id'] != family['user_id']
                or client is None or issuer is None or audience is None
                or family['client_id'] != issued[0]['client_id'] or family['user_id'] != issued[0]['user_id']
                or family['agent_id'] != issued[0]['agent_id'] or family['protocol_client_id'] != client['protocol_client_id']
                or family['issuer'] != issuer or family['audience'] != audience
                or family['resource_uri'] != audience or family['agent_id'] != agent['agent_id']
                or any(issued[0][key] != family[key] for key in ('issuer', 'audience', 'resource_uri',
                       'protocol_client_id', 'client_revision', 'policy_sha256'))):
            deny()
        store_oauth_scope(q, issued[0], family, client)
    return StoreIdentity('agent', tenant, agent['agent_id'], row['credential_id'], agent['revision'])


def store_oauth_scope(q, issued, family, client):
    """OAuth protocol scopes remain an upper bound on an access token."""
    from .auth_oauth_values import scope_actions
    try:
        if any(type(row['scope']) is not str for row in (issued, family, client)):
            deny()
        access, permitted, registered = (frozenset(scope_actions(row['scope'])) for row in (issued, family, client))
    except (ValueError, TypeError, KeyError):
        deny()
    if not access <= permitted <= registered:
        deny()
    return access


def store_credential_actions(instance, identity, space_id):
    return store_credential_rights(instance, identity)(space_id)


def store_credential_rights(instance, identity):
    """Resolve credential policy once within a single authority view."""
    q = instance.scoped(identity.tenant_id)
    credential = q.get('credentials', (identity.credential_id,))
    if credential is None:
        deny()
    if credential['kind'] != 'oauth':
        return lambda space_id: store_agent_actions(instance, identity.tenant_id, identity.principal_id, space_id)

    claude = q.get('claude_access', (identity.credential_id,))
    if claude is not None:
        from .auth_claude_exchange import claude_scope
        try:
            scope = claude_scope(claude['scope'], None)
        except ValueError:
            deny()
        # Only a Claude credential inherits owner grants. Ordinary credentials
        # on the same owned agent still require that agent's own grants.
        ceiling = scope & {'read', 'write'}
        return lambda space_id: store_user_actions(q, claude['user_id'], space_id) & ceiling

    issued = _refresh_grants(q, identity.credential_id)
    if len(issued) != 1:
        deny()
    family = q.get('oauth_grants', (issued[0]['family_id'],))
    client = q.get('oauth_clients', (issued[0]['client_id'],))
    if family is None or client is None:
        deny()
    ceiling = store_oauth_scope(q, issued[0], family, client)
    return lambda space_id: store_agent_actions(instance, identity.tenant_id, identity.principal_id, space_id) & ceiling


def _matching_grants(q, subjects, resources):
    indexed = getattr(q, 'matching_grants', None)
    return indexed(subjects, resources) if indexed is not None else q.scan('grants')


def store_user_actions(q, user_id, space_id, *, allow_pending=False, without_grant=None):
    """Current user grants on an active space in an already scoped view."""
    # A view that serves one request may remember the answers it computed (#3433); a grant exclusion never is.
    memo = getattr(q, 'memo_user_actions', None)
    if memo is not None and without_grant is None:
        return memo(user_id, space_id, allow_pending)
    return _user_actions(q, user_id, space_id, allow_pending, without_grant)


def _user_actions(q, user_id, space_id, allow_pending, without_grant):
    user, space = q.get('users', (user_id,)), q.get('spaces', (space_id,))
    if (user is None or user['status'] not in (('active', 'pending') if allow_pending else ('active',))
            or space is None or space['status'] != 'active' or space['retired_at'] is not None):
        return frozenset()
    if space['kind'] == 'personal' and space['owner_user_id'] != user_id:
        return frozenset()
    resources = {('space', space_id)}
    binding = q.get('space_bindings', (space_id,))
    if binding is not None and q.get('projects', (binding['project_id'],)) is not None:
        resources.add(('project', binding['project_id']))
    subjects = {('user', user_id)}
    memberships = getattr(q, 'active_groups_for_user', None)
    groups = (memberships(user_id) if memberships is not None else
              {g['group_id'] for g in q.scan('groups') if g['status'] == 'active'})
    if memberships is None:
        groups = {m['group_id'] for m in q.scan('group_members')
                  if m['member_kind'] == 'user' and m['member_id'] == user_id and m['group_id'] in groups}
    subjects.update(('group', group_id) for group_id in groups)
    levels = {'read': {'read'}, 'write': {'read', 'write'}, 'manage': {'read', 'write', 'manage'}}
    result = set()
    for grant in _matching_grants(q, subjects, resources):
        if (grant['revoked_at'] is None and grant['grant_id'] != without_grant
                and (grant['subject_kind'], grant['subject_id']) in subjects
                and (grant['scope_kind'], grant['scope_id']) in resources):
            result.update(levels[grant['level']])
    return frozenset(result)


def store_project_actions(q, kind, identifier, project_id):
    """Expand a principal's current direct and group grants on one project."""
    memo = getattr(q, 'memo_project_actions', None)
    return memo(kind, identifier, project_id) if memo is not None else _project_actions(q, kind, identifier, project_id)


def _project_actions(q, kind, identifier, project_id):
    if q.get('projects', (project_id,)) is None or kind not in ('user', 'agent'):
        return frozenset()
    subjects = {(kind, identifier)}
    if kind == 'user':
        user = q.get('users', (identifier,))
        if user is None or user['status'] not in ('active', 'pending'):
            return frozenset()
        memberships = getattr(q, 'active_groups_for_user', None)
        groups = (memberships(identifier) if memberships is not None else
                  {g['group_id'] for g in q.scan('groups') if g['status'] == 'active'})
        if memberships is None:
            groups = {member['group_id'] for member in q.scan('group_members')
                      if member['member_kind'] == 'user' and member['member_id'] == identifier
                      and member['group_id'] in groups}
        subjects.update(('group', group_id) for group_id in groups)
    levels = {'read': {'read'}, 'write': {'read', 'write'}, 'manage': {'read', 'write', 'manage'}}
    result = set()
    for grant in _matching_grants(q, subjects, {('project', project_id)}):
        if (grant['revoked_at'] is None and (grant['subject_kind'], grant['subject_id']) in subjects
                and (grant['scope_kind'], grant['scope_id']) == ('project', project_id)):
            result.update(levels[grant['level']])
    if kind == 'agent':
        agent = q.get('agents', (identifier,))
        if agent is None or agent['status'] != 'active':
            return frozenset()
        if agent['kind'] == 'owned':
            result &= store_project_actions(q, 'user', agent['owner_user_id'], project_id)
    return frozenset(result)


def store_group_manageable(q, user_id, group_id):
    """A non-operator may manage a group only while they manage every exposed resource."""
    group = q.get('groups', (group_id,))
    if group is None or group['status'] != 'active':
        return False
    exposed = [g for g in q.scan('grants') if g['revoked_at'] is None
               and g['subject_kind'] == 'group' and g['subject_id'] == group_id]
    if not exposed:
        return False
    for grant in exposed:
        if grant['scope_kind'] == 'space':
            actions = store_user_actions(q, user_id, grant['scope_id'])
        elif grant['scope_kind'] == 'project':
            actions = store_project_actions(q, 'user', user_id, grant['scope_id'])
        else:
            return False
        if 'manage' not in actions:
            return False
    return True


def store_group_delegable(instance, q, user_id, group_id, *, creating=False, reducing=False):
    """Whether a non-operator resource manager may change a grant whose subject is this group (#2475).

    Shared by every route that edits a group's resource grants. The group must be active and hold no user with
    current deployment authority. A grant may never give a group its first exposure: `store_group_manageable`
    derives membership authority from that exposure, so a manager who could expose an unexposed group alone
    could then manage its membership and inherit whatever it is granted later. Adding a grant to an exposed
    group only narrows who covers its exposure. A reduction must cover the group's whole exposure.
    """
    group = q.get('groups', (group_id,))
    if group is None or group['status'] != 'active':
        return False
    if creating and not any(g['revoked_at'] is None and g['subject_kind'] == 'group' and g['subject_id'] == group_id
                            for g in q.scan('grants')):
        return False
    if reducing and not store_group_manageable(q, user_id, group_id):
        return False
    return all((grant := instance.get('operator_grants', (row['member_id'],))) is None
               or grant['revoked_at'] is not None
               for row in q.scan('group_members') if row['group_id'] == group_id)


def store_agent_actions(instance, tenant_id, agent_id, space_id, *, without_grant=None):
    """Resolve current agent rights in one coherent authority-store view."""
    memo = getattr(instance, 'memo_agent_actions', None)
    if memo is not None and without_grant is None:
        return memo(tenant_id, agent_id, space_id)
    return _agent_actions(instance, tenant_id, agent_id, space_id, without_grant)


def _agent_actions(instance, tenant_id, agent_id, space_id, without_grant):
    tenant = instance.get('tenants', (tenant_id,))
    if tenant is None or tenant['status'] != 'active':
        return frozenset()
    q = instance.scoped(tenant_id)
    agent = q.get('agents', (agent_id,))
    space = q.get('spaces', (space_id,))
    if agent is None or agent['status'] != 'active' or space is None or space['status'] != 'active' or space['retired_at'] is not None:
        return frozenset()
    if space['kind'] == 'personal' and (agent['kind'] != 'owned' or agent['owner_user_id'] != space['owner_user_id']):
        return frozenset()
    if store_system_operator(instance, tenant_id, agent_id):
        return frozenset({'read', 'write', 'manage'})

    resources = {('space', space_id)}
    binding = q.get('space_bindings', (space_id,))
    if binding is not None and q.get('projects', (binding['project_id'],)) is not None:
        resources.add(('project', binding['project_id']))
    grants = _matching_grants(q, {('agent', agent_id)}, resources)
    levels = {'read': {'read'}, 'write': {'read', 'write'}, 'manage': {'read', 'write', 'manage'}}

    own = set()
    for grant in grants:
        if (grant['revoked_at'] is None and grant['grant_id'] != without_grant
                and (grant['subject_kind'], grant['subject_id']) == ('agent', agent_id)
                and (grant['scope_kind'], grant['scope_id']) in resources):
            own.update(levels[grant['level']])
    if agent['kind'] == 'owned':
        owner = q.get('users', (agent['owner_user_id'],))
        if owner is None or owner['status'] not in ('active', 'pending'):
            return frozenset()
        own &= store_user_actions(q, agent['owner_user_id'], space_id, allow_pending=True)
    return frozenset(own)


def store_system_operator(instance, tenant_id, agent_id):
    """The import-only operator grant is valid only for its active system agent."""
    if tenant_id is None:
        return False
    tenant = instance.get('tenants', (tenant_id,))
    agent = instance.scoped(tenant_id).get('agents', (agent_id,))
    grant = instance.get('agent_operator_grants', (agent_id,))
    return bool(tenant is not None and tenant['status'] == 'active' and agent is not None
                and agent['kind'] == 'system' and agent['status'] == 'active' and grant is not None
                and grant['origin'] == 'import_1_6' and grant['revoked_at'] is None)


def store_token_info(q, bearer, now, *, issuer=None, audience=None):
    from .auth_browser import hashed
    if type(bearer) is not str:
        deny()
    digest = hashed(bearer)
    identity = store_admit(q, 'credential', digest, now, issuer=issuer, audience=audience)
    return dict(type='auth17', mode='managed', tenant_id=identity.tenant_id, agent_id=identity.principal_id,
                credential_id=identity.credential_id, token_hash=digest, client_name=identity.principal_id,
                association_revision=identity.association_revision, permissions=[], allowed_resources=[])


def store_managed_identity(q, info, now, *, issuer=None, audience=None):
    if type(info) is not dict:
        raise RuntimeRefusal('auth_runtime_state')
    identity = store_admit(q, 'credential', info.get('token_hash'), now, issuer=issuer, audience=audience)
    if (identity.tenant_id, identity.principal_id, identity.credential_id, identity.association_revision) != (
            info.get('tenant_id'), info.get('agent_id'), info.get('credential_id'), info.get('association_revision')):
        deny()
    return identity


def store_managed_actions(q, info, now, space_id, actions, *, issuer=None, audience=None):
    identity = store_managed_identity(q, info, now, issuer=issuer, audience=audience)
    return store_credential_actions(q, identity, space_id) & frozenset(actions)


def store_managed_spaces(q, info, now, *, issuer=None, audience=None):
    identity = store_managed_identity(q, info, now, issuer=issuer, audience=audience)
    rights = store_credential_rights(q, identity)
    return sorted(row['space_id'] for row in q.scoped(identity.tenant_id).scan('spaces') if 'read' in rights(row['space_id']))


def store_managed_operator(q, info, now, *, issuer=None, audience=None):
    identity = store_managed_identity(q, info, now, issuer=issuer, audience=audience)
    credential = q.scoped(identity.tenant_id).get('credentials', (identity.credential_id,))
    return credential['kind'] != 'oauth' and store_system_operator(q, identity.tenant_id, identity.principal_id)


def store_job_operator(q, identity):
    """``store_managed_operator`` for an agent already admitted by ``store_job_admit``."""
    credential = q.scoped(identity.tenant_id).get('credentials', (identity.credential_id,))
    return (credential is not None and credential['kind'] != 'oauth'
            and store_system_operator(q, identity.tenant_id, identity.principal_id))


def store_browser_identity(q, info, now):
    if type(info) is not dict or info.get('type') != 'auth17' or info.get('mode') != 'browser':
        raise RuntimeRefusal('auth_runtime_state')
    tenant = info.get('tenant_id')
    if tenant is not None and q.get('tenants', (tenant,)) is None:
        deny()
    row = (q if tenant is None else q.scoped(tenant)).get('browser_sessions', (info.get('session_id'),))
    if row is None:
        deny()
    identity = store_admit(q, 'session', row['cookie_hash'], now)
    if (identity.tenant_id, identity.principal_id, identity.credential_id) != (
            tenant, info.get('user_id'), info.get('session_id')):
        deny()
    return identity


def store_browser_actions(q, info, now, space_id, actions):
    identity = store_browser_identity(q, info, now)
    if identity.tenant_id is None:
        return frozenset()
    return store_user_actions(q.scoped(identity.tenant_id), identity.principal_id, space_id) & frozenset(actions)


def store_browser_spaces(q, info, now):
    identity = store_browser_identity(q, info, now)
    if identity.tenant_id is None:
        return []
    scoped = q.scoped(identity.tenant_id)
    return sorted(row['space_id'] for row in scoped.scan('spaces')
                  if 'read' in store_user_actions(scoped, identity.principal_id, row['space_id']))


def store_current_operator_grant(q, session, runtime=None):
    """Return current operator authority only while its login evidence is current."""
    if session['operator_sign_in_required']:
        return None
    from .auth_browser import store_evidence_current
    if session['auth_profile'] == 'standard':
        if runtime is None:
            from .auth_runtime import get_auth_runtime
            runtime = get_auth_runtime()
        if runtime is None or not store_evidence_current(runtime, session):
            return None
    return q.get('operator_grants', (session['user_id'],))


def store_operator_sign_in_pending(q, session):
    if not session['operator_sign_in_required']:
        return False
    grant = q.get('operator_grants', (session['user_id'],))
    return grant is not None and grant['revoked_at'] is None


def store_human_operator(q, user_id, tenant_id=None):
    """A human operator needs an active membership to reach administration."""
    user, grant = q.get('users', (user_id,)), q.get('operator_grants', (user_id,))
    return (user is not None and user['status'] == 'active' and grant is not None and grant['revoked_at'] is None
            and any(t['status'] == 'active' and (tenant_id is None or t['tenant_id'] == tenant_id)
                    and q.scoped(t['tenant_id']).get('tenant_members', (t['tenant_id'], user_id)) is not None
                    for t in q.scan('tenants')))


def store_tenant_manager(q, tenant_id, user_id):
    """Whether ``user_id`` is an active account with an unrevoked ``manager`` membership of ``tenant_id`` (#3814).

    The role is read in that tenant only; ``q`` is an unscoped view or transaction. A tenant-scoped read returns
    unrevoked memberships only, so a revoked membership is no membership here.
    """
    if tenant_id is None:
        return False
    scoped = q.scoped(tenant_id)
    user, member = scoped.get('users', (user_id,)), scoped.get('tenant_members', (tenant_id, user_id))
    return user is not None and user['status'] == 'active' and member is not None and member['role'] == 'manager'


def store_first_operator_open(q):
    """Whether no person holds a usable deployment operator capability (#3323).

    The one fact the first-operator page may ask anonymously. It uses the predicate that decides who can reach
    administration, so a grant nobody can use (revoked, user not active, no active membership) leaves it open.
    """
    return not any(store_human_operator(q, grant['user_id']) for grant in q.scan('operator_grants'))


def protect_last_operator(q, principal_kind, principal_id, tenant_id=None):
    """Preserve an active human or imported system operator."""
    grant = q.get('operator_grants', (principal_id,)) if principal_kind == 'user' else None
    user = q.get('users', (principal_id,)) if principal_kind == 'user' else None
    active_target = (grant is not None and grant['revoked_at'] is None and user is not None and user['status'] == 'active'
                     if principal_kind == 'user' else store_system_operator(q, tenant_id, principal_id))
    if not active_target:
        return
    if any((principal_kind != 'user' or grant['user_id'] != principal_id)
           and store_human_operator(q, grant['user_id']) for grant in q.scan('operator_grants')):
        return
    for tenant in q.scan('tenants'):
        if tenant['status'] != 'active':
            continue
        for agent in q.scoped(tenant['tenant_id']).scan('agents'):
            if (principal_kind != 'agent' or agent['agent_id'] != principal_id) and store_system_operator(q, tenant['tenant_id'], agent['agent_id']):
                return
    deny()


def store_browser_operator(q, info, now, runtime=None):
    identity = store_browser_identity(q, info, now)
    session = (q if identity.tenant_id is None else q.scoped(identity.tenant_id)).get('browser_sessions', (identity.credential_id,))
    grant = store_current_operator_grant(q, session, runtime)
    return grant is not None and grant['revoked_at'] is None


@dataclass(frozen=True, slots=True)
class RequestIdentity:
    mode: str
    credential_id: str | None
    token_hash: str | None
    agent_id: str | None
    association_revision: int | None
    capability_id: str | None

    def __post_init__(self):
        from hivemind_identity.values import canonical_uuid, choice
        from hivemind_identity.authority_values import token_hash
        from hivemind_identity._directory_validation import integer
        # ``job``: an agent restored from a durable job (#2925), admitted by ``store_job_admit``.
        choice(self.mode, ('managed', 'legacy', 'internal', 'bootstrap', 'job'))
        if self.mode == 'bootstrap':
            canonical_uuid(self.capability_id)
            if any(v is not None for v in (self.credential_id, self.token_hash, self.agent_id, self.association_revision)):
                deny()
        else:
            canonical_uuid(self.credential_id)
            canonical_uuid(self.agent_id)
            token_hash(self.token_hash)
            integer(self.association_revision, 0)
            if self.capability_id is not None:
                deny()
