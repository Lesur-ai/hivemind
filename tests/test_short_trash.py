"""Missing oracles for the recoverable SHORT trash (#1211).

Reuses the normal-consolidation fakes (``RecordingStorage``, ``_service``,
``_output``) and the surface ``_build``/``_token`` helpers; ordering of the
ordinary path is pinned by the extended normal-consolidation and
note-disposition oracles.
"""
from datetime import datetime, timedelta, timezone
import json
import random
from types import SimpleNamespace

import pytest

from live_mem.core import consolidator as consolidator_module
from live_mem.core import short_trash
from tests.test_normal_consolidation_safety import (
    META_KEY, NOTE, SPACE, RecordingStorage, _create, _output, _service,
)

OTHER = f"{SPACE}/live/20000101T000001_bob_decision_cafebabe.md"
SOURCE = '---\ntimestamp: "2000-01-01T00:00:00+00:00"\nagent: "alice"\ncategory: "observation"\ntags: []\nspace_id: "s"\n---\n\nExact é source\r\n'
NOW = datetime(2026, 10, 28, tzinfo=timezone.utc)


class TrashStorage(RecordingStorage):
    async def list_objects(self, prefix, max_keys=0, **_):
        rows = [{"Key": k, "Size": len(v)} for k, v in sorted(self.objects.items()) if k.startswith(prefix)]
        return rows[:max_keys] if max_keys else rows

    async def put_create_once(self, key, content, *, content_type="application/json"):
        self.events.append(("create", key))
        if key in self.objects:
            return False
        await super().put(key, content, content_type)
        return True


@pytest.fixture(autouse=True)
def retention(monkeypatch):
    # Patch only the trash's own reader: replacing get_settings globally would
    # leak a partial settings object into process singletons built meanwhile.
    settings = SimpleNamespace(short_trash_retention_days=30)
    monkeypatch.setattr(short_trash, "retention_days", lambda: settings.short_trash_retention_days)
    return settings


def _seed(storage):
    storage.objects[META_KEY] = json.dumps({"consolidation_count": 0})
    storage.objects[NOTE] = SOURCE
    storage.objects[OTHER] = "unrelated pending note"


async def _apply(storage, monkeypatch):
    monkeypatch.setattr(consolidator_module, "get_storage", lambda: storage)
    return await _service()._write_results(
        space_id=SPACE, llm_output=_output(_create("new.md")), bank_files=[],
        notes_keys=[NOTE], notes_count=1, usage={}, skip_meta=False)


def _entry(storage):
    return short_trash.entry_key(SPACE, short_trash.entry_id(NOTE, SOURCE))


# ── Retention before removal ────────────────────────────────────────────────

async def test_consumed_note_is_retained_byte_exact_before_its_delete(monkeypatch):
    storage = TrashStorage(); _seed(storage)
    result = await _apply(storage, monkeypatch)
    assert result["status"] == "ok" and result["notes_trash_failed"] == 0
    key = _entry(storage)
    document = json.loads(storage.objects[key])
    assert document["content"].encode() == SOURCE.encode()
    assert (document["source_key"], document["disposition"]) == (NOTE, "integrated")
    assert NOTE not in storage.objects and storage.objects[OTHER] == "unrelated pending note"
    events = storage.events
    assert events.index(("create", key)) < events.index(("get", key)) < events.index(("delete", NOTE))


class _Fault(TrashStorage):
    def __init__(self, mode):
        super().__init__(); self.mode = mode

    async def put_create_once(self, key, content, **kw):
        if self.mode == "create_raises":
            raise RuntimeError("PRIVATE backend detail")
        if self.mode == "ambiguous":
            await super().put_create_once(key, content, **kw)
            raise TimeoutError("lost reply")
        return await super().put_create_once(key, content, **kw)

    async def get(self, key):
        value = await super().get(key)
        if "/trash/" in key:
            if self.mode == "readback_none":
                return None
            if self.mode == "readback_raises":
                raise RuntimeError("PRIVATE backend detail")
            if self.mode == "readback_other" and value is not None:
                return value.replace("Exact", "Other")
        return value


@pytest.mark.parametrize("mode", ["create_raises", "ambiguous", "readback_none", "readback_raises", "readback_other"])
async def test_unverified_retention_keeps_the_source_and_reports_partial(mode, monkeypatch, caplog):
    storage = _Fault(mode); _seed(storage)
    result = await _apply(storage, monkeypatch)
    assert result["status"] == "partial" and result["reason"] == "trash_retention_failed"
    assert (result["notes_trash_failed"], result["notes_deleted"]) == (1, 0)
    assert storage.objects[NOTE] == SOURCE
    assert ("delete", NOTE) not in storage.events
    assert "PRIVATE" not in caplog.text and "Exact" not in caplog.text


