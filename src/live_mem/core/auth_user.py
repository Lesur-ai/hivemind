"""Same-account secret/current-state seam; browser authentication belongs to707."""
from .auth_policy import store_current_operator_grant
from hivemind_authority.claude import claude_agent_id, is_claude_agent
from hivemind_identity.values import canonical_uuid
from .control_errors import ControlError


def store_lookup_user(store, bearer, now, email, connection_id=None):
    from hivemind_identity.values import canonical_uuid, IdentityValidationError
    from .auth_browser import hashed
    from .auth_email import normalized_email
    from .auth_policy import deny, store_admit, store_system_operator
    try:
        normalized = normalized_email(email)
        if connection_id is not None:
            canonical_uuid(connection_id)
    except IdentityValidationError:
        raise ControlError('control_input') from None
    def lookup(instance):
        identity = store_admit(instance, 'credential', hashed(bearer), now)
        if not store_system_operator(instance, identity.tenant_id, identity.principal_id):
            deny()
        q = instance.scoped(identity.tenant_id)
        from hivemind_identity.email import select_email_row
        try:
            user = select_email_row(q.scan('users'), normalized, email)
        except IdentityValidationError:
            # ADR-0038: accounts differing only by case are never chosen between.
            raise ControlError('control_conflict') from None
        if user is None:
            return {'status': 'not_found'}
        bindings = [b for b in instance.scan('oidc_bindings') if b['user_id'] == user['user_id'] and b['status'] == 'active']
        if connection_id is not None and not any(b['connection_id'] == connection_id for b in bindings):
            return {'status': 'not_found'}
        bindings.sort(key=lambda b: (b['linked_at'], b['connection_id']))
        grant = instance.get('operator_grants', (user['user_id'],))
        return {'status': 'found', 'user': {'user_id': user['user_id'], 'display_email': user['email'],
            'trust_domain_id': bindings[0]['connection_id'] if bindings else None, 'user_status': user['status'],
            'eligible': user['status'] == 'active', 'deployment_operator': grant is not None and grant['revoked_at'] is None}}
    return store.read(None, lookup)


def normalize_user_display_name(value):
    """Accept a human label independently of login identifiers."""
    from .auth_native_values import normalize_display_name

    return normalize_display_name(value, 256)


def store_human_display_name(store, cookie, csrf, now, event_id, user_id, value, expected_revision, *, retry):
    from hivemind_authority.protocol import canonical_utc
    from hivemind_identity.values import IdentityValidationError
    from .auth_native import _store_human_transaction
    from .auth_policy import deny

    name = normalize_user_display_name(value)
    try:
        canonical_uuid(user_id)
    except IdentityValidationError:
        raise ControlError('control_input') from None
    if name is None or expected_revision is None or not canonical_utc(expected_revision):
        raise ControlError('control_input')

    def operator(q, session):
        grant = store_current_operator_grant(q, session)
        tenant = session['tenant_id']
        membership = q.scoped(tenant).get('tenant_members', (tenant, session['user_id']))
        return (grant is not None and grant['revoked_at'] is None
                and membership is not None and membership['revoked_at'] is None)

    def change(tx, session):
        tenant = session['tenant_id']
        scoped = tx.scoped(tenant)
        user = scoped.get('users', (user_id,))
        membership = scoped.get('tenant_members', (tenant, user_id))
        if user is None or user['status'] == 'deleted' or membership is None or membership['revoked_at'] is not None:
            deny()
        if user['updated_at'] != expected_revision or now <= expected_revision:
            raise ControlError('control_conflict')
        tx.put('users', dict(user) | {'display_name': name, 'updated_at': now})

    return _store_human_transaction(store, cookie, csrf, now, event_id, 'user_display_name_set', 'user', user_id,
                                    change, retry=retry, session_check=operator)


def _store_suspend(tx, tenant_id, principal_kind, principal_id, now):
    from .auth_policy import deny
    q = tx.scoped(tenant_id)
    table = 'users' if principal_kind == 'user' else 'agents'
    row = q.get(table, (principal_id,))
    if (row is None or row['status'] in ('suspended', 'deleted')
            or principal_kind == 'user' and row['updated_at'] > now
            or principal_kind == 'agent' and is_claude_agent(row)):
        deny()
    from .auth_policy import protect_last_operator
    protect_last_operator(tx, principal_kind, principal_id, tenant_id)
    changed = dict(row) | {'status': 'suspended'}
    if principal_kind == 'user':
        tx.put(table, changed | {'updated_at': now})
    else:
        q.put(table, changed | {'revision': row['revision'] + 1})


