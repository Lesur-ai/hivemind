"""Authorized public read of hourly summaries and sources, FEED #1457.

Real HOUR worker, reader and storage objects on deterministic fakes (HOUR's
fixtures), real credential evaluation (v2 allowlist, admin, legacy-v3
projection, managed current rights). Oracles: newest-ten selection after
authorization, stable ties, all-source admission, authorship is no grant,
existence non-disclosure, revocation in flight and between reads (no cache),
deletion, recreation and restore, live/consolidated/expired/changed source
text, the unfinished hour, factual pending/failed states, bounds, and zero
inference or writes on every read path.
"""

from __future__ import annotations

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from live_mem.core.analytics.generations import GenerationRegistry
from live_mem.core.analytics.store import MutableObjectCache
from live_mem.core.hourly import feed as hf
from live_mem.core.hourly import records as rec
from live_mem.core.hourly.feed import HourlyFeed, admission
from live_mem.core.hourly.query import HourlySummaryReader
from live_mem.core.hourly.worker import HourlyWorker
from tests.analytics_history_support import Clock, make_space
from tests.test_hourly_summaries import (
    CREATED, H, SETTLED, HourStorage, Inventory, Provider, _error, consolidate, note,
)

ADMIN = {"permissions": ["admin"], "allowed_resources": [], "client_name": "root"}
FROM = "2026-10-29T09:00:00.000+00:00"


def viewer(*spaces, name="viewer"):
    return {"permissions": ["read"], "allowed_resources": list(spaces), "client_name": name}


def build(spaces=("alpha",), *, now=SETTLED, replies=()):
    storage = HourStorage()
    for space in spaces:
        make_space(storage, space, CREATED)
    clock = Clock(now)
    registry = GenerationRegistry(storage, MutableObjectCache(storage), clock=clock)
    provider = Provider(*replies)
    worker = HourlyWorker(storage, registry, Inventory(storage), retention_days=30,
                          trash_days=lambda: 30, clock=clock, provider=lambda: provider)
    reader = HourlySummaryReader(storage, registry, retention_days=30, trash_days=lambda: 30, clock=clock)
    feed = HourlyFeed(reader, Inventory(storage), storage, trash_days=lambda: 30, clock=clock)
    return SimpleNamespace(storage=storage, clock=clock, registry=registry, provider=provider,
                           worker=worker, reader=reader, feed=feed)


async def listed(env, token=ADMIN, **kwargs):
    return await env.feed.summaries(token, **kwargs)


async def ref_of(env, space="alpha", hour=H):
    """The ref a listing shows for that hour now (a dummy when there is none)."""

    entry = await env.reader.hour_entry(space, hour)
    return entry["ref"] if entry else "0" * 32


async def expand(env, token=ADMIN, *, space_id="alpha", hour=FROM, sources="0", entry=None):
    """Expand sources the way Home does: with the ref the listing shows."""

    if entry is None:
        try:
            at = rec.parse_time(hour)
        except Exception:
            at = H
        entry = await ref_of(env, space_id, at) if at == rec.floor_hour(at) else "0" * 32
    return await env.feed.sources(token, space_id=space_id, hour=hour, entry=entry, sources=sources)


@pytest.fixture(params=["read", "managed"])
def scoped_caller(request, monkeypatch):
    """A caller that can read ``alpha`` only, through each identity kind."""

    if request.param == "read":
        return viewer("alpha")
    from live_mem.auth import context
    from live_mem.core import auth_runtime

    rights = {"alpha": frozenset({"read"})}
    monkeypatch.setattr(auth_runtime, "_runtime", SimpleNamespace(
        managed_actions=lambda info, space, actions: rights.get(space, frozenset()) & set(actions),
        managed_spaces=lambda info: tuple(sorted(rights))))
    return {"type": context.MANAGED_TYPE, "mode": "managed", "permissions": [],
            "allowed_resources": [], "client_name": "managed-agent"}


