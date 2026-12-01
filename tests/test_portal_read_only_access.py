# -*- coding: utf-8 -*-
"""Non-complaisant tests for the read-only Portal session gate (#598).

Contract: ``DESIGN/hivemind/ADMIN_CONSOLE_DESIGN.md`` §7.1.4 (ADM-06
amendment) and §17.8. ``POST /api/tool`` keeps the historical write floor for
write/manage/admin tokens; a read-tier token may call only the frozen
``PORTAL_READ_ONLY_TOOL_NAMES`` set. Every other read-tier request receives
the same 403 body before audit and dispatch, so a read token cannot tell
existing tools from unknown names.

Each test tries to break the gate rather than validate a happy path.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from mcp.server.mcpserver import MCPServer

import live_mem.auth.context as auth_context
from live_mem.auth.context import current_token_info
from live_mem.auth.middleware import StaticFilesMiddleware
from live_mem.auth.portal_access import (
    PORTAL_READ_ONLY_TOOL_NAMES,
    portal_read_only_tool_allowed,
    validate_portal_read_only_allowlist,
)
from live_mem.tools import register_all_tools
from live_mem.tools.exposure import (
    TOOL_EXPOSURES,
    ToolOperation,
    ToolPermission,
    exposure_by_registered_name,
    registered_exposure_names,
)

ROOT = Path(__file__).resolve().parents[1]
SURFACE_FIXTURE = json.loads(
    (ROOT / "tests" / "fixtures" / "tool_surface.json").read_text(encoding="utf-8")
)

# Frozen expectation. Editing it is a deliberate ADM-06 contract change that
# must also update §7.1.4/§17.8 of the admin console design contract.
EXPECTED_ALLOWLIST = frozenset(
    {
        "system_whoami",
        "space_list",
        "bank_consolidation_queues",
        "space_info",
        "space_summary",
        "live_read",
        "bank_list",
        "bank_read",
        "journal_query",
        "space_rules",
        "graph_status",
        "long_query",
        "ontology_list",
        "ontology_get",
        "long_document_list",
        "long_document_get",
        "long_ingest_list",
        "long_pending_list",
        "long_ingest_status",
        # #697 (contract §12): the statistical Dashboard reads join the
        # allowlist in the PR that registers them.
        "space_activity_summary",
        "space_activity_operations",
        # #1457: Home latest activity joins in the PR that registers it.
        "space_hourly_summaries",
        "space_hourly_sources",
    }
)

WRITE_FLOOR_BODY = {
    "status": "error",
    "message": "The 'write' permission is required for this operation",
}
UNKNOWN_NAMES = ("does_not_exist", "space_delete_v2", "_api_tool_call", "")


@pytest.fixture(autouse=True)
def _isolated_token_store():
    auth_context._fresh_token_store.clear()
    auth_context._invalidated_token_hashes.clear()
    yield
    auth_context._fresh_token_store.clear()
    auth_context._invalidated_token_hashes.clear()


def _token(permissions, *, name="portal-reader", spaces=("alpha",), token_hash=None):
    return {
        "type": "token",
        "client_name": name,
        "permissions": list(permissions),
        "allowed_resources": list(spaces),
        "token_hash": token_hash or f"sha256:{name}-{'-'.join(permissions) or 'none'}",
    }


def _receive_for(payload):
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    calls = {"count": 0}

    async def receive():
        calls["count"] += 1
        if calls["count"] == 1:
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    return receive, calls


async def _post(token_info, payload, *, dispatch=None):
    """Drive ``_api_tool_call`` and capture status, body, dispatch and audit."""
    receive, receive_calls = _receive_for(payload)
    messages: list[dict] = []

    async def send(message):
        messages.append(message)

    dispatched = AsyncMock(return_value=dispatch or {"status": "ok"})
    audits: list[str] = []
    reset = current_token_info.set(token_info)
    try:
        with patch("live_mem.tools.call_tool_direct", dispatched), patch(
            "live_mem.auth.middleware.audit_logger"
        ) as audit_logger, patch("live_mem.auth.middleware.record_event") as record:
            audit_logger.info = audits.append
            await StaticFilesMiddleware(None)._api_tool_call(receive, send)
    finally:
        current_token_info.reset(reset)
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    body = json.loads(
        b"".join(m.get("body", b"") for m in messages if m["type"] == "http.response.body")
    )
    return {
        "status": status,
        "body": body,
        "dispatched": dispatched,
        "audits": audits,
        "record_event": record,
        "receive_calls": receive_calls["count"],
    }


def _registered_surface() -> tuple[str, ...]:
    mcp = MCPServer(name="portal-read-only-test")
    register_all_tools(mcp)
    names = tuple(sorted(mcp._tool_manager._tools))
    assert set(names) == set(registered_exposure_names())
    return names


# ═══════════════════════════════════════════════════════════════
# Allowlist pin against tool capabilities
# ═══════════════════════════════════════════════════════════════


def test_allowlist_is_the_frozen_contract_set():
    assert PORTAL_READ_ONLY_TOOL_NAMES == EXPECTED_ALLOWLIST
    assert isinstance(PORTAL_READ_ONLY_TOOL_NAMES, frozenset)


def test_every_allowlisted_name_is_a_registered_read_only_tool():
    by_name = exposure_by_registered_name()
    for name in sorted(PORTAL_READ_ONLY_TOOL_NAMES):
        entry = by_name[name]
        assert entry.minimum_permission is ToolPermission.READ, name
        assert entry.operation is ToolOperation.READ, name
        # #1368 made named/global ontology reads manage-only; a space read
        # stays read-only. Pin that exact stronger branch, not arbitrary profiles.
        profile = SURFACE_FIXTURE["permission_level"][name]
        if name in ('ontology_get', 'ontology_list', 'ontology_validate'):
            assert profile == {'default': 'public', 'conditional': {'space_id=False': 'manage', 'space_id=True': 'read'}}
        else:
            assert profile == "read", name


def test_new_read_tools_do_not_widen_the_allowlist():
    """The set is a literal, not ``operation == read`` over the registry."""
    by_name = exposure_by_registered_name()
    read_read = {
        name
        for name, entry in by_name.items()
        if entry.minimum_permission in (ToolPermission.PUBLIC, ToolPermission.READ)
        and entry.operation is ToolOperation.READ
    }
    excluded = read_read - PORTAL_READ_ONLY_TOOL_NAMES
    # Deliberate exclusions named by the contract must stay excluded.
    for name in (
        "system_health",
        "system_about",
        "ontology_validate",
        "bank_stale_spaces",
        "bank_consolidation_status",
        "space_export",
        "backup_list",
        "backup_download",
        "short_read",
        "mid_list",
        "mid_read",
        "mid_read_all",
        "long_status",
    ):
        assert name in excluded, name


def test_generated_console_hint_matches_the_server_allowlist():
    generated = (
        ROOT / "src" / "live_mem" / "static" / "js" / "admin-tool-capabilities.generated.js"
    ).read_text(encoding="utf-8")
    capabilities = json.loads(generated.split("Object.freeze(", 1)[1].rsplit(");", 1)[0])
    assert all(isinstance(meta["portal_read_only"], bool) for meta in capabilities.values())
    hinted = {name for name, meta in capabilities.items() if meta["portal_read_only"]}
    assert hinted == PORTAL_READ_ONLY_TOOL_NAMES


@pytest.mark.parametrize(
    "mutation",
    [
        lambda e: replace(e, minimum_permission=ToolPermission.WRITE),
        lambda e: replace(e, operation=ToolOperation.MUTATION),
        lambda e: replace(e, minimum_permission=ToolPermission.PUBLIC),
    ],
    ids=["write-minimum", "mutation-operation", "public-minimum"],
)
def test_startup_validation_rejects_a_relabelled_allowlisted_tool(mutation):
    registry = tuple(
        mutation(entry) if entry.canonical_name == "space_info" else entry
        for entry in TOOL_EXPOSURES
    )
    with pytest.raises(RuntimeError, match="space_info"):
        validate_portal_read_only_allowlist(registry)


def test_startup_validation_rejects_an_unregistered_name(monkeypatch):
    monkeypatch.setattr(
        "live_mem.auth.portal_access.PORTAL_READ_ONLY_TOOL_NAMES",
        PORTAL_READ_ONLY_TOOL_NAMES | {"space_delete_preview"},
    )
    with pytest.raises(RuntimeError, match="space_delete_preview"):
        validate_portal_read_only_allowlist()


def test_registration_fails_closed_when_the_allowlist_contains_a_write_tool(monkeypatch):
    monkeypatch.setattr(
        "live_mem.auth.portal_access.PORTAL_READ_ONLY_TOOL_NAMES",
        PORTAL_READ_ONLY_TOOL_NAMES | {"space_delete"},
    )
    with pytest.raises(RuntimeError, match="space_delete"):
        register_all_tools(MCPServer(name="portal-read-only-invalid"))


# ═══════════════════════════════════════════════════════════════
# Route gate: read tier
# ═══════════════════════════════════════════════════════════════


@pytest.mark.asyncio
async def test_read_token_reaches_only_allowlisted_names_across_the_whole_surface():
    reader = _token(["read"])
    surface = _registered_surface()
    reached = set()
    for name in surface:
        arguments = {"synthesis_only": True} if name == "space_summary" else {}
        result = await _post(reader, {"tool": name, "arguments": arguments})
        if name in PORTAL_READ_ONLY_TOOL_NAMES:
            assert result["status"] == 200, name
            result["dispatched"].assert_awaited_once_with(name, arguments)
            reached.add(name)
        else:
            assert result["status"] == 403, name
            assert result["body"] == WRITE_FLOOR_BODY, name
            result["dispatched"].assert_not_awaited()
            assert not result["audits"], name
            result["record_event"].assert_not_called()
    assert reached == PORTAL_READ_ONLY_TOOL_NAMES


@pytest.mark.asyncio
async def test_read_token_cannot_distinguish_existing_from_unknown_tools():
    reader = _token(["read"])
    payloads = [
        {"tool": "space_delete", "arguments": {"space_id": "alpha", "confirm": True}},
        {"tool": "admin_create_token", "arguments": {"name": "x"}},
        {"tool": "system_health", "arguments": {}},
        *({"tool": name, "arguments": {}} for name in UNKNOWN_NAMES),
        {"arguments": {}},
        {"tool": None},
        {"tool": 7},
        {"tool": ["space_list"]},
        {"tool": {"name": "space_list"}},
        {"tool": " space_list "},
        {"tool": "SPACE_LIST"},
        {"tool": "space_list\n"},
    ]
    observed = set()
    for payload in payloads:
        result = await _post(reader, payload)
        assert result["status"] == 403, payload
        result["dispatched"].assert_not_awaited()
        assert not result["audits"], payload
        observed.add(json.dumps(result["body"], sort_keys=True))
    assert observed == {json.dumps(WRITE_FLOOR_BODY, sort_keys=True)}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "permissions",
    [[], ["unknown"], ["Read"], ["read-only"], ["write-ish"]],
    ids=["empty", "unknown", "case", "suffix", "lookalike"],
)
async def test_tokens_without_read_are_refused_even_for_allowlisted_names(permissions):
    token = _token(permissions)
    for name in ("system_whoami", "space_list", "live_read"):
        result = await _post(token, {"tool": name, "arguments": {}})
        assert result["status"] == 403, (permissions, name)
        assert result["body"] == WRITE_FLOOR_BODY
        result["dispatched"].assert_not_awaited()


@pytest.mark.asyncio
async def test_missing_token_is_refused_before_reading_the_body():
    result = await _post(None, {"tool": "space_list", "arguments": {}})
    assert result["status"] == 403
    assert result["body"] == {"status": "error", "message": "Authentication required"}
    assert result["receive_calls"] == 0
    result["dispatched"].assert_not_awaited()


@pytest.mark.asyncio
async def test_token_revoked_during_the_request_cannot_use_the_allowlist():
    reader = _token(["read"], token_hash="sha256:revoked-reader")
    auth_context.invalidate_token_in_store("sha256:revoked-reader")
    result = await _post(reader, {"tool": "space_list", "arguments": {}})
    assert result["status"] == 403
    result["dispatched"].assert_not_awaited()


@pytest.mark.asyncio
async def test_downgraded_fresh_token_loses_write_tier_paths():
    """The decision follows the fresh token store, not a stale write context."""
    stale = _token(["read", "write"], token_hash="sha256:downgraded")
    auth_context.update_fresh_token(_token(["read"], token_hash="sha256:downgraded"))
    denied = await _post(stale, {"tool": "space_delete", "arguments": {}})
    allowed = await _post(stale, {"tool": "space_list", "arguments": {}})
    assert denied["status"] == 403
    denied["dispatched"].assert_not_awaited()
    assert allowed["status"] == 200


@pytest.mark.asyncio
async def test_allowlist_decision_uses_the_fresh_token_not_the_stale_context():
    """A stale request context still saying ``read`` cannot outlive a rescoped token."""
    stale = _token(["read"], token_hash="sha256:rescoped")
    auth_context.update_fresh_token(_token([], token_hash="sha256:rescoped"))
    result = await _post(stale, {"tool": "space_list", "arguments": {}})
    assert result["status"] == 403
    assert result["body"] == WRITE_FLOOR_BODY
    result["dispatched"].assert_not_awaited()


# PR #725 R1 F1: the tier must be decided on token state observed after the
# body is fully received, not on a decision cached before the receive await.


async def _post_with_transition(token_info, tool, transition):
    """Send the body in two chunks and change token state between them."""
    body = json.dumps({"tool": tool, "arguments": {}}).encode()
    chunks = [body[: len(body) // 2], body[len(body) // 2 :]]
    calls = {"count": 0}

    async def receive():
        calls["count"] += 1
        if calls["count"] == 1:
            return {"type": "http.request", "body": chunks[0], "more_body": True}
        if calls["count"] == 2:
            transition()
            return {"type": "http.request", "body": chunks[1], "more_body": False}
        return {"type": "http.disconnect"}

    messages: list[dict] = []

    async def send(message):
        messages.append(message)

    dispatched = AsyncMock(return_value={"status": "ok"})
    reset = current_token_info.set(token_info)
    try:
        with patch("live_mem.tools.call_tool_direct", dispatched), patch(
            "live_mem.auth.middleware.audit_logger"
        ), patch("live_mem.auth.middleware.record_event"):
            await StaticFilesMiddleware(None)._api_tool_call(receive, send)
    finally:
        current_token_info.reset(reset)
    assert calls["count"] == 2, "the transition must happen inside the body receive"
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    return status, json.loads(messages[-1]["body"]), dispatched


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["space_delete", "space_export", "system_health", "does_not_exist"])
async def test_write_token_downgraded_during_the_body_gets_the_read_tier(tool):
    writer = _token(["read", "write"], token_hash="sha256:inflight-downgrade")
    auth_context.update_fresh_token(writer)
    status, body, dispatched = await _post_with_transition(
        writer, tool, lambda: auth_context.update_fresh_token(_token(["read"], token_hash="sha256:inflight-downgrade"))
    )
    assert status == 403
    assert body == WRITE_FLOOR_BODY
    dispatched.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["system_health", "space_list", "space_delete"])
async def test_token_revoked_during_the_body_is_refused(tool):
    writer = _token(["read", "write"], token_hash="sha256:inflight-revoke")
    auth_context.update_fresh_token(writer)
    status, body, dispatched = await _post_with_transition(
        writer, tool, lambda: auth_context.invalidate_token_in_store("sha256:inflight-revoke")
    )
    assert status == 403
    assert body == {"status": "error", "message": "Authentication required"}
    dispatched.assert_not_awaited()


@pytest.mark.asyncio
async def test_reader_rescoped_without_read_during_the_body_is_refused():
    reader = _token(["read"], token_hash="sha256:inflight-rescope")
    auth_context.update_fresh_token(reader)
    status, body, dispatched = await _post_with_transition(
        reader, "space_list", lambda: auth_context.update_fresh_token(_token([], token_hash="sha256:inflight-rescope"))
    )
    assert status == 403
    assert body == WRITE_FLOOR_BODY
    dispatched.assert_not_awaited()


@pytest.mark.asyncio
async def test_reader_promoted_during_the_body_uses_the_final_write_tier():
    reader = _token(["read"], token_hash="sha256:inflight-promote")
    auth_context.update_fresh_token(reader)
    status, _, dispatched = await _post_with_transition(
        reader, "space_delete", lambda: auth_context.update_fresh_token(_token(["read", "write"], token_hash="sha256:inflight-promote"))
    )
    assert status == 200
    dispatched.assert_awaited_once_with("space_delete", {})


@pytest.mark.asyncio
async def test_allowed_read_call_is_audited_like_write_tier_calls():
    result = await _post(_token(["read"]), {"tool": "bank_read", "arguments": {"space_id": "alpha", "filename": "a.md"}})
    assert result["status"] == 200
    entries = [json.loads(line) for line in result["audits"]]
    assert [entry["event"] for entry in entries] == ["admin_tool_call"]
    assert entries[0]["tool"] == "bank_read"
    assert entries[0]["arguments_keys"] == ["space_id", "filename"]


@pytest.mark.asyncio
async def test_read_tier_preserves_body_limit_and_json_errors():
    reader = _token(["read"])
    oversized = await _post(reader, b"x" * (1_048_576 + 1))
    assert oversized["status"] == 413
    invalid = await _post(reader, b"{not json")
    assert invalid["status"] == 400
    not_object = await _post(reader, json.dumps(["space_list"]).encode())
    assert not_object["status"] == 400
    for result in (oversized, invalid, not_object):
        result["dispatched"].assert_not_awaited()


def test_portal_read_only_tool_allowed_is_fail_closed():
    assert portal_read_only_tool_allowed({"permissions": ["read"]}, "space_list")
    assert not portal_read_only_tool_allowed(None, "space_list")
    assert not portal_read_only_tool_allowed({"permissions": "read"}, "space_list")
    assert not portal_read_only_tool_allowed({}, "space_list")
    assert not portal_read_only_tool_allowed({"permissions": ["read"]}, "space_delete")
    assert not portal_read_only_tool_allowed({"permissions": ["read"]}, b"space_list")


# ═══════════════════════════════════════════════════════════════
# Route gate: write tier unchanged
# ═══════════════════════════════════════════════════════════════


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "permissions",
    [["read", "write"], ["write"], ["read", "write", "manage"], ["manage"], ["read", "write", "manage", "admin"], ["admin"]],
)
async def test_write_tiers_keep_every_tool_and_unknown_name_on_the_existing_path(permissions):
    token = _token(permissions, name="operator")
    for name in ("space_delete", "system_health", "admin_list_tokens", "does_not_exist"):
        result = await _post(token, {"tool": name, "arguments": {}})
        assert result["status"] == 200, (permissions, name)
        result["dispatched"].assert_awaited_once_with(name, {})
        assert [json.loads(line)["tool"] for line in result["audits"]] == [name]


@pytest.mark.asyncio
async def test_bootstrap_session_keeps_the_write_tier():
    bootstrap = {
        "type": "bootstrap",
        "client_name": "bootstrap",
        "permissions": ["read", "write", "manage", "admin"],
        "allowed_resources": [],
    }
    result = await _post(bootstrap, {"tool": "admin_list_tokens", "arguments": {}})
    assert result["status"] == 200
    result["dispatched"].assert_awaited_once()


@pytest.mark.asyncio
async def test_write_tier_unknown_tool_still_reports_unknown_through_dispatch():
    """Real ``call_tool_direct`` keeps its existing unknown-tool envelope."""
    register_all_tools(MCPServer(name="portal-read-only-write"))
    token = _token(["read", "write"], name="writer")
    receive, _ = _receive_for({"tool": "does_not_exist", "arguments": {}})
    messages: list[dict] = []

    async def send(message):
        messages.append(message)

    reset = current_token_info.set(token)
    try:
        await StaticFilesMiddleware(None)._api_tool_call(receive, send)
    finally:
        current_token_info.reset(reset)
    body = json.loads(messages[-1]["body"])
    assert body == {"status": "error", "message": "Unknown tool: does_not_exist"}


# ═══════════════════════════════════════════════════════════════
# Allowlisted handlers keep their own guards and space isolation
# ═══════════════════════════════════════════════════════════════


async def _real_dispatch(token, payload):
    register_all_tools(MCPServer(name="portal-read-only-real"))
    receive, _ = _receive_for(payload)
    messages: list[dict] = []

    async def send(message):
        messages.append(message)

    reset = current_token_info.set(token)
    try:
        await StaticFilesMiddleware(None)._api_tool_call(receive, send)
    finally:
        current_token_info.reset(reset)
    status = next(m["status"] for m in messages if m["type"] == "http.response.start")
    return status, json.loads(messages[-1]["body"])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool,arguments",
    [
        ("space_info", {"space_id": "beta"}),
        ("space_rules", {"space_id": "beta"}),
        ("live_read", {"space_id": "beta"}),
        ("bank_list", {"space_id": "beta"}),
        ("bank_read", {"space_id": "beta", "filename": "activeContext.md"}),
        ("graph_status", {"space_id": "beta"}),
        ("graph_status", {"space_id": "beta", "archive": True, "include_graph": True}),
        ("long_document_list", {"space_id": "beta"}),
        ("long_ingest_list", {"space_id": "beta"}),
        ("long_pending_list", {"space_id": "beta"}),
    ],
)
async def test_allowlisted_handlers_still_refuse_unauthorized_spaces(tool, arguments):
    status, body = await _real_dispatch(_token(["read"], spaces=("alpha",)), {"tool": tool, "arguments": arguments})
    assert status == 200
    assert body["status"] == "error"
    assert body["message"] == "Access denied to space 'beta'"


class _FakeQueue:
    parallelism_model = "one_worker_per_space"

    def __init__(self):
        self.summaries = []

    async def get_space_summary(self, space_id):
        self.summaries.append(space_id)
        busy = space_id == "beta"
        return {
            "space_id": space_id,
            "running_job": {"job_id": "job-beta", "agent": "beta-agent", "status": "running"} if busy else None,
            "queued_jobs": [{"job_id": "job-beta-2"}] if busy else [],
            "queued_count": 4 if busy else 0,
            "latest_jobs": [{"job_id": "old-beta", "status": "failed"}] if busy else [],
            "lane_state": "running" if busy else "idle",
        }


class _FakeSpaces:
    def __init__(self):
        self.calls = []

    async def list_spaces(self, allowed_space_ids=None, include_counts=True):
        self.calls.append((allowed_space_ids, include_counts))
        universe = ["alpha", "beta", "gamma"]
        visible = universe if allowed_space_ids is None else [s for s in universe if s in allowed_space_ids]
        return {
            "status": "ok",
            "spaces": [{"space_id": s} for s in visible],
            "total": len(visible),
        }


@pytest.mark.asyncio
async def test_queue_totals_never_include_unauthorized_space_activity(monkeypatch):
    queue, spaces = _FakeQueue(), _FakeSpaces()
    monkeypatch.setattr("live_mem.core.consolidation_queue.get_consolidation_queue", lambda: queue)
    monkeypatch.setattr("live_mem.core.space.get_space_service", lambda: spaces)
    reader = _token(["read"], spaces=("alpha",))

    status, explicit = await _real_dispatch(
        reader, {"tool": "bank_consolidation_queues", "arguments": {"space_ids": "alpha,beta"}}
    )
    assert status == 200 and explicit["status"] == "ok"
    assert [lane["space_id"] for lane in explicit["lanes"]] == ["alpha"]
    assert explicit["running_spaces"] == 0
    assert explicit["queued_jobs"] == 0
    assert explicit["active_spaces"] == 0
    assert [d["space_id"] for d in explicit["denied_spaces"]] == ["beta"]
    assert "job-beta" not in json.dumps(explicit)
    assert queue.summaries == ["alpha"]

    status, inventory = await _real_dispatch(
        reader, {"tool": "bank_consolidation_queues", "arguments": {"space_ids": ""}}
    )
    assert status == 200 and inventory["status"] == "ok"
    assert [lane["space_id"] for lane in inventory["lanes"]] == ["alpha"]
    assert spaces.calls[-1] == (["alpha"], True)
    serialized = json.dumps(inventory)
    assert "beta" not in serialized and "gamma" not in serialized


@pytest.mark.asyncio
async def test_space_list_names_and_totals_are_limited_to_the_reader(monkeypatch):
    spaces = _FakeSpaces()
    monkeypatch.setattr("live_mem.core.space.get_space_service", lambda: spaces)
    status, body = await _real_dispatch(
        _token(["read"], spaces=("alpha",)),
        {"tool": "space_list", "arguments": {"include_counts": False}},
    )
    assert status == 200
    assert body["total"] == 1
    assert [s["space_id"] for s in body["spaces"]] == ["alpha"]
    assert spaces.calls == [(["alpha"], False)]


@pytest.mark.asyncio
async def test_paginated_space_list_dispatch_keeps_hidden_names_counts_and_owners_private(monkeypatch):
    from types import SimpleNamespace
    from live_mem.core.core_catalog import CatalogPage, CatalogSpace
    from live_mem.core.operational_observers import LongView

    # The paginated path now reads the reconciled catalog rather than S3.
    # Include a hidden row and prove authorization is applied before even
    # requesting its LONG observation or queue lane.
    rows = tuple(CatalogSpace(sid, 'incarnation', 'revision', {'owner': owner},
                              123, 456, 789, 1011, 'fresh', None)
                 for sid, owner in [('beta', 'secret'), ('alpha', 'visible')])
    catalog = SimpleNamespace(
        runtime=SimpleNamespace(reconciliation_token='revision', status=SimpleNamespace(state='ready')),
        _healthy=True, lifecycle_epochs={}, metadata_epochs={}, lifecycle_active={},
        query=AsyncMock(return_value=CatalogPage(rows, True, '', None)),
    )
    storage = AsyncMock()
    observed = AsyncMock(return_value=(LongView('unknown', None, None, 'unknown', None), None))
    queue = SimpleNamespace(get_space_summary=AsyncMock(return_value={
        'space_id': 'alpha', 'lane_state': 'idle', 'queued_count': 0, 'latest_jobs': [],
    }))
    monkeypatch.setattr('live_mem.core.core_catalog.get_core_catalog', lambda: catalog)
    monkeypatch.setattr('live_mem.core.space.get_storage', lambda: storage)
    monkeypatch.setattr('live_mem.core.operational_observers.observed', observed)
    monkeypatch.setattr('live_mem.core.consolidation_queue.peek_consolidation_queue', lambda: queue)
    status, body = await _real_dispatch(
        _token(['read'], spaces=('alpha',)),
        {'tool': 'space_list', 'arguments': {'limit': 1, 'include_counts': False}},
    )
    assert status == 200 and body['status'] == 'ok'
    assert body['total'] == 1 and body['next_cursor'] is None
    assert [s['space_id'] for s in body['spaces']] == ['alpha']
    # #2810: a visible common row carries its "created by"; a hidden row's never leaks.
    assert 'owner_options' not in body and 'owner' not in body['spaces'][0]
    assert body['spaces'][0]['created_by'] == {'source': 'legacy_owner', 'kind': None, 'id': None, 'name': 'visible'}
    assert 'beta' not in json.dumps(body) and 'secret' not in json.dumps(body)
    assert 'live_notes_count' not in body['spaces'][0] and 'bank_files_count' not in body['spaces'][0]
    observed.assert_awaited_once_with('alpha')
    queue.get_space_summary.assert_awaited_once_with('alpha')
    storage.get_json.assert_not_awaited()
    storage.list_objects.assert_not_awaited()


@pytest.mark.asyncio
async def test_synthesis_projection_admission_is_argument_specific_and_still_scoped():
    reader = _token(["read"], spaces=("alpha",))
    for arguments in ({}, {"synthesis_only": False}, {"synthesis_only": "true"}, {"synthesis_only": 1}):
        response = await _post(reader, {"tool": "space_summary", "arguments": {"space_id": "alpha", **arguments}})
        assert response["status"] == 403
        response["dispatched"].assert_not_awaited()
    from live_mem.core.space import SpaceService
    with patch.object(SpaceService, "get_summary", AsyncMock(return_value={"status": "ok", "space_id": "alpha", "synthesis_only": True, "synthesis": "Brief"})) as summary:
        status, body = await _real_dispatch(reader, {"tool": "space_summary", "arguments": {"space_id": "alpha", "synthesis_only": True}})
        assert status == 200 and body["synthesis"] == "Brief"
        summary.assert_awaited_once_with("alpha", synthesis_only=True)
        summary.reset_mock()
        status, body = await _real_dispatch(reader, {"tool": "space_summary", "arguments": {"space_id": "beta", "synthesis_only": True}})
        assert status == 200 and body["message"] == "Access denied to space 'beta'"
        summary.assert_not_awaited()
