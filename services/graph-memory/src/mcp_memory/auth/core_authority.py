"""Hivemind LS3 (#1433): Core authority observed over Core's machine listener.

LOCAL MODIFICATION to the vendored Graph Memory runtime (see THIRD_PARTY_NOTICES.md).

With ``STORAGE_BACKEND=sqlite`` Core's registry and mode record live in Core's
private database. Graph never opens it and never reads a bucket: it asks Core
for one bounded, coherent copy of the exact bytes and keeps applying its own
strict parsers to them. The copy authorizes nothing by itself and is never
cached; every decision observes again. Contract and proofs:
DESIGN/hivemind/plans/PLAN-1433-local-authority-observation.md.
"""
import base64
import binascii
import json
import re
from contextvars import ContextVar
from dataclasses import dataclass
from hashlib import sha256

from hivemind_identity import local_mode_values as values

PATH = '/_internal/local/v1/observation'
MAX_REGISTRY_BYTES = 32 * 1024 * 1024
MAX_RESPONSE = 96 * 1024 * 1024
_REVISION = re.compile(r'[\x20-\x7e]{1,512}')

# The machine bearer a non-native Graph is validating (request) or was given
# with a job (in-memory only). Native Graph uses its configured transport.
credential = ContextVar('hivemind_core_authority_credential', default=None)


class AuthorityUnavailable(RuntimeError):
    """Fixed code: ``mode_changed`` or ``authority_unavailable``; no supplied value."""

    def __init__(self, code='authority_unavailable'):
        super().__init__(code)


def selected(settings) -> bool:
    """The local profile; authentication mode never takes part in this choice."""
    return getattr(settings, 'storage_backend', 's3') == 'sqlite'


@dataclass(frozen=True)
class Observation:
    context: tuple
    record: bytes | None
    revision: str | None
    registry: bytes | None = None
    registry_revision: str | None = None
    intent: bytes | None = None
    receipt: bytes | None = None


def observe(scope, *, bearer=None, settings=None) -> Observation:
    """One authenticated bounded request to Core; any doubt raises."""
    if settings is None:
        from ..config import get_settings
        settings = get_settings()
    secret = credential.get() if bearer is None else bearer
    if type(secret) is not str or not 1 <= len(secret.encode()) <= 4096 or scope not in ('mode', 'authority'):
        raise AuthorityUnavailable()
    import httpx
    body = bytearray()
    try:
        with httpx.Client(base_url=settings.hivemind_core_internal_url, trust_env=False,
                          follow_redirects=False, timeout=10) as client:
            with client.stream('POST', PATH, content=json.dumps({'version': 1, 'scope': scope}).encode(),
                               headers={'Authorization': 'Bearer ' + secret,
                                        'Content-Type': 'application/json'}) as response:
                if response.status_code != 200:
                    raise AuthorityUnavailable()
                for chunk in response.iter_bytes(chunk_size=65536):
                    body.extend(chunk)
                    if len(body) > MAX_RESPONSE:
                        raise AuthorityUnavailable()
    except AuthorityUnavailable:
        raise
    except Exception:
        raise AuthorityUnavailable() from None
    return parse(bytes(body), scope)


def _pairs(items):
    value = {}
    for key, item in items:
        if key in value:
            raise ValueError
        value[key] = item
    return value


def _reject(_value):
    raise ValueError


def _bytes(value, limit):
    if type(value) is not str or len(value) > (limit + 2) // 3 * 4:
        raise ValueError
    try:
        content = base64.b64decode(value.encode('ascii'), validate=True)
    except (binascii.Error, UnicodeEncodeError):
        raise ValueError from None
    # Canonical encoding only: the bytes are what Core read, nothing else.
    if len(content) > limit or base64.b64encode(content).decode('ascii') != value:
        raise ValueError
    return content


def _revision(value):
    if type(value) is not str or not _REVISION.fullmatch(value):
        raise ValueError
    return value


def parse(raw, scope) -> Observation:
    """Strict closed response; the record must be Core's admitted window."""
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=_pairs,
                           parse_float=_reject, parse_constant=_reject)
        fields = {'version', 'scope', 'context', 'record', 'intent', 'receipt'}
        if scope == 'authority':
            fields.add('registry')
        if (type(value) is not dict or set(value) != fields or type(value['version']) is not int
                or value['version'] != 1 or value['scope'] != scope):
            raise ValueError
        context = values.parse_job_context(value['context'])
        context = (context['auth_mode'], context['mode_epoch'])
        record = revision = parsed = None
        if value['record'] is not None:
            if type(value['record']) is not dict or set(value['record']) != {'content', 'revision'}:
                raise ValueError
            record = _bytes(value['record']['content'], values.MAX_RECORD_BYTES)
            revision = _revision(value['record']['revision'])
        intent, receipt = value['intent'], value['receipt']
        # Exactly the operation evidence of the observed record: a missing,
        # extra, unrelated or unreceipted one is ambiguous and refuses.
        if (record is None) != (intent is None) or (record is None) != (receipt is None):
            raise ValueError
        result = dict(context=context, record=record, revision=revision)
        if record is not None:
            intent = _bytes(intent, values.MAX_OPERATION_BYTES)
            receipt = _bytes(receipt, values.MAX_RECEIPT_BYTES)
            parsed = values.verify_committed(record, revision, intent, receipt)
            result.update(intent=intent, receipt=receipt)
        if scope == 'authority':
            registry = value['registry']
            if registry is not None:
                if type(registry) is not dict or set(registry) != {'content', 'revision', 'sha256'}:
                    raise ValueError
                content = _bytes(registry['content'], MAX_REGISTRY_BYTES)
                if sha256(content).hexdigest() != registry['sha256']:
                    raise ValueError
                result.update(registry=content, registry_revision=_revision(registry['revision']))
    except (ValueError, TypeError, UnicodeError, values.LocalModeValueError):
        raise AuthorityUnavailable() from None
    if values.record_mode(parsed) != context:
        # A durable record that is not Core's admitted window: a transition
        # happened under a live process; never decide on either half.
        raise AuthorityUnavailable('mode_changed')
    return Observation(**result)
