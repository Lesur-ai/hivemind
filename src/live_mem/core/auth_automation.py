"""A space's automatic consolidation setting on the authority store (#3721).

Automatic consolidation follows the instance policy: the deployment runs it under
``PolicyMaintenanceIdentity`` (``auth_compaction_policy``), with no consent and no
user right. A space may override the instance threshold: a row of
``space_auto_consolidation`` holds ``0`` (disabled) or ``N`` (threshold) for the
space's current incarnation; no row inherits ``AUTO_CONSOLIDATION_THRESHOLD``.

A user holding manage, read and write sets or removes the override from a browser
session; a deployment operator can only stop (``auth_operator_settings``). The
override is a setting, not an authorization: it names no user, and removing the
user who set it changes nothing.
"""
from uuid import uuid4

from .control_errors import ControlError, _AutomaticCapacityRefused as AutomaticCapacityRefused  # noqa: F401  (re-exported)

REQUIRED_ACTIONS = ('manage', 'read', 'write')
CONFIGURE_ACTION = 'automatic_policy_configure'
MAX_THRESHOLD = 2**53 - 1  # repository.AUTO_CONSOLIDATION_MAX_THRESHOLD


def instance_threshold(settings=None):
    """The instance-wide automatic consolidation threshold: the one place it is read (#3721).

    Every computation of an effective threshold (admission, producer, status, Portal) calls this.
    It reads ``AUTO_CONSOLIDATION_THRESHOLD``; #2807 moves the instance value into the authority
    store and changes only this function. ``settings`` lets a caller pass the settings object it
    already holds.
    """
    if settings is None:
        from ..config import get_settings
        settings = get_settings()
    return settings.auto_consolidation_threshold


def store_policy(snapshot, space):
    """The current space row and its override, only when the space is unambiguous."""
    spaces = [row for row in snapshot.tables['spaces'] if row['space_id'] == space]
    if len(spaces) != 1:
        return None, None
    current = spaces[0]
    rows = [row for row in snapshot.tables['space_auto_consolidation']
            if row['tenant_id'] == current['tenant_id'] and row['space_id'] == space
            and row['space_incarnation'] == current['created_at']]
    return current, rows[0] if len(rows) == 1 else None


def store_capacity(*, required=0):
    """Size the server-planned packet; the instance policy remains the authority.

    Notes and journal batches determine consolidation work; compaction supplies
    its actual inventory cost. There is no run quota (#3721).
    """
    if type(required) is not int or required < 0:
        raise ControlError('control_input')
    return dict(capacity_model='store_effect_budget', budget_units=required,
        available_units=required, required_units=required)


def _override_row(space, threshold, now):
    return dict(tenant_id=space['tenant_id'], space_id=space['space_id'],
                space_incarnation=space['created_at'], threshold=threshold, updated_at=now)


async def configure(runtime, info, space, created_at, threshold):
    """Called under AutoConsolidationService's existing per-space admission lock."""
    if getattr(runtime, 'authority', None) is None:
        raise ControlError('control_authority')
    return store_configure(runtime.authority, info, space, created_at, threshold, runtime.clock())


def store_configure(store, info, space, created_at, threshold, now):
    """Set (``N``, ``0``) or remove (``default``) the override, for the live session's manager."""
    from types import SimpleNamespace
    from hivemind_authority.protocol import canonical_utc
    from .auth_native import _store_human_transaction
    from .auth_policy import deny, store_user_actions
    if (type(info) is not dict or info.get('mode') != 'browser'
            or any(type(info.get(key)) is not str for key in ('tenant_id', 'user_id', 'session_id'))
            or type(space) is not str or not canonical_utc(created_at) or created_at is None
            or not canonical_utc(now) or now is None
            or threshold != 'default' and (type(threshold) is not int or not 0 <= threshold <= MAX_THRESHOLD)):
        deny()
    tenant_id, user_id = (info[key] for key in ('tenant_id', 'user_id'))

    def apply(instance, session):
        q = instance.scoped(session['tenant_id'])
        target = q.get('spaces', (space,))
        if (session['tenant_id'] != tenant_id or session['user_id'] != user_id
                or target is None or target['status'] != 'active' or target['retired_at'] is not None
                or target['created_at'] != created_at
                or not set(REQUIRED_ACTIONS) <= store_user_actions(q, user_id, space)):
            deny()
        previous = q.get('space_auto_consolidation', (tenant_id, space))
        if threshold == 'default':
            if previous is not None:
                q.delete('space_auto_consolidation', (tenant_id, space))
            return SimpleNamespace(threshold=None, space_created_at=created_at)
        q.put('space_auto_consolidation', _override_row(target, threshold, now))
        return SimpleNamespace(threshold=threshold, space_created_at=created_at)

    return _store_human_transaction(store, None, None, now, str(uuid4()), CONFIGURE_ACTION,
                                    'space', space, apply, info=dict(info, type='auth17'))


# #3721: no automatic-only bound on bank effects per batch remains (« toutes les
# limites du même genre qui peuvent bloquer le produit sautent »): an automatic
# run follows the manual path, each bank effect admitted, journaled and audited.
# #3721: a failed automatic run with a known outcome is retried after one hour.
# Sixty times the default cooldown: a failing space never retries faster than a
# healthy one consolidates, and a persistent failure costs at most 24 attempts a
# day per space. No setting: the bound is part of the policy.
AUTOMATIC_RETRY_DELAY_SECONDS = 3600


def consolidation_cost(notes, batches):
    # The displayed planning estimate (effect units): source trash/delete,
    # journal, a typical bank write and cleanup set, synthesis, metadata and
    # begin/result/clear. It sizes the preview; it never refuses a run.
    return 2 * notes + 14 * batches + 4