# ── selection, order and shape ───────────────────────────────────────────


async def test_newest_ten_across_spaces_with_stable_ties_and_inert_shape():
    env = build(("gamma", "alpha", "beta"))
    for space in ("alpha", "beta", "gamma"):
        for back in range(5):
            note(env.storage, H - timedelta(hours=back, minutes=-5), space=space, body=f"{space} work.")
    await env.worker.cycle()
    result = await listed(env)
    assert result["status"] == "ok" and result["content"] == "untrusted_data"
    order = [(e["interval"]["from"], e["space_id"]) for e in result["entries"]]
    assert len(order) == 10
    assert order == sorted(order, key=lambda o: (-rec.parse_time(o[0]).timestamp(), o[1]))
    assert order[:3] == [(FROM, "alpha"), (FROM, "beta"), (FROM, "gamma")]
    first = result["entries"][0]
    assert first["interval"] == {"from": FROM, "to": "2026-10-29T10:00:00.000+00:00"}
    assert first["status"] == "ok" and first["title"] and first["contributors"] == ["alice"]
    assert first["generated_at"] and first["coverage"]["captured"] == 1
    assert first["sources"] == [{"index": 0, "availability": "live", "at": "2026-10-29T09:05:00.000+00:00",
                                 "agent": "alice", "category": "progress"}]
    dumped = json.dumps(result)
    for secret in ("/live/", "sha256", "trash", "agent_id", "owner_id", "alpha work."):
        assert secret not in dumped, secret
    assert result["scope"] == {"spaces": 3, "denied": []}
    assert [e["space_id"] for e in (await listed(env, limit=2))["entries"]] == ["alpha", "beta"]


async def test_admission_runs_before_selection_so_hidden_entries_never_take_a_slot():
    env = build(("alpha", "beta"))
    for back in range(3):
        note(env.storage, H - timedelta(hours=back, minutes=-5), space="alpha")
        note(env.storage, H - timedelta(hours=back + 3, minutes=-5), space="beta")
    await env.worker.cycle()
    # alpha's three newer hours are inadmissible: beta's older ones fill the limit.
    result = await env.reader.recent(["alpha", "beta"], limit=2, admit=lambda space, sources: space != "alpha")
    assert [e["space_id"] for e in result["entries"]] == ["beta", "beta"]
    scoped = await listed(env, viewer("beta"), limit=2)
    assert [e["space_id"] for e in scoped["entries"]] == ["beta", "beta"]


async def test_every_source_must_reconcile_and_be_readable():
    admit = admission(viewer("alpha"))
    own = {"key": "alpha/live/20261029T090500_alice_progress_aa.md"}
    foreign = {"key": "beta/live/20261029T090600_alice_progress_bb.md"}
    assert admit("alpha", [own]) is True
    assert admit("alpha", [own, own]) is True
    assert admit("alpha", [own, foreign]) is False  # a later source is checked too
    assert admit("alpha", [foreign]) is False
    assert admit("alpha", [own, {"key": None}]) is False
    assert admission(viewer("beta"))("alpha", [own]) is False
    assert admission(viewer("alpha", "beta"))("alpha", [own, foreign]) is False  # lineage


