"""#603: ordinary backups started in the same second keep distinct snapshots."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from live_mem.core import backup as backup_module
from live_mem.core.backup import BackupService
from live_mem.core.locks import LockManager
from live_mem.tools.backup import _parse_backup_id
from tests.test_write_sink import WriteSinkFakeStorage


class _Clock:
    def __init__(self) -> None:
        self.value = datetime(2026, 10, 11, 10, 0, 0, 250_000, tzinfo=timezone.utc)

    def now(self, tz=None):  # noqa: ARG002 - mirrors datetime.now(tz)
        return self.value


class _InterleavingStorage(WriteSinkFakeStorage):
    """Yields before each copy; an operator saves new rules right after the
    first snapshot of ``_rules.md`` is taken."""

    def __init__(self) -> None:
        super().__init__()
        self.rules_copies = 0

    async def copy_object(self, source_key: str, dest_key: str) -> None:
        await asyncio.sleep(0)
        await super().copy_object(source_key, dest_key)
        if source_key.endswith("/_rules.md"):
            self.rules_copies += 1
            if self.rules_copies == 1:
                self.objects["space-a/_rules.md"] = "rules saved by operator A"


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(backup_module, "datetime", clock)
    monkeypatch.setattr(backup_module, "get_lock_manager", lambda manager=LockManager(): manager)

    async def advance(seconds: float) -> None:
        clock.value += timedelta(seconds=seconds)
        await asyncio.sleep(0)

    monkeypatch.setattr(backup_module, "_sleep", advance)
    return clock


def _storage() -> _InterleavingStorage:
    storage = _InterleavingStorage()
    storage.objects = {
        "space-a/_meta.json": "{}",
        "space-a/_rules.md": "original rules",
    }
    return storage


async def test_same_second_backups_keep_each_preimage(clock: _Clock) -> None:
    storage = _storage()
    first, second = await asyncio.gather(
        BackupService().create("space-a", storage=storage),
        BackupService().create("space-a", storage=storage),
    )

    assert first["status"] == second["status"] == "created"
    assert first["backup_id"] != second["backup_id"]
    assert first["backup_id"] == "space-a/2026-10-11T10-00-00"
    assert second["backup_id"] == "space-a/2026-10-11T10-00-01"
    assert storage.objects[f"_backups/{first['backup_id']}/_rules.md"] == "original rules"
    assert storage.objects[f"_backups/{second['backup_id']}/_rules.md"] == "rules saved by operator A"
    for result in (first, second):
        assert _parse_backup_id(result["backup_id"])[2] is None


async def test_occupied_prefix_moves_to_a_fresh_second(clock: _Clock) -> None:
    storage = _storage()
    storage.objects["_backups/space-a/2026-10-11T10-00-00/_rules.md"] = "older snapshot"

    result = await BackupService().create("space-a", storage=storage)

    assert result["backup_id"] == "space-a/2026-10-11T10-00-01"
    assert storage.objects["_backups/space-a/2026-10-11T10-00-00/_rules.md"] == "older snapshot"


async def test_no_free_identifier_fails_closed_without_copying(clock: _Clock) -> None:
    storage = _storage()
    for second in range(5):
        storage.objects[f"_backups/space-a/2026-10-11T10-00-0{second}/_rules.md"] = f"kept {second}"
    before = dict(storage.objects)

    result = await BackupService().create("space-a", storage=storage)

    assert result["status"] == "error"
    assert result["error"] == "backup_id_unavailable"
    assert storage.objects == before


async def test_suffixed_preimages_do_not_wait(clock: _Clock) -> None:
    storage = _storage()
    storage.objects["_backups/space-a/2026-10-11T10-00-00/_rules.md"] = "ordinary"

    result = await BackupService().create("space-a", operation_id="c" * 32, storage=storage)

    assert result["backup_id"] == "space-a/2026-10-11T10-00-00-" + "c" * 32
    assert clock.value.second == 0


class _OwnedCopyStorage(WriteSinkFakeStorage):
    """Models ``OwnedCalls``: a copy reads its source, then finishes in a
    shielded task, so cancelling the caller does not stop the write."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.blocked = asyncio.Event()
        self.pending: list[asyncio.Future] = []
        self.hold_first = True

    async def copy_object(self, source_key: str, dest_key: str) -> None:
        content = await self.get(source_key)
        if content is None:
            raise FileNotFoundError(source_key)
        hold = self.hold_first
        self.hold_first = False

        async def finish() -> None:
            if hold:
                self.blocked.set()
                await self.release.wait()
            await self.put(dest_key, content)

        task = asyncio.ensure_future(finish())
        self.pending.append(task)
        await asyncio.shield(task)


@pytest.mark.parametrize("cancellations", [1, 2])
async def test_cancelled_backup_keeps_the_lock_until_its_copies_settle(
    clock: _Clock, cancellations: int,
) -> None:
    storage = _OwnedCopyStorage()
    storage.objects = {
        "space-a/_meta.json": '{"v": 1}',
        "space-a/_rules.md": "original rules",
    }
    first = asyncio.ensure_future(BackupService().create("space-a", storage=storage))
    await storage.blocked.wait()
    for _ in range(cancellations):
        first.cancel()
        await asyncio.sleep(0)

    # An operator saves; a retry starts in the same second.
    storage.objects["space-a/_meta.json"] = '{"v": 2}'
    storage.objects["space-a/_rules.md"] = "rules saved by operator A"
    retry = asyncio.ensure_future(BackupService().create("space-a", storage=storage))
    for _ in range(5):
        await asyncio.sleep(0)
    storage.release.set()

    with pytest.raises(asyncio.CancelledError):
        await first
    result = await retry
    await asyncio.gather(*storage.pending)

    assert result["status"] == "created"
    assert result["backup_id"] == "space-a/2026-10-11T10-00-01"
    retried = f"_backups/{result['backup_id']}/"
    assert storage.objects[retried + "_meta.json"] == '{"v": 2}'
    assert storage.objects[retried + "_rules.md"] == "rules saved by operator A"
    # The cancelled snapshot ran to the end under its own identifier; like
    # any backup it copies each file as it is when that copy runs.
    cancelled = "_backups/space-a/2026-10-11T10-00-00/"
    assert storage.objects[cancelled + "_meta.json"] == '{"v": 1}'
    assert cancelled + "_rules.md" in storage.objects
