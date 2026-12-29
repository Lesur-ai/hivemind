"""The existing maintenance storage protocol: purpose-bound MID effects of a person or the instance policy."""

from .auth_mid import MidStorage, LIMIT
from .control_errors import ControlError


# Maintenance is sized from its observed packet/inventory; full snapshot
# copies keep their separate resource bounds.
COMPACTION_SNAPSHOT_BYTES = 512 * 1024 * 1024
# Reserve inventory memory as well as source bytes, instead of an arbitrary
# copy cap of 512 objects. Copies are streamed one at a time.
COMPACTION_OBJECT_OVERHEAD = 1024
# Raising sequential copy volume must not raise the inventory memory bound.
COMPACTION_SNAPSHOT_OBJECTS = 32 * 1024


class MaintenanceStorage(MidStorage):
    def _automatic(self):
        from .auth_compaction_policy import PolicyMaintenanceIdentity
        return type(self.identity) is PolicyMaintenanceIdentity

    async def preflight_compaction(self):
        if self._automatic():
            # The instance policy's compaction checks its inventory bound before
            # inference. The normal pre-copy check still closes drift after it.
            await self.list_objects(self.space + '/')

    async def list_objects(self, prefix, max_keys=0):
        if self.identity.purpose != 'compact' or prefix != self.space + '/':
            return await super().list_objects(prefix, max_keys)
        await self.guard()
        objects = await self.adapter.runtime.storage.list_exact_objects(prefix, max_objects=COMPACTION_SNAPSHOT_OBJECTS)
        bank = sum(o.key.startswith(self.space + '/bank/') and o.key.endswith('.md') for o in objects)
        required = 2 * bank + 1  # Apply, rollback and retained capture.
        available = required  # Sized from the observed inventory; the bounds below still apply.
        # No source filtering: copies still retain the complete observed prefix.
        if (len(objects) > COMPACTION_SNAPSHOT_OBJECTS or required > available or any(o.size > LIMIT for o in objects)
                or sum(max(o.size, COMPACTION_OBJECT_OVERHEAD) for o in objects) > COMPACTION_SNAPSHOT_BYTES):
            raise ControlError('control_capacity')
        return [dict(Key=o.key, Size=o.size) for o in objects][:max_keys or None]

    def key(self, key):
        # Compaction verifies its own retained preimage through the same view.
        if self.identity.purpose in ('compact', 'archive-retry') and type(key) is str and key.startswith('_backups/' + self.space + '/') and '..' not in key.split('/'):
            return
        return super().key(key)

    async def put(self, key, content, content_type='text/plain; charset=utf-8'):
        if self.identity.purpose == 'consolidate' and getattr(self, 'continuation', None) is not None:
            return await super().put(key, content, content_type)
        self.key(key)
        if key not in self.observations:
            await self.get(key)
        previous = self.observations[key]
        entry = await self._restore_entry(key, content)
        await self.adapter.commit(self.identity, self.space, self.selected, key, 'put', content,
            None if previous is None else previous.etag, None if previous is None else previous.content.decode(), trash_entry=entry)
        await self._readback(key, content)

    async def _readback(self, key, content):
        observed = await self.adapter.runtime.storage.read_exact_observation(key, max_bytes=LIMIT)
        if observed is None or observed.content != content.encode():
            raise ControlError('control_conflict')
        self._remember_observation(key, observed, check=False)

    async def _restore_entry(self, key, content):
        if self.identity.purpose != 'trash-restore' or not key.startswith(self.space + '/live/'):
            return None
        from .short_trash import entry_key, entry_id
        return await self.get(entry_key(self.space, entry_id(key, content)))

    async def put_create_once(self, key, content, content_type='text/plain; charset=utf-8'):
        # Also used for exact SHORT restoration; journal/trash retain create-once semantics.
        existing = await self.get(key)
        if existing is not None:
            return False
        await self.put(key, content, content_type)
        return True

    async def delete(self, key):
        if self.identity.purpose == 'consolidate' and getattr(self, 'continuation', None) is not None:
            return await super().delete(key)
        self.key(key)
        if key not in self.observations:
            await self.get(key)
        previous = self.observations[key]
        if previous is None:
            return
        content = previous.content.decode()
        entry = content if self.identity.purpose == 'trash-restore' and key.startswith(self.space + '/trash/') else None
        await self.adapter.commit(self.identity, self.space, self.selected, key, 'delete', content,
            previous.etag, content, trash_entry=entry)
        self._remember_observation(key, None, check=False)

    async def copy_object(self, source, target):
        if self.identity.purpose != 'compact':
            raise ControlError('control_input')
        self.key(source)
        await self.guard()
        observed = await self.adapter.runtime.storage.read_exact_observation(source, max_bytes=LIMIT)
        if observed is None:
            raise ControlError('control_conflict')
        copied = getattr(self, 'snapshot_bytes', 0) + len(observed.content)
        if copied > COMPACTION_SNAPSHOT_BYTES:
            raise ControlError('control_capacity')
        result = await self.copy_create_once(source, target, observed.content, observed.content)
        self.snapshot_bytes = copied
        return result
