"""PUB-1 (#714): closed publication values, transition table and canonical hashing.

Pure and free of I/O. A publication is one durable workflow record that binds
an immutable snapshot (payload hash + revision) and a destination to the
human source-owner confirmation, the submission and the target authorization.
Every binding names ``(revision, payload_sha256, destination)``; changing any
of the three can never leave a stale confirmation in force.

The record never carries authority by itself: callers revalidate the current
registry before each transition (``publication.py``). Unknown keys, states or
actions fail closed with a fixed refusal code.
"""
from __future__ import annotations

import json
import re
from hashlib import sha256

VERSION = 1

STATES = ('draft', 'source_confirmed', 'submitted', 'approved', 'rejected', 'cancelled',
          'applying', 'completed', 'recovery_required')
TERMINAL = frozenset({'rejected', 'cancelled', 'completed'})
# States in which the destination's reviewers may read the submitted snapshot.
TARGET_VISIBLE = frozenset({'submitted', 'approved', 'rejected', 'applying', 'completed', 'recovery_required'})
PRE_COMMIT = ('draft', 'source_confirmed', 'submitted', 'approved')

ITEM_KINDS = ('note', 'passage', 'document')
MODES = ('approval', 'direct')
AUTHORIZATION_KINDS = ('manager_approval', 'direct_policy')

MAX_ITEMS = 50
MAX_ITEM_BYTES = 65536
MAX_PAYLOAD_BYTES = 262144  # responses stay below the 512 KiB response cap.
MAX_PROPOSERS = 64
MAX_HISTORY = 200
# History capacity is reserved so that no valid record can be trapped (F4): edits stop first, then the
# steps toward application, then the applier's retry loop (``begin_apply`` keeps room for one ``recover``
# and one ``reconcile``); withdrawal, rejection and the settling steps use the whole bound. After the last
# allowed edit a record holds at most 192 entries, so approval is reached by 196, ``applying`` by 198
# (``complete`` fits, or ``recover`` then ``reconcile``) and ``recovery_required`` by 199 (``reconcile`` fits).
EDIT_RESERVE = 8
PROGRESS_RESERVE = 2
ACTION_RESERVE = {'revise': EDIT_RESERVE, 'begin_apply': 2,
                  'cancel': 0, 'reject': 0, 'recover': 0, 'complete': 0, 'reconcile': 0, 'release': 0}
MAX_REASON = 500
MAX_LABEL = 200

_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
_SPACE = re.compile(r'^[A-Za-z0-9_-]{1,64}$')
_HEX = re.compile(r'^[0-9a-f]{64}$')
_STAMP = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?Z$')
_FILE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._ -]{0,254}$')

REFUSALS = {
    'publication_input': 'The publication request is invalid.',
    'publication_not_found': 'The publication was not found.',
    'publication_authority': 'The caller has no current authority for this publication step.',
    'publication_destination': 'The destination is not available for publication.',
    'publication_state': 'The publication state does not allow this step.',
    'publication_withdrawal_pending': 'The withdrawal was recorded for the applier; its application status decides the outcome.',
    'publication_stale': 'The publication changed; review the current snapshot and retry.',
    'publication_capacity': 'The publication exceeds a bounded limit.',
    'publication_unavailable': 'Publication is unavailable on this deployment.',
    'publication_recovery_required': 'The publication record is unsafe and needs operator recovery.',
}


class PublicationRefusal(Exception):
    """Fixed-code refusal; the message never carries content, identifiers or backend text."""

    def __init__(self, code):
        if code not in REFUSALS:
            code = 'publication_unavailable'
        super().__init__(code)
        self.code = code

    @property
    def public(self):
        return {'status': 'error', 'error': self.code, 'message': REFUSALS[self.code]}


def refuse(code):
    raise PublicationRefusal(code)


# ── validators ────────────────────────────────────────────────────────────────

def uuid(value, code='publication_input'):
    if type(value) is not str or not _UUID.match(value):
        refuse(code)
    return value


def space_id(value, code='publication_input'):
    if type(value) is not str or not _SPACE.match(value):
        refuse(code)
    return value


def sha(value):
    if type(value) is not str or not _HEX.match(value):
        refuse('publication_input')
    return value


def stamp(value):
    if type(value) is not str or not _STAMP.match(value):
        refuse('publication_input')
    return value


def text(value, limit, *, empty=False):
    """Content is data: any character but NUL is carried; display escapes it."""
    if type(value) is not str or len(value) > limit or (not empty and not value.strip()) or '\x00' in value:
        refuse('publication_input')
    return value