async def test_conflicting_existing_entry_is_never_accepted_as_retention(monkeypatch):
    storage = TrashStorage(); _seed(storage)
    forged = short_trash.build(SPACE, NOTE, SOURCE, disposition="integrated", reason=None)
    forged["content"] = "different"
    storage.objects[_entry(storage)] = json.dumps(forged)
    result = await _apply(storage, monkeypatch)
    assert result["reason"] == "trash_retention_failed" and storage.objects[NOTE] == SOURCE


async def test_retry_after_ambiguous_create_converges_on_one_entry(monkeypatch):
    storage = _Fault("ambiguous"); _seed(storage)
    await _apply(storage, monkeypatch)
    first = dict(storage.objects)
    storage.mode = "none"
    result = await _apply(storage, monkeypatch)
    assert result["status"] == "ok" and NOTE not in storage.objects
    trash = [k for k in storage.objects if "/trash/" in k]
    assert trash == [_entry(storage)] and storage.objects[trash[0]] == first[trash[0]]


async def test_native_scope_admits_only_create_once_and_conditional_delete_of_entries():
    from live_mem.core.auth_native_values import mid_scope
    from live_mem.core.control_errors import ControlError
    key = short_trash.entry_key(SPACE, short_trash.entry_id(NOTE, SOURCE))
    request = SimpleNamespace(resource_scope=(SimpleNamespace(resource_kind="space", resource_id=SPACE,
        actions=("read", "write")),), worker_ref=SimpleNamespace(kind="core"), agent_id="a")

    def payload(key, operation, preimage=None, if_match=None):
        return SimpleNamespace(key=key, operation=operation, preimage=preimage, if_match=if_match, selected_agent="a")

    mid_scope(request, payload(key, "put"))
    mid_scope(request, payload(key, "delete", "x", "etag"))
    for bad in (payload(key, "put", "x", "etag"), payload(key, "delete"), payload(key, "delete", "x"),
                payload(f"{SPACE}/trash/other.json", "put"), payload(f"{SPACE}/trash/a/{key.rsplit('/', 1)[1]}", "put"),
                payload(f"other/trash/{key.rsplit('/', 1)[1]}", "put")):
        with pytest.raises(ControlError):
            mid_scope(request, bad)


# ── Expiry and bounded cleanup ──────────────────────────────────────────────

def _put_entry(storage, index, *, age_days, content=None, space=SPACE):
    key = f"{space}/live/20260101T{index:06d}_alice_observation_{index:08x}.md"
    content = content or f"note {index}"
    document = short_trash.build(space, key, content, disposition="discarded", reason="obsolete",
                                 trashed_at=NOW - timedelta(days=age_days))
    entry = short_trash.entry_key(space, document["entry_id"])
    storage.objects[entry] = short_trash.encode(document)
    return entry, document["entry_id"], key


async def test_cleanup_removes_only_valid_entries_proven_expired(retention):
    storage = TrashStorage()
    old, _, _ = _put_entry(storage, 1, age_days=31)
    fresh, _, _ = _put_entry(storage, 2, age_days=29)
    boundary, _, _ = _put_entry(storage, 3, age_days=30)
    invalid, _, _ = _put_entry(storage, 4, age_days=400)
    storage.objects[invalid] = storage.objects[invalid].replace("note 4", "tampered")
    result = await short_trash.cleanup(storage, SPACE, now=NOW)
    assert result == {"deleted": 2, "invalid": 1, "scanned": 4}
    assert old not in storage.objects and boundary not in storage.objects
    assert fresh in storage.objects and invalid in storage.objects
    # A shorter global setting applies to existing entries at the next evaluation.
    retention.short_trash_retention_days = 1
    assert (await short_trash.cleanup(storage, SPACE, now=NOW))["deleted"] == 1


async def test_cleanup_reads_and_deletes_one_bounded_window():
    storage = TrashStorage()
    for index in range(short_trash.CLEANUP_READ_LIMIT + 6):
        _put_entry(storage, index, age_days=90)
    result = await short_trash.cleanup(storage, SPACE, now=NOW, rng=random.Random(7))
    assert result["deleted"] == result["scanned"] == short_trash.CLEANUP_READ_LIMIT
    assert len([k for k in storage.objects if "/trash/" in k]) == 6


