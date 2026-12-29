"""Read-only policy inputs backed by the versioned authority snapshot."""
import re
from contextlib import asynccontextmanager
from secrets import token_hex
from time import monotonic

from hivemind_authority.loader import offload_read

from hivemind_authority.protocol import StoreError
from hivemind_identity.values import canonical_uuid


_KEYS = {
    'users': ('user_id',), 'oidc_bindings': ('connection_id', 'subject'),
    'local_credentials': ('user_id',), 'local_challenges': ('challenge_id',),
    'agents': ('agent_id',),
    'credentials': ('credential_id',), 'groups': ('group_id',),
    'group_members': ('group_id', 'member_kind', 'member_id'),
    'projects': ('project_id',), 'space_bindings': ('space_id',),
    'spaces': ('space_id',), 'space_maintenance': ('tenant_id', 'space_id'),
    'tenant_maintenance': ('tenant_id',), 'grants': ('grant_id',),
    'browser_sessions': ('session_id',), 'oauth_clients': ('client_id',),
    'oauth_grants': ('grant_id',), 'oidc_connections': ('connection_id',),
    'tenants': ('tenant_id',), 'tenant_members': ('tenant_id', 'user_id'),
    'publications': ('publication_id',),
    'publication_revisions': ('publication_id', 'revision'),
    'operator_grants': ('user_id',),
    'agent_operator_grants': ('agent_id',), 'oidc_challenges': ('challenge_id',),
    'consolidation_consents': ('tenant_id', 'space_id', 'space_incarnation'),
    'space_auto_consolidation': ('tenant_id', 'space_id'),
    'command_receipts': ('parent_request_id',),
    'audit_bindings': ('binding_id',), 'claude_verified_emails': ('user_id',),
    'claude_provisioned_users': ('user_id',), 'claude_tenant_trust': ('tenant_id',), 'claude_tenant_domains': ('tenant_id',), 'oauth_dcr_profiles': ('tenant_id',), 'claude_agent_bindings': ('tenant_id', 'user_id'),
    'claude_access': ('credential_id',),
}
_TENANT_TABLES = frozenset((
    'tenant_members', 'credentials', 'agents', 'groups', 'group_members', 'projects',
    'space_bindings', 'spaces', 'space_maintenance', 'tenant_maintenance', 'grants', 'browser_sessions', 'oauth_clients',
    'oauth_grants', 'publications', 'publication_revisions',
    'consolidation_consents', 'space_auto_consolidation', 'command_receipts', 'claude_tenant_trust', 'claude_tenant_domains', 'oauth_dcr_profiles', 'claude_agent_bindings', 'claude_provisioned_users', 'claude_access',
))
_RESOLVES = {
    'credential': ('credentials', 'secret_hash'),
    'session': ('browser_sessions', 'cookie_hash'),
    'oauth_grant': ('oauth_grants', 'secret_hash'),
    'oidc_challenge': ('oidc_challenges', 'state_hash'),
}


