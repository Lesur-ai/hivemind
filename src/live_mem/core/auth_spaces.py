"""Common spaces on the existing native B1 owner and product lifecycle service."""
from hivemind_authority.loader import offload_read
from .auth_policy import store_current_operator_grant, store_human_operator
from .core_catalog import notify_space_lifecycle
from hashlib import sha256
from types import SimpleNamespace
from uuid import NAMESPACE_URL, uuid4, uuid5
import re

from hivemind_authority.protocol import same_instant
from .auth_native_values import normalize_display_name
from .canonical_json import encode
from .control_errors import ControlError

RECONCILE_MINIMUM_AGE_SECONDS = 15 * 60
_SPACE_SLUG = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*')


def valid_space_slug(value):
    return type(value) is str and len(value) <= 64 and bool(_SPACE_SLUG.fullmatch(value))


def _slug_reserved(q, space_id):
    """Include retired IDs and case variants from the legacy grammar."""
    folded = space_id.lower()
    return any(row['space_id'].lower() == folded for tenant in q.scan('tenants')
               for row in q.scoped(tenant['tenant_id']).scan('spaces'))


def _slug_error(code, message):
    return dict(status='error', code=code, message=message)


def _agent_space_id(tenant_id, name):
    return 'a_' + uuid5(NAMESPACE_URL, f'hivemind:agent-space:{tenant_id}:{name}').hex


async def store_prepare_marker(storage, space_id, incarnation, *, request_digest=None, local_origin=None):
    """Create or verify the private marker without adopting a foreign prefix."""
    from hivemind_authority.protocol import canonical_utc
    from .space import SPACE_ID_REGEX
    import re
    if (type(space_id) is not str or not SPACE_ID_REGEX.fullmatch(space_id)
            or incarnation is None or not canonical_utc(incarnation)
            or request_digest is not None and (type(request_digest) is not str or not re.fullmatch('[a-f0-9]{64}', request_digest))):
        raise ControlError('control_input')
    prefix = space_id + '/'
    key = prefix + '_prepare/' + incarnation + '.json'
    marker = {'space_id': space_id, 'created_at': incarnation}
    if request_digest is not None:
        marker['request_digest'] = request_digest
    if local_origin is not None:
        marker.update(local_origin)
    content = encode(marker).decode()
    try:
        keys = {item['Key'] for item in await storage.list_objects(prefix)}
        markers = {item for item in keys if item.startswith(prefix + '_prepare/')}
        if markers - {key} or key not in keys and keys:
            raise ControlError('control_conflict')
        if key not in keys and await storage.put_create_once(key, content):
            return key
        if await storage.get(key) != content:
            raise ControlError('control_conflict')
        return key
    except ControlError:
        raise
    except Exception:
        raise ControlError('control_recovery_required') from None


def creator_name(value):
    """#2810: a name fit for a space's "created by", else ''. Never an e-mail address."""
    if type(value) is not str or '@' in value:
        return ''
    return value.strip()


def email_derived_name(email):
    """#3311: the label shown for an account without a name, from its e-mail's local part, else None.

    A "+" tag and the domain are dropped, so the full address is never shown. Read-time only: never stored.
    """
    if type(email) is not str:
        return None
    local = email.strip().rpartition('@')[0].partition('+')[0]
    return normalize_display_name(' '.join(part[0].upper() + part[1:] for part in re.split(r'[._-]', local) if part))


def local_creator(caller):
    """Local mode: the declared caller's name as a ``creator`` key, else None (#2810)."""
    from hivemind_identity.local_mode_values import DEFAULT_DECLARATION
    declared = getattr(caller, 'declared_agent', None)
    name = '' if declared in (None, DEFAULT_DECLARATION) else creator_name(declared)
    return dict(kind='local', name=name) if name else None


def _space_creator_reference(identity, creator_user):
    """The reference recorded once in a new common space's ``creator`` key (#2810).

    The account associated with the admitting credential at creation, or the
    agent itself for a standalone agent. A copy of the creation grant's fact,
    carried with backups and archives; the grant stays the authority.
    """
    if creator_user is not None:
        return dict(kind='user', id=creator_user)
    return dict(kind='agent', id=identity.principal_id) if identity.kind == 'agent' else None


def _creation_grant_ids(tenant_id, space_id, created_at):
    """The deterministic ids of the grants a creation writes (#2810).

    Portal: one id bound to the incarnation; agent path: one per subject.
    """
    portal = str(uuid5(NAMESPACE_URL, f'space:{tenant_id}:{space_id}:{created_at}'))
    return portal, lambda kind, subject: str(uuid5(NAMESPACE_URL, f'space:{tenant_id}:{space_id}:{kind}:{subject}'))


def _grant_creator(tenant_id, row, grants):
    """The creator of this exact incarnation, read from its durable creation grant.

    Revocation does not matter. A Portal grant overwritten by a system grant
    (``created_by`` NULL) and an agent-path grant whose subject no longer
    matches its id give no attribution, never a wrong one.
    """
    portal, agent_path = _creation_grant_ids(tenant_id, row['space_id'], row['created_at'])
    users = [g for g in grants if g['subject_kind'] == 'user']
    for grant in users:
        if grant['grant_id'] == portal and grant['created_by'] is not None:
            return dict(kind='user', id=grant['subject_id'])
    for grant in users:
        if grant['grant_id'] == agent_path('user', grant['subject_id']):
            return dict(kind='user', id=grant['subject_id'])
    for grant in grants:
        if grant['subject_kind'] == 'agent' and grant['grant_id'] == agent_path('agent', grant['subject_id']):
            return dict(kind='agent', id=grant['subject_id'])
    return None


def _creator_name_of(q, reference):
    row = q.get('users' if reference['kind'] == 'user' else 'agents', (reference['id'],))
    if row is None:
        return None
    if reference['kind'] == 'user':
        return creator_name(row['display_name']) or email_derived_name(row['email'])
    return creator_name(row['name']) or None


def space_creators(requests):
    """#2810: ``{space_id: {'kind', 'id', 'name'} | None}`` for common spaces.

    ``requests`` maps a space ID to ``(restored, reference)`` from its metadata.
    A restored space is never attributed to its importer: only an archived
    reference to a member or agent of the space's tenant on this deployment
    counts. Otherwise the creation grant is read. An unambiguous active human
    operator may be returned as a default attribution, with separate provenance.
    Names are current and never e-mail addresses; an account without a display
    name gets a label derived from its e-mail's local part (#3311). Output only.
    """
    from .auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    # No ready authority (legacy file mode, or a runtime without a store): no
    # grant can be read, so only metadata sources apply.
    if (runtime is None or getattr(runtime, 'state', None) != 'ready'
            or not callable(getattr(runtime, 'authority_reader', None)) or not requests):
        return {}
    return creators_from(runtime.authority_reader(), requests)


def _default_creator(reader, q, tenant_id):
    from .local_mode import local_mode_active
    if local_mode_active():
        return {}
    operators = [grant['user_id'] for grant in reader.scan('operator_grants')
                 if store_human_operator(reader, grant['user_id'], tenant_id)]
    if len(operators) != 1:
        return {}
    reference = {'kind': 'user', 'id': operators[0]}
    return {'source': 'default', **reference, 'name': _creator_name_of(q, reference)}


def creators_from(reader, requests):
    """``space_creators`` on an explicit authority reader (store queries or snapshot)."""
    pending, result = dict(requests), {}
    for tenant in reader.scan('tenants'):
        if not pending:
            break
        q = reader.scoped(tenant['tenant_id'])
        rows = {}
        for space_id in tuple(pending):
            row = q.get('spaces', (space_id,))
            if row is not None and row['kind'] == 'common':
                rows[space_id] = row
        if not rows:
            continue
        grants = {}
        for grant in q.scan('grants'):
            if grant['scope_kind'] == 'space' and grant['scope_id'] in rows:
                grants.setdefault(grant['scope_id'], []).append(grant)
        default = None
        for space_id, row in rows.items():
            restored, reference = pending.pop(space_id)
            if restored:
                if (reference is None or q.get('users' if reference['kind'] == 'user' else 'agents',
                                               (reference['id'],)) is None):
                    result[space_id] = None
                    continue
            else:
                reference = _grant_creator(tenant['tenant_id'], row, grants.get(space_id, ()))
            if reference is None:
                if default is None:
                    default = _default_creator(reader, q, tenant['tenant_id'])
                result[space_id] = default or None
            else:
                result[space_id] = dict(reference, name=_creator_name_of(q, reference))
    return result


def _space_creation_identity(q, info, runtime, now):
    from .auth_policy import deny, store_browser_identity, store_browser_operator, store_managed_identity
    from ..auth.context import is_browser
    if is_browser(info):
        identity = store_browser_identity(q, info, now)
        if identity.tenant_id is None or not store_browser_operator(q, info, now, runtime):
            deny()
        return identity, identity.principal_id
    oauth = getattr(runtime.native, 'oauth', None)
    policy = None if oauth is None else oauth.policy
    identity = store_managed_identity(q, info, now, issuer=None if policy is None else policy.issuer,
                                     audience=None if policy is None else policy.resource)
    return identity, _agent_space_creator(q, identity)