async def test_ordinary_consolidation_runs_cleanup_but_exact_selection_does_not(monkeypatch):
    from tests.test_note_disposition import SPACE as SEEDED, _bind_direct_local, _ok, _plan, _seed_bank, _seed_notes, _edit
    for exact in (False, True):
        storage = TrashStorage(); _seed_bank(storage); keys = _seed_notes(storage, 1)
        expired, _, _ = _put_entry(storage, 9, age_days=400, space=SEEDED)
        _bind_direct_local(monkeypatch, storage)
        service = _service(); service._batch_size = 3; service._validation_enabled = False; service._max_notes = 100
        service._bank_file_max_size = 35000

        async def call_llm(_messages):
            return _ok(_plan([_edit([1])]))

        service._call_llm = call_llm
        result = await service.consolidate(space_id=SEEDED, enforce_cooldown=False,
                                           **({"note_keys": keys} if exact else {}))
        assert result["notes_deleted"] == 1, result
        assert (expired in storage.objects) is exact


# ── Isolation from ordinary SHORT surfaces ──────────────────────────────────

async def test_short_read_search_and_selection_never_see_trash(monkeypatch):
    from live_mem.core.live import LiveService
    storage = TrashStorage(); _seed(storage)
    await _apply(storage, monkeypatch)
    monkeypatch.setattr("live_mem.core.live._is_confirmed_hive", lambda *_: _false())
    service = LiveService(read_storage=storage)
    read = await service.read_notes(SPACE)
    assert [n["filename"] for n in read["notes"]] == [OTHER.rsplit("/", 1)[1]]
    monkeypatch.setattr("live_mem.core.live.get_storage", lambda: storage)
    assert (await service.search_notes(SPACE, "Exact"))["total"] == 0
    assert all("/trash/" not in n["key"] for n in await storage.list_and_get(f"{SPACE}/live/"))


async def _false():
    return False


# ── Explicit discovery and reading ──────────────────────────────────────────

async def test_list_is_newest_first_bounded_filtered_and_hides_expired():
    storage = TrashStorage()
    ids = [_put_entry(storage, i, age_days=1, content=f"budget {i}")[1] for i in range(5)]
    _put_entry(storage, 7, age_days=45, content="budget expired")
    page = await short_trash.list_entries(storage, SPACE, query="BUDGET", limit=2, now=NOW)
    assert [e["entry_id"] for e in page["entries"]] == [ids[4], ids[3]]
    assert page["has_more"] and page["entries"][0]["preview"] == "budget 4"
    assert page["expired_hidden"] == 1  # the newest key is the expired one
    rest = await short_trash.list_entries(storage, SPACE, query="budget", cursor=page["next_cursor"], limit=50, now=NOW)
    assert [e["entry_id"] for e in rest["entries"]] == [ids[2], ids[1], ids[0]]
    assert rest["expired_hidden"] == 0 and not rest["has_more"]
    for bad in (dict(limit=0), dict(limit=51), dict(cursor="../x")):
        with pytest.raises(short_trash.TrashError):
            await short_trash.list_entries(storage, SPACE, now=NOW, **bad)


async def test_read_returns_exact_original_bytes_and_per_entry_states():
    storage = TrashStorage()
    _, live_id, _ = _put_entry(storage, 1, age_days=1, content=SOURCE)
    _, gone_id, _ = _put_entry(storage, 2, age_days=60)
    missing = "20260101T000003-" + "0" * 64
    result = await short_trash.read_entries(storage, SPACE, f"{live_id},{gone_id},{missing}", now=NOW)
    states = {e["entry_id"]: e["status"] for e in result["entries"]}
    assert states == {live_id: "ok", gone_id: "expired", missing: "not_found"}
    assert result["entries"][0]["raw"] == SOURCE
    with pytest.raises(short_trash.TrashError):
        await short_trash.read_entries(storage, SPACE, ",".join([missing] * 2), now=NOW)


# ── Restore ─────────────────────────────────────────────────────────────────

async def _restore(storage, ids, authorize=lambda agent: None):
    effects = []

    async def before_effect(keys, note_agent):
        effects.extend(keys)

    result = await short_trash.restore_entries(storage, SPACE, ids, authorize=authorize,
                                               before_effect=before_effect, now=NOW)
    return result, effects


async def _noop(keys, note_agent):
    return None


