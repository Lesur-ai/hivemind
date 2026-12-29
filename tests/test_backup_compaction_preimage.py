"""Focused coverage for the existing backup primitive used by #395."""

from __future__ import annotations

import json

import pytest

from live_mem.core import backup as backup_module
from live_mem.core.backup import BackupService
from live_mem.core.storage import StorageInventoryMetadataError
from live_mem.tools.backup import _parse_backup_id
from tests.test_write_sink import WriteSinkFakeStorage


async def test_backup_operation_id_creates_a_distinct_same_second_preimage() -> None:
    storage = WriteSinkFakeStorage()
    storage.objects = {
        "space-a/_meta.json": "{}",
        "space-a/bank/facts.md": "exact source bytes",
    }

    result = await BackupService().create(
        "space-a",
        operation_id="a" * 32,
        storage=storage,
    )
    second = await BackupService().create(
        "space-a",
        operation_id="b" * 32,
        storage=storage,
    )

    assert result["status"] == "created"
    assert result["backup_id"].endswith("-" + "a" * 32)
    assert second["backup_id"].endswith("-" + "b" * 32)
    assert second["backup_id"] != result["backup_id"]
    assert (
        storage.objects[
            f"_backups/{result['backup_id']}/bank/facts.md"
        ]
        == "exact source bytes"
    )
    assert (
        storage.objects[
            f"_backups/{second['backup_id']}/bank/facts.md"
        ]
        == "exact source bytes"
    )
    space_id, timestamp, error = _parse_backup_id(result["backup_id"])
    assert error is None
    assert space_id == "space-a"
    assert timestamp == result["backup_id"].split("/", 1)[1]


@pytest.mark.parametrize("metadata", [None, "not-json", "{}"])
async def test_old_compaction_preimage_cannot_be_deleted(
    monkeypatch: pytest.MonkeyPatch, metadata: str | None,
) -> None:
    storage = WriteSinkFakeStorage()
    backup_id = "space-a/2026-08-19T00-00-00-" + "a" * 32
    prefix = f"_backups/{backup_id}/"
    storage.objects = {prefix + "bank/facts.md": "retained evidence 😀"}
    if metadata is not None:
        storage.objects[prefix + "_meta.json"] = metadata
    before = dict(storage.objects)
    monkeypatch.setattr(backup_module, "get_storage", lambda: storage)

    result = await BackupService().delete(backup_id)

    assert result["status"] == "error"
    assert result["error"] == "compaction_preimage_protected"
    assert storage.objects == before


async def test_compaction_preimage_descendants_cannot_be_deleted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = WriteSinkFakeStorage()
    backup_id = "space-a/2026-08-19T00-00-00-" + "b" * 32
    key = f"_backups/{backup_id}/bank/facts.md"
    storage.objects[key] = "retained evidence"
    monkeypatch.setattr(backup_module, "get_storage", lambda: storage)

    result = await BackupService().delete(backup_id + "/bank")

    assert result["status"] == "error"
    assert result["error"] == "compaction_preimage_protected"
    assert storage.objects == {key: "retained evidence"}


async def test_compaction_preimage_refusal_requires_no_storage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def unexpected_storage():
        raise AssertionError("deletion must refuse from the reserved identity")

    monkeypatch.setattr(backup_module, "get_storage", unexpected_storage)

    result = await BackupService().delete(
        "space-a/2026-08-19T00-00-00-" + "c" * 32
    )

    assert result["status"] == "error"
    assert result["error"] == "compaction_preimage_protected"


