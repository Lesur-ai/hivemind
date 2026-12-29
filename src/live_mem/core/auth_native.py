"""Native and browser administration transactions on the authority store."""
from .auth_policy import store_current_operator_grant
from datetime import timedelta
import re
import secrets
from uuid import uuid4

from hivemind_identity._directory_validation import utc
from .auth_native_values import normalize_display_name
from .control_errors import ControlError
from .canonical_json import encode
from .auth_policy import RuntimeRefusal


def _store_audit_refusal(store, now, actor_kind, actor_id, credential_kind, credential_id, action, target_kind, target_id, error, *, reason=None):
    """Record a post-admission refusal without changing its public outcome."""
    import logging
    from hivemind_authority.protocol import Audit
    reason = reason or (str(error) if isinstance(error, ControlError) else 'control_authority')
    if reason == 'control_input':
        return
    if reason not in ('control_authority', 'control_conflict', 'control_capacity', 'control_epoch', 'invalid_grant', 'invalid_scope', 'temporarily_unavailable'):
        reason = 'control_authority'
    try:
        store.append_audit(Audit(str(uuid4()), now, actor_kind, actor_id, credential_kind, credential_id,
            action, target_kind, target_id, 'refused', encode({'reason': reason}).decode()))
    except Exception:
        logging.getLogger(__name__).warning('authority refusal audit append failed')


def _store_human_transaction(store, cookie, csrf, now, event_id, action, target_kind, target_id, command, *, resolve_target=None, retry=None, info=None, session_check=None, detail='{}', outcome='success'):
    """Authenticate a selected-tenant session again inside its transaction."""
    import hmac
    from hivemind_authority.protocol import Audit, StoreError, canonical_utc
    from .auth_browser import hashed
    from .auth_policy import deny, store_admit

    if now is None or not canonical_utc(now) or info is None and (type(cookie) is not str or type(csrf) is not str):
        deny()
    cookie_hash, csrf_hash = (hashed(cookie), hashed(csrf)) if info is None else (None, None)
    admitted = None

    def authenticated(q):
        nonlocal admitted
        if info is not None:
            from .auth_policy import store_browser_identity
            identity = store_browser_identity(q, info, now)
            if identity.tenant_id is None:
                deny()
            session = q.scoped(identity.tenant_id).get('browser_sessions', (identity.credential_id,))
        else:
            identity = store_admit(q, 'session', cookie_hash, now)
            if identity.tenant_id is None:
                deny()
            session = q.scoped(identity.tenant_id).get('browser_sessions', (identity.credential_id,))
        if session is None or info is None and not hmac.compare_digest(session['csrf_hash'], csrf_hash):
            deny()
        admitted = (session['user_id'], session['session_id'])
        if session_check is not None and not session_check(q, session):
            deny()
        return session

    def prepare(q):
        session = dict(authenticated(q))
        if retry is not None:
            scoped = q.scoped(session['tenant_id'])
            receipt = scoped.get('command_receipts', (event_id,))
            if receipt is not None:
                if (receipt['request_digest'], receipt['actor_kind'], receipt['actor_id'], receipt['credential_id']) != (
                        retry[0], 'user', session['user_id'], session['session_id']):
                    raise ControlError('control_conflict')
                return session, q.store_version, receipt['target_id'], receipt['public_result']
            if scoped.receipt_in_use(event_id):
                raise ControlError('control_conflict')
        target = target_id if resolve_target is None else resolve_target(q, session)
        return session, q.store_version, target, None

    try:
        for _ in range(3):
            admitted = None
            session, version, actual_target, replayed = store.read(None, prepare)
            if replayed is not None:
                import json
                return json.loads(replayed)
            audit = Audit(event_id, now, 'user', session['user_id'], 'session', session['session_id'],
                          action, target_kind, actual_target, outcome, detail)
            def apply(tx):
                current = authenticated(tx)
                if current['session_id'] != session['session_id'] or current['user_id'] != session['user_id']:
                    deny()
                result = command(tx, current) if resolve_target is None else command(tx, current, actual_target)
                if retry is not None:
                    public = retry[1](result) if callable(retry[1]) else retry[1]
                    tx.scoped(current['tenant_id']).put('command_receipts', dict(parent_request_id=event_id,
                        tenant_id=current['tenant_id'], request_digest=retry[0], actor_kind='user', actor_id=current['user_id'],
                        credential_id=current['session_id'], action=action, target_kind=target_kind, target_id=actual_target,
                        outcome='success', public_result=public, event_id=event_id, created_at=now))
                return result
            try:
                return store.transact(None, version, audit, apply)
            except StoreError as error:
                if str(error) != 'conflict':
                    raise
        raise StoreError('conflict')
    except (RuntimeRefusal, ControlError) as error:
        if admitted is not None:
            _store_audit_refusal(store, now, 'user', admitted[0], 'session', admitted[1], action, target_kind, target_id, error)
        raise
    except StoreError as error:
        if admitted is not None and str(error) == 'constraint':
            _store_audit_refusal(store, now, 'user', admitted[0], 'session', admitted[1], action, target_kind,
                                 target_id, ControlError('control_conflict'))
        raise


