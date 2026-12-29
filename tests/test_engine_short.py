# -*- coding: utf-8 -*-
"""
Tests for P3-6 (issue #55) — ShortEngine adapter over LiveService.

Deterministic and offline: backed by an in-memory FakeStorage (the WriteSink
fake idiom, extended with ``list_and_get`` for read/search) and a real
``LiveService``. No real S3 / network / LLM.

What is verified (Wave-2 WRAP-DON'T-REWRITE contract):
- write_note via ShortEngine is BYTE-IDENTICAL to write_note via the legacy
  LiveService (datetime + uuid + agent frozen so the filename / front-matter are
  deterministic).
- The default ``write_sink`` is a ``DirectLocalWriteSink``; injected sink / live
  are held verbatim (identity).
- read_notes / search_notes delegate and are read-only (never touch the sink).
- write_note signature (keyword defaults) matches LiveService.

The injected WriteSink is HELD but NOT consumed in Wave-2: write_note still
flows through LiveService's own storage.put (live.py). These tests assert that
behavior is unchanged; routing the PUT through the sink is #8/#9, the flip is
P3-7.
"""

from __future__ import annotations

import inspect
from datetime import datetime, timezone
from unittest.mock import patch

import pytest

from live_mem.auth.context import current_token_info
from live_mem.core.engines.short import (
    WRITE_SINK_MUTATION_CALL_SITES,
    ShortEngine,
)
from live_mem.core.live import LiveService
from live_mem.core.write_sink import DirectLocalWriteSink, WriteSink
from tests.test_write_sink import WriteSinkFakeStorage


# =============================================================================
# Local fake — FakeStorage + delete_many (via WriteSinkFakeStorage) + the reads
# LiveService.read_notes / search_notes need (list_and_get).
# =============================================================================


class LiveFakeStorage(WriteSinkFakeStorage):
    """``WriteSinkFakeStorage`` + ``list_and_get`` (used by read/search).

    Mirrors ``StorageService.list_and_get``: returns ``[{"key", "content"}]`` for
    every object under ``prefix``. The shared FakeStorage stores plain strings in
    ``self.objects`` keyed by full key, so this is a thin filtered view.
    """

    async def list_and_get(self, prefix: str) -> list[dict]:
        out = []
        for key in sorted(self.objects):
            if key.startswith(prefix):
                out.append({"key": key, "content": self.objects[key]})
        return out


@pytest.fixture(autouse=True)
def _no_real_s3_for_default_sink():
    """Guarantee the default ``DirectLocalWriteSink()`` (constructed whenever an
    engine is built without an explicit sink) never builds a real boto3 client.

    ``DirectLocalWriteSink.__init__`` resolves ``get_storage()`` (the storage
    singleton) when no storage is injected; in an offline test env that
    constructs a real ``StorageService`` and raises on the empty S3 endpoint.
    Patching the write_sink namespace's ``get_storage`` keeps the default-sink
    path deterministic and offline. (Tests that assert byte-output still patch
    ``live_mem.core.live.get_storage`` separately for the LiveService path.)
    """
    with patch(
        "live_mem.core.write_sink.get_storage", return_value=LiveFakeStorage()
    ):
        yield


def _set_token(name: str = "cline") -> None:
    current_token_info.set(
        {
            "client_name": name,
            "permissions": ["read", "write"],
            "allowed_resources": [],
        }
    )


class _FrozenDatetime:
    """datetime stand-in whose now() is fixed (filename/front-matter determinism)."""

    _FIXED = datetime(2026, 6, 18, 12, 0, 0, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):  # noqa: D401 - mirrors datetime.now signature
        return cls._FIXED


class _FrozenUUID:
    """uuid stand-in returning a fixed uuid4().hex (note filename determinism)."""

    class _U:
        hex = "deadbeefcafef00d"

    @staticmethod
    def uuid4():
        return _FrozenUUID._U()


# =============================================================================
# write_note — byte-identical golden pass-through (engine vs legacy)
# =============================================================================