class SnapshotQueries:
    """Implement the store's Queries contract over one immutable snapshot.

    Policy functions consume this same interface in tests and in production;
    it keeps their authorization rules independent from cache mechanics.
    """

    def __init__(self, snapshot, scope=None, *, cache=None):
        self.snapshot, self.scope = snapshot, scope
        self._index = {} if cache is None else cache

    @property
    def store_version(self):
        return self.snapshot.store_version

    def deployment(self):
        if self.scope is not None:
            raise StoreError('scope')
        return self.snapshot.deployment

    def _memo(self, key, make):
        if key not in self._index:
            self._index[key] = make()
        return self._index[key]

    def scoped(self, tenant_id):
        if type(tenant_id) is not str:
            raise StoreError('input')
        if self.scope is not None:
            raise StoreError('scope')
        if tenant_id not in self._memo(('tenant-ids',), lambda: {row['tenant_id'] for row in self.snapshot.tables['tenants']}):
            raise StoreError('scope')
        return type(self)(self.snapshot, tenant_id, cache=self._index)

    def resolve(self, kind, digest):
        if type(digest) is not str:
            raise StoreError('input')
        if self.scope is not None or type(kind) is not str or kind not in _RESOLVES:
            raise StoreError('scope')
        table, field = _RESOLVES[kind]
        index = self._memo(('resolve', kind), lambda: {row[field]: row for row in self.snapshot.tables[table]})
        return index.get(digest)

    def _rows(self, table, *, unscoped=False):
        key = ('sorted', table)
        rows = self._index.get(key)
        if rows is None:
            rows = tuple(sorted(self.snapshot.tables[table],
                                key=lambda row: tuple(row[k] for k in _KEYS[table])))
            self._index[key] = rows
        if unscoped or self.scope is None:
            return rows
        if table == 'users':
            members = self._memo(('users', self.scope), lambda: {
                row['user_id']: row for row in self.snapshot.tables['tenant_members']
                if row['tenant_id'] == self.scope and row['revoked_at'] is None})
            ids = members.keys()
        else:
            ids = None
        if table in _TENANT_TABLES:
            return self._memo(('tenant', table, self.scope), lambda: tuple(
                row for row in rows if row['tenant_id'] == self.scope
                and (table != 'tenant_members' or row['revoked_at'] is None)))
        if ids is not None:
            return self._memo(('members', self.scope), lambda: tuple(
                row for row in rows if row['user_id'] in ids))
        return rows

    def scan(self, table):
        if type(table) is not str or table not in _KEYS:
            raise StoreError('input')
        if table == 'tenants' and self.scope is not None:
            raise StoreError('scope')
        if table in _TENANT_TABLES:
            if table in ('browser_sessions', 'command_receipts') and self.scope is None:
                return self._memo(('unscoped', table), lambda: tuple(
                    row for row in self.snapshot.tables[table] if row['tenant_id'] is None))
            elif self.scope is None:
                raise StoreError('scope')
        elif self.scope is not None and table != 'users':
            raise StoreError('scope')
        return self._rows(table)

    def get(self, table, key):
        if type(table) is not str or table not in _KEYS:
            raise StoreError('input')
        fields = _KEYS[table]
        if (type(key) is not tuple or len(key) != len(fields)
                or any(type(value) is not (int if table == 'publication_revisions' and field == 'revision' else str)
                       for field, value in zip(fields, key))):
            raise StoreError('input')
        index_key = ('primary', table, self.scope)
        index = self._memo(index_key, lambda: {
            tuple(row[field] for field in fields): row for row in self.scan(table)})
        return index.get(key)

    def matching_grants(self, subjects, resources):
        def build():
            index = {}
            for row in self.scan('grants'):
                if row['revoked_at'] is None:
                    key = row['subject_kind'], row['subject_id'], row['scope_kind'], row['scope_id']
                    index.setdefault(key, []).append(row)
            return {key: tuple(value) for key, value in index.items()}
        index = self._memo(('grants', self.scope), build)
        return tuple(grant for subject in subjects for resource in resources
                     for grant in index.get((*subject, *resource), ()))

    def active_groups_for_user(self, user_id):
        def build():
            active = {row['group_id'] for row in self.scan('groups') if row['status'] == 'active'}
            return frozenset(row['group_id'] for row in self.scan('group_members')
                             if row['member_kind'] == 'user' and row['member_id'] == user_id
                             and row['group_id'] in active)
        return self._memo(('user-groups', self.scope, user_id), build)

    def refresh_grants_for_credential(self, credential_id):
        def build():
            index = {}
            for row in self.scan('oauth_grants'):
                if row['kind'] == 'refresh':
                    index.setdefault(row['resulting_credential_id'], []).append(row)
            return {key: tuple(rows) for key, rows in index.items()}
        return self._memo(('refresh-grants', self.scope), build).get(credential_id, ())

    def _agent_manage_resources(self, agent_id):
        def build():
            candidates = {}
            for grant in self.scan('grants'):
                if grant['subject_kind'] == 'agent' and grant['level'] == 'manage' and grant['revoked_at'] is None:
                    candidates.setdefault(grant['subject_id'], set()).add((grant['scope_kind'], grant['scope_id']))
            return candidates

        return self._memo(('agent-manage-targets', self.scope), build).get(agent_id, ())

    def agent_manage_projects(self, agent_id):
        return tuple(identifier for kind, identifier in self._agent_manage_resources(agent_id) if kind == 'project')

    def agent_manage_spaces(self, agent_id):
        return tuple(identifier for kind, identifier in self._agent_manage_resources(agent_id) if kind == 'space')

    def claude_members_by_email(self, email):
        if self.scope is None or type(email) is not str:
            raise StoreError('scope')

        def build():
            active = {row['user_id'] for row in self.scan('tenant_members') if row['revoked_at'] is None}
            users = {}
            for user in self.scan('users'):
                if user['user_id'] in active and user['status'] != 'deleted':  # ADR-0038, as the SQL lookup
                    users.setdefault(user['email_normalized'].lower(), []).append(user)
            return users

        return tuple(self._memo(('claude-members', self.scope), build).get(email, ()))

    def claude_merged_sources(self, agent_id):
        """#2747: as the SQL lookup, for the snapshot admission of an issued access."""
        if self.scope is None or type(agent_id) is not str:
            raise StoreError('scope')
        agent = self.get('agents', (agent_id,))
        ids = sorted(row['user_id'] for row in self.scan('claude_agent_bindings') if row['agent_id'] == agent_id)
        users = (self.get('users', (user_id,)) for user_id in ids)
        return tuple(user for user in users if agent is not None and user is not None
                     and user['status'] == 'deleted' and user['user_id'] != agent['owner_user_id'])

    def user_has_sign_in(self, user_id):
        if self.scope is not None or type(user_id) is not str:
            raise StoreError('scope')
        if self.get('local_credentials', (user_id,)) is not None:
            return True
        active = {row['connection_id'] for row in self.scan('oidc_connections') if row['status'] == 'active'}
        return any(row['user_id'] == user_id and row['status'] == 'active' and row['connection_id'] in active
                   for row in self.scan('oidc_bindings'))

    def claude_replay_clock(self):
        if self.scope is not None:
            raise StoreError('scope')
        return self.snapshot.audit_clock


