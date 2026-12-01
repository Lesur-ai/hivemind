"""LOCAL-0/LOCAL-2 closed values shared by Core and Graph; no I/O, no authority.

Contract: DESIGN/hivemind/AUTH_LOCAL_NONE_V170.md §4 (declared caller) and §7
(mode record). Core and Graph both read the durable mode record through this
one strict codec, so neither can accept a record the other refuses.
"""

from dataclasses import dataclass
from hashlib import sha256
import json
import re
from uuid import UUID

from .values import IdentityValidationError, canonical_uuid

MODE_RECORD_KEY = "_system/auth-mode.json"
OPERATIONS_PREFIX = "_system/auth-mode/"
INTENTS_PREFIX = OPERATIONS_PREFIX + "intents/"
RECEIPTS_PREFIX = OPERATIONS_PREFIX + "receipts/"
MAX_RECORD_BYTES = 256 * 1024
# Transition evidence is not the small serving record. Align its source count
# and byte budget with the existing D2 backup manifest, allowing JSON escaping
# when that canonical inventory is embedded in an immutable intent string.
MAX_INVENTORY_OBJECTS = 10_000
MAX_INVENTORY_BYTES = 8 * 1024 * 1024
MAX_OPERATION_BYTES = 2 * MAX_INVENTORY_BYTES + 2 * MAX_RECORD_BYTES
MAX_RECEIPT_BYTES = 2048
MAX_HISTORY_BYTES = 512 * 1024 * 1024

CALLER_KIND = "local_declared"
DEFAULT_DECLARATION = "local"
_DECLARATION = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
_SPACE_ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")
_TIMESTAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_ETAG = re.compile(r"[\x20-\x7e]{1,512}")
_NAMESPACE = b"hivemind-local-declared:v1\x00"


class LocalModeValueError(IdentityValidationError):
    """Fixed refusal code; never carries a supplied value."""


def _deny(code):
    raise LocalModeValueError(code)


# ─── Declared caller (§4.2–4.3) ──────────────────────────────────────────────


def parse_declaration(values) -> str:
    """Accepted ``X-Hivemind-Agent`` value, ``local`` when absent.

    ``values`` are the raw header values of one request. Empty, duplicated,
    non-ASCII, too long or out-of-grammar values refuse; nothing is replaced by
    ``local``, truncated or sanitized.
    """
    values = list(values)
    if not values:
        return DEFAULT_DECLARATION
    if len(values) != 1:
        _deny("invalid_local_agent_declaration")
    return declaration_value(values[0])


def declaration_value(value) -> str:
    """One declaration (header bytes or an explicit selector string)."""
    if type(value) is bytes:
        try:
            value = value.decode("ascii")
        except UnicodeDecodeError:
            _deny("invalid_local_agent_declaration")
    if type(value) is not str or not _DECLARATION.fullmatch(value):
        _deny("invalid_local_agent_declaration")
    return value


def local_actor_id(declaration: str) -> str:
    """Name-based UUIDv8 of the canonical (ASCII lowercase) declaration."""
    key = declaration_value(declaration).lower().encode("ascii")
    raw = bytearray(sha256(_NAMESPACE + key).digest()[:16])
    raw[6] = (raw[6] & 0x0F) | 0x80  # version 8
    raw[8] = (raw[8] & 0x3F) | 0x80  # RFC 9562 variant
    return str(UUID(bytes=bytes(raw)))


# ─── Canonical JSON ──────────────────────────────────────────────────────────


def canonical_bytes(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=True).encode("ascii")


def _decode(raw, fields, code, *, max_bytes=MAX_OPERATION_BYTES):
    from .strict_json import _decode_registry_document

    if type(raw) is not bytes or len(raw) > max_bytes:
        _deny(code)
    try:
        value = _decode_registry_document(raw)
    except ValueError:
        _deny(code)
    # Exact canonical bytes: a reformatted object is not the committed object.
    if type(value) is not dict or set(value) != fields or canonical_bytes(value) != raw:
        _deny(code)
    return value


def _uuid(value, code):
    try:
        return canonical_uuid(value)
    except IdentityValidationError:
        _deny(code)


def _positive(value, code, *, zero=False):
    if type(value) is not int or value < (0 if zero else 1) or value > 2**53:
        _deny(code)
    return value


def _digest(value, code, *, nullable=False):
    if value is None and nullable:
        return value
    if type(value) is not str or not _SHA256.fullmatch(value):
        _deny(code)
    return value


def _etag(value, code, *, nullable=False):
    if value is None and nullable:
        return value
    if type(value) is not str or not _ETAG.fullmatch(value):
        _deny(code)
    return value


# ─── Mode record (§7.1) ──────────────────────────────────────────────────────

_RECORD_FIELDS = frozenset({"version", "mode", "epoch", "operation_id",
                            "sealed_spaces", "updated_at_utc", "previous_sha256"})


