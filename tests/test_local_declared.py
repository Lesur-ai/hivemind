# -*- coding: utf-8 -*-
"""LOCAL-2 (#756): declared caller, profile L and the durable auth mode record.

Contract: DESIGN/hivemind/AUTH_LOCAL_NONE_V170.md §§4-7; PLAN:
DESIGN/hivemind/plans/PLAN-local-declared-access.md. The ingress refusals of
§3 stay in ``tests/test_local_ingress.py``.
"""

from __future__ import annotations

import asyncio
from hashlib import sha256
import json
import re

import pytest

from hivemind_identity import local_mode_values as values
from live_mem.core import local_mode
from live_mem.core.local_mode import LocalModeError, LocalModeStartupError
from live_mem.core.storage import ExactListedObject, ExactObjectObservation, ExactStorageIOError, StorageService
from tests.test_local_ingress import _configure, _off_container_app

PORT = 8080
HOST = f"localhost:{PORT}"


# ─── Exact-I/O in-memory storage ─────────────────────────────────────────────


class _Handle:
    def __init__(self, coro):
        self._task = asyncio.ensure_future(coro)

    async def wait_local(self):
        await asyncio.shield(self._task)


class ExactMemoryStorage(StorageService):
    """Faithful enough for the record discipline: ETags change on every write,
    ``IfMatch``/``IfNoneMatch`` are evaluated atomically, and failures can be
    injected per key. Plain StorageService methods share the same objects.
    """

    def __init__(self, objects=None):
        self.objects: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}
        self._revision = 0
        self.writes: list[str] = []
        self.reads: list[str] = []
        self.fail_put: dict[str, Exception] = {}
        self.apply_then_fail: set[str] = set()
        self.after_put: dict = {}
        for key, value in (objects or {}).items():
            self._store(key, value.encode() if isinstance(value, str) else value)

    def _store(self, key, data):
        self._revision += 1
        self.objects[key] = bytes(data)
        self.etags[key] = f'"rev-{self._revision}"'

    # Exact I/O ---------------------------------------------------------------
    def begin_conditional_put(self, key, content, *, max_bytes, content_type,
                              if_match=None, if_none_match=None):
        assert (if_match is None) != (if_none_match is None)
        assert type(content) is bytes and len(content) <= max_bytes

        async def put():
            self.writes.append(key)
            if key in self.fail_put:
                raise self.fail_put[key]
            if if_none_match == "*" and key in self.objects:
                raise ExactStorageIOError("exact_io_condition_failed")
            if if_match is not None and self.etags.get(key) != if_match:
                raise ExactStorageIOError("exact_io_condition_failed")
            self._store(key, content)
            if key in self.after_put:
                self.after_put.pop(key)(self)
            if key in self.apply_then_fail:
                raise TimeoutError("applied, response lost")

        return _Handle(put())

    async def read_exact_observation(self, key, *, max_bytes):
        self.reads.append(key)
        if key not in self.objects:
            return None
        return ExactObjectObservation(self.objects[key], self.etags[key])

    async def read_exact_bytes(self, key, *, max_bytes):
        self.reads.append(key)
        return self.objects.get(key)

    async def list_exact_objects(self, prefix, *, max_objects):
        return [ExactListedObject(k, len(v)) for k, v in sorted(self.objects.items())
                if k.startswith(prefix)]

    async def list_exact_page(self, prefix, *, start_after, max_keys):
        from types import SimpleNamespace
        keys = [key for key in sorted(self.objects) if key.startswith(prefix) and key > start_after]
        return [SimpleNamespace(key=key, size=len(self.objects[key]), etag=self.etags[key], modified=None)
                for key in keys[:max_keys]], len(keys) > max_keys

    async def put_create_once(self, key, content):
        if key in self.objects:
            return self.objects[key] == content.encode()
        self._store(key, content.encode())
        return True

    # Plain StorageService surface ----------------------------------------------
    async def put(self, key, content, content_type="text/plain"):
        self.writes.append(key)
        self._store(key, content.encode() if isinstance(content, str) else content)

    async def put_json(self, key, data):
        await self.put(key, json.dumps(data, indent=2, ensure_ascii=False))

    async def get(self, key):
        self.reads.append(key)
        raw = self.objects.get(key)
        return None if raw is None else raw.decode()

    async def get_json(self, key):
        raw = await self.get(key)
        return None if raw is None else json.loads(raw)

    async def exists(self, key):
        return key in self.objects

    async def list_objects(self, prefix, max_keys=0):
        keys = sorted(k for k in self.objects if k.startswith(prefix))
        return [{"Key": k, "Size": len(self.objects[k])} for k in keys[:max_keys or None]]

    async def list_prefixes(self, prefix, delimiter="/", max_prefixes=0):
        found = []
        for key in sorted(self.objects):
            if key.startswith(prefix) and delimiter in key[len(prefix):]:
                head = prefix + key[len(prefix):].split(delimiter, 1)[0] + delimiter
                if head not in found:
                    found.append(head)
        return found

    async def list_and_get(self, prefix, exclude_keep=True, *, nested=None):
        rows = [o for o in await self.list_objects(prefix)
                if not exclude_keep or not o["Key"].endswith(".keep")]
        if nested is not None:
            nested.extend(o["Key"] for o in rows if "/" in o["Key"][len(prefix):])
            rows = [o for o in rows if "/" not in o["Key"][len(prefix):]]
        return [{"key": o["Key"], "size": o["Size"], "content": await self.get(o["Key"])}
                for o in rows]

    async def delete(self, key):
        self.writes.append(key)
        self.objects.pop(key, None)
        self.etags.pop(key, None)

    async def delete_many(self, keys):
        for key in keys:
            await self.delete(key)
        return len(keys)

    async def copy_object(self, source, dest):
        self._store(dest, self.objects[source])


def _admit(storage, mode):
    """Seed an admitted ``off`` process with its durable record (#1731).

    The S3 mode-record startup admission was removed with its only callers
    (LOCAL-3 transition CLI, local backup); a fresh admission created exactly
    this record, whose creating operation is the origin instance.
    """
    assert mode == "off"
    operation = "33333333-3333-4333-8333-333333333333"
    record = values.ModeRecord("off", 1, operation, (), "2026-10-28T00:00:00Z", None)
    storage._store(values.MODE_RECORD_KEY, record.to_bytes())
    local_mode._state = local_mode.ModeState("off", 1, (), operation)
    return local_mode._state


def _operations(storage):
    return sorted(k for k in storage.objects if k.startswith(values.OPERATIONS_PREFIX))


# ─── Declared caller values (§4.2-4.3) ───────────────────────────────────────


def test_declaration_grammar_and_absence():
    assert values.parse_declaration([]) == "local"
    assert values.parse_declaration([b"claude-code"]) == "claude-code"
    assert values.parse_declaration([b"A" * 64]) == "A" * 64
    for bad in ([b""], [b"a", b"b"], [b"A" * 65], [b"-lead"], [b"sp ace"], [b"caf\xc3\xa9"],
                [b"a/b"], [b"../x"], [b"a\x00"]):
        with pytest.raises(values.LocalModeValueError, match="invalid_local_agent_declaration"):
            values.parse_declaration(bad)


def test_actor_id_is_derived_case_insensitive_uuidv8_and_distinct():
    claude = values.local_actor_id("Claude")
    assert claude == values.local_actor_id("claude") == values.local_actor_id("CLAUDE")
    assert claude != values.local_actor_id("claude_code") != values.local_actor_id("claude-code")
    digest = sha256(b"hivemind-local-declared:v1\x00claude").digest()[:16]
    raw = bytearray(digest)
    raw[6] = (raw[6] & 0x0F) | 0x80
    raw[8] = (raw[8] & 0x3F) | 0x80
    import uuid
    assert claude == str(uuid.UUID(bytes=bytes(raw)))
    assert uuid.UUID(claude).version == 8
    # Derived, not allocated: identical in any process, nothing to register.
    assert values.local_actor_id("codex") == values.local_actor_id("codex")


# ─── Mode record and startup (§7.1, §7.2, §7.5, §7.6) ───────────────────────


# ─── Caller construction and request plumbing (§4.1) ────────────────────────


@pytest.fixture
def off_state():
    storage = ExactMemoryStorage()
    state = _admit(storage, "off")
    return storage, state


def test_caller_only_built_by_ingress_in_an_off_process(off_state):
    with pytest.raises(LocalModeError, match="local_caller_not_admitted"):
        local_mode.LocalCaller("claude")
    caller = local_mode.admit_caller([b"Claude"])
    assert (caller.declared_agent, caller.local_actor_id) == ("Claude", values.local_actor_id("claude"))
    assert caller.mode_epoch == 1 and caller.origin_instance_id == off_state[1].origin_instance_id
    view = caller.token_view()
    assert view == {"type": "local_declared", "client_name": "Claude", "permissions": [],
                    "allowed_resources": []}
    assert "token_hash" not in view
    descriptor = caller.descriptor()
    assert descriptor["authenticated"] is False and descriptor["scope"] == "local-common"
    assert not {"token_hash", "permissions", "admin"} & set(descriptor)
    local_mode._state = local_mode.ModeState("on", 0)
    with pytest.raises(LocalModeError):
        local_mode.admit_caller([])


def test_effective_identity_and_checks_follow_the_bound_caller(off_state):
    from live_mem.auth import context

    caller = local_mode.admit_caller([b"codex"])
    assert context.get_effective_token_info() is None
    assert context.check_access("alpha") == {"status": "error", "message": "Authentication required"}
    with context.local_caller_scope(caller):
        assert context.get_effective_token_info()["client_name"] == "codex"
        assert context.check_access("alpha") is None
        assert context.check_write_permission() is None
        assert context.check_manage_permission() is None
        assert context.check_admin_permission()["code"] == "not_applicable_in_local_mode"
        from live_mem.core.backup import restore_authorization
        authorizer = asyncio.run(restore_authorization())['authorized_by']
        assert authorizer == dict(kind='local_declared', name='codex',
            reference=caller.local_actor_id, owner_email=None, user_id=None)
        assert context.check_access("_system") is not None  # Grammar still applies.
        assert context.listable_space_ids(context.get_effective_token_info()) is None
    # A forged projection without the ingress caller is denied.
    forged = {"type": "local_declared", "client_name": "x", "permissions": [], "allowed_resources": []}
    assert context._evaluate_access(forged, "alpha") is not None
    assert context.write_permission_error(forged) is not None


def test_mcp_identity_is_rebound_per_request_never_from_the_session(off_state):
    from types import SimpleNamespace
    from live_mem.auth import context

    session = local_mode.admit_caller([b"stale"])
    seen = []

    async def call_next(_):
        seen.append(context.get_local_caller())

    def request(caller):
        state = {} if caller is None else {context.LOCAL_CALLER_STATE_KEY: caller}
        return SimpleNamespace(request=SimpleNamespace(scope={"state": state}))

    async def drive():
        with context.local_caller_scope(session):  # Session task contextvar.
            await context.bind_mcp_request_identity(request(local_mode.admit_caller([b"fresh"])), call_next)
            await context.bind_mcp_request_identity(request(None), call_next)
            await context.bind_mcp_request_identity(
                request({"declared_agent": "forged"}), call_next)

    asyncio.run(drive())
    assert seen[0].declared_agent == "fresh"
    assert seen[1] is None and seen[2] is None


# ─── Profile L gate (§5) ─────────────────────────────────────────────────────


def test_every_canonical_tool_is_classified_exactly_once():
    from live_mem.tools.exposure import TOOL_EXPOSURES

    local_mode.validate_local_access(e.canonical_name for e in TOOL_EXPOSURES)
    with pytest.raises(RuntimeError, match="classification drift"):
        local_mode.validate_local_access([e.canonical_name for e in TOOL_EXPOSURES] + ["future_tool"])


