"""Strict UTF-8/JSON decoding boundary before irreversible Mapping information loss.

Duplicate keys, floats, NaN/Infinity, excessive depth or size and invalid UTF-8 are
refused with fixed codes. Relocated unchanged from the retired registry_json (#1731).
"""
import json

from ._directory_validation import deny

MAX_BYTES = 32 * 1024 * 1024
MAX_DEPTH = 20
MAX_NODES = 250000


def registry_budget(root, *, list_limit=2000, string_limit=4096):
    stack = [(root, 0)]
    nodes = 0
    while stack:
        item, depth = stack.pop()
        nodes += 1
        if depth > MAX_DEPTH or nodes > MAX_NODES:
            deny("registry_tree_capacity")
        if type(item) is dict:
            if len(item) > 64:
                deny("registry_object_capacity")
            for key, value in item.items():
                if type(key) is not str or len(key) > 128:
                    deny("registry_key")
                try:
                    key.encode("utf-8")
                except UnicodeError:
                    deny("registry_unicode")
                stack.append((value, depth+1))
        elif type(item) is list:
            if len(item) > list_limit:
                deny("registry_list_capacity")
            stack.extend((value, depth+1) for value in item)
        elif type(item) is str:
            if len(item) > string_limit:
                deny("registry_string_capacity")
            try:
                item.encode("utf-8")
            except UnicodeError:
                deny("registry_unicode")
        elif type(item) is int:
            if not 0 <= item <= 2**63-1:
                deny("registry_integer")
        elif item is not None and type(item) is not bool:
            deny("registry_scalar")


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            deny("registry_duplicate_key")
        result[key] = value
    return result


def _unsupported_scalar(_):
    deny("registry_scalar")


def _scan_depth(text):
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_DEPTH+1:
                deny("registry_tree_capacity")
        elif char in "]}":
            depth -= 1
    # Syntax and balanced delimiters are still checked by the JSON decoder.


def _decode_registry_document(raw_bytes):
    """Strict byte decoding only; callers must close the complete record fieldset."""
    if type(raw_bytes) is not bytes:
        deny("registry_bytes_type")
    if len(raw_bytes) > MAX_BYTES:
        deny("registry_bytes_capacity")
    try:
        text = raw_bytes.decode("utf-8", errors="strict")
    except UnicodeError:
        deny("registry_utf8")
    _scan_depth(text)
    try:
        raw = json.loads(text, object_pairs_hook=_pairs, parse_float=_unsupported_scalar,
                         parse_constant=_unsupported_scalar)
    except (json.JSONDecodeError, RecursionError, UnicodeError):
        deny("registry_json")
    except ValueError as error:
        # Fixed-code validator failures must keep their own precise refusal.
        from .values import IdentityValidationError
        if isinstance(error, IdentityValidationError):
            raise
        deny("registry_json")
    return raw