@dataclass(frozen=True, slots=True)
class ModeRecord:
    mode: str
    epoch: int
    operation_id: str
    sealed_spaces: tuple
    updated_at_utc: str
    previous_sha256: str | None
    version: int = 1

    def __post_init__(self):
        code = "mode_record_corrupt"
        if self.version != 1 or type(self.version) is not int or self.mode not in ("on", "off"):
            _deny(code)
        _positive(self.epoch, code)
        _uuid(self.operation_id, code)
        if (type(self.sealed_spaces) is not tuple
                or any(type(s) is not str or not _SPACE_ID.fullmatch(s) for s in self.sealed_spaces)
                or list(self.sealed_spaces) != sorted(set(self.sealed_spaces))
                or (self.mode == "on" and self.sealed_spaces)):
            _deny(code)
        if type(self.updated_at_utc) is not str or not _TIMESTAMP.fullmatch(self.updated_at_utc):
            _deny(code)
        _digest(self.previous_sha256, code, nullable=True)

    def to_bytes(self) -> bytes:
        return canonical_bytes(dict(version=self.version, mode=self.mode, epoch=self.epoch,
                                    operation_id=self.operation_id,
                                    sealed_spaces=list(self.sealed_spaces),
                                    updated_at_utc=self.updated_at_utc,
                                    previous_sha256=self.previous_sha256))


def parse_mode_record(raw: bytes) -> ModeRecord:
    value = _decode(raw, _RECORD_FIELDS, "mode_record_corrupt", max_bytes=MAX_RECORD_BYTES)
    if type(value["sealed_spaces"]) is not list:
        _deny("mode_record_corrupt")
    return ModeRecord(mode=value["mode"], epoch=value["epoch"],
                      operation_id=value["operation_id"],
                      sealed_spaces=tuple(value["sealed_spaces"]),
                      updated_at_utc=value["updated_at_utc"],
                      previous_sha256=value["previous_sha256"], version=value["version"])


# ─── Transition intent and receipt (§7.6) ────────────────────────────────────

_INTENT_FIELDS = frozenset({"version", "operation_id", "kind", "predecessor_etag",
                            "predecessor_sha256", "postimage", "postimage_sha256"})
_RECEIPT_FIELDS = frozenset({"version", "operation_id", "record_etag",
                             "postimage_sha256", "epoch", "mode"})
OPERATION_KINDS = ("fresh_create", "on_to_off", "off_to_on")
_TRANSITION_FIELDS = frozenset({"predecessor", "inventory", "inventory_sha256"})


@dataclass(frozen=True, slots=True)
class ModeIntent:
    operation_id: str
    kind: str
    predecessor_etag: str | None
    predecessor_sha256: str | None
    postimage: str
    postimage_sha256: str
    predecessor: str | None = None
    inventory: str | None = None
    inventory_sha256: str | None = None

    def record(self) -> ModeRecord:
        return parse_mode_record(self.postimage.encode("ascii"))

    def to_bytes(self) -> bytes:
        value = dict(version=1, operation_id=self.operation_id, kind=self.kind,
                                    predecessor_etag=self.predecessor_etag,
                                    predecessor_sha256=self.predecessor_sha256,
                                    postimage=self.postimage,
                                    postimage_sha256=self.postimage_sha256)
        if self.kind != "fresh_create":
            value.update(predecessor=self.predecessor, inventory=self.inventory,
                         inventory_sha256=self.inventory_sha256)
        return canonical_bytes(value)


def new_intent(operation_id, kind, record: ModeRecord, *, predecessor_etag=None,
               predecessor_sha256=None, predecessor=None, inventory=None) -> ModeIntent:
    staged = record.to_bytes()
    return parse_intent(ModeIntent(operation_id, kind, predecessor_etag, predecessor_sha256,
                                   staged.decode("ascii"), sha256(staged).hexdigest(),
                                   predecessor, inventory,
                                   None if inventory is None else sha256(inventory.encode('ascii')).hexdigest()).to_bytes())