@pytest.mark.parametrize("name,code", [
    ("admin_create_token", "not_applicable_in_local_mode"),
    ("token_create", "not_applicable_in_local_mode"),
    ("space_invite_token", "not_applicable_in_local_mode"),
    ("long_connect", "not_applicable_in_local_mode"),
    ("inference_self_test", "not_applicable_in_local_mode"),
    # #2913: space_auto_consolidation is profile L (the producer captures its
    # own provenance and epoch); see tests/test_local_mode_automatic_pipeline.py.
    ("admin_configuration", "not_applicable_in_local_mode"),  # #1666: operator surface.
    ("publication_draft", "not_applicable_in_local_mode"),
    ("short_note_once", "local_mode_unclassified"),  # #2500: not registered on the 1.7 line.
    ("short_trash_list", "local_mode_unclassified"),
    ("short_trash_read", "local_mode_unclassified"),
    ("short_trash_restore", "local_mode_unclassified"),
    ("space_hourly_summaries", "local_mode_unclassified"),
    ("space_hourly_sources", "local_mode_unclassified"),
    ("no_such_tool", "local_mode_unclassified"),
])
def test_refused_tools_on_direct_call(off_state, name, code):
    from live_mem.auth import context
    from live_mem.tools.exposure import local_refusal

    with context.local_caller_scope(local_mode.admit_caller([])):
        assert local_refusal(name)["code"] == code
        assert local_refusal("short_note") is None
    # In an off process, no handler runs without the ingress caller.
    assert local_refusal("short_note")["code"] == "local_caller_required"


POST_MATRIX_READS = ("journal_query", "long_pending_list", "space_activity_summary",
                     "space_activity_operations")


@pytest.mark.parametrize("name", POST_MATRIX_READS)
def test_post_matrix_reads_are_profile_l(off_state, name):
    from live_mem.auth import context
    from live_mem.tools.exposure import TOOL_EXPOSURES, local_refusal

    assert local_mode.LOCAL_ACCESS[name] == local_mode.LOCAL_COMMON
    assert next(e for e in TOOL_EXPOSURES if e.canonical_name == name).operation.value == "read"
    with context.local_caller_scope(local_mode.admit_caller([])):
        assert local_refusal(name) is None
    assert local_refusal(name)["code"] == "local_caller_required"  # Never without the ingress caller.


def test_on_process_is_untouched_by_the_local_gate():
    from live_mem.tools.exposure import local_refusal

    local_mode._state = local_mode.ModeState("on", 0)
    assert local_refusal("admin_create_token") is None


# #2916: tools of profile L that authenticated discovery keeps for operators. Under
# ``off`` there is no operator and the MCP client is often the only interface, so
# they are advertised. Pinned literally: a change of the matrix shows up here.
_LOCAL_OPERATOR_AUDIENCE_ADVERTISED = frozenset({
    "space_update", "space_update_rules", "space_export", "space_delete",
    "mid_write", "mid_delete", "bank_repair", "mid_archive_retry", "bank_compact",
    "long_reindex", "long_archive_reindex", "ontology_list", "long_ontology_set",
    "ontology_get", "ontology_validate", "long_ingest_async", "long_ingest_status",
    "long_ingest_list", "long_pending_list", "long_ingest_cancel", "long_document_list",
    "long_document_get", "backup_create", "backup_list", "backup_restore",
    "backup_download", "backup_delete", "space_activity_summary",
    "space_activity_operations", "space_auto_consolidation",
})


def test_discovery_lists_only_profile_l(off_state):
    from live_mem.tools.exposure import TOOL_EXPOSURES, ToolAudience, local_discovery_names

    names = local_discovery_names()
    assert "short_note" in names and "mid_consolidate" in names and "space_create" in names
    assert not {"token_create", "space_invite_token"} & set(names)
    assert "space_auto_consolidation" in names  # #2913: profile L, advertised (#2916 rule)
    # #1666: journal_query is an agent-core read and the refused configuration tool
    # stays refused. #2916: the three operator-audience reads of profile L
    # (long_pending_list and the two activity reads) are now advertised.
    assert "journal_query" in names
    assert {"long_pending_list", "space_activity_summary", "space_activity_operations"} <= set(names)
    assert "admin_configuration" not in names
    assert all(local_mode.LOCAL_ACCESS[n] == local_mode.LOCAL_COMMON for n in names)
    assert set(names) <= {e.canonical_name for e in TOOL_EXPOSURES}
    # #2916: discovery is exactly profile L, every audience, in registry order,
    # canonical names only; nothing the matrix refuses and no alias is listed.
    common = tuple(e.canonical_name for e in TOOL_EXPOSURES
                   if local_mode.LOCAL_ACCESS[e.canonical_name] == local_mode.LOCAL_COMMON)
    assert names == common and len(names) == len(set(names)) == 53
    refused = {n for n, access in local_mode.LOCAL_ACCESS.items() if access != local_mode.LOCAL_COMMON}
    # release/1.7: 31, not main's 33 — the two receipted SHORT tools are retired
    # from this line (#2500) and so absent from the matrix altogether.
    assert len(refused) == 31 and not refused & set(names)
    aliases = {alias for e in TOOL_EXPOSURES for alias in e.aliases}
    assert len(aliases) == 13 and not aliases & set(names)
    operator_listed = {e.canonical_name for e in TOOL_EXPOSURES
                       if e.audience is ToolAudience.OPERATOR and e.canonical_name in names}
    assert operator_listed == _LOCAL_OPERATOR_AUDIENCE_ADVERTISED