async def test_restore_returns_exact_note_once_without_mid_effects():
    storage = TrashStorage()
    entry, identifier, key = _put_entry(storage, 1, age_days=1, content=SOURCE)
    result, effects = await _restore(storage, identifier)
    assert result["results"] == [{"entry_id": identifier, "status": "restored", "source_filename": key.rsplit("/", 1)[1]}]
    assert storage.objects[key] == SOURCE and entry not in storage.objects and effects == [key, entry]
    assert all(e[1].startswith((f"{SPACE}/live/", f"{SPACE}/trash/")) for e in storage.events if e[0] in ("put", "delete"))
    assert "consolidation" in result["message"]
    again, _ = await _restore(storage, identifier)
    assert again["results"][0]["status"] == "not_found" and storage.objects[key] == SOURCE


async def test_restore_retry_after_crash_is_idempotent_and_conflict_never_overwrites():
    storage = TrashStorage()
    entry, identifier, key = _put_entry(storage, 1, age_days=1, content=SOURCE)
    storage.objects[key] = SOURCE  # crashed after the note write, before entry removal
    result, effects = await _restore(storage, identifier)
    assert result["results"][0]["status"] == "already_active" and entry not in storage.objects
    assert effects == [entry]
    entry, identifier, key = _put_entry(storage, 2, age_days=1)
    storage.objects[key] = "a different active note"
    result, _ = await _restore(storage, identifier)
    assert result["results"][0]["status"] == "conflict" and result["status"] == "partial"
    assert storage.objects[key] == "a different active note" and entry in storage.objects


async def test_expired_forbidden_and_pending_entries_fail_before_any_effect():
    storage = TrashStorage()
    _, expired, _ = _put_entry(storage, 1, age_days=31)
    _, other, _ = _put_entry(storage, 2, age_days=1)
    _, held, held_key = _put_entry(storage, 3, age_days=1)
    from live_mem.core.consolidation_journal import Journal, digest, encoded
    sources = [[held_key, digest("note 3")]]
    marker = dict(version=1, consolidation_id=digest(encoded(sources)), recorded_at="2026-10-27T00:00:00Z", sources=sources)
    storage.objects[Journal(storage, SPACE).pending_key(marker["consolidation_id"])] = encoded(marker)
    before = dict(storage.objects)
    result, effects = await _restore(storage, f"{expired},{other}", authorize=lambda agent: "manage_required")
    assert [r["status"] for r in result["results"]] == ["expired", "forbidden"]
    result, more = await _restore(storage, held)
    assert result["results"][0]["status"] == "pending_consolidation"
    assert effects == more == [] and storage.objects == before


@pytest.mark.parametrize("lands", ["before_reply", "after_retry"])
async def test_ambiguous_restore_write_never_yields_two_active_copies(lands):
    """R4-2: a timed-out write landing early or late still leaves one note."""
    class Lost(TrashStorage):
        delayed = None

        async def put_create_once(self, key, content, **kw):
            if lands == "after_retry" and self.delayed is None:
                self.delayed = (key, content)  # lands later, after the retry
                raise TimeoutError("lost reply")
            created = await super().put_create_once(key, content, **kw)
            if self.delayed is None:
                self.delayed = ()
                raise TimeoutError("lost reply")
            return created

    storage = Lost()
    entry, identifier, key = _put_entry(storage, 1, age_days=1)
    result, _ = await _restore(storage, identifier)
    assert result["results"][0]["status"] == "failed" and entry in storage.objects
    result, _ = await _restore(storage, identifier)
    assert result["results"][0]["status"] in ("restored", "already_active") and entry not in storage.objects
    if storage.delayed:
        assert await TrashStorage.put_create_once(storage, *storage.delayed) is False  # same key: no second copy
    assert [k for k in storage.objects if "/live/" in k] == [key] and storage.objects[key] == "note 1"


# ── Tool authorization ──────────────────────────────────────────────────────

@pytest.fixture
def tool_env(monkeypatch):
    from live_mem.core import engines, reservation_guard
    from live_mem.core.hivemind import lifecycle
    from live_mem.core.write_sink import DirectLocalWriteSink
    storage = TrashStorage(); storage.objects[f"{SPACE}/_meta.json"] = "{}"
    monkeypatch.setattr("live_mem.core.storage.get_storage", lambda: storage)

    class Registry:
        async def short_engine(self, space_id):
            return SimpleNamespace(write_sink=DirectLocalWriteSink(storage))

    async def allowed(*_):
        return None

    async def direct(*_):
        return lifecycle.WriteRoute.DIRECT_LOCAL

    monkeypatch.setattr(engines, "get_engine_registry", lambda: Registry())
    monkeypatch.setattr(reservation_guard, "assert_space_not_reserved", allowed)
    monkeypatch.setattr(reservation_guard, "assert_direct_local_allowed", allowed)
    monkeypatch.setattr(lifecycle, "resolve_write_route", direct)
    monkeypatch.setattr(short_trash, "_now", lambda: NOW)
    return storage


