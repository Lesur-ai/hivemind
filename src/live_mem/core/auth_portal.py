"""ACCESS-3 inventory projection; the authority store remains authority."""

from .auth_policy import RuntimeRefusal


def browser_personal_space_presentation(info, space_id=None):
    """Resolve the readable personal space and its owner for this browser only."""
    from ..auth.context import is_browser
    from .auth_policy import store_browser_identity, store_user_actions
    from .auth_runtime import get_auth_runtime

    if not is_browser(info):
        return None
    runtime = get_auth_runtime()
    if runtime is None or runtime.state != 'ready':
        return None
    reader = runtime.authority_reader()
    try:
        identity = store_browser_identity(reader, info, runtime.clock())
    except RuntimeRefusal:
        return None
    if identity.tenant_id is None:
        return None
    scoped = reader.scoped(identity.tenant_id)
    candidates = scoped.scan('spaces') if space_id is None else (scoped.get('spaces', (space_id,)),)
    for row in candidates:
        if (row is not None and row['kind'] == 'personal' and row['owner_user_id'] == identity.principal_id
                and 'read' in store_user_actions(scoped, identity.principal_id, row['space_id'])):
            user = scoped.get('users', (identity.principal_id,))
            return dict(space_id=row['space_id'], display_name='Personal space', owner=user['display_name'] or user['email'])
    return None


def space_kind_presentation(space_id):
    """The stored type of a space the caller is already admitted to read (#2122).

    Presentation only, for the Portal's Access section: ``personal`` or
    ``common`` from the current authority row, for every admitted session
    (browser, agent or operator credential). It names no owner and grants
    nothing. A space that is unknown, retired or matched more than once has no
    type, so the Portal never guesses one.
    """
    from .auth_runtime import get_auth_runtime

    runtime = get_auth_runtime()
    if runtime is None or runtime.state != 'ready':
        return None
    reader = runtime.authority_reader()
    kinds = []
    for tenant in reader.scan('tenants'):
        row = reader.scoped(tenant['tenant_id']).get('spaces', (space_id,))
        if row is not None and row['status'] == 'active' and row['retired_at'] is None:
            kinds.append(row['kind'])
    return dict(kind=kinds[0]) if len(kinds) == 1 and kinds[0] in ('personal', 'common') else None


class _InventoryQueries:
    """Request-local grant index and rights memo over the same scoped transaction as policy reads.

    The memo (#3433) holds the effective rights ``store_user_actions``,
    ``store_agent_actions`` and ``store_project_actions`` computed for one
    principal on one space or project. It lives in ``cache``, created with this
    view and dropped with it: one read of one store version, never shared by
    two requests, so a grant or membership change is seen by the next request.
    Single rows and tenant views are kept the same way (#4104): one principal on
    N spaces otherwise reads its own row and its tenant N times.
    """
    def __init__(self, query, cache=None):
        self.query = query
        self.cache = {} if cache is None else cache

    def __getattr__(self, name):
        return getattr(self.query, name)

    def scoped(self, tenant_id):
        return type(self)(self._memo(('view', tenant_id), lambda: self.query.scoped(tenant_id)), self.cache)

    def get(self, table, key):
        return self._memo(('row', table, key), lambda: self.query.get(table, key))

    def _memo(self, key, compute):
        key = (key[0], self.query.scope, *key[1:])
        if key not in self.cache:
            self.cache[key] = compute()
        return self.cache[key]

    def memo_user_actions(self, user_id, space_id, allow_pending):
        from . import auth_policy
        return self._memo(('user-actions', user_id, space_id, allow_pending),
                          lambda: auth_policy._user_actions(self, user_id, space_id, allow_pending, None))

    def memo_project_actions(self, kind, identifier, project_id):
        from . import auth_policy
        return self._memo(('project-actions', kind, identifier, project_id),
                          lambda: auth_policy._project_actions(self, kind, identifier, project_id))

    def memo_agent_actions(self, tenant_id, agent_id, space_id):
        from . import auth_policy
        return self._memo(('agent-actions', tenant_id, agent_id, space_id),
                          lambda: auth_policy._agent_actions(self, tenant_id, agent_id, space_id, None))

    def scan(self, table):
        if table != 'grants':
            return self.query.scan(table)
        key = ('grants', self.query.scope)
        if key not in self.cache:
            self.cache[key] = self.query.scan(table)
        return self.cache[key]

    def matching_grants(self, subjects, resources):
        key = ('grant-index', self.query.scope)
        if key not in self.cache:
            index = {}
            for row in self.scan('grants'):
                if row['revoked_at'] is None:
                    target = row['subject_kind'], row['subject_id'], row['scope_kind'], row['scope_id']
                    index.setdefault(target, []).append(row)
            self.cache[key] = index
        index = self.cache[key]
        return tuple(row for subject in subjects for resource in resources
                     for row in index.get((*subject, *resource), ()))


