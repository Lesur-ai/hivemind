"""Automatic-consolidation consent on the authority store.

The consent row is durable consent, not a cached browser identity. Every
maintenance effect resolves its user's current grants and lifecycle again.
"""
from uuid import uuid4

from .auth_automation_values import AutomaticIdentity
from .control_errors import ControlError, _AutomaticCapacityRefused as AutomaticCapacityRefused  # noqa: F401  (re-exported)

REQUIRED_ACTIONS = ('manage', 'read', 'write')
PERSONAL_DEFAULT = 'personal_automatic_policy_default'


def store_policy_rows(snapshot, space):
    """Read one store consent only when its space incarnation is unambiguous."""
    spaces = [row for row in snapshot.tables['spaces'] if row['space_id'] == space]
    if len(spaces) != 1:
        return None, None
    current = spaces[0]
    rows = [row for row in snapshot.tables['consolidation_consents']
            if row['tenant_id'] == current['tenant_id'] and row['space_id'] == space
            and row['space_incarnation'] == current['created_at']]
    return current, rows[0] if len(rows) == 1 else None


def store_capacity(identity, *, required=0, runs_used=0, personal=False):
    """Size the server-planned packet; current consent/grants remain authority.

    Store effects do not retain legacy fence tickets. Notes and journal batches
    determine consolidation work; compaction supplies its actual inventory cost.
    """
    if type(required) is not int or required < 0:
        raise ControlError('control_input')
    ceiling = required
    return dict(capacity_model='store_effect_budget', budget_units=ceiling,
        available_units=ceiling, required_units=required, runs_used=runs_used,
        runs_limit=None if personal else AUTOMATIC_RUN_QUOTA,
        bank_effects_per_batch=AUTOMATIC_BANK_EFFECTS)


def identity_of(row):
    return AutomaticIdentity(row.user_id, row.authorization_id, row.space_id, row.space_created_at)


def _consent_row(space, user_id, threshold, now):
    return dict(tenant_id=space['tenant_id'], space_id=space['space_id'],
                space_incarnation=space['created_at'], user_id=user_id,
                authorization_id=str(uuid4()), threshold=threshold, granted_at=now, revoked_at=None)


def personal_default_candidate(q, space):
    from .auth_policy import store_user_actions

    tenant_id, space_id, owner = (space[key] for key in ('tenant_id', 'space_id', 'owner_user_id'))
    return (space['kind'] == 'personal' and space['status'] == 'active'
            and space['retired_at'] is None and not space['mesh_bound'] and space['mesh_transition_id'] is None
            and q.get('consolidation_consents', (tenant_id, space_id, space['created_at'])) is None
            and q.get('tenant_members', (tenant_id, owner)) is not None
            and set(REQUIRED_ACTIONS) <= store_user_actions(q, owner, space_id))


def store_personal_default(q, space, now):
    """Add the inherited policy inside an audited activation or adoption."""
    if not personal_default_candidate(q, space):
        raise ControlError('control_conflict')
    q.put('consolidation_consents', _consent_row(space, space['owner_user_id'], None, now))


async def configure(runtime, info, space, created_at, threshold):
    """Called under AutoConsolidationService's existing per-space admission lock."""
    if getattr(runtime, 'authority', None) is None:
        raise ControlError('control_authority')
    return store_configure(runtime.authority, info, space, created_at, threshold, runtime.clock())


def store_configure(store, info, space, created_at, threshold, now):
    """Persist consent against the live session, space incarnation and rights."""
    from types import SimpleNamespace
    from hivemind_authority.protocol import canonical_utc
    from .auth_native import _store_human_transaction
    from .auth_policy import deny, store_user_actions
    if (type(info) is not dict or info.get('mode') != 'browser'
            or any(type(info.get(key)) is not str for key in ('tenant_id', 'user_id', 'session_id'))
            or type(space) is not str or not canonical_utc(created_at) or created_at is None
            or not canonical_utc(now) or now is None
            or threshold != 'default' and (type(threshold) is not int or threshold < 0)):
        deny()
    tenant_id, user_id = (info[key] for key in ('tenant_id', 'user_id'))
    def apply(instance, session):
        q = instance.scoped(session['tenant_id'])
        target = q.get('spaces', (space,))
        if (session['tenant_id'] != tenant_id or session['user_id'] != user_id
                or target is None or target['status'] != 'active' or target['retired_at'] is not None or target['created_at'] != created_at
                or not set(REQUIRED_ACTIONS) <= store_user_actions(q, user_id, space)):
            deny()
        previous = q.get('consolidation_consents', (tenant_id, space, created_at))
        row = _consent_row(target, user_id, None if threshold == 'default' else threshold, now)
        q.put('consolidation_consents', row, expected_authorization_id=None if previous is None else previous['authorization_id'])
        return SimpleNamespace(**row, space_created_at=created_at)

    return _store_human_transaction(store, None, None, now, str(uuid4()), 'automatic_policy_configure',
                                    'space', space, apply, info=dict(info, type='auth17'))


def store_ticket_rights(store, tenant_id, identity, *, default_threshold):
    """Revalidate durable consent and its user's current rights for a worker."""
    from types import SimpleNamespace
    from .auth_policy import deny, store_user_actions
    if (type(tenant_id) is not str or type(default_threshold) is not int or default_threshold < 0
            or any(type(getattr(identity, key, None)) is not str
                   for key in ('user_id', 'authorization_id', 'space_id', 'space_created_at'))):
        deny()

    def read(instance):
        tenant = instance.get('tenants', (tenant_id,))
        if tenant is None or tenant['status'] != 'active':
            deny()
        q = instance.scoped(tenant_id)
        space = q.get('spaces', (identity.space_id,))
        row = q.get('consolidation_consents', (tenant_id, identity.space_id, identity.space_created_at))
        if (space is None or space['status'] != 'active' or space['retired_at'] is not None or space['created_at'] != identity.space_created_at
                or row is None or row['revoked_at'] is not None or row['user_id'] != identity.user_id
                or row['authorization_id'] != identity.authorization_id
                or (default_threshold if row['threshold'] is None else row['threshold']) == 0
                or not set(REQUIRED_ACTIONS) <= store_user_actions(q, identity.user_id, identity.space_id)):
            deny()
        return SimpleNamespace(**dict(row), space_created_at=row['space_incarnation'])

    return store.read(None, read)


# Current consent quota and per-batch mutation bound remain independent of
# packet sizing; a dynamic resource estimate never grants extra authority.
AUTOMATIC_RUN_QUOTA = 3
AUTOMATIC_BANK_EFFECTS = 8
AUTOMATIC_RESULT_TICKETS = 2


def consolidation_cost(notes, batches):
    # Source trash/delete, journal, bounded bank+cleanup, synthesis, metadata
    # and begin/result/clear. A failed/uncertain job never gets free tickets.
    return 2 * notes + (5 + AUTOMATIC_BANK_EFFECTS + 1) * batches + 4


def capacity_allows(observation, *, starting=True):
    required = observation.get('required_units', observation.get('required_tickets'))
    available = observation.get('available_units', observation.get('available_tickets'))
    limit = observation['runs_limit']
    return (required <= available
            and (not starting or limit is None or observation['runs_used'] < limit))