def store_space_grant(store, cookie, csrf, now, event_id, grant_id, subject_kind, subject_id, space_id, level,
                      *, operation='create', scope_kind='space', retry=None, space_incarnation=None):
    """Create or revoke a resource grant after rechecking the caller transactionally."""
    from .auth_policy import deny, store_group_delegable, store_user_actions, store_project_actions
    if (subject_kind not in ('user', 'agent', 'group') or level not in ('read', 'write', 'manage')
            or operation not in ('create', 'remove') or scope_kind not in ('space', 'project')):
        deny()

    def grant_target(q, session):
        if operation != 'create':
            return grant_id
        scoped = q.scoped(session['tenant_id'])
        return next((row['grant_id'] for row in scoped.scan('grants') if
                     (row['subject_kind'], row['subject_id'], row['scope_kind'], row['scope_id']) ==
                     (subject_kind, subject_id, scope_kind, space_id)), grant_id)

    def create(tx, current, actual_grant_id):
        q = tx.scoped(current['tenant_id'])
        target = q.get('spaces' if scope_kind == 'space' else 'projects', (space_id,))
        operator = store_current_operator_grant(tx, current)
        existing = q.get('grants', (actual_grant_id,))
        is_operator = operator is not None and operator['revoked_at'] is None
        target_user = subject_id if subject_kind == 'user' else None
        if subject_kind == 'agent':
            target_agent = q.get('agents', (subject_id,))
            target_user = None if target_agent is None else target_agent['owner_user_id']
        target_operator = None if target_user is None else tx.get('operator_grants', (target_user,))
        actions = (store_user_actions(q, current['user_id'], space_id) if scope_kind == 'space'
                   else store_project_actions(q, 'user', current['user_id'], space_id))
        subject_group = q.get('groups', (subject_id,)) if subject_kind == 'group' else None
        if space_incarnation is not None:
            if target is None or target['created_at'] != space_incarnation:
                deny()
        if operation == 'create':
            # Recipient authority must not depend on an optional client
            # precondition. Keep revocation possible for old invalid grants.
            if subject_kind == 'agent' and (target_agent is None or target_agent['status'] != 'active'
                    or not is_operator and target_agent['owner_user_id'] != current['user_id']):
                deny()
            if subject_kind == 'user':
                recipient = q.get('users', (subject_id,))
                if recipient is None or recipient['status'] != 'active':
                    deny()
        if (target is None or scope_kind == 'space' and (target['status'] != 'active' or target['retired_at'] is not None or target['kind'] == 'personal')
                or subject_kind == 'group' and (subject_group is None or subject_group['status'] != 'active')
                or not (is_operator or 'manage' in actions)
                # #2475: the same group rules as change_space_access (operator members, first exposure, coverage).
                or not is_operator and subject_kind == 'group' and not store_group_delegable(
                    tx, q, current['user_id'], subject_id, creating=operation == 'create',
                    reducing=operation == 'remove')
                or not is_operator and target_operator is not None and target_operator['revoked_at'] is None
                or operation == 'create' and existing is not None and (
                    existing['revoked_at'] is None or
                    (existing['subject_kind'], existing['subject_id'], existing['scope_kind'], existing['scope_id']) !=
                    (subject_kind, subject_id, scope_kind, space_id))):
            deny()
        if operation == 'remove':
            if (existing is None or existing['revoked_at'] is not None
                    or (existing['subject_kind'], existing['subject_id'], existing['scope_kind'],
                        existing['scope_id'], existing['level']) != (subject_kind, subject_id, scope_kind, space_id, level)):
                deny()
            q.put('grants', dict(existing) | {'revoked_at': now})
            return actual_grant_id
        q.put('grants', dict(grant_id=actual_grant_id, tenant_id=current['tenant_id'], subject_kind=subject_kind,
                            subject_id=subject_id, scope_kind=scope_kind, scope_id=space_id, level=level,
                            created_by=current['user_id'], revoked_at=None))
        return actual_grant_id

    if retry is not None:
        import json
        retry = (retry, lambda result: json.dumps({'grant_id': result}, sort_keys=True, separators=(',', ':')))
    result = _store_human_transaction(store, cookie, csrf, now, event_id, 'grant_' + operation, 'grant', grant_id,
                                      create, resolve_target=grant_target, retry=retry)
    return result['grant_id'] if isinstance(result, dict) else result


def _store_rebind(q, tenant_id, space_id, expected_binding_id, project_id, binding_id, space_incarnation=None):
    from .auth_policy import deny
    if (project_id is None) != (binding_id is None):
        deny()
    space, old = q.get('spaces', (space_id,)), q.get('space_bindings', (space_id,))
    # An unassigned space expects no binding, and neither has a space
    # recreated under the same ID: only the optional incarnation the caller
    # saw tells them apart (#2301).
    if (space is None or space['status'] != 'active' or space['retired_at'] is not None or space['kind'] != 'common'
            or space_incarnation is not None and space['created_at'] != space_incarnation
            or (None if old is None else old['binding_id']) != expected_binding_id):
        deny()
    if project_id is None:
        if old is None:
            deny()
        q.delete('space_bindings', (space_id,))
    else:
        if q.get('projects', (project_id,)) is None:
            deny()
        q.put('space_bindings', dict(space_id=space_id, tenant_id=tenant_id, project_id=project_id, binding_id=binding_id))


def store_project_rebind(store, cookie, csrf, now, event_id, space_id, expected_binding_id, project_id, binding_id, *,
                         retry=None, space_incarnation=None):
    """Atomically replace a space's project binding after an exact precondition."""
    from .auth_policy import deny
    def rebind(tx, current):
        operator = store_current_operator_grant(tx, current)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        _store_rebind(tx.scoped(current['tenant_id']), current['tenant_id'], space_id, expected_binding_id, project_id,
                      binding_id, space_incarnation)
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'space_project_rebind', 'space', space_id, rebind, retry=retry)


def store_rotate_credential(store, cookie, csrf, now, event_id, credential_id, new_id, *, expected_not_after=None, retry=None):
    """Rotate an owned agent credential without changing its agent or deadline."""
    from .auth_browser import hashed
    from .auth_policy import deny
    if credential_id == new_id:
        deny()
    secret = 'hm_' + secrets.token_urlsafe(32)

    def rotate(tx, current):
        q = tx.scoped(current['tenant_id'])
        credential = q.get('credentials', (credential_id,))
        if (credential is None or credential['kind'] != 'agent' or credential['revoked_at'] is not None
                or credential['not_after'] is not None and now >= credential['not_after']
                or expected_not_after is not None and credential['not_after'] != expected_not_after
                or q.get('credentials', (new_id,)) is not None):
            deny()
        agent = q.get('agents', (credential['principal_id'],))
        operator = store_current_operator_grant(tx, current)
        if (agent is None or agent['status'] != 'active'
                or not (agent['kind'] == 'owned' and agent['owner_user_id'] == current['user_id']
                        or agent['kind'] == 'system' and operator is not None and operator['revoked_at'] is None)):
            deny()
        q.put('credentials', dict(credential) | {'revoked_at': now})
        q.put('credentials', dict(credential) | {'credential_id': new_id, 'secret_hash': hashed(secret), 'revoked_at': None})
        return dict(agent_id=agent['agent_id'], credential_id=new_id, secret=secret,
                    expires_at_utc=credential['not_after'])

    result = _store_human_transaction(store, cookie, csrf, now, event_id,
                                    'credential_rotate', 'credential', credential_id, rotate, retry=_credential_receipt(retry))
    return result if 'secret' in result else result | {'secret': None}


def _credential_receipt(request_digest):
    if request_digest is None:
        return None
    import json
    return (request_digest, lambda result: json.dumps({key: result[key] for key in
        ('agent_id', 'credential_id', 'expires_at_utc')}, sort_keys=True, separators=(',', ':')))