def _agent_space_creator(q, identity):
    from .auth_policy import deny, store_agent_actions, store_project_actions, store_system_operator
    scoped = q.scoped(identity.tenant_id)
    access = scoped.get('claude_access', (identity.credential_id,))
    if access is not None:
        from .auth_claude_exchange import claude_scope
        if 'write' not in claude_scope(access['scope'], None):
            deny()
        return access['user_id']
    credential = scoped.get('credentials', (identity.credential_id,))
    if credential['kind'] != 'agent':
        deny()
    agent = scoped.get('agents', (identity.principal_id,))
    owner = agent['owner_user_id']
    if owner is not None:
        user = scoped.get('users', (owner,))
        if user is None or user['status'] != 'active':
            deny()
    if not store_system_operator(q, identity.tenant_id, identity.principal_id):
        targets = scoped.agent_manage_spaces(identity.principal_id)
        if (not any('manage' in store_agent_actions(q, identity.tenant_id, identity.principal_id, space_id)
                    for space_id in targets)
                and not any('manage' in store_project_actions(scoped, 'agent', identity.principal_id, project_id)
                            for project_id in scoped.agent_manage_projects(identity.principal_id))):
            deny()
    return owner


def agent_can_create_space(q, identity):
    from .auth_policy import RuntimeRefusal
    try:
        _agent_space_creator(q, identity)
        return True
    except RuntimeRefusal:
        return False


def _agent_create_transition(runtime, info, space_id, *, incarnation=None):
    from hivemind_authority.protocol import Audit
    from .auth_policy import deny
    store, now = runtime.authority, runtime.clock()
    def current(q):
        return _space_creation_identity(q, info, runtime, now)
    (identity, owner), version = store.read(None, lambda q: (current(q), q.store_version))
    if identity.kind != 'agent':
        deny()
    action = 'space_prepare' if incarnation is None else 'space_activate'
    audit = Audit(str(uuid4()), now, 'agent', identity.principal_id, 'credential', identity.credential_id,
                  action, 'space', space_id, 'success')

    def change(tx):
        if _space_creation_identity(tx, info, runtime, runtime.clock()) != (identity, owner):
            deny()
        q = tx.scoped(identity.tenant_id)
        space = q.get('spaces', (space_id,))
        if incarnation is not None:
            if (space is None or space['kind'] != 'common' or space['status'] != 'preparing'
                    or space['created_at'] != incarnation or space['status_changed_at'] > now
                    or not _store_creator_valid(q, space_id)):
                deny()
            _apply_space_transition(q, space, action, now)
            return
        if _slug_reserved(tx, space_id):
            deny()
        q.put('spaces', dict(space_id=space_id, tenant_id=identity.tenant_id, owner_user_id=None,
                             kind='common', status='preparing', created_at=now, status_changed_at=now, retired_at=None))
        access = q.get('claude_access', (identity.credential_id,))
        subjects = [('user', owner)] if access is not None else [('agent', identity.principal_id)]
        if access is None and owner is not None:
            subjects.append(('user', owner))
        for kind, subject in subjects:
            # Ordinary creators retain the authority that admitted creation on
            # the new space. Claude's credential continues to be write-bounded.
            level = 'write' if access is not None else 'manage'
            grant_id = str(uuid5(NAMESPACE_URL, f'space:{identity.tenant_id}:{space_id}:{kind}:{subject}'))
            q.put('grants', dict(grant_id=grant_id, tenant_id=identity.tenant_id, subject_kind=kind,
                                 subject_id=subject, scope_kind='space', scope_id=space_id,
                                 level=level, created_by=owner, revoked_at=None))
    return store.transact(None, version, audit, change)


def store_prepare_space(store, cookie, csrf, now, event_id, space_id, *, info=None, restore_incarnation=None, restore_digest=None,
                        mid_file_threshold_bytes=None, mid_archive_enabled=None):
    """Commit an inert common space and its creator grant before physical I/O."""
    from uuid import NAMESPACE_URL, uuid5
    from .auth_native import _store_human_transaction
    from .auth_policy import deny
    from .space import SPACE_ID_REGEX
    from .memory_id import reserved_space_error
    if (type(space_id) is not str or not SPACE_ID_REGEX.fullmatch(space_id) or reserved_space_error(space_id)
            or restore_incarnation is None and not valid_space_slug(space_id)):
        raise ControlError('control_input')
    if (mid_file_threshold_bytes is not None and
            (type(mid_file_threshold_bytes) is not int or not 1 <= mid_file_threshold_bytes <= 2**53 - 1)
            or mid_archive_enabled is not None and type(mid_archive_enabled) is not bool):
        raise ControlError('control_input')
    def prepare(tx, session):
        q = tx.scoped(session['tenant_id'])
        operator = store_current_operator_grant(tx, session)
        if restore_incarnation is not None:
            from hivemind_authority.protocol import canonical_utc
            if not canonical_utc(restore_incarnation) or restore_incarnation > now:
                deny()
        if operator is None or operator['revoked_at'] is not None or _slug_reserved(tx, space_id):
            deny()
        grants = [g for g in q.scan('grants') if g['scope_kind'] == 'space' and g['scope_id'] == space_id]
        if restore_incarnation is not None and grants:
            deny()
        if any(g['revoked_at'] is None for g in grants):
            deny()
        q.put('spaces', dict(space_id=space_id, tenant_id=session['tenant_id'], owner_user_id=None,
                             kind='common', status='preparing', created_at=restore_incarnation or now, status_changed_at=now, retired_at=None,
                             mid_file_threshold_bytes=mid_file_threshold_bytes,
                             mid_archive_enabled=None if mid_archive_enabled is None else int(mid_archive_enabled)))
        prior = next((g for g in grants if (g['subject_kind'], g['subject_id']) == ('user', session['user_id'])), None)
        grant_id = prior['grant_id'] if prior else str(uuid5(NAMESPACE_URL, f"space:{session['tenant_id']}:{space_id}:{now}"))
        q.put('grants', dict(grant_id=grant_id, tenant_id=session['tenant_id'], subject_kind='user', subject_id=session['user_id'],
                             scope_kind='space', scope_id=space_id, level='manage', created_by=session['user_id'], revoked_at=None))
    detail = '{}'
    if restore_incarnation is not None:
        import re
        if type(restore_digest) is not str or not re.fullmatch('[a-f0-9]{64}', restore_digest):
            deny()
        detail = encode(dict(space_id=space_id, object_digest=restore_digest,
                             reason='backup.restore:'+restore_incarnation)).decode()
    return _store_human_transaction(store, cookie, csrf, now, event_id, 'space_prepare', 'space', space_id, prepare, info=info, detail=detail)


def _store_creator_valid(q, space_id):
    space = q.get('spaces', (space_id,))
    if space is not None and space['kind'] == 'personal':
        user = q.get('users', (space['owner_user_id'],))
        return user is not None and user['status'] == 'active'
    creator_grants = tuple(
        grant for grant in q.scan('grants')
        if grant['scope_kind'] == 'space' and grant['scope_id'] == space_id
        and grant['revoked_at'] is None and grant['level'] in ('write', 'manage'))
    for grant in creator_grants:
        if grant['subject_kind'] == 'user' and grant['created_by'] == grant['subject_id']:
            user = q.get('users', (grant['subject_id'],))
            if user is not None and user['status'] == 'active':
                return True
        if grant['subject_kind'] == 'agent' and grant['level'] == 'manage':
            agent = q.get('agents', (grant['subject_id'],))
            if agent is not None and agent['kind'] == 'system' and agent['status'] == 'active':
                return True
    return False


def _agent_preparation_authorized(q, row, now, runtime):
    from hivemind_authority.repository import agent_prepare_event
    from .auth_policy import RuntimeRefusal, store_admit

    event = agent_prepare_event(q, row['space_id'], row['created_at'])
    if event is None:
        return False
    scoped = q.scoped(row['tenant_id'])
    credential = scoped.get('credentials', (event['credential_id'],))
    if credential is None:
        return False
    oauth = getattr(runtime.native, 'oauth', None)
    options = {} if oauth is None else dict(issuer=oauth.policy.issuer, audience=oauth.policy.resource)
    try:
        identity = store_admit(q, 'credential', credential['secret_hash'], now, **options)
        if (identity.tenant_id, identity.principal_id) != (row['tenant_id'], event['actor_id']):
            return False
        _agent_space_creator(q, identity)
        return _store_creator_valid(scoped, row['space_id'])
    except RuntimeRefusal:
        return False


def _store_personal_owner_grant(q, space):
    """Give the owner authority in the same transaction that activates the space."""
    from uuid import NAMESPACE_URL, uuid5
    matches = [g for g in q.scan('grants') if g['scope_kind'] == 'space' and g['scope_id'] == space['space_id']]
    if any(g['revoked_at'] is None for g in matches):
        raise ControlError('control_conflict')
    prior = next((g for g in matches if (g['subject_kind'], g['subject_id']) == ('user', space['owner_user_id'])), None)
    grant_id = prior['grant_id'] if prior else str(uuid5(NAMESPACE_URL, f"personal:{space['tenant_id']}:{space['space_id']}:{space['created_at']}"))
    q.put('grants', dict(grant_id=grant_id, tenant_id=space['tenant_id'], subject_kind='user',
        subject_id=space['owner_user_id'], scope_kind='space', scope_id=space['space_id'], level='manage',
        created_by=space['owner_user_id'], revoked_at=None))