def test_mcp_discovery_and_about_project_only_profile_l(off_state):
    """``tools/list`` and ``system_about`` on a real HivemindMCPServer registry."""
    from types import SimpleNamespace
    from live_mem.auth import context
    from live_mem.tools import register_all_tools
    from mcp.types import ListToolsResult
    from live_mem.tools.exposure import DISCOVERY_SCHEMA_BUDGET_BYTES, HivemindMCPServer, local_discovery_names

    server = HivemindMCPServer("local-profile")
    register_all_tools(server)
    caller = local_mode.admit_caller([b"codex"])
    request = SimpleNamespace(request=SimpleNamespace(
        scope={"state": {context.LOCAL_CALLER_STATE_KEY: caller}}))
    seen = {}

    async def call_next(_):
        listed = await server.list_tools()
        seen["list"] = [t.name for t in listed]
        seen["wire"] = len(json.dumps(
            {"jsonrpc": "2.0", "id": 1,
             "result": ListToolsResult(tools=listed).model_dump(by_alias=True, exclude_none=True)},
            ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        about = server._tool_manager._tools["system_about"].fn
        seen["about"] = await about()

    asyncio.run(context.bind_mcp_request_identity(request, call_next))
    assert seen["list"] == list(local_discovery_names())
    assert [t["name"] for t in seen["about"]["tools"]] == seen["list"]
    # #2500: no receipted SHORT write on the 1.7 line, for this profile either.
    assert not {"short_note_once", "short_note_receipt"} & set(seen["list"])
    assert seen["about"]["capabilities"]["short_write_receipts"] == {"version": 1, "available": False}
    # #2916: the real handler advertises the lifecycle tools and nothing refused.
    assert _LOCAL_OPERATOR_AUDIENCE_ADVERTISED <= set(seen["list"])
    assert {"backup_create", "long_ingest_async", "space_delete"} <= set(seen["list"])
    assert not {n for n in seen["list"] if local_mode.LOCAL_ACCESS[n] != local_mode.LOCAL_COMMON}
    # The same 64 KiB serialized budget as the authenticated profiles (P10).
    assert 0 < seen["wire"] <= DISCOVERY_SCHEMA_BUDGET_BYTES
    assert seen["about"]["auth_mode"] == "off"
    assert seen["about"]["authority_source"] == "none"  # #1731: no runtime is no longer labelled ledger
    # Without the ingress caller an MCP request of an off process lists nothing.
    asyncio.run(context.bind_mcp_request_identity(
        SimpleNamespace(request=SimpleNamespace(scope={"state": {}})), call_next))
    assert seen["list"] == []


def test_sealed_spaces_are_unavailable_and_unlisted(monkeypatch):
    from live_mem.auth import context

    local_mode._state = local_mode.ModeState("off", 3, {"sealed"}, "33333333-3333-4333-8333-333333333333")
    with context.local_caller_scope(local_mode.admit_caller([])):
        assert context.check_access("sealed") == local_mode.space_unavailable()
        assert context.check_access("common") is None
    assert not local_mode.space_visible("sealed") and local_mode.space_visible("common")
    from live_mem.core.space import SpaceService
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from live_mem.core import core_catalog, operational_observers
    from live_mem.core.core_catalog import CatalogPage, CatalogSpace
    from live_mem.core.operational_observers import LongView, LaneView
    catalog = SimpleNamespace(lifecycle_epochs={}, metadata_epochs={}, lifecycle_active={}, complete=True, _healthy=True,
        runtime=SimpleNamespace(reconciliation_token='local', status=SimpleNamespace(state='ready')),
        query=AsyncMock(return_value=CatalogPage(tuple(CatalogSpace(sid, 'first', 'r1', {},
            0, 0, 0, 0, 'fresh', None) for sid in ('common', 'sealed')), True, '', None)))
    monkeypatch.setattr(core_catalog, 'get_core_catalog', lambda: catalog)
    monkeypatch.setattr(operational_observers, 'observed', AsyncMock(return_value=(
        LongView('unknown', 'not_observed', None, 'unknown', None), LaneView(False, 0, 'fresh', None))))
    service = SpaceService()
    listed = asyncio.run(service.list_spaces(include_counts=False))
    paged = asyncio.run(service.page_spaces(limit=1, include_counts=False))
    assert [s["space_id"] for s in listed["spaces"]] == ["common"]
    assert [s["space_id"] for s in paged["spaces"]] == ["common"]
    assert paged['total'] == 1 and paged['next_cursor'] is None
    # The sealed space is not counted in any facet (#2810: the owner facet no longer exists).
    assert sum(option['count'] for option in paged['status_options']) == 1 and 'owner_options' not in paged


# ─── Authorship and selection (§4.4, §6) ─────────────────────────────────────


def _note(submission=None, *, agent="claude", extra=""):
    lines = ['timestamp: "2026-10-28T00:00:00+00:00"', f"agent: {json.dumps(agent)}",
             'category: "observation"', "tags: []", 'space_id: "alpha"']
    content = "---\n" + "\n".join(lines) + extra + "\n---\n\nbody"
    if submission is not None:
        from live_mem.core.auth_authorship import label_local_note
        content = label_local_note(content, submission)
    return content


ORIGIN = "44444444-4444-4444-8444-444444444444"


def test_local_author_round_trip_and_auth17_readers_default_deny():
    from live_mem.core.auth_authorship import (LocalNoteAuthor, read_any_author, read_author,
                                               read_local_author)
    from live_mem.core.control_errors import ControlError

    submission = values.submission("Claude", ORIGIN, 1)
    content = _note(submission, agent="Claude")
    author = read_local_author(content)
    assert type(author) is LocalNoteAuthor
    assert (author.local_actor_id, author.origin_instance_id, author.mode_epoch, author.agent) == (
        values.local_actor_id("claude"), ORIGIN, 1, "Claude")
    assert read_any_author(content) == author
    with pytest.raises(ControlError):
        read_author(content)  # AUTH17 consumers keep refusing it unchanged.
    assert read_local_author(_note()) is None
    # A caller cannot supply provenance fields; a tampered header is refused.
    with pytest.raises(ControlError):
        from live_mem.core.auth_authorship import label_local_note
        label_local_note(_note(extra="\nlocal_actor_id: \"x\""), submission)
    tampered = content.replace(values.local_actor_id("claude"), values.local_actor_id("codex"))
    with pytest.raises(ControlError):
        read_local_author(tampered)


def _selection(selected, rows):
    storage = ExactMemoryStorage({f"alpha/live/{i}.md": c for i, c in enumerate(rows)})
    local_mode._state = local_mode.ModeState("off", 1, (), ORIGIN)
    facade = local_mode.LocalMidStorage(storage, values.submission("claude", ORIGIN, 1), "alpha", selected)
    return storage, facade


def test_caller_only_selection_matches_actor_and_deployment_never_labels():
    from live_mem.core.auth_authorship import NoteAuthor  # noqa: F401  (kind separation)

    mine = _note(values.submission("Claude", ORIGIN, 1))
    other = _note(values.submission("codex", ORIGIN, 1), agent="codex")
    foreign = _note(values.submission("claude", "55555555-5555-4555-8555-555555555555", 1))
    legacy_homonym = _note(agent="claude")
    auth17_homonym = _note(agent="claude", extra=(
        '\nauthorship_version: 2\nnote_id: "66666666-6666-4666-8666-666666666666"'))
    rows = [mine, other, foreign, legacy_homonym, auth17_homonym]
    _, facade = _selection(values.local_actor_id("claude"), rows)
    assert [facade.selected_note(c) for c in rows] == [True, False, False, False, False]
    _, common = _selection("", rows)
    assert all(common.selected_note(c) for c in rows)


def test_deletion_rechecks_exact_selection_bytes_epoch_and_space():
    mine = _note(values.submission("claude", ORIGIN, 1))
    storage, facade = _selection(values.local_actor_id("claude"), [mine, mine])

    async def drive():
        rows = await facade.list_and_get("alpha/live/")
        facade.capture_selection([rows[0]["key"]])
        with pytest.raises(LocalModeError, match="local_selection_changed"):
            await facade.delete("alpha/live/1.md")  # Not selected.
        storage.objects["alpha/live/0.md"] += b"changed"
        with pytest.raises(LocalModeError, match="local_selection_changed"):
            await facade.delete("alpha/live/0.md")
        storage.objects["alpha/live/0.md"] = mine.encode()
        with pytest.raises(LocalModeError, match="mode_changed|mode_unverifiable"):
            await facade.delete("alpha/live/0.md")  # No durable record matches epoch 1.
        # #1408: the facade forwards ``nested``; a nested object is never read.
        storage.objects["alpha/live/legacy/blob.bin"] = b"\xff"
        nested = []
        rows = await facade.list_and_get("alpha/live/", nested=nested)
        assert [row["key"] for row in rows] == ["alpha/live/0.md", "alpha/live/1.md"]
        assert nested == ["alpha/live/legacy/blob.bin"]
        del storage.objects["alpha/live/legacy/blob.bin"]  # keep the final inventory oracle

    asyncio.run(drive())
    assert set(storage.objects) == {"alpha/live/0.md", "alpha/live/1.md"}


def test_job_effects_prove_the_durable_epoch_and_latch():
    storage = ExactMemoryStorage()
    state = _admit(storage, "off")
    submission = values.submission("claude", state.origin_instance_id, state.epoch)
    guarded = local_mode.LocalJobStorage(storage, submission, "alpha")

    async def drive():
        await guarded.put("alpha/bank/a.md", "x")
        record = values.parse_mode_record(storage.objects[values.MODE_RECORD_KEY])
        sealed = values.ModeRecord("off", 1, record.operation_id, ("alpha",), record.updated_at_utc, None)
        storage._store(values.MODE_RECORD_KEY, sealed.to_bytes())
        with pytest.raises(LocalModeError, match="space_unavailable"):
            await guarded.put("alpha/bank/b.md", "x")
        storage._store(values.MODE_RECORD_KEY, record.to_bytes())
        with pytest.raises(LocalModeError, match="space_unavailable"):
            await guarded.delete("alpha/bank/a.md")  # Latched.
        with pytest.raises(LocalModeError, match="local_effect_unsupported"):
            guarded.begin_conditional_put

    asyncio.run(drive())
    assert "alpha/bank/a.md" in storage.objects and "alpha/bank/b.md" not in storage.objects


@pytest.mark.parametrize("submission_epoch,state,expected", [
    (None, ("on", 0), None),
    (None, ("off", 1), "mode_changed"),
    (1, ("on", 0), "mode_changed"),
    (1, ("on", 2), "mode_changed"),
    (1, ("off", 3), "mode_changed"),
])
def test_job_hold_rule(submission_epoch, state, expected):
    local_mode._state = local_mode.ModeState(state[0], state[1], (), ORIGIN if state[0] == "off" else None)
    submission = None if submission_epoch is None else values.submission("x", ORIGIN, submission_epoch)
    assert asyncio.run(local_mode.job_hold(submission, "alpha", storage=ExactMemoryStorage())) == expected


# ─── Consolidation queue (§6, §7.5) ──────────────────────────────────────────


def test_local_job_is_held_at_start_when_the_record_epoch_moved(monkeypatch):
    from live_mem.core import consolidation_queue, storage as storage_module

    storage = ExactMemoryStorage()
    state = _admit(storage, "off")
    monkeypatch.setattr(storage_module, "_storage", storage)
    ran = []

    class Consolidator:
        async def consolidate(self, space_id, **kwargs):
            ran.append(kwargs)
            return {"status": "ok", "notes_processed": 0}

    monkeypatch.setattr(consolidation_queue, "get_consolidator", lambda: Consolidator())
    submission = values.submission("claude", state.origin_instance_id, state.epoch)

    async def drive(epoch_moved):
        queue = consolidation_queue.ConsolidationQueueService()
        if epoch_moved:
            record = values.parse_mode_record(storage.objects[values.MODE_RECORD_KEY])
            moved = values.ModeRecord("off", 2, record.operation_id, (), record.updated_at_utc, None)
            storage._store(values.MODE_RECORD_KEY, moved.to_bytes())
        job = await queue.enqueue("alpha", values.local_actor_id("claude"), "claude",
                                  local_submission=submission)
        for _ in range(200):
            current = await queue.get_job(job["job_id"])
            if current["status"] not in ("queued", "running"):
                return current
            await asyncio.sleep(0.01)
        raise AssertionError("job did not settle")

    held = asyncio.run(drive(True))
    assert (held["status"], held["result"]["code"]) == ("held", "mode_changed")
    assert ran == []
    assert held["submission"] == submission


@pytest.mark.parametrize("notes", [0, 1])
def test_queue_worker_never_inherits_the_submitting_request_caller(monkeypatch, notes):
    from unittest.mock import AsyncMock
    from live_mem.auth import context
    from live_mem.core import consolidation_queue, mid_automation, storage as storage_module

    storage = ExactMemoryStorage()
    state = _admit(storage, "off")
    monkeypatch.setattr(storage_module, "_storage", storage)
    seen = []
    # #2913: a processed note is followed by the compaction under the job's
    # own captured submission, never under the submitting request's caller.
    compaction = AsyncMock(return_value={"status": "ok"})
    monkeypatch.setattr(mid_automation, "compact_after_consolidation", compaction)

    class Consolidator:
        async def consolidate(self, space_id, **kwargs):
            seen.append(context.get_local_caller())
            return {"status": "ok", "notes_processed": notes}

    monkeypatch.setattr(consolidation_queue, "get_consolidator", lambda: Consolidator())

    async def drive():
        queue = consolidation_queue.ConsolidationQueueService()
        with context.local_caller_scope(local_mode.admit_caller([b"submitter"])):
            job = await queue.enqueue("alpha", "", "submitter", local_submission=values.submission(
                "submitter", state.origin_instance_id, state.epoch))
        for _ in range(200):
            current = await queue.get_job(job["job_id"])
            if current["status"] not in ("queued", "running"):
                return current
            await asyncio.sleep(0.01)

    job = asyncio.run(drive())
    assert seen == [None]
    if notes:
        compaction.assert_awaited_once_with("alpha", native_identity=None, local_submission=values.submission(
            "submitter", state.origin_instance_id, state.epoch))
        assert job["result"]["auto_compaction"] == {"status": "ok"}
    else:
        compaction.assert_not_awaited()
        assert "auto_compaction" not in job["result"]


def test_queue_never_coalesces_local_with_other_identities():
    from live_mem.core.consolidation_queue import ConsolidationJob, ConsolidationQueueService

    queue = ConsolidationQueueService()
    submission = values.submission("claude", ORIGIN, 1)
    queue._jobs["j"] = ConsolidationJob("j", "alpha", values.local_actor_id("claude"), "claude",
                                        local_submission=submission)
    queue._queues["alpha"].append("j")
    assert queue._find_pending_job("alpha", values.local_actor_id("claude")) is None
    assert queue._find_pending_job("alpha", values.local_actor_id("claude"),
                                   local_submission=submission) == "j"



# ─── Application assembly and startup admission (moved from LOCAL-1) ────────
# Startup admits the configured mode only from an existing authority store.


def test_off_lifespan_refuses_missing_authority_before_serving(monkeypatch, tmp_path):

    storage = ExactMemoryStorage({"alpha/_meta.json": "{}"})
    app, inner_started = _off_container_app(monkeypatch, tmp_path, storage)
    from live_mem import server
    monkeypatch.setattr(server.settings, "authority_backend", "sqlite")
    monkeypatch.setattr(server.settings, "authority_store_path", str(tmp_path / "missing.sqlite"))
    sent = []

    async def drive():
        incoming = asyncio.Queue()
        await incoming.put({"type": "lifespan.startup"})

        async def receive():
            return await incoming.get()

        async def send(message):
            sent.append(message)
            if message["type"] == "lifespan.startup.failed":
                await incoming.put({"type": "lifespan.shutdown"})

        await asyncio.wait_for(
            app({"type": "lifespan", "asgi": {"version": "3.0"}, "state": {}},
                receive, send),
            timeout=30)

    asyncio.run(drive())
    failed = [m for m in sent if m["type"] == "lifespan.startup.failed"]
    assert failed and "authority_schema_unavailable" in failed[0].get("message", "")
    assert not any(m["type"] == "lifespan.startup.complete" for m in sent)
    assert inner_started == []
    assert storage.writes == []


def _seed_local_authority(tmp_path, mode):
    from hivemind_authority.install import bootstrap
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    deployment = '00000000-0000-0000-0000-000000000001'
    now = '2026-11-02T20:00:00.000000Z'
    path = tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, deployment)
    bootstrap(store, deployment_id=deployment, tenant_id='00000000-0000-0000-0000-000000000002',
              user_id='00000000-0000-0000-0000-000000000003', owner_email='owner@example.org',
              now=now, auth_mode=mode, audit=Audit('00000000-0000-0000-0000-000000000101', now,
              'system', deployment, 'system', deployment, 'install', 'deployment', deployment, 'success'))
    store.close()
    return path


def test_off_lifespan_admits_store_and_forwards_profile_routes(monkeypatch, tmp_path):
    from starlette.testclient import TestClient
    from live_mem import server
    from hivemind_identity.local_mode_values import MODE_RECORD_KEY
    storage = ExactMemoryStorage()
    app, inner_started = _off_container_app(monkeypatch, tmp_path, storage)
    async def noop(**_options):  # Core also passes OP7's after_lease gate
        pass
    monkeypatch.setattr(server, '_start_auth_runtime', noop)
    monkeypatch.setattr(server.settings, 'authority_backend', 'sqlite')
    monkeypatch.setattr(server.settings, 'authority_store_path', str(_seed_local_authority(tmp_path, 'off')))
    with TestClient(app, base_url="http://localhost:8080") as client:
        assert inner_started == [True]
        assert MODE_RECORD_KEY not in storage.objects and MODE_RECORD_KEY not in storage.reads
        reached = client.post("/mcp", json={}, headers={"x-hivemind-agent": "claude"})
        assert (reached.status_code, reached.content) == (200, b"inner")
        invalid = client.post("/mcp", json={}, headers={"x-hivemind-agent": "bad name"})
        assert (invalid.status_code, invalid.json()) == (400, {"error": "invalid_local_agent_declaration"})
        hostile = client.get("/mcp", headers={"host": "evil.example:8080"})
        assert (hostile.status_code, hostile.json()) == (421, {"error": "local_host_rejected"})
        bearer = client.get("/health", headers={"authorization": "Bearer x"})
        assert bearer.status_code == 400
        login = client.post("/api/login", json={})
        assert (login.status_code, login.json()) == (403, {"error": "not_applicable_in_local_mode"})


def test_startup_hook_reads_store_without_object_storage_under_on(monkeypatch, tmp_path):
    from live_mem import server
    from live_mem.core import storage as storage_module
    def forbidden():
        raise AssertionError('startup mode admission must not read object storage')
    monkeypatch.setattr(storage_module, 'get_storage', forbidden)
    _configure(monkeypatch, server, hivemind_auth='on', authority_backend='sqlite',
               authority_store_path=str(_seed_local_authority(tmp_path, 'on')))
    asyncio.run(server._assert_local_mode_admissible())
    assert local_mode.current_mode_state().mode == 'on'


def test_startup_hook_rejects_store_mode_mismatch(monkeypatch, tmp_path):
    from live_mem import server
    _configure(monkeypatch, server, hivemind_auth='off', authority_backend='sqlite',
               authority_store_path=str(_seed_local_authority(tmp_path, 'on')))
    with pytest.raises(LocalModeStartupError, match='auth_mode_mismatch'):
        asyncio.run(server._assert_local_mode_admissible())


# ─── Real application: admission → create → notes → selection (§4-§6) ───────


from tests.test_authority_store import authority_factory


def _store_local(monkeypatch, tmp_path, authority_factory, *, internal_secret=None, storage=None):
    """The real ``off`` container app on a bootstrapped authority store runtime.

    ``storage`` defaults to the exact in-memory store; #2914 passes Core's real
    SQLite object storage to exercise the shipped local profile.
    """
    from types import SimpleNamespace
    from hivemind_authority.install import bootstrap
    from hivemind_authority.protocol import Audit
    from live_mem import server
    from live_mem.core import auth_runtime, engines, live, storage as storage_module
    from live_mem.core.locks import get_lock_manager
    deployment = '00000000-0000-0000-0000-000000000001'
    tenant = '00000000-0000-0000-0000-000000000002'
    owner = '00000000-0000-0000-0000-000000000003'
    now = '2026-11-02T20:00:00.000000Z'
    store = authority_factory(deployment)
    bootstrap(store, deployment_id=deployment, tenant_id=tenant, user_id=owner, owner_email='owner@example.org',
              now=now, auth_mode='off', internal_secret=internal_secret,
              audit=Audit('00000000-0000-0000-0000-000000000101', now,
              'system', deployment, 'system', deployment, 'install', 'deployment', deployment, 'success'))
    storage = ExactMemoryStorage() if storage is None else storage
    async def close_storage():
        pass
    monkeypatch.setattr(storage, 'close_exact_io', close_storage)
    monkeypatch.setattr(storage, 'close_legacy_io', close_storage)
    app, _ = _off_container_app(monkeypatch, tmp_path, storage)
    async def start_runtime(**_options):  # Core also passes OP7's after_lease gate
        pass
    monkeypatch.setattr(server, '_start_auth_runtime', start_runtime)
    monkeypatch.setattr(server.settings, 'authority_backend', authority_factory.dialect)
    if authority_factory.dialect == 'sqlite':
        monkeypatch.setattr(server.settings, 'authority_store_path', str(store.path))
    else:
        import os
        dsn_file = tmp_path / 'dsn'
        dsn_file.write_text(os.environ['AUTHORITY_POSTGRES_DSN'])
        dsn_file.chmod(0o600)
        monkeypatch.setattr(server.settings, 'authority_postgres_dsn_file', str(dsn_file))
        monkeypatch.setattr(server.settings, 'authority_postgres_schema', store.schema)
    runtime = auth_runtime.AuthRuntime(server.settings, storage, get_lock_manager(), lambda: now, authority=store)
    runtime.state = 'ready'
    monkeypatch.setattr(auth_runtime, '_runtime', runtime)
    monkeypatch.setattr(storage_module, '_storage', storage)
    monkeypatch.setattr(live, 'get_storage', lambda: storage)
    monkeypatch.setattr(engines, 'get_storage', lambda: storage)
    return SimpleNamespace(app=app, store=store, storage=storage, runtime=runtime,
                           deployment=deployment, tenant=tenant, now=now)


def test_store_local_asgi_creates_audited_common_space_without_token_registry(monkeypatch, tmp_path, authority_factory):
    from starlette.testclient import TestClient
    from hivemind_authority.protocol import Audit
    from live_mem.core import auth_runtime
    local = _store_local(monkeypatch, tmp_path, authority_factory)
    app, store, storage, runtime = local.app, local.store, local.storage, local.runtime
    deployment, tenant = local.deployment, local.tenant
    with TestClient(app, base_url=f'http://{HOST}') as client:
        def create():
            return client.post('/api/tool', headers={'x-hivemind-agent': 'claude'},
                json={'tool': 'space_create', 'arguments': {'space_id': 'alpha', 'description': 'local'}}).json()
        assert create()['status'] == 'created'
        assert create() == local_mode.space_unavailable()
        assert store.read(tenant, lambda q: q.get('spaces', ('alpha',)))['status'] == 'active'
        # #2810: local mode records the declared caller as "created by" in the local
        # creator key; without a declaration (the default 'local') nothing is recorded.
        import json as _json
        alpha = _json.loads(storage.objects['alpha/_meta.json'])
        assert (alpha['owner'], alpha['creator']) == ('', {'kind': 'local', 'name': 'claude'})
        info = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'},
                           json={'tool': 'space_info', 'arguments': {'space_id': 'alpha'}}).json()
        assert info['created_by'] == {'source': 'recorded', 'kind': 'local', 'id': None, 'name': 'claude'}
        assert 'owner' not in info
        assert client.post('/api/tool', json={'tool': 'space_create',
            'arguments': {'space_id': 'beta', 'description': 'local'}}).json()['status'] == 'created'
        beta = _json.loads(storage.objects['beta/_meta.json'])
        assert beta['owner'] == '' and 'creator' not in beta

        # An installation may switch to local mode with former operator grants retained.
        from uuid import uuid4
        operator_id, event_id = str(uuid4()), str(uuid4())
        now = runtime.clock()

        def retain_operator(q):
            q.put('users', dict(user_id=operator_id, status='active', origin='install',
                               email='former@example.org', email_normalized='former@example.org',
                               display_name='Former operator', created_at=now, updated_at=now))
            q.scoped(tenant).put('tenant_members', dict(tenant_id=tenant, user_id=operator_id, role='manager'))
            q.put('operator_grants', dict(user_id=operator_id, created_by=None, revoked_at=None))
        store.transact(None, store.store_version,
                       Audit(event_id, now, 'system', deployment, 'system', deployment,
                             'seed', 'deployment', deployment, 'success'), retain_operator)
        info = client.post('/api/tool', json={'tool': 'space_info', 'arguments': {'space_id': 'beta'}}).json()
        assert info['created_by'] == {'source': 'default', 'kind': 'system', 'id': None, 'name': 'System'}
        from live_mem.core.bank_template import STANDARD_BANK
        assert all(storage.objects['alpha/bank/' + name] == content.encode() for name, content in STANDARD_BANK.items())
        with store._session():
            events = store._db.execute("SELECT action,actor_id,credential_kind FROM audit_events WHERE target_id='alpha' ORDER BY seq").fetchall()
        assert [(row['action'], row['actor_id'], row['credential_kind']) for row in events] == [
            ('space_prepare', values.local_actor_id('claude'), 'local_declared'),
            ('space_activate', values.local_actor_id('claude'), 'local_declared')]
        assert store.verify_audit()
        with store._session():
            before_note = [dict(row) for row in store._db.execute('SELECT * FROM audit_events ORDER BY seq').fetchall()]
        note = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'short_note',
            'arguments': {'space_id': 'alpha', 'content': 'local proof', 'category': 'observation'}}).json()
        assert note['status'] == 'created', note
        assert any(key.startswith('alpha/live/') and value.endswith(b'local proof')
                   for key, value in storage.objects.items())
        with store._session():
            assert [dict(row) for row in store._db.execute('SELECT * FROM audit_events ORDER BY seq').fetchall()] == before_note
        assert '_system/tokens.json' not in storage.reads and '_system/tokens.json' not in storage.writes
        storage._store('orphan/retained', b'existing')
        orphan = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'orphan', 'description': 'local'}}).json()
        assert orphan == local_mode.space_unavailable()
        assert storage.objects['orphan/retained'] == b'existing'
        assert store.read(tenant, lambda q: q.get('spaces', ('orphan',))) is None
        monkeypatch.setattr(auth_runtime, '_runtime', None)
        no_runtime = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'no-runtime', 'description': 'local'}}).json()
        assert no_runtime == local_mode.space_unavailable()
        assert '_system/tokens.json' not in storage.reads
        monkeypatch.setattr(auth_runtime, '_runtime', runtime)
        original_transact = store.transact
        def fail_activation(tenant_id, version, event, command):
            if event.action == 'space_activate':
                raise RuntimeError('synthetic interruption before activation')
            return original_transact(tenant_id, version, event, command)
        monkeypatch.setattr(store, 'transact', fail_activation)
        partial = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'partial', 'description': 'local'}}).json()
        assert partial['status'] != 'created'
        assert store.read(tenant, lambda q: q.get('spaces', ('partial',)))['status'] == 'preparing'
        assert 'partial/_meta.json' in storage.objects
        monkeypatch.setattr(store, 'transact', original_transact)
        retry = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'partial', 'description': 'local'}}).json()
        assert retry == local_mode.space_unavailable() and 'partial/_meta.json' in storage.objects
        runtime.clock = lambda: '2026-11-02T20:20:00.000000Z'
        assert client.portal.call(runtime.native.spaces.reconcile_preparing, tenant, 'partial', deployment) is True
        assert store.read(tenant, lambda q: q.get('spaces', ('partial',)))['status'] == 'active'
        assert not store.read(tenant, lambda q: [g for g in q.scan('grants') if g['scope_id'] == 'partial'])
        runtime.clock = lambda: '2026-11-02T20:21:00.000000Z'
        monkeypatch.setattr(store, 'transact', fail_activation)
        late = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'late', 'description': 'local'}}).json()
        assert late['status'] != 'created' and 'late/_meta.json' in storage.objects
        tampered = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'tampered', 'description': 'local'}}).json()
        assert tampered['status'] != 'created' and 'tampered/_meta.json' in storage.objects
        missing = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'missing', 'description': 'local'}}).json()
        assert missing['status'] != 'created' and 'missing/_meta.json' in storage.objects
        badmeta = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'badmeta', 'description': 'local'}}).json()
        assert badmeta['status'] != 'created' and 'badmeta/_meta.json' in storage.objects
        unavailable = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'unavailable', 'description': 'local'}}).json()
        assert unavailable['status'] != 'created' and 'unavailable/_meta.json' in storage.objects
        monkeypatch.setattr(store, 'transact', original_transact)
        marker = next(key for key in storage.objects if key.startswith('tampered/_prepare/'))
        evidence = json.loads(storage.objects[marker])
        evidence['instance_id'] = tenant
        storage._store(marker, json.dumps(evidence).encode())
        runtime.clock = lambda: '2026-11-02T20:40:00.000000Z'
        assert client.portal.call(runtime.native.spaces.reconcile_preparing, tenant, 'tampered', deployment) is True
        assert store.read(tenant, lambda q: q.get('spaces', ('tampered',)))['status'] == 'retired'
        assert 'tampered/_meta.json' in storage.objects
        marker = next(key for key in storage.objects if key.startswith('missing/_prepare/'))
        del storage.objects[marker]
        assert client.portal.call(runtime.native.spaces.reconcile_preparing, tenant, 'missing', deployment) is True
        assert store.read(tenant, lambda q: q.get('spaces', ('missing',)))['status'] == 'retired'
        assert 'missing/_meta.json' in storage.objects
        metadata = json.loads(storage.objects['badmeta/_meta.json'])
        metadata['space_id'] = 'other'
        storage._store('badmeta/_meta.json', json.dumps(metadata).encode())
        assert client.portal.call(runtime.native.spaces.reconcile_preparing, tenant, 'badmeta', deployment) is True
        assert store.read(tenant, lambda q: q.get('spaces', ('badmeta',)))['status'] == 'retired'
        assert 'badmeta/_meta.json' in storage.objects
        original_exists = storage.exists
        async def unavailable_meta(key):
            if key == 'unavailable/_meta.json':
                raise OSError('transient storage failure')
            return await original_exists(key)
        original_guard = runtime.native.spaces._mesh_guard
        async def checked_mesh(_space):
            pass
        monkeypatch.setattr(runtime.native.spaces, '_mesh_guard', checked_mesh)
        monkeypatch.setattr(storage, 'exists', unavailable_meta)
        assert client.portal.call(runtime.native.spaces.reconcile_preparing, tenant, 'unavailable', deployment) is False
        assert store.read(tenant, lambda q: q.get('spaces', ('unavailable',)))['status'] == 'preparing'
        monkeypatch.setattr(storage, 'exists', original_exists)
        monkeypatch.setattr(runtime.native.spaces, '_mesh_guard', original_guard)
        assert store.verify_audit()
        original_put = storage.put
        async def switch_during_put(key, content, **kwargs):
            await original_put(key, content, **kwargs)
            if key == 'interrupted/_rules.md':
                transition = Audit('00000000-0000-0000-0000-000000000102', runtime.clock(), 'system', deployment,
                    'system', deployment, 'authority.auth_mode', 'deployment', deployment, 'success')
                store.transact(None, store.store_version, transition, lambda tx: tx.set_auth_mode('on'))
        monkeypatch.setattr(storage, 'put', switch_during_put)
        response = client.post('/api/tool', headers={'x-hivemind-agent': 'claude'}, json={'tool': 'space_create',
            'arguments': {'space_id': 'interrupted', 'description': 'local'}}).json()
        assert response['status'] != 'created'
        assert store.read(tenant, lambda q: q.get('spaces', ('interrupted',)))['status'] == 'preparing'
        assert 'interrupted/_meta.json' not in storage.objects
        runtime.clock = lambda: '2026-11-02T21:00:00.000000Z'
        assert client.portal.call(runtime.native.spaces.reconcile_preparing, tenant, 'late', deployment) is True
        assert store.read(tenant, lambda q: q.get('spaces', ('late',)))['status'] == 'retired'
        assert 'late/_meta.json' in storage.objects
        assert store.verify_audit()