def label(value, limit=MAX_LABEL, *, empty=False):
    value = text(value, limit, empty=empty)
    if any(c in value for c in '\r\n\t'):
        refuse('publication_input')
    return value


def integer(value, low, high=2**31):
    if type(value) is not int or isinstance(value, bool) or not low <= value <= high:
        refuse('publication_input')
    return value


def closed(raw, keys, optional=()):
    if type(raw) is not dict or not set(keys) <= set(raw) or not set(raw) <= set(keys) | set(optional):
        refuse('publication_input')
    return raw


def filename(value):
    if type(value) is not str or not _FILE.match(value) or '..' in value or value.endswith(' '):
        refuse('publication_input')
    return value


def principal(raw):
    closed(raw, ('kind', 'id'))
    if raw['kind'] not in ('user', 'agent', 'group'):
        refuse('publication_input')
    return {'kind': raw['kind'], 'id': uuid(raw['id'])}


# ── canonical form and snapshot ───────────────────────────────────────────────

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf-8')


def text_hash(value):
    return sha256(value.encode('utf-8')).hexdigest()


def normalize_item(raw):
    """One closed snapshot item; ``locator`` is private to the source side."""
    closed(raw, ('kind', 'label', 'text', 'origin', 'locator'))
    kind = raw['kind']
    if kind not in ITEM_KINDS:
        refuse('publication_input')
    body = text(raw['text'], MAX_PAYLOAD_BYTES)
    size = len(body.encode('utf-8'))
    if size > (MAX_PAYLOAD_BYTES if kind == 'document' else MAX_ITEM_BYTES):
        refuse('publication_capacity')
    origin = closed(raw['origin'], (), ('agent_id', 'agent_label', 'created_at'))
    clean_origin = {}
    if origin.get('agent_id') is not None:
        clean_origin['agent_id'] = uuid(origin['agent_id'])
    if origin.get('agent_label') is not None:
        clean_origin['agent_label'] = label(origin['agent_label'], empty=True)
    if origin.get('created_at') is not None:
        clean_origin['created_at'] = stamp(origin['created_at'])  # the applier's parser requires this exact UTC form
    locator = raw['locator']
    if kind == 'note':
        closed(locator, ('filename',))
        locator = {'filename': filename(locator['filename'])}
    elif kind == 'passage':
        closed(locator, ('file', 'start_line', 'end_line'))
        start, end = integer(locator['start_line'], 1, 1_000_000), integer(locator['end_line'], 1, 1_000_000)
        if end < start:
            refuse('publication_input')
        locator = {'file': filename(locator['file']), 'start_line': start, 'end_line': end}
    else:
        closed(locator, ('document_id',))
        locator = {'document_id': label(locator['document_id'], 128)}
    return {'kind': kind, 'label': label(raw['label']), 'text': body,
            'text_sha256': text_hash(body), 'size': size, 'origin': clean_origin, 'locator': locator}


SAFE_FIELDS = ('kind', 'label', 'text', 'text_sha256', 'size', 'origin')


def _safe(items):
    """The fields a destination may ever see; locators stay on the source side."""
    return [{k: i[k] for k in SAFE_FIELDS} for i in items]


def payload_hash(items):
    """Hash of the disclosed payload only, recomputable from the approved-revision document."""
    return sha256(canonical({'version': VERSION, 'items': _safe(items)})).hexdigest()


def build_payload(items):
    """Immutable payload: normalized items, their canonical hash and total size."""
    if type(items) is not list or not 1 <= len(items) <= MAX_ITEMS:
        refuse('publication_input')
    normalized = [normalize_item(i) for i in items]
    total = sum(i['size'] for i in normalized)
    if total > MAX_PAYLOAD_BYTES:
        refuse('publication_capacity')
    return {'items': normalized, 'payload_sha256': payload_hash(normalized), 'total_bytes': total}


def validate_payload(raw):
    closed(raw, ('items', 'payload_sha256', 'total_bytes'))
    # Re-derive the closed form and hash: a hand-edited item can never keep its hash.
    stripped = [{k: i[k] for k in ('kind', 'label', 'text', 'origin', 'locator')} for i in raw['items']] \
        if type(raw['items']) is list and all(type(i) is dict and 'text' in i for i in raw['items']) else None
    if stripped is None:
        refuse('publication_recovery_required')
    try:
        rebuilt = build_payload(stripped)
    except PublicationRefusal:
        refuse('publication_recovery_required')
    if rebuilt != raw:
        refuse('publication_recovery_required')
    return raw


