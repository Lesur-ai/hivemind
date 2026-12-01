"""Process-owned operational database; provisioning is an explicit CLI action."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
from typing import Generic, TypeVar
from uuid import UUID, uuid4

from hivemind_storage.operational import OperationalStore, PersistenceState, StoreStatus
from hivemind_storage.sqlite import StoreError, _private, _local_filesystem

T = TypeVar('T')
DATABASE = 'operational.db'
MARKER = 'instance.json'
_runtime: OperationalRuntime | None = None


def get_operational_runtime() -> OperationalRuntime:
    if _runtime is None:
        raise StoreError('operational_not_started')
    return _runtime


def operational_directory(settings) -> Path:
    # Deliberately independent of object backend, auth mode and analytics flag.
    try:
        path = Path(settings.operational_directory)
        if not path.is_absolute() or path.resolve(strict=True) != path:
            raise StoreError('operational_directory')
        _private(path.stat(), directory=True)
        _local_filesystem(path)
        return path
    except (OSError, TypeError, ValueError):
        raise StoreError('operational_directory') from None


def _instance(directory: Path) -> str:
    try:
        fd = os.open(directory / MARKER, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            _private(os.fstat(fd))
            raw = os.read(fd, 1025)
        finally:
            os.close(fd)
        value = json.loads(raw)
        if (len(raw) > 1024 or type(value) is not dict or set(value) != {'version', 'instance_id'}
                or type(value['version']) is not int or value['version'] != 1
                or str(UUID(value['instance_id'])) != value['instance_id']):
            raise ValueError
        return value['instance_id']
    except (OSError, ValueError, TypeError, AttributeError):
        raise StoreError('operational_identity') from None


def initialize(settings) -> None:
    """Provision once. A marker without its DB is an incomplete/unsafe install."""
    directory = operational_directory(settings)
    if not (directory / MARKER).exists():
        if any(directory.iterdir()) or _local_filesystem(directory) == 'overlay':
            raise StoreError('operational_initialize')
        marker = json.dumps({'version': 1, 'instance_id': str(uuid4())}).encode()
        fd = os.open(directory / MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(marker)
                stream.flush()
                os.fsync(stream.fileno())
            parent = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        except BaseException:
            # Preserve the marker on partial initialization; no recovery retry.
            raise
        create = True
    else:
        create = False
    store = OperationalStore(directory / DATABASE, deployment_id=_instance(directory), create=create)
    store.close()


@dataclass(frozen=True, slots=True)
class ReconciliationToken:
    process_epoch: str
    generation: int


class Operation(Generic[T]):
    def __init__(self, future: asyncio.Future[T]):
        self._future = future

    @property
    def done(self) -> bool:
        return self._future.done()

    async def wait(self) -> T:
        return await asyncio.shield(self._future)


class OperationalRuntime:
    """Retain handles through cancellation; never discard an unknown outcome."""
    def __init__(self, settings):
        self.settings = settings
        self.store: OperationalStore | None = None
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='operational')
        self._pending = set()
        self._sealed = False
        self._open_task = None
        self._close_task = None
        self._reconciled = False
        self._generation = 0
        self._resets_pending = 0
        self._startup_failure = False

    @property
    def status(self) -> StoreStatus:
        if self._startup_failure:
            return StoreStatus(PersistenceState.DEGRADED, 'validation_failed', '', '')
        if self.store is None:
            return StoreStatus(PersistenceState.RECONCILING, 'not_validated', '', '')
        status = self.store.status
        if status.state is PersistenceState.DEGRADED:
            return status
        if self._sealed:
            return replace(status, state=PersistenceState.DEGRADED, code='closed')
        return status if self._reconciled else replace(status, state=PersistenceState.RECONCILING, code='sources_not_reconciled')

    async def start(self) -> None:
        if self._sealed:
            raise StoreError('operational_closed')
        if self._open_task is None:
            self._open_task = asyncio.create_task(self._open())
        await asyncio.shield(self._open_task)

    async def _open(self):
        global _runtime
        def open_store():
            directory = operational_directory(self.settings)
            return OperationalStore(directory / DATABASE, deployment_id=_instance(directory))
        try:
            self.store = await asyncio.get_running_loop().run_in_executor(self._executor, open_store)
        except BaseException:
            self._startup_failure = True
            raise
        _runtime = self

    @property
    def reconciliation_token(self) -> ReconciliationToken:
        if self.store is None or self._sealed or self._resets_pending:
            raise StoreError('operational_reconciliation')
        return ReconciliationToken(self.store.process_epoch, self._generation)

    def mark_reconciled(self, *, token: ReconciliationToken) -> None:
        if type(token) is not ReconciliationToken or token != self.reconciliation_token:
            raise StoreError('operational_reconciliation')
        self._reconciled = True

    def begin(self, method: str, *args, **kwargs) -> Operation:
        if self._sealed or self.store is None:
            raise StoreError('operational_closed')
        if method not in {'catalog', 'catalog_page', 'put_catalog', 'remove_catalog', 'retire_source_observations', 'bind_source', 'put_observation',
                          'source_epoch', 'observations', 'append_pending', 'append_pending_batch', 'pending',
                          'pending_stats', 'exported', 'acknowledge_export', 'prune_exported',
                          'checkpoint', 'apply_projection', 'projection_rows', 'reset_projection', 'reset_catalog',
                          'reset_derived', 'capture'}:
            raise StoreError('operational_input')
        # One worker plus bounded admission, no unbounded executor submission.
        if len(self._pending) >= 16:
            raise StoreError('operational_busy')
        reset = method in {'reset_projection', 'reset_catalog', 'reset_derived'}
        if reset:
            # Invalidate passes begun before admission, even when a reset fails.
            self._generation += 1
            self._resets_pending += 1
            self._reconciled = False
        function = getattr(self.store, method)
        future = asyncio.get_running_loop().run_in_executor(self._executor, lambda: function(*args, **kwargs))
        self._pending.add(future)
        def finished(value):
            self._pending.discard(value)
            if reset:
                self._resets_pending -= 1
            if not value.cancelled():
                value.exception()  # Retrieve unobserved errors; handle retains them.
        future.add_done_callback(finished)
        return Operation(future)

    async def close(self) -> None:
        self._sealed = True
        if self._close_task is None:
            self._close_task = asyncio.create_task(self._close())
        await asyncio.shield(self._close_task)

    async def _close(self):
        global _runtime
        try:
            if self._open_task is not None:
                try:
                    await asyncio.shield(self._open_task)
                except StoreError:
                    # A failed validation acquired no store; cleanup can still
                    # release the process slot while startup remains refused.
                    if self.store is not None:
                        raise
            await asyncio.gather(*(asyncio.shield(f) for f in tuple(self._pending)), return_exceptions=True)
            if self.store is not None:
                await asyncio.get_running_loop().run_in_executor(self._executor, self.store.close)
        finally:
            self._executor.shutdown(wait=True)
            if _runtime is self:
                _runtime = None


def main() -> None:
    import argparse
    from live_mem.config import get_settings
    parser = argparse.ArgumentParser(description='Provision the private operational volume once')
    parser.add_argument('--initialize', action='store_true', required=True)
    parser.parse_args()
    try:
        initialize(get_settings())
    except (StoreError, OSError):
        raise SystemExit('operational_initialization_failed') from None
    print('Operational store verified')


if __name__ == '__main__':
    main()
