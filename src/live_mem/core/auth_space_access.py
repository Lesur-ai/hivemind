"""Selected-tenant browser management of ordinary-space grants."""

from hmac import compare_digest
from types import SimpleNamespace
from uuid import UUID, uuid5

from .auth_browser import hashed
from .auth_native import _change_direct_space_grant, _direct_space_grant_id, _store_human_transaction
from .auth_policy import (
    deny, store_admit, store_agent_actions, store_current_operator_grant,
    store_group_manageable, store_user_actions,
)
from .auth_portal import _InventoryQueries
from .auth_stepup import require
from .canonical_json import encode
from .control_errors import ControlError

LEVELS = {'read': {'read'}, 'write': {'read', 'write'}, 'manage': {'read', 'write', 'manage'}}
TABLES = {'agent': 'agents', 'user': 'users', 'group': 'groups'}


def _space_access(q, actor, space_id):
    space = q.get('spaces', (space_id,))
    if (space is None or space['kind'] != 'common' or space['status'] != 'active'
            or space['retired_at'] is not None):
        deny()
    actions = store_user_actions(q, actor, space_id)
    if 'read' not in actions:
        deny()
    return space, actions


def _recipient(q, actor, kind, identifier, *, allow_pending=False):
    # #3140: a pending user (provisioned, never signed in) may already hold grants and act through its agents
    # (store_agent_actions admits a pending owner). `allow_pending` admits such a user only; agents and groups stay active-only.
    row = q.get(TABLES[kind], (identifier,))
    if row is None or row['status'] not in (('active', 'pending') if allow_pending and kind == 'user' else ('active',)):
        return None
    if kind == 'agent' and (row['kind'] != 'owned' or row['owner_user_id'] != actor):
        return None
    if kind == 'user' and identifier == actor:
        return None
    return row


def _may_delegate(instance, q, session, kind, identifier, actions, *, reducing=False):
    if kind == 'agent':
        return True  # The caller owns this active agent, as checked by _recipient.
    if 'manage' not in actions:
        return False
    operator = store_current_operator_grant(instance, session)
    if operator is not None and operator['revoked_at'] is None:
        return True
    if kind == 'group':
        if reducing and not store_group_manageable(q, session['user_id'], identifier):
            return False
        users = (row['member_id'] for row in q.scan('group_members') if row['group_id'] == identifier)
    else:
        users = (identifier,)
    return all((grant := instance.get('operator_grants', (user,))) is None or grant['revoked_at'] is not None
               for user in users)


def change_space_access(runtime, secret, csrf, event_id, space_id, space_incarnation, session_id, recipient_kind,
                        recipient_id, expected_revision, previous_level, level, *, retry):
    """Recheck browser, recipient and current effective ceiling in the grant transaction."""
    proposed = str(uuid5(UUID(event_id), 'grant'))
    now = runtime.clock()

    def target(instance, session):
        return _direct_space_grant_id(instance.scoped(session['tenant_id']), recipient_kind, recipient_id,
                                      space_id, proposed)

    def change(tx, session, grant_id):
        q = tx.scoped(session['tenant_id'])
        space, actions = _space_access(q, session['user_id'], space_id)
        reducing = previous_level is not None and (level is None or LEVELS[level] < LEVELS[previous_level])
        # #3140: a pending user's direct grant may be reduced or removed, never created or raised. `previous_level`
        # must equal the stored grant (_change_direct_space_grant raises control_conflict otherwise), so a claimed
        # reduction is a real one.
        recipient = _recipient(q, session['user_id'], recipient_kind, recipient_id, allow_pending=reducing)
        if (space['created_at'] != space_incarnation or recipient is None
                or level is not None and not LEVELS[level] <= actions
                or not _may_delegate(tx, q, session, recipient_kind, recipient_id, actions, reducing=reducing)):
            deny()
        if recipient_kind == 'agent' and recipient['revision'] != expected_revision:
            raise ControlError('control_conflict')
        _change_direct_space_grant(q, session, now, grant_id, recipient_kind, recipient_id,
                                   space_id, previous_level, level)

    def confirmed(_instance, session):
        if session['session_id'] != session_id:
            deny()
        fields = dict(session_id=session['session_id'], user_id=session['user_id'], expires_at_utc=session['expires_at'])
        if session['connection_id'] is None:
            fields['local_credential_id'] = session['user_id']
        require(runtime, SimpleNamespace(**fields))
        return True

    operation = 'remove' if level is None else 'create' if previous_level is None else 'update'
    return _store_human_transaction(runtime.authority, secret, csrf, now, event_id, 'grant_' + operation,
        'grant', proposed, change, resolve_target=target, retry=retry, session_check=confirmed,
        detail=encode({'space_id': space_id}).decode())