def _store_delete(tx, tenant_id, principal_kind, principal_id, now):
    from .auth_policy import deny
    scoped = tx.scoped(tenant_id)
    table = 'users' if principal_kind == 'user' else 'agents'
    principal = scoped.get(table, (principal_id,))
    if principal is None or principal['status'] == 'deleted' or principal_kind == 'user' and principal['updated_at'] > now:
        deny()
    if principal_kind == 'user':
        from .auth_policy import protect_last_operator
        protect_last_operator(tx, 'user', principal_id, tenant_id)
        tx.put('users', dict(principal) | {'status': 'deleted', 'updated_at': now})
        operator = tx.get('operator_grants', (principal_id,))
        if operator is not None and operator['revoked_at'] is None:
            tx.put('operator_grants', dict(operator) | {'revoked_at': now})
        for binding in tx.scan('oidc_bindings'):
            if binding['user_id'] == principal_id and binding['status'] == 'active':
                tx.put('oidc_bindings', dict(binding) | {'status': 'disabled'})
        for session in tx.scan('browser_sessions'):
            if session['user_id'] == principal_id and session['revoked_at'] is None:
                if session['updated_at'] > now:
                    deny()
                tx.put('browser_sessions', dict(session) | {'revoked_at': now, 'updated_at': now})
        tenants = [t['tenant_id'] for t in tx.scan('tenants')]
    else:
        from .auth_policy import protect_last_operator
        if is_claude_agent(principal):
            deny()
        protect_last_operator(tx, 'agent', principal_id, tenant_id)
        scoped.put('agents', dict(principal) | {'status': 'deleted', 'revision': principal['revision'] + 1})
        operator = tx.get('agent_operator_grants', (principal_id,))
        if operator is not None and operator['revoked_at'] is None:
            tx.put('agent_operator_grants', dict(operator) | {'revoked_at': now})
        tenants = [tenant_id]
    for tenant in tenants:
        q = tx.scoped(tenant)
        agents = ({r['agent_id'] for r in q.scan('agents') if r['owner_user_id'] == principal_id}
                  if principal_kind == 'user' else {principal_id})
        if principal_kind == 'user':
            for session in q.scan('browser_sessions'):
                if session['user_id'] == principal_id and session['revoked_at'] is None:
                    if session['updated_at'] > now:
                        deny()
                    q.put('browser_sessions', dict(session) | {'revoked_at': now, 'updated_at': now})
            for member in q.scan('group_members'):
                if member['member_kind'] == 'user' and member['member_id'] == principal_id:
                    q.delete('group_members', (member['group_id'], member['member_kind'], member['member_id']))
        for grant in q.scan('grants'):
            if (grant['revoked_at'] is None and ((principal_kind == 'user' and grant['subject_kind'] == 'user'
                    and grant['subject_id'] == principal_id) or grant['subject_kind'] == 'agent' and grant['subject_id'] in agents)):
                q.put('grants', dict(grant) | {'revoked_at': now})
        for credential in q.scan('credentials'):
            if credential['principal_id'] in agents and credential['revoked_at'] is None:
                q.put('credentials', dict(credential) | {'revoked_at': now})
        for grant in q.scan('oauth_grants'):
            if (grant['agent_id'] in agents or principal_kind == 'user' and grant['user_id'] == principal_id) and grant['revoked_at'] is None:
                q.put('oauth_grants', dict(grant) | {'revoked_at': now})


def store_suspend_principal(store, cookie, csrf, now, event_id, principal_kind, principal_id, *, terminal_status='suspended', retry=None):
    """Suspend a current tenant principal with an operator's current session."""
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    if principal_kind not in ('user', 'agent') or type(principal_id) is not str or terminal_status not in ('suspended', 'deleted'):
        raise ControlError('control_input')
    def suspend(tx, session):
        operator = store_current_operator_grant(tx, session)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        (_store_suspend if terminal_status == 'suspended' else _store_delete)(tx, session['tenant_id'], principal_kind, principal_id, now)
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'principal_suspend' if terminal_status == 'suspended' else 'principal_delete',
                                    principal_kind, principal_id, suspend, retry=retry)


