"""Exact-byte storage I/O primitives shared by storage and store memory effects.

Relocated from the retired ``auth_journal_io`` (#1731). Local completion never
proves remote settlement; error codes are fixed and never carry backend
diagnostics or payload.
"""
from __future__ import annotations

import asyncio

_ERROR_CODES = frozenset({
    "exact_io_backend", "exact_io_body", "exact_io_bound", "exact_io_bytes",
    "exact_io_chunk", "exact_io_closed", "exact_io_content_type", "exact_io_key",
    "exact_io_length", "exact_io_limit", "journal_bytes", "journal_conflict",
    "exact_io_etag", "exact_io_condition", "exact_io_condition_failed", "exact_io_inventory", "exact_io_inventory_capacity",
    "journal_context", "journal_digest", "journal_handle", "journal_missing",
    "journal_prepare_identity", "journal_readback", "journal_reference",
    "journal_role", "journal_unknown",
    "exact_io_generation_closed",
    "exact_io_generation_route",
    "exact_io_root_closed", "exact_io_root_handle",
    "fresh_install_target", "fresh_install_bucket_unknown",
    "fresh_install_bucket_exists",
})


class ExactStorageIOError(RuntimeError):
    """Fixed public error code, never backend diagnostics or payload."""


async def _wait_exact_read(future):
    """Await one owned SDK call; cancelling the awaiter never cancels the call."""
    return await asyncio.shield(future)


def sanitized_work(call):
    """Sanitize at the producer, before any Future can retain a raw exception."""
    code = None
    try:
        result = call()
    except ExactStorageIOError as exc:
        code = str(exc)
        if code not in _ERROR_CODES:
            code = "exact_io_backend"
    except Exception:
        code = "exact_io_backend"
    if code is not None:
        # Outside the except suite: the raw exception is not chained or retained.
        raise ExactStorageIOError(code)
    return result


class LocalPutHandle:
    """One owned local call; cancellation of awaiters does not cancel the call."""

    def __init__(self, owner, future, *, submitted_key=None):
        self._owner = owner
        self._future = future
        self._submitted_key = submitted_key

    @property
    def submitted_key(self):
        return self._submitted_key

    @property
    def local_done(self):
        return self._future.done()

    async def wait_local(self):
        await asyncio.shield(self._future)

    def __repr__(self):
        return f"LocalPutHandle(local_done={self.local_done})"


async def _finish_local(futures):
    """Retain ownership until local work ends, even under repeated cancellation."""
    cancelled = False
    for future in tuple(futures):
        while not future.done():
            try:
                await asyncio.shield(future)
            except asyncio.CancelledError:
                cancelled = True
            except Exception:
                break
        if not future.cancelled():
            future.exception()
    return cancelled


async def walk_exact(storage, prefix, *, page_keys=1000):
    """Every object under ``prefix`` in key order, one physical page at a time (#3748).

    Built on ``list_exact_page``: each page starts after the last returned key,
    so no object count bounds the walk. A key outside the prefix, a key that does
    not increase, or a truncated page with no row is refused fail-closed. Nothing
    is held between pages except the caller's own projection.
    """
    after = ''
    while True:
        rows, more = await storage.list_exact_page(prefix, start_after=after, max_keys=page_keys)
        for row in rows:
            if type(row.key) is not str or not row.key.startswith(prefix) or row.key <= after:
                raise ExactStorageIOError('exact_io_inventory')
            after = row.key
            yield row
        if not more:
            return
        if not rows:
            raise ExactStorageIOError('exact_io_inventory')
