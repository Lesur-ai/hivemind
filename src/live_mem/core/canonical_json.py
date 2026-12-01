"""Canonical JSON bytes for request digests and retry receipts.

Relocated from the retired ``auth_registry_journal`` (#1731): sorted keys,
compact separators, UTF-8, no NaN/Infinity, at most ``strict_json.MAX_BYTES``.
"""
import json
from dataclasses import asdict

from hivemind_identity.strict_json import MAX_BYTES


class EncodingRefusal(RuntimeError):
    """Fixed refusal (``journal_document``); never carries the rejected value."""


def encode(value):
    if hasattr(value, "__dataclass_fields__"):
        value = asdict(value)
    try:
        data = json.dumps(value, sort_keys=True, separators=(",", ":"),
                          ensure_ascii=False, allow_nan=False).encode("utf8")
    except (TypeError, ValueError, UnicodeError):
        data = None
    if data is None or len(data) > MAX_BYTES:
        raise EncodingRefusal("journal_document")
    return data