async def _call(name, token, **arguments):
    from tests.test_mcp_tool_surface import _build, _token
    from live_mem.auth.context import current_token_info
    mcp, _ = _build()
    handle = current_token_info.set(_token(*token))
    try:
        return await mcp._tool_manager._tools[name].fn(**arguments)
    finally:
        current_token_info.reset(handle)


async def test_tools_keep_space_scope_and_write_or_manage_authority(tool_env):
    storage = tool_env

    def note(agent):
        return f'---\nagent: "{agent}"\ncategory: "decision"\n---\n\nbody {agent}\n'

    _, own, own_key = _put_entry(storage, 1, age_days=1, content=note("alice"))
    _, foreign, foreign_key = _put_entry(storage, 2, age_days=1, content=note("bob"))
    denied = await _call("short_trash_list", ("alice", ["read"], ["elsewhere"]), space_id=SPACE)
    assert denied["status"] == "error" and "body" not in json.dumps(denied)
    listed = await _call("short_trash_list", ("alice", ["read"], [SPACE]), space_id=SPACE)
    assert {e["agent"] for e in listed["entries"]} == {"alice", "bob"}
    read_only = await _call("short_trash_restore", ("alice", ["read"], [SPACE]), space_id=SPACE, entry_ids=own)
    assert read_only["status"] == "error" and own_key not in storage.objects
    writer = await _call("short_trash_restore", ("alice", ["write"], [SPACE]), space_id=SPACE,
                         entry_ids=f"{own},{foreign}")
    assert [(r["status"], r.get("code")) for r in writer["results"]] == [("restored", None), ("forbidden", "manage_required")]
    assert own_key in storage.objects and foreign_key not in storage.objects
    manager = await _call("short_trash_restore", ("alice", ["manage"], [SPACE]), space_id=SPACE, entry_ids=foreign)
    assert manager["results"][0]["status"] == "restored" and foreign_key in storage.objects


async def test_restore_refuses_a_shared_space_and_a_running_consolidation(tool_env, monkeypatch):
    from live_mem.core import engines
    from live_mem.core.locks import get_lock_manager
    _, identifier, key = _put_entry(tool_env, 1, age_days=1)
    lock = get_lock_manager().consolidation(SPACE)
    async with lock:
        busy = await _call("short_trash_restore", ("alice", ["manage"], [SPACE]), space_id=SPACE, entry_ids=identifier)
    assert busy["status"] == "busy" and key not in tool_env.objects

    class Staged:
        async def short_engine(self, space_id):
            return SimpleNamespace(write_sink=object())

    monkeypatch.setattr(engines, "get_engine_registry", lambda: Staged())
    staged = await _call("short_trash_restore", ("alice", ["manage"], [SPACE]), space_id=SPACE, entry_ids=identifier)
    assert staged["status"] == "error" and key not in tool_env.objects


# ── Round-1..4 review regressions (R1-1 replay class, R1-2 authority, R1-3 expiry) ──

def _seeded_service(monkeypatch, storage):
    from tests.test_note_disposition import _bind_direct_local
    _bind_direct_local(monkeypatch, storage)
    service = _service(); service._batch_size = 3; service._validation_enabled = False
    service._bank_file_max_size = 35000
    return service


async def test_restored_discarded_note_is_inferred_again_not_replayed(monkeypatch):
    """R1-1: discard -> restore -> a changed model sees the note again."""
    from tests.test_note_disposition import SPACE as SEEDED, _discard, _edit, _ok, _plan, _seed_bank, _seed_notes
    storage = TrashStorage(); _seed_bank(storage); (key,) = _seed_notes(storage, 1)
    original = storage.objects[key]
    service = _seeded_service(monkeypatch, storage)
    seen = []
    plans = iter([_ok(_plan(discarded=[_discard(1, "obsolete")])), _ok(_plan([_edit([1])]))])

    async def call_llm(messages):
        seen.append(json.dumps(messages))
        return next(plans)

    service._call_llm = call_llm
    first = await service.consolidate(space_id=SEEDED, enforce_cooldown=False)
    assert first["notes_discarded"] == [1] and key not in storage.objects
    (identifier,) = [k.rsplit("/", 1)[1][:-5] for k in storage.objects if "/trash/" in k]
    restored = await short_trash.restore_entries(storage, SEEDED, identifier, authorize=lambda a: None,
                                                 before_effect=_noop)
    assert restored["results"][0]["status"] == "restored" and storage.objects[key] == original
    second = await service.consolidate(space_id=SEEDED, enforce_cooldown=False)
    assert len(seen) == 2 and second["notes_applied"] == [1], second
    assert original.split("---")[-1].strip() in seen[1]
    # The journal kept the first decision and recorded a second generation.
    prepares = [json.loads(v) for k, v in storage.objects.items() if k.endswith(".prepare.json")]
    assert sorted(p.get("generation", 0) for p in prepares) == [0, 1]


