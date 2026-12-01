"""#1723 startup witness; #1827 minimum contract that requires no provider refusal."""
import asyncio
from types import SimpleNamespace
import pytest

from live_mem.core.storage import ExactStorageIOError


class ExactStorage:
    def __init__(self, fault=None):
        self.objects, self.fault, self.calls, self.serial = {}, fault, [], 0

    async def list_exact_objects(self, prefix, *, max_objects):
        self.calls.append(('list', prefix))
        if self.fault == 'collision':
            return (SimpleNamespace(key=prefix + 'foreign'),)
        keys = [k for k in self.objects if k.startswith(prefix)]
        if self.fault == 'list-missing' and self.serial == 1:
            keys = []  # an incomplete inventory right after a create
        if self.fault == 'list-stale' and self.serial == 2 and not keys:
            keys = [prefix + 'conditional.json']  # a deleted key still listed
        return tuple(SimpleNamespace(key=k) for k in keys)

    async def read_exact_bytes(self, key, *, max_bytes):
        self.calls.append(('read', key))
        if self.fault == 'readback' and key not in self.objects and self.serial >= 2:
            return b'stale'
        if self.fault == 'create-readback' and self.serial == 1:
            return b'corrupt'
        value = self.objects.get(key)
        return None if value is None else value[0]

    async def read_exact_observation(self, key, *, max_bytes):
        value = self.objects.get(key)
        return None if value is None else SimpleNamespace(content=value[0], etag=value[1])

    async def read_exact_attributes(self, key, *, if_match):
        value = self.objects.get(key)  # explicit ETag comparison, like the S3 facade
        return None if value is None or value[1] != if_match else dict(content_type='application/json', metadata={})

    def begin_conditional_put(self, key, data, *, max_bytes, content_type, if_match=None, if_none_match=None):
        storage = self
        class Handle:
            async def wait_local(self):
                storage.calls.append(('put', key))
                if storage.fault == 'transport':
                    raise TimeoutError('private-backend-detail')
                previous = storage.objects.get(key)
                invalid = (if_none_match == '*' and previous is not None or
                           if_match is not None and (previous is None or previous[1] != if_match))
                if storage.fault == 'refuse-replace' and if_match is not None:
                    invalid = True  # refuses a write whose precondition holds
                if invalid and storage.fault != 'ignore':
                    raise ExactStorageIOError('exact_io_condition_failed')
                if storage.fault == 'replace' and if_match is not None and not invalid:
                    return  # acknowledged, never applied
                storage.serial += 1
                storage.objects[key] = (data, str(storage.serial))
        return Handle()

    def begin_conditional_delete(self, key, *, if_match):
        storage = self
        class Handle:
            async def wait_local(self):
                storage.calls.append(('delete', key))
                previous = storage.objects.get(key)
                if (previous is None or previous[1] != if_match) and storage.fault != 'ignore':
                    raise ExactStorageIOError('exact_io_condition_failed')
                if storage.fault == 'delete':
                    return  # acknowledged, never applied
                storage.objects.pop(key, None)
        return Handle()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [None, 'ignore'])
async def test_probe_is_once_per_process_and_cleans_only_its_owned_object(fault, caplog):
    """A provider that honors conditions and one that ignores them (QNAP Qobjects) both qualify."""
    from live_mem.core.storage_probe import StorageProbe
    caplog.set_level('INFO')
    storage = ExactStorage(fault)
    storage.objects['foreign'] = (b'keep', 'foreign-etag')
    probe = StorageProbe(storage)
    result = await probe.establish()
    assert result.qualified and result.reason is None
    assert f'storage_qualification code=qualified step=complete probe_namespace={result.namespace}' in caplog.text
    assert storage.objects == {'foreign': (b'keep', 'foreign-etag')}
    assert [call[0] for call in storage.calls if call[0] in ('put', 'delete')] == ['put', 'put', 'delete']
    calls = list(storage.calls)
    assert await probe.establish() == result and storage.calls == calls


@pytest.mark.asyncio
@pytest.mark.parametrize(('fault', 'reason', 'step'), [
    ('collision', 'storage_qualification_binding', 'binding'),
    ('create-readback', 'storage_readback_unqualified', 'create'),
    ('list-missing', 'storage_list_unqualified', 'list'),
    ('replace', 'storage_replace_unqualified', 'replace'),
    ('refuse-replace', 'storage_qualification_pending', 'replace'),
    ('delete', 'storage_delete_readback_unqualified', 'delete'),
    ('readback', 'storage_delete_readback_unqualified', 'delete'),
    ('list-stale', 'storage_list_unqualified', 'list_after_delete'),
    ('transport', 'storage_qualification_pending', 'create'),
])
async def test_probe_failure_is_not_retried_or_cleaned(fault, reason, step, caplog):
    from live_mem.core.storage_probe import StorageProbe
    storage = ExactStorage(fault)
    probe = StorageProbe(storage)
    result = await probe.establish()
    assert not result.qualified and result.reason == reason
    # One code per failing feature, and the log names the step that saw it.
    assert f'storage_qualification code={reason} step={step} probe_namespace={result.namespace}' in caplog.text
    retained, calls = dict(storage.objects), list(storage.calls)
    assert await probe.establish() == result
    assert storage.objects == retained and storage.calls == calls
    assert 'private-backend-detail' not in caplog.text


@pytest.mark.asyncio
async def test_cancelled_waiter_drains_its_single_owned_probe():
    from live_mem.core.storage_probe import StorageProbe
    entered, release = asyncio.Event(), asyncio.Event()
    class DelayedStorage(ExactStorage):
        def __init__(self):
            super().__init__()
            self.first = True
        def begin_conditional_put(self, *args, **kwargs):
            handle = super().begin_conditional_put(*args, **kwargs)
            if not self.first:
                return handle
            self.first = False
            class Delayed:
                async def wait_local(self):
                    entered.set()
                    await release.wait()
                    await handle.wait_local()
            return Delayed()
    storage = DelayedStorage()
    probe = StorageProbe(storage)
    waiter = asyncio.create_task(probe.establish())
    await entered.wait()
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    await probe.drain()
    assert (await probe.establish()).qualified
    assert storage.objects == {}

    entered, release = asyncio.Event(), asyncio.Event()
    storage = DelayedStorage()
    probe = StorageProbe(storage)
    waiter = asyncio.create_task(probe.establish())
    await entered.wait()
    drainer = asyncio.create_task(probe.drain())
    await asyncio.sleep(0)
    drainer.cancel()
    await asyncio.sleep(0)
    assert not drainer.done()  # cancellation cannot abandon the in-flight PUT
    release.set()
    assert (await waiter).qualified
    with pytest.raises(asyncio.CancelledError):
        await drainer
    assert storage.objects == {}