def _local_prepare_audit(q, row):
    """Find the audited local preparation of this exact row, if retained."""
    import json
    from hivemind_authority.audit import digest
    from hivemind_authority.repository import local_prepare_events
    for event in local_prepare_events(q, row['space_id']):
        try:
            changes = json.loads(event['row_changes'])['rows']
            if (event['actor_kind'] == 'system' and event['actor_id'] == event['credential_id']
                    and any(change[0] == 'spaces' and change[1] == [row['space_id']]
                            and change[2] == digest(None) and change[3] == digest(row) for change in changes)):
                return event['event_id']
        except (ValueError, TypeError, KeyError, IndexError):
            continue
    return None


_SPACE_TRANSITIONS = {'space_activate': ('preparing', 'active'), 'space_retire': ('active', 'retiring'),
                      'space_retired': ('retiring', 'retired')}


def _apply_space_transition(q, space, action, now):
    """The row changes of one lifecycle transition, shared by operator and local callers."""
    space_id, after = space['space_id'], _SPACE_TRANSITIONS[action][1]
    if action == 'space_retire':
        for grant in q.scan('grants'):
            if grant['scope_kind'] == 'space' and grant['scope_id'] == space_id and grant['revoked_at'] is None:
                q.put('grants', dict(grant) | {'revoked_at': now})
        for consent in q.scan('consolidation_consents'):
            if consent['space_id'] == space_id and consent['revoked_at'] is None:
                q.put('consolidation_consents', dict(consent) | {'revoked_at': now})
        if q.get('space_bindings', (space_id,)) is not None:
            q.delete('space_bindings', (space_id,))
    q.put('spaces', dict(space) | {'status': after, 'status_changed_at': now, 'retired_at': now if after == 'retired' else None})


def _store_space_transition(store, cookie, csrf, now, event_id, space_id, incarnation, action, *, info=None, restore_audit=None, core_fence=None):
    from .auth_native import _store_human_transaction
    from .auth_policy import deny, store_user_actions
    before = _SPACE_TRANSITIONS[action][0]
    def change(tx, session):
        if core_fence is not None:
            from hivemind_authority.core_lease import check_in_transaction
            check_in_transaction(tx.store._db, *core_fence, now)
        q = tx.scoped(session['tenant_id'])
        operator = store_current_operator_grant(tx, session)
        space = q.get('spaces', (space_id,))
        if (operator is None or operator['revoked_at'] is not None or space is None or space['kind'] != 'common'
                or space['status'] != before or space['created_at'] != incarnation or space['status_changed_at'] > now
                or action == 'space_activate' and not _store_creator_valid(q, space_id)
                or action == 'space_retire' and 'manage' not in store_user_actions(q, session['user_id'], space_id)):
            deny()
        _apply_space_transition(q, space, action, now)
    if restore_audit is not None:
        if (action != 'space_activate' or restore_audit.action != 'backup.restore'
                or restore_audit.outcome != 'committed' or restore_audit.target_id != space_id):
            deny()
        return _store_human_transaction(store, cookie, csrf, now, restore_audit.event_id,
            'backup.restore', 'space', space_id, change, info=info,
            detail=restore_audit.detail, outcome='committed')
    return _store_human_transaction(store, cookie, csrf, now, event_id, action, 'space', space_id, change, info=info)


def store_activate_space(store, cookie, csrf, now, event_id, space_id, incarnation, *, info=None, restore_audit=None, core_fence=None):
    return _store_space_transition(store, cookie, csrf, now, event_id, space_id, incarnation, 'space_activate', info=info,
                                   restore_audit=restore_audit, core_fence=core_fence)


def store_retire_space(store, cookie, csrf, now, event_id, space_id, incarnation, *, info=None):
    return _store_space_transition(store, cookie, csrf, now, event_id, space_id, incarnation, 'space_retire', info=info)


def store_finish_retire(store, cookie, csrf, now, event_id, space_id, incarnation, *, info=None):
    return _store_space_transition(store, cookie, csrf, now, event_id, space_id, incarnation, 'space_retired', info=info)


