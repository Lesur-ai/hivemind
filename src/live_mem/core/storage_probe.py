"""One process-local witness of the S3 contract memory storage needs (#1827).

Create, exact readback, coherent LIST, replace with a new ETag, delete and
read-after-delete, sent with the conditions production sends. A provider that
ignores those conditions qualifies: Hivemind serializes its own effects (#1826).

A refusal carries the provider feature that failed (`reason`, one code per
feature) and the witness step that observed it (`step`, logged only).
docs/S3_DESTINATION_ADMISSION.md lists both.
"""
import asyncio
from dataclasses import dataclass
import logging
from uuid import uuid4

_BOUND = 65536


@dataclass(frozen=True)
class ProbeResult:
    qualified: bool
    reason: str | None
    namespace: str


class _Refusal(Exception):
    pass


class StorageProbe:
    """A single attempt; failures and unknown effects never trigger a retry."""
    def __init__(self, storage):
        self.storage = storage
        self._task = None

    async def establish(self):
        if self._task is None:
            self._task = asyncio.create_task(self._probe())
        # A cancelled caller cannot abandon an in-flight conditional mutation.
        return await asyncio.shield(self._task)

    async def drain(self):
        if self._task is None:
            return
        cancelled = False
        while not self._task.done():
            try:
                await asyncio.shield(self._task)
            except asyncio.CancelledError:
                cancelled = True
        result = self._task.result()
        if cancelled:
            raise asyncio.CancelledError
        return result

    async def _probe(self):
        storage = self.storage
        prefix = '_system/storage-probes/' + str(uuid4()) + '/'
        key = prefix + 'conditional.json'
        first, second = b'{"generation":1}', b'{"generation":2}'
        reason, step = None, 'binding'
        try:
            async def listed():
                return [row.key for row in await storage.list_exact_objects(prefix, max_objects=2)]
            if await listed():
                raise _Refusal('storage_qualification_binding')
            async def read():
                return await storage.read_exact_bytes(key, max_bytes=_BOUND)
            # #1827: the exact calls Hivemind sends must succeed and read back; no step
            # requires the provider to refuse a stale or duplicate write.
            step = 'create'
            await storage.begin_conditional_put(key, first, max_bytes=_BOUND,
                content_type='application/json', if_none_match='*').wait_local()
            if await read() != first:
                raise _Refusal('storage_readback_unqualified')
            initial = await storage.read_exact_observation(key, max_bytes=_BOUND)
            if initial is None or initial.content != first:
                raise _Refusal('storage_readback_unqualified')
            step = 'list'
            if await listed() != [key]:
                raise _Refusal('storage_list_unqualified')
            step = 'replace'
            await storage.begin_conditional_put(key, second, max_bytes=_BOUND,
                content_type='application/json', if_match=initial.etag).wait_local()
            current = await storage.read_exact_observation(key, max_bytes=_BOUND)
            if current is None or current.content != second or current.etag == initial.etag:
                raise _Refusal('storage_replace_unqualified')
            step = 'delete'
            await storage.begin_conditional_delete(key, if_match=current.etag).wait_local()
            if await read() is not None:
                raise _Refusal('storage_delete_readback_unqualified')
            step = 'list_after_delete'
            if await listed():
                raise _Refusal('storage_list_unqualified')
        except _Refusal as error:
            reason = str(error)
        except Exception:
            # Unknown effect: keep the namespace intact and never log SDK detail.
            reason = 'storage_qualification_pending'
        logger = logging.getLogger(__name__)
        (logger.info if reason is None else logger.warning)(
            'storage_qualification code=%s step=%s probe_namespace=%s',
            reason or 'qualified', step if reason else 'complete', prefix)
        return ProbeResult(reason is None, reason, prefix)