async def test_a_revision_whose_lineage_names_another_space_fails_closed():
    env = build(("alpha", "beta"))
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    gen = await env.registry.for_write("alpha")
    key = rec.revision_key("alpha", gen, H, 0)
    document = json.loads(env.storage.objects[key])
    document["sources"][0]["key"] = document["sources"][0]["key"].replace("alpha/", "beta/", 1)
    env.storage.objects[key] = json.dumps(document)
    assert (await listed(env))["entries"] == []
    assert (await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0"))["code"] == "not_found"


async def test_authorship_grants_nothing_and_denied_ids_reveal_no_existence():
    env = build(("alpha", "beta"))
    note(env.storage, H + timedelta(minutes=5), space="alpha", agent="alice")
    note(env.storage, H + timedelta(minutes=6), space="beta", agent="alice", suffix="cc33dd44")
    await env.worker.cycle()
    alice = viewer("alpha", name="alice")
    result = await listed(env, alice)
    assert [e["space_id"] for e in result["entries"]] == ["alpha"]
    forbidden = await listed(env, alice, space_ids="beta")
    unknown = await listed(env, alice, space_ids="nope")
    for answer, space in ((forbidden, "beta"), (unknown, "nope")):
        assert answer["entries"] == [] and answer["scope"] == {"spaces": 0, "denied": [space]}
        assert answer["coverage"]["unverified"] == [] and answer["status"] == "ok"
    forbidden_src = await expand(env, alice, space_id="beta", hour=FROM, sources="0")
    unknown_src = await expand(env, alice, space_id="nope", hour=FROM, sources="0")
    absent_hour = await expand(env, alice, space_id="alpha", hour="2026-10-29T07:00:00Z", sources="0")
    assert forbidden_src == unknown_src == absent_hour
    assert forbidden_src["code"] == "not_found"


async def test_each_identity_kind_sees_only_currently_readable_spaces(scoped_caller):
    env = build(("alpha", "beta"))
    note(env.storage, H + timedelta(minutes=5), space="alpha")
    note(env.storage, H + timedelta(minutes=6), space="beta", suffix="cc33dd44")
    await env.worker.cycle()
    result = await listed(env, scoped_caller)
    assert [e["space_id"] for e in result["entries"]] == ["alpha"]
    assert (await expand(env, scoped_caller, space_id="beta", hour=FROM, sources="0"))["code"] == "not_found"
    expanded = await expand(env, scoped_caller, space_id="alpha", hour=FROM, sources="0")
    assert expanded["status"] == "ok" and "Parser finished." in expanded["sources"][0]["text"]


# ── revocation, cache and lifecycle ──────────────────────────────────────


@pytest.mark.parametrize("surface", ["list", "sources"])
async def test_revocation_during_the_read_withholds_everything(surface):
    env = build(("alpha", "beta"))
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    token = viewer("alpha", "beta")
    ref = await ref_of(env)
    original = env.storage.list_objects

    async def revoking(prefix, max_keys=0):
        if prefix.startswith("alpha/live/"):
            token["allowed_resources"] = ["beta"]  # revoked while sources resolve
        return await original(prefix, max_keys)

    env.storage.list_objects = revoking
    if surface == "list":
        result = await listed(env, token)
    else:
        result = await expand(env, token, entry=ref)
    assert result == {"status": "unavailable", "reason": "scope_changed", "as_of": result["as_of"]}


@pytest.fixture
def token_store(monkeypatch):
    """Isolated v2 fresh-token store and invalidation tombstones."""

    from live_mem.auth import context

    monkeypatch.setattr(context, "_fresh_token_store", {})
    monkeypatch.setattr(context, "_invalidated_token_hashes", set())
    return context


@pytest.mark.parametrize("surface", ["list", "sources"])
@pytest.mark.parametrize("change", ["invalidated", "rescoped"])
async def test_r1_1_production_v2_invalidation_during_the_read_is_seen(token_store, surface, change):
    env = build(("alpha", "beta"))
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    token = {**viewer("alpha", "beta"), "token_hash": "h" * 64}
    token_store.update_fresh_token(dict(token))
    ref = await ref_of(env)
    original = env.storage.list_objects

    async def revoking(prefix, max_keys=0):
        if prefix.startswith("alpha/live/"):
            if change == "invalidated":
                token_store.invalidate_token_in_store(token["token_hash"])  # revoke/delete/update
            else:
                token_store.update_fresh_token({**token, "allowed_resources": ["beta"]})
        return await original(prefix, max_keys)

    env.storage.list_objects = revoking
    if surface == "list":
        result = await listed(env, token)  # the captured dict still names alpha
    else:
        result = await expand(env, token, entry=ref)
    assert result == {"status": "unavailable", "reason": "scope_changed", "as_of": result["as_of"]}
    env.storage.list_objects = original
    after = await listed(env, token)
    assert after["entries"] == []


async def test_r1_2_revocation_during_the_final_generation_read_is_seen(monkeypatch):
    from live_mem.auth import context
    from live_mem.core import auth_runtime

    rights = {"alpha": frozenset({"read"})}
    monkeypatch.setattr(auth_runtime, "_runtime", SimpleNamespace(
        managed_actions=lambda info, space, actions: rights.get(space, frozenset()) & set(actions),
        managed_spaces=lambda info: tuple(sorted(rights))))
    managed = {"type": context.MANAGED_TYPE, "mode": "managed", "permissions": [],
               "allowed_resources": [], "client_name": "managed-agent"}
    env = build()
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    ref = await ref_of(env)
    original, calls = env.reader.generation, []

    async def revoking(space_id):
        calls.append(space_id)
        value = await original(space_id)
        if len(calls) == 2:  # FEED's final generation read, after the text reads
            rights.clear()
        return value

    env.reader.generation = revoking
    result = await expand(env, managed, entry=ref)
    assert len(calls) == 2
    assert result == {"status": "unavailable", "reason": "scope_changed", "as_of": result["as_of"]}


async def test_r1_3_expansion_is_bound_to_the_listed_revision():
    env = build()
    later = note(env.storage, H + timedelta(minutes=20), body="Docs written.", suffix="00000020")
    await env.worker.cycle()
    [listed_entry] = (await listed(env))["entries"]
    old_ref = listed_entry["ref"]
    assert listed_entry["revision"] == 0
    earlier = note(env.storage, H + timedelta(minutes=5), body="Parser finished.", suffix="00000005")
    env.clock.now = H + timedelta(hours=7, minutes=1)  # first late checkpoint
    await env.worker.process("alpha", H)
    await env.worker.process("alpha", H)
    [current] = (await listed(env, days=2))["entries"]
    assert current["revision"] == 1 and current["ref"] != old_ref
    stale = await expand(env, entry=old_ref)
    assert stale == {"status": "unavailable", "reason": "entry_changed", "as_of": stale["as_of"]}
    fresh = await expand(env, entry=current["ref"], sources="0,1")
    assert fresh["revision"] == 1 and fresh["ref"] == current["ref"]
    assert [env.storage.objects[k] for k in (earlier, later)] == [r["text"] for r in fresh["sources"]]


async def test_r1_3_a_ref_from_another_incarnation_is_never_served():
    env = build()
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    old_ref = await ref_of(env)
    assert await env.registry.start_new("alpha", CREATED)  # restore: new incarnation
    note(env.storage, H + timedelta(minutes=5))
    await env.registry.for_write("alpha")
    await env.worker.cycle()
    result = await expand(env, entry=old_ref)
    assert result.get("code") == "not_found" or result.get("reason") == "entry_changed"
    assert "sources" not in result


async def test_nothing_is_cached_between_reads():
    env = build()
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    token = viewer("alpha")
    assert len((await listed(env, token))["entries"]) == 1
    token["allowed_resources"] = []
    assert (await listed(env, token))["entries"] == []
    assert (await expand(env, token, space_id="alpha", hour=FROM, sources="0"))["code"] == "not_found"
    token["allowed_resources"] = ["alpha"]
    assert len((await listed(env, token))["entries"]) == 1


@pytest.mark.parametrize("event", ["delete", "recreate", "restore"])
async def test_lifecycle_events_hide_summaries_and_sources(event):
    env = build()
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    assert (await listed(env))["entries"][0]["status"] == "ok"
    if event == "restore":
        assert await env.registry.start_new("alpha", CREATED)
    else:
        env.registry.close_in_memory("alpha")
        if event == "recreate":
            assert await env.registry.close("alpha")
            for key in [k for k in env.storage.objects if k.startswith("alpha/")]:
                env.storage.objects.pop(key)
            make_space(env.storage, "alpha", "2026-10-29T11:00:00+00:00")
            note(env.storage, H + timedelta(minutes=5))  # same key and bytes, new space
    result = await listed(env)
    assert result["entries"] == []
    assert (await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0"))["code"] == "not_found"


async def test_generation_change_after_source_reads_withholds_the_text():
    env = build()
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    ref = await ref_of(env)
    original, reads = env.storage.get, []

    async def deleting(key):
        value = await original(key)
        if key.startswith("alpha/live/"):
            reads.append(key)
            if len(reads) == 2:  # the reader's digest check, then FEED's text read
                env.registry.close_in_memory("alpha")
        return value

    env.storage.get = deleting
    result = await expand(env, ADMIN, entry=ref)
    assert len(reads) == 2
    assert result == {"status": "unavailable", "reason": "scope_changed", "as_of": result["as_of"]}


# ── source availability and text ─────────────────────────────────────────


async def test_source_text_follows_live_then_consolidated_then_expired():
    env = build()
    key = note(env.storage, H + timedelta(minutes=5), body="Parser finished on main.")
    raw = env.storage.objects[key]
    await env.worker.cycle()
    live = await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0")
    assert live["content"] == "untrusted_data" and live["summary_status"] == "ok"
    assert live["sources"] == [{"index": 0, "availability": "live", "at": "2026-10-29T09:05:00.000+00:00",
                                "agent": "alice", "category": "progress", "text": raw, "truncated": False}]
    consolidate(env.storage, key)
    kept = await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0")
    assert kept["sources"][0]["availability"] == "consolidated" and kept["sources"][0]["text"] == raw
    assert (await listed(env))["entries"][0]["status"] == "ok"
    env.feed._trash_days = env.reader._trash_days = lambda: 1
    env.clock.now = H + timedelta(days=1, hours=1)
    expired = await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0")
    assert expired["sources"] == [{"index": 0, "availability": "expired"}]
    [entry] = (await listed(env, days=3))["entries"]
    assert entry["status"] == "provenance_expired" and "title" not in entry and "contributors" not in entry
    assert entry["sources"] == [{"index": 0, "availability": "expired"}]


async def test_trash_policy_expiry_alone_withholds_consolidated_text():
    env = build()
    key = note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    consolidate(env.storage, key, trashed_at=H - timedelta(days=40))  # the trash's own clock
    result = await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0")
    assert result["sources"] == [{"index": 0, "availability": "expired"}]


@pytest.mark.parametrize("change", ["same_size_edit", "deleted"])
async def test_changed_or_deleted_live_sources_never_yield_text(change):
    env = build()
    key = note(env.storage, H + timedelta(minutes=5), body="Parser finished.")
    await env.worker.cycle()
    if change == "deleted":
        env.storage.objects.pop(key)
    else:
        env.storage.objects[key] = env.storage.objects[key].replace("Parser", "Lexers")
    [entry] = (await listed(env))["entries"]
    assert entry["status"] == "source_unavailable" and "title" not in entry
    assert entry["sources"] == [{"index": 0, "availability": "missing"}]
    result = await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0")
    assert result["sources"] == [{"index": 0, "availability": "missing"}]


async def test_a_source_changed_after_resolution_never_yields_text():
    env = build()
    key = note(env.storage, H + timedelta(minutes=5), body="Parser finished.")
    await env.worker.cycle()
    ref = await ref_of(env)
    original, reads = env.storage.get, []

    async def editing(name):
        value = await original(name)
        if name == key:
            reads.append(name)
            if len(reads) == 1:  # after the reader's digest check, before FEED's read
                env.storage.objects[key] = value.replace("Parser", "Lexers")
        return value

    env.storage.get = editing
    result = await expand(env, ADMIN, entry=ref)
    assert len(reads) == 2 and result["sources"] == [{"index": 0, "availability": "missing"}]


async def test_text_is_bounded_and_truncation_is_explicit(monkeypatch):
    env = build()
    note(env.storage, H + timedelta(minutes=5), body="x" * 200)
    await env.worker.cycle()
    monkeypatch.setattr(hf, "TEXT_CHARS", 64)
    [row] = (await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0"))["sources"]
    assert len(row["text"]) == 64 and row["truncated"] is True


# ── factual states and the unfinished hour ───────────────────────────────


async def test_the_hour_in_progress_is_never_returned():
    env = build()
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    env.clock.now = H + timedelta(minutes=30)  # the same hour, seen as in progress
    assert (await listed(env))["entries"] == []
    assert (await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0"))["code"] == "not_found"


async def test_pending_and_failed_entries_stay_factual_without_text():
    env = build(("alpha", "beta"), replies=(_error("content_rejected"),))
    note(env.storage, H + timedelta(minutes=5), space="alpha")
    await env.worker.cycle()  # terminal provider failure
    note(env.storage, H + timedelta(minutes=5), space="beta")
    fresh = HourlyWorker(env.storage, env.registry, Inventory(env.storage), retention_days=30,
                         trash_days=lambda: 30, clock=env.clock, provider=lambda: env.provider)
    await fresh.cycle()
    gen = await env.registry.for_write("beta")
    env.storage.objects.pop(rec.outcome_key("beta", gen, H, 0))  # accepted, not generated
    alpha, beta = (await listed(env))["entries"]
    assert alpha["status"] == "failed" and alpha["failure"] == "content_rejected" and "title" not in alpha
    assert beta["status"] == "pending" and "generated_at" not in beta and "title" not in beta
    assert (await expand(env, ADMIN, space_id="beta", hour=FROM, sources="0"))["summary_status"] == "pending"


async def test_empty_and_disabled_states_are_explicit():
    env = build()
    unestablished = await listed(env)  # no analytics generation yet: unknown, not empty
    assert unestablished["status"] == "partial" and unestablished["coverage"]["unverified"] == ["alpha"]
    await env.registry.for_write("alpha")
    empty = await listed(env)
    assert empty["status"] == "ok" and empty["entries"] == [] and empty["coverage"]["unverified"] == []
    disabled = HourlyFeed(None, Inventory(env.storage), env.storage, trash_days=lambda: 30, clock=env.clock)
    assert (await disabled.summaries(ADMIN))["status"] == "disabled"
    assert (await disabled.sources(ADMIN, space_id="alpha", hour=FROM, entry="0" * 32,
                                   sources="0"))["status"] == "disabled"


# ── bounds and errors ────────────────────────────────────────────────────


@pytest.mark.parametrize("kwargs", [
    {"limit": 0}, {"limit": 11}, {"limit": "10"}, {"days": 0}, {"days": 8},
    {"space_ids": ",".join(f"s{i}" for i in range(101))}, {"space_ids": "../x"},
])
async def test_list_arguments_are_bounded(kwargs):
    env = build()
    result = await listed(env, **kwargs)
    assert result["status"] == "error" and result["code"] == "invalid_argument"


@pytest.mark.parametrize("kwargs", [
    {"hour": "2026-10-29T09:30:00Z"}, {"hour": "yesterday"}, {"hour": "2026-10-29T09:00:00"},
    {"sources": ""}, {"sources": "0,1,2,3,4"}, {"sources": "-1"}, {"sources": "64"}, {"sources": "１"},
    {"space_id": "_system"}, {"sources": "1"}, {"entry": "abc"}, {"entry": "G" * 32},
])
async def test_source_arguments_are_bounded(kwargs):
    env = build()
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    args = {"space_id": "alpha", "hour": FROM, "sources": "0", **kwargs}
    result = await expand(env, ADMIN, **args)
    assert result["status"] == "error" and result["code"] == "invalid_argument"


async def test_callers_without_read_and_concurrency_beyond_the_bound_are_refused():
    env = build()
    for token in ({"permissions": [], "allowed_resources": ["alpha"]}, {"permissions": "read"}):
        assert (await listed(env, token))["code"] == "permission_denied"
        assert (await expand(env, token, space_id="alpha", hour=FROM, sources="0"))["code"] == "permission_denied"
    env.feed._active = hf.CONCURRENT_READS
    assert (await listed(env))["reason"] == "busy"
    assert (await expand(env, ADMIN, space_id="alpha", hour=FROM, sources="0"))["reason"] == "busy"


async def test_spaces_beyond_the_bound_are_counted_not_silently_dropped(monkeypatch):
    env = build(("alpha", "beta", "gamma"))
    for space in ("alpha", "beta", "gamma"):
        note(env.storage, H + timedelta(minutes=5), space=space)
    await env.worker.cycle()
    monkeypatch.setattr(hf, "MAX_SPACES", 2)
    result = await listed(env)
    assert result["status"] == "partial" and result["coverage"]["spaces_omitted"] == 1
    assert [e["space_id"] for e in result["entries"]] == ["alpha", "beta"]


async def test_every_read_path_makes_zero_inference_calls_and_writes(monkeypatch):
    env = build(("alpha", "beta"))
    key = note(env.storage, H + timedelta(minutes=5))
    note(env.storage, H + timedelta(minutes=5), space="beta")
    await env.worker.cycle()
    consolidate(env.storage, key)
    import live_mem.core.inference_runtime as runtime

    def forbidden():
        raise AssertionError("inference reached from a read path")

    monkeypatch.setattr(runtime, "get_inference_runtime", forbidden)
    calls = len(env.provider.requests)
    objects, creates, deletes = dict(env.storage.objects), list(env.storage.creates), list(env.storage.deletes)
    for token in (ADMIN, viewer("alpha"), viewer()):
        await listed(env, token)
        await listed(env, token, space_ids="alpha,beta,nope", limit=1, days=7)
        for sources in ("0", "0,1", "9"):
            await expand(env, token, space_id="alpha", hour=FROM, sources=sources)
        await expand(env, token, space_id="beta", hour="2026-10-29T08:00:00Z", sources="0")
    assert len(env.provider.requests) == calls
    assert env.storage.objects == objects
    assert env.storage.creates == creates and env.storage.deletes == deletes


# ── tool handlers ────────────────────────────────────────────────────────


async def test_tool_handlers_require_a_credential_and_a_started_feed(monkeypatch):
    import live_mem.core.hourly as hourly_module
    from live_mem.auth import context
    from live_mem.tools import space

    from mcp.server.mcpserver import MCPServer

    # A real server: register() also hardens the strict-argument tools on its tool manager (#2810).
    mcp = MCPServer("hourly-feed")
    space.register(mcp)
    tools = mcp._tool_manager._tools
    summaries, sources = tools["space_hourly_summaries"].fn, tools["space_hourly_sources"].fn
    monkeypatch.setattr(context, "_get_effective_token_info", lambda: None)
    assert (await summaries())["message"] == "Authentication required"
    assert (await sources(space_id="alpha", hour=FROM, entry="0" * 32, sources="0"))["message"] == \
        "Authentication required"
    monkeypatch.setattr(context, "_get_effective_token_info", lambda: ADMIN)
    monkeypatch.setattr(hourly_module, "_feed", None)
    assert await summaries() == {"status": "unavailable", "reason": "not_started"}
    env = build()
    note(env.storage, H + timedelta(minutes=5))
    await env.worker.cycle()
    monkeypatch.setattr(hourly_module, "_feed", env.feed)
    assert (await summaries(limit=1))["entries"][0]["space_id"] == "alpha"
    ref = (await summaries(limit=1))["entries"][0]["ref"]
    assert (await sources(space_id="alpha", hour=FROM, entry=ref, sources="0"))["sources"][0]["availability"] == "live"