def store_tenant_change(store, cookie, csrf, now, event_id, operation, tenant_id, name):
    """Operator-only creation, rename and suspension of a tenant."""
    from .auth_policy import deny
    if operation in ('create', 'rename'):
        name = normalize_display_name(name, None)
        if name is None:
            deny()
    if (operation not in ('create', 'rename', 'suspend') or type(tenant_id) is not str or not tenant_id
            or operation == 'suspend' and name is not None):
        deny()

    def change(tx, current):
        operator = store_current_operator_grant(tx, current)
        row = tx.get('tenants', (tenant_id,))
        if operator is None or operator['revoked_at'] is not None:
            deny()
        if operation == 'create':
            if row is not None:
                deny()
            tx.put('tenants', dict(tenant_id=tenant_id, name=name, status='active'))
            tx.scoped(tenant_id).put('tenant_members', dict(tenant_id=tenant_id, user_id=current['user_id'], role='manager'))
        elif row is None or row['status'] != 'active':
            deny()
        elif operation == 'rename':
            tx.put('tenants', dict(row) | {'name': name})
        else:
            if tx.default_tenant_id == tenant_id:
                deny()
            tx.put('tenants', dict(row) | {'status': 'suspended'})

    return _store_human_transaction(store, cookie, csrf, now, event_id,
                                    'tenant_' + operation, 'tenant', tenant_id, change)


def store_create_resource(store, cookie, csrf, now, event_id, kind, identifier, name, *, retry=None):
    """Create a tenant group or project as a deployment operator."""
    from .auth_policy import deny
    name = normalize_display_name(name, 256)
    if kind not in ('group', 'project') or name is None:
        deny()

    def create(tx, current):
        operator = store_current_operator_grant(tx, current)
        q = tx.scoped(current['tenant_id'])
        table, key = ('groups', 'group_id') if kind == 'group' else ('projects', 'project_id')
        if operator is None or operator['revoked_at'] is not None or q.get(table, (identifier,)) is not None:
            deny()
        q.put(table, {key: identifier, 'tenant_id': current['tenant_id'], 'name': name} | ({'status': 'active'} if kind == 'group' else {}))

    return _store_human_transaction(store, cookie, csrf, now, event_id, kind + '_create', kind, identifier, create, retry=retry)


def _store_system_transaction(store, bearer, now, event_id, action, target_kind, target_id, command, *, resolve_target=None,
                              self_credential=None, instance_command=False, retry=None, admission_check=None, detail='{}'):
    """Revalidate an imported operator inside a version-checked transaction."""
    from hivemind_authority.protocol import Audit, StoreError
    from .auth_browser import hashed
    from .auth_policy import deny, store_admit, store_system_operator
    if type(bearer) is not str:
        raise ControlError('control_input')
    admitted = None
    def authenticate(q):
        nonlocal admitted
        identity = store_admit(q, 'credential', hashed(bearer), now)
        credential = q.scoped(identity.tenant_id).get('credentials', (identity.credential_id,))
        admitted = identity
        if (credential['kind'] != 'agent' or not (identity.credential_id == self_credential
                or store_system_operator(q, identity.tenant_id, identity.principal_id))):
            deny()
        if admission_check is not None and not admission_check():
            deny()
        return identity
    def prepare(q):
        identity = authenticate(q)
        if retry is not None:
            scoped = q.scoped(identity.tenant_id)
            receipt = scoped.get('command_receipts', (event_id,))
            if receipt is not None:
                if (receipt['request_digest'], receipt['actor_kind'], receipt['actor_id'], receipt['credential_id']) != (
                        retry[0], 'agent', identity.principal_id, identity.credential_id):
                    raise ControlError('control_conflict')
                return identity, q.store_version, receipt['target_id'], receipt['public_result']
            if scoped.receipt_in_use(event_id):
                raise ControlError('control_conflict')
        target = target_id if resolve_target is None else resolve_target(q.scoped(identity.tenant_id))
        return identity, q.store_version, target, None
    try:
        for _ in range(3):
            admitted = None
            identity, version, target, replayed = store.read(None, prepare)
            if replayed is not None:
                import json
                return json.loads(replayed)
            audit = Audit(event_id, now, 'agent', identity.principal_id, 'credential', identity.credential_id,
                          action, target_kind, target, 'success', detail)
            def apply(tx):
                if authenticate(tx) != identity:
                    deny()
                result = command(tx if instance_command else tx.scoped(identity.tenant_id), identity, target)
                if retry is not None:
                    public = retry[1](result) if callable(retry[1]) else retry[1]
                    tx.scoped(identity.tenant_id).put('command_receipts', dict(parent_request_id=event_id,
                        tenant_id=identity.tenant_id, request_digest=retry[0], actor_kind='agent', actor_id=identity.principal_id,
                        credential_id=identity.credential_id, action=action, target_kind=target_kind, target_id=target,
                        outcome='success', public_result=public, event_id=event_id, created_at=now))
                return result
            try:
                return store.transact(None, version, audit, apply)
            except StoreError as error:
                if str(error) != 'conflict':
                    raise
        raise StoreError('conflict')
    except (RuntimeRefusal, ControlError) as error:
        if admitted is not None:
            _store_audit_refusal(store, now, 'agent', admitted.principal_id, 'credential', admitted.credential_id,
                                 action, target_kind, target_id, error)
        raise
    except StoreError as error:
        if admitted is not None and str(error) == 'constraint':
            _store_audit_refusal(store, now, 'agent', admitted.principal_id, 'credential', admitted.credential_id,
                                 action, target_kind, target_id, ControlError('control_conflict'))
        raise


def store_system_create_resource(store, bearer, now, event_id, kind, identifier, name, request_digest):
    """Create a tenant resource using the current imported system operator."""
    from .auth_policy import deny
    name = normalize_display_name(name, 256)
    if kind not in ('group', 'project') or name is None:
        raise ControlError('control_input')
    def create(q, identity, target):
        table, key = ('groups', 'group_id') if kind == 'group' else ('projects', 'project_id')
        if q.get(table, (identifier,)) is not None:
            deny()
        q.put(table, {key: identifier, 'tenant_id': identity.tenant_id, 'name': name} | ({'status': 'active'} if kind == 'group' else {}))
        return {kind + '_id': identifier, 'status': 'active'}
    import json
    public = json.dumps({kind + '_id': identifier, 'status': 'active'}, sort_keys=True, separators=(',', ':'))
    result = _store_system_transaction(store, bearer, now, event_id, kind + '_create', kind, identifier, create,
                                       retry=(request_digest, public))
    return result | {'display_name': name}


