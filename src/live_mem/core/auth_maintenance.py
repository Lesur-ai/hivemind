"""Purpose-bound human maintenance through the store MID commit path.

These values grant nothing. They close the additional key/effect shapes needed
by the existing maintenance workers; ordinary session MID writes stay narrow.
"""
from live_mem.auth.context import read_authority
from dataclasses import dataclass

from .control_errors import ControlError
from .auth_session_ticket import SessionIdentity

PURPOSES = ('consolidate', 'compact', 'repair', 'archive-retry', 'trash-restore')
# #3759: only the system retention pass (``auth_trash_retention``) holds this purpose;
# no person or agent identity can carry it.
SYSTEM_PURPOSES = ('trash-retention',)
TOOLS = {'mid_consolidate': 'consolidate', 'bank_consolidate': 'consolidate',
         'bank_compact': 'compact', 'bank_repair': 'repair',
         'mid_archive_retry': 'archive-retry', 'short_trash_restore': 'trash-restore'}


@dataclass(frozen=True, slots=True, repr=False)
class MaintenanceIdentity(SessionIdentity):
    purpose: str

    def __post_init__(self):
        SessionIdentity.__post_init__(self)
        if self.level != 'manage' or self.purpose not in PURPOSES:
            raise ControlError('control_input')

    @classmethod
    def of(cls, info, purpose):
        return cls(info.get('user_id'), info.get('session_id'), info.get('binding_id'), 'manage', purpose)


def maintenance_scope(request, payload):
    """Closed persisted scope, checked on admission, decode and replay."""
    try:
        return _maintenance_scope(request, payload)
    except (ValueError, KeyError, TypeError):
        raise ControlError('control_input') from None


def _archive_retry_preimage(text, space, key):
    """Accept the capture's native clock without relaxing other JSON scalars."""
    import json
    from hivemind_identity.strict_json import _decode_registry_document, _pairs, _scan_depth, _unsupported_scalar
    from .mid_archive import validate_record

    # Check the original text before duplicate members can be lost. Capture
    # validation accepts only a finite, nonnegative next_attempt_at.
    _scan_depth(text)
    record = validate_record(json.loads(text, object_pairs_hook=_pairs,
                                       parse_constant=_unsupported_scalar), space, key)
    # Only this clock differs from the registry scalar policy. Keep all other
    # fields (including unknown/nested ones) strict, without mutating the record.
    _decode_registry_document(json.dumps(dict(record, next_attempt_at=0), allow_nan=False).encode())
    return record