# Lists the inventory derives from grants for display; no Portal action reads them (#3290).
INVENTORY_DERIVED_RIGHTS = ('credentials', 'memberships', 'agents', 'users', 'groups')


def _json_bytes(value):
    import json
    return len(json.dumps(value).encode())


def _grant_prefix(rows, budget):
    """How many leading rows fit in ``budget`` bytes of a JSON list (default separators)."""
    used, count = 2, 0
    for row in rows:
        used += _json_bytes(row) + (2 if count else 0)
        if used > budget:
            break
        count += 1
    return count


def grants_page(grants, after, budget):
    """One keyset page of an inventory's grants past ``after``, cut to ``budget`` bytes (#3290)."""
    rows = sorted((row for row in grants if row['grant_id'] > after), key=lambda row: row['grant_id'])
    # Reserve the envelope: both keys, a cursor as long as any identifier here, and separators.
    count = _grant_prefix(rows, budget - 256)
    if rows and not count:
        from .control_errors import ControlError
        raise ControlError('control_capacity')
    return dict(grants=rows[:count], grants_next=rows[count - 1]['grant_id'] if count < len(rows) else None)


def fit_inventory(result, budget):
    """Reduce an inventory over ``budget`` bytes and name each reduction; None when it cannot fit (#3290).

    In order: the derived ``effective_rights`` lists are left out (the key is
    absent, never an empty list that would read as "no access"), then ``grants``
    is cut to the longest ``grant_id``-ordered prefix that fits, with the cursor
    of the following page. Nothing else is removed, and ``result`` is not changed.
    """
    reduced = [dict(collection=name, reduction='effective_rights_omitted') for name in INVENTORY_DERIVED_RIGHTS]
    fitted = {key: [{k: v for k, v in row.items() if k != 'effective_rights'} for row in value]
              if key in INVENTORY_DERIVED_RIGHTS else value for key, value in result.items()}
    fitted['partial'] = dict(cap_bytes=budget, reduced=reduced)
    if _json_bytes(fitted) <= budget:
        return fitted
    grants = sorted(result['grants'], key=lambda row: row['grant_id'])
    page = dict(collection='grants', reduction='paged', returned=len(grants), total=len(grants),
                next=max((row['grant_id'] for row in grants), default=''))
    fitted['partial'] = dict(cap_bytes=budget, reduced=reduced + [page])
    # Measured with the widest marker this result can carry, so the final one always fits.
    count = _grant_prefix(grants, budget - _json_bytes(dict(fitted, grants=[])) + 2)
    fitted['grants'] = grants[:count]
    page.update(returned=count, next=grants[count - 1]['grant_id'] if count else '')
    return fitted if _json_bytes(fitted) <= budget else None


