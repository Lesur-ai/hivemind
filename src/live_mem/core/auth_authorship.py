"""Strict public provenance. It never supplies current authorization."""
from dataclasses import asdict, dataclass
from hashlib import sha256
import json

from hivemind_identity.values import canonical_uuid, IdentityValidationError
from .control_errors import ControlError
from .live_note_format import split_live_note_front_matter, _LIVE_FRONT_MATTER_RE


@dataclass(frozen=True, slots=True)
class NoteAuthor:
    authorship_version: int
    note_id: str
    agent_id: str
    owner_kind: str
    owner_id: str
    origin_instance_id: str
    association_kind: str
    associated_principal_id: str | None
    association_revision: int
    agent: str

    def __post_init__(self):
        try:
            for value in (self.note_id, self.agent_id, self.owner_id, self.origin_instance_id):
                canonical_uuid(value)
            if self.associated_principal_id is not None:
                canonical_uuid(self.associated_principal_id)
        except IdentityValidationError:
            raise ControlError('control_input') from None
        if (type(self.authorship_version) is not int
                or (self.authorship_version, self.owner_kind) not in ((2, 'agent'), (3, 'operator-internal'))
                or (self.owner_kind == 'operator-internal' and self.association_kind != 'none')
                or self.owner_id != self.agent_id
                or self.association_kind not in ('none', 'user', 'service_account')
                or (self.association_kind == 'none') != (self.associated_principal_id is None)
                or type(self.association_revision) is not int
                or not 0 <= self.association_revision <= 2**63-1
                or type(self.agent) is not str or not self.agent or len(self.agent) > 4096):
            raise ControlError('control_input')

    def context(self):
        # The standalone epoch survives a round trip through an association.
        return (self.agent_id, self.origin_instance_id, self.association_kind,
                self.associated_principal_id, self.association_revision)


FIELDS = frozenset(NoteAuthor.__dataclass_fields__)
MARKERS = FIELDS - {'agent'}


def read_author(content):
    if type(content) is not str or len(content.encode('utf8')) > 1024 * 1024:
        raise ControlError('control_input')
    parsed = split_live_note_front_matter(content)
    if parsed is None:
        return None
    header, _ = parsed
    values = {}
    seen = False
    invalid = False
    for line in header.split('\n'):
        key, separator, raw = line.partition(':')
        key = key.strip()
        if not separator or key not in FIELDS:
            continue
        seen = seen or key in MARKERS
        if key in values:
            invalid = True
        try:
            values[key] = json.loads(raw)
        except (ValueError, TypeError):
            invalid = True
    if not seen:
        return None
    if invalid or set(values) != FIELDS:
        raise ControlError('control_input')
    return NoteAuthor(**values)


# ─── LOCAL-2 (#756): closed ``local_declared`` variant (LOCAL-0 §4.4) ──────
# ``read_author`` keeps refusing these notes (their shared field names are
# AUTH17 markers), so every AUTH17 consumer default-denies them unchanged.

LOCAL_FIELDS = frozenset({'authorship_kind', 'authorship_version', 'local_actor_id', 'declared_agent',
                          'origin_instance_id', 'auth_mode', 'mode_epoch', 'agent'})


@dataclass(frozen=True, slots=True)
class LocalNoteAuthor:
    authorship_kind: str
    authorship_version: int
    local_actor_id: str
    declared_agent: str
    origin_instance_id: str
    auth_mode: str
    mode_epoch: int
    agent: str

    def __post_init__(self):
        from hivemind_identity.local_mode_values import LocalModeValueError, parse_submission
        try:
            parse_submission(dict(caller_kind=self.authorship_kind,
                                  authorship_version=self.authorship_version,
                                  declared_agent=self.declared_agent, local_actor_id=self.local_actor_id,
                                  origin_instance_id=self.origin_instance_id, auth_mode=self.auth_mode,
                                  mode_epoch=self.mode_epoch))
        except LocalModeValueError:
            raise ControlError('control_input') from None
        if self.agent != self.declared_agent:
            raise ControlError('control_input')

    @classmethod
    def of(cls, submission):
        """Server-written authorship of a note from a caller's closed provenance."""
        return cls(submission['caller_kind'], submission['authorship_version'],
                   submission['local_actor_id'], submission['declared_agent'],
                   submission['origin_instance_id'], submission['auth_mode'],
                   submission['mode_epoch'], submission['declared_agent'])


def read_local_author(content):
    """The ``local_declared`` author of a note, ``None`` for any other note.

    A header naming ``authorship_kind`` must carry exactly the closed local
    field set, once each, and no AUTH17-only field.
    """
    if type(content) is not str or len(content.encode('utf8')) > 1024 * 1024:
        raise ControlError('control_input')
    parsed = split_live_note_front_matter(content)
    if parsed is None:
        return None
    values, invalid = {}, False
    for line in parsed[0].split('\n'):
        key, separator, raw = line.partition(':')
        key = key.strip()
        if not separator or key not in LOCAL_FIELDS | FIELDS:
            continue
        if key in values:
            invalid = True
        try:
            values[key] = json.loads(raw)
        except (ValueError, TypeError):
            invalid = True
    if 'authorship_kind' not in values:
        return None
    if invalid or set(values) != LOCAL_FIELDS:
        raise ControlError('control_input')
    return LocalNoteAuthor(**values)


