"""Private operator bindings; ordinary metadata contains only opaque IDs.

The effective environment is also captured by the existing encrypted D2b owner
receipt. This module never persists credentials or selects a destructive effect.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import logging
import re
import traceback
from uuid import UUID
from urllib.parse import urlsplit

from hivemind_inference.config import merged_environment

ENV_NAME = "HIVEMIND_GRAPH_SECRET_REFS"
REF_ERROR = "Graph secret reference is unavailable or inconsistent."
_active_secrets = ContextVar("graph_reference_secrets", default=())
_JSON_ASCII_ESCAPE = re.compile(r"\\+(?:u00([0-9a-fA-F]{2})|(/))")


class GraphSecretRefError(ValueError):
    def __init__(self):
        super().__init__(REF_ERROR)


def _closed_object(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise GraphSecretRefError()
        value[key] = item
    return value


def parse_reference_metadata(text):
    """Check raw reference metadata before JSON Mapping can hide duplicates."""
    try:
        if type(text) is not str:
            raise GraphSecretRefError()
        has_ref = duplicate = False
        def inspect(pairs):
            nonlocal has_ref, duplicate
            value = {}
            for key, item in pairs:
                if key in value:
                    duplicate = True
                if key == "graph_memory" and isinstance(item, dict) and "secret_ref" in item:
                    has_ref = True
                value[key] = item
            return value
        value = json.loads(text, object_pairs_hook=inspect)
        if not has_ref:
            return None  # Keep ordinary legacy binding interpretation unchanged.
        if duplicate or len(text.encode("utf8")) > 1024 * 1024:
            raise GraphSecretRefError()
        return value
    except Exception:
        raise GraphSecretRefError() from None


def validate_graph_reference(space_id, block):
    """Pure metadata validation, independent of derived Graph availability."""
    try:
        ref = block["secret_ref"]
        if (type(ref) is not str or str(UUID(ref)) != ref
                or block.get("token") != "" or block.get("binding") != "explicit"):
            raise GraphSecretRefError()
        binding = {"space_id": space_id, "url": block.get("url"),
                   "memory_id": block.get("memory_id")}
        if any(type(v) is not str or not v or len(v) > 4096 for v in binding.values()):
            raise GraphSecretRefError()
        url = urlsplit(binding["url"])
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username is not None or url.password is not None
                or url.query or url.fragment or url.port == 0
                or any(ord(c) < 33 or ord(c) == 127 or c.isspace() for c in binding["url"])):
            raise GraphSecretRefError()
        return ref, binding
    except Exception:
        raise GraphSecretRefError() from None


def resolve_graph_secret(space_id, block):
    """Resolve an exact private binding only at the Graph client boundary.

    Presence selects reference mode, even for malformed or empty values. No raw
    token, embedded fallback, arbitrary environment name or caller path lookup.
    """
    try:
        ref, binding = validate_graph_reference(space_id, block)
        raw = merged_environment(".env").get(ENV_NAME)
        if type(raw) is not str or not raw or len(raw.encode("utf8")) > 1024 * 1024:
            raise GraphSecretRefError()
        refs = json.loads(raw, object_pairs_hook=_closed_object)
        if (type(refs) is not dict or len(refs) > 256
                or any(type(k) is not str or str(UUID(k)) != k for k in refs)):
            raise GraphSecretRefError()
        envelope = refs.get(ref)
        if (type(envelope) is not dict or set(envelope) != {
                "version", "space_id", "url", "memory_id", "secret"}
                or type(envelope["version"]) is not int or envelope["version"] != 1
                or any(envelope[k] != v or type(envelope[k]) is not str
                       for k, v in binding.items())):
            raise GraphSecretRefError()
        secret = envelope["secret"]
        if (type(secret) is not str or not 16 <= len(secret) <= 4096
                or re.fullmatch(r"[A-Za-z0-9._~+/\-]+=*", secret) is None
                or secret == "__embedded__"
                or any(secret in v for v in (*binding.values(), ref))):
            raise GraphSecretRefError()
        return secret
    except Exception:
        # JSON/UUID/ENV errors can contain private input; none escape this seam.
        raise GraphSecretRefError() from None


def redact_reference(value, secret):
    """Scrub diagnostic reflections, including SDK JSON/repr ASCII escapes."""
    if isinstance(value, str):
        safe = value.replace(secret, "[redacted]")
        if "\\" not in safe:
            return safe
        shadow = _JSON_ASCII_ESCAPE.sub(
            lambda m: chr(int(m[1], 16)) if m[1] else "/", safe)
        if secret not in shadow:
            return safe
        escapes = list(_JSON_ASCII_ESCAPE.finditer(safe))
        def original_offset(index):
            removed = 0
            for match in escapes:
                if index <= match.start() - removed:
                    break
                removed += match.end() - match.start() - 1
            return index + removed
        spans = []
        start = shadow.find(secret)
        while start >= 0:
            spans.append((original_offset(start), original_offset(start + len(secret))))
            start = shadow.find(secret, start + len(secret))
        for start, end in reversed(spans):
            safe = safe[:start] + "[redacted]" + safe[end:]
        return safe
    if isinstance(value, dict):
        return {redact_reference(k, secret): redact_reference(v, secret)
                for k, v in value.items()}
    if isinstance(value, list):
        return [redact_reference(v, secret) for v in value]
    if isinstance(value, tuple):
        return tuple(redact_reference(v, secret) for v in value)
    return value


def _reflects_secret(value, secret):
    if isinstance(value, str):
        return redact_reference(value, secret) != value
    if isinstance(value, dict):
        return any(_reflects_secret(k, secret) or _reflects_secret(v, secret)
                   for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return any(_reflects_secret(v, secret) for v in value)
    return False


def _install_log_redaction():
    # MCP logs received SSE bodies and exceptions before returning to the bridge.
    # A scoped ContextVar covers inherited transport tasks without muting logs,
    # changing handlers, or affecting concurrent legacy/unrelated requests.
    previous = logging.getLogRecordFactory()
    if getattr(previous, "_graph_reference_redaction", False):
        return

    def factory(*args, **kwargs):
        record = previous(*args, **kwargs)
        secrets = _active_secrets.get()
        if secrets:
            def scrub(value):
                for secret in secrets:
                    value = redact_reference(value, secret)
                return value

            try:
                message = record.getMessage()
            except Exception:
                message = "Graph reference log message unavailable [redacted]."
            record.msg = scrub(message)
            record.args = ()
            if record.exc_info:
                record.exc_text = scrub("".join(traceback.format_exception(*record.exc_info)))
                record.exc_info = None
            elif record.exc_text:
                record.exc_text = scrub(record.exc_text)
            if record.stack_info:
                record.stack_info = scrub(record.stack_info)
            # Preserve annotations from a pre-existing record factory safely.
            for key, value in tuple(record.__dict__.items()):
                if isinstance(value, (str, dict, list, tuple)):
                    record.__dict__[key] = scrub(value)
        return record

    factory._graph_reference_redaction = True
    logging.setLogRecordFactory(factory)


@contextmanager
def reference_context(secret):
    _install_log_redaction()
    token = _active_secrets.set((*_active_secrets.get(), secret))
    try:
        yield
    finally:
        _active_secrets.reset(token)


class ReferenceClient:
    """Private-reference boundary over the client; cancellation stays visible."""
    def __init__(self, client, secret):
        self._client, self._secret = client, secret

    async def _call(self, method, *args):
        with reference_context(self._secret):
            try:
                result = await getattr(self._client, method)(*args)
                if _reflects_secret(result, self._secret):
                    # Never rewrite document IDs/filenames before a destructive
                    # consumer. A reflected credential invalidates the response.
                    raise ConnectionError("Graph reference response refused.")
                return result
            except Exception:
                raise ConnectionError("Graph reference request failed.") from None

    async def call_tool(self, tool_name, arguments):
        return await self._call("call_tool", tool_name, arguments)

    async def call_library_tool(self, tool_name, arguments):
        # An explicit reference retains its own MCP credential and reflection
        # guard; it never opts into the embedded machine-only catalogue route.
        return await self.call_tool(tool_name, arguments)

    async def call_tools_batch(self, calls, on_result=None):
        if on_result is None:
            return await self._call("call_tools_batch", calls)

        def deliver(index, reply):
            # The refusal of a whole result cannot recall a reply already handed on, so each
            # reply gets the same reflection check first: a reflected credential never reaches
            # the caller, and the batch is refused as a whole afterwards.
            if not _reflects_secret(reply, self._secret):
                on_result(index, reply)

        return await self._call("call_tools_batch", calls, deliver)