def store_inventory(store, secret, now, *, issuer=None, audience=None, runtime=None, grants_only=False,
                    agent_rights=None):
    """Project a session's visible resources from its selected tenant only.

    ``grants_only`` returns after the grant list, for a following grant page:
    the same admission and the same filters, without the derived rights.
    ``agent_rights`` names one agent and returns its derived rights alone, as
    the inventory computes them, for a reader whose inventory came without
    them (#3290); ``effective_rights`` is None for an agent this session's
    inventory does not list.
    """
    from .auth_browser import hashed
    from .auth_native import operator_grant_id
    from .auth_policy import store_admit, store_agent_actions, store_credential_rights, store_user_actions, store_project_actions, store_group_manageable
    from uuid import UUID, uuid5

    def read(instance):
        instance = _InventoryQueries(instance)
        identity = store_admit(instance, 'session', hashed(secret), now)
        session = (instance if identity.tenant_id is None else instance.scoped(identity.tenant_id)).get(
            'browser_sessions', (identity.credential_id,))
        from .auth_policy import store_current_operator_grant
        operator_row = store_current_operator_grant(instance, session, runtime)
        operator = operator_row is not None and operator_row['revoked_at'] is None
        result = dict(operator=operator, user_id=identity.principal_id, expires_at_utc=session['expires_at'],
            delegated_reductions_available=True, scopes={}, spaces=[], users=[], service_accounts=[], agents=[],
            credentials=[], groups=[], memberships=[], projects=[], space_projects=[], grants=[], providers=[], personal_spaces=[])
        if identity.tenant_id is None:
            return result if agent_rights is None else dict(agent_id=agent_rights, effective_rights=None)
        q = instance.scoped(identity.tenant_id)
        user = q.get('users', (identity.principal_id,))
        members = q.scan('group_members')
        active_groups = {row['group_id'] for row in q.scan('groups') if row['status'] == 'active'}
        groups = {row['group_id'] for row in members if row['member_id'] == identity.principal_id and row['group_id'] in active_groups}
        agents = [row for row in q.scan('agents') if operator or row['owner_user_id'] == identity.principal_id]
        subjects = {('user', identity.principal_id)} | {('group', group) for group in groups} | {
            ('agent', agent['agent_id']) for agent in agents}
        spaces = q.scan('spaces')
        active_spaces = {row['space_id'] for row in spaces if row['status'] == 'active' and row['retired_at'] is None}
        private_others = {row['space_id'] for row in spaces
                          if row['kind'] == 'personal' and row['owner_user_id'] != identity.principal_id}
        grants = [row for row in q.scan('grants') if row['revoked_at'] is None
                  and (row['subject_kind'] != 'group' or row['subject_id'] in active_groups)
                  and (row['scope_kind'] != 'group' or row['scope_id'] in active_groups)
                  and (row['scope_kind'] != 'space' or row['scope_id'] in active_spaces)
                  and not (row['scope_kind'] == 'space' and row['scope_id'] in private_others)]
        visible = {}
        for row in spaces:
            if row['status'] != 'active' or row['retired_at'] is not None or row['kind'] == 'personal' and row['owner_user_id'] != identity.principal_id:
                continue
            actions = store_user_actions(q, identity.principal_id, row['space_id'])
            if operator or 'read' in actions:
                visible[row['space_id']] = actions
                result['spaces'].append(dict(space_id=row['space_id'], actions=sorted(actions), incarnation=row['created_at']))
        bindings = [row for row in q.scan('space_bindings') if row['space_id'] in visible]
        project_ids = {row['project_id'] for row in bindings} | {
            row['scope_id'] for row in grants if (row['subject_kind'], row['subject_id']) in
            ({('user', identity.principal_id)} | {('group', group) for group in groups}) and row['scope_kind'] == 'project'}
        manageable_groups = {row['group_id'] for row in q.scan('groups') if row['status'] == 'active'
                             if store_group_manageable(q, identity.principal_id, row['group_id'])}
        subjects |= {('group', group) for group in manageable_groups}
        def group_rights(group_id):
            levels = {'read': {'read'}, 'write': {'read', 'write'}, 'manage': {'read', 'write', 'manage'}}
            result = []
            for grant in grants:
                if (grant['subject_kind'] == 'group' and grant['subject_id'] == group_id and
                        (grant['scope_kind'] == 'space' and grant['scope_id'] in visible or
                         grant['scope_kind'] == 'project' and grant['scope_id'] in project_ids)):
                    result.append(dict(resource_kind=grant['scope_kind'], resource_id=grant['scope_id'],
                                       actions=sorted(levels[grant['level']])))
            return sorted(result, key=lambda row: (row['resource_kind'], row['resource_id']))
        result['projects'] = [dict(project_id=row['project_id'], display_name=row['name'], status='active',
            actions=sorted(store_project_actions(q, 'user', identity.principal_id, row['project_id'])))
            for row in q.scan('projects') if operator or row['project_id'] in project_ids]
        result['groups'] = [dict(group_id=row['group_id'], display_name=row['name'], status='active',
            source='local', can_manage_members=operator or row['group_id'] in manageable_groups,
            effective_rights=group_rights(row['group_id']))
            for row in q.scan('groups') if row['status'] == 'active' and (operator or row['group_id'] in groups | manageable_groups)]
        result['grants'] = [dict(grant_id=row['grant_id'], recipient_kind=row['subject_kind'], recipient_id=row['subject_id'],
            resource_kind=row['scope_kind'], resource_id=row['scope_id'], status='active',
            actions=sorted({'read'} if row['level'] == 'read' else {'read', 'write'} if row['level'] == 'write'
                           else {'read', 'write', 'manage'})) for row in grants if operator or
            ((row['subject_kind'], row['subject_id']) in subjects and
             (row['scope_kind'] == 'space' and row['scope_id'] in visible or
              row['scope_kind'] == 'project' and row['scope_id'] in project_ids))]
        if grants_only:
            return dict(grants=result['grants'])
        result['space_projects'] = [dict(binding_id=row['binding_id'], space_id=row['space_id'],
            project_id=row['project_id'], status='active') for row in bindings]
        # An agent that is not active is refused at admission, whatever grants it still holds: it has no
        # effective right, so none is computed for it or for its credentials (#3290). Its row stays listed.
        inactive_agents = {row['agent_id'] for row in agents if row['status'] != 'active'}
        derived = {}
        def rights(kind, identifier):
            # One principal's rights are derived once per inventory: a member listed in a group reuses the
            # user's own list (#3433). Each caller gets its own rows to hold.
            if (kind, identifier) not in derived:
                derived[kind, identifier] = _derive_rights(kind, identifier)
            return [dict(row, actions=list(row['actions'])) for row in derived[kind, identifier]]
        def _derive_rights(kind, identifier):
            values = []
            if kind == 'agent' and identifier in inactive_agents:
                return values
            for project in result['projects']:
                actions = store_project_actions(q, kind, identifier, project['project_id'])
                if actions:
                    values.append(dict(resource_kind='project', resource_id=project['project_id'], actions=sorted(actions)))
            for space_id in visible:
                actions = (store_user_actions(q, identifier, space_id) if kind == 'user' else
                           store_agent_actions(instance, identity.tenant_id, identifier, space_id))
                if actions:
                    values.append(dict(resource_kind='space', resource_id=space_id, actions=sorted(actions)))
            return values
        if agent_rights is not None:
            listed = any(row['agent_id'] == agent_rights for row in agents)
            return dict(agent_id=agent_rights, effective_rights=rights('agent', agent_rights) if listed else None)
        oidc = instance.scan('oidc_bindings')
        # A live one-use setup (unused, unrevoked, current: the liveness the operator's account change checks)
        # is reported as the word `setup` only: its identifier, expiry and secret never leave the store (#1939).
        setups = {c['user_id'] for c in instance.scan('local_challenges') if c['operation'] == 'setup'
                  and c['consumed_at'] is None and c['revoked_at'] is None and c['created_at'] <= now < c['expires_at']}
        def local_state(user_id):
            return 'active' if instance.get('local_credentials', (user_id,)) else 'setup' if user_id in setups else None
        operator_ids = {grant['user_id'] for grant in instance.scan('operator_grants')
                        if grant['revoked_at'] is None} if operator else set()
        # #2747: the account a retired one was merged into, which a correction must name.
        owners = {row['agent_id']: row['owner_user_id'] for row in q.scan('agents')} if operator else {}
        merged_into = {row['user_id']: owners[row['agent_id']] for row in q.scan('claude_agent_bindings')
                       if owners[row['agent_id']] != row['user_id']} if operator else {}
        result['users'] = [dict(user_id=row['user_id'], display_email=row['email'], display_name=row['display_name'], status=row['status'],
            source='local' if instance.get('local_credentials', (row['user_id'],)) else 'oidc',
            effective_rights=rights('user', row['user_id']), directory_managed=False,
            sign_in={'local': local_state(row['user_id']),
                     'external': sum(b['status'] == 'active' and b['user_id'] == row['user_id'] for b in oidc)},
            **(dict(email_revision=row['updated_at'], merged_into_user_id=merged_into.get(row['user_id']),
                    display_name_revision=row['updated_at'], deployment_grant_id=operator_grant_id(row['user_id']) if row['user_id'] in operator_ids else None)
               if operator else {}))
            for row in q.scan('users') if operator or row['user_id'] == user['user_id']]
        result['agents'] = [dict(agent_id=row['agent_id'], display_name=row['name'], status=row['status'],
            association_kind='user' if row['kind'] == 'owned' else 'none', associated_principal_id=row['owner_user_id'],
            association_revision=row['revision'], creator=None, effective_rights=rights('agent', row['agent_id'])) for row in agents]
        selected = {row['agent_id'] for row in agents}
        def credential_view(row):
            effective = []
            try:
                if row['principal_id'] in inactive_agents:
                    raise RuntimeRefusal('auth_runtime_authority')
                principal = store_admit(instance, 'credential', row['secret_hash'], now, issuer=issuer, audience=audience)
                credential_rights = store_credential_rights(instance, principal)
                for space_id in visible:
                    actions = credential_rights(space_id)
                    if actions:
                        effective.append(dict(space_id=space_id, actions=sorted(actions)))
            except RuntimeRefusal:
                pass
            return dict(credential_id=row['credential_id'], kind=row['kind'], principal_id=row['principal_id'],
                expires_at_utc=row['not_after'], revoked_at_utc=row['revoked_at'], oauth_managed=row['kind'] == 'oauth',
                description=row['description'], effective_rights=effective)
        # #3290: a revoked or expired credential authenticates nothing (the admission's own predicate), so it is
        # neither listed nor given rights. Expired OAuth access rows otherwise grow with every token refresh.
        result['credentials'] = [credential_view(row) for row in q.scan('credentials') if row['principal_id'] in selected
                                 and row['revoked_at'] is None and (row['not_after'] is None or now < row['not_after'])]
        result['providers'] = [dict(oidc_connection_id=row['connection_id'], display_name=row['issuer'],
            issuer=row['issuer'], status=row['status'], client_id=row['client_id']) for row in instance.scan('oidc_connections')
            if operator or row['connection_id'] == session['connection_id']]
        result['memberships'] = [dict(membership_id=str(uuid5(UUID(row['group_id']), row['member_kind'] + ':' + row['member_id'])),
            group_id=row['group_id'], member_kind=row['member_kind'], member_id=row['member_id'], status='active',
            source='local', effective_rights=rights('user', row['member_id'])) for row in members
            if operator or row['member_id'] == identity.principal_id or row['group_id'] in manageable_groups]
        result['personal_spaces'] = [dict(space_id=row['space_id'], user_id=row['owner_user_id'], provisioning_state='committed')
            for row in q.scan('spaces') if row['kind'] == 'personal' and row['owner_user_id'] == identity.principal_id
            and row['status'] == 'active' and row['retired_at'] is None]
        return result

    return store.read(None, read)


