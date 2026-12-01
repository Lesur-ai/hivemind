"""Retain actual SDK futures through caller cancellation and seal before close."""
import asyncio
from functools import partial


class OwnedCalls:
    def __init__(self, *, role=None):
        self.role = role
        self.pending = set()
        self.sealed = False
        self.unknown = False
        self.closing = None

    async def call(self, method, *args, _memory_effect=True, **kwargs):
        if self.sealed:
            raise RuntimeError('maintenance_storage_closed')
        name = getattr(method, '__name__', '')
        mutation = name in {'put_object', 'delete_object', 'copy_object', 'delete_objects', 'upload_file'}
        if type(_memory_effect) is not bool or (not _memory_effect and (
                self.role != 'graph' or kwargs.get('Key') != '_health_check/test.txt'
                or name not in {'put_object', 'delete_object'})):
            from .maintenance import MaintenanceError
            raise MaintenanceError('maintenance_input')
        from .selective_maintenance import effect_context, run_effect, object_scope
        dispatched = [False]
        def work():
            dispatched[0] = True
            return method(*args, **kwargs)
        if mutation and self.role:
            context = effect_context(self.role)
            work = partial(context.run, run_effect, self.role, object_scope(kwargs.get('Key')), work,
                           memory_effect=_memory_effect)
        future = asyncio.get_running_loop().run_in_executor(None, work)
        self.pending.add(future)
        def finished(value):
            self.pending.discard(value)
            error = None if value.cancelled() else value.exception()
            if value.cancelled() or (dispatched[0] and error is not None):
                self.unknown |= mutation and _memory_effect
        future.add_done_callback(finished)
        return await asyncio.shield(future)

    async def close(self, clients):
        self.sealed = True
        if self.closing is None:
            self.closing = asyncio.create_task(self._close(clients))
        cancelled = False
        while not self.closing.done():
            try:
                await asyncio.shield(self.closing)
            except asyncio.CancelledError:
                cancelled = True
        self.closing.result()
        if cancelled:
            raise asyncio.CancelledError

    async def _close(self, clients):
        await asyncio.gather(*(asyncio.shield(f) for f in tuple(self.pending)),
                                        return_exceptions=True)
        # Drain even on caller cancellation; the lifecycle guard owns this closer.
        from .asgi_lifespan import run_finalizers
        unique = []
        for client in clients:
            if client is not None and all(client is not c for c in unique):
                unique.append(client)
        failure = await run_finalizers(*(lambda c=c: asyncio.to_thread(c.close) for c in unique))
        if failure is not None:
            raise failure
        if self.unknown:
            raise RuntimeError('maintenance_storage_unknown')