def store_system_member(store, bearer, now, event_id, group_id, user_id, request_digest):
    from uuid import UUID, uuid5
    from .auth_policy import deny
    membership_id = str(uuid5(UUID(group_id), 'user:' + user_id))
    def add(q, identity, target):
        group = q.get('groups', (group_id,))
        if (group is None or group['status'] != 'active' or q.get('users', (user_id,)) is None
                or q.get('group_members', (group_id, 'user', user_id)) is not None):
            deny()
        q.put('group_members', dict(tenant_id=identity.tenant_id, group_id=group_id, member_kind='user', member_id=user_id))
        return dict(membership_id=membership_id, status='active')
    import json
    public = json.dumps(dict(membership_id=membership_id, status='active'), sort_keys=True, separators=(',', ':'))
    result = _store_system_transaction(store, bearer, now, event_id, 'membership_add', 'membership', membership_id, add,
                                       retry=(request_digest, public))
    return result | dict(group_id=group_id, member_kind='user', member_id=user_id)


def store_system_rebind(store, bearer, now, event_id, space_id, expected_binding_id, project_id, binding_id, *, retry=None):
    return _store_system_transaction(store, bearer, now, event_id, 'space_project_rebind', 'space', space_id,
        lambda q, identity, target: _store_rebind(q, identity.tenant_id, target, expected_binding_id, project_id, binding_id), retry=retry)


def _store_association_change(tx, tenant_id, now, agent_id, expected_revision, owner_id):
    from hivemind_authority.claude import is_claude_agent
    from .auth_policy import deny
    q = tx.scoped(tenant_id)
    agent, owner = q.get('agents', (agent_id,)), q.get('users', (owner_id,))
    if (agent is None or agent['status'] != 'active' or is_claude_agent(agent)
            or owner is None or owner['status'] != 'active'):
        deny()
    if agent['revision'] != expected_revision:
        raise ControlError('control_conflict')
    operator = tx.get('agent_operator_grants', (agent_id,))
    if operator is not None and operator['revoked_at'] is None:
        from .auth_policy import protect_last_operator
        protect_last_operator(tx, 'agent', agent_id, tenant_id)
        tx.put('agent_operator_grants', dict(operator) | {'revoked_at': now})
    for table, field in (('credentials', 'principal_id'), ('oauth_grants', 'agent_id'), ('grants', 'subject_id')):
        for row in q.scan(table):
            if row[field] == agent_id and row['revoked_at'] is None and (table != 'grants' or row['subject_kind'] == 'agent'):
                q.put(table, dict(row) | {'revoked_at': now})
    q.put('agents', dict(agent) | {'kind': 'owned', 'owner_user_id': owner_id, 'revision': agent['revision'] + 1})


def store_association_change(store, cookie, csrf, now, event_id, agent_id, expected_revision, owner_id, *, retry):
    from .auth_policy import deny
    if type(agent_id) is not str or type(owner_id) is not str or type(expected_revision) is not int or expected_revision < 1:
        raise ControlError('control_input')
    def change(tx, session):
        operator = store_current_operator_grant(tx, session)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        _store_association_change(tx, session['tenant_id'], now, agent_id, expected_revision, owner_id)
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'association_change', 'agent', agent_id, change, retry=retry)


def store_system_association_change(store, bearer, now, event_id, agent_id, expected_revision, owner_id, *, retry):
    if type(agent_id) is not str or type(owner_id) is not str or type(expected_revision) is not int or expected_revision < 1:
        raise ControlError('control_input')
    return _store_system_transaction(store, bearer, now, event_id, 'association_change', 'agent', agent_id,
        lambda tx, identity, target: _store_association_change(tx, identity.tenant_id, now, target, expected_revision, owner_id),
        instance_command=True, retry=retry)


def _store_reassign_input(resource_kind, resource_id, successors):
    if (resource_kind not in ('space', 'project') or type(resource_id) is not str or not resource_id
            or type(successors) is not list or len(successors) > 128):
        raise ControlError('control_input')
    levels = {('read',): 'read', ('read', 'write'): 'write', ('manage', 'read', 'write'): 'manage'}
    result = []
    for row in successors:
        if (type(row) is not dict or set(row) != {'recipient_kind', 'recipient_id', 'actions'}
                or row['recipient_kind'] not in ('user', 'agent', 'group') or type(row['recipient_id']) is not str
                or type(row['actions']) is not list or any(type(a) is not str for a in row['actions'])):
            raise ControlError('control_input')
        level = levels.get(tuple(sorted(row['actions'])))
        if level is None:
            raise ControlError('control_input')
        result.append((row['recipient_kind'], row['recipient_id'], level))
    if len({(kind, identifier) for kind, identifier, _ in result}) != len(result):
        raise ControlError('control_input')
    return result


def _store_resource_reassign(q, now, event_id, resource_kind, resource_id, successors, actor_id):
    from uuid import UUID, uuid5
    from .auth_policy import deny
    resource = q.get('spaces' if resource_kind == 'space' else 'projects', (resource_id,))
    if (resource is None or resource_kind == 'space' and
            (resource['kind'] == 'personal' or resource['status'] != 'active' or resource['retired_at'] is not None)):
        deny()
    for kind, identifier, _ in successors:
        subject = q.get({'user': 'users', 'agent': 'agents', 'group': 'groups'}[kind], (identifier,))
        if subject is None or subject['status'] != 'active':
            deny()
    old = [g for g in q.scan('grants') if (g['scope_kind'], g['scope_id']) == (resource_kind, resource_id)]
    selected = {(kind, identifier): level for kind, identifier, level in successors}
    for row in old:
        key = row['subject_kind'], row['subject_id']
        if key in selected:
            q.put('grants', dict(row) | {'level': selected.pop(key), 'revoked_at': None})
        elif row['revoked_at'] is None:
            q.put('grants', dict(row) | {'revoked_at': now})
    for (kind, identifier), level in selected.items():
        q.put('grants', dict(grant_id=str(uuid5(UUID(event_id), f'reassign:{kind}:{identifier}')),
            tenant_id=resource['tenant_id'], subject_kind=kind, subject_id=identifier,
            scope_kind=resource_kind, scope_id=resource_id, level=level, created_by=actor_id, revoked_at=None))


def store_resource_reassign(store, cookie, csrf, now, event_id, resource_kind, resource_id, successors, *, retry):
    from .auth_policy import deny
    parsed = _store_reassign_input(resource_kind, resource_id, successors)
    def reassign(tx, session):
        operator = store_current_operator_grant(tx, session)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        _store_resource_reassign(tx.scoped(session['tenant_id']), now, event_id, resource_kind, resource_id,
                                 parsed, session['user_id'])
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'resource_reassign', resource_kind,
                                    resource_id, reassign, retry=retry)


def store_system_resource_reassign(store, bearer, now, event_id, resource_kind, resource_id, successors, *, retry):
    parsed = _store_reassign_input(resource_kind, resource_id, successors)
    return _store_system_transaction(store, bearer, now, event_id, 'resource_reassign', resource_kind, resource_id,
        lambda q, identity, target: _store_resource_reassign(q, now, event_id, resource_kind, target, parsed, None), retry=retry)


