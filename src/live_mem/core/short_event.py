"""P3-A (#1348): closed codecs, addresses and note rendering for SHORT event receipts.

Pure: no I/O, no clock and no ambient identity. Every record is canonical JSON
(PUB-2's encoding), closed, immutable and bound to the event, the agent and the
space incarnation it was derived for, so a record copied elsewhere or edited in
place is refused rather than trusted. Authority is never read from a record.
"""
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import NAMESPACE_URL, UUID, uuid5

from . import publication as _pub
from .live_note_format import MAX_NOTE_BYTES, MAX_TAG_CHARS, MAX_TAGS, normalize_note_tags


class ReceiptError(ValueError):
    """Fixed code only: ``invalid_request`` for caller input, ``receipt_record`` for stored bytes."""


OPERATION = 'short_note_once/v1'
PROFILE = 'native-auth17-direct-local-single-owner/v1'
NAMESPACE_DIR = '_short_write_receipts'
VERSION_DIR = 'v1'

ADMISSION_WINDOW_MS = 24 * 3600 * 1000
FUTURE_SKEW_MS = 5 * 60 * 1000
MIN_RETENTION_MS = 30 * 24 * 3600 * 1000
CLOCK_REGRESSION_MS = 5 * 1000

MAX_EVENTS_PER_AGENT = 1000
MAX_EVENTS_PER_SPACE = 10_000
MAX_ADMISSION_BYTES = 4096
MAX_TERMINAL_BYTES = 4096
MAX_EVENT_BYTES = MAX_ADMISSION_BYTES + MAX_TERMINAL_BYTES  # The 8 KiB per-event metadata budget.
MAX_SPACE_BYTES = 64 * 1024 * 1024
MAX_FENCE_BYTES = 1024

HEX64 = _pub.HEX64
UUID_TEXT = _pub.UUID_TEXT
_EVENT = re.compile(r'v1:(\d{13}):([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})')
_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_NOTE_NAMESPACE = uuid5(NAMESPACE_URL, 'https://lesur.ai/hivemind/short-event-note/v1')
_ADMISSION_KIND = 'hivemind.short_event.admission'
_TERMINAL_KIND = 'hivemind.short_event.terminal'
_FENCE_KIND = 'hivemind.short_event.fence'
MARKER_LINE = 'short_event: '
INVALID = object()


def _refuse(code='receipt_record'):
    raise ReceiptError(code)


def _fields(value, names):
    try:
        return _pub._fields(value, names)
    except _pub.PublicationError:
        _refuse()


def _text(value, pattern):
    try:
        return _pub._text(value, pattern)
    except _pub.PublicationError:
        _refuse()


def _plain(value, limit):
    try:
        return _pub._plain(value, limit, empty=False)
    except _pub.PublicationError:
        _refuse()


# --- Canonical bytes --------------------------------------------------------------

def encode(value):
    try:
        return _pub.encode(value)
    except _pub.PublicationError:
        _refuse()


def encode_bounded(value, limit):
    data = encode(value)
    if len(data) > limit:
        _refuse()
    return data


def decode(raw, limit):
    try:
        return _pub.decode(raw, limit)
    except _pub.PublicationError:
        _refuse()


# --- Event identity -----------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class EventId:
    ms: int
    uuid: str
    text: str

    @property
    def digest(self):
        return sha256(self.text.encode('utf8')).hexdigest()


def parse_event_id(value):
    """``v1:<13-digit Unix ms>:<canonical lowercase UUIDv4>``; the timestamp is part of the handle."""
    if type(value) is not str:
        _refuse('invalid_request')
    match = _EVENT.fullmatch(value)
    if match is None or int(match.group(1)) < 10 ** 12:
        _refuse('invalid_request')
    return EventId(int(match.group(1)), match.group(2), value)


# --- Payload -------------------------------------------------------------------------

@dataclass(frozen=True, slots=True)
class Payload:
    category: str
    content: str
    tags: tuple