async def test_compaction_identity_is_protected_before_first_backup_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = WriteSinkFakeStorage()
    storage.objects = {
        "space-a/_meta.json": "{}",
        "space-a/bank/facts.md": "exact source bytes",
    }
    monkeypatch.setattr(backup_module, "get_storage", lambda: storage)
    copy_object = storage.copy_object
    deletion_attempts = []

    async def copy_with_concurrent_delete(source_key: str, dest_key: str) -> None:
        backup_id = "/".join(dest_key.split("/")[1:3])
        deletion_attempts.append(await BackupService().delete(backup_id))
        await copy_object(source_key, dest_key)

    monkeypatch.setattr(storage, "copy_object", copy_with_concurrent_delete)

    result = await BackupService().create(
        "space-a", operation_id="d" * 32, storage=storage,
    )

    assert result["status"] == "created"
    assert len(deletion_attempts) == 2
    assert all(item.get("error") == "compaction_preimage_protected"
               for item in deletion_attempts)
    assert storage.objects[f"_backups/{result['backup_id']}/_meta.json"] == "{}"
    assert storage.objects[f"_backups/{result['backup_id']}/bank/facts.md"] == "exact source bytes"


@pytest.mark.parametrize("partial", [False, True], ids=["complete", "partial"])
async def test_ordinary_backup_still_deletes_without_affecting_preimage(
    monkeypatch: pytest.MonkeyPatch, partial: bool,
) -> None:
    storage = WriteSinkFakeStorage()
    backup_id = "space-a/2026-08-19T00-00-00"
    protected_key = f"_backups/{backup_id}-{'e' * 32}/bank/facts.md"
    storage.objects = {
        f"_backups/{backup_id}/_meta.json": "{}",
        f"_backups/{backup_id}/bank/facts.md": "ordinary copy",
        protected_key: "retained evidence",
    }
    monkeypatch.setattr(backup_module, "get_storage", lambda: storage)

    if partial:
        delete_many = storage.delete_many

        async def delete_some(keys: list[str]) -> int:
            return await delete_many([key for key in keys if key.endswith("_meta.json")])

        monkeypatch.setattr(storage, "delete_many", delete_some)

    result = await BackupService().delete(backup_id)

    if partial:
        assert result["status"] == "error"
        assert result["code"] == "backup_delete_incomplete"
        assert result["files_deleted"] == 1
        assert storage.objects == {
            protected_key: "retained evidence",
            f"_backups/{backup_id}/bank/facts.md": "ordinary copy",
        }
    else:
        assert result == {"status": "deleted", "backup_id": backup_id, "files_deleted": 2}
        assert storage.objects == {protected_key: "retained evidence"}


async def test_compaction_preimage_remains_listable_and_restorable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = WriteSinkFakeStorage()
    backup_id = "space-a/2026-08-19T00-00-00-" + "f" * 32
    prefix = f"_backups/{backup_id}/"
    storage.objects = {
        prefix + "_meta.json": '{"space_id":"space-a"}',
        prefix + "bank/facts.md": "retained evidence 😀",
    }
    before = dict(storage.objects)
    monkeypatch.setattr(backup_module, "get_storage", lambda: storage)

    listing = await BackupService().list_backups("space-a")
    restored = await BackupService().restore(backup_id)

    assert listing["status"] == "ok"
    assert listing["total"] == 1
    assert listing["backups"][0]["backup_id"] == backup_id
    origin = restored.pop("catalog_restore_origin")
    assert origin["source"] == "backup" and origin["backup_ref"] == backup_id
    assert origin["authorized_by"] == dict(kind="unattributed", name=None, owner_email=None, user_id=None, reference=None)
    assert origin["authorized_at"] and origin["captured_at"] is None
    marker = json.loads(storage.objects["space-a/_meta.json"])
    assert marker == dict(space_id="space-a", catalog_incarnation=marker["catalog_incarnation"], catalog_restore_origin=origin)
    assert len(marker["catalog_incarnation"]) == 32
    assert restored == {
        "status": "ok", "backup_id": backup_id,
        "space_id": "space-a", "files_restored": 2,
    }
    assert {key: storage.objects[key] for key in before} == before
    assert storage.objects["space-a/bank/facts.md"] == "retained evidence 😀"