def store_system_grant(store, bearer, now, event_id, grant_id, subject_kind, subject_id, resource_kind, resource_id, level, request_digest):
    from .auth_policy import deny
    if subject_kind not in ('user', 'agent', 'group') or resource_kind not in ('space', 'project') or level not in ('read', 'write', 'manage'):
        raise ControlError('control_input')
    def existing(q):
        return next((r['grant_id'] for r in q.scan('grants') if
                     (r['subject_kind'], r['subject_id'], r['scope_kind'], r['scope_id']) ==
                     (subject_kind, subject_id, resource_kind, resource_id)), grant_id)
    def create(q, identity, target):
        resource = q.get('spaces' if resource_kind == 'space' else 'projects', (resource_id,))
        subject = q.get({'user': 'users', 'agent': 'agents', 'group': 'groups'}[subject_kind], (subject_id,))
        row = q.get('grants', (target,))
        # Every recipient kind must be active, as on the Portal route (#2779).
        if (resource is None or subject is None or subject['status'] != 'active'
                or resource_kind == 'space' and (resource['status'] != 'active' or resource['kind'] == 'personal' or resource['retired_at'] is not None)
                or row is not None and row['revoked_at'] is None):
            deny()
        q.put('grants', dict(grant_id=target, tenant_id=identity.tenant_id, subject_kind=subject_kind,
            subject_id=subject_id, scope_kind=resource_kind, scope_id=resource_id, level=level,
            created_by=None, revoked_at=None))
        return {'grant_id': target}
    def public(result):
        import json
        return json.dumps(result, sort_keys=True, separators=(',', ':'))
    result = _store_system_transaction(store, bearer, now, event_id, 'grant_create', 'grant', grant_id,
                                       create, resolve_target=existing, retry=(request_digest, public))
    return result['grant_id']


def store_system_remove(store, bearer, now, event_id, kind, identifier, *, retry=None):
    from uuid import UUID, uuid5
    from .auth_policy import deny
    if kind not in ('grant', 'membership', 'credential', 'session', 'oauth_grant') or type(identifier) is not str:
        raise ControlError('control_input')
    def remove(q, identity, target):
        if kind == 'grant':
            grant = q.get('grants', (identifier,))
            if grant is None or grant['revoked_at'] is not None:
                deny()
            if grant['scope_kind'] == 'space':
                space = q.get('spaces', (grant['scope_id'],))
                if space is None or space['kind'] == 'personal':
                    deny()
            q.put('grants', dict(grant) | {'revoked_at': now})
        elif kind == 'membership':
            rows = [row for row in q.scan('group_members') if str(uuid5(UUID(row['group_id']),
                    row['member_kind'] + ':' + row['member_id'])) == identifier]
            if len(rows) != 1:
                deny()
            row = rows[0]
            q.delete('group_members', (row['group_id'], row['member_kind'], row['member_id']))
        elif kind == 'credential':
            credential = q.get('credentials', (identifier,))
            if credential is None or credential['revoked_at'] is not None:
                deny()
            if credential['kind'] == 'oauth':
                from .auth_oauth import _store_revoke_oauth
                _store_revoke_oauth(q, now, kind, identifier)
            elif credential['kind'] == 'agent':
                q.put('credentials', dict(credential) | {'revoked_at': now})
            else:
                deny()
        elif kind == 'oauth_grant':
            from .auth_oauth import _store_revoke_oauth
            _store_revoke_oauth(q, now, kind, identifier)
        else:
            session = q.get('browser_sessions', (identifier,))
            if session is None:
                deny()
            rows = q.scan('browser_sessions')
            selected = {identifier}
            while True:
                expanded = selected | {row['session_id'] for row in rows if row['parent_session_id'] in selected}
                if expanded == selected:
                    break
                selected = expanded
            targets = [row for row in rows if row['session_id'] in selected]
            if any(row['user_id'] != session['user_id'] or row['updated_at'] > now for row in targets):
                deny()
            for row in targets:
                if row['revoked_at'] is None:
                    q.put('browser_sessions', dict(row) | {'revoked_at': now, 'updated_at': now})
    action = kind + ('_remove' if kind in ('grant', 'membership') else '_revoke')
    return _store_system_transaction(store, bearer, now, event_id, action, kind, identifier, remove, retry=retry)


def _store_delete_group(q, group_id, now):
    from .auth_policy import deny
    group = q.get('groups', (group_id,))
    if group is None or group['status'] != 'active':
        deny()
    q.put('groups', dict(group) | {'status': 'deleted'})
    for member in q.scan('group_members'):
        if member['group_id'] == group_id:
            q.delete('group_members', (member['group_id'], member['member_kind'], member['member_id']))
    for grant in q.scan('grants'):
        if grant['revoked_at'] is None and ((grant['subject_kind'], grant['subject_id']) == ('group', group_id)
                                             or (grant['scope_kind'], grant['scope_id']) == ('group', group_id)):
            q.put('grants', dict(grant) | {'revoked_at': now})


def store_system_delete_group(store, bearer, now, event_id, group_id, *, retry):
    if type(group_id) is not str:
        raise ControlError('control_input')
    return _store_system_transaction(store, bearer, now, event_id, 'group_delete', 'group', group_id,
                                     lambda q, identity, target: _store_delete_group(q, target, now), retry=retry)


def store_delete_group(store, cookie, csrf, now, event_id, group_id, *, retry):
    from .auth_policy import deny
    if type(group_id) is not str:
        raise ControlError('control_input')
    def remove(tx, current):
        operator = store_current_operator_grant(tx, current)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        _store_delete_group(tx.scoped(current['tenant_id']), group_id, now)
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'group_delete', 'group', group_id, remove, retry=retry)


def store_system_create_agent(store, bearer, now, event_id, agent_id, name, association, owner_id, delegations, request_digest):
    from .auth_policy import deny
    name = normalize_display_name(name, 256)
    if (name is None or association not in ('none', 'user')
            or (association == 'none') != (owner_id is None) or delegations != []):
        raise ControlError('control_input')
    def create(q, identity, target):
        owner = None if owner_id is None else q.get('users', (owner_id,))
        if (q.get('agents', (agent_id,)) is not None or association == 'user' and
                (owner is None or owner['status'] != 'active')):
            deny()
        q.put('agents', dict(agent_id=agent_id, tenant_id=identity.tenant_id, name=name,
                             kind='owned' if association == 'user' else 'system', status='active', owner_user_id=owner_id, revision=1))
        return dict(status='committed', agent_id=agent_id, agent_status='active')
    import json
    public = json.dumps(dict(status='committed', agent_id=agent_id, agent_status='active'), sort_keys=True, separators=(',', ':'))
    result = _store_system_transaction(store, bearer, now, event_id, 'agent_create', 'agent', agent_id, create,
                                       retry=(request_digest, public))
    return result | dict(display_name=name, association_kind=association, associated_principal_id=owner_id)