def store_merge_user(store, cookie, csrf, now, event_id, user_id, into_user_id, expected_revision,
                     expected_into_user_id, *, retry):
    """#2747: retire ``user_id`` and make its address and Claude identity resolve to ``into_user_id``.

    The retired account is deleted as **Delete user** deletes it, unless it already was, and keeps its address
    reserved. Its Claude binding then names the surviving account's dedicated agent; nothing else moves.
    ``expected_into_user_id`` is the account it was shown merged into, or ``None``: a deleted account's own
    revision never changes, so this is what refuses the second of two confirmations.
    """
    from hivemind_authority.claude import USER_MERGE_ACTION
    from hivemind_authority.protocol import canonical_utc
    from hivemind_identity.email import rows_with_email
    from .auth_claude_exchange import CLAUDE_AGENT_NAME
    from .auth_email import revoke_all_claude_access
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    from .canonical_json import encode

    if (type(user_id) is not str or type(into_user_id) is not str or user_id == into_user_id
            or type(expected_revision) is not str or not canonical_utc(expected_revision)
            or expected_into_user_id is not None and type(expected_into_user_id) is not str):
        raise ControlError('control_input')

    def merge(tx, session):
        operator = store_current_operator_grant(tx, session)
        if operator is None or operator['revoked_at'] is not None or user_id == session['user_id']:
            deny()
        tenant = session['tenant_id']
        q = tx.scoped(tenant)
        source, successor = q.get('users', (user_id,)), q.get('users', (into_user_id,))
        if source is None or successor is None:
            deny()
        membership = q.get('tenant_members', (tenant, into_user_id))
        binding = q.get('claude_agent_bindings', (tenant, user_id))
        named = None if binding is None else q.get('agents', (binding['agent_id'],))['owner_user_id']
        previous = None if named == user_id else named
        if (previous != expected_into_user_id or previous == into_user_id
                or source['updated_at'] != expected_revision or successor['status'] != 'active'
                or membership is None or membership['revoked_at'] is not None
                # ADR-0038: a live account holding the same address in another case keeps it.
                or any(row['user_id'] != user_id and row['status'] != 'deleted'
                       for row in rows_with_email(tx.scan('users'), source['email_normalized']))):
            raise ControlError('control_conflict')
        if source['status'] != 'deleted':
            # Retiring the account ends it everywhere, so it may not still serve another tenant.
            for other in tx.scan('tenants'):
                row = tx.scoped(other['tenant_id']).get('tenant_members', (other['tenant_id'], user_id))
                if other['tenant_id'] != tenant and row is not None and row['revoked_at'] is None:
                    raise ControlError('control_conflict')
            _store_delete(tx, tenant, 'user', user_id, now)
        agent_id, retired_agent = claude_agent_id(tenant, into_user_id), claude_agent_id(tenant, user_id)
        agent = q.get('agents', (agent_id,))
        if agent is None:
            agent = dict(agent_id=agent_id, tenant_id=tenant, name=CLAUDE_AGENT_NAME, kind='owned', status='active',
                         owner_user_id=into_user_id, revision=1)
            q.put('agents', agent)
        if previous is not None:
            # Correcting an earlier merge: the account it named keeps no access obtained through this address.
            revoke_all_claude_access(tx, tenant, previous, now)
        moved = [(user_id, binding)] + [(row['user_id'], row) for row in q.scan('claude_agent_bindings')
                                        if row['agent_id'] == retired_agent and row['user_id'] != user_id]
        for merged_id, row in moved:
            q.put('claude_agent_bindings', dict(tenant_id=tenant, user_id=merged_id, agent_id=agent_id,
                  agent_revision=agent['revision'], revision=1 if row is None else row['revision'] + 1, enabled=1))

    return _store_human_transaction(store, cookie, csrf, now, event_id, USER_MERGE_ACTION, 'user', user_id, merge,
                                    retry=retry, detail=encode({'into_user_id': into_user_id}).decode())