class _MissingSizeBackupStorage(WriteSinkFakeStorage):
    def __init__(self) -> None:
        super().__init__()
        self.copy_calls: list[tuple[str, str]] = []

    async def list_objects(self, prefix: str, max_keys: int = 0) -> list[dict]:
        objects = await super().list_objects(prefix, max_keys=max_keys)
        for obj in objects:
            if obj["Key"].endswith("/bank/missing-size.md"):
                obj.pop("Size")
        return objects

    async def copy_object(self, source_key: str, dest_key: str) -> None:
        self.copy_calls.append((source_key, dest_key))
        await super().copy_object(source_key, dest_key)


async def test_backup_create_rejects_missing_size_before_copying_any_prefix() -> None:
    storage = _MissingSizeBackupStorage()
    storage.objects = {
        "space-a/_meta.json": "{}",
        "space-a/bank/first.md": "first",
        "space-a/bank/missing-size.md": "second",
    }

    with pytest.raises(
        StorageInventoryMetadataError,
        match="object inventory size metadata is invalid",
    ):
        await BackupService().create(
            "space-a",
            operation_id="c" * 32,
            storage=storage,
        )

    assert storage.copy_calls == []
    assert not any(key.startswith("_backups/") for key in storage.objects)


async def test_backup_restore_rejects_missing_size_before_target_or_copy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MissingSizeBackupStorage()
    storage.objects = {
        "_backups/space-a/2026-08-19T00-00-00/_meta.json": '{"x":1}',
        "_backups/space-a/2026-08-19T00-00-00/bank/missing-size.md": "body",
    }

    async def allow_unreserved(_space_id: str) -> None:
        return None

    async def unexpected_classification(*_args) -> str:
        raise AssertionError("target classification ran before inventory preflight")

    monkeypatch.setattr(backup_module, "get_storage", lambda: storage)
    monkeypatch.setattr(
        backup_module, "assert_space_not_reserved", allow_unreserved
    )
    monkeypatch.setattr(backup_module, "hive_status_label", unexpected_classification)

    with pytest.raises(StorageInventoryMetadataError):
        await BackupService().restore("space-a/2026-08-19T00-00-00")

    assert storage.copy_calls == []
    assert not any(key.startswith("space-a/") for key in storage.objects)


async def test_backup_listing_normalizes_missing_size_to_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MissingSizeBackupStorage()
    storage.objects = {
        "_backups/space-a/2026-08-19T00-00-00/_meta.json": '{"x":1}',
        "_backups/space-a/2026-08-19T00-00-00/bank/first.md": "first",
        "_backups/space-a/2026-08-19T00-00-00/bank/missing-size.md": "second",
    }
    monkeypatch.setattr(backup_module, "get_storage", lambda: storage)

    result = await BackupService().list_backups("space-a")

    assert result["status"] == "ok"
    assert result["backups"] == [
        {
            "backup_id": "space-a/2026-08-19T00-00-00",
            "space_id": "space-a",
            "timestamp": "2026-08-19T00-00-00",
            "files_count": 3,
            "total_size": 12,
        }
    ]


async def test_backup_listing_omits_invalid_size_enrichment_and_keeps_siblings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    storage = _MissingSizeBackupStorage()
    storage.objects = {
        "_backups/space-a/2026-08-19T00-00-00/_meta.json": (
            '{"backup_description":"malformed inventory"}'
        ),
        "_backups/space-a/2026-08-19T00-00-00/bank/invalid.md": "bad",
        "_backups/space-a/2026-08-19T01-00-00/_meta.json": (
            '{"backup_description":"valid inventory"}'
        ),
        "_backups/space-a/2026-08-19T01-00-00/bank/valid.md": "good",
    }
    original_list_objects = storage.list_objects

    async def list_with_invalid_size(prefix: str, max_keys: int = 0) -> list[dict]:
        objects = await original_list_objects(prefix, max_keys=max_keys)
        for obj in objects:
            if obj["Key"].endswith("/bank/invalid.md"):
                obj["Size"] = False
        return objects

    monkeypatch.setattr(storage, "list_objects", list_with_invalid_size)
    monkeypatch.setattr(backup_module, "get_storage", lambda: storage)

    result = await BackupService().list_backups("space-a")

    assert result["status"] == "ok"
    assert result["total"] == 2
    by_id = {entry["backup_id"]: entry for entry in result["backups"]}
    malformed = by_id["space-a/2026-08-19T00-00-00"]
    assert malformed == {
        "backup_id": "space-a/2026-08-19T00-00-00",
        "space_id": "space-a",
        "timestamp": "2026-08-19T00-00-00",
        "description": "malformed inventory",
        "files_count": 2,
    }
    assert "total_size" not in malformed

    valid = by_id["space-a/2026-08-19T01-00-00"]
    assert valid == {
        "backup_id": "space-a/2026-08-19T01-00-00",
        "space_id": "space-a",
        "timestamp": "2026-08-19T01-00-00",
        "description": "valid inventory",
        "files_count": 2,
        "total_size": len(
            storage.objects[
                "_backups/space-a/2026-08-19T01-00-00/_meta.json"
            ]
        )
        + len(storage.objects["_backups/space-a/2026-08-19T01-00-00/bank/valid.md"]),
    }


