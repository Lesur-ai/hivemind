"""ACCESS-6b (#2196): the operational settings an operator changes without a grant.

A deployment operator whose sign-in evidence is current changes exactly the
settings validated for #2196 on 2026-11-10, on a common space of the selected
tenant, without any grant on that space:

- ``mid_file_threshold_bytes``: a value, or ``None`` for the instance default;
- ``mid_archive_enabled``: ``False`` (opt out), or ``None`` for the instance
  policy. ``True`` is refused: a space can only opt out, so ``True`` would look
  like "force on" while acting exactly like ``None``;
- ``automatic_consolidation``: ``'stop'`` only, which revokes the current
  incarnation's consent. Enabling or retuning it stays with a user holding
  manage, read and write: the consent is the authority automatic MID writes run
  under, so it is content, not an operational setting.

Personal spaces are excluded entirely (the MID settings have no effect there and
the owner alone consented). Everything is read from and written to the authority
store; no object is ever read, so no SHORT, MID or LONG content can be reached.
The mutation, its hash-chained audit event and the command receipt commit in one
transaction (ADR-0037). The event names the setting family it changed
(``space_mid_policy_set`` or ``automatic_policy_stop``), the operator, the space
and the time; like other browser commands its detail is empty, because the
store's audit detail is a closed key list that this ticket does not extend
(EPIC #2188: no authority format change). The values live in the audited row.
"""
from hivemind_authority.protocol import canonical_utc

from .canonical_json import encode
from .control_errors import ControlError

MID_ACTION = 'space_mid_policy_set'
STOP_ACTION = 'automatic_policy_stop'
_MID = ('mid_file_threshold_bytes', 'mid_archive_enabled')
_CONSENT = 'automatic_consolidation'
_REQUEST_KEYS = frozenset({'space_id', 'space_created_at', 'expected', 'changes'})
_MAX_THRESHOLD = 2**53 - 1  # the creation-time bound (tools/space.py)


def _threshold(value):
    return value is None or type(value) is int and 1 <= value <= _MAX_THRESHOLD


def _same(left, right):
    # A bool is an int in Python: compare types too, so `1` never equals `True`.
    return type(left) is type(right) and left == right


def parse_request(request):
    """Validate the closed request shape before any store read."""
    from .space import SPACE_ID_REGEX

    def invalid():
        raise ControlError('control_input')
    if type(request) is not dict or set(request) != _REQUEST_KEYS:
        invalid()
    space_id, created_at = request['space_id'], request['space_created_at']
    expected, changes = request['expected'], request['changes']
    # The same grammar as space creation: the ID is an audit target, never free text.
    if (type(space_id) is not str or not SPACE_ID_REGEX.fullmatch(space_id) or type(created_at) is not str or not canonical_utc(created_at)
            or type(changes) is not dict or not changes or not set(changes) <= set(_MID) | {_CONSENT}
            or type(expected) is not dict or set(expected) != set(changes)):
        invalid()
    # One audit event per command, so one setting family per request.
    if _CONSENT in changes and len(changes) != 1:
        invalid()
    if 'mid_file_threshold_bytes' in changes and not (
            _threshold(changes['mid_file_threshold_bytes']) and _threshold(expected['mid_file_threshold_bytes'])):
        invalid()
    if 'mid_archive_enabled' in changes and not (
            # Identity, not equality: 0 and 0.0 equal False but are not a boolean.
            (changes['mid_archive_enabled'] is False or changes['mid_archive_enabled'] is None)
            and (expected['mid_archive_enabled'] is None or type(expected['mid_archive_enabled']) is bool)):
        invalid()
    if _CONSENT in changes:
        seen = expected[_CONSENT]
        # The consent generation the operator saw: every save creates a new one,
        # even with the same user and threshold (auth_automation.store_configure).
        if (changes[_CONSENT] != 'stop' or type(seen) is not dict or set(seen) != {'authorization_id'}
                or type(seen['authorization_id']) is not str or not seen['authorization_id']):
            invalid()
    # A change equal to the value the operator saw changes nothing: nothing to audit.
    if any(_same(changes[key], expected[key]) for key in _MID if key in changes):
        invalid()
    return space_id, created_at, expected, changes


def _current_mid(space):
    archive = space['mid_archive_enabled']
    return dict(mid_file_threshold_bytes=space['mid_file_threshold_bytes'],
                mid_archive_enabled=None if archive is None else bool(archive))


def store_operator_space_settings(store, cookie, csrf, now, event_id, request, *, retry_digest):
    """Apply one validated settings change for a current operator, grant-less."""
    from .auth_native import _store_human_transaction
    from .auth_policy import deny, store_current_operator_grant

    space_id, created_at, expected, changes = parse_request(request)
    # The receipt's public result is limited to the store's closed key list
    # (repository.validate_put): the caller already holds the values it sent.
    result = dict(status='committed', space_id=space_id)

    def change(tx, current):
        # The operator's own authority, re-read in the write transaction: a pending
        # operator sign-in, stale standard-profile evidence or a revoked grant is
        # refused here. No grant on the space is consulted (D3).
        operator = store_current_operator_grant(tx, current)
        if operator is None or operator['revoked_at'] is not None:
            deny()
        q = tx.scoped(current['tenant_id'])
        space = q.get('spaces', (space_id,))
        # Another tenant's space is invisible in this scope: refused like a missing one.
        if space is None or space['kind'] != 'common':
            deny()
        if (space['status'] != 'active' or space['retired_at'] is not None or space['created_at'] != created_at
                or space['mesh_bound'] or space['mesh_transition_id'] is not None):
            # Mesh-bound spaces ignore the MID overrides (mid_policy.mid_overrides).
            raise ControlError('control_conflict')
        current_mid = _current_mid(space)
        if any(not _same(current_mid[key], expected[key]) for key in _MID if key in changes):
            raise ControlError('control_conflict')
        if any(key in changes for key in _MID):
            values = {key: changes[key] for key in _MID if key in changes}
            if 'mid_archive_enabled' in values and values['mid_archive_enabled'] is not None:
                values['mid_archive_enabled'] = int(values['mid_archive_enabled'])
            q.put('spaces', dict(space) | values)
        if _CONSENT in changes:
            consent = q.get('consolidation_consents', (current['tenant_id'], space_id, created_at))
            seen = expected[_CONSENT]
            if (consent is None or consent['revoked_at'] is not None
                    or consent['authorization_id'] != seen['authorization_id']):
                raise ControlError('control_conflict')
            # The same revocation as space retirement and user removal: only
            # revoked_at changes, so the consent's authorization stays immutable.
            q.put('consolidation_consents', dict(consent) | {'revoked_at': now})
        return result

    action = STOP_ACTION if _CONSENT in changes else MID_ACTION
    return _store_human_transaction(store, cookie, csrf, now, event_id, action, 'space', space_id, change,
                                    retry=(retry_digest, lambda value: encode(value).decode('utf8')))