class CommonSpaces:
    def __init__(self, native):
        self.native, self.runtime = native, native.runtime

    def pending_reconciliations(self):
        """List candidate transitions for the startup scheduler owned by #1730.

        This is only a snapshot; reconcile rechecks age, state and authority.
        """
        def candidates(q):
            return sorted((tenant['tenant_id'], row['space_id'])
                          for tenant in q.scan('tenants')
                          for row in q.scoped(tenant['tenant_id']).scan('spaces')
                          if row['status'] in ('preparing', 'retiring'))
        return self.runtime.authority.read(None, candidates)

    async def reconcile(self, tenant_id, space_id, deployment_id):
        """Resume a stale lifecycle transition; the handler rechecks its state."""
        row = (await offload_read(self.runtime.authority, self.runtime.authority.read, tenant_id, lambda q: q.get('spaces', (space_id,))))
        if row is not None and row['status'] == 'preparing':
            return await self.reconcile_preparing(tenant_id, space_id, deployment_id)
        if row is not None and row['status'] == 'retiring':
            return await self.reconcile_retiring(tenant_id, space_id, deployment_id)
        return False

    async def reconcile_personal_defaults(self, exporter):
        """Adopt existing active personal spaces with no earlier policy choice."""
        import json
        from hivemind_authority.protocol import Audit
        from hivemind_authority.repository import space_success_events_after
        from .auth_automation import PERSONAL_DEFAULT, personal_default_candidate, store_personal_default
        from .locks import get_lock_manager
        from .space import get_space_service

        store, storage = self.runtime.authority, self.runtime.storage

        def candidates(instance):
            rows = []
            for tenant in instance.scan('tenants'):
                if tenant['status'] != 'active':
                    continue
                q = instance.scoped(tenant['tenant_id'])
                rows.extend(dict(row) for row in q.scan('spaces') if personal_default_candidate(q, row))
            return rows

        def policy_event(event):
            return (event['action'] in ('automatic_policy_configure', 'automatic_policy_stop', PERSONAL_DEFAULT)
                    or event['action'] == 'space_activate'
                    and json.loads(event['detail']).get('reason') == PERSONAL_DEFAULT)

        rows = await offload_read(store, store.read, None, candidates)
        history, sequence, failed = None, 0, False
        for row in rows:
            tenant_id, space_id, created_at = (row[key] for key in ('tenant_id', 'space_id', 'created_at'))
            async with get_lock_manager().space_lifecycle(space_id):
                try:
                    try:
                        await self._mesh_guard(space_id)
                    except ControlError:
                        continue
                    state, _ = await get_space_service().inspect_committed_state(storage, space_id)
                    if state == 'unavailable':
                        raise ControlError('control_recovery_required')
                    if state != 'committed':
                        continue
                    meta = await storage.get_json(f'{space_id}/_meta.json')
                    if (type(meta) is not dict or meta.get('space_id') != space_id
                            or meta.get('owner_user_id') != row['owner_user_id']
                            or not same_instant(meta.get('created_at'), created_at)
                            or await storage.exists(f'{space_id}/_auto_consolidation.json')):
                        continue
                except Exception:
                    failed = True
                    continue

                if history is None:
                    # A revoked row may have been pruned to release references.
                    # Read the full proof only when storage is ready to adopt.
                    events = await exporter.verified_events()
                    sequence = events[-1]['seq'] if events else 0
                    history = {event['target_id']: event['at_utc'] for event in events
                               if event['target_kind'] == 'space' and event['outcome'] == 'success'
                               and policy_event(event)}
                if history.get(space_id, '') >= created_at:
                    continue

                def eligible_version(instance):
                    # Read the targeted suffix and the CAS version in the same view.
                    tenant = instance.get('tenants', (tenant_id,))
                    q = instance.scoped(tenant_id)
                    current = q.get('spaces', (space_id,))
                    if (tenant is None or tenant['status'] != 'active' or current != row
                            or not personal_default_candidate(q, current)):
                        return None
                    if any(event['at_utc'] >= created_at and policy_event(event)
                           for event in space_success_events_after(instance, space_id, sequence)):
                        return None
                    return instance.store_version

                try:
                    version = await offload_read(store, store.read, None, eligible_version)
                    if version is None:
                        continue
                    now, deployment = self.runtime.clock(), store.deployment_id
                    audit = Audit(str(uuid4()), now, 'system', deployment, 'system', deployment,
                                  PERSONAL_DEFAULT, 'space', space_id, 'success')
                    await store.atransact(tenant_id, version, audit,
                                          lambda q: store_personal_default(q, row, now))
                except Exception:
                    failed = True
        if failed:
            raise ControlError('control_recovery_required')

    async def reconcile_retiring(self, tenant_id, space_id, deployment_id):
        """Finish an old retirement only under its matching incarnation marker."""
        import json
        from datetime import timedelta
        from hivemind_authority.protocol import Audit
        from hivemind_identity._directory_validation import utc
        from .locks import get_lock_manager
        from .space import get_space_service
        store, storage, now = self.runtime.authority, self.runtime.storage, self.runtime.clock()
        def read(q):
            row = q.get('spaces', (space_id,))
            return (None if row is None else dict(row)), q.store_version
        async with get_lock_manager().space_lifecycle(space_id):
            row, version = store.read(tenant_id, read)
            if (row is None or row['status'] != 'retiring' or
                    utc(now) - utc(row['status_changed_at']) < timedelta(seconds=RECONCILE_MINIMUM_AGE_SECONDS)):
                return False
            await self._mesh_guard(space_id)
            keys = {item['Key'] for item in await storage.list_objects(space_id + '/')}
            marker = f"{space_id}/_prepare/{row['created_at']}.json"
            if keys:
                if marker not in keys or any(k.startswith(space_id + '/_prepare/') and k != marker for k in keys):
                    return False
                content = await storage.get(marker)
                try:
                    evidence = json.loads(content)
                except (TypeError, ValueError):
                    return False
                if type(evidence) is not dict or evidence.get('space_id') != space_id or evidence.get('created_at') != row['created_at']:
                    return False
                meta_key = space_id + '/_meta.json'
                if meta_key in keys:
                    meta = await storage.get_json(meta_key)
                    if type(meta) is not dict or meta.get('space_id') != space_id or not same_instant(meta.get('created_at'), row['created_at']):
                        return False
                    permit = _ReconcilePermit(self, tenant_id, row, deployment_id, marker, content)
                    result = await get_space_service()._delete_locked(space_id, token_service=None,
                        token_store=permit.token_store, _native=permit)
                    if result.get('status') not in ('deleted', 'not_found'):
                        return False
                elif keys != {marker}:
                    return False
                if ({item['Key'] for item in await storage.list_objects(space_id + '/')} != {marker}
                        or await storage.get(marker) != content or store.read(tenant_id, read)[0] != row):
                    return False
                try:
                    await storage.delete(marker)
                    if await storage.exists(marker):
                        return False
                except Exception:
                    return False
                if await storage.list_objects(space_id + '/'):
                    return False
            audit = Audit(str(uuid4()), now, 'system', deployment_id, 'system', deployment_id,
                          'space_retired', 'space', space_id, 'success')
            def finish(q):
                current = q.get('spaces', (space_id,))
                if current is None or dict(current) != row:
                    raise ControlError('control_conflict')
                q.put('spaces', row | {'status': 'retired', 'status_changed_at': now, 'retired_at': now})
            store.transact(tenant_id, version, audit, finish)
            return True

    async def reconcile_preparing(self, tenant_id, space_id, deployment_id):
        """Activate a complete preparation or abandon a proven incomplete one."""
        import json
        from datetime import timedelta
        from hivemind_authority.protocol import Audit
        from hivemind_identity._directory_validation import utc
        from .auth_automation import PERSONAL_DEFAULT, store_personal_default
        from .locks import get_lock_manager
        from .space import get_space_service
        store, storage, now = self.runtime.authority, self.runtime.storage, self.runtime.clock()
        def read(q):
            tenant = q.get('tenants', (tenant_id,))
            row = q.scoped(tenant_id).get('spaces', (space_id,)) if tenant is not None else None
            return (None if row is None else dict(row)), q.store_version
        async with get_lock_manager().space_lifecycle(space_id):
            row, _ = store.read(None, read)
            if row is None or row['status'] != 'preparing' or utc(now) - utc(row['status_changed_at']) < timedelta(seconds=RECONCILE_MINIMUM_AGE_SECONDS):
                return False
            from .store_space_restore import preparation
            if await offload_read(store, store.read, None, lambda q: preparation(q, row)) is not None:
                return False
            from hivemind_authority.export import unsettled_scopes
            # A restore can have written its final marker without settling its
            # effects. Ordinary preparation recovery must leave that cut held.
            if await offload_read(store, store.read, None, lambda q: unsettled_scopes(q.store, {space_id})):
                return False
            local_audit = store.read(None, lambda q: _local_prepare_audit(q, row)) if row['kind'] == 'common' else None
            if row['kind'] == 'personal':
                from .auth_personal import store_personal_contents
                try:
                    # Validate the shared source before even creating a marker
                    # on a reservation whose physical prefix is still empty.
                    expected = store_personal_contents(row)
                except (ControlError, ValueError, TypeError, OSError):
                    return False
            await self._mesh_guard(space_id)
            marker = f"{space_id}/_prepare/{row['created_at']}.json"
            keys = {item['Key'] for item in await storage.list_objects(space_id + '/')}
            content = None
            if not keys:
                if row['kind'] != 'personal':
                    return self._abandon_preparing(tenant_id, row, deployment_id, now)
                class GuardedStorage:
                    def __getattr__(self, name):
                        return getattr(storage, name)
                    async def put_create_once(self, key, body, **kwargs):
                        current, _ = store.read(None, read)
                        if current != row or not store.read(tenant_id, lambda q: _store_creator_valid(q, space_id)):
                            raise ControlError('control_conflict')
                        return await storage.put_create_once(key, body, **kwargs)
                try:
                    await store_prepare_marker(GuardedStorage(), space_id, row['created_at'])
                except ControlError:
                    keys = {item['Key'] for item in await storage.list_objects(space_id + '/')}
                    if keys and marker not in keys:
                        return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True)
                    return False
                keys = {item['Key'] for item in await storage.list_objects(space_id + '/')}
            try:
                state, _ = await get_space_service().inspect_committed_state(storage, space_id)
            except (ValueError, TypeError, OSError):
                return False
            if state not in ('absent', 'committed'):
                if state == 'unsafe' and local_audit:
                    return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True)
                return False
            if row['kind'] == 'personal' and marker in keys:
                marker_content = encode({'space_id': space_id, 'created_at': row['created_at']}).decode()
                try:
                    if await storage.get(marker) == marker_content:
                        if (keys - (set(expected) | {marker}) or
                                any([await storage.get(key) != expected[key] for key in keys - {marker}]) or
                                space_id + '/_meta.json' in keys and not set(expected) <= keys):
                            return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True)
                        for key, body in expected.items():
                            if key not in keys:
                                current, _ = store.read(None, read)
                                if (current != row or not store.read(tenant_id, lambda q: _store_creator_valid(q, space_id))
                                        or await storage.get(marker) != marker_content
                                        or not await storage.put_create_once(key, body)):
                                    return False
                        keys = {item['Key'] for item in await storage.list_objects(space_id + '/')}
                        if (keys != set(expected) | {marker} or await storage.get(marker) != marker_content
                                or any([await storage.get(key) != body for key, body in expected.items()])):
                            return False
                        state, _ = await get_space_service().inspect_committed_state(storage, space_id)
                        if state != 'committed':
                            return False
                except (ControlError, ValueError, TypeError, OSError):
                    return False
            if state == 'absent' and keys != {marker}:
                # No manifest proves ownership of the remaining objects.
                # Retire authority but leave the complete prefix untouched.
                return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True)
            if marker not in keys or any(k.startswith(space_id + '/_prepare/') and k != marker for k in keys):
                return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True) if local_audit else False
            try:
                content = await storage.get(marker)
                evidence = json.loads(content)
                meta = await storage.get_json(space_id + '/_meta.json')
            except (ValueError, TypeError):
                return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True) if local_audit else False
            except OSError:
                return False
            local = local_audit is not None
            if not local and type(evidence) is dict and evidence.get('origin') == 'local':
                return False
            def valid_local(q):
                return (type(evidence) is dict and set(evidence) == {'space_id', 'created_at', 'request_digest',
                        'origin', 'instance_id', 'auth_mode_epoch', 'prepare_event_id'}
                        and evidence['origin'] == 'local' and evidence['space_id'] == space_id
                        and evidence['created_at'] == row['created_at'] and evidence['prepare_event_id'] == local_audit
                        and local_audit is not None and _local_prepare_audit(q, row) == local_audit
                        and (q.auth_mode, q.auth_mode_epoch, q.instance_id, q.default_tenant_id) ==
                            ('off', evidence['auth_mode_epoch'], evidence['instance_id'], tenant_id))
            if local and not store.read(None, valid_local):
                return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True)
            if (type(evidence) is not dict or evidence.get('space_id') != space_id
                    or evidence.get('created_at') != row['created_at'] or state not in ('absent', 'committed')
                    or space_id + '/_meta.json' in keys and meta is None
                    or meta is not None and (type(meta) is not dict or meta.get('space_id') != space_id
                        or not same_instant(meta.get('created_at'), row['created_at'])
                        or row['kind'] == 'personal' and meta.get('owner_user_id') != row['owner_user_id'])):
                return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True) if local else False
            if state != 'committed':
                # Only a lone, verified marker may be removed automatically.
                try:
                    current, _ = store.read(None, read)
                    if (current != row or await storage.get(marker) != content or
                            {item['Key'] for item in await storage.list_objects(space_id + '/')} != {marker}):
                        return False
                    await storage.delete(marker)
                    if await storage.exists(marker) or await storage.list_objects(space_id + '/'):
                        return False
                except Exception:
                    return False
                return self._abandon_preparing(tenant_id, row, deployment_id, now)
            if type(meta) is not dict:
                return False
            from hivemind_authority.repository import agent_prepare_event
            agent_creation = not local and row['kind'] == 'common' and (
                evidence.get('origin') == 'agent' or store.read(None, lambda q: agent_prepare_event(
                    q, space_id, row['created_at'])) is not None)
            if agent_creation:
                if not store.read(None, lambda q: _agent_preparation_authorized(q, row, now, self.runtime)):
                    return self._abandon_preparing(tenant_id, row, deployment_id, now, preserve=True)
            elif not local and not store.read(tenant_id, lambda q: _store_creator_valid(q, space_id)):
                return False
            current, version = store.read(None, read)
            if current != row:
                return False
            if local and (await storage.get(marker) != content or await storage.get_json(space_id + '/_meta.json') != meta):
                return False
            detail = encode({'reason': PERSONAL_DEFAULT}).decode() if row['kind'] == 'personal' else '{}'
            audit = Audit(str(uuid4()), now, 'system', deployment_id, 'system', deployment_id,
                          'space_activate', 'space', space_id, 'success', detail)
            def activate(q):
                scoped = q.scoped(tenant_id) if local or agent_creation else q
                live = scoped.get('spaces', (space_id,))
                if local:
                    authorized = valid_local(q)
                elif agent_creation:
                    authorized = _agent_preparation_authorized(q, row, self.runtime.clock(), self.runtime)
                else:
                    authorized = _store_creator_valid(scoped, space_id)
                if live is None or dict(live) != row or not authorized:
                    raise ControlError('control_conflict')
                active = row | {'status': 'active', 'status_changed_at': now}
                scoped.put('spaces', active)
                if row['kind'] == 'personal':
                    _store_personal_owner_grant(scoped, active)
                    store_personal_default(scoped, active, now)
            store.transact(None if local or agent_creation else tenant_id, version, audit, activate)
            if row['kind'] == 'personal':
                notify_space_lifecycle(space_id)
            return True

    def _abandon_preparing(self, tenant_id, row, deployment_id, now, *, preserve=False):
        from hivemind_authority.protocol import Audit
        store, space_id = self.runtime.authority, row['space_id']
        current, version = store.read(tenant_id, lambda q: (q.get('spaces', (space_id,)), q.store_version))
        if current is None or dict(current) != row:
            return False
        detail = encode({'reason': 'prepare_prefix_not_empty' if preserve else 'prepare_abandoned'}).decode()
        audit = Audit(str(uuid4()), now, 'system', deployment_id, 'system', deployment_id,
                      'space_abandon', 'space', space_id, 'success', detail)
        def abandon(q):
            current = q.get('spaces', (space_id,))
            if current is None or dict(current) != row:
                raise ControlError('control_conflict')
            grants = [g for g in q.scan('grants') if g['scope_kind'] == 'space' and g['scope_id'] == space_id]
            for grant in grants:
                if grant['revoked_at'] is None:
                    q.put('grants', dict(grant) | {'revoked_at': now})
            # Keep an authority reference for a physical write already in flight.
            q.put('spaces', row | {'status': 'retired', 'status_changed_at': now, 'retired_at': now})
        store.transact(tenant_id, version, audit, abandon)
        return True

    def can_delete(self, info, space):
        from .auth_policy import RuntimeRefusal
        try:
            from .auth_policy import store_browser_identity, store_browser_operator, store_user_actions
            def check(q):
                identity = store_browser_identity(q, info, self.runtime.clock())
                if identity.tenant_id is None or not store_browser_operator(q, info, self.runtime.clock()):
                    return False
                scoped = q.scoped(identity.tenant_id)
                row = scoped.get('spaces', (space,))
                return bool(row is not None and row['kind'] == 'common'
                            and 'manage' in store_user_actions(scoped, identity.principal_id, space))
            return self.runtime.authority.read(None, check)
        except (ControlError, RuntimeRefusal, ValueError):
            return False

    async def create(self, info, **arguments):
        return await self._call(info, 'create', arguments)

    async def create_local(self, caller, *, mid_policy=None, **arguments):
        """Create a local common space through the audited store lifecycle.

        ``mid_policy`` (#2913) is the creation-time MID policy, committed on the
        prepared row in the same audited transaction as the space itself.
        """
        from hivemind_authority.protocol import Audit
        from .local_mode import current_mode_state, space_unavailable
        from .locks import get_lock_manager
        from .space import get_space_service
        from .auth_policy import RuntimeRefusal
        store, service, space_id = self.runtime.authority, get_space_service(), arguments.get('space_id')
        state = current_mode_state()
        if (state is None or not state.store_bound or state.mode != 'off' or caller.mode_epoch != state.epoch
                or caller.origin_instance_id != state.origin_instance_id):
            return space_unavailable()
        if not valid_space_slug(space_id):
            return _slug_error('space_slug_invalid', 'Use up to 64 lowercase letters, digits and single hyphens.')
        policy = dict(mid_policy or {})
        if (not set(policy) <= {'mid_file_threshold_bytes', 'mid_archive_enabled'}
                or policy.get('mid_file_threshold_bytes') is not None
                and (type(policy['mid_file_threshold_bytes']) is not int
                     or not 1 <= policy['mid_file_threshold_bytes'] <= 2**53 - 1)
                or policy.get('mid_archive_enabled') is not None and type(policy['mid_archive_enabled']) is not bool):
            raise ControlError('control_input')
        policy = {key: None if value is None else int(value) if key == 'mid_archive_enabled' else value
                  for key, value in policy.items()}
        prepared = await service.create(**arguments, _prepare_only=True)
        if prepared.get('status') != 'prepared':
            return prepared
        def check(q):
            if ((q.auth_mode, q.auth_mode_epoch, q.instance_id) != ('off', state.epoch, state.origin_instance_id)
                    or q.default_tenant_id is None or len(q.scan('tenants')) != 1):
                raise ControlError('control_authority')
            return q.default_tenant_id
        try:
            async with get_lock_manager().space_lifecycle(space_id):
                await self._mesh_guard(space_id)
                tenant, version, reserved = store.read(None, lambda q: (
                    check(q), q.store_version, _slug_reserved(q, space_id)))
                if reserved or await self.runtime.storage.list_objects(space_id + '/'):
                    return space_unavailable()
                now = self.runtime.clock()
                def event(action, stamp):
                    return Audit(str(uuid4()), stamp, 'system', caller.local_actor_id, 'local_declared',
                                 caller.local_actor_id, action, 'space', space_id, 'success')
                def prepare(q):
                    scoped = q.scoped(tenant)
                    if (check(q) != tenant or _slug_reserved(q, space_id)
                            or any(g['scope_kind'] == 'space' and g['scope_id'] == space_id for g in scoped.scan('grants'))):
                        raise ControlError('control_conflict')
                    scoped.put('spaces', dict(space_id=space_id, tenant_id=tenant, owner_user_id=None,
                        kind='common', status='preparing', created_at=now, status_changed_at=now, retired_at=None,
                        **policy))
                prepare_event = event('space_prepare', now)
                store.transact(None, version, prepare_event, prepare)
                permit = _LocalStorePermit(self, caller, tenant, space_id, now, state)
                digest = sha256(encode(arguments)).hexdigest()
                marker = await store_prepare_marker(permit.storage, space_id, now, request_digest=digest,
                    local_origin=dict(origin='local', instance_id=state.origin_instance_id,
                                      auth_mode_epoch=state.epoch, prepare_event_id=prepare_event.event_id))
                permit.marker_key, permit.marker_content = marker, await permit.storage.get(marker)
                result = await service.create(**arguments, _native=permit, _creator=local_creator(caller))
                if result.get('status') != 'created':
                    return result
                physical, _ = await service.inspect_committed_state(permit.storage, space_id)
                meta = await permit.storage.get_json(space_id + '/_meta.json')
                if (physical != 'committed' or meta.get('space_id') != space_id or not same_instant(meta.get('created_at'), now)
                        or await permit.storage.get(marker) != permit.marker_content):
                    raise ControlError('control_recovery_required')
                permit.check('create', space_id)
                stamp = self.runtime.clock()
                def activate(q):
                    if check(q) != tenant:
                        raise ControlError('control_conflict')
                    scoped = q.scoped(tenant)
                    row = scoped.get('spaces', (space_id,))
                    if row is None or row['status'] != 'preparing' or row['created_at'] != now:
                        raise ControlError('control_conflict')
                    scoped.put('spaces', dict(row) | {'status': 'active', 'status_changed_at': stamp})
                store.transact(None, store.store_version, event('space_activate', stamp), activate)
                return dict(result, status='created', space_id=space_id)
        except (ControlError, RuntimeRefusal):
            return space_unavailable()

    async def set_local_mid_policy(self, caller, *, space_id, changes):
        """#2913: a local caller sets a common space's MID policy.

        ``changes`` maps ``mid_file_threshold_bytes`` (an int, or ``None`` for
        the instance value) and/or ``mid_archive_enabled`` (a bool, or ``None``)
        to their new value. One store transaction changes the ``spaces`` row and
        commits its ``space_mid_policy_set`` event attributed to the caller's
        ``local_actor_id`` (ADR-0037). Personal, Mesh-bound, sealed and
        non-active spaces are the uniform ``space_unavailable``.
        """
        from hivemind_authority.protocol import Audit
        from .local_mode import current_mode_state, space_unavailable
        from .locks import get_lock_manager
        from .space import SPACE_ID_REGEX
        if (type(changes) is not dict or not changes
                or not set(changes) <= {'mid_file_threshold_bytes', 'mid_archive_enabled'}
                or 'mid_file_threshold_bytes' in changes and changes['mid_file_threshold_bytes'] is not None
                and (type(changes['mid_file_threshold_bytes']) is not int
                     or not 1 <= changes['mid_file_threshold_bytes'] <= 2**53 - 1)
                or 'mid_archive_enabled' in changes and changes['mid_archive_enabled'] is not None
                and type(changes['mid_archive_enabled']) is not bool):
            raise ControlError('control_input')
        if type(space_id) is not str or not SPACE_ID_REGEX.fullmatch(space_id):
            return space_unavailable()
        store, state = self.runtime.authority, current_mode_state()
        if (state is None or not state.store_bound or state.mode != 'off' or caller.mode_epoch != state.epoch
                or caller.origin_instance_id != state.origin_instance_id):
            return space_unavailable()

        def current(q):
            if ((q.auth_mode, q.auth_mode_epoch, q.instance_id) != ('off', state.epoch, state.origin_instance_id)
                    or q.default_tenant_id is None or len(q.scan('tenants')) != 1):
                raise ControlError('control_authority')
            row = q.scoped(q.default_tenant_id).get('spaces', (space_id,))
            if (row is None or row['kind'] != 'common' or row['mesh_bound'] != 0 or row['status'] != 'active'
                    or row['retired_at'] is not None or row['mesh_transition_id'] is not None):
                raise ControlError('control_authority')
            return q.default_tenant_id, dict(row)

        values = {key: (None if value is None else int(value) if key == 'mid_archive_enabled' else value)
                  for key, value in changes.items()}
        try:
            async with get_lock_manager().space_lifecycle(space_id):
                tenant, row = store.read(None, current)
                stamp = self.runtime.clock()

                def change(q):
                    if current(q) != (tenant, row):
                        raise ControlError('control_conflict')
                    q.scoped(tenant).put('spaces', dict(row) | values)
                store.transact(None, store.store_version, Audit(str(uuid4()), stamp, 'system', caller.local_actor_id,
                    'local_declared', caller.local_actor_id, 'space_mid_policy_set', 'space', space_id, 'success'),
                    change)
                saved = store.read(None, current)[1]
        except ControlError as error:
            if str(error) == 'control_conflict':
                raise
            return space_unavailable()
        archive = saved['mid_archive_enabled']
        return dict(status='ok', space_id=space_id, mid_file_threshold_bytes=saved['mid_file_threshold_bytes'],
                    mid_archive_enabled=None if archive is None else bool(archive))

    async def delete_local(self, caller, *, space_id, unsafe_recovery=False):
        """#2223: delete a local common space through the audited store lifecycle.

        The ``off`` counterpart of ``create_local`` and of the operator
        ``_store_delete`` for an active row: ``active -> retiring``, physical
        deletion under a permit rechecking the admitted mode at every write,
        then ``retiring -> retired``. No registry is read or written. A retired
        row interrupted before its end is finished by ``reconcile_retiring``.
        """
        import json
        from hivemind_authority.protocol import Audit
        from .auth_policy import RuntimeRefusal
        from .local_mode import current_mode_state, space_unavailable
        from .locks import get_lock_manager
        from .memory_id import reserved_space_error
        from .space import get_space_service, SPACE_ID_REGEX
        if unsafe_recovery:
            return dict(status='error', code='not_applicable_in_local_mode',
                        message='unsafe_recovery applies only to shared Mesh spaces, which local mode never '
                                'serves. Nothing was deleted.')
        if type(space_id) is not str or not SPACE_ID_REGEX.fullmatch(space_id) or reserved_space_error(space_id):
            return space_unavailable()
        store, storage = self.runtime.authority, self.runtime.storage
        state = current_mode_state()
        if (state is None or not state.store_bound or state.mode != 'off' or caller.mode_epoch != state.epoch
                or caller.origin_instance_id != state.origin_instance_id):
            return space_unavailable()

        def current(q):
            if ((q.auth_mode, q.auth_mode_epoch, q.instance_id) != ('off', state.epoch, state.origin_instance_id)
                    or q.default_tenant_id is None or len(q.scan('tenants')) != 1):
                raise ControlError('control_authority')
            row = q.scoped(q.default_tenant_id).get('spaces', (space_id,))
            if row is None or row['kind'] != 'common' or row['mesh_bound'] != 0:
                raise ControlError('control_authority')
            return q.default_tenant_id, dict(row)

        def transition(tenant, row, action):
            stamp = self.runtime.clock()
            def change(q):
                if current(q) != (tenant, row):
                    raise ControlError('control_conflict')
                _apply_space_transition(q.scoped(tenant), row, action, stamp)
            store.transact(None, store.store_version, Audit(str(uuid4()), stamp, 'system', caller.local_actor_id,
                'local_declared', caller.local_actor_id, action, 'space', space_id, 'success'), change)

        retired = False
        try:
            async with get_lock_manager().space_lifecycle(space_id):
                tenant, row = store.read(None, current)
                if row['status'] != 'active':
                    return space_unavailable()
                await self._mesh_guard(space_id)
                incarnation = row['created_at']
                marker = f'{space_id}/_prepare/{incarnation}.json'
                objects = {item['Key'] for item in await storage.list_objects(space_id + '/')}
                if marker not in objects:
                    meta = await storage.get_json(space_id + '/_meta.json')
                    if (type(meta) is not dict or meta.get('space_id') != space_id
                            or not same_instant(meta.get('created_at'), incarnation)
                            or any(k.startswith(space_id + '/_prepare/') for k in objects)
                            or store.read(None, current) != (tenant, row)):
                        raise ControlError('control_recovery_required')
                    await storage.put_create_once(marker, encode({'space_id': space_id, 'created_at': incarnation}).decode())
                    objects = {item['Key'] for item in await storage.list_objects(space_id + '/')}
                if marker not in objects or any(k.startswith(space_id + '/_prepare/') and k != marker for k in objects):
                    raise ControlError('control_recovery_required')
                content = await storage.get(marker)
                try:
                    evidence = json.loads(content)
                except (TypeError, ValueError):
                    raise ControlError('control_recovery_required') from None
                if type(evidence) is not dict or evidence.get('space_id') != space_id or evidence.get('created_at') != incarnation:
                    raise ControlError('control_recovery_required')
                # An active row needs metadata of this exact incarnation even when the marker
                # already exists (the normal case after create_local), as in _store_delete.
                meta = await storage.get_json(space_id + '/_meta.json') if space_id + '/_meta.json' in objects else None
                if (type(meta) is not dict or meta.get('space_id') != space_id
                        or not same_instant(meta.get('created_at'), incarnation)):
                    raise ControlError('control_recovery_required')
                transition(tenant, row, 'space_retire')
                retired = True
                tenant, row = store.read(None, current)
                permit = _LocalStorePermit(self, caller, tenant, space_id, incarnation, state, operation='delete')
                permit.marker_key = marker
                result = await get_space_service()._delete_locked(
                    space_id, token_service=None, token_store=permit.token_store, _native=permit)
                if result.get('status') not in ('deleted', 'not_found'):
                    return dict(self._local_delete_pending(space_id, 'control_recovery_required'),
                                failed_keys=result.get('failed_keys', []))
                permit.check('delete', space_id)
                remaining = {item['Key'] for item in await storage.list_objects(space_id + '/')}
                if remaining != {marker} or await storage.get(marker) != content:
                    raise ControlError('control_recovery_required')
                await storage.delete(marker)
                if await storage.exists(marker):
                    raise ControlError('control_recovery_required')
                transition(tenant, row, 'space_retired')
                return dict(result, status='deleted', space_id=space_id)
        except Exception as error:
            code = str(error) if isinstance(error, ControlError) else 'control_recovery_required'
            if retired:
                return self._local_delete_pending(space_id, code)
            if isinstance(error, (ControlError, RuntimeRefusal)) and code in ('control_authority', 'auth_runtime_authority'):
                return space_unavailable()
            return dict(status='error', space_id=space_id, code=code,
                        message='Deletion refused: the space lifecycle could not be verified. Nothing was deleted.')

    @staticmethod
    def _local_delete_pending(space_id, code):
        return dict(status='partial', space_id=space_id, recovery_required=True, code=code,
                    message='The space is retired but its deletion did not complete; it stays unavailable.',
                    recovery=dict(retry_safe=False,
                        action='No local action is needed: the authority lifecycle reconciler completes the '
                               'deletion of a retiring space. Do not recreate this identifier.'))

    async def delete(self, info, **arguments):
        if arguments.get('confirm') is not True:
            return dict(status='error', message='Deletion refused: confirm=True is required. This operation cannot be undone.')
        return await self._call(info, 'delete', arguments)

    async def _call(self, info, operation, arguments):
        from .auth_policy import RuntimeRefusal
        try:
            if operation == 'create':
                return await self._store_create(info, arguments)
            if operation == 'delete':
                return await self._store_delete(info, arguments)
            # Empty-target reservation (#1532) has no store transaction.
            raise ControlError('control_input')
        except (ControlError, RuntimeRefusal) as error:
            if str(error) in ('control_authority', 'auth_runtime_authority', 'auth_runtime_state'):
                return dict(status='error', code='access_denied', message='Current authority for this space operation is required')
            return self._partial(arguments.get('space_id'), error)
        except Exception:
            return self._partial(arguments.get('space_id'), ControlError('control_recovery_required'))

    async def _store_create(self, info, arguments):
        from .auth_policy import deny
        from ..auth.context import is_browser
        from .locks import get_lock_manager
        from .space import get_space_service, SPACE_ID_REGEX
        from .memory_id import reserved_space_error
        space_id = arguments.get('space_id')
        browser = is_browser(info)
        if browser:
            if not valid_space_slug(space_id):
                return _slug_error('space_slug_invalid', 'Use up to 64 lowercase letters, digits and single hyphens.')
            if reserved_space_error(space_id):
                return _slug_error('space_slug_unavailable', 'Choose another slug. Retired slugs stay reserved.')
        elif type(space_id) is not str or not SPACE_ID_REGEX.fullmatch(space_id) or reserved_space_error(space_id):
            raise ControlError('control_input')
        service, store = get_space_service(), self.runtime.authority
        policy = {key: arguments[key] for key in ('mid_file_threshold_bytes', 'mid_archive_enabled') if key in arguments}
        if not browser:
            if policy:
                deny()
            # The authenticated identity is checked against the retained token
            # in current() before this tenant-derived ID reaches any storage.
            space_id = _agent_space_id(info['tenant_id'], space_id)
        space_arguments = {key: value for key, value in arguments.items() if key not in policy}
        space_arguments['space_id'] = space_id
        def current(q):
            identity, _ = _space_creation_identity(q, info, self.runtime, self.runtime.clock())
            return identity, q.scoped(identity.tenant_id).get('spaces', (space_id,))
        def creator(q):
            identity, user = _space_creation_identity(q, info, self.runtime, self.runtime.clock())
            return _space_creator_reference(identity, user)
        store.read(None, current)
        prepared = await service.create(**space_arguments, _prepare_only=True)
        if prepared.get('status') != 'prepared':
            return prepared
        async with get_lock_manager().space_lifecycle(space_id):
            await self._mesh_guard(space_id)
            identity, row = store.read(None, current)
            if row is not None and row['status'] == 'active':
                if not browser:
                    from .auth_policy import store_managed_actions
                    oauth = getattr(self.runtime.native, 'oauth', None)
                    options = {} if oauth is None else dict(issuer=oauth.policy.issuer, audience=oauth.policy.resource)
                    allowed = store.read(None, lambda q: store_managed_actions(
                        q, info, self.runtime.clock(), space_id, {'read'}, **options))
                    if not allowed:
                        deny()
                return dict(status='already_exists', space_id=space_id, message='This space ID is already in use.')
            if row is not None and not browser:
                deny()
            if row is not None and row['status'] != 'retired':
                raise ControlError('control_conflict')
            if browser and store.read(None, lambda q: _slug_reserved(q, space_id)):
                return _slug_error('space_slug_unavailable', 'Choose another slug. Retired slugs stay reserved.')
            if await self.runtime.storage.list_objects(space_id + '/'):
                if not browser:
                    deny()
                raise ControlError('control_conflict')
            if browser:
                store_prepare_space(store, None, None, self.runtime.clock(), str(uuid4()), space_id, info=info, **policy)
            else:
                _agent_create_transition(self.runtime, info, space_id)
            identity, row = store.read(None, current)
            incarnation = row['created_at']
            permit = _StorePermit(self, info, space_id, incarnation)
            digest = sha256(encode(arguments)).hexdigest()
            origin = None if browser else {'origin': 'agent'}
            marker = await store_prepare_marker(permit.storage, space_id, incarnation, request_digest=digest,
                                                local_origin=origin)
            permit.marker_key, permit.marker_content = marker, await permit.storage.get(marker)
            # Read with the identity that admitted this creation, under the lifecycle lock.
            created_by = store.read(None, creator)
            result = await service.create(**space_arguments, _native=permit, _creator=created_by)
            if result.get('status') not in ('created', 'already_exists'):
                return result
            state, _ = await service.inspect_committed_state(permit.storage, space_id)
            meta = await permit.storage.get_json(space_id + '/_meta.json')
            if (state != 'committed' or meta.get('space_id') != space_id or not same_instant(meta.get('created_at'), incarnation)
                    or await permit.storage.get(marker) != permit.marker_content):
                raise ControlError('control_recovery_required')
            if browser:
                store_activate_space(store, None, None, self.runtime.clock(), str(uuid4()), space_id, incarnation, info=info)
            else:
                _agent_create_transition(self.runtime, info, space_id, incarnation=incarnation)
            return dict(result, status='created', space_id=space_id, space_created_at=incarnation)

    async def _store_delete(self, info, arguments):
        import json
        from .auth_policy import store_browser_identity, store_browser_operator, store_user_actions, deny
        from .locks import get_lock_manager
        from .space import get_space_service, SPACE_ID_REGEX
        space_id = arguments.get('space_id')
        if type(space_id) is not str or not SPACE_ID_REGEX.fullmatch(space_id) or arguments.get('unsafe_recovery'):
            raise ControlError('control_input')
        store, storage = self.runtime.authority, self.runtime.storage
        def current(q):
            identity = store_browser_identity(q, info, self.runtime.clock())
            if identity.tenant_id is None or not store_browser_operator(q, info, self.runtime.clock()):
                deny()
            scoped = q.scoped(identity.tenant_id)
            row = scoped.get('spaces', (space_id,))
            if row is None or row['kind'] != 'common' or row['status'] == 'active' and 'manage' not in store_user_actions(scoped, identity.principal_id, space_id):
                deny()
            return dict(row)
        row = store.read(None, current)
        async with get_lock_manager().space_lifecycle(space_id):
            row = store.read(None, current)
            await self._mesh_guard(space_id)
            incarnation = row['created_at']
            marker = f'{space_id}/_prepare/{incarnation}.json'
            objects = {item['Key'] for item in await storage.list_objects(space_id + '/')}
            if row['status'] == 'retired':
                # An explicit operator retirement cleans residue beneath the
                # retained tombstone. Recheck authority and incarnation before
                # each object; cross-process physical fencing remains #1735.
                from .auth_native import _store_human_transaction
                def record_cleanup(tx, session):
                    if current(tx) != row:
                        deny()
                def audit_cleanup(reason, details):
                    _store_human_transaction(store, None, None, self.runtime.clock(), str(uuid4()),
                        'space_retired_cleanup', 'space', space_id, record_cleanup, info=info,
                        detail=encode({'reason': reason, **details}).decode())
                if objects:
                    audit_cleanup('retired_prefix_cleanup_started', {'count': len(objects),
                        'object_digest': sha256(encode(sorted(objects))).hexdigest()})
                for key in sorted(objects, key=lambda k: (k == marker, k)):
                    if not key.startswith(space_id + '/') or store.read(None, current) != row:
                        raise ControlError('control_recovery_required')
                    await storage.delete(key)
                if await storage.list_objects(space_id + '/') or store.read(None, current) != row:
                    raise ControlError('control_recovery_required')
                audit_cleanup('retired_prefix_cleaned', {})
                return dict(status='deleted', space_id=space_id, files_deleted=len(objects), files_total=len(objects))
            if row['status'] == 'retiring' and not objects:
                store_finish_retire(store, None, None, self.runtime.clock(), str(uuid4()), space_id, incarnation, info=info)
                return dict(status='deleted', space_id=space_id, files_deleted=0, files_total=0)
            if row['status'] == 'active' and marker not in objects:
                meta = await storage.get_json(space_id + '/_meta.json')
                if (type(meta) is not dict or meta.get('space_id') != space_id or not same_instant(meta.get('created_at'), incarnation)
                        or any(k.startswith(space_id + '/_prepare/') for k in objects)
                        or store.read(None, current) != row):
                    raise ControlError('control_recovery_required')
                await storage.put_create_once(marker, encode({'space_id': space_id, 'created_at': incarnation}).decode())
                objects = {item['Key'] for item in await storage.list_objects(space_id + '/')}
            if marker not in objects or any(k.startswith(space_id + '/_prepare/') and k != marker for k in objects):
                raise ControlError('control_recovery_required')
            try:
                evidence = json.loads(await storage.get(marker))
            except (TypeError, ValueError):
                raise ControlError('control_recovery_required') from None
            if type(evidence) is not dict or evidence.get('space_id') != space_id or evidence.get('created_at') != incarnation:
                raise ControlError('control_recovery_required')
            meta_key = space_id + '/_meta.json'
            if meta_key in objects:
                meta = await storage.get_json(meta_key)
                if type(meta) is not dict or meta.get('space_id') != space_id or not same_instant(meta.get('created_at'), incarnation):
                    raise ControlError('control_recovery_required')
            elif row['status'] == 'active' or objects != {marker}:
                raise ControlError('control_recovery_required')
            if row['status'] == 'active':
                store_retire_space(store, None, None, self.runtime.clock(), str(uuid4()), space_id, incarnation, info=info)
            elif row['status'] != 'retiring':
                deny()
            permit = _StorePermit(self, info, space_id, incarnation, operation='delete')
            permit.marker_key = marker
            result = await get_space_service()._delete_locked(space_id, token_service=None, token_store=permit.token_store, _native=permit)
            if result.get('status') not in ('deleted', 'not_found'):
                return result
            remaining = {item['Key'] for item in await storage.list_objects(space_id + '/')}
            if remaining != {marker} or await storage.get(marker) != json.dumps(evidence, sort_keys=True, separators=(',', ':'), ensure_ascii=False):
                raise ControlError('control_recovery_required')
            await storage.delete(marker)
            if await storage.exists(marker):
                raise ControlError('control_recovery_required')
            store_finish_retire(store, None, None, self.runtime.clock(), str(uuid4()), space_id, incarnation, info=info)
            return dict(result, status='deleted', space_id=space_id)

    async def register_empty(self, info, *, space_id, description, rules='', display_name='', ontology='auto', ontology_yaml=None,
                             mid_file_threshold_bytes=None, mid_archive_enabled=None):
        """Reusable empty-target contract for #1532; no archive bytes are admitted.

        Returns created only after physical preparation, explicit creator grant
        and current-session ceiling are all committed by the existing B1 owner.
        """
        policy = {key: value for key, value in (
            ('mid_file_threshold_bytes', mid_file_threshold_bytes), ('mid_archive_enabled', mid_archive_enabled))
            if value is not None}
        return await self.create(info, space_id=space_id, description=description, rules=rules,
                                 display_name=display_name, ontology=ontology, ontology_yaml=ontology_yaml, **policy)

    async def reserve_empty(self, info, *, space_id, request_sha256):
        """Reserve a virgin target for a qualified server-owned producer.

        No marker or payload is written. Archive validation and physical effects
        belong to the producer; this is never an arbitrary browser write route.
        """
        return await self._call(info, 'reserve', dict(space_id=space_id, request_sha256=request_sha256))

    async def activate_empty(self, info, *, space_id, binding_id, request_sha256):
        """Commit access after producer verification and marker-last completion.

        Call after releasing the producer's lifecycle lock: this method takes
        lifecycle -> B1, the same order as ordinary common-space creation.
        """
        return await self._call(info, 'activate', dict(space_id=space_id,
            binding_id=binding_id, request_sha256=request_sha256))

    def check_empty_reservation(self, info, *, space_id, binding_id, request_sha256):
        """No empty-target reservation exists on the store (``reserve_empty`` refuses)."""
        raise ControlError('control_conflict')

    @staticmethod
    def _physical_refusals():
        from .auth_policy import RuntimeRefusal
        from .reservation_guard import SpaceReservedError, DirectLocalProvenanceError
        from .hivemind.models import CorruptedStateError
        return (ControlError, RuntimeRefusal, SpaceReservedError, DirectLocalProvenanceError, CorruptedStateError)

    @staticmethod
    def _partial(space, error):
        return dict(status='partial', space_id=space, recovery_required=True,
            code=str(error) if isinstance(error, ControlError) else 'control_conflict',
            message='The space lifecycle remains pending; access has not been activated.',
            recovery=dict(retry_safe=True,
                action='Verify current authority and Mesh state, then resume the same space lifecycle.'))

    async def _mesh_guard(self, space):
        from .hivemind import hive_status_label
        from .reservation_guard import assert_space_not_reserved, assert_direct_local_allowed
        try:
            if await hive_status_label(self.runtime.storage, space) not in ('local_only', 'not_a_space'):
                raise ControlError('control_conflict')
            await assert_space_not_reserved(space)
            await assert_direct_local_allowed(space)
        except self._physical_refusals():
            # A corrupt/reserved/shared space fails closed locally. It is not
            # evidence that the deployment's identity journal is uncertain.
            raise ControlError('control_conflict') from None