@pytest.mark.parametrize(
    "operation_id",
    ["A" * 32, "a" * 31, "a" * 33, "not-hex".ljust(32, "x")],
)
async def test_backup_operation_id_rejects_malformed_values(operation_id: str) -> None:
    storage = WriteSinkFakeStorage()
    storage.objects = {"space-a/_meta.json": "{}"}

    with pytest.raises(ValueError, match="32 lowercase hexadecimal"):
        await BackupService().create(
            "space-a", operation_id=operation_id, storage=storage
        )


# ---------------------------------------------------------------------------
# #2537 (AUDIT-12-R1): a legacy (timestamp-form) archive is bounded before any
# content read, a transfer check never builds it, construction is admitted per
# process and compression runs off the event loop.
# ---------------------------------------------------------------------------

LEGACY_ID = "team/2026-01-01T00-00-00"
LEGACY_PREFIX = "_backups/" + LEGACY_ID + "/"


class _LegacyArchiveStorage(WriteSinkFakeStorage):
    """The shared fake plus the real list_and_get shape, recording every read."""

    def __init__(self):
        super().__init__()
        self.reads = []
        self.bounds = []

    async def get(self, key):
        self.reads.append(key)
        return await super().get(key)

    async def read_exact_bytes(self, key, *, max_bytes):
        from live_mem.core.storage import ExactStorageIOError
        self.reads.append(key)
        self.bounds.append(max_bytes)
        raw = self.objects.get(key)
        if raw is None:
            return None
        data = raw.encode("utf-8")
        if len(data) > max_bytes:
            raise ExactStorageIOError("exact_io_limit")  # refused before retaining it
        return data

    async def list_and_get(self, prefix, exclude_keep=True, *, nested=None):
        rows = []
        for obj in await self.list_objects(prefix):
            content = await self.get(obj["Key"])
            if content is not None:
                rows.append({"key": obj["Key"], "content": content, "size": obj["Size"]})
        return rows


def _legacy_snapshot(storage, files=3, size=10):
    storage.objects[LEGACY_PREFIX + "_meta.json"] = json.dumps({"graph_memory": {"token": "synthetic-token-value"}})
    for index in range(files):
        storage.objects[f"{LEGACY_PREFIX}live/note-{index}.md"] = "x" * size


@pytest.fixture
def legacy_slots(monkeypatch):
    import asyncio
    slots = asyncio.Semaphore(1)
    monkeypatch.setattr(backup_module, "_legacy_archive_slots", lambda: slots, raising=False)
    return slots


@pytest.mark.asyncio
async def test_legacy_download_check_never_reads_or_builds_the_archive(legacy_slots) -> None:
    from live_mem.core.complete_backup import TRANSFER

    storage = _LegacyArchiveStorage()
    _legacy_snapshot(storage)
    token = TRANSFER.set({"check": True})
    try:
        # The transfer slots may all be busy: a check takes none.
        await legacy_slots.acquire()
        result = await BackupService().download(LEGACY_ID, storage=storage)
    finally:
        TRANSFER.reset(token)
        legacy_slots.release()
    assert result == {"status": "ok", "backup_id": LEGACY_ID}
    assert storage.reads == []