async def owned_agent_space_notes(runtime, secret, agent_id, space_id, limit, offset):
    """Read current SHORT by stable author for a browser owner who can read the space."""
    from hivemind_authority.loader import offload_read
    from .auth_browser import hashed
    from .auth_policy import deny, store_admit, store_user_actions
    from .control_errors import ControlError
    from .live import LiveService

    def authorize(instance):
        identity = store_admit(instance, 'session', hashed(secret), runtime.clock())
        if identity.tenant_id is None:
            deny()
        q = instance.scoped(identity.tenant_id)
        agent = q.get('agents', (agent_id,))
        if (agent is None or agent['kind'] != 'owned' or agent['status'] != 'active'
                or agent['owner_user_id'] != identity.principal_id
                or 'read' not in store_user_actions(q, identity.principal_id, space_id)):
            deny()
        space = q.get('spaces', (space_id,))
        owner = q.get('users', (space['owner_user_id'],)) if space['owner_user_id'] is not None else None
        personal_owner = (owner['display_name'] or 'Personal space owner') if owner is not None else None
        return (identity, space['created_at'], agent['revision']), personal_owner, agent['name']

    before, _, _ = await offload_read(runtime.authority, runtime.authority.read, None, authorize)
    result = await LiveService(read_storage=runtime.storage).read_agent_notes(space_id, agent_id, limit, offset)
    if result['status'] != 'ok':
        raise ControlError('control_state')
    metadata = await runtime.storage.get_json(f'{space_id}/_meta.json') if limit == 0 else None
    after, personal_owner, agent_name = await offload_read(runtime.authority, runtime.authority.read, None, authorize)
    if before != after:
        deny()
    if limit:
        return _agent_notes_page(result, agent_name, offset)
    if type(metadata) is not dict:
        raise ControlError('control_state')
    # #2810: only a personal space has an owner, read from the authority
    # store. A common space's "created by" is never presented as an owner.
    return dict(status='ok', space_id=space_id, **({} if personal_owner is None else {'owner': personal_owner}),
                matching_total=result['matching_total'])