class _LocalStorePermit:
    """Recheck the admitted instance, epoch and lifecycle row at every write.

    ``create`` requires the ``preparing`` row; ``delete`` (#2223) the ``retiring`` one.
    """
    def __init__(self, owner, caller, tenant, space_id, incarnation, state, *, operation='create'):
        self.owner, self.caller, self.tenant, self.incarnation, self.state = owner, caller, tenant, incarnation, state
        self.operation = operation
        self.action = SimpleNamespace(space_id=space_id, user_id=caller.local_actor_id)
        self.storage = _StoreLifecycleStorage(self, owner.runtime.storage)
        self.marker_key = self.marker_content = None
        self.token_store = SimpleNamespace(tokens=[])

    def check(self, operation, space):
        from .local_mode import current_mode_state
        if operation != self.operation or space != self.action.space_id or current_mode_state() is not self.state:
            raise ControlError('control_authority')
        expected = 'preparing' if operation == 'create' else 'retiring'
        def validate(q):
            if ((q.auth_mode, q.auth_mode_epoch, q.instance_id, q.default_tenant_id) !=
                    ('off', self.state.epoch, self.state.origin_instance_id, self.tenant)):
                raise ControlError('control_authority')
            row = q.scoped(self.tenant).get('spaces', (space,))
            if (row is None or row['status'] != expected or row['kind'] != 'common'
                    or row['mesh_bound'] != 0 or row['created_at'] != self.incarnation):
                raise ControlError('control_conflict')
        self.owner.runtime.authority.read(None, validate)