@pytest.mark.parametrize("drop_newer", [False, True])
async def test_retry_after_failed_entry_removal_and_reconsumption_never_replays(drop_newer, monkeypatch):
    """R2/R3: restore lands, its entry removal fails, the restored note is
    consumed again (its newer entry possibly cleaned), then the original entry
    is retried; every reappearance is inferred afresh."""
    from tests.test_note_disposition import SPACE as SEEDED, _discard, _edit, _ok, _plan, _seed_bank, _seed_notes

    class StickyEntry(TrashStorage):
        sticky = None

        async def delete(self, key):
            if key == self.sticky:
                raise RuntimeError("lost entry removal")
            await super().delete(key)

    storage = StickyEntry(); _seed_bank(storage); (key,) = _seed_notes(storage, 1)
    service = _seeded_service(monkeypatch, storage)
    calls = []
    plans = iter([_ok(_plan(discarded=[_discard(1, "obsolete")])), _ok(_plan(discarded=[_discard(1, "obsolete")])),
                  _ok(_plan([_edit([1])]))])

    async def call_llm(messages):
        calls.append(messages)
        return next(plans)

    service._call_llm = call_llm
    await service.consolidate(space_id=SEEDED, enforce_cooldown=False)
    (first,) = [k for k in storage.objects if "/trash/" in k]
    first_id = first.rsplit("/", 1)[1][:-5]
    storage.sticky = first
    restored = await short_trash.restore_entries(storage, SEEDED, first_id, authorize=lambda a: None, before_effect=_noop)
    assert restored["results"][0]["trash_entry_retained"] is True
    await service.consolidate(space_id=SEEDED, enforce_cooldown=False)  # consumes the restored note
    assert len(calls) == 2 and key not in storage.objects
    storage.sticky = None
    if drop_newer:
        # Same bytes, same entry ID: the retained entry is the only copy left.
        assert [k for k in storage.objects if "/trash/" in k] == [first]
    retried = await short_trash.restore_entries(storage, SEEDED, first_id, authorize=lambda a: None, before_effect=_noop)
    assert retried["results"][0]["status"] == "restored" and key in storage.objects
    result = await service.consolidate(space_id=SEEDED, enforce_cooldown=False)
    assert len(calls) == 3 and result["notes_applied"] == [1]  # inferred afresh, never replayed


async def test_restore_refuses_a_copy_held_by_an_unfinished_batch(monkeypatch):
    """R4-1: the restored note was consumed but its own delete failed, so its
    batch is still pending; a retry must not accept that copy."""
    from tests.test_note_disposition import SPACE as SEEDED, _discard, _ok, _plan, _seed_bank, _seed_notes

    class FailingNoteDelete(TrashStorage):
        fail = None

        async def delete(self, key):
            if key == self.fail:
                raise RuntimeError("lost delete")
            await super().delete(key)

    storage = FailingNoteDelete(); _seed_bank(storage); (key,) = _seed_notes(storage, 1)
    service = _seeded_service(monkeypatch, storage)
    plans = iter([_ok(_plan(discarded=[_discard(1, "obsolete")]))] * 2)

    async def call_llm(messages):
        return next(plans)

    service._call_llm = call_llm
    await service.consolidate(space_id=SEEDED, enforce_cooldown=False)
    (entry,) = [k for k in storage.objects if "/trash/" in k]
    identifier = entry.rsplit("/", 1)[1][:-5]
    storage.objects[key] = json.loads(storage.objects[entry])["content"]  # an earlier restore landed
    storage.fail = key
    await service.consolidate(space_id=SEEDED, enforce_cooldown=False)  # consumed, delete fails
    assert key in storage.objects
    result = await short_trash.restore_entries(storage, SEEDED, identifier, authorize=lambda a: None, before_effect=_noop)
    assert result["results"][0]["status"] == "pending_consolidation" and entry in storage.objects