def parse_intent(raw: bytes) -> ModeIntent:
    code = "mode_operation_corrupt"
    # Preserve fresh-create bytes exactly; transitions add their immutable
    # inventory and exact predecessor needed by the offline recovery owner.
    from .strict_json import _decode_registry_document
    try:
        kind = _decode_registry_document(raw).get('kind')
    except (ValueError, AttributeError):
        _deny(code)
    value = _decode(raw, _INTENT_FIELDS | (_TRANSITION_FIELDS if kind != 'fresh_create' else set()), code)
    if type(value['version']) is not int or value["version"] != 1 or value["kind"] not in OPERATION_KINDS:
        _deny(code)
    _uuid(value["operation_id"], code)
    _etag(value["predecessor_etag"], code, nullable=True)
    _digest(value["predecessor_sha256"], code, nullable=True)
    if (value["predecessor_etag"] is None) != (value["predecessor_sha256"] is None):
        _deny(code)
    if type(value["postimage"]) is not str or not value["postimage"].isascii():
        _deny(code)
    staged = value["postimage"].encode("ascii")
    if _digest(value["postimage_sha256"], code) != sha256(staged).hexdigest():
        _deny(code)
    try:
        record = parse_mode_record(staged)
    except LocalModeValueError:
        _deny(code)
    if (record.operation_id != value["operation_id"]
            or record.previous_sha256 != value["predecessor_sha256"]
            or (value["kind"] == "fresh_create"
                and (record.mode, record.epoch, record.sealed_spaces, value["predecessor_etag"])
                != ("off", 1, (), None))):
        _deny(code)
    if kind != 'fresh_create':
        pre, inventory = value['predecessor'], value['inventory']
        if ((pre is not None and (type(pre) is not str or not pre.isascii()))
                or type(inventory) is not str or not inventory.isascii()
                or _digest(value['inventory_sha256'], code) != sha256(inventory.encode('ascii')).hexdigest()
                or (pre is None) != (value['predecessor_etag'] is None)
                or (None if pre is None else sha256(pre.encode('ascii')).hexdigest()) != value['predecessor_sha256']):
            _deny(code)
        previous = None if pre is None else parse_mode_record(pre.encode('ascii'))
        before_mode, before_epoch = record_mode(previous)
        if (kind != f'{before_mode}_to_{record.mode}' or record.epoch != before_epoch + 1):
            _deny(code)
        report = parse_transition_inventory(inventory.encode('ascii'))
        if (report['mode'], report['epoch']) != (before_mode, before_epoch):
            _deny(code)
    return ModeIntent(value["operation_id"], value["kind"], value["predecessor_etag"],
                      value["predecessor_sha256"], value["postimage"], value["postimage_sha256"],
                      value.get('predecessor'), value.get('inventory'), value.get('inventory_sha256'))


INVENTORY_FIELDS = frozenset({'version', 'mode', 'epoch', 'objects', 'spaces', 'pending',
                               'registry_version', 'credential_count', 'sessions', 'oauth', 'registry_context', 'registry_key'})


def parse_transition_inventory(raw):
    """Closed, bounded transition evidence; hashes/identifiers, never secrets."""
    code = 'mode_inventory_corrupt'
    value = _decode(raw, INVENTORY_FIELDS, code, max_bytes=MAX_INVENTORY_BYTES)
    if (type(value['version']) is not int or value['version'] != 1 or value['mode'] not in ('on', 'off')
            or type(value['registry_version']) is not int or value['registry_version'] not in (0, 2, 3)):
        _deny(code)
    _positive(value['epoch'], code, zero=True)
    _positive(value['credential_count'], code, zero=True)
    if type(value['registry_key']) is not str or not value['registry_key'] or len(value['registry_key'].encode()) > 1024:
        _deny(code)
    if (value['registry_version'] == 3) != (type(value['registry_context']) is dict):
        _deny(code)
    if value['registry_version'] != 3 and value['registry_context'] is not None:
        _deny(code)
    for name in ('objects', 'spaces', 'pending', 'sessions', 'oauth'):
        if type(value[name]) is not list or len(value[name]) > MAX_INVENTORY_OBJECTS:
            _deny(code)
    for row in value['objects']:
        if (type(row) is not dict or set(row) != {'key', 'size', 'sha256'}
                or type(row['key']) is not str or not row['key'] or len(row['key'].encode()) > 1024):
            _deny(code)
        _positive(row['size'], code, zero=True)
        _digest(row['sha256'], code)
    keys = [r['key'] for r in value['objects']]
    if keys != sorted(set(keys)):
        _deny(code)
    for row in value['spaces']:
        if (type(row) is not dict or set(row) != {'space_id', 'kind'}
                or type(row['space_id']) is not str or not _SPACE_ID.fullmatch(row['space_id'])
                or row['kind'] not in ('ordinary', 'personal', 'mesh')):
            _deny(code)
    spaces = [r['space_id'] for r in value['spaces']]
    if spaces != sorted(set(spaces)):
        _deny(code)
    for name in ('pending', 'sessions', 'oauth'):
        items = value[name]
        if any(type(s) is not str or not s for s in items) or items != sorted(set(items)):
            _deny(code)
    return value


@dataclass(frozen=True, slots=True)
class ModeReceipt:
    operation_id: str
    record_etag: str
    postimage_sha256: str
    epoch: int
    mode: str

    def to_bytes(self) -> bytes:
        return canonical_bytes(dict(version=1, operation_id=self.operation_id,
                                    record_etag=self.record_etag,
                                    postimage_sha256=self.postimage_sha256,
                                    epoch=self.epoch, mode=self.mode))