def store_manage_owned_agent(store, cookie, csrf, now, event_id, agent_id, expected_revision, operation, *, name=None, retry):
    """Change an agent owned by the current browser user in the selected tenant."""
    from .auth_native import _store_human_transaction
    from .auth_native_values import normalize_display_name
    from .auth_policy import deny

    if operation not in ('rename', 'delete') or type(expected_revision) is not int or expected_revision < 1:
        raise ControlError('control_input')
    if operation == 'rename' and (name := normalize_display_name(name, 256)) is None:
        raise ControlError('control_input')

    def change(tx, session):
        q = tx.scoped(session['tenant_id'])
        agent = q.get('agents', (agent_id,))
        if (agent is None or agent['kind'] != 'owned' or agent['owner_user_id'] != session['user_id']
                or agent['status'] == 'deleted'):
            deny()
        if agent['revision'] != expected_revision:
            raise ControlError('control_conflict')
        if operation == 'delete':
            _store_delete(tx, session['tenant_id'], 'agent', agent_id, now)
        elif agent['name'] != name:
            q.put('agents', dict(agent, name=name, revision=expected_revision + 1))

    action = 'principal_delete' if operation == 'delete' else 'agent_rename'
    return _store_human_transaction(store, cookie, csrf, now, event_id, action, 'agent', agent_id, change, retry=retry)


def store_system_suspend(store, bearer, now, event_id, principal_kind, principal_id, *, terminal_status='suspended', retry=None):
    from .auth_native import _store_system_transaction
    if principal_kind not in ('user', 'agent') or type(principal_id) is not str or terminal_status not in ('suspended', 'deleted'):
        raise ControlError('control_input')
    return _store_system_transaction(store, bearer, now, event_id, 'principal_suspend' if terminal_status == 'suspended' else 'principal_delete', principal_kind, principal_id,
        lambda tx, identity, target: (_store_suspend if terminal_status == 'suspended' else _store_delete)(tx, identity.tenant_id, principal_kind, target, now), instance_command=True, retry=retry)


def _store_membership_operators(tx, tenant_id=None):
    """Count usable human memberships and either kind of active operator."""
    from .auth_policy import store_system_operator, store_human_operator
    tenants = [t for t in tx.scan('tenants') if t['status'] == 'active'
               and (tenant_id is None or t['tenant_id'] == tenant_id)]
    for tenant in tenants:
        q = tx.scoped(tenant['tenant_id'])
        for member in q.scan('tenant_members'):
            if store_human_operator(tx, member['user_id'], tenant['tenant_id']):
                return True
        if any(store_system_operator(tx, tenant['tenant_id'], a['agent_id']) for a in q.scan('agents')):
            return True
    return False