def _local_tool(client, tool, **arguments):
    return client.post('/api/tool', headers={'x-hivemind-agent': 'claude'},
                       json={'tool': tool, 'arguments': arguments}).json()


def test_store_local_backup_visibility_requires_current_metadata(monkeypatch, tmp_path, authority_factory):
    from starlette.testclient import TestClient
    from live_mem.core import backup, complete_backup

    local = _store_local(monkeypatch, tmp_path, authority_factory)
    # The app harness temporarily replaces the accessor during startup. Use
    # this deployment's storage if a preceding test imported either module.
    monkeypatch.setattr(backup, 'get_storage', lambda: local.storage)
    monkeypatch.setattr(complete_backup, 'get_storage', lambda: local.storage)
    with TestClient(local.app, base_url=f'http://{HOST}') as client:
        assert _local_tool(client, 'space_create', space_id='alpha', description='local')['status'] == 'created'
        current = _local_tool(client, 'backup_create', space_id='alpha')
        assert current['status'] == 'created', current
        assert f"_backups/{current['backup_id']}/_meta.json" in local.storage.objects
        unbound = '_backups/alpha/2026-11-02T00-00-00/_meta.json'
        local.storage._store(unbound, b'{}')
        for scope in ({}, {'space_id': 'alpha'}):
            listed = _local_tool(client, 'backup_list', **scope)
            assert listed['status'] == 'ok', listed
            assert [row['backup_id'] for row in listed['backups']] == [current['backup_id']]
        assert _local_tool(client, 'backup_download', backup_id=current['backup_id'])['status'] == 'ok'
        assert local.storage.objects[unbound] == b'{}'