class _StorePermit:
    """Bind each physical creation write to the current store incarnation."""
    def __init__(self, owner, info, space_id, incarnation, *, operation='create'):
        self.owner, self.info, self.incarnation, self.operation = owner, info, incarnation, operation
        self.action = SimpleNamespace(space_id=space_id, user_id=info.get('user_id', info.get('agent_id')))
        self.storage = _StoreLifecycleStorage(self, owner.runtime.storage)
        self.marker_key = self.marker_content = None
        self.token_store = SimpleNamespace(tokens=[])

    def check(self, operation, space):
        from .auth_policy import store_browser_identity, store_browser_operator, deny
        if operation != self.operation or space != self.action.space_id:
            deny()
        def validate(q):
            now = self.owner.runtime.clock()
            if operation == 'create':
                identity, _ = _space_creation_identity(q, self.info, self.owner.runtime, now)
            else:
                identity = store_browser_identity(q, self.info, now)
                if not store_browser_operator(q, self.info, now):
                    deny()
            row = q.scoped(identity.tenant_id).get('spaces', (space,)) if identity.tenant_id is not None else None
            if (row is None or row['status'] != ('preparing' if operation == 'create' else 'retiring') or row['created_at'] != self.incarnation):
                deny()
        self.owner.runtime.authority.read(None, validate)