def test_journal_generations_keep_v1_identity_and_reject_tampering():
    from live_mem.core.consolidation_journal import JournalError, batch_id, digest, encoded
    notes = [{"key": NOTE, "content": SOURCE}]
    assert batch_id(notes) == digest(encoded([(NOTE, digest(SOURCE))]))  # unchanged v1 identity
    assert len({batch_id(notes, n) for n in range(5)}) == 5
    for bad in (-1, 100, True, "1"):
        with pytest.raises(JournalError):
            batch_id(notes, bad)


async def test_manage_lost_during_restore_reads_refuses_foreign_effects(tool_env, monkeypatch):
    """R1-2: a manage-to-write downgrade between authorization and the effect."""
    from live_mem.auth.context import current_token_info
    storage = tool_env
    content = '---\nagent: "bob"\ncategory: "decision"\n---\n\nbody bob\n'
    entry, identifier, key = _put_entry(storage, 1, age_days=1, content=content)
    real_get = storage.get

    async def downgrading_get(k):
        if k == key:  # the awaited active-note read, after authorization
            current_token_info.set({"client_name": "alice", "permissions": ["write"], "allowed_resources": [SPACE]})
        return await real_get(k)

    storage.get = downgrading_get
    result = await _call("short_trash_restore", ("alice", ["manage"], [SPACE]), space_id=SPACE, entry_ids=identifier)
    assert result["results"][0]["status"] == "failed"
    assert key not in storage.objects and entry in storage.objects


@pytest.mark.parametrize("shorten", [False, True])
async def test_expired_existing_entry_never_authorizes_source_deletion(shorten, retention, monkeypatch):
    """R1-3: a lapsed earlier generation is replaced before the source goes."""
    storage = TrashStorage(); _seed(storage)
    old = short_trash.build(SPACE, NOTE, SOURCE, disposition="integrated", reason=None,
                            trashed_at=datetime.now(timezone.utc) - timedelta(days=10 if shorten else 31))
    storage.objects[_entry(storage)] = short_trash.encode(old)
    if shorten:
        retention.short_trash_retention_days = 5  # a reduction expires the old entry
    result = await _apply(storage, monkeypatch)
    assert result["status"] == "ok" and NOTE not in storage.objects
    fresh = json.loads(storage.objects[_entry(storage)])
    assert fresh["trashed_at"] != old["trashed_at"] and not short_trash.is_expired(fresh)
    assert (await short_trash.read_entries(storage, SPACE, fresh["entry_id"]))["entries"][0]["status"] == "ok"


@pytest.mark.parametrize("value,valid", [(1, True), (3650, True), (0, False), (3651, False), (-1, False)])
def test_global_retention_setting_is_a_finite_positive_day_count(value, valid, monkeypatch):
    from tests.test_config import _make_settings
    monkeypatch.delenv("SHORT_TRASH_RETENTION_DAYS", raising=False)
    assert _make_settings().short_trash_retention_days == 30
    if valid:
        assert _make_settings(short_trash_retention_days=value).short_trash_retention_days == value
    else:
        with pytest.raises(ValueError, match="SHORT_TRASH_RETENTION_DAYS"):
            _make_settings(short_trash_retention_days=value)


async def test_stale_marker_after_failed_cleanup_never_blocks_restore(monkeypatch):
    """R5: every source was consumed but the pending-marker delete failed; an
    empty retry cannot retire it, so restore reconciles it with the same proof."""
    from tests.test_note_disposition import SPACE as SEEDED, _discard, _ok, _plan, _seed_bank, _seed_notes

    class StickyMarker(TrashStorage):
        broken = True

        async def delete(self, key):
            if self.broken and "/journal/pending/" in key:
                raise RuntimeError("lost marker cleanup")
            await super().delete(key)

    storage = StickyMarker(); _seed_bank(storage); (key,) = _seed_notes(storage, 1)
    service = _seeded_service(monkeypatch, storage)

    async def call_llm(messages):
        return _ok(_plan(discarded=[_discard(1, "obsolete")]))

    service._call_llm = call_llm
    await service.consolidate(space_id=SEEDED, enforce_cooldown=False)
    markers = [k for k in storage.objects if "/journal/pending/" in k]
    assert key not in storage.objects and len(markers) == 1
    storage.broken = False
    idle = await service.consolidate(space_id=SEEDED, enforce_cooldown=False)
    assert idle["notes_processed"] == 0 and markers[0] in storage.objects  # empty retry cannot retire it
    (entry,) = [k for k in storage.objects if "/trash/" in k]
    effects = []

    async def before_effect(keys, note_agent):
        effects.extend(keys)

    result = await short_trash.restore_entries(storage, SEEDED, entry.rsplit("/", 1)[1][:-5],
                                               authorize=lambda a: None, before_effect=before_effect)
    assert result["results"][0]["status"] == "restored" and key in storage.objects
    assert markers[0] not in storage.objects and effects[0] == markers[0]  # guarded retirement first