def test_store_local_asgi_deletes_audited_common_space_without_token_registry(monkeypatch, tmp_path, authority_factory):
    """#2223 (G2): ``space_delete`` under ``off`` retires the store row, never the retired registry."""
    from starlette.testclient import TestClient
    from hivemind_authority.protocol import Audit
    local = _store_local(monkeypatch, tmp_path, authority_factory)
    store, storage, runtime, tenant, deployment = local.store, local.storage, local.runtime, local.tenant, local.deployment
    row = lambda space: store.read(tenant, lambda q: q.get('spaces', (space,)))
    with TestClient(local.app, base_url=f'http://{HOST}') as client:
        for space in ('alpha', 'beta'):
            assert _local_tool(client, 'space_create', space_id=space, description='local')['status'] == 'created'
            assert _local_tool(client, 'short_note', space_id=space, content='doomed',
                               category='observation')['status'] == 'created'
        unconfirmed = _local_tool(client, 'space_delete', space_id='alpha')
        assert unconfirmed['status'] == 'error' and 'confirm=True' in unconfirmed['message']
        unsafe = _local_tool(client, 'space_delete', space_id='alpha', confirm=True, unsafe_recovery=True)
        assert unsafe['status'] == 'error' and unsafe['code'] == 'not_applicable_in_local_mode', unsafe
        assert row('alpha')['status'] == 'active' and 'alpha/_meta.json' in storage.objects

        deleted = _local_tool(client, 'space_delete', space_id='alpha', confirm=True)
        assert deleted['status'] == 'deleted' and deleted['space_id'] == 'alpha', deleted
        assert not [key for key in storage.objects if key.startswith('alpha/')]
        assert row('alpha')['status'] == 'retired'
        with store._session():
            events = store._db.execute("SELECT action,actor_id,credential_kind FROM audit_events "
                                       "WHERE target_id='alpha' ORDER BY seq").fetchall()
        actor = values.local_actor_id('claude')
        assert [(e['action'], e['actor_id'], e['credential_kind']) for e in events] == [
            (action, actor, 'local_declared') for action in
            ('space_prepare', 'space_activate', 'space_retire', 'space_retired')]
        assert store.verify_audit()
        assert '_system/tokens.json' not in storage.reads and '_system/tokens.json' not in storage.writes
        # The retired identifier stays unavailable to local callers, like any non-common space.
        assert _local_tool(client, 'space_delete', space_id='alpha', confirm=True) == local_mode.space_unavailable()
        assert _local_tool(client, 'space_create', space_id='alpha', description='again') == local_mode.space_unavailable()
        assert row('beta')['status'] == 'active' and 'beta/_meta.json' in storage.objects

        # PR #2251 round 1: an existing preparation marker never vouches for the physical
        # incarnation; metadata of another incarnation, malformed or missing stops before retiring.
        assert _local_tool(client, 'space_create', space_id='gamma', description='local')['status'] == 'created'
        incarnation = row('gamma')['created_at']
        assert f'gamma/_prepare/{incarnation}.json' in storage.objects
        genuine = storage.objects['gamma/_meta.json']
        foreign = json.dumps(json.loads(genuine) | {'created_at': '2001-01-01T00:00:00.000000Z'}).encode()
        for tampered in (foreign, b'{not json', None):
            if tampered is None:
                storage.objects.pop('gamma/_meta.json')
            else:
                storage.objects['gamma/_meta.json'] = tampered
            before = dict(storage.objects)
            refused = _local_tool(client, 'space_delete', space_id='gamma', confirm=True)
            assert refused['status'] == 'error' and refused['code'] == 'control_recovery_required', refused
            assert row('gamma')['status'] == 'active' and storage.objects == before
        storage.objects['gamma/_meta.json'] = genuine
        assert store.verify_audit()

        # A mode transition committed by another process during the physical deletion
        # stops the next effect: the row stays retiring for the reconciler, never retired.
        original_delete = storage.delete
        async def switch_during_delete(key):
            await original_delete(key)
            if key.startswith('beta/live/'):
                transition = Audit('00000000-0000-0000-0000-000000000102', runtime.clock(), 'system', deployment,
                    'system', deployment, 'authority.auth_mode', 'deployment', deployment, 'success')
                store.transact(None, store.store_version, transition, lambda tx: tx.set_auth_mode('on'))
        monkeypatch.setattr(storage, 'delete', switch_during_delete)
        interrupted = _local_tool(client, 'space_delete', space_id='beta', confirm=True)
        assert interrupted['status'] != 'deleted', interrupted
        assert row('beta')['status'] == 'retiring'
        assert 'beta/_meta.json' in storage.objects
        assert store.verify_audit()