def _credential_description(value):
    if value is None:
        return None
    if type(value) is not str or len(value) > 256 or re.search(r'[\x00-\x1f\x7f-\x9f\u2028\u2029]', value):
        raise ControlError('control_input')
    return value.strip() or None


def store_system_credential(store, bearer, now, event_id, credential_id, target_id, *, rotate=False, expires=None,
                            description=None, request_digest):
    from hivemind_authority.protocol import canonical_utc
    from .auth_browser import hashed
    from .auth_policy import deny
    if not canonical_utc(expires):
        raise ControlError('control_input')
    description = _credential_description(description)
    secret = 'hm_' + secrets.token_urlsafe(32)
    def issue(q, identity, target):
        if expires is not None and (expires <= now or not rotate and utc(expires) > utc(now) + timedelta(days=7)):
            raise ControlError('control_input')
        old = q.get('credentials', (target_id,)) if rotate else None
        if rotate and (old is None or old['kind'] != 'agent' or old['revoked_at'] is not None
                       or old['not_after'] is not None and now >= old['not_after']):
            deny()
        agent_id = old['principal_id'] if rotate else target_id
        agent = q.get('agents', (agent_id,))
        if agent is None or agent['status'] != 'active' or q.get('credentials', (credential_id,)) is not None:
            deny()
        if agent['kind'] == 'owned' and not (rotate and identity.principal_id == agent_id and identity.credential_id == target_id):
            deny()
        deadline = old['not_after'] if rotate and expires is None else expires
        if rotate and old['not_after'] is not None and (deadline is None or deadline > old['not_after']):
            deny()
        if not rotate and deadline is None:
            deadline = (utc(now) + timedelta(days=1)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
        if rotate:
            q.put('credentials', dict(old) | {'revoked_at': now})
        q.put('credentials', dict(credential_id=credential_id, tenant_id=identity.tenant_id, kind='agent',
            principal_kind='agent', principal_id=agent_id, secret_hash=hashed(secret), not_after=deadline, revoked_at=None,
            description=old['description'] if rotate else description))
        return dict(status='committed', agent_id=agent_id, credential_id=credential_id, secret=secret, expires_at_utc=deadline)
    def public(result):
        import json
        return json.dumps({key: result[key] for key in ('status', 'agent_id', 'credential_id', 'expires_at_utc')},
                          sort_keys=True, separators=(',', ':'))
    result = _store_system_transaction(store, bearer, now, event_id, 'credential_rotate' if rotate else 'credential_issue',
                                       'credential', target_id if rotate else credential_id, issue,
                                       self_credential=target_id if rotate else None, retry=(request_digest, public))
    return result if 'secret' in result else result | {'secret': None}


def operator_grant_id(user_id):
    from uuid import NAMESPACE_URL, uuid5
    return str(uuid5(NAMESPACE_URL, 'hivemind:operator-grant:' + user_id))


def _store_operator_grant_change(tx, tenant_id, grant_id, identifier, operation, now, created_by):
    from .auth_policy import deny
    q = tx.scoped(tenant_id)
    users = [row for row in q.scan('users') if operator_grant_id(row['user_id']) == grant_id]
    agents = ([row for row in q.scan('agents') if row['kind'] == 'system'
               and operator_grant_id('agent:' + row['agent_id']) == grant_id] if operation == 'remove' else [])
    if len(users) + len(agents) != 1:
        deny()
    if agents:
        existing = tx.get('agent_operator_grants', (agents[0]['agent_id'],))
        if existing is None or existing['revoked_at'] is not None:
            deny()
        from .auth_policy import protect_last_operator
        protect_last_operator(tx, 'agent', agents[0]['agent_id'], tenant_id)
        tx.put('agent_operator_grants', dict(existing) | {'revoked_at': now})
        return
    user = users[0]
    if operation == 'create' and (user['user_id'] != identifier or user['status'] != 'active'):
        deny()
    existing = tx.get('operator_grants', (user['user_id'],))
    if operation == 'create':
        if existing is not None and existing['revoked_at'] is None:
            deny()
        from .auth_browser import store_unrevoked_user_sessions
        # Publish the grant and fence old sessions in the same audited transaction.
        for handle, session in store_unrevoked_user_sessions(tx, user['user_id']):
            if not session['operator_sign_in_required']:
                handle.put('browser_sessions', dict(session) | {'operator_sign_in_required': 1})
        tx.put('operator_grants', dict(user_id=user['user_id'], created_by=created_by, revoked_at=None))
    else:
        if existing is None or existing['revoked_at'] is not None:
            deny()
        from .auth_policy import protect_last_operator
        protect_last_operator(tx, 'user', user['user_id'], tenant_id)
        tx.put('operator_grants', dict(existing) | {'revoked_at': now})


def store_operator_grant(store, cookie, csrf, now, event_id, identifier, *, operation, retry=None):
    """Create or remove a user's instance operator grant from the selected tenant."""
    from .auth_policy import deny
    if type(identifier) is not str or operation not in ('create', 'remove'):
        raise ControlError('control_input')
    grant_id = operator_grant_id(identifier) if operation == 'create' else identifier
    def change(tx, current):
        operator = store_current_operator_grant(tx, current)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        _store_operator_grant_change(tx, current['tenant_id'], grant_id, identifier, operation, now, current['user_id'])
    _store_human_transaction(store, cookie, csrf, now, event_id, 'operator_grant_' + operation,
                             'operator_grant', grant_id, change, retry=retry)
    return grant_id


def store_system_operator_grant(store, bearer, now, event_id, identifier, *, operation, retry=None):
    if type(identifier) is not str or operation not in ('create', 'remove'):
        raise ControlError('control_input')
    grant_id = operator_grant_id(identifier) if operation == 'create' else identifier
    _store_system_transaction(store, bearer, now, event_id, 'operator_grant_' + operation,
        'operator_grant', grant_id, lambda tx, identity, target: _store_operator_grant_change(
            tx, identity.tenant_id, target, identifier, operation, now, None), instance_command=True, retry=retry)
    return grant_id


def _store_group_member_change(tx, current, group_id, member_id, operation):
    from .auth_policy import deny, store_group_manageable
    q = tx.scoped(current['tenant_id'])
    operator = store_current_operator_grant(tx, current)
    is_operator = operator is not None and operator['revoked_at'] is None
    target_operator = tx.get('operator_grants', (member_id,))
    key = (group_id, 'user', member_id)
    existing = q.get('group_members', key)
    group = q.get('groups', (group_id,))
    if (group is None or group['status'] != 'active' or q.get('users', (member_id,)) is None
            or not (is_operator or store_group_manageable(q, current['user_id'], group_id))
            or not is_operator and target_operator is not None and target_operator['revoked_at'] is None
            or (operation == 'add') == (existing is not None)):
        deny()
    if operation == 'add':
        q.put('group_members', dict(tenant_id=current['tenant_id'], group_id=group_id,
                                    member_kind='user', member_id=member_id))
    else:
        q.delete('group_members', key)


def store_group_member(store, cookie, csrf, now, event_id, group_id, member_id, *, operation='add', retry=None):
    """Add or remove a user group membership under current tenant authority."""
    from uuid import UUID, uuid5
    from .auth_policy import deny
    if operation not in ('add', 'remove'):
        deny()
    membership_id = str(uuid5(UUID(group_id), 'user:' + member_id))

    def change(tx, current):
        _store_group_member_change(tx, current, group_id, member_id, operation)

    _store_human_transaction(store, cookie, csrf, now, event_id, 'membership_' + operation,
                             'membership', membership_id, change, retry=retry)
    return membership_id


def store_remove_group_member(store, cookie, csrf, now, event_id, membership_id, *, retry):
    from uuid import UUID, uuid5
    from .auth_policy import deny
    def remove(tx, current):
        q = tx.scoped(current['tenant_id'])
        rows = [r for r in q.scan('group_members') if str(uuid5(UUID(r['group_id']),
                r['member_kind'] + ':' + r['member_id'])) == membership_id]
        if len(rows) != 1:
            deny()
        _store_group_member_change(tx, current, rows[0]['group_id'], rows[0]['member_id'], 'remove')
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'membership_remove',
                                    'membership', membership_id, remove, retry=retry)