def _store_tenant_member_change(tx, tenant_id, user_id, operation, role, now):
    from .auth_policy import deny
    tenant, user = tx.get('tenants', (tenant_id,)), tx.get('users', (user_id,))
    if (tenant is None or tenant['status'] != 'active' or user is None
            or operation == 'add' and user['status'] not in ('active', 'pending')):
        deny()
    q = tx.scoped(tenant_id)
    member = q.get('tenant_members', (tenant_id, user_id))
    if operation == 'add':
        q.put('tenant_members', dict(tenant_id=tenant_id, user_id=user_id, role=role, revoked_at=None))
        return
    if member is None:
        return
    # Retain the FK anchor for historical sessions, owned agents and content.
    q.put('tenant_members', dict(member) | {'revoked_at': now})
    binding = q.get('claude_agent_bindings', (tenant_id, user_id))
    named = None if binding is None else q.get('agents', (binding['agent_id'],))['owner_user_id']
    if named not in (None, user_id):
        # #2747: this account's address opened access to the account it was merged into; that access ends with it.
        from .auth_email import revoke_all_claude_access
        revoke_all_claude_access(tx, tenant_id, named, now)
    operator = tx.get('operator_grants', (user_id,))
    if user['status'] == 'active' and operator is not None and operator['revoked_at'] is None:
        if (not _store_membership_operators(tx) or tenant_id == tx.default_tenant_id
                and not _store_membership_operators(tx, tenant_id)):
            deny()
    for session in q.scan('browser_sessions'):
        if session['user_id'] == user_id and session['revoked_at'] is None:
            if session['updated_at'] > now:
                deny()
            q.put('browser_sessions', dict(session) | {'revoked_at': now, 'updated_at': now})
    for grant in q.scan('grants'):
        if grant['subject_kind'] == 'user' and grant['subject_id'] == user_id and grant['revoked_at'] is None:
            space = q.get('spaces', (grant['scope_id'],)) if grant['scope_kind'] == 'space' else None
            if (space is not None and space['kind'] == 'personal' and space['owner_user_id'] == user_id
                    and grant['level'] == 'manage'):
                continue  # Retained owner grant; membership still gates all access (pilot e3b08d9e).
            q.put('grants', dict(grant) | {'revoked_at': now})
    for member in q.scan('group_members'):
        if member['member_kind'] == 'user' and member['member_id'] == user_id:
            q.delete('group_members', (member['group_id'], 'user', user_id))
    dedicated_id = claude_agent_id(tenant_id, user_id)
    for agent in q.scan('agents'):
        if agent['owner_user_id'] != user_id or agent['status'] != 'active':
            continue
        if agent['agent_id'] == dedicated_id:
            # A later membership grant must never revive pre-removal credentials.
            q.put('agents', dict(agent, revision=agent['revision'] + 1))
            for table, principal in (('credentials', 'principal_id'), ('oauth_grants', 'agent_id')):
                for row in q.scan(table):
                    if row[principal] == dedicated_id and row['revoked_at'] is None:
                        q.put(table, dict(row, revoked_at=now))
        else:
            q.put('agents', dict(agent, status='suspended', revision=agent['revision'] + 1))


def _store_tenant_member_input(operation, user_id, role, reason):
    from hivemind_authority.audit import encode
    from hivemind_identity.values import IdentityValidationError
    from unicodedata import category
    try:
        canonical_uuid(user_id)
    except (IdentityValidationError, TypeError, ValueError):
        raise ControlError('control_input') from None
    if (operation not in ('add', 'remove') or operation == 'add' and role not in ('member', 'manager')
            or operation == 'remove' and role is not None or type(reason) is not str
            or not reason.strip() or len(reason.encode()) > 1024 or any(category(c) == 'Cc' for c in reason)):
        raise ControlError('control_input')
    detail = encode({'reason': reason})
    if len(detail) > 2048:
        raise ControlError('control_input')
    return detail.decode()


def store_tenant_member(store, cookie, csrf, now, event_id, *, operation, user_id, role=None, reason, retry=None):
    """Operator membership administration within the browser's selected tenant."""
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    detail = _store_tenant_member_input(operation, user_id, role, reason)
    def change(tx, session):
        grant = store_current_operator_grant(tx, session)
        if grant is None or grant['revoked_at'] is not None:
            deny()
        _store_tenant_member_change(tx, session['tenant_id'], user_id, operation, role, now)
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'tenant_member_' + operation,
        'user', user_id, change, retry=retry, detail=detail)


def store_system_tenant_member(store, bearer, now, event_id, *, operation, user_id, role=None, reason, retry=None):
    """Imported system operator counterpart, scoped to the bearer's tenant."""
    from .auth_native import _store_system_transaction
    detail = _store_tenant_member_input(operation, user_id, role, reason)
    return _store_system_transaction(store, bearer, now, event_id, 'tenant_member_' + operation, 'user', user_id,
        lambda tx, identity, target: _store_tenant_member_change(tx, identity.tenant_id, target, operation, role, now),
        instance_command=True, retry=retry, detail=detail)


def tenant_member_action(action):
    """Closed public shapes shared by native reductions and browser actions."""
    tag = action.get('tag')
    if (tag not in ('tenant_member_add', 'tenant_member_remove')
            or set(action) != ({'tag', 'user_id', 'role', 'reason'} if tag == 'tenant_member_add'
                               else {'tag', 'user_id', 'reason'})):
        raise ControlError('control_input')
    return dict(operation=tag.removeprefix('tenant_member_'), user_id=action['user_id'],
                role=action.get('role'), reason=action['reason'])