def bearer_admission(runtime, bearer, *, reader=None):
    """Admit only the imported internal transport credential from the current store view."""
    from .auth_browser import hashed
    from .auth_policy import store_internal_operator, RuntimeRefusal
    if runtime.state != 'ready' or type(bearer) is not str:
        raise RuntimeRefusal('auth_runtime_authority')
    q = reader if reader is not None else runtime.authority_reader()
    return store_internal_operator(q, hashed(bearer), runtime.clock())



async def graph_read(runtime, transport_bearer, caller_bearer, snapshot_sha256, deployment_id):
    """Build Graph's store-mode read contract from one immutable authority snapshot."""
    from hivemind_identity.resource_values import digest
    from hivemind_identity.values import IdentityValidationError
    from .auth_policy import store_credential_rights, store_managed_identity, store_token_info
    from .memory_id import derive_memory_id
    from .auth_policy import RuntimeRefusal
    try:
        digest(snapshot_sha256)
        canonical_uuid(deployment_id)
    except IdentityValidationError:
        raise RuntimeRefusal('auth_runtime_authority') from None
    if runtime.state != 'ready':
        raise RuntimeRefusal('auth_runtime_authority')
    q = (await offload_read(getattr(runtime, 'authority', None), runtime.authority_reader))
    bearer_admission(runtime, transport_bearer, reader=q)
    deployment = q.deployment()
    if deployment.get('deployment_id') != deployment_id:
        raise RuntimeRefusal('auth_runtime_authority')
    version = q.store_version
    # #1777: Graph's authority mode and epoch, from the same snapshot as the rest.
    window = dict(auth_mode=deployment['auth_mode'], auth_mode_epoch=deployment['auth_mode_epoch'])
    if caller_bearer is None:
        return dict(version=1, authority='store', deployment_id=deployment_id,
                    store_version=version, identity=None, readable_space_ids=[], actions={}, **window)
    try:
        oauth = runtime.native.oauth
        policy = None if oauth is None else oauth.policy
        issuer = None if policy is None else policy.issuer
        audience = None if policy is None else policy.resource
        now = runtime.clock()
        info = store_token_info(q, caller_bearer, now, issuer=issuer, audience=audience)
        # Internal credentials authenticate transport only, never caller authority.
        caller = q.scoped(info['tenant_id']).get('credentials', (info['credential_id'],))
        if caller is None or caller['kind'] == 'internal':
            raise RuntimeRefusal('auth_runtime_authority')
        identity = store_managed_identity(q, info, now, issuer=issuer, audience=audience)
        tenant = q.scoped(info['tenant_id'])
        actions = {}
        personal = {}
        rights = store_credential_rights(q, identity)
        for space in tenant.scan('spaces'):
            allowed = rights(space['space_id'])
            if 'read' not in allowed:
                continue
            actions[space['space_id']] = sorted(allowed)
            if space['kind'] == 'personal':
                personal[space['space_id']] = derive_memory_id(space['space_id'])
    except RuntimeRefusal:
        raise RuntimeRefusal('auth_runtime_authority') from None
    result = dict(version=1, authority='store', deployment_id=deployment_id,
                  store_version=version, **window,
                  identity={key: info.get(key) for key in (
                      'mode', 'credential_id', 'token_hash', 'agent_id', 'association_revision')},
                  readable_space_ids=sorted(actions), actions=actions)
    result['identity']['capability_id'] = None
    if personal:
        result['personal_memory_ids'] = {key: personal[key] for key in sorted(actions) if key in personal}
    return result