@pytest.mark.asyncio
async def test_short_engine_write_note_byte_identical_to_legacy() -> None:
    """A note written via ShortEngine produces byte-for-byte identical stored
    content + identical return dict to one written via the legacy LiveService,
    once datetime / uuid / agent are frozen."""
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token("cline")

    with patch("live_mem.core.live.get_storage", return_value=storage), patch(
        "live_mem.core.live.datetime", _FrozenDatetime
    ), patch("live_mem.core.live.uuid", _FrozenUUID):
        # Legacy path.
        legacy = LiveService()
        legacy_result = await legacy.write_note(
            "space-a", "observation", "hello world", tags="a,b"
        )
        legacy_key = f"space-a/live/{legacy_result['filename']}"
        legacy_bytes = storage.objects[legacy_key]

        # Reset stored objects (keep _meta) so the engine path writes the same key.
        storage.objects = {"space-a/_meta.json": "{}"}

        # Engine path — default sink, real LiveService.
        engine = ShortEngine(live=LiveService())
        engine_result = await engine.write_note(
            "space-a", "observation", "hello world", tags="a,b"
        )
        engine_key = f"space-a/live/{engine_result['filename']}"
        engine_bytes = storage.objects[engine_key]

    # Same filename (frozen ts + uuid + agent), same stored bytes, same dict.
    assert engine_result["filename"] == legacy_result["filename"]
    assert engine_key == legacy_key
    assert engine_bytes == legacy_bytes
    assert engine_result == legacy_result
    # Sanity: the stored content really is the front-matter + body.
    assert engine_bytes.endswith("hello world")
    assert engine_bytes.startswith("---\n")


@pytest.mark.asyncio
async def test_live_note_round_trips_exact_non_filename_safe_agent_identity() -> None:
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    agent = 'a---."b\nc'
    _set_token(agent)

    with patch("live_mem.core.live.get_storage", return_value=storage), patch(
        "live_mem.core.live.datetime", _FrozenDatetime
    ), patch("live_mem.core.live.uuid", _FrozenUUID):
        created = await LiveService().write_note(
            "space-a", "observation", "identity-safe"
        )
        read_back = await LiveService().read_notes("space-a", agent=agent)

    assert created["status"] == "created"
    assert created["agent"] == agent
    assert created["filename"] == (
        "20260618T120000_a---bc_observation_deadbeef.md"
    )
    assert f'agent: "a---.\\"b\\nc"' in next(
        value for key, value in storage.objects.items() if "/live/" in key
    )
    assert read_back["total"] == 1
    assert read_back["notes"][0]["agent"] == agent


@pytest.mark.asyncio
async def test_live_note_rejects_empty_agent_identity_without_write() -> None:
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token("")

    with patch("live_mem.core.live.get_storage", return_value=storage):
        result = await LiveService().write_note(
            "space-a", "observation", "must-not-write"
        )

    assert result["status"] == "error"
    assert "client_name" in result["message"]
    assert not any("/live/" in key for key in storage.objects)


@pytest.mark.asyncio
@pytest.mark.parametrize("tags", [",".join(["ok"] * 65), "é" * 257], ids=["count", "length"])
async def test_short_engine_rejects_out_of_bounds_tags_before_write(tags, monkeypatch):
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token()
    monkeypatch.setattr("live_mem.core.live.get_storage", lambda: storage)

    result = await ShortEngine(live=LiveService()).write_note(
        "space-a", "observation", "normal note", tags=tags
    )

    assert result["status"] == "error"
    assert storage.objects == {"space-a/_meta.json": "{}"}


@pytest.mark.asyncio
async def test_short_engine_caps_utf8_size_of_the_full_note(monkeypatch):
    from live_mem.core import live

    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token()
    monkeypatch.setattr(live, "get_storage", lambda: storage)
    monkeypatch.setattr(live, "datetime", _FrozenDatetime)
    engine = ShortEngine(live=LiveService())

    created = await engine.write_note("space-a", "observation", "été", tags="café")
    raw = storage.objects.pop(f"space-a/live/{created['filename']}")
    encoded_size = len(raw.encode("utf-8"))
    assert len(raw) < encoded_size

    monkeypatch.setattr(live, "MAX_NOTE_BYTES", encoded_size - 1, raising=False)
    refused = await engine.write_note("space-a", "observation", "été", tags="café")
    assert refused["status"] == "error"
    assert storage.objects == {"space-a/_meta.json": "{}"}

    monkeypatch.setattr(live, "MAX_NOTE_BYTES", encoded_size)
    boundary = await engine.write_note("space-a", "observation", "été", tags="café")
    assert boundary["status"] == "created"
    assert boundary["size"] == encoded_size