def test_store_local_long_push_provisions_embedded_binding_without_token_registry(monkeypatch, tmp_path, authority_factory):
    """#2223 (G1): the first LONG write under ``off`` proves Core's machine transport on the store."""
    from contextvars import Context, ContextVar

    from starlette.testclient import TestClient
    from live_mem import server
    from live_mem.core import graph_bridge, storage as storage_module
    from live_mem.core.memory_id import derive_memory_id
    from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL
    from tests.fakes import FakeGraphTransport, validate_fake_graph_url
    machine = 'store-machine-credential-fixture-0123456789abcdef'
    real_get_storage = storage_module.get_storage
    local = _store_local(monkeypatch, tmp_path, authority_factory, internal_secret=machine)
    storage, store = local.storage, local.store
    monkeypatch.setattr(server.settings, 'long_embedded_url', 'http://graph-memory:8002')
    monkeypatch.setattr(server.settings, 'long_embedded_token', machine)
    monkeypatch.setattr(server.settings, 'long_embedded_token_file', str(tmp_path / 'never-written'))
    memories = {}
    def memory_create(arguments):
        memories[arguments['memory_id']] = arguments
        return {'status': 'ok', 'memory_id': arguments['memory_id']}
    def ontology_get(arguments):  # Graph echoes the automatic setup it was created with
        created = memories[arguments['memory_id']]
        return {'status': 'ok', 'setup_id': created.get('ontology_setup_id'), 'kind': 'automatic', 'state': 'pending'}
    factory = FakeGraphTransport.factory(responses={
        'memory_list': lambda _arguments: {'status': 'ok', 'memories': [{'id': m} for m in memories]},
        'memory_create': memory_create, 'ontology_get': ontology_get})
    observing = ContextVar('observing', default=False)
    requests, observations, forced_reads = [], [], []

    def transport(*args, **kwargs):
        instance = factory(*args, **kwargs)
        (observations if observing.get() else requests).append(instance)
        return instance

    bridge = graph_bridge.GraphBridgeService(client_factory=transport, url_validator=validate_fake_graph_url)
    monkeypatch.setattr(graph_bridge, '_graph_bridge', bridge)
    # The bridge and all its callers must see the storage used to create alpha,
    # even if an earlier fixture was active when the bridge was imported.
    monkeypatch.setattr(graph_bridge, 'get_storage', real_get_storage)

    real_observe = bridge.observe_long
    async def observe(*args, **kwargs):
        token = observing.set(True)
        try:
            return await real_observe(*args, **kwargs)
        finally:
            observing.reset(token)
    monkeypatch.setattr(bridge, 'observe_long', observe)

    real_load = bridge._load_gm_config
    async def load_with_observation(space_id, *, provision=False):
        config, error = await real_load(space_id, provision=provision)
        if provision and config is not None:
            # Force the production observer's read between binding and ingest,
            # without inheriting the request's principal.
            reading = await asyncio.create_task(bridge.observe_long([space_id]), context=Context())
            forced_reads.append(reading[space_id].state)
        return config, error
    monkeypatch.setattr(bridge, '_load_gm_config', load_with_observation)
    from live_mem.core import engines
    monkeypatch.setattr(engines, '_REGISTRY', None)  # its LongEngine would keep the fake bridge
    authenticated = []
    original_authenticate = local.runtime.authenticate
    async def recorded(bearer, *, internal=False):
        authenticated.append((bearer == machine, internal))
        return await original_authenticate(bearer, internal=internal)
    monkeypatch.setattr(local.runtime, 'authenticate', recorded)
    # #3098: the LONG indexing operation records the declared caller as its requester.
    from live_mem.core.analytics import activity
    real_submitted, requesters = activity.submitted, []
    def submitted(space, *args, **kwargs):
        requesters.append((space, kwargs.get('requested_by')))
        return real_submitted(space, *args, **kwargs)
    monkeypatch.setattr(activity, 'submitted', submitted)
    with TestClient(local.app, base_url=f'http://{HOST}') as client:
        assert _local_tool(client, 'space_create', space_id='alpha', description='local')['status'] == 'created'
        before = store.read(None, lambda q: q.store_version)
        pushed = _local_tool(client, 'long_push', space_id='alpha')
        assert pushed['status'] == 'queued', pushed
        assert requesters == [('alpha', 'claude')]
        memory = derive_memory_id('alpha')
        block = json.loads(storage.objects['alpha/_meta.json'])['graph_memory']
        assert block == {'binding': 'embedded', 'url': 'http://graph-memory:8002', 'token': EMBEDDED_TOKEN_SENTINEL,
                         'memory_id': memory, 'ontology': 'auto'}
        assert authenticated and set(authenticated) == {(True, True)}
        assert [inst.tool_names() for inst in requests] == [
            ['system_health', 'memory_list', 'memory_create', 'ontology_get'], ['memory_ingest_batch_async']]
        assert [call['memory_id'] for call in requests[0].args_for('memory_create')] == [memory]
        assert requests[1].args_for('memory_ingest_batch_async')[0]['memory_id'] == memory
        assert forced_reads == ['known']
        assert ['memory_list', 'memory_stats'] in [inst.tool_names() for inst in observations]
        # No credential, registry or second identity authority is written.
        assert store.read(None, lambda q: q.store_version) == before
        assert '_system/tokens.json' not in storage.reads and '_system/tokens.json' not in storage.writes
        assert not (tmp_path / 'never-written').exists()
        # long_ingest_async reaches the same seam and reuses the binding: no second provisioning.
        document = {'source_path': 'notes/one.md', 'content': 'The okapi lives in the Ituri forest.'}
        queued = _local_tool(client, 'long_ingest_async', space_id='alpha', documents=[document])
        assert queued['status'] == 'ok', queued
        assert requesters == [('alpha', 'claude')] * 2
        assert [inst.tool_names() for inst in requests[2:]] == [['memory_ingest_batch_async']]
        assert requests[2].args_for('memory_ingest_batch_async')[0]['memory_id'] == memory
        assert forced_reads == ['known', 'known']
        assert store.read(None, lambda q: q.store_version) == before
        assert '_system/tokens.json' not in storage.reads and '_system/tokens.json' not in storage.writes
        # #2915: the documentary status tells the local Portal which LONG actions this caller holds
        # (profile L), as it does for a browser session; no archive index waits, so no archive reindex.
        status = _local_tool(client, 'graph_status', space_id='alpha', include_graph=False)
        assert status['portal_actions'] == {'long_push': True, 'long_ingest_async': True, 'long_ingest_cancel': True,
                                            'long_reindex': True, 'long_archive_reindex': False,
                                            'long_ontology_set': True}, status
        assert store.read(None, lambda q: q.store_version) == before
    assert all(set(inst.tool_names()) <= {'memory_list', 'memory_stats'} for inst in observations)


def test_long_portal_actions_stay_absent_for_a_non_browser_authenticated_caller(monkeypatch):
    """#2915: only a local caller gains the LONG Portal actions; an authenticated token session keeps none."""
    from live_mem.auth import context, long_session
    monkeypatch.setattr(context, 'get_local_caller', lambda: None)
    monkeypatch.setattr(context, 'get_effective_token_info',
                        lambda: {'type': 'credential', 'client_name': 'agent', 'permissions': ['manage']})
    assert asyncio.run(long_session.capabilities('alpha', {'status': 'ok'})) is None


@pytest.fixture
def local_app(monkeypatch, tmp_path):
    """The real ``create_app()`` + lifespan under ``off`` on fresh exact storage.

    Reuses the LOCAL-1 assembly helper (inert inference/auth/projection hooks);
    the mode admission, ingress, Auth, routing, tools and gates are real.
    """
    from starlette.testclient import TestClient
    from live_mem import server
    from live_mem.core import auth_runtime, storage as storage_module
    from live_mem.core.locks import get_lock_manager
    from hivemind_authority.schema import open_sqlite

    storage = ExactMemoryStorage()
    async def noop(**_options):  # also stands for _start_auth_runtime(after_lease=)
        pass
    monkeypatch.setattr(storage, 'close_exact_io', noop)
    monkeypatch.setattr(storage, 'close_legacy_io', noop)
    monkeypatch.setattr(storage_module, "_storage", storage)
    real_get_storage = storage_module.get_storage
    app, _ = _off_container_app(monkeypatch, tmp_path, storage)
    monkeypatch.setattr(server, '_start_auth_runtime', noop)
    path = _seed_local_authority(tmp_path, 'off')
    monkeypatch.setattr(server.settings, 'authority_backend', 'sqlite')
    monkeypatch.setattr(server.settings, 'authority_store_path', str(path))
    from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION
    authority = open_sqlite(path, supported_version=AUTHORITY_SCHEMA_VERSION)
    runtime = auth_runtime.AuthRuntime(server.settings, storage, get_lock_manager(), lambda: '2026-11-02T20:00:00.000000Z', authority=authority)
    runtime.state = 'ready'
    monkeypatch.setattr(auth_runtime, '_runtime', runtime)
    # The helper replaces ``get_storage`` with a lambda; a module imported
    # later would bind it for good. The real accessor returns the singleton.
    monkeypatch.setattr(storage_module, "get_storage", real_get_storage)
    # Earlier tests may have imported live while its storage accessor was patched.
    from live_mem.core import live
    monkeypatch.setattr(live, 'get_storage', real_get_storage)
    with TestClient(app, base_url=f"http://{HOST}") as client:
        def tool(name, who=None, **arguments):
            headers = {} if who is None else {"x-hivemind-agent": who}
            response = client.post("/api/tool", json={"tool": name, "arguments": arguments},
                                   headers=headers)
            assert response.status_code == 200, response.text
            return response.json()
        yield client, tool, storage
    authority.close()


def test_real_app_create_note_read_and_refusals(local_app, caplog):
    import logging

    caplog.set_level(logging.INFO, logger="live_mem.audit")
    client, tool, storage = local_app
    registry_before = storage.objects.get("_system/tokens.json")
    created = tool("space_create", "claude", space_id="alpha", description="local")
    assert created["status"] == "created", created
    assert "token_auto_updated" not in created
    assert storage.objects.get("_system/tokens.json") == registry_before  # No registry write.
    assert tool("space_create", "codex", space_id="alpha", description="again") == \
        local_mode.space_unavailable()

    for agent in ("Claude", "codex"):
        note = tool("short_note", agent, space_id="alpha", content=f"from {agent}", category="observation")
        assert note["status"] == "created" and note["agent"] == agent
    anonymous = tool("short_note", None, space_id="alpha", content="no header", category="observation")
    assert anonymous["agent"] == "local"
    notes = tool("short_read", "codex", space_id="alpha")["notes"]
    by_agent = {n["declared_agent"]: n for n in notes}
    assert set(by_agent) == {"Claude", "codex", "local"}
    state = local_mode.current_mode_state()
    for declared, note in by_agent.items():
        assert note["authorship_kind"] == "local_declared"
        assert note["local_actor_id"] == values.local_actor_id(declared)
        assert (note["origin_instance_id"], note["mode_epoch"], note["auth_mode"]) == (
            state.origin_instance_id, state.epoch, "off")
        assert "agent_id" not in note and "owner_kind" not in note
    assert len({n["local_actor_id"] for n in notes}) == 3
    keys = [k for k in storage.objects if k.startswith("alpha/live/") and k.endswith(".md")]
    assert all(re.search(r"_[0-9a-f-]{36}\.md$", k) for k in keys)

    whoami = tool("system_whoami", "codex")
    assert (whoami["caller_kind"], whoami["authenticated"], whoami["declared_agent"]) == (
        "local_declared", False, "codex")
    for name in ("admin_create_token", "token_create", "space_invite_token", "admin_gc_notes"):
        assert tool(name, "codex")["code"] == "not_applicable_in_local_mode"
    journal = tool("journal_query", "codex", space_id="alpha")
    assert journal["status"] == "ok", journal
    assert tool("admin_configuration", "codex", space_id="alpha")["code"] == "not_applicable_in_local_mode"
    # #2913: the automatic threshold of a common space is profile L.
    assert tool("space_auto_consolidation", "codex", space_id="alpha", threshold=7)["threshold"] == 7
    assert tool("bank_consolidate", "codex", space_id="alpha", agent="bad name")["code"] == \
        "invalid_local_agent_declaration"
    # The listing no longer performs lazy inventory. Drive the real background
    # producer deterministically before asserting the published catalog view.
    from live_mem.core.core_catalog import get_core_catalog
    async def settle_catalog():
        for _ in range(100):
            if await get_core_catalog().reconcile_step():
                return
        pytest.fail('local catalog did not finish its bounded fixture pass')
    client.portal.call(settle_catalog)
    listed = client.get("/api/spaces", headers={"x-hivemind-agent": "codex"}).json()
    assert [s["space_id"] for s in listed["spaces"]] == ["alpha"]
    # Nested bank files listed by the bank route are readable through REST (R1-F2).
    storage.objects["alpha/bank/1.MEMORY_BANK/facts.md"] = b"nested facts"
    for path in ("/api/bank/alpha/1.MEMORY_BANK/facts.md", "/api/bank/alpha/1.MEMORY_BANK%2Ffacts.md"):
        nested = client.get(path)
        assert nested.status_code == 200 and "nested facts" in nested.text, (path, nested.text)
    assert client.get("/api/bank/alpha/..%2F..%2F_system%2Fauth-mode.json").status_code == 400
    assert client.get("/api/auth17/native/self/agents").status_code == 404
    about = tool("system_about", "codex")
    assert about["auth_mode"] == "off" and about["authority_source"] == "store"
    audited = [json.loads(r.getMessage()) for r in caplog.records if r.name == "live_mem.audit"]
    requests = [e for e in audited if e.get("event") == "request" and e.get("path") == "/api/tool"]
    assert requests and all(e["auth_type"] == "local_declared" for e in requests)
    assert {e["provenance"]["declared_agent"] for e in requests} >= {"claude", "codex"}
    calls = [e for e in audited if e.get("event") == "admin_tool_call"]
    assert calls and {e["client"] for e in calls} >= {"claude", "codex"}