# ── transition table ──────────────────────────────────────────────────────────

# action -> (allowed source states, target state, required role)
# Roles: source_human (authenticated source-owner session), source (owner, or
# the owner's linked agent holding the publish scope), target_manager,
# policy (target-enabled direct publication) and executor (server-side PUB-2).
ACTIONS = {
    'confirm': (('draft',), 'source_confirmed', 'source_human'),
    'submit': (('source_confirmed',), 'submitted', 'source'),
    'authorize_direct': (('submitted',), 'approved', 'policy'),
    'approve': (('submitted',), 'approved', 'target_manager'),
    'reject': (('submitted', 'approved'), 'rejected', 'target_manager'),
    'cancel': (PRE_COMMIT, 'cancelled', 'source'),
    'revise': (PRE_COMMIT, 'draft', 'source'),
    'begin_apply': (('approved', 'recovery_required'), 'applying', 'executor'),
    'complete': (('applying',), 'completed', 'executor'),
    'recover': (('applying',), 'recovery_required', 'executor'),
    'reconcile': (('recovery_required',), 'completed', 'executor'),
    # #1732: the store applier's claim, given back when the sink proves it wrote nothing.
    'release': (('applying',), 'approved', 'executor'),
}


def transition_table():
    """Frozen human-readable table (docs and tests pin it)."""
    return {a: (list(f), t, r) for a, (f, t, r) in ACTIONS.items()}


def binding(record, at):
    return {'revision': record['revision'], 'payload_sha256': record['payload']['payload_sha256'],
            'destination_space_id': record['destination']['space_id'], 'at': at}


def bound(record, claim):
    return (claim is not None and claim['revision'] == record['revision']
            and claim['payload_sha256'] == record['payload']['payload_sha256']
            and claim['destination_space_id'] == record['destination']['space_id'])


def new_record(*, publication_id, source, author, destination, payload, at):
    return {
        'version': VERSION, 'publication_id': publication_id, 'record_version': 1, 'revision': 1,
        'state': 'draft', 'source': source, 'author': author,
        'destination': {'space_id': destination}, 'payload': payload,
        'confirmation': None, 'submission': None, 'authorization': None, 'decision': None,
        'previous': None,
        'history': [{'seq': 1, 'at': at, 'action': 'draft', 'from': None, 'to': 'draft',
                     'actor': {'kind': author['kind'] if author['kind'] == 'agent' else 'user',
                               'id': author['agent_id'] if author['kind'] == 'agent' else author['user_id']},
                     'revision': 1, 'payload_sha256': payload['payload_sha256']}],
        'created_at': at, 'updated_at': at,
    }


REQUIRES_EXPECTED = frozenset({'confirm', 'submit', 'authorize_direct', 'approve', 'reject',
                               'begin_apply', 'complete', 'recover', 'reconcile', 'release'})