@pytest.mark.asyncio
async def test_short_engine_accepts_tag_boundaries_and_preserves_tag_order(monkeypatch):
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token()
    monkeypatch.setattr("live_mem.core.live.get_storage", lambda: storage)
    tags = ["é" * 256, "first", "first"] + ["ok"] * 61
    engine = ShortEngine(live=LiveService())

    result = await engine.write_note(
        "space-a", "observation", "normal note", tags=" , " + ", ".join(tags) + ","
    )

    assert result["status"] == "created"
    assert (await engine.read_notes("space-a"))["notes"][0]["tags"] == tags


@pytest.mark.asyncio
async def test_short_engine_write_note_omits_explicit_content_type() -> None:
    """The durable PUT behind write_note (live.py) is a single
    ``{space_id}/live/{filename}.md`` write with NO explicit content_type — so
    StorageService's own default ('text/plain; charset=utf-8') applies. We assert
    via a recording fake that exactly one PUT happens and that the call site does
    NOT override the content_type (the recorded value is the FAKE's default, which
    proves no explicit arg was forwarded). The enumerated call site documents the
    real StorageService default the eventual WriteSink will carry."""
    captured: list[dict] = []

    class CapturingLiveStorage(LiveFakeStorage):
        async def put(self, key, content, content_type="text/plain") -> None:
            # Capture how MANY positional args live.py actually passed by
            # recording the default the fake itself supplied (live.py omits it).
            captured.append({"key": key, "content_type": content_type})
            await super().put(key, content, content_type)

    storage = CapturingLiveStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token("cline")

    with patch("live_mem.core.live.get_storage", return_value=storage):
        engine = ShortEngine(live=LiveService())
        await engine.write_note("space-a", "observation", "x")

    assert len(captured) == 1, "expected exactly one durable PUT"
    assert captured[0]["key"].startswith("space-a/live/")
    # live.py omits content_type -> the fake's own default is recorded, proving
    # the call site does not override it; StorageService would apply
    # 'text/plain; charset=utf-8'. The enumerated site records that real default.
    assert captured[0]["content_type"] == "text/plain"
    assert WRITE_SINK_MUTATION_CALL_SITES[0]["content_type"] == (
        "text/plain; charset=utf-8"
    )


# =============================================================================
# Constructor DI — default sink + injected sink/live held verbatim
# =============================================================================


def test_short_engine_default_write_sink_is_direct_local() -> None:
    """ShortEngine() with no sink defaults to a DirectLocalWriteSink (lazy:
    constructing the engine must not need a real S3 client)."""
    # DirectLocalWriteSink() resolves get_storage() lazily; patch it so no boto3.
    storage = LiveFakeStorage()
    with patch("live_mem.core.write_sink.get_storage", return_value=storage):
        engine = ShortEngine(live=LiveService())
    assert isinstance(engine.write_sink, DirectLocalWriteSink)
    assert isinstance(engine.write_sink, WriteSink)


def test_short_engine_accepts_injected_write_sink_and_live() -> None:
    """Injected WriteSink + injected LiveService are held verbatim (identity)."""
    storage = LiveFakeStorage()
    injected_sink = DirectLocalWriteSink(storage=storage)
    injected_live = LiveService()

    engine = ShortEngine(live=injected_live, write_sink=injected_sink)

    assert engine.write_sink is injected_sink
    assert engine._live is injected_live


# =============================================================================
# read_notes / search_notes — delegate, read-only, sink untouched
# =============================================================================


@pytest.mark.asyncio
async def test_short_engine_read_notes_passthrough() -> None:
    """read_notes delegates to LiveService and returns the same dict; the sink is
    never touched (no put/delete calls)."""
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token("cline")

    with patch("live_mem.core.live.get_storage", return_value=storage):
        legacy = LiveService()
        # Seed one note via legacy so there is something to read.
        await legacy.write_note("space-a", "observation", "note-1")

        injected_sink = DirectLocalWriteSink(storage=storage)
        before_puts, before_deletes = storage.put_calls, storage.delete_calls

        engine = ShortEngine(live=LiveService(), write_sink=injected_sink)
        engine_out = await engine.read_notes("space-a", limit=10, category="observation")
        legacy_out = await LiveService().read_notes(
            "space-a", limit=10, category="observation"
        )

    assert engine_out == legacy_out
    assert engine_out["status"] == "ok"
    # read is NOT a durable mutation: no extra put/delete beyond the seeding write.
    assert storage.put_calls == before_puts
    assert storage.delete_calls == before_deletes