def store_owned_agent(store, cookie, csrf, now, event_id, agent_id, name, resources, *, retry=None):
    """Create an owned agent and its bounded grants in one transaction."""
    from uuid import UUID, uuid5
    from .auth_policy import deny, store_user_actions, store_project_actions
    name = normalize_display_name(name, 256)
    if name is None or type(resources) not in (tuple, list):
        deny()

    def create(tx, current):
        q = tx.scoped(current['tenant_id'])
        if q.get('agents', (agent_id,)) is not None:
            deny()
        q.put('agents', dict(agent_id=agent_id, tenant_id=current['tenant_id'], name=name,
                             kind='owned', status='active', owner_user_id=current['user_id'], revision=1))
        seen = set()
        for resource in resources:
            if type(resource) is not dict or set(resource) != {'resource_kind', 'resource_id', 'actions'}:
                deny()
            kind, identifier, actions = resource['resource_kind'], resource['resource_id'], resource['actions']
            if kind not in ('space', 'project') or type(identifier) is not str or type(actions) not in (list, tuple):
                deny()
            key = (kind, identifier)
            level = {('read',): 'read', ('read', 'write'): 'write', ('manage', 'read', 'write'): 'manage'}.get(tuple(sorted(actions)))
            allowed = (store_user_actions(q, current['user_id'], identifier) if kind == 'space' else
                       store_project_actions(q, 'user', current['user_id'], identifier))
            if key in seen or level is None or not set(actions) <= allowed:
                deny()
            seen.add(key)
            grant_id = str(uuid5(UUID(agent_id), kind + ':' + identifier))
            q.put('grants', dict(grant_id=grant_id, tenant_id=current['tenant_id'], subject_kind='agent',
                subject_id=agent_id, scope_kind=kind, scope_id=identifier, level=level,
                created_by=current['user_id'], revoked_at=None))
        return dict(agent_id=agent_id, display_name=name, association_kind='user',
                    associated_principal_id=current['user_id'], status='active')

    if retry is not None:
        import json
        retry = (retry, lambda result: json.dumps({'agent_id': result['agent_id'], 'status': result['status']},
                                                  sort_keys=True, separators=(',', ':')))
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'agent_create', 'agent', agent_id, create, retry=retry)


def _direct_space_grant_id(q, kind, identifier, space_id, proposed_id):
    return next((g['grant_id'] for g in q.scan('grants') if
                 (g['subject_kind'], g['subject_id'], g['scope_kind'], g['scope_id']) ==
                 (kind, identifier, 'space', space_id)), proposed_id)


def _change_direct_space_grant(q, session, now, grant_id, kind, identifier, space_id, previous_level, level):
    from .auth_policy import deny

    existing = q.get('grants', (grant_id,))
    if existing is not None and (existing['subject_kind'], existing['subject_id'],
                                 existing['scope_kind'], existing['scope_id']) != (kind, identifier, 'space', space_id):
        deny()
    current_level = existing['level'] if existing is not None and existing['revoked_at'] is None else None
    if current_level != previous_level:
        raise ControlError('control_conflict')
    if level is None:
        q.put('grants', dict(existing) | {'revoked_at': now})
    elif current_level is not None:
        q.put('grants', dict(existing) | {'level': level})
    else:
        q.put('grants', dict(grant_id=grant_id, tenant_id=session['tenant_id'], subject_kind=kind,
                             subject_id=identifier, scope_kind='space', scope_id=space_id,
                             level=level, created_by=session['user_id'], revoked_at=None))


def store_owned_agent_space_grant(store, cookie, csrf, now, event_id, agent_id, expected_revision,
                                  space_id, space_incarnation, previous_level, level, *, retry):
    """Change one direct grant within the same owner boundary as agent creation."""
    from uuid import UUID, uuid5
    from .auth_policy import deny, store_user_actions

    levels = {'read': {'read'}, 'write': {'read', 'write'}, 'manage': {'read', 'write', 'manage'}}
    proposed_id = str(uuid5(UUID(agent_id), 'space:' + space_id))

    def target(instance, session):
        q = instance.scoped(session['tenant_id'])
        return _direct_space_grant_id(q, 'agent', agent_id, space_id, proposed_id)

    def change(tx, session, grant_id):
        tenant, owner = session['tenant_id'], session['user_id']
        q = tx.scoped(tenant)
        agent, space = q.get('agents', (agent_id,)), q.get('spaces', (space_id,))
        if (agent is None or agent['kind'] != 'owned' or agent['owner_user_id'] != owner
                or agent['status'] != 'active' or space is None or space['created_at'] != space_incarnation):
            deny()
        allowed = store_user_actions(q, owner, space_id)
        if 'read' not in allowed or (level is not None and not levels[level] <= allowed):
            deny()
        if agent['revision'] != expected_revision:
            raise ControlError('control_conflict')
        _change_direct_space_grant(q, session, now, grant_id, 'agent', agent_id, space_id, previous_level, level)

    operation = 'remove' if level is None else 'create' if previous_level is None else 'update'
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'grant_' + operation, 'grant', proposed_id,
        change, resolve_target=target, retry=retry, detail=encode({'space_id': space_id}).decode())