def apply_action(record, action, actor, at, *, expected=None, destination=None, payload=None,
                 mode=None, policy_revision=None, reason=None):
    """Pure transition returning a new record; never mutates its input.

    ``expected`` is the ``(revision, payload_sha256, destination_space_id)`` the
    caller reviewed. Every action but ``cancel`` and ``revise`` requires it, so an
    approval or confirmation can only bind the exact snapshot its author saw.
    """
    if action not in ACTIONS:
        refuse('publication_input')
    sources, target, _ = ACTIONS[action]
    if record['state'] not in sources:
        refuse('publication_state')
    if action in REQUIRES_EXPECTED and expected is None:
        refuse('publication_stale')
    if expected is not None and not bound(record, expected):
        refuse('publication_stale')
    new = json.loads(json.dumps(record))
    reserve = ACTION_RESERVE.get(action, PROGRESS_RESERVE)
    if len(new['history']) >= MAX_HISTORY - reserve:
        refuse('publication_capacity')
    claim = binding(new, at)
    if action == 'confirm':
        if actor != {'kind': 'user', 'id': new['source']['user_id']}:
            refuse('publication_authority')
        new['confirmation'] = dict(claim, by_user_id=actor['id'])
    elif action == 'submit':
        if not bound(new, new['confirmation']) or mode not in MODES:
            refuse('publication_stale')
        new['submission'] = dict(claim, by=actor, mode=mode)
    elif action in ('approve', 'authorize_direct'):
        if not bound(new, new['confirmation']) or not bound(new, new['submission']):
            refuse('publication_stale')
        direct = action == 'authorize_direct'
        if new['submission']['mode'] != ('direct' if direct else 'approval'):
            refuse('publication_state')
        new['authorization'] = dict(claim, kind='direct_policy' if direct else 'manager_approval',
                                    by=actor, policy_revision=integer(policy_revision, 0))
    elif action == 'reject':
        new['decision'] = {'kind': 'rejected', 'by': actor, 'at': at,
                           'reason': text(reason or '', MAX_REASON, empty=True),
                           'revision': claim['revision'], 'payload_sha256': claim['payload_sha256'],
                           'destination_space_id': claim['destination_space_id']}
        new['authorization'] = None
    elif action == 'cancel':
        new['confirmation'] = new['submission'] = new['authorization'] = None
    elif action == 'revise':
        if destination is None and payload is None:
            refuse('publication_input')
        if payload is not None:
            new['payload'] = validate_payload(payload)
        if destination is not None:
            new['destination'] = {'space_id': space_id(destination)}
        if (new['payload']['payload_sha256'] == record['payload']['payload_sha256']
                and new['destination'] == record['destination']):
            refuse('publication_input')  # an edit must change the snapshot or its destination
        new['previous'] = {'revision': record['revision'], 'payload': record['payload'],
                           'destination_space_id': record['destination']['space_id'],
                           'was_submitted': record['submission'] is not None}
        if (generation := (record['submission'] or {}).get('destination_generation')) is not None:
            new['previous']['destination_generation'] = generation
        new['revision'] += 1
        new['confirmation'] = new['submission'] = new['authorization'] = new['decision'] = None
    elif action == 'begin_apply':
        if not (bound(new, new['confirmation']) and bound(new, new['submission'])
                and bound(new, new['authorization'])) or new['decision'] is not None:
            refuse('publication_stale')
    new['state'] = target
    new['record_version'] += 1
    new['updated_at'] = at
    new['history'].append({'seq': new['history'][-1]['seq'] + 1, 'at': at, 'action': action,
                           'from': record['state'], 'to': target, 'actor': actor,
                           'revision': new['revision'], 'payload_sha256': new['payload']['payload_sha256']})
    validate_record(new)
    return new


# ── record validation (load-time, fail closed) ────────────────────────────────

_RECORD_KEYS = ('version', 'publication_id', 'record_version', 'revision', 'state', 'source', 'author',
                'destination', 'payload', 'confirmation', 'submission', 'authorization', 'decision',
                'previous', 'history', 'created_at', 'updated_at')