def _agent_notes_page(result, agent_name, offset):
    """Pack complete notes within the ordinary browser response budget."""
    import json
    from ..config import get_settings
    from .control_errors import ControlError

    def size(value):
        return len(json.dumps(value, separators=(',', ':')).encode())

    notes = result['notes']
    page = dict(result, agent_name=agent_name, notes=[], next_offset=None)
    # Reserve space for the final counters, cursor and JSON separators.
    remaining = get_settings().response_max_bytes - size(page) - 64
    for note in notes:
        remaining -= size(note) + 1
        if remaining < 0:
            break
        page['notes'].append(note)
    total = len(page['notes'])
    if notes and not total:
        raise ControlError('control_capacity')
    has_more = offset + total < result['matching_total']
    return dict(page, total=total, has_more=has_more, next_offset=offset + total if has_more else None)


OPERATION_WINDOWS = ('24h', '7d', '30d')
_LEVELS = {'read': ('read',), 'write': ('read', 'write'), 'manage': ('manage', 'read', 'write')}


def _store_operator_tenant(instance, secret, now, runtime):
    """The session's selected tenant, only for a current deployment operator.

    The same gate as every operator browser read (`store_current_operator_grant`):
    a pending operator sign-in or stale standard-profile evidence is refused. No
    grant on any space is consulted: this is the operator's own authority.
    """
    from .auth_browser import hashed
    from .auth_policy import deny, store_admit, store_current_operator_grant

    identity = store_admit(instance, 'session', hashed(secret), now)
    if identity.tenant_id is None:
        deny()
    session = instance.scoped(identity.tenant_id).get('browser_sessions', (identity.credential_id,))
    operator = store_current_operator_grant(instance, session, runtime)
    if operator is None or operator['revoked_at'] is not None:
        deny()
    return identity.tenant_id