@pytest.fixture(params=["api_tool", "mcp_registry"])
def entry(request, local_app):
    """One caller per entry point of the shared gate: ``/api/tool`` and the MCP registry (LOCAL-2 §5)."""
    from types import SimpleNamespace
    from live_mem.auth import context
    from live_mem.tools import register_all_tools
    from live_mem.tools.exposure import HivemindMCPServer

    _, tool, _ = local_app
    if request.param == "api_tool":
        return lambda name, **arguments: tool(name, "codex", **arguments)
    server = HivemindMCPServer("local-post-matrix")
    register_all_tools(server)

    def call(name, **arguments):
        caller = local_mode.admit_caller([b"codex"])
        request_ = SimpleNamespace(request=SimpleNamespace(
            scope={"state": {context.LOCAL_CALLER_STATE_KEY: caller}}))
        out = {}

        async def call_next(_):
            out["result"] = await server._tool_manager._tools[name].fn(**arguments)

        asyncio.run(context.bind_mcp_request_identity(request_, call_next))
        return out["result"]
    return call


def test_post_matrix_reads_return_only_common_space_data(local_app, entry, monkeypatch):
    """#1666: journal_query, long_pending_list and the two analytics reads under ``off``."""
    from live_mem.core import analytics
    from tests.test_analytics_read import populated

    _, tool, _ = local_app
    for space in ("alpha", "beta"):
        assert tool("space_create", "claude", space_id=space, description=space)["status"] == "created"
    state = local_mode.current_mode_state()
    local_mode._state = local_mode.ModeState("off", state.epoch, {"beta"}, state.origin_instance_id)
    surface = asyncio.run(populated()).surface  # alpha and beta carry history; gamma none.
    monkeypatch.setattr(analytics, "_read", surface)
    unavailable = local_mode.space_unavailable()

    # Spaces: common answers, sealed is the uniform refusal, unknown is the handler's own answer
    # exactly as the existing reads (mid_list) give it.
    for name in ("journal_query", "long_pending_list"):
        assert entry(name, space_id="alpha")["status"] == "ok", name
        assert entry(name, space_id="beta") == unavailable, name
    assert entry("mid_list", space_id="ghost")["status"] == "not_found"
    assert entry("long_pending_list", space_id="ghost")["status"] == "not_found"

    # Analytics: the sealed space has no row, no count, no note and no operation; instance figures stay admin-only.
    summary = entry("space_activity_summary", window="24h")
    assert summary["scope"] == {"spaces_count": 2, "denied_spaces": []}  # alpha and gamma, never beta.
    assert [row["space_id"] for row in summary["ranking"]["rows"]] == ["alpha"]
    assert summary["kpis"]["notes_received"]["value"] == 3  # alpha's three notes, not beta's fourth.
    assert "service" not in summary and summary["restricted_sections"] == ["service", "long.destinations"]
    assert '"beta"' not in json.dumps(summary)
    sealed = entry("space_activity_summary", window="24h", space_ids="beta")
    unknown = entry("space_activity_summary", window="24h", space_ids="ghost")
    assert sealed["scope"] == {"spaces_count": 0, "denied_spaces": ["beta"]}
    assert unknown["scope"] == {"spaces_count": 0, "denied_spaces": ["ghost"]}  # Same shape as an unknown id.
    page = entry("space_activity_operations", window="24h", limit=100)
    assert page["rows"] and {row["space_id"] for row in page["rows"]} == {"alpha"}
    assert entry("space_activity_operations", window="24h", space_ids="beta")["rows"] == []

    # The ratified refusal, with the same code on both entry points. #2913:
    # space_auto_consolidation is profile L on a common space, the uniform
    # refusal on a sealed one.
    assert entry("admin_configuration", space_id="alpha")["code"] == "not_applicable_in_local_mode"
    assert entry("space_auto_consolidation", space_id="alpha", threshold=0)["threshold"] == 0
    assert entry("space_auto_consolidation", space_id="beta", threshold=0) == unavailable


@pytest.mark.parametrize('provenance', [False, True], ids=['local-notes', 'retained-native-provenance'])
def test_real_app_consolidation_selects_by_actor_and_rechecks_deletion(local_app, monkeypatch, provenance):
    from types import SimpleNamespace
    from live_mem.core import consolidation_queue
    from live_mem.core.consolidator import ConsolidatorService

    _, tool, storage = local_app
    created = tool("space_create", "claude", space_id="alpha", description="x")
    assert created["status"] == "created", created
    for agent in ("claude", "Claude", "codex"):
        note = tool("short_note", agent, space_id="alpha", content=agent, category="observation")
        assert note["status"] == "created", note
    # A legacy note whose display label equals the declaration is never selected.
    storage.objects["alpha/live/20261028T000000_claude_observation_abcd1234.md"] = (
        b'---\ntimestamp: "2026-10-28T00:00:00+00:00"\nagent: "claude"\ncategory: "observation"\n'
        b'tags: []\nspace_id: "alpha"\n---\n\nlegacy')
    runs = []

    class SelectingConsolidator:
        async def consolidate(self, space_id, *, agent, storage, **_):
            inputs = await ConsolidatorService._collect_inputs(
                SimpleNamespace(_max_notes=100), space_id, agent=agent, storage=storage)
            selected = [n["key"] for n in inputs["notes"]]
            for key in selected:
                await storage.delete(key)
            runs.append((agent, sorted(selected)))
            return {"status": "ok", "notes_processed": 0}

    monkeypatch.setattr(consolidation_queue, "get_consolidator", lambda: SelectingConsolidator())

    def settle(job):
        for _ in range(500):
            current = tool("bank_consolidation_status", "codex", job_id=job["job_id"])
            if current["status"] not in ("queued", "running"):
                return current
        raise AssertionError(current)

    live = lambda: sorted(k for k in storage.objects if k.startswith("alpha/live/") and k.endswith(".md"))
    before = live()
    if provenance:
        from live_mem.core.auth_authorship import decorate_sources, read_sources
        retained = decorate_sources('# Facts\n\nretained body\n', [dict(
            kind='unclaimed', key='alpha/bank/old.md', origin_instance_id=None,
            content_sha256=sha256(b'previous source').hexdigest())]).encode()
        storage.objects['alpha/bank/facts.md'] = retained
    mine = settle(tool("bank_consolidate", "CLAUDE", space_id="alpha"))
    if provenance:
        assert mine['status'] == 'failed', mine
        assert not runs  # Refuse before planning or consuming a local note.
        assert live() == before
        assert storage.objects['alpha/bank/facts.md'] == retained
        assert read_sources(retained.decode())
        return
    assert mine["status"] == "succeeded", mine
    assert mine["submission"]["declared_agent"] == "CLAUDE"
    agent, selected = runs[-1]
    assert agent == values.local_actor_id("claude") and len(selected) == 2
    assert all("_claude_" in k or "_Claude_" in k for k in selected)
    assert set(live()) == set(before) - set(selected)  # codex + legacy kept.
    common = settle(tool("bank_consolidate", "codex", space_id="alpha", agent=""))
    assert common["status"] == "succeeded" and runs[-1][0] == ""
    assert live() == []


# ─── Graph ingestion jobs (§7.1, §7.5) ───────────────────────────────────────


@pytest.fixture
def graph_queue(monkeypatch):
    for name, value in {
        "S3_ENDPOINT_URL": "http://127.0.0.1:9000",
        "S3_BUCKET_NAME": "test-bucket",
        "S3_ACCESS_KEY_ID": "test",
        "S3_SECRET_ACCESS_KEY": "test",
        "NEO4J_PASSWORD": "test",
    }.items():
        monkeypatch.setenv(name, value)
    from mcp_memory.auth import local_mode_gate
    from mcp_memory.core import ingest_queue as module

    record = {"bytes": None}
    monkeypatch.setattr(local_mode_gate, "_read_record", lambda: record["bytes"])

    async def resolve(memory_id, source_path, sha256, replace_existing):
        return {"action": "ingest", "norm_source_path": source_path, "reason": "new"}

    pipelines = []

    async def pipeline(**kwargs):
        pipelines.append(kwargs)
        ticket = kwargs["commit_ticket"]
        if ticket is not None:
            from mcp_memory.auth.native_reader import TicketDenied
            try:
                await ticket.open()
            except TicketDenied as denied:
                return {"status": "error", "code": str(denied), "message": "denied"}
        return {"status": "ok", "document_id": "doc"}

    monkeypatch.setattr(module, "resolve_ingestion", resolve)
    monkeypatch.setattr(module, "run_ingest_pipeline", pipeline)
    return module.IngestQueueService(), record, pipelines


def _off_record(epoch=1, sealed=()):
    return values.ModeRecord("off", epoch, ORIGIN, tuple(sealed), "2026-10-28T00:00:00Z", None).to_bytes()


async def _run_job(queue, metadata):
    content = b"text"
    result = await queue.submit(memory_id="m", content=content, filename="a.md",
                                sha256=sha256(content).hexdigest(), source_path="a.md",
                                replace_existing=False, metadata=metadata)
    job = queue._jobs[result["job_id"]]
    for _ in range(500):
        if job.status not in ("queued", "running"):
            return job
        await asyncio.sleep(0.01)
    raise AssertionError(job.status)


@pytest.mark.parametrize("record_epoch,status,code", [
    (1, "succeeded", None),
    (2, "held", "mode_changed"),
    (None, "held", "mode_changed"),
])
def test_graph_job_runs_only_at_its_submission_epoch(graph_queue, record_epoch, status, code):
    queue, record, pipelines = graph_queue
    record["bytes"] = None if record_epoch is None else _off_record(record_epoch)
    submission = values.submission("claude", ORIGIN, 1)
    job = asyncio.run(_run_job(queue, {"hivemind_submission": submission}))
    assert (job.status, job.error) == (status, code)
    assert len(pipelines) == (1 if status == "succeeded" else 0)
    if pipelines:
        assert pipelines[0]["metadata"]["hivemind_submission"] == submission


def test_graph_job_is_held_at_promotion_when_the_epoch_moves(graph_queue, monkeypatch):
    from mcp_memory.auth import local_mode_gate

    queue, record, pipelines = graph_queue
    reads = iter([_off_record(1), _off_record(2)])
    monkeypatch.setattr(local_mode_gate, "_read_record", lambda: next(reads))
    job = asyncio.run(_run_job(queue, {"hivemind_submission": values.submission("x", ORIGIN, 1)}))
    assert (job.status, job.error) == ("held", "mode_changed")
    assert len(pipelines) == 1  # Started, then refused before the flip.


@pytest.mark.parametrize('started', [False, True])
def test_graph_job_without_provenance_keeps_its_historical_path(graph_queue, monkeypatch, started):
    from mcp_memory.auth import local_mode_gate
    from mcp_memory.auth import native_reader
    from types import SimpleNamespace

    queue, _, pipelines = graph_queue
    monkeypatch.setattr(native_reader, 'get_native_reader',
        lambda: SimpleNamespace(started=True, mode_context=('on', 0)) if started else None)
    monkeypatch.setattr(local_mode_gate, "_read_record",
                        lambda: (_ for _ in ()).throw(AssertionError("no read for an on job")))
    job = asyncio.run(_run_job(queue, {"authorship_sources": []}))
    assert job.status == "succeeded" and pipelines[0]["commit_ticket"] is None


@pytest.mark.parametrize('submitted_epoch,expected', [(2, 'succeeded'), (0, 'held'), (None, 'held')])
@pytest.mark.parametrize('durable_missing', [False, True])
def test_graph_authenticated_epoch_and_unmarked_retained_work(graph_queue, monkeypatch, submitted_epoch, expected, durable_missing):
    from types import SimpleNamespace
    from mcp_memory.auth import native_reader
    queue, record, pipelines = graph_queue
    monkeypatch.setattr(native_reader, 'get_native_reader', lambda: SimpleNamespace(started=True, mode_context=('on', 2)))
    record['bytes'] = None if durable_missing else values.ModeRecord('on', 2, ORIGIN, (), '2026-10-28T00:00:00Z', None).to_bytes()
    if durable_missing:
        expected = 'held'
    metadata = {} if submitted_epoch is None else {'hivemind_mode': {'auth_mode': 'on', 'mode_epoch': submitted_epoch}}
    job = asyncio.run(_run_job(queue, metadata))
    assert job.status == expected
    if expected == 'held':
        assert job.error == 'mode_changed' and pipelines == []
    else:
        assert pipelines[0]['metadata'] == metadata and pipelines[0]['commit_ticket'] is not None