def _current_operator(q, session):
    grant = store_current_operator_grant(q, session)
    return grant is not None and grant['revoked_at'] is None


def store_operator_create_agent(store, cookie, csrf, now, event_id, agent_id, name, association, owner_id,
                                delegations, *, retry):
    """Create an agent, its optional initial grant and its audit receipt atomically."""
    from uuid import UUID, uuid5
    from .auth_policy import deny
    name = normalize_display_name(name, 128)
    if (name is None or association not in ('none', 'user')
            or (association == 'none' and owner_id is not None)
            or (association == 'user' and (type(owner_id) is not str or not owner_id))
            or type(delegations) is not list or len(delegations) > 1):
        raise ControlError('control_input')
    grant = None
    if delegations:
        resource = delegations[0]
        if type(resource) is not dict or set(resource) != {'resource_kind', 'resource_id', 'actions'}:
            raise ControlError('control_input')
        kind, identifier, actions = resource['resource_kind'], resource['resource_id'], resource['actions']
        if (kind not in ('space', 'project') or type(identifier) is not str or not identifier
                or type(actions) is not list or any(type(action) is not str for action in actions)):
            raise ControlError('control_input')
        level = {('read',): 'read', ('read', 'write'): 'write', ('manage', 'read', 'write'): 'manage'}.get(tuple(sorted(actions)))
        if level is None:
            raise ControlError('control_input')
        grant = kind, identifier, level

    def create(tx, current):
        tenant = current['tenant_id']
        q = tx.scoped(tenant)
        if q.get('agents', (agent_id,)) is not None:
            deny()
        if owner_id is not None:
            # A tenant-scoped user read only exposes current, unrevoked members.
            owner = q.get('users', (owner_id,))
            if owner is None or owner['status'] != 'active':
                deny()
        if grant is not None:
            kind, identifier, level = grant
            target = q.get('spaces' if kind == 'space' else 'projects', (identifier,))
            if target is None or kind == 'space' and (target['kind'] != 'common' or target['status'] != 'active'
                                                     or target['retired_at'] is not None):
                deny()
        # The audit actor is the administrative creator; the association is independently stored.
        q.put('agents', dict(agent_id=agent_id, tenant_id=tenant, name=name, kind='owned' if owner_id else 'system',
                             status='active', owner_user_id=owner_id, revision=1))
        if grant is not None:
            q.put('grants', dict(grant_id=str(uuid5(UUID(agent_id), kind + ':' + identifier)), tenant_id=tenant,
                subject_kind='agent', subject_id=agent_id, scope_kind=kind, scope_id=identifier, level=level,
                created_by=current['user_id'], revoked_at=None))
        return dict(status='committed', agent_id=agent_id, agent_status='active')

    def public(result):
        return encode(result).decode()

    result = _store_human_transaction(store, cookie, csrf, now, event_id, 'agent_create', 'agent', agent_id,
                                      create, retry=(retry, public), session_check=_current_operator)
    return result | dict(display_name=name, association_kind=association, associated_principal_id=owner_id)


def store_issue_credential(store, cookie, csrf, now, event_id, agent_id, credential_id, not_after, *,
                           retry=None, operator_only=False, expires_in_days=None, description=None):
    """Issue a secret once to an agent's owner or a deployment operator."""
    from hivemind_authority.protocol import canonical_utc
    from .auth_browser import hashed
    from .auth_policy import deny
    description = _credential_description(description)
    if expires_in_days is not None:
        if (operator_only or not_after is not None or type(expires_in_days) is not int
                or not 1 <= expires_in_days <= 365):
            raise ControlError('control_input')
        not_after = (utc(now) + timedelta(days=expires_in_days)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
    elif (not canonical_utc(not_after) or not_after is None or not_after <= now
            or utc(not_after) > utc(now) + timedelta(days=7)):
        deny()
    secret = 'hm_' + secrets.token_urlsafe(32)

    def issue(tx, current):
        q = tx.scoped(current['tenant_id'])
        agent = q.get('agents', (agent_id,))
        if (agent is None or agent['status'] != 'active' or q.get('credentials', (credential_id,)) is not None
                or not (agent['kind'] == 'owned' and agent['owner_user_id'] == current['user_id']
                        or agent['kind'] == 'system' and expires_in_days is None and _current_operator(tx, current))):
            deny()
        q.put('credentials', dict(credential_id=credential_id, tenant_id=current['tenant_id'], kind='agent',
            principal_kind='agent', principal_id=agent_id, secret_hash=hashed(secret), not_after=not_after, revoked_at=None,
            description=description))
        return dict(agent_id=agent_id, credential_id=credential_id, secret=secret, expires_at_utc=not_after)

    result = _store_human_transaction(store, cookie, csrf, now, event_id, 'credential_issue', 'credential', credential_id, issue,
                                      retry=_credential_receipt(retry), session_check=_current_operator if operator_only else None)
    return result if 'secret' in result else result | {'secret': None}


def store_revoke_credential(store, cookie, csrf, now, event_id, credential_id, *, retry=None):
    """Revoke a non-OAuth agent credential under its owner's current authority."""
    from .auth_policy import deny
    def revoke(tx, current):
        q = tx.scoped(current['tenant_id'])
        credential = q.get('credentials', (credential_id,))
        if credential is None or credential['kind'] != 'agent' or credential['revoked_at'] is not None:
            deny()
        agent = q.get('agents', (credential['principal_id'],))
        operator = store_current_operator_grant(tx, current)
        if (agent is None or not (agent['kind'] == 'owned' and agent['owner_user_id'] == current['user_id']
                                 or operator is not None and operator['revoked_at'] is None)):
            deny()
        q.put('credentials', dict(credential) | {'revoked_at': now})
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'credential_revoke', 'credential', credential_id, revoke, retry=retry)


class NativeIssuer:
    """Store runtime components: human admission, OAuth and common spaces.

    ``tasks`` holds the owned native work drained at shutdown; ``human`` and
    ``oauth`` are installed by their components when configured.
    """

    def __init__(self, runtime):
        self.runtime, self.tasks = runtime, {}
        self.human = None
        self.oauth = None
        from .auth_spaces import CommonSpaces
        self.spaces = CommonSpaces(self)