OPERATOR_PAGE_SIZE = 64
OPERATOR_HEALTH_BATCH = 8


def _store_operator_projection(instance, secret, now, runtime, after=None):
    """Spaces, projects, accesses and settings of the operator's selected tenant.

    A positive list of identifiers and closed values read from the authority
    only. Nothing is read from object storage, so no note, bank file, rule,
    description or LONG document can appear. The maintenance pause `reason` is
    free text and is deliberately left out.
    """
    from ..config import get_settings

    tenant_id = _store_operator_tenant(instance, secret, now, runtime)
    q = instance.scoped(tenant_id)
    page = after is not None
    if page:
        # Start both inventories together. An empty half of a continuation
        # means that inventory has already finished.
        space_after, project_after = after.split('~') if after else ('', '')
        limit = OPERATOR_PAGE_SIZE
        source = q.operator_space_page(space_after, limit + 1) if not after or space_after else []
        project_rows = q.operator_project_page(project_after, limit + 1) if not after or project_after else []
        next_space = source[limit - 1]['space_id'] if len(source) > limit else ''
        next_project = project_rows[limit - 1]['project_id'] if len(project_rows) > limit else ''
        cursor = f'{next_space}~{next_project}' if next_space or next_project else None
        source, project_rows = source[:limit], project_rows[:limit]
        grants = q.operator_page_grants([row['space_id'] for row in source], [row['project_id'] for row in project_rows])
    else:
        source = q.scan('spaces')
        project_rows = q.scan('projects')
        active_groups = {row['group_id'] for row in q.scan('groups') if row['status'] == 'active'}
        grants = (row for row in q.scan('grants') if row['revoked_at'] is None
                  and (row['subject_kind'] != 'group' or row['subject_id'] in active_groups))
    accesses = {}
    for row in grants:
        accesses.setdefault((row['scope_kind'], row['scope_id']), []).append(dict(
            grant_id=row['grant_id'], recipient_kind=row['subject_kind'], recipient_id=row['subject_id'],
            actions=list(_LEVELS[row['level']])))

    def access_list(kind, identifier):
        return sorted(accesses.get((kind, identifier), ()), key=lambda row: row['grant_id'])

    from .auth_automation import instance_threshold
    default_threshold = instance_threshold(get_settings())
    from .mid_automation import automatic_summary
    tenant_pause = q.get('tenant_maintenance', (tenant_id,))
    spaces = []
    for row in source:
        if row['retired_at'] is not None:
            continue
        space_id = row['space_id']
        owner = None
        if row['kind'] == 'personal':
            user = q.get('users', (row['owner_user_id'],))
            owner = dict(user_id=row['owner_user_id'],
                         display_name=None if user is None else user['display_name'] or user['email'])
        binding = q.get('space_bindings', (space_id,))
        override = q.get('space_auto_consolidation', (tenant_id, space_id))
        override = override['threshold'] if override is not None and override['space_incarnation'] == row['created_at'] else None
        pause = q.get('space_maintenance', (tenant_id, space_id)) or tenant_pause
        archive = row['mid_archive_enabled']
        spaces.append(dict(
            space_id=space_id, kind=row['kind'], status=row['status'], created_at=row['created_at'], owner=owner,
            project_id=None if binding is None else binding['project_id'],
            binding_id=None if binding is None else binding['binding_id'],
            _can_rebuild=row['kind'] == 'common' and row['status'] == 'active' and not row['mesh_bound'] and row['mesh_transition_id'] is None,
            accesses=access_list('space', space_id),
            settings=dict(
                # null: the instance default applies.
                mid_file_threshold_bytes=row['mid_file_threshold_bytes'],
                mid_archive_enabled=None if archive is None else bool(archive),
                # #3721: the space's override decides, otherwise the instance setting. The run
                # state is read per opened space with the space-setup call, not for the list.
                automatic_consolidation=automatic_summary(
                    default_threshold if override is None else override,
                    'instance' if override is None else 'space', override),
                maintenance=dict(
                    paused=pause is not None,
                    scope=None if pause is None else 'tenant' if pause is tenant_pause else 'space',
                    mode=None if pause is None else pause['mode'],
                    paused_at=None if pause is None else pause['paused_at']))))
    projects = [dict(project_id=row['project_id'], name=row['name'], accesses=access_list('project', row['project_id']))
                for row in project_rows]
    return dict(
        **({'next_page': cursor} if page else {}),
        tenant_id=tenant_id,
        projects=sorted(projects, key=lambda row: row['project_id']),
        spaces=sorted(spaces, key=lambda row: row['space_id']))