def parse_receipt(raw: bytes) -> ModeReceipt:
    code = "mode_operation_corrupt"
    value = _decode(raw, _RECEIPT_FIELDS, code, max_bytes=MAX_RECEIPT_BYTES)
    if type(value['version']) is not int or value["version"] != 1 or value["mode"] not in ("on", "off"):
        _deny(code)
    return ModeReceipt(_uuid(value["operation_id"], code), _etag(value["record_etag"], code),
                       _digest(value["postimage_sha256"], code), _positive(value["epoch"], code),
                       value["mode"])


def verify_committed(record_bytes: bytes, revision: str, intent_bytes, receipt_bytes) -> ModeRecord:
    """The observed record is exactly its own receipted postimage at ``revision``.

    #1433: Core and Graph both check one observation with this, whatever the
    registry version; missing, unrelated or unreceipted evidence refuses.
    """
    code = "mode_operation_corrupt"
    record = parse_mode_record(record_bytes)
    if type(intent_bytes) is not bytes or type(receipt_bytes) is not bytes:
        _deny(code)
    intent, receipt = parse_intent(intent_bytes), parse_receipt(receipt_bytes)
    digest = sha256(record_bytes).hexdigest()
    if (intent.operation_id != record.operation_id or intent.postimage.encode("ascii") != record_bytes
            or intent.postimage_sha256 != digest
            or (receipt.operation_id, receipt.record_etag, receipt.postimage_sha256, receipt.mode, receipt.epoch)
            != (record.operation_id, _etag(revision, code), digest, record.mode, record.epoch)):
        _deny(code)
    return record


def intent_key(operation_id: str) -> str:
    return f"{INTENTS_PREFIX}{canonical_uuid(operation_id)}.json"


def receipt_key(operation_id: str) -> str:
    return f"{RECEIPTS_PREFIX}{canonical_uuid(operation_id)}.json"


def operation_from_key(key: str, prefix: str) -> str:
    """Operation ID named by an exact intent/receipt key; anything else is corrupt."""
    if type(key) is not str or not key.startswith(prefix) or not key.endswith(".json"):
        _deny("mode_operation_corrupt")
    return _uuid(key[len(prefix):-len(".json")], "mode_operation_corrupt")


# ─── Closed submission provenance of deferred work (§4.4, §7.5) ──────────────

SUBMISSION_FIELDS = frozenset({"caller_kind", "authorship_version", "declared_agent",
                               "local_actor_id", "origin_instance_id", "auth_mode",
                               "mode_epoch"})


def submission(declared_agent: str, origin_instance_id: str, mode_epoch: int) -> dict:
    """Closed provenance captured when a local caller submits deferred work."""
    return parse_submission(dict(caller_kind=CALLER_KIND, authorship_version=1,
                                 declared_agent=declared_agent,
                                 local_actor_id=local_actor_id(declared_agent),
                                 origin_instance_id=origin_instance_id,
                                 auth_mode="off", mode_epoch=mode_epoch))


def parse_submission(value) -> dict:
    code = "local_submission_invalid"
    if type(value) is not dict or set(value) != SUBMISSION_FIELDS:
        _deny(code)
    if (value["caller_kind"] != CALLER_KIND or value["authorship_version"] != 1
            or type(value["authorship_version"]) is not int or value["auth_mode"] != "off"):
        _deny(code)
    try:
        declared = declaration_value(value["declared_agent"])
    except LocalModeValueError:
        _deny(code)
    if _uuid(value["local_actor_id"], code) != local_actor_id(declared):
        _deny(code)
    _uuid(value["origin_instance_id"], code)
    _positive(value["mode_epoch"], code)
    return dict(value)


def job_mode(value) -> tuple:
    """``(auth_mode, mode_epoch)`` of deferred work: absent provenance is ``on``/0."""
    if value is None:
        return ("on", 0)
    if type(value) is dict and set(value) == {'auth_mode', 'mode_epoch'}:
        context = parse_job_context(value)
        return context['auth_mode'], context['mode_epoch']
    current = parse_submission(value)
    return (current["auth_mode"], current["mode_epoch"])


def parse_job_context(value):
    """Deployment epoch only; never authenticated or declared authorship."""
    code = 'local_submission_invalid'
    if (type(value) is not dict or set(value) != {'auth_mode', 'mode_epoch'}
            or value['auth_mode'] not in ('on', 'off')):
        _deny(code)
    _positive(value['mode_epoch'], code, zero=value['auth_mode'] == 'on')
    return dict(value)


def record_mode(record) -> tuple:
    """``(mode, epoch)`` of the current record; an absent record is ``on``/0."""
    return ("on", 0) if record is None else (record.mode, record.epoch)