@pytest.mark.asyncio
async def test_short_engine_search_notes_passthrough() -> None:
    """search_notes delegates, is read-only, and leaves the sink untouched."""
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token("cline")

    with patch("live_mem.core.live.get_storage", return_value=storage):
        await LiveService().write_note("space-a", "observation", "find-me please")

        before_puts, before_deletes = storage.put_calls, storage.delete_calls
        engine = ShortEngine(live=LiveService())
        engine_out = await engine.search_notes("space-a", "find-me", limit=5)
        legacy_out = await LiveService().search_notes("space-a", "find-me", limit=5)

    assert engine_out == legacy_out
    assert engine_out["status"] == "ok"
    assert engine_out["total"] >= 1
    assert storage.put_calls == before_puts
    assert storage.delete_calls == before_deletes


# =============================================================================
# Signature parity + call-site enumeration deliverable
# =============================================================================


def test_short_engine_write_note_signature_matches_liveservice() -> None:
    """ShortEngine.write_note's params + defaults match LiveService.write_note."""
    engine_sig = inspect.signature(ShortEngine.write_note)
    legacy_sig = inspect.signature(LiveService.write_note)
    # Same parameter names + same defaults (ignoring 'self' on both).
    assert list(engine_sig.parameters) == list(legacy_sig.parameters)
    assert engine_sig.parameters["tags"].default == ""
    assert legacy_sig.parameters["tags"].default == ""


def test_short_engine_read_search_signatures_match_liveservice() -> None:
    for name in ("read_notes", "search_notes"):
        eng = inspect.signature(getattr(ShortEngine, name))
        leg = inspect.signature(getattr(LiveService, name))
        assert list(eng.parameters) == list(leg.parameters), name
    # spot-check defaults
    rn = inspect.signature(ShortEngine.read_notes).parameters
    assert rn["limit"].default == 50
    assert rn["category"].default == ""
    assert rn["agent"].default == ""
    assert rn["since"].default == ""
    sn = inspect.signature(ShortEngine.search_notes).parameters
    assert sn["limit"].default == 20


def test_short_engine_methods_are_async() -> None:
    for name in ("write_note", "read_notes", "search_notes"):
        assert inspect.iscoroutinefunction(getattr(ShortEngine, name)), name


def test_short_engine_enumerates_single_writesink_call_site() -> None:
    """The #8/#9 deliverable: ShortEngine documents exactly ONE eventual durable
    WriteSink mutation — the single live/{filename}.md PUT in
    LiveService.write_note — anchored semantically (line number is a hint only)."""
    sites = WRITE_SINK_MUTATION_CALL_SITES
    assert len(sites) == 1
    site = sites[0]
    assert site["engine"] == "ShortEngine"
    assert site["op"] == "put"
    assert site["module"] == "live_mem.core.live"
    assert site["method"] == "LiveService.write_note"
    assert "{space_id}/live/" in site["key_pattern"]
    assert site["content_type"] == "text/plain; charset=utf-8"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["read_notes", "search_notes"])
async def test_short_reads_bound_the_limit_from_both_sides(method, monkeypatch) -> None:
    """#2476 (AUDIT-07-F3): a negative limit no longer slices to all notes but
    the last, and search answers at most the read cap like read."""
    import live_mem.core.live as live

    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    _set_token("cline")
    monkeypatch.setattr(live, "MAX_LIVE_READ_LIMIT", 2)

    async def call(limit):
        if method == "read_notes":
            return await LiveService().read_notes("space-a", limit=limit)
        return await LiveService().search_notes("space-a", "find-me", limit=limit)

    with patch("live_mem.core.live.get_storage", return_value=storage):
        for index in range(4):
            await LiveService().write_note("space-a", "observation", f"find-me {index}")
        negative = await call(-1)
        over = await call(10)

    assert negative["status"] == "ok" and negative["notes"] == []
    assert len(over["notes"]) == 2 and over["has_more"] is True


# =============================================================================
# #3749 — every note is reachable page by page; a page reads only its notes
# =============================================================================


def _paged_space(count, *, categories=("observation",)):
    """``count`` notes, oldest first, named like the product names them."""
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    for index in range(count):
        category = categories[index % len(categories)]
        stamp = f"20260101T{index // 3600:02}{index // 60 % 60:02}{index % 60:02}"
        storage.objects[f"space-a/live/{stamp}_cline_{category}_{index:08x}.md"] = (
            f'---\ntimestamp: "2026-01-01T{index // 3600:02}:{index // 60 % 60:02}:{index % 60:02}+00:00"\n'
            f'agent: "cline"\ncategory: "{category}"\ntags: []\n---\n\nnote {index} find-me\n'
        )
    return storage


