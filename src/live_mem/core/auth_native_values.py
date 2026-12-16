"""Closed MID scope and LONG metadata values of the store adapters. No authority from mapping."""
from dataclasses import dataclass
from hivemind_identity.authority_values import ResourceCeilingValue
from hivemind_identity.values import canonical_uuid
from hivemind_identity._directory_validation import nested, sequence
from .control_errors import ControlError


@dataclass(frozen=True, slots=True, repr=False)
class NativeGrant:
    grant_id: str
    resource: ResourceCeilingValue

    def __post_init__(self):
        canonical_uuid(self.grant_id)
        nested(self.resource, (ResourceCeilingValue,))


def normalize_display_name(value, limit=256):
    """A person, agent, group, project or tenant name as people read it in lists, or None (#2759).

    Every name is shown beside people's names, so the same rule applies to all of them: NFC, trimmed,
    non-empty, at most ``limit`` characters when a limit is given, printable characters only (refuses
    bidirectional overrides, zero-width and other format characters) and no ``@`` once compatibility
    forms are folded, so an agent cannot read as an e-mail address with a fullwidth U+FF20.
    """
    from unicodedata import normalize

    if type(value) is not str:
        return None
    name = normalize('NFC', value.strip())
    if (not name or limit is not None and len(name) > limit or not name.isprintable()
            or '@' in normalize('NFKC', name)):
        return None
    return name


def scopes(value):
    sequence(value, lambda c: nested(c, (ResourceCeilingValue,)), 0, 128)
    keys = [(c.resource_kind, c.resource_id) for c in value]
    if len(set(keys)) != len(keys):
        raise ControlError('control_input')


def long_metadata_delta(before, after, space):
    """The existing metadata payload's closed LONG delta; never protocol truth."""
    if type(before) is not dict or type(after) is not dict or before.get('graph_memory') == after.get('graph_memory'):
        return False
    block = after.get('graph_memory')
    validate_long_graph_block(block, space)
    previous = before.get('graph_memory')
    if previous is not None and (type(previous) is not dict or any(
            previous.get(k) != block.get(k) for k in ('binding','url','token','memory_id','ontology'))):
        raise ControlError('control_input')
    return True


def validate_long_graph_block(block, space):
    """Closed binding plus existing derived push bookkeeping, never authority."""
    derived = {'bank_mirror', 'bank_version', 'commit_id', 'term', 'provenance', 'flagged', 'recorded_at'}
    from .models import GraphMemoryConfig, EMBEDDED_TOKEN_SENTINEL
    from .memory_id import derive_memory_id
    if (type(block) is not dict or set(block) - (set(GraphMemoryConfig.model_fields) | {'binding'} | derived)
            or block.get('binding') != 'embedded' or block.get('token') != EMBEDDED_TOKEN_SENTINEL
            or block.get('memory_id') != derive_memory_id(space) or 'secret_ref' in block
            or type(block.get('url')) is not str or not block['url']):
        raise ControlError('control_input')
    for key in ('bank_version', 'term'):
        if key in block and block[key] is not None and (type(block[key]) is not int or block[key] < 0):
            raise ControlError('control_input')
    if 'flagged' in block and type(block['flagged']) is not bool:
        raise ControlError('control_input')
    for key in ('commit_id', 'provenance', 'recorded_at'):
        if key in block and not (key == 'commit_id' and block[key] is None):
            if type(block[key]) is not str or not 1 <= len(block[key]) <= 1024:
                raise ControlError('control_input')
    if 'bank_mirror' in block and (type(block['bank_mirror']) is not list or any(
            type(name) is not str or not 1 <= len(name) <= 1024 for name in block['bank_mirror'])):
        raise ControlError('control_input')
    try:
        GraphMemoryConfig(**block)
    except ValueError:
        raise ControlError('control_input') from None


