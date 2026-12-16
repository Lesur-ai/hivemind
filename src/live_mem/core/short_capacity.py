"""The size admitted for one new native SHORT note (#3744).

A note is refused only when it is larger than MID can read as one object
(1 MiB). The number of notes waiting for consolidation never refuses a write:
consolidation reads any backlog in successive windows (#3722).
"""

from .control_errors import ControlError


MAX_NOTE_BYTES = 1024**2


class ShortCapacityRefused(ControlError):
    """New active note refused before an attempt was recorded or submitted."""

    def __init__(self, reason):
        super().__init__('short_capacity')
        self.reason = reason


class LiveNoteCapacity:
    def __init__(self, runtime):
        self.runtime = runtime

    async def check(self, space_id, key, size):
        """Refuse only a note that one MID read could not hold."""
        if size > MAX_NOTE_BYTES:
            raise ShortCapacityRefused('active_bytes')