class _CountingReads:
    def __init__(self, storage):
        self.storage, self.gets = storage, []
        original = storage.get

        async def get(key):
            self.gets.append(key)
            return await original(key)
        storage.get = get
        whole = storage.list_and_get

        async def list_and_get(prefix, *args, **kwargs):
            rows = await whole(prefix, *args, **kwargs)
            self.gets.extend(row["key"] for row in rows)  # every body returned counts as read
            return rows
        storage.list_and_get = list_and_get


async def _pages(call, **kwargs):
    pages, cursor = [], ""
    while True:
        page = await call(cursor=cursor, **kwargs)
        pages.append(page)
        if not page["has_more"]:
            return pages
        assert page["next_cursor"] and page["notes"]
        cursor = page["next_cursor"]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["read_notes", "search_notes"])
async def test_every_note_is_reached_page_by_page_without_duplicate_or_gap(method) -> None:
    storage = _paged_space(230)
    _set_token("cline")
    service = LiveService()

    async def call(**kwargs):
        if method == "read_notes":
            return await service.read_notes("space-a", limit=50, **kwargs)
        return await service.search_notes("space-a", "find-me", limit=50, **kwargs)

    with patch("live_mem.core.live.get_storage", return_value=storage):
        pages = await _pages(call)
        first = await call()
    names = [note["filename"] for page in pages for note in page["notes"]]
    assert [len(page["notes"]) for page in pages] == [50, 50, 50, 50, 30]
    assert len(names) == len(set(names)) == 230 and set(names) == {k.rsplit("/", 1)[1] for k in storage.objects if "/live/" in k}
    assert names == sorted(names, reverse=True)
    assert pages[-1]["next_cursor"] == "" and pages[-1]["has_more"] is False
    # Without a cursor: today's first page and today's fields (plus next_cursor).
    assert first == pages[0] and {"status", "space_id", "notes", "total", "has_more", "next_cursor"} <= set(first)
    assert first["total"] == 50 and first["has_more"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["read_notes", "search_notes"])
@pytest.mark.parametrize("tail", ["é" * 40 + "日本", "x" * 400 + "_" + "y" * 19, "é" * 300])
async def test_a_unicode_or_long_stored_key_at_a_page_boundary_is_still_paged_through(method, tail) -> None:
    """#3885: every page ends on such a key (limit 1), so every cursor must roundtrip."""
    storage = _paged_space(0)
    for index in range(5):
        storage.objects[f"space-a/live/20260101T0000{index:02}_cline_observation_{tail}{index}.md"] = (
            f'---\ntimestamp: "2026-01-01T00:00:0{index}+00:00"\nagent: "cline"\ncategory: "observation"\n'
            f'tags: []\n---\n\nnote {index} find-me\n')
    _set_token("cline")
    service = LiveService()

    async def call(**kwargs):
        if method == "read_notes":
            return await service.read_notes("space-a", limit=1, **kwargs)
        return await service.search_notes("space-a", "find-me", limit=1, **kwargs)

    with patch("live_mem.core.live.get_storage", return_value=storage):
        pages = await _pages(call)
    names = [note["filename"] for page in pages for note in page["notes"]]
    assert len(names) == len(set(names)) == 5 and names == sorted(names, reverse=True)
    assert pages[-1]["next_cursor"] == ""


def _token(**fields):
    import base64
    import json
    raw = json.dumps({"v": 1, "after": "a/b", "ts": "", **fields}, separators=(",", ":"), ensure_ascii=False)
    return base64.urlsafe_b64encode(raw.encode()).decode().rstrip("=")