async def operator_memory_overview(runtime, secret, window, after=None):
    """ACCESS-6a (#2194): a current operator's read of the tenant's memory operations.

    Read-only and content-free: the authority projection above, plus per-space
    outcome counters from the derived analytics history (counts, finish times
    and closed failure codes only). The operator gate is checked again after
    the analytics read, so a grant revoked meanwhile returns nothing.
    """
    from hivemind_authority.loader import offload_read
    from .analytics import read_surface
    from .control_errors import ControlError

    if window not in OPERATION_WINDOWS:
        raise ControlError('control_input')
    now = runtime.clock()
    result = await offload_read(runtime.authority, runtime.authority.read, None,
                                lambda q: _store_operator_projection(q, secret, now, runtime, after))
    surface = read_surface()
    if surface is None:
        outcomes = {'status': 'unavailable', 'reason': 'not_started'}
    else:
        outcomes = await surface.space_outcomes([row['space_id'] for row in result['spaces']], window=window)
    from .operator_health import enrich
    from .auth_browser import hashed
    from .auth_policy import store_admit, deny
    def selected(q):
        admitted = store_admit(q, 'session', hashed(secret), runtime.clock())
        if admitted.tenant_id != result['tenant_id']:
            deny()
        session = q.scoped(admitted.tenant_id).get('browser_sessions', (admitted.credential_id,))
        return dict(user_id=admitted.principal_id, session_id=admitted.credential_id, binding_id=session['connection_id'])
    if after is None:
        caller = await offload_read(runtime.authority, runtime.authority.read, None, selected)
        import asyncio
        try:
            await asyncio.wait_for(enrich(runtime, result['spaces'], caller), timeout=14)
        except TimeoutError:
            pass  # Unfinished rows retain incomplete health in the legacy single-read response.
    # Recheck both operator authority and space incarnations after the asynchronous probes.
    # A tenant switch rotates the session, so the same cookie cannot change tenant.
    later = runtime.clock()
    def verify(q):
        tenant = _store_operator_tenant(q, secret, later, runtime)
        if tenant != result['tenant_id']:
            deny()
        scoped = q.scoped(tenant)
        rows = (scoped.scan('spaces') if after is None else
                (r for s in result['spaces'] if (r := scoped.get('spaces', (s['space_id'],))) is not None))
        return {(r['space_id'], r['created_at']) for r in rows if r['retired_at'] is None}
    current = await offload_read(runtime.authority, runtime.authority.read, None, verify)
    before = len(result['spaces'])
    result['spaces'] = [s for s in result['spaces'] if (s['space_id'], s['created_at']) in current]
    result['health_scope_complete'] = len(current) == before == len(result['spaces'])

    counters = outcomes.get('spaces') or {}
    for space in result['spaces']:
        space.pop('_can_rebuild', None)
        space['operations'] = counters.get(space['space_id'])
    result['operations'] = {key: outcomes[key] for key in ('status', 'reason', 'as_of', 'window') if key in outcomes}
    return result


AUTOMATIC_STATE_TIMEOUT_SECONDS = 10


async def space_automatic_state(space_id):
    """One space's automatic consolidation state for the Memory Operations drawer (#3721).

    Read at each opening with ``status()``, as the space page reads it, nothing cached;
    a read that fails or times out is ``unavailable``.
    """
    import asyncio
    from .mid_automation import get_auto_consolidation_service
    try:
        status = await asyncio.wait_for(get_auto_consolidation_service().status(space_id),
                                        AUTOMATIC_STATE_TIMEOUT_SECONDS)
        # status() reports a state it could not read as blocked/automatic_state_unavailable;
        # the drawer says "unavailable" for it rather than "needs attention".
        if status['reason'] == 'automatic_state_unavailable':
            return dict(state='unavailable', reason='automatic_state_unavailable')
        return dict(state=status['state'], reason=status['reason'])
    except Exception:
        return dict(state='unavailable', reason='automatic_state_unavailable')