class _ReconcilePermit:
    """Revalidate the exact retiring row and marker during system cleanup."""
    def __init__(self, owner, tenant, row, deployment, marker, content):
        self.owner, self.tenant, self.row = owner, tenant, row
        self.operation, self.marker_key, self.marker_content = 'delete', marker, content
        self.action = SimpleNamespace(space_id=row['space_id'], user_id=deployment)
        self.storage = _ReconcileStorage(self, owner.runtime.storage)
        self.token_store = SimpleNamespace(tokens=[])

    def check(self, operation, space):
        if operation != 'delete' or space != self.row['space_id']:
            raise ControlError('control_authority')
        current = self.owner.runtime.authority.read(self.tenant, lambda q: q.get('spaces', (space,)))
        if current is None or dict(current) != self.row:
            raise ControlError('control_conflict')


class _StoreLifecycleStorage:
    def __init__(self, permit, storage):
        self.permit, self.storage = permit, storage

    def __getattr__(self, name):
        return getattr(self.storage, name)

    def check(self, key):
        self.permit.check(self.permit.operation, self.permit.action.space_id)
        if not key.startswith(self.permit.action.space_id + '/'):
            raise ControlError('control_authority')

    async def put(self, key, content, **kwargs):
        # This check precedes the backend PUT, so it is not a cross-process
        # fence; durable physical fencing is owned by #1735/#1736.
        self.check(key)
        return await self.storage.put(key, content, **kwargs)

    async def put_json(self, key, data):
        self.check(key)
        return await self.storage.put_json(key, data)

    async def put_create_once(self, key, content, **kwargs):
        self.check(key)
        return await self.storage.put_create_once(key, content, **kwargs)

    async def delete(self, key):
        self.check(key)
        if key == self.permit.marker_key:
            raise ControlError('control_authority')
        return await self.storage.delete(key)

    async def list_objects(self, prefix):
        items = await self.storage.list_objects(prefix)
        return [item for item in items if self.permit.operation != 'delete' or item.get('Key') != self.permit.marker_key]


class _ReconcileStorage(_StoreLifecycleStorage):
    async def _marker(self):
        if await self.storage.get(self.permit.marker_key) != self.permit.marker_content:
            raise ControlError('control_recovery_required')

    async def put(self, key, content, **kwargs):
        await self._marker()
        return await super().put(key, content, **kwargs)

    async def put_json(self, key, data):
        await self._marker()
        return await super().put_json(key, data)

    async def delete(self, key):
        await self._marker()
        return await super().delete(key)