def _session_key(key, space):
    """Session metadata, rules, bank files and the closed initial Vault pin.

    Never SHORT (`live/`), the synthesis, consolidation journal or trash.
    """
    relative = key[len(space) + 1:] if key.startswith(space + '/') else ''
    import re
    return relative in ('_meta.json', '_rules.md') or bool(re.fullmatch(
        r'_mid_archive_bindings/mid_[0-9a-f]{40}\.json', relative)) or (
        relative.startswith('bank/') and relative.count('/') == 1)


def session_archive_pin(key, space, before, after):
    """A manager can only establish the derived empty-ontology shell's own pin."""
    import re
    match = re.fullmatch(re.escape(space) + r'/_mid_archive_bindings/(mid_[0-9a-f]{40})\.json', key)
    if match is None or type(after) is not dict or after.get('memory_id') != match[1]:
        raise ControlError('control_input')
    if (set(after) - {'memory_id', 'initial_preimage_id', 'remote_created_at'}
            or after.get('initial_preimage_id') != 'ontology_setup'
            or before is None and 'remote_created_at' in after
            or 'remote_created_at' in after and (type(after['remote_created_at']) is not str or not after['remote_created_at'])):
        raise ControlError('control_input')
    if before is not None and (type(before) is not dict
            or {k:v for k,v in before.items() if k != 'remote_created_at'} != {k:v for k,v in after.items() if k != 'remote_created_at'}
            or before.get('remote_created_at') and before['remote_created_at'] != after.get('remote_created_at')):
        raise ControlError('control_input')


def mid_scope(request, payload):
    """The closed key and selection scope of one agent MID effect on the store (#1731).

    A person's session or an automation never reaches this check: their store
    effects are scoped by ``auth_mid`` and ``auth_maintenance.maintenance_scope``.
    """
    scope = request.resource_scope
    from .auth_session_ticket import is_session_request
    from .auth_compaction_policy import PolicyMaintenanceTicketRequest
    from .auth_trash_retention import TrashRetentionTicketRequest
    if (type(request) in (PolicyMaintenanceTicketRequest, TrashRetentionTicketRequest)
            or is_session_request(request)):
        raise ControlError('control_input')
    if (len(scope) != 1 or scope[0].resource_kind != 'space' or request.worker_ref.kind != 'core'
            or scope[0].actions not in (('read', 'write'), ('manage', 'read', 'write'))
            or (payload.selected_agent != request.agent_id and 'manage' not in scope[0].actions)):
        raise ControlError('control_input')
    prefix = scope[0].resource_id + '/'
    if not payload.key.startswith(prefix):
        raise ControlError('control_input')
    relative = payload.key[len(prefix):]
    # #1259: the space rules are manage-only and never deleted through MID.
    if relative == '_rules.md' and ('manage' not in scope[0].actions or payload.operation != 'put'):
        raise ControlError('control_input')
    if relative not in ('_synthesis.md', '_meta.json', '_rules.md'):
        from .consolidation_journal import journal_key
        if journal_key(payload.key, scope[0].resource_id):
            # Historical records are create-only. Only the auxiliary pending
            # marker admits conditional retirement; history purge stays offline.
            if relative.startswith('journal/pending/') and payload.operation == 'delete':
                if payload.preimage is None or payload.if_match is None:
                    raise ControlError('control_input')
                return
            if payload.operation != 'put' or payload.preimage is not None or payload.if_match is not None:
                raise ControlError('control_input')
            return
        from .short_trash import trash_key
        if trash_key(payload.key, scope[0].resource_id):
            # #1211: an entry is created once, then only conditionally removed
            # (expiry) against its exact observed preimage; never replaced.
            if payload.operation == 'delete':
                if payload.preimage is None or payload.if_match is None:
                    raise ControlError('control_input')
                return
            if payload.operation != 'put' or payload.preimage is not None or payload.if_match is not None:
                raise ControlError('control_input')
            return
        parts = relative.split('/')
        if len(parts) != 2 or parts[0] not in ('bank', 'live') or not parts[1].endswith('.md') or parts[1].startswith('.'):
            raise ControlError('control_input')
        if parts[0] == 'live' and payload.operation != 'delete':
            raise ControlError('control_input')
    if payload.operation == 'delete' and relative == '_meta.json':
        raise ControlError('control_input')