def test_graph_gate_fails_closed_on_unreadable_or_forged_provenance(graph_queue, monkeypatch):
    from mcp_memory.auth import local_mode_gate

    def outage():
        raise TimeoutError("s3 down")

    monkeypatch.setattr(local_mode_gate, "_read_record", outage)
    assert asyncio.run(local_mode_gate.refusal(values.submission("x", ORIGIN, 1))) == "mode_unverifiable"
    forged = dict(values.submission("x", ORIGIN, 1), local_actor_id=values.local_actor_id("y"))
    assert asyncio.run(local_mode_gate.refusal(forged)) == "local_submission_invalid"


def test_core_bridge_attaches_server_provenance_and_refuses_supplied(off_state):
    from live_mem.auth import context
    from live_mem.core.graph_bridge import _with_submission

    caller = local_mode.admit_caller([b"codex"])
    with context.local_caller_scope(caller):
        docs, refusal = _with_submission([{"source_path": "a", "metadata": {"k": 1}}], None)
        assert refusal is None
        assert docs[0]["metadata"] == {"k": 1, "hivemind_submission": caller.submission()}
        _, refusal = _with_submission(
            [{"metadata": {"hivemind_submission": caller.submission()}}], None)
        assert refusal["code"] == "reserved_metadata"
    # An off process never submits LONG work without provenance.
    _, refusal = _with_submission([{"source_path": "a"}], None)
    assert refusal["code"] == "local_caller_required"
    local_mode._state = local_mode.ModeState("on", 0)
    docs, refusal = _with_submission([{"source_path": "a"}], None)
    assert refusal is None and docs == [{"source_path": "a"}]


# ─── Durable MID archive captures (§7.5) ─────────────────────────────────────


PREIMAGE = "alpha/2026-10-28T00-00-00-" + "a" * 32


def _capture(submission=None):
    from live_mem.core.mid_archive import capture_id, pending_prefix
    record = {"version": 2, "space_id": "alpha", "preimage_id": PREIMAGE,
              "created_at": "2026-10-28T00:00:00+00:00", "space_created_at": "x",
              "binding_sha256": None, "documents": [{"bank_path": "a.md", "sha256": "0" * 64,
                                                       "size_bytes": 1}],
              "jobs": {}, "completed": [], "next_attempt_at": 0, "failures": 0, "error": None}
    if submission is not None:
        record["submission"] = submission
    return pending_prefix("alpha") + capture_id("alpha", PREIMAGE) + ".json", record


@pytest.mark.parametrize("moved_before_delete", [False, True])
def test_automatic_capture_is_held_before_final_deletion(monkeypatch, moved_before_delete):
    import live_mem.core.mid_archive_projection as projection
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    from live_mem.core.write_sink import DirectLocalWriteSink

    storage = ExactMemoryStorage({"alpha/_meta.json": "{}"})
    local_mode._state = local_mode.ModeState("off", 1, (), ORIGIN)
    key, record = _capture(values.submission("claude", ORIGIN, 1))
    storage.objects[key] = json.dumps(record).encode()
    # At start, before archive provisioning, then before the final delete.
    holds = iter([False, False, moved_before_delete])
    reached = []

    class Registry:
        async def resolve_sink(self, space_id):
            return DirectLocalWriteSink.__new__(DirectLocalWriteSink)

    class Long:
        async def archive_index_status(self, space_id):
            return {"status": "ok", "embedding_collection": {"state": "ready"}}

        async def prepare_archive_ingest(self, space_id, preimage_id):
            return {"status": "ok", "ontology_mode": "auto"}

    async def held(rec, space_id):
        return next(holds)

    async def bootstrap(space_id, key_, rec, deadline):
        reached.append(key_)
        return True

    projector = MidArchiveProjector(storage=storage, long_engine=Long(), registry=Registry())
    monkeypatch.setattr(projection, "space_identity", lambda meta, sid, archive=False: ("x", "b" * 64))
    monkeypatch.setattr(projector, "_held", held)
    monkeypatch.setattr(projector, "_bootstrap_capture", bootstrap)
    asyncio.run(projector._project_record("alpha", key))
    assert reached == [key]  # The automatic branch was really reached.
    assert (key in storage.objects) is moved_before_delete


def test_synchronous_ingest_carries_the_same_provenance(off_state, monkeypatch):
    from live_mem.auth import context
    from live_mem.core.graph_bridge import GraphBridgeService

    sent = []

    class Client:
        async def call_tool(self, name, arguments):
            sent.append(arguments)
            return {"status": "ok"}

    bridge = GraphBridgeService.__new__(GraphBridgeService)

    async def config(space_id, provision=False):
        from types import SimpleNamespace
        return SimpleNamespace(memory_id="m", url="http://graph.invalid"), None

    monkeypatch.setattr(bridge, "_load_gm_config", config, raising=False)
    monkeypatch.setattr(bridge, "_guard_url", lambda url: None, raising=False)
    monkeypatch.setattr(bridge, "_make_bound_client", lambda cfg, timeout=0: Client(), raising=False)
    caller = local_mode.admit_caller([b"codex"])
    with context.local_caller_scope(caller):
        result = asyncio.run(bridge.ingest("alpha", content="x", filename="a.md"))
    assert result == {"status": "ok"}
    assert sent[0]["metadata"] == {"hivemind_submission": caller.submission()}


@pytest.mark.parametrize("submission_epoch,held", [(1, False), (2, True)])
def test_manual_retry_never_reschedules_another_epoch(monkeypatch, submission_epoch, held):
    """#1373 retry joined with LOCAL-2: a held capture is refused before any LONG probe."""
    import live_mem.core.mid_archive_projection as projection
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    from live_mem.core.write_sink import DirectLocalWriteSink

    storage = ExactMemoryStorage({"alpha/_meta.json": "{}"})
    storage._store(values.MODE_RECORD_KEY, _off_record(1))
    local_mode._state = local_mode.ModeState("off", 1, (), ORIGIN)
    key, record = _capture(values.submission("claude", ORIGIN, submission_epoch))
    from live_mem.core.mid_archive import source_path
    # A recorded job makes the retry probe LONG unless the hold refuses first.
    job_path = source_path(record, record["documents"][0])
    record.update(binding_sha256="b" * 64, error="projection_unavailable", failures=3,
                  next_attempt_at=10**9, jobs={job_path: "job-1"})
    storage.objects[key] = json.dumps(record).encode()
    storage.objects[f"_backups/{PREIMAGE}/bank/a.md"] = b"x"
    probes = []

    class Registry:
        async def resolve_sink(self, space_id):
            return DirectLocalWriteSink.__new__(DirectLocalWriteSink)

    class Long:
        async def archive_index_status(self, space_id):
            probes.append(("index", space_id))
            return {"status": "ok", "embedding_collection": {"state": "ready"}}

        async def archive_ingest_status(self, space_id, job_id):
            probes.append(("job", job_id))
            return {"status": "failed"}

    projector = MidArchiveProjector(storage=storage, long_engine=Long(), registry=Registry())
    monkeypatch.setattr(projection, "space_identity", lambda meta, sid, archive=False: ("x", "b" * 64))
    monkeypatch.setattr(projection, "archive_bytes", lambda *a: asyncio.sleep(0, b"x"))
    before = storage.objects[key]
    result = asyncio.run(projector.retry_capture("alpha", PREIMAGE))
    if held:
        assert (result["outcome"], result["failure_reason"]) == ("refused", "mode_changed")
        assert storage.objects[key] == before and probes == []  # Refused before any probe.
    else:
        assert probes == [("index", "alpha"), ("job", "job-1")]
        assert (result["outcome"], result["resumed"]) == ("accepted", True)
        assert json.loads(storage.objects[key])["next_attempt_at"] == 0


def test_archive_record_provenance_is_closed():
    from live_mem.core.mid_archive import validate_record

    key, record = _capture(values.submission("claude", ORIGIN, 1))
    assert validate_record(record, "alpha", key)["submission"]["declared_agent"] == "claude"
    record["submission"] = dict(record["submission"], mode_epoch=0)
    with pytest.raises(ValueError):
        validate_record(record, "alpha", key)


@pytest.mark.parametrize("binding,expected_skip", [(None, "binding"), ("b" * 64, "archive")])
def test_projector_never_provisions_for_a_held_capture(monkeypatch, binding, expected_skip):
    """R1-F1 sweep: provisioning (binding/archive memory) is a durable effect too."""
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    from live_mem.core.write_sink import DirectLocalWriteSink
    import live_mem.core.mid_archive_projection as projection

    storage = ExactMemoryStorage({"alpha/_meta.json": "{}"})
    local_mode._state = local_mode.ModeState("off", 1, (), ORIGIN)
    key, record = _capture(values.submission("claude", ORIGIN, 1))
    storage.objects[key] = json.dumps(record).encode()
    holds = iter([False, True])  # Current at start, moved before provisioning.
    provisioned = []

    class Registry:
        async def resolve_sink(self, space_id):
            return DirectLocalWriteSink.__new__(DirectLocalWriteSink)

    class Long:
        async def archive_index_status(self, space_id):
            return {"status": "ok", "embedding_collection": {"state": "ready"}}

        async def prepare_ingest(self, space_id):
            provisioned.append("binding")
            return {"status": "ok"}

        async def prepare_archive_ingest(self, space_id, preimage_id):
            provisioned.append("archive")
            return {"status": "ok", "ontology_mode": "frozen"}

    async def held(rec, space_id):
        return next(holds)

    projector = MidArchiveProjector(storage=storage, long_engine=Long(), registry=Registry())
    monkeypatch.setattr(projection, "space_identity", lambda meta, sid, archive=False: ("x", binding))
    monkeypatch.setattr(projector, "_held", held)
    before = dict(storage.objects)
    asyncio.run(projector._project_record("alpha", key))
    # With a binding the record first pins it (bookkeeping), never provisions.
    assert provisioned == []
    if binding is None:
        assert storage.objects == before


@pytest.mark.parametrize("submission_epoch,state,held", [
    (1, ("off", 1), False),
    (1, ("off", 2), True),
    (None, ("off", 1), True),
    (1, ("on", 0), True),
])
def test_projector_holds_captures_of_another_epoch(submission_epoch, state, held):
    from live_mem.core.mid_archive_projection import MidArchiveProjector

    storage = ExactMemoryStorage()
    if state[0] == "off":
        storage._store(values.MODE_RECORD_KEY, _off_record(state[1]))
    local_mode._state = local_mode.ModeState(state[0], state[1], (), ORIGIN if state[0] == "off" else None)
    submission = None if submission_epoch is None else values.submission("claude", ORIGIN, submission_epoch)
    key, record = _capture(submission)
    storage.objects[key] = json.dumps(record).encode()
    touched = []

    class Registry:
        def long_engine(self):
            return None

        async def resolve_sink(self, space_id):
            touched.append(space_id)
            raise RuntimeError("must not be reached when held")

    projector = MidArchiveProjector(storage=storage, long_engine=object(), registry=Registry())
    before = dict(storage.objects)
    asyncio.run(projector._project_record("alpha", key))
    if held:
        assert storage.objects == before and touched == []  # Retained unchanged, never executed.
    else:
        # It proceeded: the (absent) space identity check recorded its outcome.
        assert json.loads(storage.objects[key])["error"] == "identity_changed"