def test_a_legacy_ascii_escaped_token_still_decodes_and_the_key_ceiling_holds() -> None:
    import base64
    import json
    from live_mem.core.live import LiveCursorError, decode_cursor, encode_cursor
    legacy = base64.urlsafe_b64encode(json.dumps(  # what the first release issued: ASCII-escaped
        {"v": 1, "after": "20260101T000000_é.md", "ts": "2026-01-01"}, separators=(",", ":")).encode()).decode().rstrip("=")
    assert decode_cursor(legacy) == ("20260101T000000_é.md", "2026-01-01")
    key = "é" * 512  # exactly the 1024-byte ceiling
    assert decode_cursor(encode_cursor(key, "2026-01-01T00:00:00+00:00")) == (key, "2026-01-01T00:00:00+00:00")
    quotes, stamp = '"' * 1024, "2026-01-01T00:00:00.000000+00:00"  # worst case: each quote escapes to two bytes
    assert decode_cursor(encode_cursor(quotes, stamp)) == (quotes, stamp)
    for refused in (_token(after="é" * 513), _token(after="a\nb"), _token(after="a\\b"), _token(after="a/../b"),
                    _token(after="a//b"), _token(after="")):
        with pytest.raises(LiveCursorError):
            decode_cursor(refused)


@pytest.mark.asyncio
async def test_a_page_reads_only_its_own_notes() -> None:
    storage = _paged_space(2000)
    counter = _CountingReads(storage)
    _set_token("cline")
    with patch("live_mem.core.live.get_storage", return_value=storage):
        page = await LiveService().read_notes("space-a", limit=20)
    assert len(page["notes"]) == 20 and page["has_more"] is True
    notes_read = [key for key in counter.gets if '/live/' in key]
    assert len(notes_read) <= 50 < 2000  # one read batch, never the whole live/ prefix


@pytest.mark.asyncio
async def test_paging_is_stable_under_concurrent_writes() -> None:
    storage = _paged_space(60)
    _set_token("cline")
    service = LiveService()
    with patch("live_mem.core.live.get_storage", return_value=storage):
        first = await service.read_notes("space-a", limit=20)
        for index in range(100, 105):  # newer notes arrive between two pages
            storage.objects[f"space-a/live/20260102T0000{index - 100:02}_cline_observation_{index:08x}.md"] = (
                '---\ntimestamp: "2026-01-02T00:00:00+00:00"\nagent: "cline"\ncategory: "observation"\ntags: []\n---\n\nnew\n')
        second = await service.read_notes("space-a", limit=20, cursor=first["next_cursor"])
        third = await service.read_notes("space-a", limit=20, cursor=second["next_cursor"])
    seen = [n["filename"] for page in (first, second, third) for n in page["notes"]]
    assert len(seen) == len(set(seen)) == 60 and third["has_more"] is False  # none skipped, none repeated


@pytest.mark.asyncio
async def test_filtered_pages_stop_exactly_when_nothing_matches_any_more() -> None:
    storage = _paged_space(30, categories=("observation", "decision"))
    _set_token("cline")
    service = LiveService()
    with patch("live_mem.core.live.get_storage", return_value=storage):
        pages = await _pages(lambda **k: service.read_notes("space-a", limit=10, category="observation", **k))
    assert [len(p["notes"]) for p in pages] == [10, 5] and pages[-1]["has_more"] is False
    assert all(n["category"] == "observation" for p in pages for n in p["notes"])


@pytest.mark.asyncio
@pytest.mark.parametrize("cursor", ["!!", "e30", "x" * 700, "eyJ2IjoxLCJhZnRlciI6Ii4uLy4uL3gifQ"])
async def test_a_cursor_this_server_did_not_issue_is_refused(cursor) -> None:
    from live_mem.core.live import LiveCursorError
    storage = _paged_space(3)
    _set_token("cline")
    with patch("live_mem.core.live.get_storage", return_value=storage):
        for call in (LiveService().read_notes("space-a", cursor=cursor),
                     LiveService().search_notes("space-a", "find-me", cursor=cursor)):
            with pytest.raises(LiveCursorError):
                await call


@pytest.mark.asyncio
async def test_a_listing_that_ignores_start_after_is_refused_not_looped() -> None:
    from live_mem.core.live import list_keys

    class Stuck:
        async def list_objects(self, prefix, max_keys=0, start_after=""):
            return [{"Key": f"{prefix}{index:04}"} for index in range(max_keys)]  # always the same page

    with pytest.raises(ValueError, match="did not advance"):
        await list_keys(Stuck(), "space-a/live/", page=5)