def read_any_author(content):
    """Display/read surfaces only: the local or AUTH17 author, never an ACL."""
    local = read_local_author(content)
    return local if local is not None else read_author(content)


def label_local_note(content, submission):
    """Append the server-written local authorship to a fresh note header."""
    parsed = split_live_note_front_matter(content)
    if parsed is None:
        raise ControlError('control_input')
    header, _ = parsed
    if any(line.partition(':')[0].strip() in (LOCAL_FIELDS | MARKERS) - {'agent'}
           for line in header.split('\n')):
        raise ControlError('control_input')
    author = LocalNoteAuthor.of(submission)
    lines = [line for line in header.split('\n') if line.partition(':')[0].strip() != 'agent']
    lines.extend(key+': '+json.dumps(value, ensure_ascii=False) for key, value in asdict(author).items())
    body = content[_LIVE_FRONT_MATTER_RE.match(content).end():]
    return '---\n'+'\n'.join(lines).strip('\n')+'\n---\n'+body


def label_note(content, author):
    parsed = split_live_note_front_matter(content)
    if parsed is None:
        raise ControlError('control_input')
    header, _ = parsed
    if any(line.partition(':')[0].strip() in MARKERS for line in header.split('\n')):
        raise ControlError('control_input')
    lines = [line for line in header.split('\n') if line.partition(':')[0].strip() != 'agent']
    lines.extend(key+': '+json.dumps(value, ensure_ascii=False) for key, value in asdict(author).items())
    # The historical read parser strips body whitespace; the writer preserves it.
    body = content[_LIVE_FRONT_MATTER_RE.match(content).end():]
    return '---\n'+'\n'.join(lines).strip('\n')+'\n---\n'+body


SOURCE_FIELDS = frozenset(('authorship_sources_version', 'authorship_sources'))
MAX_SOURCES = 512
MAX_SOURCE_BYTES = 256 * 1024


def source_reference(key, content):
    author = read_author(content)
    common = dict(key=key, content_sha256=sha256(content.encode('utf8')).hexdigest())
    return (dict(common, kind='note', author=asdict(author)) if author is not None
            else dict(common, kind='unclaimed', origin_instance_id=None))


def _source_union(*groups):
    """Validate identities/schema/count without a persisted-envelope budget."""
    result, identities = {}, {}
    for group in groups:
        if type(group) not in (list, tuple) or len(group) > MAX_SOURCES:
            raise ControlError('control_capacity')
        for ref in group:
            if type(ref) is not dict or type(ref.get('key')) is not str or not 1 <= len(ref['key']) <= 4096:
                raise ControlError('control_input')
            digest = ref.get('content_sha256')
            if type(digest) is not str or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
                raise ControlError('control_input')
            if ref.get('kind') == 'note' and set(ref) == {'kind','key','content_sha256','author'}:
                if type(ref['author']) is not dict or set(ref['author']) != FIELDS:
                    raise ControlError('control_input')
                author = NoteAuthor(**ref['author'])
                identity = (author.origin_instance_id, author.note_id)
                old = identities.setdefault(identity, ref)
                if old != ref:
                    raise ControlError('control_conflict')
            elif (ref.get('kind') != 'unclaimed' or set(ref) != {'kind','key','content_sha256','origin_instance_id'}
                    or ref['origin_instance_id'] is not None):
                raise ControlError('control_input')
            raw = json.dumps(ref, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
            result[raw] = ref
    values = [result[k] for k in sorted(result)]
    if len(values) > MAX_SOURCES:
        raise ControlError('control_capacity')
    return values


def union_sources(*groups):
    """A persisted provenance envelope retains its count and byte limits."""
    values = _source_union(*groups)
    if len(json.dumps(values, ensure_ascii=False).encode()) > MAX_SOURCE_BYTES:
        raise ControlError('control_capacity')
    return values


def journal_reference(identifier, key):
    """A historical consolidation association, never a current-body digest."""
    from re import fullmatch
    from .consolidation_journal import file_path, JournalError
    if (type(identifier) is not str or fullmatch(r'[a-f0-9]{64}', identifier) is None
            or type(key) is not str):
        raise ControlError('control_input')
    parts = key.split('/', 2)
    if (len(parts) < 2 or fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}', parts[0]) is None
            or '..' in parts[0]):
        raise ControlError('control_input')
    try:
        if key != parts[0] + '/_synthesis.md':
            if len(parts) != 3 or parts[1] != 'bank':
                raise JournalError('journal_file')
            file_path(parts[2])
    except JournalError:
        raise ControlError('control_input') from None
    return dict(kind='consolidation', consolidation_id=identifier, key=key)