def _maintenance_scope(request, payload):
    from .auth_session_ticket import is_session_request
    from .consolidation_journal import journal_key
    from .short_trash import trash_key, validate, entry_id
    from .mid_archive import pending_prefix, validate_record
    from hivemind_identity.strict_json import _decode_registry_document
    from .auth_compaction_policy import POLICY_PURPOSES, PolicyMaintenanceTicketRequest
    from .auth_trash_retention import TrashRetentionTicketRequest
    # #3759: the retention request and its purpose bind each other, both ways.
    retention = type(request) is TrashRetentionTicketRequest
    if retention != (payload.maintenance_purpose == 'trash-retention'):
        raise ControlError('control_input')
    if retention and (request.maintenance_purpose != payload.maintenance_purpose or payload.selected_agent != ''):
        raise ControlError('control_input')
    # #2287, #3721: the instance policy consolidates and compacts; every other purpose stays closed to it.
    policy = type(request) is PolicyMaintenanceTicketRequest
    if policy and (request.maintenance_purpose != payload.maintenance_purpose or payload.selected_agent != ''
                   or payload.maintenance_purpose not in POLICY_PURPOSES):
        raise ControlError('control_input')
    scope = request.resource_scope
    if (not (policy or retention or is_session_request(request)) or len(scope) != 1 or scope[0].resource_kind != 'space'
            or scope[0].actions != ('manage', 'read', 'write') or request.worker_ref.kind != 'core'):
        raise ControlError('control_input')
    space = scope[0].resource_id
    key, op, purpose = payload.key, payload.operation, payload.maintenance_purpose
    if not key.startswith(space + '/') or '..' in key.split('/'):
        raise ControlError('control_input')
    relative = key[len(space) + 1:]
    bank = relative.startswith('bank/') and not any(p in ('', '.', '..') or p.startswith('.') for p in relative.split('/'))
    markdown_bank = bank and relative.endswith('.md')
    live = relative.startswith('live/') and relative.count('/') == 1 and relative.endswith('.md') and not relative[5:].startswith('.')
    journal = journal_key(key, space)
    trash = trash_key(key, space)
    if purpose == 'consolidate':
        allowed = markdown_bank or relative in ('_synthesis.md', '_meta.json', '_auto_consolidation.json') or journal or trash or live and op == 'delete'
    elif purpose == 'compact':
        allowed = markdown_bank and op == 'put' or key.startswith(pending_prefix(space)) and op == 'put' and payload.preimage is None
        if allowed and not markdown_bank:
            validate_record(_decode_registry_document(payload.content.encode()), space, key)
    elif purpose == 'repair':
        allowed = bank
    elif purpose == 'archive-retry':
        allowed = key.startswith(pending_prefix(space)) and op == 'put' and payload.preimage is not None
        if allowed:
            before = _archive_retry_preimage(payload.preimage, space, key)
            after = validate_record(_decode_registry_document(payload.content.encode()), space, key)
            expected = dict(before, error=None, failures=0, invalid_output_failures=0, rejection_reason=None, next_attempt_at=0)
            allowed = after == expected
    elif purpose == 'trash-retention':
        # Delete exactly one stored entry that validates for its own key.
        allowed = trash and op == 'delete' and payload.preimage is not None
        if allowed:
            validate(payload.preimage, space, key.rsplit('/', 1)[-1][:-5])
    else:  # restore: original content only, never a human-authored note
        allowed = journal and relative.startswith('journal/pending/') and op == 'delete'
        if live and op == 'put' or trash and op == 'delete':
            if payload.trash_entry is None:
                raise ControlError('control_input')
            if trash:
                identifier = key.rsplit('/', 1)[-1][:-5]
            else:
                identifier = entry_id(key, payload.content)
            document = validate(payload.trash_entry, space, identifier)
            if live:
                allowed = (document['source_key'] == key and document['content'] == payload.content
                           and payload.preimage is None)
            else:
                allowed = payload.preimage == payload.trash_entry
    if relative == '_auto_consolidation.json':
        from .mid_automation import validate_control_record
        if purpose != 'consolidate' or op != 'put':
            raise ControlError('control_input')
        validate_control_record(_decode_registry_document(payload.content.encode()))
        if payload.preimage is not None:
            before = validate_control_record(_decode_registry_document(payload.preimage.encode()))
            after = validate_control_record(_decode_registry_document(payload.content.encode()))
            if before['space_created_at'] != after['space_created_at']:
                raise ControlError('control_input')
    if not allowed or purpose != 'trash-restore' and payload.trash_entry is not None:
        raise ControlError('control_input')
    if journal:
        # Immutable history creates once; only auxiliary pending markers retire.
        if not (op == 'delete' and relative.startswith('journal/pending/') and payload.preimage is not None
                or op == 'put' and payload.preimage is None):
            raise ControlError('control_input')
    if trash and purpose == 'consolidate' and op == 'put' and payload.preimage is not None:
        raise ControlError('control_input')


# One call's identity, never an authority cache. Workers carry their own value.
from contextvars import ContextVar
current_maintenance = ContextVar('session_maintenance', default=None)


async def call(handler, name, space, args, kwargs):
    from ..auth.context import ACCESS_DENIED, _managed_commit, get_effective_token_info, managed_actions
    from .auth_runtime import get_auth_runtime
    info, runtime = get_effective_token_info(), get_auth_runtime()
    if type(space) is not str or not {'manage', 'read', 'write'} <= (await read_authority(managed_actions, info, space)):
        return {'status': 'error', 'code': ACCESS_DENIED, 'message': 'Space manage permission is required.'}
    if (runtime is None or getattr(runtime, 'authority', None) is None
            or not (runtime.state == 'ready' and runtime.native_route_ready)):
        reason = getattr(runtime, 'storage_delete_reason', None) or 'storage_qualification_pending'
        return {'status': 'error', 'code': 'auth17_commit_unqualified',
                'message': 'Memory maintenance is unavailable: ' + reason}
    identity = MaintenanceIdentity.of(info, TOOLS[name])
    try:
        await runtime.mid.authorize(identity, space, '')
    except ControlError as error:
        return {'status': 'error', 'code': str(error), 'message': 'Memory maintenance authority could not be verified.'}
    token = current_maintenance.set(identity)
    # Consolidation owns its explicit worker identity; it must not inherit a writer.
    scope = _managed_commit.set((space, 'manage')) if identity.purpose != 'consolidate' else None
    try:
        if identity.purpose == 'archive-retry':
            # Prove the browser's read on the pinned Graph job. MID writes
            # still require the existing maintenance identity and commit ticket.
            from ..auth.context import graph_session_caller_scope
            with graph_session_caller_scope(dict(session_id=identity.session_id, user_id=identity.user_id,
                                                  binding_id=identity.binding_id, space_id=space)):
                return await handler(*args, **kwargs)
        return await handler(*args, **kwargs)
    finally:
        if scope is not None:
            _managed_commit.reset(scope)
        current_maintenance.reset(token)