def _same_second_space():
    """Notes sharing creation seconds, whose microsecond timestamps run against their key order,
    plus a second holding 51 notes with one equal timestamp (the legacy stable-sort tie)."""
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"

    def put(second, micro, name, category="observation"):
        storage.objects[f"space-a/live/2026010{second // 100}T0000{second % 100:02}_cline_{category}_{name}.md"] = (
            f'---\ntimestamp: "2026-01-0{second // 100}T00:00:{second % 100:02}.{micro:06}+00:00"\n'
            f'agent: "cline"\ncategory: "{category}"\ntags: []\n---\n\nbody {name} find-me\n')
    for second in (1, 2, 3):
        for rank, micro in enumerate((900000, 100000, 500000, 300000)):
            put(second, micro, f"{second:02}{rank:02}{'abcd'[rank]}")  # key order: 900000 first, 100000 second ...
    for index in range(51):
        put(7, 250000, f"07{index:02}x")
    return storage


def _legacy_order(storage):
    from live_mem.core.live import _parse_note
    notes = [_parse_note(key, value) for key, value in sorted(storage.objects.items()) if "/live/" in key]
    notes.sort(key=lambda n: n["timestamp"], reverse=True)  # the stable sort of the whole-prefix read
    return [n["filename"] for n in notes]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["read_notes", "search_notes"])
@pytest.mark.parametrize("limit", [1, 2, 5, 7, 50])
async def test_pages_follow_the_order_of_a_whole_prefix_read_across_same_second_boundaries(method, limit) -> None:
    storage = _same_second_space()
    _set_token("cline")
    service = LiveService()

    async def call(**kwargs):
        if method == "read_notes":
            return await service.read_notes("space-a", limit=limit, **kwargs)
        return await service.search_notes("space-a", "find-me", limit=limit, **kwargs)

    with patch("live_mem.core.live.get_storage", return_value=storage):
        pages = await _pages(call)
        first = await call()
    expected = _legacy_order(storage)
    assert [n["filename"] for p in pages for n in p["notes"]] == expected
    assert [n["filename"] for n in first["notes"]] == expected[:limit]  # today's first page, ties included


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["read_notes", "search_notes"])
@pytest.mark.parametrize("limit", [1, 2, 3])
async def test_a_note_whose_filename_and_timestamp_seconds_differ_is_never_skipped(method, limit) -> None:
    """Round 2 finding: filename seconds 03/02/01 with timestamp seconds 03/01/02 lost a note."""
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    for name_second, stamp_second in ((3, 3), (2, 1), (1, 2)):
        storage.objects[f"space-a/live/20260101T0000{name_second:02}_cline_observation_{name_second:08x}.md"] = (
            f'---\ntimestamp: "2026-01-01T00:00:{stamp_second:02}+00:00"\nagent: "cline"\n'
            f'category: "observation"\ntags: []\n---\n\nbody find-me\n')
    _set_token("cline")
    service = LiveService()

    async def call(**kwargs):
        if method == "read_notes":
            return await service.read_notes("space-a", limit=limit, **kwargs)
        return await service.search_notes("space-a", "find-me", limit=limit, **kwargs)

    with patch("live_mem.core.live.get_storage", return_value=storage):
        pages = await _pages(call)
    names = [n["filename"] for p in pages for n in p["notes"]]
    assert sorted(names) == sorted(k.rsplit("/", 1)[1] for k in storage.objects if "/live/" in k)  # none skipped, none repeated
    assert names == sorted(names, reverse=True)  # the creation second leads


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["read_notes", "search_notes"])
async def test_nested_legacy_notes_are_paged_with_flat_ones_without_omission(method) -> None:
    """Round 3 finding: live/_origin/ legacy notes at seconds 03 and 02 and a flat note at 04 lost the flat one."""
    storage = LiveFakeStorage()
    storage.objects["space-a/_meta.json"] = "{}"
    for subdir, second in (("_origin/", 3), ("_origin/", 2), ("", 4), ("", 1)):
        storage.objects[f"space-a/live/{subdir}20260101T0000{second:02}_cline_observation_{second:08x}.md"] = (
            f'---\ntimestamp: "2026-01-01T00:00:{second:02}+00:00"\nagent: "cline"\n'
            f'category: "observation"\ntags: []\n---\n\nbody find-me\n')
    _set_token("cline")
    service = LiveService()

    async def call(**kwargs):
        if method == "read_notes":
            return await service.read_notes("space-a", limit=1, **kwargs)
        return await service.search_notes("space-a", "find-me", limit=1, **kwargs)

    with patch("live_mem.core.live.get_storage", return_value=storage):
        pages = await _pages(call)
    assert [n["filename"][13:15] for p in pages for n in p["notes"]] == ["04", "03", "02", "01"]