@pytest.mark.asyncio
@pytest.mark.parametrize("shape", ["objects", "bytes"])
async def test_legacy_download_refuses_an_oversized_snapshot_before_reading(monkeypatch, legacy_slots, shape) -> None:
    monkeypatch.setattr(backup_module, "LEGACY_ARCHIVE_MAX_OBJECTS", 3, raising=False)
    monkeypatch.setattr(backup_module, "LEGACY_ARCHIVE_MAX_BYTES", 100, raising=False)
    storage = _LegacyArchiveStorage()
    _legacy_snapshot(storage, files=3 if shape == "objects" else 2, size=10 if shape == "objects" else 60)
    result = await BackupService().download(LEGACY_ID, storage=storage)
    assert result["status"] == "error" and result["code"] == "backup_archive_capacity"
    assert "archive_base64" not in result and storage.reads == []


@pytest.mark.asyncio
async def test_legacy_download_counts_the_bytes_it_reads_not_only_the_listing(monkeypatch, legacy_slots) -> None:
    monkeypatch.setattr(backup_module, "LEGACY_ARCHIVE_MAX_BYTES", 100, raising=False)
    storage = _LegacyArchiveStorage()
    _legacy_snapshot(storage, files=2, size=10)
    listed = storage.list_objects

    async def understated(prefix, max_keys=0):
        return [dict(row, Size=0) for row in await listed(prefix, max_keys)]

    monkeypatch.setattr(storage, "list_objects", understated)
    storage.objects[f"{LEGACY_PREFIX}live/note-1.md"] = "y" * 200  # grew after the listing
    result = await BackupService().download(LEGACY_ID, storage=storage)
    assert result["status"] == "error" and result["code"] == "backup_archive_capacity"
    assert "archive_base64" not in result
    # Round 1 finding: every read is bounded by what is left of the budget,
    # so the grown object is refused by the storage, never read whole.
    assert storage.bounds and all(bound <= 100 for bound in storage.bounds)
    assert storage.bounds == sorted(storage.bounds, reverse=True)


@pytest.mark.asyncio
async def test_legacy_download_is_admitted_per_process_without_a_queue(legacy_slots) -> None:
    storage = _LegacyArchiveStorage()
    _legacy_snapshot(storage)
    import asyncio
    await legacy_slots.acquire()  # another archive is being built (any route)
    try:
        # Refused at once: no waiting queue (a wait would time out here).
        busy = await asyncio.wait_for(BackupService().download(LEGACY_ID, storage=storage), 5)
    finally:
        legacy_slots.release()
    assert busy["status"] == "error" and busy["code"] == "backup_transfer_busy"
    assert [key for key in storage.reads if key != LEGACY_PREFIX + "_meta.json"] == []


@pytest.mark.asyncio
async def test_legacy_download_compresses_off_the_event_loop_and_keeps_its_content(monkeypatch, legacy_slots) -> None:
    import base64
    import io
    import tarfile
    import threading

    threads = []
    real_open = tarfile.open

    def recording_open(*args, **kwargs):
        threads.append(threading.get_ident())
        return real_open(*args, **kwargs)

    monkeypatch.setattr(backup_module.tarfile, "open", recording_open)
    storage = _LegacyArchiveStorage()
    _legacy_snapshot(storage)
    result = await BackupService().download(LEGACY_ID, storage=storage)
    assert result["status"] == "ok" and result["files_count"] == 4
    assert threads and all(ident != threading.get_ident() for ident in threads)
    assert not legacy_slots.locked()  # the slot is returned
    with real_open(fileobj=io.BytesIO(base64.b64decode(result["archive_base64"])), mode="r:gz") as tar:
        assert tar.extractfile("live/note-0.md").read() == b"x" * 10
        assert json.load(tar.extractfile("_meta.json"))["graph_memory"]["token"] != "synthetic-token-value"