# The observer and Graph's proof callback run under the serving Core's exclusive
# lease. A successor cannot redeem an old process's in-flight capabilities.
_long_observer_proofs = {}


def _observable_space(row):
    return row is not None and row['kind'] == 'common' and row['status'] == 'active' and row['owner_user_id'] is None


@asynccontextmanager
async def long_observer_proof(runtime, spaces, *, timeout):
    """Issue a read-only proof for one already-resolved embedded observer batch."""
    from .control_errors import ControlError

    q = await offload_read(runtime.authority, runtime.authority_reader)
    deployment = q.deployment()
    if not runtime.native_route_ready or deployment['auth_mode'] != 'on' or not 1 <= len(spaces) <= 25:
        raise ControlError('control_authority')
    scopes = []
    for tenant in q.scan('tenants'):
        if tenant['status'] != 'active':
            continue
        tenant_id = tenant['tenant_id']
        scoped = q.scoped(tenant_id)
        for space in spaces:
            row = scoped.get('spaces', (space,))
            if _observable_space(row):
                scopes.append((tenant_id, space, row['created_at']))
    if not scopes:
        raise ControlError('control_authority')
    proof = token_hex(32)
    _long_observer_proofs[proof] = (runtime, monotonic() + timeout, deployment['auth_mode_epoch'], tuple(scopes))
    try:
        yield proof
    finally:
        _long_observer_proofs.pop(proof, None)


def authorize_long_observer(runtime, proof, *, reader):
    """Redeem a live batch proof from Graph, with no caller or write authority."""
    from .control_errors import ControlError
    from .memory_id import derive_memory_id

    if type(proof) is not str or not re.fullmatch(r'[0-9a-f]{64}', proof):
        raise ControlError('control_input')
    ticket = _long_observer_proofs.get(proof)
    if ticket is None:
        raise ControlError('control_authority')
    issuer, deadline, epoch, scopes = ticket
    deployment = reader.deployment()
    if (issuer is not runtime or monotonic() >= deadline or not runtime.native_route_ready
            or (deployment['auth_mode'], deployment['auth_mode_epoch']) != ('on', epoch)):
        raise ControlError('control_authority')
    memories = []
    for tenant_id, space, incarnation in scopes:
        tenant = reader.get('tenants', (tenant_id,))
        if tenant is None or tenant['status'] != 'active':
            continue
        row = reader.scoped(tenant_id).get('spaces', (space,))
        if _observable_space(row) and row['created_at'] == incarnation:
            memories.append(derive_memory_id(space))
    if not memories:
        raise ControlError('control_authority')
    return dict(decision='allowed', memory_ids=sorted(set(memories)),
                auth_mode='on', auth_mode_epoch=deployment['auth_mode_epoch'])