def parse_payload(category, content, tags):
    """The closed semantic payload, normalized with ``short_note``'s own tag rules."""
    from .live import MAX_NOTE_CONTENT_SIZE, VALID_CATEGORIES
    if (type(category) is not str or category not in VALID_CATEGORIES or type(content) is not str
            or len(content) > MAX_NOTE_CONTENT_SIZE or type(tags) is not str):
        _refuse('invalid_request')
    try:
        content.encode('utf8')
        normalized = tuple(normalize_note_tags(tags))
    except ValueError:
        _refuse('invalid_request')
    return Payload(category, content, normalized)


def request_digest(space_id, event_text, payload):
    """Server-recomputed SHA-256 of the canonical request; a client digest is only a comparison aid."""
    return sha256(encode(dict(version=1, operation=OPERATION, space_id=space_id, event_id=event_text,
                              category=payload.category, content=payload.content,
                              tags=list(payload.tags)))).hexdigest()


# --- Addresses ------------------------------------------------------------------------

def namespace(space_id):
    return f'{space_id}/{NAMESPACE_DIR}/'


def root(space_id, incarnation):
    return f'{namespace(space_id)}{VERSION_DIR}/{incarnation}/'


def admission_key(space_id, incarnation, agent_id, event_digest):
    return f'{root(space_id, incarnation)}{agent_id}/{event_digest}/admission.json'


def terminal_key(space_id, incarnation, agent_id, event_digest):
    return f'{root(space_id, incarnation)}{agent_id}/{event_digest}/terminal.json'


def fence_key(space_id, incarnation):
    return root(space_id, incarnation) + 'fence.json'


def classify(prefix, key):
    """What a listed object under the incarnation root is; ``None`` is unrecognized (fail closed)."""
    if type(key) is not str or not key.startswith(prefix):
        return None
    parts = key[len(prefix):].split('/')
    if parts == ['fence.json']:
        return ('fence',)
    if (len(parts) == 3 and UUID_TEXT.fullmatch(parts[0]) and HEX64.fullmatch(parts[1])
            and parts[2] in ('admission.json', 'terminal.json')):
        return (parts[2].removesuffix('.json'), parts[0], parts[1])
    return None


_FENCE_ONLY = re.compile(r'v1/[0-9a-f]{64}/fence\.json')


def blocks_restore(relative):
    """Whether an object ``relative`` to the namespace root keeps a restore or a Mesh move unsafe.

    The time fence alone is harmless: it only moves forward and holds no event. An event
    record, or anything unrecognized, is critical state and is never silently omitted.
    """
    return _FENCE_ONLY.fullmatch(relative) is None


def incarnation(meta_raw, space_id):
    """Digest of one space incarnation: its id and ``created_at``, not editable metadata."""
    try:
        return _pub.target_incarnation(meta_raw, space_id)
    except _pub.PublicationError:
        _refuse()


def note_id(deployment_id, space_id, incarnation_sha256, agent_id, event_text):
    return str(uuid5(_NOTE_NAMESPACE, f'{deployment_id}/{space_id}/{incarnation_sha256}/{agent_id}/{event_text}'))


def _stamp(ms):
    return _EPOCH + timedelta(milliseconds=ms)


def note_key(space_id, agent_id, category, admitted_ms, identifier):
    return f'{space_id}/live/{_stamp(admitted_ms):%Y%m%dT%H%M%S}_{agent_id}_{category}_{identifier}.md'


def receipt_note_prefix(space_id, agent_id, client_event_id):
    """Bound listing to the event's timestamp and agent; the UUID is a filename suffix."""
    if type(space_id) is not str or not _pub.SPACE_ID.fullmatch(space_id):
        _refuse()
    _text(agent_id, UUID_TEXT)
    event = parse_event_id(client_event_id)
    return f'{space_id}/live/{_stamp(event.ms):%Y%m%dT%H%M%S}_{agent_id}_'


def receipt_note_key(space_id, agent_id, category, client_event_id):
    from .live import VALID_CATEGORIES
    if type(category) is not str or category not in VALID_CATEGORIES:
        _refuse()
    event = parse_event_id(client_event_id)
    return receipt_note_prefix(space_id, agent_id, client_event_id) + f'{category}_{event.uuid}.md'


