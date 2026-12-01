"""Analytics generations across space lifecycle, STATS-1b (#694, §6.6).

``space_delete`` hides history at once and closes it durably; restore of an
absent space and Mesh bootstrap import write a new, read-back generation
before any space mutation or refuse with ``analytics_generation_unavailable``;
``_system/analytics/`` never enters a backup, restore, Mesh export or delete.
Fake storage, deterministic clock, no network.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest

from live_mem.core import analytics
from live_mem.core import space as space_module
from live_mem.core.analytics import records as rec
from live_mem.core.analytics import store as analytics_store
from live_mem.core.analytics.generations import (
    Generation,
    GenerationRegistry,
    encode_generation,
    generation_key,
)
from live_mem.core.analytics.store import MutableObjectCache, load_segment_day
from live_mem.core.analytics.writer import AnalyticsWriter
from tests.analytics_history_support import MemorySpool
from live_mem.core.backup import BackupService
from live_mem.core.hivemind import BootstrapError, BootstrapService
from live_mem.core.space import SpaceService
from tests.test_hivemind_pending_import import (
    TARGET,
    _seed_blank_target,
    _seed_source_with_pending_peer,
)
from tests.test_hivemind_state import FakeStorage as HiveFakeStorage
from tests.test_lm2_11_access_roles import (  # noqa: F401 - fixtures
    FakeStorage,
    _isolated_globals,
    _seed_committed_space,
    _seed_store,
    wired,
)

T0 = datetime(2026, 10, 13, 9, 0, tzinfo=timezone.utc)
CREATED = "2026-07-14T00:00:00+00:00"  # _seed_committed_space
BACKUP_ID = "alpha/2026-10-13T08-00-00"
BACKUP_PREFIX = f"_backups/{BACKUP_ID}/"


class Clock:
    def __init__(self, now=T0):
        self.now = now

    def __call__(self):
        return self.now


def install_writer(monkeypatch, storage, clock=None):
    clock = clock or Clock()
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    writer = AnalyticsWriter(storage, registry, clock=clock, health_probes={}, spool=MemorySpool())
    monkeypatch.setattr(analytics, "_writer", writer)
    return writer, registry, clock


async def settle_background():
    while analytics._background:
        await asyncio.gather(*list(analytics._background), return_exceptions=True)


def seed_backup(storage):
    storage.objects[f"{BACKUP_PREFIX}_meta.json"] = storage.objects["alpha/_meta.json"]
    storage.objects[f"{BACKUP_PREFIX}_rules.md"] = "# Restored rules"
    storage.objects[f"{BACKUP_PREFIX}live/restored.md"] = "restored data"


def analytics_objects(storage):
    return {k: v for k, v in storage.objects.items() if k.startswith(rec.PREFIX)}


@pytest.fixture
def local_only(monkeypatch):
    async def _local_only(*_args, **_kwargs):
        return "local_only"

    monkeypatch.setattr(space_module, "hive_status_label", _local_only)


async def test_delete_hides_history_at_once_then_restore_starts_a_new_generation(
    wired, monkeypatch, local_only
):
    storage, _ = wired
    _seed_store(storage)
    _seed_committed_space(storage, "alpha")
    seed_backup(storage)
    writer, registry, clock = install_writer(monkeypatch, storage)
    old_gen = await registry.for_write("alpha")
    writer.emit(rec.admission, space="alpha", note_key="n1", admitted_at=T0, size=4,
                category="todo")
    clock.now += timedelta(minutes=5)
    await writer.flush_if_due()
    segments_before = {
        k: v for k, v in analytics_objects(storage).items() if "/seg/" in k
    }

    storage.release_put, storage.put_started = asyncio.Event(), asyncio.Event()
    storage.pause_put_key = generation_key("alpha")  # durable close is slow
    deleted = await SpaceService().delete("alpha", bootstrap_admin=True)
    assert deleted["status"] == "deleted"
    # Hidden immediately in memory, before the durable close lands.
    assert await registry.verified("alpha", CREATED) == (None, "superseded")
    storage.release_put.set()
    await settle_background()
    closed = json.loads(storage.objects[generation_key("alpha")])
    assert closed["gen"] == old_gen and closed["closed_at"] is not None
    # space_delete never touches analytics records.
    assert {k: v for k, v in analytics_objects(storage).items() if "/seg/" in k} == segments_before

    clock.now += timedelta(minutes=1)
    restored = await BackupService().restore(BACKUP_ID)
    assert restored["status"] == "ok"
    restored_meta = json.loads(storage.objects['alpha/_meta.json'])
    assert restored_meta['catalog_incarnation']
    assert restored_meta['catalog_incarnation'] != json.loads(
        storage.objects[f'{BACKUP_PREFIX}_meta.json']).get('catalog_incarnation')
    new_gen, reason = await registry.verified("alpha", CREATED)  # same old created_at
    assert reason == "ok" and new_gen != old_gen
    load = await load_segment_day(storage, T0.date())
    admissions = [r for r in load.records.values() if r["kind"] == "admission"]
    assert admissions and all(r["gen"] == old_gen for r in admissions)  # never served
    assert not any(k.startswith(rec.PREFIX) for k in storage.objects if k.startswith("alpha/"))


async def test_lost_close_marker_then_restore_never_re_exposes_old_history(
    wired, monkeypatch, local_only
):
    storage, _ = wired
    _seed_store(storage)
    _seed_committed_space(storage, "alpha")
    seed_backup(storage)
    old = Generation("alpha", "0" * 32, CREATED, T0 - timedelta(days=3), None)
    storage.objects[generation_key("alpha")] = encode_generation(old)
    # The close of a previous process never landed and its memory is gone.
    del storage.objects["alpha/_meta.json"]
    for key in [k for k in storage.objects if k.startswith("alpha/")]:
        del storage.objects[key]
    _, registry, _ = install_writer(monkeypatch, storage)
    assert (await BackupService().restore(BACKUP_ID))["status"] == "ok"
    gen, reason = await registry.verified("alpha", CREATED)
    assert reason == "ok" and gen != old.gen


async def test_restore_refuses_without_mutation_when_the_generation_cannot_be_recorded(
    wired, monkeypatch, local_only
):
    storage, _ = wired
    _seed_store(storage)
    _seed_committed_space(storage, "alpha")
    seed_backup(storage)
    for key in [k for k in storage.objects if k.startswith("alpha/")]:
        del storage.objects[key]
    install_writer(monkeypatch, storage)
    storage.fail_before_put.add(generation_key("alpha"))
    before = dict(storage.objects)
    result = await BackupService().restore(BACKUP_ID)
    assert result["status"] == "error"
    assert result["code"] == "analytics_generation_unavailable"
    assert storage.objects == before
    assert not any(e.startswith("copy:") for e in storage.events)


@pytest.mark.parametrize("backup_meta", ["absent", "no_created_at"])
async def test_restore_requires_metadata_and_no_created_at_needs_no_generation(
    wired, monkeypatch, local_only, backup_meta
):
    storage, _ = wired
    _seed_store(storage)
    _seed_committed_space(storage, "alpha")
    seed_backup(storage)
    if backup_meta == "absent":
        del storage.objects[f"{BACKUP_PREFIX}_meta.json"]
    else:
        storage.objects[f"{BACKUP_PREFIX}_meta.json"] = json.dumps({"space_id": "alpha"})
    for key in [k for k in storage.objects if k.startswith("alpha/")]:
        del storage.objects[key]
    install_writer(monkeypatch, storage)
    before = dict(storage.objects)
    result = await BackupService().restore(BACKUP_ID)
    if backup_meta == "absent":
        assert result['status'] == 'error' and result['code'] == 'backup_metadata_invalid'
        assert storage.objects == before  # no copy, marker, generation or partial attribution
        assert not any(e.startswith('copy:') for e in storage.events)
        return
    assert result["status"] == "ok"
    assert result['catalog_restore_origin']['source'] == 'backup'
    assert result['catalog_restore_origin']['backup_ref'] == BACKUP_ID
    assert generation_key("alpha") not in storage.objects


async def test_restore_with_analytics_disabled_is_unchanged(wired, local_only):
    storage, _ = wired
    _seed_store(storage)
    _seed_committed_space(storage, "alpha")
    seed_backup(storage)
    for key in [k for k in storage.objects if k.startswith("alpha/")]:
        del storage.objects[key]
    assert analytics.get_writer() is None
    result = await BackupService().restore(BACKUP_ID)
    origin = result.pop('catalog_restore_origin')
    assert origin['source'] == 'backup' and origin['backup_ref'] == BACKUP_ID
    assert (await storage.get_json('alpha/_meta.json'))['catalog_restore_origin'] == origin
    assert result == {"status": "ok", "backup_id": BACKUP_ID, "space_id": "alpha",
                      "files_restored": 3}
    assert analytics_objects(storage) == {}


async def test_delete_with_failing_analytics_storage_still_deletes(wired, monkeypatch, local_only):
    storage, _ = wired
    _seed_store(storage)
    _seed_committed_space(storage, "alpha")
    _, registry, _ = install_writer(monkeypatch, storage)
    await registry.for_write("alpha")
    storage.fail_before_put.add(generation_key("alpha"))
    monkeypatch.setattr(analytics, "CLOSE_ATTEMPTS", 1)
    deleted = await SpaceService().delete("alpha", bootstrap_admin=True)
    assert deleted["status"] == "deleted"
    await settle_background()
    assert not any(k.startswith("alpha/") for k in storage.objects)
    assert await registry.verified("alpha", CREATED) == (None, "superseded")


async def test_close_never_closes_a_generation_started_after_the_delete():
    storage, clock = HiveFakeStorage(), Clock()
    storage.objects["alpha/_meta.json"] = json.dumps({"created_at": CREATED})
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    old = await registry.for_write("alpha")
    registry.close_in_memory("alpha")
    clock.now += timedelta(seconds=1)
    new = await registry.start_new("alpha", CREATED)  # a restore wins the race
    assert new not in (None, old)
    assert await registry.close("alpha") is True
    assert json.loads(storage.objects[generation_key("alpha")])["closed_at"] is None
    assert await registry.verified("alpha", CREATED) == (new, "ok")


# ── Mesh bootstrap import ───────────────────────────────────────────────


class OrderedStorage(HiveFakeStorage):
    def __init__(self):
        super().__init__()
        self.writes: list[str] = []
        self.fail_put_keys: set[str] = set()

    async def put(self, key, content, content_type="text/plain"):
        self.writes.append(key)
        if key in self.fail_put_keys:
            raise OSError("put failed")
        await super().put(key, content, content_type)


@pytest.mark.parametrize("pending", [True, False])
async def test_mesh_import_records_a_generation_before_its_first_write(monkeypatch, pending):
    storage = OrderedStorage()
    _src, tgt_keys = await _seed_source_with_pending_peer(storage)
    await _seed_blank_target(storage)
    meta = json.loads(storage.objects[f"{TARGET}/_meta.json"])
    meta["created_at"] = CREATED
    storage.objects[f"{TARGET}/_meta.json"] = json.dumps(meta)
    _, registry, _ = install_writer(monkeypatch, storage)
    svc = BootstrapService(storage)  # type: ignore[arg-type]
    snapshot = await svc.export_snapshot("source-space")
    storage.writes.clear()
    importer = svc.import_pending_snapshot if pending else svc.import_snapshot
    try:
        await importer(TARGET, snapshot, tgt_keys)
    except BootstrapError:
        assert not pending  # the non-pending import refuses a PENDING self later
    assert storage.writes[0] == generation_key(TARGET)
    assert json.loads(storage.objects[f'{TARGET}/_meta.json'])['catalog_incarnation']
    gen, reason = await registry.verified(TARGET, CREATED)
    assert reason == "ok" and gen is not None


async def test_mesh_import_refuses_before_any_write_when_generation_unavailable(monkeypatch):
    storage = OrderedStorage()
    _src, tgt_keys = await _seed_source_with_pending_peer(storage)
    await _seed_blank_target(storage)
    meta = json.loads(storage.objects[f"{TARGET}/_meta.json"])
    meta["created_at"] = CREATED
    storage.objects[f"{TARGET}/_meta.json"] = json.dumps(meta)
    install_writer(monkeypatch, storage)
    svc = BootstrapService(storage)  # type: ignore[arg-type]
    snapshot = await svc.export_snapshot("source-space")
    storage.fail_put_keys.add(generation_key(TARGET))
    before = dict(storage.objects)
    storage.writes.clear()
    with pytest.raises(BootstrapError, match="analytics_generation_unavailable"):
        await svc.import_pending_snapshot(TARGET, snapshot, tgt_keys)
    assert storage.writes == [generation_key(TARGET)]
    assert storage.objects == before


# ── exclusion pins ─────────────────────────────────────────────────────


async def test_analytics_objects_never_enter_backup_restore_export_or_delete(
    wired, monkeypatch, local_only
):
    storage, _ = wired
    _seed_store(storage)
    _seed_committed_space(storage, "alpha")
    storage.objects["alpha/live/note.md"] = "note"
    writer, registry, clock = install_writer(monkeypatch, storage)
    await registry.for_write("alpha")
    clock.now += timedelta(minutes=5)
    await writer.flush_if_due()
    # Hourly summaries (#1456) share the exclusion: derived, under _system/.
    hourly = f"_system/hourly/v1/h/alpha/{'a' * 32}/20261013/08/rev-0.json"
    storage.objects[hourly] = "{}"
    # OP7 (#1493): the instance binding and operational snapshots share it too.
    operational = {"_system/operational/instance.json": "{}",
                   "_system/operational/snapshots/20261109T210000.000000Z-x.manifest.json": "{}"}
    storage.objects.update(operational)
    pinned = analytics_objects(storage)
    pinned[hourly] = "{}"
    assert pinned and all(not k.startswith("alpha/") for k in pinned)

    created = await BackupService().create("alpha")
    assert created["status"] == "created"
    backup_keys = [k for k in storage.objects if k.startswith("_backups/")]
    assert backup_keys and not any("analytics" in k for k in backup_keys)

    exported = await SpaceService().export_space("alpha")
    assert "_system" not in json.dumps(exported) and "hourly" not in json.dumps(exported)
    assert not any("operational" in k for k in backup_keys)

    monkeypatch.setattr(analytics, "_writer", None)  # pin delete/restore themselves
    assert (await SpaceService().delete("alpha", bootstrap_admin=True))["status"] == "deleted"
    assert {**analytics_objects(storage), hourly: storage.objects[hourly]} == pinned
    assert {k: storage.objects[k] for k in operational} == operational
    backup_id = created["backup_id"]
    assert (await BackupService().restore(backup_id))["status"] == "ok"
    assert {**analytics_objects(storage), hourly: storage.objects[hourly]} == pinned
    assert {k: storage.objects[k] for k in operational} == operational
    assert analytics_store.GENERATION_PREFIX.startswith("_system/")


async def test_mesh_export_never_includes_analytics_objects():
    storage = HiveFakeStorage()
    await _seed_source_with_pending_peer(storage)
    storage.objects[analytics_store.segment_key(T0.date(), "a" * 32, 0)] = "x"
    storage.objects[generation_key("source-space")] = "{}"
    storage.objects[f"_system/hourly/v1/h/source-space/{'a' * 32}/20261013/08/rev-0.json"] = "{}"
    storage.objects["_system/operational/instance.json"] = "{}"
    storage.objects["_system/operational/snapshots/20261109T210000.000000Z-x.part-0000"] = "x"
    snapshot = await BootstrapService(storage).export_snapshot("source-space")  # type: ignore[arg-type]
    assert not any("analytics" in e.path or "hourly" in e.path or "operational" in e.path
               or e.path.startswith("_system") for e in snapshot.manifest.entries)


@pytest.mark.parametrize("known", [False, True])
async def test_r1_f1_record_buffered_before_delete_never_joins_the_recreated_space(
    wired, monkeypatch, local_only, known
):
    storage, _ = wired
    _seed_store(storage)
    _seed_committed_space(storage, "alpha")
    writer, registry, clock = install_writer(monkeypatch, storage)
    old_gen = await registry.for_write("alpha") if known else None
    writer.emit(rec.admission, space="alpha", note_key="before-delete", admitted_at=T0,
                size=1, category="todo")
    assert (await SpaceService().delete("alpha", bootstrap_admin=True))["status"] == "deleted"
    await settle_background()
    storage.objects["alpha/_meta.json"] = json.dumps({"space_id": "alpha", "created_at": "C2"})
    clock.now += timedelta(seconds=1)
    writer.emit(rec.admission, space="alpha", note_key="after-recreate", admitted_at=clock.now,
                size=1, category="todo")
    clock.now += timedelta(minutes=5)
    await writer.flush_if_due()
    new_gen, reason = await registry.verified("alpha", "C2")
    assert reason == "ok"
    load = await load_segment_day(storage, T0.date())
    admissions = [r for r in load.records.values() if r["kind"] == "admission"]
    served = [r for r in admissions if r["gen"] == new_gen]
    assert len(admissions) == 2 and len(served) == 1
    hidden = next(r for r in admissions if r["gen"] != new_gen)
    assert hidden["gen"] == old_gen  # the old generation if known, otherwise null


async def test_r1_close_hides_and_closes_even_when_the_clock_went_backwards():
    storage, clock = HiveFakeStorage(), Clock()
    storage.objects["alpha/_meta.json"] = json.dumps({"created_at": CREATED})
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    gen = await registry.for_write("alpha")
    clock.now = T0 - timedelta(hours=1)  # wall clock rolled back
    registry.close_in_memory("alpha")
    assert await registry.verified("alpha", CREATED) == (None, "superseded")
    assert await registry.close("alpha") is True
    stored = json.loads(storage.objects[generation_key("alpha")])
    assert stored["gen"] == gen and stored["closed_at"] is not None
    assert await registry.verified("alpha", CREATED) == (None, "superseded")


@pytest.mark.parametrize("order", ["restore_then_delete", "delete_then_restore"])
async def test_r1_same_millisecond_delete_and_restore_follow_lifecycle_order(order):
    storage, clock = HiveFakeStorage(), Clock()  # the clock never moves
    storage.objects["alpha/_meta.json"] = json.dumps({"created_at": CREATED})
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    old = await registry.for_write("alpha")
    if order == "restore_then_delete":
        restored = await registry.start_new("alpha", CREATED)
        registry.close_in_memory("alpha")
        assert await registry.verified("alpha", CREATED) == (None, "superseded")
        assert await registry.close("alpha") is True
        assert json.loads(storage.objects[generation_key("alpha")])["gen"] == restored
        assert json.loads(storage.objects[generation_key("alpha")])["closed_at"] is not None
    else:
        registry.close_in_memory("alpha")
        restored = await registry.start_new("alpha", CREATED)
        assert restored not in (None, old)
        assert await registry.verified("alpha", CREATED) == (restored, "ok")
        assert await registry.close("alpha") is True
        assert json.loads(storage.objects[generation_key("alpha")])["closed_at"] is None
        assert await registry.verified("alpha", CREATED) == (restored, "ok")
