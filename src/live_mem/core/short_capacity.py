"""Reserve room for native SHORT consumers before creating another active note."""

from collections import OrderedDict

from hivemind_authority.loader import offload_read
from hivemind_authority.protocol import StoreError

from .control_errors import ControlError
from .exact_io import ExactStorageIOError


# MID can observe 512 objects / 32 MiB across notes, bank and space metadata.
# Keep capacity available for its non-SHORT inputs.
MAX_ACTIVE_OBJECTS = 480
MAX_ACTIVE_BYTES = 16 * 1024**2
MAX_NOTE_BYTES = 1024**2
MAX_TRACKED_SPACES = 64


class ShortCapacityRefused(ControlError):
    """New active note refused before an attempt was recorded or submitted."""

    def __init__(self, reason):
        super().__init__('short_capacity')
        self.reason = reason


class LiveNoteCapacity:
    def __init__(self, runtime):
        self.runtime = runtime
        self._cursors = OrderedDict()

    async def check(self, space_id, key, size):
        """Check prospective stock while the native space effect lock is held."""
        if size > MAX_NOTE_BYTES:
            raise ShortCapacityRefused('active_bytes')
        prefix = space_id + '/live/'
        try:
            # A prior uncertain PUT may appear or settle during the LIST.
            # Observe its reservation first and charge it once by key.
            stock = await self._reservations(space_id)
            rows = await self.runtime.storage.list_exact_objects(prefix, max_objects=MAX_ACTIVE_OBJECTS)
        except ExactStorageIOError as error:
            if str(error) == 'exact_io_inventory_capacity':
                raise ShortCapacityRefused('active_objects') from None
            raise ControlError('control_recovery_required') from None
        except StoreError:
            raise ControlError('control_recovery_required') from None

        for row in rows:
            stock[row.key] = max(stock.get(row.key, 0), row.size)
        stock[key] = max(stock.get(key, 0), size)
        if len(stock) > MAX_ACTIVE_OBJECTS:
            raise ShortCapacityRefused('active_objects')
        # Native consolidation does not read nested objects or the keep file,
        # although the complete bounded inventory charges their object slots.
        sizes = [size for key, size in stock.items()
                 if '/' not in key[len(prefix):] and key != prefix + '.keep']
        if max(sizes, default=0) > MAX_NOTE_BYTES or sum(sizes) > MAX_ACTIVE_BYTES:
            raise ShortCapacityRefused('active_bytes')

    async def _reservations(self, space_id):
        authority = self.runtime.authority
        cursor = self._cursors.get(space_id)
        sequence, rows = await offload_read(authority, authority.read, None,
                                              lambda q: q.live_note_reservations(space_id, cursor))
        # One target reservation has at most an attempted and an uncertain row.
        if len(rows) > 2 * MAX_ACTIVE_OBJECTS:
            raise ShortCapacityRefused('active_objects')
        self._cursors[space_id] = (sequence, tuple(rows))
        self._cursors.move_to_end(space_id)
        if len(self._cursors) > MAX_TRACKED_SPACES:
            self._cursors.popitem(last=False)
        sizes = {}
        for key, size in rows.values():
            sizes[key] = max(sizes.get(key, 0), size)
        return sizes