# ── Native facade under an auth-mode epoch wrapper (#1414) ──────────────────

class _CappedNativeFacade:
    """Real ``MidStorage`` type whose own listing is capped like the exact facade."""

    @staticmethod
    def build(plain):
        from live_mem.core.auth_mid import MidStorage

        class Facade(MidStorage):
            def __init__(self):
                self.adapter = SimpleNamespace(runtime=SimpleNamespace(storage=plain))
                self.space, self.observations = SPACE, {}
                self.exact_listings = 0

            async def list_objects(self, prefix, max_keys=0):
                self.exact_listings += 1
                rows = await plain.list_objects(prefix)
                if len(rows) > 512:
                    raise RuntimeError("exact_io_inventory_capacity")
                return rows

            async def get(self, key):
                return await plain.get(key)

            async def delete(self, key):
                return await plain.delete(key)

        return Facade()


def _epoch(inner, monkeypatch, proofs):
    from live_mem.core import local_mode

    async def prove(context, space):
        proofs.append(space)
        if proofs.count(space) > proofs.limit:
            raise local_mode.LocalModeError("mode_changed")

    monkeypatch.setattr(local_mode, "prove_job_effect", prove)
    return local_mode.EpochJobStorage(inner, {"auth_mode": "on", "mode_epoch": 2}, SPACE)


class _Proofs(list):
    limit = 10 ** 9


@pytest.mark.parametrize("wrapped", [False, True])
def test_native_cleanup_listing_is_the_plain_runtime_storage_with_or_without_epoch(wrapped, monkeypatch):
    plain = TrashStorage()
    facade = _CappedNativeFacade.build(plain)
    storage = _epoch(facade, monkeypatch, _Proofs()) if wrapped else facade
    assert consolidator_module._trash_cleanup_listing(storage) is plain


def test_non_native_cleanup_listing_is_unchanged(monkeypatch):
    plain = TrashStorage()
    assert consolidator_module._trash_cleanup_listing(plain) is plain
    # on/epoch-zero and plain epoch work list through the storage they were given.
    wrapper = _epoch(plain, monkeypatch, _Proofs())
    assert consolidator_module._trash_cleanup_listing(wrapper) is wrapper


async def test_epoch_native_cleanup_removes_expired_entries_above_the_facade_cap(monkeypatch):
    plain = TrashStorage()
    for index in range(520):
        _put_entry(plain, index, age_days=90)
    facade = _CappedNativeFacade.build(plain)
    proofs = _Proofs()
    storage = _epoch(facade, monkeypatch, proofs)
    with pytest.raises(RuntimeError):  # the facade alone would defer every cleanup
        await short_trash.cleanup(storage, SPACE, now=NOW)
    listing = consolidator_module._trash_cleanup_listing(storage)
    result = await short_trash.cleanup(storage, SPACE, listing=listing, now=NOW, rng=random.Random(1))
    assert result["deleted"] == result["scanned"] == short_trash.CLEANUP_READ_LIMIT
    assert facade.exact_listings == 1
    assert len(proofs) == result["deleted"]  # every delete re-proved the epoch


async def test_epoch_native_cleanup_effects_stay_guarded_when_the_epoch_moves(monkeypatch):
    from live_mem.core.local_mode import LocalModeError
    plain = TrashStorage()
    entries = [_put_entry(plain, index, age_days=90)[0] for index in range(520)]
    proofs = _Proofs()
    proofs.limit = 3
    storage = _epoch(_CappedNativeFacade.build(plain), monkeypatch, proofs)
    listing = consolidator_module._trash_cleanup_listing(storage)
    with pytest.raises(LocalModeError, match="mode_changed"):
        await short_trash.cleanup(storage, SPACE, listing=listing, now=NOW, rng=random.Random(1))
    assert len([k for k in entries if k not in plain.objects]) == 3
    assert storage.refused == "mode_changed"  # latched: no later effect is issued