def short_receipt_audit_id(deployment_id, space_id, agent_id, incarnation_sha256, client_event_id):
    """Derive the audit lookup from the unchanged client-supplied receipt ID."""
    try:
        if (type(deployment_id) is not str or str(UUID(deployment_id)) != deployment_id
                or type(agent_id) is not str or str(UUID(agent_id)) != agent_id
                or type(space_id) is not str or not _pub.SPACE_ID.fullmatch(space_id)):
            _refuse()
        _text(incarnation_sha256, HEX64)
        event = parse_event_id(client_event_id)
        return str(uuid5(UUID(deployment_id), f'short:{space_id}:{agent_id}:{incarnation_sha256}:{event.text}'))
    except (ValueError, TypeError, AttributeError):
        _refuse()


def store_audit_event_id(deployment_id, space_id, object_key, content_sha256, kind, expected_prior_version=None, *, operation='put', attempt_id=None):
    """Bind the store audit identity to the exact persisted object."""
    try:
        backup_space = None
        if type(object_key) is str and object_key.startswith('_backups/'):
            parts = object_key.split('/')
            if len(parts) >= 4:
                from .backup_ids import parse_backup_id
                backup_space, _, error = parse_backup_id('/'.join(parts[1:3]))
                if error:
                    backup_space = None
        object_space = backup_space or (object_key.partition('/')[0] if type(object_key) is str else None)
        if (type(deployment_id) is not str or str(UUID(deployment_id)) != deployment_id
                or type(space_id) is not str or not _pub.SPACE_ID.fullmatch(space_id)
                or type(object_key) is not str or object_space != space_id
                or not (object_key.startswith(space_id + '/') or backup_space == space_id)
                or any(part in ('', '.', '..') for part in object_key.split('/'))
                or any(ord(char) < 32 or ord(char) == 127 for char in object_key)
                or len(object_key.encode('utf8')) > 1024
                or kind not in ('short', 'mid') or operation not in ('put', 'delete')
                or kind == 'short' and operation != 'put'):
            _refuse()
        _text(content_sha256, HEX64)
        if expected_prior_version is not None and (type(expected_prior_version) is not str or not expected_prior_version):
            _refuse()
        if kind == 'short' and expected_prior_version is not None:
            _refuse()
        name = f'{kind}:{space_id}:{object_key}:{content_sha256}'
        if kind == 'mid':
            if type(attempt_id) is not str or str(UUID(attempt_id)) != attempt_id or UUID(attempt_id).version != 4:
                _refuse()
            name = json.dumps([kind, space_id, object_key, content_sha256, expected_prior_version, operation, attempt_id],
                              separators=(',', ':'), ensure_ascii=True)
        elif attempt_id is not None:
            _refuse()
        return str(uuid5(UUID(deployment_id), name))
    except (ValueError, TypeError, AttributeError):
        _refuse()


# --- Note --------------------------------------------------------------------------------

def marker_value(agent_id, event_digest, incarnation_sha256):
    return dict(v=1, agent_id=agent_id, event_sha256=event_digest, incarnation_sha256=incarnation_sha256)


def receipt_marker_value(agent_id, event_digest, incarnation_sha256, request_sha256):
    """Bind a receipt note to its event and request without a sidecar object."""
    return dict(v=2, agent_id=agent_id, event_sha256=event_digest,
                incarnation_sha256=incarnation_sha256, request_sha256=request_sha256)