class _PersonalReader:
    """The personal-space reader's shape: no listing, a bounded payload read."""

    def __init__(self, storage):
        self.storage, self.payload_reads, self.inventories = storage, 0, 0

    async def inventory(self, prefix):
        self.inventories += 1
        return [{"key": key, "size": len(value)} for key, value in self.storage.objects.items()
                if key.startswith(prefix)]

    async def list_and_get(self, prefix, exclude_keep=False):
        self.payload_reads += 1
        return [{"key": key, "content": value.encode("utf-8")}
                for key, value in self.storage.objects.items() if key.startswith(prefix)]

    async def get_json(self, key):
        raw = self.storage.objects.get(key)
        return None if raw is None else json.loads(raw)


@pytest.mark.asyncio
async def test_personal_legacy_check_and_busy_read_no_payload(legacy_slots) -> None:
    """Round 1 finding: the personal reader's payload is read only after
    admission, and never for a transfer check."""
    from live_mem.core.complete_backup import TRANSFER

    inner = _LegacyArchiveStorage()
    _legacy_snapshot(inner)
    reader = _PersonalReader(inner)
    await legacy_slots.acquire()
    token = TRANSFER.set({"check": True})
    try:
        checked = await BackupService().download(LEGACY_ID, storage=reader)
    finally:
        TRANSFER.reset(token)
    try:
        import asyncio
        busy = await asyncio.wait_for(BackupService().download(LEGACY_ID, storage=reader), 5)
    finally:
        legacy_slots.release()
    assert checked == {"status": "ok", "backup_id": LEGACY_ID} and reader.inventories == 1
    assert busy["code"] == "backup_transfer_busy"
    assert reader.payload_reads == 0
    built = await BackupService().download(LEGACY_ID, storage=reader)
    assert built["status"] == "ok" and built["files_count"] == 4 and reader.payload_reads == 1


@pytest.mark.asyncio
async def test_cancelled_download_keeps_its_slot_until_compression_ends(monkeypatch, legacy_slots) -> None:
    """Round 1 finding: cancelling the caller must not free the slot while
    the compression thread still runs."""
    import asyncio
    import threading

    started, release = threading.Event(), threading.Event()
    real = backup_module._legacy_archive

    def slow(*args):
        started.set()
        release.wait(10)
        return real(*args)

    monkeypatch.setattr(backup_module, "_legacy_archive", slow)
    storage = _LegacyArchiveStorage()
    _legacy_snapshot(storage)
    task = asyncio.create_task(BackupService().download(LEGACY_ID, storage=storage))
    while not started.is_set():
        await asyncio.sleep(0.01)
    task.cancel()
    await asyncio.sleep(0.05)
    task.cancel()  # a repeated cancellation still waits for the worker
    await asyncio.sleep(0.05)
    assert legacy_slots.locked() and not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not legacy_slots.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize("reader", ["listing", "personal"])
async def test_cancelled_download_keeps_its_slot_until_a_blocked_read_ends(legacy_slots, reader) -> None:
    """Round 2 finding: a storage read's worker outlives a cancelled await
    (StorageService only shields it); the slot stays taken until it ends."""
    import asyncio

    loop = asyncio.get_running_loop()
    worker = loop.create_future()  # the executor read, still running
    entered = asyncio.Event()
    storage = _LegacyArchiveStorage()
    _legacy_snapshot(storage)

    async def blocked(*args, **kwargs):
        entered.set()
        await asyncio.shield(worker)
        return [] if reader == "personal" else None

    target = storage
    if reader == "personal":
        target = _PersonalReader(storage)
        target.list_and_get = blocked
    else:
        storage.read_exact_bytes = blocked
    task = asyncio.create_task(BackupService().download(LEGACY_ID, storage=target))
    await entered.wait()
    task.cancel()
    await asyncio.sleep(0.02)
    task.cancel()
    await asyncio.sleep(0.02)
    assert legacy_slots.locked() and not task.done()
    worker.set_result(None)
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not legacy_slots.locked()