def _journal_sources(refs):
    if (type(refs) not in (list, tuple) or len(refs) != 1 or type(refs[0]) is not dict
            or set(refs[0]) != {'kind', 'consolidation_id', 'key'}):
        raise ControlError('control_input')
    ref = refs[0]
    if ref != journal_reference(ref['consolidation_id'], ref['key']):
        raise ControlError('control_input')
    return [dict(ref)]


def read_envelope(content):
    if content is None:
        return None
    if type(content) is not str:
        raise ControlError('control_input')
    parsed = split_live_note_front_matter(content)
    if parsed is None or not has_sources(content):
        return None
    if len(content.encode('utf8')) > 1024 * 1024:
        raise ControlError('control_input')
    values = {}
    for line in parsed[0].split('\n'):
        key, separator, raw = line.partition(':')
        if not separator and key.strip() in SOURCE_FIELDS:
            raise ControlError('control_input')
        if separator and key.strip() in SOURCE_FIELDS:
            key = key.strip()
            if key in values:
                raise ControlError('control_input')
            from hivemind_identity.strict_json import _decode_registry_document
            try:
                values[key] = _decode_registry_document(raw.encode())
            except IdentityValidationError:
                raise ControlError('control_input') from None
    if (set(values) != SOURCE_FIELDS or type(values['authorship_sources_version']) is not int
            or values['authorship_sources_version'] not in (1, 2)):
        raise ControlError('control_input')
    version = values['authorship_sources_version']
    refs = (union_sources(values['authorship_sources']) if version == 1
            else _journal_sources(values['authorship_sources']))
    return dict(version=version, sources=refs)


def read_sources(content):
    envelope = read_envelope(content)
    return envelope['sources'] if envelope else []


def has_sources(content):
    parsed = split_live_note_front_matter(content or '')
    return parsed is not None and any(line.partition(':')[0].strip() in SOURCE_FIELDS
                                     for line in parsed[0].split('\n'))


def strip_sources(content):
    parsed = split_live_note_front_matter(content)
    if parsed is None or not has_sources(content):
        return content
    read_sources(content)
    lines = [line for line in parsed[0].split('\n') if line.partition(':')[0].strip() not in SOURCE_FIELDS]
    body = content[_LIVE_FRONT_MATTER_RE.match(content).end():]
    return ('---\n'+'\n'.join(lines)+'\n---\n'+body) if any(lines) else body


def prior_sources(key, content):
    refs = read_sources(content)
    return refs if has_sources(content) else ([dict(kind='unclaimed',key=key,origin_instance_id=None,
        content_sha256=sha256(content.encode()).hexdigest())] if content else [])


def decorate_sources(content, refs, *, expected=(), version=1):
    if type(version) is not int or version not in (1, 2):
        raise ControlError('control_input')
    refs = union_sources(refs) if version == 1 else _journal_sources(refs)
    candidate = read_sources(content)
    if has_sources(content):
        previous = (_journal_sources(expected) if expected and expected[0].get('kind') == 'consolidation'
                    else union_sources(expected))
        if candidate != previous:
            raise ControlError('control_input')  # An LLM cannot manufacture the envelope.
    parsed = split_live_note_front_matter(content)
    lines, body = [], content
    if parsed is not None:
        lines = [line for line in parsed[0].split('\n') if line.partition(':')[0].strip() not in SOURCE_FIELDS]
        body = content[_LIVE_FRONT_MATTER_RE.match(content).end():]
    lines.extend(('authorship_sources_version: '+str(version),
                  'authorship_sources: '+json.dumps(refs, sort_keys=True, ensure_ascii=False, separators=(',', ':'))))
    value = '---\n'+'\n'.join(lines)+'\n---\n'+body
    if len(value.encode('utf8')) > 1024 * 1024:
        raise ControlError('control_capacity')
    return value


def prepare_journal_sources(batch, space, identifier, bank_files, synthesis):
    """Decorate new bytes; prior detail is retained by Journal.prepare."""
    from dataclasses import replace
    old_bank = {row['key']: row['content'] for row in bank_files}
    writes = []
    for write in batch.bank_writes:
        key = space + '/bank/' + write.filename
        content = decorate_sources(write.content, [journal_reference(identifier, key)],
                                   expected=read_sources(old_bank.get(key)), version=2)
        writes.append(replace(write, content=content))
    synth_ref = [journal_reference(identifier, space + '/_synthesis.md')]
    decorated = decorate_sources(batch.synthesis_content, synth_ref,
                                 expected=read_sources(synthesis), version=2)
    if len(decorated.encode()) + 512 > 1024 * 1024:
        raise ControlError('control_capacity')
    return replace(batch, bank_writes=tuple(writes),
                   synthesis_content=strip_sources(batch.synthesis_content)), synth_ref