def marker_text(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def render_note(space_id, agent_id, parsed, admitted_ms, marker):
    """Unlabelled note text, the exact shape ``LiveService.write_note`` emits plus the marker line.

    The front matter is server-built, so no client content can reach it; the
    admission time is frozen, which makes every retry render identical bytes.
    """
    header = (f'---\ntimestamp: "{_stamp(admitted_ms).isoformat()}"\n'
              f'agent: {json.dumps(agent_id, ensure_ascii=False)}\n'
              f'category: "{parsed.category}"\n'
              f'tags: {json.dumps(list(parsed.tags))}\n'
              f'space_id: "{space_id}"\n'
              f'{MARKER_LINE}{marker_text(marker)}\n---\n\n')
    return header + parsed.content


body_digest = _pub.body_digest


def note_marker(content):
    """``None`` for an ordinary note, the marker, or :data:`INVALID` (fail closed)."""
    from .live_note_format import split_live_note_front_matter
    parsed = split_live_note_front_matter(content)
    if parsed is None:
        return None
    lines = [line for line in parsed[0].split('\n') if line.partition(':')[0].strip() == 'short_event']
    if not lines:
        return None
    if len(lines) != 1 or not lines[0].startswith(MARKER_LINE):
        return INVALID
    text = lines[0][len(MARKER_LINE):]
    try:
        value = json.loads(text, object_pairs_hook=_pub._pairs, parse_float=_pub._no_scalar,
                           parse_constant=_pub._no_scalar)
        if type(value) is not dict or type(value.get('v')) is not int:
            _refuse()
        version = value['v']
        if version == 1:
            _fields(value, ('v', 'agent_id', 'event_sha256', 'incarnation_sha256'))
        elif version == 2:
            _fields(value, ('v', 'agent_id', 'event_sha256', 'incarnation_sha256',
                            'request_sha256'))
        else:
            _refuse()
        _text(value['agent_id'], UUID_TEXT)
        _text(value['event_sha256'], HEX64)
        _text(value['incarnation_sha256'], HEX64)
        if version == 2:
            _text(value['request_sha256'], HEX64)
        if marker_text(value) != text:
            _refuse()
    except (ReceiptError, ValueError):
        return INVALID
    return value


# --- Records ----------------------------------------------------------------------------------

def _digest(value):
    return _text(value, HEX64)


def _count(value, high=2 ** 63 - 1):
    if type(value) is not int or not 0 <= value <= high:
        _refuse()
    return value


def admission_record(deployment_id, space_id, incarnation, agent_id, association_revision, event,
                     request_sha256, note, admitted_ms):
    """Create-once binding of one event; it is also the durable capacity reservation."""
    return dict(version=1, kind=_ADMISSION_KIND, operation=OPERATION, deployment_id=deployment_id,
                space_id=space_id, incarnation_sha256=incarnation, agent_id=agent_id,
                association_revision=association_revision, event_id=event.text, event_sha256=event.digest,
                request_sha256=request_sha256, note=note, admitted_at_ms=admitted_ms,
                submit_deadline_ms=event.ms + ADMISSION_WINDOW_MS, terminal_min_ms=MIN_RETENTION_MS)


_ADMISSION_FIELDS = ('version', 'kind', 'operation', 'deployment_id', 'space_id', 'incarnation_sha256',
                     'agent_id', 'association_revision', 'event_id', 'event_sha256', 'request_sha256', 'note',
                     'admitted_at_ms', 'submit_deadline_ms', 'terminal_min_ms')
_NOTE_KEY = re.compile(r'(?P<space>[^/]+)/live/(?P<stamp>\d{8}T\d{6})_(?P<agent>[0-9a-f-]{36})_'
                       r'(?P<category>[a-z]+)_(?P<note>[0-9a-f-]{36})\.md')


def parse_admission(raw, *, deployment_id, space_id, incarnation, agent_id, event):
    """Strict admission; one copied under another identity, event or incarnation is refused."""
    value = _fields(decode(raw, MAX_ADMISSION_BYTES), _ADMISSION_FIELDS)
    expected_note = note_id(deployment_id, space_id, incarnation, agent_id, event.text)
    try:
        if (value['version'] != 1 or type(value['version']) is not int or value['kind'] != _ADMISSION_KIND
                or value['operation'] != OPERATION or value['deployment_id'] != deployment_id
                or value['space_id'] != space_id or value['incarnation_sha256'] != incarnation
                or value['agent_id'] != agent_id or value['event_id'] != event.text
                or value['event_sha256'] != event.digest):
            _refuse()
        _digest(value['request_sha256'])
        _count(value['association_revision'])
        admitted = _count(value['admitted_at_ms'], 10 ** 13)
        if (value['submit_deadline_ms'] != event.ms + ADMISSION_WINDOW_MS or type(value['submit_deadline_ms']) is not int
                or value['terminal_min_ms'] != MIN_RETENTION_MS or type(value['terminal_min_ms']) is not int):
            _refuse()
        note = _fields(value['note'], ('key', 'id', 'sha256', 'body_sha256', 'size'))
        _digest(note['sha256'])
        _digest(note['body_sha256'])
        if type(note['size']) is not int or not 1 <= note['size'] <= MAX_NOTE_BYTES or note['id'] != expected_note:
            _refuse()
        match = _NOTE_KEY.fullmatch(note['key']) if type(note['key']) is str else None
        if (match is None or match['space'] != space_id or match['agent'] != agent_id or match['note'] != expected_note
                or note['key'] != note_key(space_id, agent_id, match['category'], admitted, expected_note)):
            _refuse()
    except (ReceiptError, KeyError, TypeError):
        _refuse()
    return value


def _evidence(value, committed):
    kind = value.get('kind') if type(value) is dict else None
    if committed and kind == 'note':
        _fields(value, ('kind', 'etag'))
        _plain(value['etag'], 512)
    elif committed and kind == 'proof':
        _fields(value, ('kind', 'ticket_id', 'ack_sha256'))
        _text(value['ticket_id'], UUID_TEXT)
        _digest(value['ack_sha256'])
    elif not committed and kind == 'no_effect':
        _fields(value, ('kind',))
    else:
        _refuse()


def _retention(settled_ms, event):
    return max(settled_ms + MIN_RETENTION_MS, event.ms + ADMISSION_WINDOW_MS)


def terminal_record(admission_bytes, event, outcome, settled_ms, note, evidence):
    """``committed`` carries the exact note and its proof; ``rejected`` carries neither."""
    record = dict(version=1, kind=_TERMINAL_KIND, event_sha256=event.digest,
                  admission_sha256=sha256(admission_bytes).hexdigest(), outcome=outcome,
                  settled_at_ms=settled_ms, retention_until_ms=_retention(settled_ms, event), evidence=evidence)
    if note is not None:
        record['note'] = note
    return record


def parse_terminal(raw, *, event_digest=None, event=None):
    """Strict terminal. ``event`` (when known) also pins the retention rule; an orphan record,
    whose event text is gone with its admission, is checked against ``event_digest`` alone."""
    digest = event.digest if event is not None else event_digest
    value = decode(raw, MAX_TERMINAL_BYTES)
    try:
        committed = type(value) is dict and value.get('outcome') == 'committed'
        _fields(value, ('version', 'kind', 'event_sha256', 'admission_sha256', 'outcome', 'settled_at_ms',
                        'retention_until_ms', 'evidence') + (('note',) if committed else ()))
        if (value['version'] != 1 or type(value['version']) is not int or value['kind'] != _TERMINAL_KIND
                or value['event_sha256'] != _digest(digest) or value['outcome'] not in ('committed', 'rejected')):
            _refuse()
        _digest(value['admission_sha256'])
        settled = _count(value['settled_at_ms'], 10 ** 13)
        retention = value['retention_until_ms']
        if type(retention) is not int or retention < settled + MIN_RETENTION_MS or (
                event is not None and retention != _retention(settled, event)):
            _refuse()
        _evidence(value['evidence'], committed)
        if committed:
            note = _fields(value['note'], ('key', 'sha256', 'body_sha256'))
            _digest(note['sha256'])
            _digest(note['body_sha256'])
            if type(note['key']) is not str or _NOTE_KEY.fullmatch(note['key']) is None:
                _refuse()
    except (ReceiptError, KeyError, TypeError):
        _refuse()
    return value


def fence_record(deployment_id, max_observed_ms):
    return dict(version=1, kind=_FENCE_KIND, deployment_id=deployment_id, max_observed_ms=max_observed_ms)


def parse_fence(raw, deployment_id):
    value = _fields(decode(raw, MAX_FENCE_BYTES), ('version', 'kind', 'deployment_id', 'max_observed_ms'))
    try:
        if (value['version'] != 1 or type(value['version']) is not int or value['kind'] != _FENCE_KIND
                or value['deployment_id'] != deployment_id):
            _refuse()
        _count(value['max_observed_ms'], 10 ** 13)
    except (ReceiptError, KeyError, TypeError):
        _refuse()
    return value


def stamp_text(ms):
    """UTC text of a millisecond instant in the runtime clock's own spelling (six fractional digits)."""
    return _stamp(ms).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def milliseconds(text):
    """Millisecond instant of a runtime clock text (``utc`` is the registry's strict parser)."""
    from hivemind_identity._directory_validation import utc
    delta = utc(text) - datetime(1970, 1, 1)
    return delta.days * 86_400_000 + delta.seconds * 1000 + delta.microseconds // 1000