def _level(actions):
    return next((level for level in reversed(LEVELS) if level in actions), None)


def space_access_view(runtime, secret, csrf, space_id, session_id, query):
    """Project access to a single ordinary space, with bounded tenant recipient search."""
    def read(instance):
        instance = _InventoryQueries(instance)
        identity = store_admit(instance, 'session', hashed(secret), runtime.clock())
        actor, tenant = identity.principal_id, identity.tenant_id
        if tenant is None or identity.credential_id != session_id:
            deny()
        q = instance.scoped(tenant)
        session = q.get('browser_sessions', (identity.credential_id,))
        if not compare_digest(hashed(csrf), session['csrf_hash']):
            deny()
        space, actions = _space_access(q, actor, space_id)
        manages = 'manage' in actions
        if query is not None:
            if not manages:
                deny()
            matches = q.space_setup_recipients(actor, query)
            recipients = [dict(row) for row in matches[:20]
                          if _may_delegate(instance, q, session, row['kind'], row['id'], actions)]
            return dict(recipients=recipients, has_more=len(matches) > 20)

        agents = {row['agent_id']: row for row in q.scan('agents')
                  if row['kind'] == 'owned' and row['owner_user_id'] == actor and row['status'] == 'active'}
        binding = q.get('space_bindings', (space_id,))
        project = binding['project_id'] if binding is not None else None
        direct, inherited_group = {}, {}
        keys = {('agent', agent_id) for agent_id in agents}
        for grant in q.scan('grants'):
            if grant['revoked_at'] is not None:
                continue
            key = (grant['subject_kind'], grant['subject_id'])
            scope = (grant['scope_kind'], grant['scope_id'])
            if not manages and key not in keys:
                continue
            if scope == ('space', space_id):
                direct[key] = grant
                keys.add(key)
            elif project is not None and scope == ('project', project):
                keys.add(key)
                if key[0] == 'group':
                    inherited_group[key[1]] = grant['level']
        if manages:
            group_ids = {identifier for kind, identifier in keys if kind == 'group'}
            keys.update(('user', row['member_id']) for row in q.scan('group_members') if row['group_id'] in group_ids)

        recipients, rows = [], []
        for kind, identifier in sorted(keys):
            row = agents.get(identifier) if kind == 'agent' else _recipient(q, actor, kind, identifier, allow_pending=True)
            if row is None:
                continue
            grant = direct.get((kind, identifier))
            grant_id = grant['grant_id'] if grant else None
            direct_level = grant['level'] if grant else None
            name = (row['display_name'] or row['email']) if kind == 'user' else row['name']
            info = dict(kind=kind, id=identifier, name=name, revision=row['revision'] if kind == 'agent' else None)
            if kind == 'agent':
                if grant is None:
                    recipients.append(info)
                effective = _level(store_agent_actions(instance, tenant, identifier, space_id))
                inherited = (_level(store_agent_actions(instance, tenant, identifier, space_id, without_grant=grant_id))
                             if grant_id else effective)
            elif kind == 'user':
                effective = _level(store_user_actions(q, identifier, space_id, allow_pending=True))
                inherited = (_level(store_user_actions(q, identifier, space_id, allow_pending=True, without_grant=grant_id))
                             if grant_id else effective)
            else:
                inherited = inherited_group.get(identifier)
                effective = _level(LEVELS.get(direct_level, set()) | LEVELS.get(inherited, set()))
            if direct_level is None and effective is None:
                continue
            editable = _may_delegate(instance, q, session, kind, identifier, actions)
            can_reduce = editable and (kind != 'group' or not grant
                or _may_delegate(instance, q, session, kind, identifier, actions, reducing=True))
            # `status` is the recipient's own: 'pending' only for a user who never signed in (#3140); agents and
            # groups are listed only while active.
            rows.append(dict(info, status=row['status'], direct_level=direct_level, inherited_level=inherited,
                             effective_level=effective, editable=editable, can_reduce=can_reduce))
        # own_level is the caller's own effective level here (#2124): the highest of `levels`, offered as the
        # default for the caller's agents. It is derived from the same actions as the ceiling, not a new authority.
        return dict(space_id=space_id, incarnation=space['created_at'], can_share=manages, own_level=_level(actions),
                    levels=[level for level, required in LEVELS.items() if required <= actions],
                    agents=sorted(recipients, key=lambda row: (row['name'].casefold(), row['id'])),
                    rows=sorted(rows, key=lambda row: (row['kind'], row['name'].casefold(), row['id'])))

    return runtime.authority.read(None, read)