def validate_record(raw):
    """Closed shape plus the binding invariants of every state."""
    try:
        closed(raw, _RECORD_KEYS)
        if raw['version'] != VERSION or raw['state'] not in STATES:
            refuse('publication_input')
        uuid(raw['publication_id'])
        integer(raw['record_version'], 1)
        integer(raw['revision'], 1)
        closed(raw['source'], ('user_id', 'space_id'))
        uuid(raw['source']['user_id'])
        space_id(raw['source']['space_id'])
        closed(raw['author'], ('kind', 'user_id', 'agent_id', 'association_revision', 'display'))
        if raw['author']['kind'] not in ('user', 'agent') or raw['author']['user_id'] != raw['source']['user_id']:
            refuse('publication_input')
        if raw['author']['kind'] == 'agent':
            uuid(raw['author']['agent_id'])
            integer(raw['author']['association_revision'], 0)
        elif raw['author']['agent_id'] is not None or raw['author']['association_revision'] is not None:
            refuse('publication_input')
        label(raw['author']['display'], empty=True)
        closed(raw['destination'], ('space_id',))
        space_id(raw['destination']['space_id'])
        if raw['destination']['space_id'] == raw['source']['space_id']:
            refuse('publication_input')
        validate_payload(raw['payload'])
        previous = raw['previous']
        if previous is not None:
            closed(previous, ('revision', 'payload', 'destination_space_id', 'was_submitted'), ('destination_generation',))
            if 'destination_generation' in previous:
                sha(previous['destination_generation'])
            if (previous['revision'] != raw['revision'] - 1 or type(previous['was_submitted']) is not bool):
                refuse('publication_input')
            space_id(previous['destination_space_id'])
            validate_payload(previous['payload'])
        elif raw['revision'] != 1:
            refuse('publication_input')
        state = raw['state']
        for name, keys in (('confirmation', ('by_user_id',)), ('submission', ('by', 'mode')),
                           ('authorization', ('kind', 'by', 'policy_revision'))):
            claim = raw[name]
            if claim is not None:
                closed(claim, ('revision', 'payload_sha256', 'destination_space_id', 'at') + keys,
                       ('destination_generation',) if name in ('confirmation', 'submission') else ())
                stamp(claim['at'])
                if 'destination_generation' in claim:
                    sha(claim['destination_generation'])
        need = {'draft': (), 'cancelled': (), 'source_confirmed': ('confirmation',),
                'submitted': ('confirmation', 'submission'), 'rejected': ('confirmation', 'submission'),
                'approved': ('confirmation', 'submission', 'authorization'),
                'applying': ('confirmation', 'submission', 'authorization'),
                'completed': ('confirmation', 'submission', 'authorization'),
                'recovery_required': ('confirmation', 'submission', 'authorization')}[state]
        for name in ('confirmation', 'submission', 'authorization'):
            present = raw[name] is not None
            if present != (name in need):
                refuse('publication_input')
            if present and not bound(raw, raw[name]):
                refuse('publication_input')
        if (raw['decision'] is not None) != (state == 'rejected'):
            refuse('publication_input')
        if raw['confirmation'] is not None and raw['confirmation']['by_user_id'] != raw['source']['user_id']:
            refuse('publication_input')
        if raw['authorization'] is not None and raw['authorization']['kind'] not in AUTHORIZATION_KINDS:
            refuse('publication_input')
        if raw['submission'] is not None and raw['submission']['mode'] not in MODES:
            refuse('publication_input')
        if not 1 <= len(raw['history']) <= MAX_HISTORY or raw['history'][-1]['to'] != state:
            refuse('publication_input')
        stamp(raw['created_at'])
        stamp(raw['updated_at'])
    except PublicationRefusal:
        refuse('publication_recovery_required')
    return raw


# ── policy ────────────────────────────────────────────────────────────────────

def default_policy(space):
    return {'version': VERSION, 'space_id': space, 'revision': 0, 'mode': 'approval', 'proposers': [],
            'updated_by': None, 'updated_at': None}


def validate_policy(raw):
    try:
        closed(raw, ('version', 'space_id', 'revision', 'mode', 'proposers', 'updated_by', 'updated_at'))
        if raw['version'] != VERSION or raw['mode'] not in MODES:
            refuse('publication_input')
        space_id(raw['space_id'])
        integer(raw['revision'], 0)
        if type(raw['proposers']) is not list or len(raw['proposers']) > MAX_PROPOSERS:
            refuse('publication_input')
        rows = [principal(p) for p in raw['proposers']]
        if any(p['kind'] == 'agent' for p in rows) or rows != sorted(rows, key=lambda p: (p['kind'], p['id'])) \
                or len({(p['kind'], p['id']) for p in rows}) != len(rows):
            refuse('publication_input')
        if raw['revision'] and raw['updated_by'] is not None:
            principal(raw['updated_by'])
            stamp(raw['updated_at'])
    except PublicationRefusal:
        refuse('publication_recovery_required')
    return raw


# ── role-scoped views ─────────────────────────────────────────────────────────

def source_view(record):
    """Everything the source owner (or delegate) may see, locators included."""
    view = json.loads(json.dumps(record))
    previous = record['previous']
    view['changes'] = (compare_items(_safe(previous['payload']['items']), _safe(record['payload']['items']))
                       if previous is not None else None)
    view['content_is_data'] = True
    return view


def shown_before(record):
    """The previous revision was confirmed and submitted to *this* destination, so its text is not new to it (F1)."""
    previous = record['previous']
    return (previous is not None and previous['was_submitted']
            and previous['destination_space_id'] == record['destination']['space_id'])


