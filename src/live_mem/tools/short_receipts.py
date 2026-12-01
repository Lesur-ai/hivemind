"""Receipted SHORT write facade; not registered as MCP tools on the 1.7 line.

#2500: Hivemind 1.7.0 offers no receipted SHORT write. ``short_note_once`` and
``short_note_receipt`` are not registered, so no discovery profile, console
listing or call by exact name reaches them, and ``capability()`` answers
unavailable to every caller. The runtime-internal ``runtime.short_receipts``
service stays: it settles and lets consumers remove receipted notes written by
earlier builds. ``_run`` and ``_response`` keep the wire validation of the
retired tools for their re-qualification under EPIC #2499; nothing in the
1.7 server calls them.
"""

import json

from ..core import short_event as ev
from ..core.short_receipts import STABLE_CODES

_REASONS = {
    'pending': {'effect_unresolved', 'unsettled', 'effect_unconfirmed'},
    'recovery_required': {'corrupt', 'receipt_conflict', 'target_conflict', 'proof_unavailable', 'orphan_terminal'},
    'capacity_exceeded': {'agent', 'space', 'bytes', 'inventory', 'tickets', 'active_objects', 'active_bytes'},
    'receipt_unavailable': {'clock_regressed', 'unreadable', 'inventory', 'unrecognized_object',
                          'fence', 'space', 'write', 'delete', 'clock', 'native', 'internal'},
}
_OUTCOMES = {'committed', 'pending', 'not_admitted', 'rejected', 'expired', 'recovery_required'}
_BINDING = {'deployment_id', 'instance_id', 'space_id', 'incarnation_sha256', 'agent_id', 'association_revision'}

# The retired public tool names. Startup refuses to serve if any of them is
# registered (``exposure.validate_tool_exposure_registry``).
TOOL_NAMES = ('short_note_once', 'short_note_receipt')


def _refusal(code='receipt_unavailable'):
    return {'version': 1, 'status': 'error', 'code': code}


def _stamp(value):
    if type(value) is not str or ev.stamp_text(ev.milliseconds(value)) != value:
        raise ValueError('receipt_schema')


def _response(result, space_id, event_id, info):
    """Do not let partial, unbound or unexpected service data become wire proof."""
    if type(result) is not dict:
        raise ValueError('receipt_schema')
    if result.get('status') == 'error':
        code = result.get('code')
        if code not in STABLE_CODES or set(result) - {'status', 'code', 'reason', 'server_time'}:
            raise ValueError('receipt_schema')
        allowed = {'status', 'code'}
        state = code
    else:
        state = result.get('outcome')
        required = {'status', 'outcome', 'event_id', 'server_time', 'binding', 'request_sha256'}
        allowed = required | {'reason'}
        if state == 'committed':
            required |= {'note_id', 'committed_at', 'retention_until'}
            allowed |= required
        elif state == 'rejected':
            required.add('retention_until')
            allowed |= required
        if result.get('status') != 'ok' or state not in _OUTCOMES or not required <= set(result):
            raise ValueError('receipt_schema')
        if set(result) - allowed or result['event_id'] != event_id:
            raise ValueError('receipt_schema')
        binding = result['binding']
        if (type(binding) is not dict or set(binding) != _BINDING
                or binding['space_id'] != space_id or binding['agent_id'] != info.get('agent_id')
                or binding['association_revision'] != info.get('association_revision')
                or type(binding['association_revision']) is not int):
            raise ValueError('receipt_schema')
        for name in ('deployment_id', 'instance_id', 'agent_id'):
            if type(binding[name]) is not str or not ev.UUID_TEXT.fullmatch(binding[name]):
                raise ValueError('receipt_schema')
        digest = result['request_sha256']
        if (type(binding['incarnation_sha256']) is not str
                or not ev.HEX64.fullmatch(binding['incarnation_sha256'])
                or (digest is None and state in {'committed', 'pending', 'rejected'})
                or (digest is not None and (type(digest) is not str or not ev.HEX64.fullmatch(digest)))):
            raise ValueError('receipt_schema')
        if state == 'committed' and (type(result['note_id']) is not str
                                    or not ev.UUID_TEXT.fullmatch(result['note_id'])):
            raise ValueError('receipt_schema')
    if 'reason' in result and result['reason'] not in _REASONS.get(state, set()):
        raise ValueError('receipt_schema')
    for name in ('server_time', 'committed_at', 'retention_until'):
        if name in result:
            _stamp(result[name])
    # Validate serialization before the SDK can include an offending value in
    # an error. Only validated, bounded primitive fields leave this boundary.
    response = {'version': 1, **result}
    if len(json.dumps(response, ensure_ascii=False, allow_nan=False).encode('utf8')) > 4096:
        raise ValueError('receipt_schema')
    return response


def capability(info):
    """``system_about.capabilities.short_write_receipts`` on the 1.7 line (#2500).

    Unavailable to every caller, before any runtime, profile or identity read:
    the tools do not exist on this line, so a client following the documented
    check selects ``short_note``.
    """
    return {'version': 1, 'available': False}


async def _run(method, info, space_id, event_id, **payload):
    from ..core.auth_runtime import get_auth_runtime

    try:
        runtime = get_auth_runtime()
        if runtime is None:
            return _refusal('unsupported')
        result = await getattr(runtime.short_receipts, method)(info, space_id, event_id, **payload, wire=True)
        return _response(result, space_id, event_id, info)
    except Exception:
        # No exception text, traceback, content or credentials in diagnostics.
        # Cancellation remains a BaseException and retains native owned drains.
        return _refusal()