async def managed_graph_read(runtime, value, *, reader=None):
    """Prove the current managed caller and its exact embedded read namespaces."""
    from hivemind_identity.values import IdentityValidationError
    from .auth_policy import store_admit, store_credential_actions, RuntimeRefusal
    from .control_errors import ControlError
    from .memory_id import derive_memory_id
    if runtime.state != 'ready' or not runtime.native_route_ready:
        raise ControlError('control_state')
    try:
        for key in ('agent_id', 'credential_id'):
            canonical_uuid(value[key])
        if type(value['association_revision']) is not int or value['association_revision'] < 0:
            raise ControlError('control_input')
        memory = derive_memory_id(value['space_id'])
        q = reader if reader is not None else await offload_read(runtime.authority, runtime.authority_reader)
        row = next((found for tenant in q.scan('tenants')
                    if (found := q.scoped(tenant['tenant_id']).get(
                        'credentials', (value['credential_id'],))) is not None), None)
        if row is None:
            raise ControlError('control_authority')
        oauth = runtime.native.oauth
        policy = None if oauth is None else oauth.policy
        identity = store_admit(q, 'credential', row['secret_hash'], runtime.clock(),
            issuer=None if policy is None else policy.issuer,
            audience=None if policy is None else policy.resource)
        if (identity.principal_id, identity.credential_id, identity.association_revision) != (
                value['agent_id'], value['credential_id'], value['association_revision']):
            raise ControlError('control_authority')
        actions = store_credential_actions(q, identity, value['space_id'])
        if 'read' not in actions:
            raise ControlError('control_authority')
        space = q.scoped(identity.tenant_id).get('spaces', (value['space_id'],))
        pins = await runtime._pinned_archive(value['space_id'], space['created_at'])
        memories = [memory, *pins]
        if value['memory_id'] not in memories:
            raise ControlError('control_authority')
        return dict(decision='allowed', memory_ids=memories)
    except (KeyError, ValueError, TypeError, IdentityValidationError):
        raise ControlError('control_input') from None
    except RuntimeRefusal:
        raise ControlError('control_authority') from None


async def session_graph_read(runtime, value, *, reader=None):
    """Check the exact browser session and its current read grant from the snapshot."""
    from hivemind_identity.values import canonical_uuid, IdentityValidationError
    from .auth_policy import store_browser_actions
    from .auth_policy import RuntimeRefusal
    from .control_errors import ControlError
    from .memory_id import derive_memory_id
    if runtime.state != 'ready':
        raise ControlError('control_state')
    try:
        for key in ('session_id', 'user_id'):
            canonical_uuid(value[key])
        binding_id = value['binding_id']
        if binding_id is not None:
            canonical_uuid(binding_id)
        memory = derive_memory_id(value['space_id'])
        if value['memory_id'] != memory:
            raise ControlError('control_authority')
        q = reader if reader is not None else (await offload_read(getattr(runtime, 'authority', None), runtime.authority_reader))
        session = next((row for row in q.snapshot.tables['browser_sessions']
                        if row['session_id'] == value['session_id']), None)
        if session is None or session['tenant_id'] is None:
            raise ControlError('control_authority')
        if (session['user_id'] != value['user_id'] or session['connection_id'] != binding_id):
            raise ControlError('control_authority')
        info = dict(type='auth17', mode='browser', tenant_id=session['tenant_id'],
                    session_id=value['session_id'], user_id=value['user_id'], binding_id=binding_id)
        actions = store_browser_actions(q, info, runtime.clock(), value['space_id'], ('read', 'manage'))
        if 'read' not in actions:
            raise ControlError('control_authority')
        space = q.scoped(session['tenant_id']).get('spaces', (value['space_id'],))
        incarnation = None if space is None else space['created_at']
        pins = await runtime._pinned_archive(value['space_id'], incarnation)
        return {'decision': 'allowed', 'memory_ids': [memory, *pins],
                '_job_access': 'manage' if 'manage' in actions else 'own'}
    except (KeyError, ValueError, TypeError, IdentityValidationError):
        raise ControlError('control_input') from None
    except RuntimeRefusal:
        raise ControlError('control_authority') from None