def target_view(record):
    """Reviewer view: only the submitted snapshot, never source space, paths or locators."""
    if record['state'] not in TARGET_VISIBLE or record['submission'] is None:
        refuse('publication_not_found')
    items = _safe(record['payload']['items'])
    previous = record['previous']
    return {
        'publication_id': record['publication_id'], 'revision': record['revision'], 'state': record['state'],
        'destination_space_id': record['destination']['space_id'],
        'payload_sha256': record['payload']['payload_sha256'], 'total_bytes': record['payload']['total_bytes'],
        'publisher': {'user_id': record['source']['user_id'], 'display': record['author']['display'],
                      'agent_id': record['author']['agent_id']},
        'submission': {'at': record['submission']['at'], 'mode': record['submission']['mode']},
        'authorization': None if record['authorization'] is None else
            {'kind': record['authorization']['kind'], 'at': record['authorization']['at']},
        'decision': None if record['decision'] is None else
            {'kind': record['decision']['kind'], 'at': record['decision']['at'], 'reason': record['decision']['reason']},
        'items': items, 'content_is_data': True,
        'changes': (compare_items(_safe(previous['payload']['items']), items) if shown_before(record) else None),
    }


def compare_items(previous, items):
    """Per-item change set against the previous revision (target-safe fields only).

    Rows pair items by ``(kind, label)`` in order; an unpaired current item is
    ``added``, an unpaired previous item ``removed`` and a changed text carries
    its line diff. No source locator is read.
    """
    groups = {}
    for item in previous:
        groups.setdefault((item['kind'], item['label']), []).append(item)
    rows = []
    for item in items:
        bucket = groups.get((item['kind'], item['label']), [])
        if not bucket:
            rows.append({'status': 'added', 'kind': item['kind'], 'label': item['label']})
            continue
        old = bucket.pop(0)
        if old['text_sha256'] == item['text_sha256']:
            rows.append({'status': 'unchanged', 'kind': item['kind'], 'label': item['label']})
        else:
            rows.append({'status': 'changed', 'kind': item['kind'], 'label': item['label'],
                         'lines': diff_lines(old['text'], item['text'])})
    for rest in groups.values():
        rows += [{'status': 'removed', 'kind': i['kind'], 'label': i['label']} for i in rest]
    return rows


def diff_lines(old, new):
    """Line diff of two texts as ``[(op, line)]`` with op in ``=``, ``-``, ``+`` (LCS, bounded)."""
    a, b = old.splitlines(), new.splitlines()
    if len(a) * len(b) > 1_000_000:
        return [('-', line) for line in a] + [('+', line) for line in b]
    table = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
    for i in range(len(a) - 1, -1, -1):
        for j in range(len(b) - 1, -1, -1):
            table[i][j] = table[i + 1][j + 1] + 1 if a[i] == b[j] else max(table[i + 1][j], table[i][j + 1])
    out, i, j = [], 0, 0
    while i < len(a) and j < len(b):
        if a[i] == b[j]:
            out.append(('=', a[i]))
            i, j = i + 1, j + 1
        elif table[i + 1][j] >= table[i][j + 1]:
            out.append(('-', a[i]))
            i += 1
        else:
            out.append(('+', b[j]))
            j += 1
    out += [('-', line) for line in a[i:]] + [('+', line) for line in b[j:]]
    return out


# ── approved-revision document (input contract of PUB-2, #715) ────────────────

def approved_document(record):
    """Deterministic bytes of the immutable approved revision; no source locator or space id."""
    if record['state'] not in ('approved', 'applying', 'completed', 'recovery_required') \
            or record['authorization'] is None or record['submission'] is None:
        refuse('publication_state')
    authorization, submission = record['authorization'], record['submission']
    document = {
        'version': VERSION, 'publication_id': record['publication_id'], 'revision': record['revision'],
        'destination_space_id': record['destination']['space_id'],
        'payload_sha256': record['payload']['payload_sha256'], 'items': _safe(record['payload']['items']),
        'publisher': {'user_id': record['source']['user_id'], 'agent_id': record['author']['agent_id'],
                      'display': record['author']['display']},
        'submission': {'by': submission['by'], 'at': submission['at'], 'mode': submission['mode']},
        'authorization': {'kind': authorization['kind'], 'by': authorization['by'], 'at': authorization['at'],
                          'policy_revision': authorization['policy_revision']},
        'approved_at': authorization['at'],
    }
    return document, canonical(document)


def approved_key(record):
    return f"_publications/{record['publication_id']}/r{record['revision']:06d}/approved.json"


def withdrawn_key(record):
    return f"_publications/{record['publication_id']}/r{record['revision']:06d}/withdrawn.json"


def withdrawn_document(record):
    """Deterministic withdrawal marker of an approved revision (never carries a reason or time)."""
    return canonical({'version': VERSION, 'publication_id': record['publication_id'],
                      'revision': record['revision'], 'withdrawn': True})


def revision_prefix(record):
    return f"_publications/{record['publication_id']}/r{record['revision']:06d}/"
