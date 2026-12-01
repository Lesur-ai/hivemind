"""Shared PUB-2 (#715) helpers kept after the store cutover (#1731).

The store-backed workflow (``publication_store``) applies approved revisions;
this module keeps the resumable reason vocabulary shown on the publication
page and the owned-await helper used by exact conditional writes.
"""
import asyncio


RESUMABLE = ('long_history_lost', 'long_failed', 'long_unavailable', 'authority_lost_after_commit')


async def _settled(call):
    """Await ``call`` to its own completion; a caller cancellation is re-raised only after."""
    task = asyncio.ensure_future(call)
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            if task.cancelled():
                raise
            cancelled = True
        except Exception:
            break
    if cancelled:
        if not task.cancelled():
            task.exception()  # Retrieved: the outcome is re-read by the next attempt.
        raise asyncio.CancelledError()
    return task.result()