async def operator_health_batch(runtime, secret, ids=None, *, after=None):
    """Recheck the tenant, authority and each requested incarnation on both sides of Graph I/O."""
    from hivemind_authority.loader import offload_read
    from .auth_browser import hashed
    from .auth_policy import store_admit, deny
    from .operator_health import enrich

    def scope(q, keys, cursor=None):
        now = runtime.clock()
        tenant = _store_operator_tenant(q, secret, now, runtime)
        identity = store_admit(q, 'session', hashed(secret), now)
        scoped = q.scoped(tenant)
        session = scoped.get('browser_sessions', (identity.credential_id,))
        caller = dict(user_id=identity.principal_id, session_id=identity.credential_id, binding_id=session['connection_id'])
        spaces = []
        tenant_pause = scoped.get('tenant_maintenance', (tenant,))
        next_space = None
        if keys is None:
            source = scoped.operator_space_page(cursor, OPERATOR_HEALTH_BATCH + 1)
            if len(source) > OPERATOR_HEALTH_BATCH:
                next_space = source[OPERATOR_HEALTH_BATCH - 1]['space_id']
            source = source[:OPERATOR_HEALTH_BATCH]
        else:
            source = (scoped.get('spaces', (sid,)) for sid in keys)
        for row in source:
            if row is None or row['retired_at'] is not None:
                continue
            sid = row['space_id']
            paused = bool(tenant_pause or scoped.get('space_maintenance', (tenant, sid)))
            spaces.append(dict(space_id=sid, created_at=row['created_at'],
                _can_rebuild=row['kind'] == 'common' and row['status'] == 'active' and not row['mesh_bound']
                    and row['mesh_transition_id'] is None, settings={'maintenance': {'paused': paused}}))
        return tenant, caller, spaces, next_space

    async def read_scope(keys, cursor=None):
        return await offload_read(runtime.authority, runtime.authority.read, None, lambda q: scope(q, keys, cursor))
    tenant, caller, spaces, next_space = await read_scope(ids, after)
    await enrich(runtime, spaces, caller)
    current_tenant, current_caller, current, _ = await read_scope([s['space_id'] for s in spaces])
    if tenant != current_tenant or caller != current_caller:
        deny()
    allowed = {s['space_id']: s for s in current}
    verified = []
    for space in spaces:
        sid = space['space_id']
        current_space = allowed.get(sid)
        if current_space is None or current_space['created_at'] != space['created_at']:
            continue
        health = space.pop('health')
        if current_space != space:
            # A pause or loss of rebuild eligibility during the probe invalidates
            # the previous observation, even when the incarnation is unchanged.
            health = dict(complete=False, incidents=[])
        verified.append(dict(space_id=sid, created_at=space['created_at'], health=health))
    return dict(tenant_id=tenant, next_space=next_space, spaces=verified)


def space_setup_options(runtime, secret, query, space_id):
    """Only someone who can create a shared space can query its setup inventory: a deployment operator, or a
    manager of the session's tenant (#3814).

    Called without a space context (no query parameters), the answer keeps its shape
    and mid_archive_eligibility has no space to evaluate; the create-space wizard
    reads only the agent inventory from that call (#3314).
    """
    from ..config import get_settings
    from .auth_browser import hashed
    from .auth_policy import deny, store_admit, store_current_operator_grant, store_tenant_manager
    from .mid_archive import archive_eligibility

    now = runtime.clock()
    def read(instance):
        identity = store_admit(instance, 'session', hashed(secret), now)
        if identity.tenant_id is None:
            deny()
        q = instance.scoped(identity.tenant_id)
        session = q.get('browser_sessions', (identity.credential_id,))
        operator = store_current_operator_grant(instance, session, runtime)
        if ((operator is None or operator['revoked_at'] is not None)
                and not store_tenant_manager(instance, identity.tenant_id, identity.principal_id)):
            deny()
        if query is not None:
            rows = q.space_setup_recipients(identity.principal_id, query)
            recipients = [dict(row) for row in rows[:20]]
            users = {row['id']: row for row in recipients if row['kind'] == 'user'}
            for row in q.space_setup_group_memberships(list(users)):
                users[row['member_id']].setdefault('groups', []).append(row['group_id'])
            return {'recipients': recipients, 'has_more': len(rows) > 20}
        settings = get_settings()
        from .auth_automation import instance_threshold
        agents = [dict(kind='agent', id=row['agent_id'], name=row['name'])
                  for row in q.scan('agents') if row['owner_user_id'] == identity.principal_id
                  and row['kind'] == 'owned' and row['status'] == 'active']
        # #3721: an existing space of the operator's tenant also gets its automatic state, read
        # after this store read by the caller; a typed id of a space to create gets none.
        existing = space_id is not None and q.get('spaces', (space_id,)) is not None
        return dict(agents=sorted(agents, key=lambda row: (row['name'].casefold(), row['id'])),
                    short_threshold=instance_threshold(settings),
                    mid_file_threshold_bytes=settings.bank_file_max_size,
                    mid_archive_eligibility=archive_eligibility(settings, space_id),
                    **({'_automatic_space': space_id} if existing else {}))
    return runtime.authority.read(None, read)
