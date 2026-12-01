# -*- coding: utf-8 -*-
"""
Tests for issue #20 — asynchronous in-memory consolidation queue.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from unittest.mock import AsyncMock, patch

import pytest
from mcp.server.mcpserver import MCPServer

from live_mem.auth.context import current_token_info
from live_mem.core.consolidation_queue import (
    ConsolidationQueueService,
    QUEUE_GUARANTEE,
    reset_consolidation_queue_for_tests,
)
from live_mem.core.consolidator import ConsolidatorService
from live_mem.tools.bank import register as register_bank_tools
from tests.test_write_sink import WriteSinkFakeStorage


class _NonHiveStorageGate:
    """Context manager pointing the two get_storage seams the P3-7 route-first
    gate touches at one empty offline fake.

    bank_consolidate now resolves the per-space WriteSink route BEFORE enqueue
    (fail-closed-routing gate). An empty store has no _hivemind/ state, so
    resolve_write_route -> DIRECT_LOCAL and the enqueue proceeds exactly as
    before. The gate reads storage via (a) live_mem.core.engines.get_storage
    (the registry's _storage_dep, for the route check) and, for DIRECT_LOCAL with
    no DI-injected storage, builds DirectLocalWriteSink() which resolves
    (b) live_mem.core.write_sink.get_storage. Both must be patched to keep the
    check deterministic and offline (no boto3)."""

    def __init__(self) -> None:
        self.fake = WriteSinkFakeStorage()
        self._patches = [
            patch("live_mem.core.engines.get_storage", return_value=self.fake),
            patch("live_mem.core.write_sink.get_storage", return_value=self.fake),
        ]

    def __enter__(self) -> "_NonHiveStorageGate":
        for p in self._patches:
            p.start()
        return self

    def __exit__(self, *exc) -> bool:
        for p in reversed(self._patches):
            p.stop()
        return False


class FakeConsolidator:
    def __init__(self):
        self.calls = []
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def consolidate(
        self,
        space_id: str,
        agent: str = "",
        enforce_cooldown: bool = True,
        progress_callback=None,
    ) -> dict:
        self.calls.append(
            {
                "space_id": space_id,
                "agent": agent,
                "enforce_cooldown": enforce_cooldown,
            }
        )
        self.started.set()
        if progress_callback:
            await progress_callback(
                {
                    "phase": "batch_running",
                    "batch_size": 2,
                    "notes_total": 4,
                    "notes_done": 2,
                    "batches_total": 2,
                    "batches_done": 1,
                    "current_batch": 2,
                }
            )
        await self.release.wait()
        return {
            "status": "ok",
            "space_id": space_id,
            "notes_processed": 1,
            "batch_size": 2,
            "batches_total": 2,
            "batches_completed": 2,
        }


def _token(name: str, permissions: list[str]) -> dict:
    return {
        "client_name": name,
        "permissions": permissions,
        "allowed_resources": ["project"],
    }


def _bank_tool(name: str):
    mcp = MCPServer(name="test")
    register_bank_tools(mcp)
    tool = mcp._tool_manager._tools[name]
    for attr in ("fn", "func", "handler", "_fn", "run", "callback"):
        fn = getattr(tool, attr, None)
        if callable(fn):
            return fn
    raise AssertionError(f"Tool {name} has no callable")


def test_bank_consolidate_schema_distinguishes_null_default_from_blank_global():
    mcp = MCPServer(name="schema")
    register_bank_tools(mcp)
    agent_schema = mcp._tool_manager._tools["bank_consolidate"].parameters[
        "properties"
    ]["agent"]

    assert agent_schema["default"] is None
    assert {variant["type"] for variant in agent_schema["anyOf"]} == {
        "string",
        "null",
    }
    assert "explicit empty string" in agent_schema["description"]


def _assert_no_auto_polling_contract(payload: dict) -> None:
    assert payload["next_action"] == "return_to_user_without_polling"
    assert payload["polling"]["recommended"] is False
    assert payload["polling"]["mode"] == "manual_only"
    assert payload["polling"]["status_tool"] == "bank_consolidation_status"


def test_queue_selector_keeps_local_mode_and_refuses_runtime_replacement(monkeypatch):
    from types import SimpleNamespace
    from live_mem.core import auth_runtime, consolidation_queue
    runtime = SimpleNamespace(authority=object())
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    settings = SimpleNamespace(hivemind_auth='off')
    monkeypatch.setattr(consolidation_queue, 'get_settings', lambda: settings)
    queue = consolidation_queue.get_consolidation_queue()
    assert isinstance(queue, ConsolidationQueueService)
    settings.hivemind_auth = 'on'
    with pytest.raises(RuntimeError, match='^consolidation_queue_runtime_changed$'):
        consolidation_queue.get_consolidation_queue()


@pytest.mark.asyncio
async def test_deferred_consumer_selects_store_after_runtime_start(monkeypatch):
    from types import SimpleNamespace
    from live_mem.core import auth_runtime, consolidation_queue
    from live_mem.core.durable_queue import DurableConsolidationQueue
    current = [None]
    settings = SimpleNamespace(hivemind_auth='on')
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: current[0])
    monkeypatch.setattr(consolidation_queue, 'get_settings', lambda: settings)
    view = consolidation_queue.DeferredConsolidationQueue()
    assert consolidation_queue.peek_consolidation_queue() is None
    current[0] = SimpleNamespace(authority=object())
    lock = view.space_admission_lock('team')
    queue = consolidation_queue.peek_consolidation_queue()
    assert isinstance(queue, DurableConsolidationQueue)
    assert lock is queue.space_admission_lock('team')
    queue.get_space_readiness_summary = AsyncMock(return_value={'running_job_id': '', 'queued_count': 0})
    assert await view.get_space_readiness_summary('team') == {'running_job_id': '', 'queued_count': 0}
    queue.get_space_readiness_summary.assert_awaited_once_with('team')
    original_runtime = current[0]
    current[0] = None
    with pytest.raises(RuntimeError, match='^consolidation_queue_runtime_changed$'):
        view.space_admission_lock('team')
    current[0], settings.hivemind_auth = original_runtime, 'off'
    with pytest.raises(RuntimeError, match='^consolidation_queue_runtime_changed$'):
        view.space_admission_lock('team')
    settings.hivemind_auth = 'on'
    current[0] = SimpleNamespace(authority=object())
    with pytest.raises(RuntimeError, match='^consolidation_queue_runtime_changed$'):
        view.space_admission_lock('team')
    assert consolidation_queue.peek_consolidation_queue() is queue


@pytest.mark.asyncio
async def test_runtime_change_refuses_without_abandoning_local_jobs(monkeypatch):
    from types import SimpleNamespace
    from live_mem.core import auth_runtime, consolidation_queue
    runtime = [None]
    settings = SimpleNamespace(hivemind_auth='off', consolidation_batch_size=5)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime[0])
    monkeypatch.setattr(consolidation_queue, 'get_settings', lambda: settings)
    fake = FakeConsolidator()
    monkeypatch.setattr(consolidation_queue, 'get_consolidator', lambda: fake)
    queue = consolidation_queue.get_consolidation_queue()
    first = await queue.enqueue('project', 'agent-a', 'agent-a')
    second = await queue.enqueue('project', 'agent-b', 'agent-b')
    try:
        await asyncio.wait_for(fake.started.wait(), timeout=1)
        assert (await queue.get_job(first['job_id']))['status'] == 'running'
        assert (await queue.get_job(second['job_id']))['status'] == 'queued'
        runtime[0], settings.hivemind_auth = SimpleNamespace(authority=object()), 'on'
        view = consolidation_queue.DeferredConsolidationQueue()
        with pytest.raises(RuntimeError, match='^consolidation_queue_runtime_changed$'):
            view.space_admission_lock('project')
        assert consolidation_queue.peek_consolidation_queue() is queue
        assert (await queue.get_job(first['job_id']))['status'] == 'running'
        assert (await queue.get_job(second['job_id']))['status'] == 'queued'
    finally:
        runtime[0], settings.hivemind_auth = None, 'off'
        fake.release.set()
        await asyncio.wait_for(queue.close(), timeout=3)
    assert (await queue.get_job(first['job_id']))['status'] == 'succeeded'
    assert (await queue.get_job(second['job_id']))['status'] == 'succeeded'
    assert len(fake.calls) == 2


@pytest.fixture(autouse=True)
def reset_queue(monkeypatch):
    # These tests isolate the consolidation FIFO; the real automatic follow-up
    # and lock ownership are exercised in test_mid_automation.py.
    monkeypatch.setattr('live_mem.core.mid_automation.compact_after_consolidation',
                        AsyncMock(return_value={'status': 'not_needed'}))
    reset_consolidation_queue_for_tests()
    yield
    reset_consolidation_queue_for_tests()


@pytest.mark.asyncio
async def test_enqueue_first_job_returns_running_and_processes_without_cooldown():
    fake = FakeConsolidator()
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=fake,
    ):
        result = await queue.enqueue("project", "agent-a", "agent-a")
        assert result["status"] == "running"
        assert result["queue_position"] == 1
        assert result["guarantee"] == QUEUE_GUARANTEE
        _assert_no_auto_polling_contract(result)

        await asyncio.wait_for(fake.started.wait(), timeout=1)
        fake.release.set()
        for _ in range(20):
            status = await queue.get_job(result["job_id"])
            if status["status"] == "succeeded":
                break
            await asyncio.sleep(0.01)

    assert status["status"] == "succeeded"
    assert status["scope"] == "agent"
    assert status["scope_label"] == "Agent: agent-a"
    assert status["progress"]["batch_size"] == 2
    assert status["progress"]["batches_done"] == 2
    assert fake.calls == [
        {
            "space_id": "project",
            "agent": "agent-a",
            "enforce_cooldown": False,
        }
    ]


@pytest.mark.asyncio
async def test_same_space_second_request_is_queued_not_conflict_and_fifo():
    fake = FakeConsolidator()
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=fake,
    ):
        first = await queue.enqueue("project", "agent-a", "agent-a")
        await asyncio.wait_for(fake.started.wait(), timeout=1)
        second = await queue.enqueue("project", "agent-b", "agent-b")

        assert first["status"] == "running"
        assert second["status"] == "queued"
        assert second["queue_position"] == 2
        _assert_no_auto_polling_contract(first)
        _assert_no_auto_polling_contract(second)

        fake.release.set()
        await asyncio.sleep(0.05)
        first_status = await queue.get_job(first["job_id"])
        second_status = await queue.get_job(second["job_id"])

    assert first_status["status"] == "succeeded"
    assert second_status["status"] == "succeeded"
    assert [call["agent"] for call in fake.calls] == ["agent-a", "agent-b"]


@pytest.mark.asyncio
async def test_different_spaces_start_independently():
    calls = []
    release = asyncio.Event()

    class ParallelFake:
        async def consolidate(
            self, space_id, agent="", enforce_cooldown=True, progress_callback=None
        ):
            calls.append(space_id)
            await release.wait()
            return {"status": "ok", "space_id": space_id}

    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=ParallelFake(),
    ):
        await queue.enqueue("space-a", "agent-a", "agent-a")
        await queue.enqueue("space-b", "agent-b", "agent-b")

        for _ in range(20):
            if set(calls) == {"space-a", "space-b"}:
                break
            await asyncio.sleep(0.01)
        release.set()
        await asyncio.sleep(0)

    assert set(calls) == {"space-a", "space-b"}


@pytest.mark.asyncio
async def test_space_summary_exposes_lane_model_and_queued_jobs():
    fake = FakeConsolidator()
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=fake,
    ):
        first = await queue.enqueue("project", "", "maintainer")
        await asyncio.wait_for(fake.started.wait(), timeout=1)
        second = await queue.enqueue("project", "agent-a", "agent-a")
        summary = await queue.get_space_summary("project")
        fake.release.set()

    assert summary["space_id"] == "project"
    assert summary["lane_state"] == "running"
    assert summary["parallelism_model"] == "one_worker_per_space"
    assert summary["running_job"]["job_id"] == first["job_id"]
    assert summary["running_job"]["scope"] == "all_agents"
    assert summary["queued_count"] == 1
    assert summary["queued_jobs"][0]["job_id"] == second["job_id"]
    assert summary["queued_jobs"][0]["scope_label"] == "Agent: agent-a"


@pytest.mark.asyncio
async def test_pending_same_agent_job_is_coalesced():
    fake = FakeConsolidator()
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=fake,
    ):
        await queue.enqueue("project", "agent-a", "agent-a")
        await asyncio.wait_for(fake.started.wait(), timeout=1)

        second = await queue.enqueue("project", "agent-a", "agent-a")
        third = await queue.enqueue("project", "agent-a", "agent-a")

        fake.release.set()
        for _ in range(20):
            second_status = await queue.get_job(second["job_id"])
            if second_status["status"] == "succeeded":
                break
            await asyncio.sleep(0.01)

    assert second["status"] == "queued"
    assert third["job_id"] == second["job_id"]
    assert second_status["status"] == "succeeded"


@pytest.mark.asyncio
async def test_failed_job_status_exposes_error():
    class FailingConsolidator:
        async def consolidate(
            self, space_id, agent="", enforce_cooldown=True, progress_callback=None
        ):
            return {"status": "error", "message": "LLM unavailable"}

    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=FailingConsolidator(),
    ):
        result = await queue.enqueue("project", "agent-a", "agent-a")
        for _ in range(20):
            status = await queue.get_job(result["job_id"])
            if status["status"] == "failed":
                break
            await asyncio.sleep(0.01)

    assert status["status"] == "failed"
    assert status["error"] == "LLM unavailable"
    assert status["result"]["status"] == "error"


@pytest.mark.asyncio
async def test_failed_job_status_projects_normal_target_diagnostics() -> None:
    secret = "NORMAL_QUEUE_SECRET_MUST_NOT_LEAK"
    reason_secret = "normal_queue_secret_must_not_leak"

    class FailingConsolidator:
        async def consolidate(
            self, space_id, agent="", enforce_cooldown=True, progress_callback=None
        ):
            return {
                "status": "error",
                "message": "Consolidation refused",
                "operation_failures": [
                    {
                        "reason": "ambiguous_or_missing_normal_target",
                        "file_index": 1,
                        "operation_index": 0,
                        "filename": "progress.md",
                        "target_resolution": "missing",
                        "target_match_count": 0,
                        "target_heading_sha256": "b" * 64,
                        "heading": secret,
                        "completion": secret,
                    },
                    {"reason": "normal_persistence_failure", "secret": secret},
                    {"reason": reason_secret},
                ],
            }

    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=FailingConsolidator(),
    ):
        result = await queue.enqueue("project", "agent-a", "agent-a")
        for _ in range(20):
            status = await queue.get_job(result["job_id"])
            if status["status"] == "failed":
                break
            await asyncio.sleep(0.01)

    assert status["result"]["operation_failures"] == [
        {
            "reason": "ambiguous_or_missing_normal_target",
            "file_index": 1,
            "operation_index": 0,
            "filename": "progress.md",
            "target_resolution": "missing",
            "target_match_count": 0,
            "target_heading_sha256": "b" * 64,
        },
        {"reason": "normal_persistence_failure"},
    ]
    assert secret not in repr(status)
    assert reason_secret not in repr(status)


@pytest.mark.asyncio
async def test_bank_consolidate_rejects_read_token_before_enqueue():
    tok = current_token_info.set(_token("reader", ["read"]))
    try:
        with patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.enqueue",
            new=AsyncMock(),
        ) as enqueue:
            result = await _bank_tool("bank_consolidate")(space_id="project")
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "error"
    assert "write" in result["message"]
    enqueue.assert_not_called()


@pytest.mark.asyncio
async def test_write_token_auto_scopes_omitted_agent_to_caller():
    tok = current_token_info.set(_token("alice", ["read", "write"]))
    try:
        with _NonHiveStorageGate(), patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.enqueue",
            new=AsyncMock(return_value={"status": "running", "job_id": "j1"}),
        ) as enqueue:
            result = await _bank_tool("bank_consolidate")(space_id="project")
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "running"
    # The route-first gate (DIRECT_LOCAL) does NOT change the enqueue call: same
    # kwargs as before P3-7.
    enqueue.assert_awaited_once_with(
        space_id="project",
        agent="alice",
        requested_by="alice",
    )


@pytest.mark.asyncio
async def test_write_token_with_empty_identity_fails_closed_before_enqueue():
    tok = current_token_info.set(_token("", ["read", "write"]))
    try:
        with patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.enqueue",
            new=AsyncMock(),
        ) as enqueue:
            result = await _bank_tool("bank_consolidate")(space_id="project")
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "error"
    assert "client_name" in result["message"]
    enqueue.assert_not_called()


@pytest.mark.asyncio
async def test_write_token_explicit_self_scope_is_allowed():
    tok = current_token_info.set(_token("alice", ["read", "write"]))
    try:
        with _NonHiveStorageGate(), patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.enqueue",
            new=AsyncMock(return_value={"status": "running", "job_id": "j1"}),
        ) as enqueue:
            result = await _bank_tool("bank_consolidate")(
                space_id="project",
                agent="alice",
            )
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "running"
    enqueue.assert_awaited_once_with(
        space_id="project",
        agent="alice",
        requested_by="alice",
    )


@pytest.mark.asyncio
async def test_write_token_cannot_enqueue_other_agent_scope():
    tok = current_token_info.set(_token("alice", ["read", "write"]))
    try:
        result = await _bank_tool("bank_consolidate")(
            space_id="project",
            agent="bob",
        )
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "error"
    assert "manage" in result["message"]


@pytest.mark.asyncio
async def test_write_token_cannot_enqueue_explicit_global_scope():
    tok = current_token_info.set(_token("alice", ["read", "write"]))
    try:
        with patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.enqueue",
            new=AsyncMock(),
        ) as enqueue:
            result = await _bank_tool("bank_consolidate")(
                space_id="project",
                agent="",
            )
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "error"
    assert "manage" in result["message"]
    enqueue.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "permissions",
    [
        ["read", "write", "manage"],
        ["read", "write", "manage", "admin"],
    ],
    ids=["manage", "admin"],
)
async def test_privileged_token_omitted_agent_still_scopes_to_caller(permissions):
    tok = current_token_info.set(_token("maintainer", permissions))
    try:
        with _NonHiveStorageGate(), patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.enqueue",
            new=AsyncMock(return_value={"status": "running", "job_id": "j1"}),
        ) as enqueue:
            result = await _bank_tool("bank_consolidate")(space_id="project")
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "running"
    enqueue.assert_awaited_once_with(
        space_id="project",
        agent="maintainer",
        requested_by="maintainer",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "permissions",
    [
        ["read", "write", "manage"],
        ["read", "write", "manage", "admin"],
    ],
    ids=["manage", "admin"],
)
async def test_privileged_token_explicit_blank_agent_enqueues_global_scope(permissions):
    tok = current_token_info.set(_token("maintainer", permissions))
    try:
        with _NonHiveStorageGate(), patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.enqueue",
            new=AsyncMock(return_value={"status": "running", "job_id": "j1"}),
        ) as enqueue:
            result = await _bank_tool("bank_consolidate")(
                space_id="project",
                agent="",
            )
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "running"
    enqueue.assert_awaited_once_with(
        space_id="project",
        agent="",
        requested_by="maintainer",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "permissions",
    [
        ["read", "write", "manage"],
        ["read", "write", "manage", "admin"],
    ],
    ids=["manage", "admin"],
)
async def test_privileged_token_explicit_other_agent_enqueues_that_scope(permissions):
    tok = current_token_info.set(_token("maintainer", permissions))
    try:
        with _NonHiveStorageGate(), patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.enqueue",
            new=AsyncMock(return_value={"status": "running", "job_id": "j1"}),
        ) as enqueue:
            result = await _bank_tool("bank_consolidate")(
                space_id="project",
                agent="alice",
            )
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "running"
    enqueue.assert_awaited_once_with(
        space_id="project",
        agent="alice",
        requested_by="maintainer",
    )


@pytest.mark.asyncio
async def test_bank_consolidation_status_requires_space_read_access():
    tok = current_token_info.set(_token("reader", ["read"]))
    try:
        with patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.get_job",
            new=AsyncMock(
                return_value={
                    "status": "queued",
                    "job_id": "consol_1",
                    "space_id": "other-space",
                }
            ),
        ):
            result = await _bank_tool("bank_consolidation_status")(job_id="consol_1")
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "error"
    assert "Access denied" in result["message"]


@pytest.mark.asyncio
async def test_bank_consolidation_queues_returns_accessible_lane_summaries():
    tok = current_token_info.set(_token("reader", ["read"]))
    try:
        with patch(
            "live_mem.core.consolidation_queue.ConsolidationQueueService.get_space_summary",
            new=AsyncMock(
                return_value={
                    "space_id": "project",
                    "lane_state": "idle",
                    "parallelism_model": "one_worker_per_space",
                    "running_job": None,
                    "queued_count": 0,
                    "queued_jobs": [],
                    "latest_jobs": [],
                    "service_config": {"batch_size": 5},
                }
            ),
        ) as summary:
            result = await _bank_tool("bank_consolidation_queues")(
                space_ids="project,other-space"
            )
    finally:
        current_token_info.reset(tok)

    assert result["status"] == "ok"
    assert result["total_spaces"] == 1
    assert result["lanes"][0]["space_id"] == "project"
    assert result["parallelism_model"] == "one_worker_per_space"
    assert result["denied_spaces"][0]["space_id"] == "other-space"
    summary.assert_awaited_once_with("project")


# ─────────────────────────────────────────────────────────────
# P12-1 — Terminal queue status and progress phase honesty
# ─────────────────────────────────────────────────────────────


class _OutcomeConsolidator:
    """Returns (or raises) a fixed consolidation outcome."""

    def __init__(self, result=None, error=None):
        self._result = result
        self._error = error

    async def consolidate(
        self, space_id, agent="", enforce_cooldown=True, progress_callback=None
    ):
        if progress_callback:
            await progress_callback(
                {
                    "phase": "batch_running",
                    "batch_size": 1,
                    "notes_total": 2,
                    "notes_done": 1,
                    "batches_total": 2,
                    "batches_done": 1,
                    "current_batch": 2,
                }
            )
        if self._error is not None:
            raise self._error
        return dict(self._result)


async def _terminal_status(queue, job_id, expected):
    for _ in range(50):
        status = await queue.get_job(job_id)
        if status["status"] == expected:
            return status
        await asyncio.sleep(0.01)
    raise AssertionError(
        f"job {job_id} never reached {expected}: {status['status']}"
    )


@pytest.mark.asyncio
async def test_worker_rechecks_route_before_consolidator_input_collection() -> None:
    """A queued job cannot inherit a stale enqueue-time DirectLocal verdict."""

    service = object.__new__(ConsolidatorService)
    # Keep this narrow worker test independent of the class-level fallback and
    # explicitly pass the production provider-presence guard.
    service._chat_profile = object()
    service._collect_inputs = AsyncMock()
    route_calls: list[str] = []

    class RefusingRegistry:
        async def resolve_sink(self, space_id: str):
            route_calls.append(space_id)
            raise RuntimeError("space transitioned away from DirectLocal")

    queue = ConsolidationQueueService()
    with (
        patch(
            "live_mem.core.consolidation_queue.get_consolidator",
            return_value=service,
        ),
        patch(
            "live_mem.core.engines.get_engine_registry",
            return_value=RefusingRegistry(),
        ),
    ):
        accepted = await queue.enqueue("space-a", "agent-a", "agent-a")
        status = await _terminal_status(queue, accepted["job_id"], "failed")

    assert route_calls == ["space-a"]
    service._collect_inputs.assert_not_awaited()
    assert status["result"]["failure_reason"] == "consolidation_crashed"


@pytest.mark.asyncio
async def test_partial_result_marks_job_failed_with_terminal_failed_phase():
    consolidator = _OutcomeConsolidator(
        result={
            "status": "partial",
            "message": "Consolidation partielle",
            "failure_reason": "batch_llm_failed",
            "failed_batch": 2,
            "notes_processed": 1,
            "batch_size": 1,
            "batches_total": 2,
            "batches_completed": 1,
        }
    )
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        accepted = await queue.enqueue("project", "agent-a", "agent-a")
        status = await _terminal_status(queue, accepted["job_id"], "failed")

    assert status["status"] == "failed"
    assert status["progress"]["phase"] == "failed"
    assert status["result"]["status"] == "partial"
    assert status["result"]["failed_batch"] == 2
    assert status["result"]["failure_reason"] == "batch_llm_failed"


@pytest.mark.asyncio
async def test_error_result_marks_job_failed_with_terminal_failed_phase():
    consolidator = _OutcomeConsolidator(
        result={
            "status": "error",
            "message": "La consolidation a échoué avant toute écriture durable",
            "failure_reason": "batch_llm_failed",
            "failed_batch": 1,
            "notes_processed": 0,
            "batch_size": 1,
            "batches_total": 2,
            "batches_completed": 0,
        }
    )
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        accepted = await queue.enqueue("project", "agent-a", "agent-a")
        status = await _terminal_status(queue, accepted["job_id"], "failed")

    assert status["status"] == "failed"
    assert status["progress"]["phase"] == "failed"
    assert status["result"]["failed_batch"] == 1
    # CONS-1: an engine result that names no stop cause gets none.
    assert "diagnostic" not in status




@pytest.mark.asyncio
async def test_ok_result_keeps_terminal_done_phase():
    consolidator = _OutcomeConsolidator(
        result={
            "status": "ok",
            "notes_processed": 2,
            "batch_size": 1,
            "batches_total": 2,
            "batches_completed": 2,
        }
    )
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        accepted = await queue.enqueue("project", "agent-a", "agent-a")
        status = await _terminal_status(queue, accepted["job_id"], "succeeded")

    assert status["status"] == "succeeded"
    assert status["progress"]["phase"] == "done"
    assert "diagnostic" not in status


# Search: the terminal-phase cases around this one relay an engine result or a
# crash. None observes the closed stop cause the in-process queue now exposes at
# the same place as the durable queue (CONS-1): only its closed form, or nothing.
@pytest.mark.asyncio
@pytest.mark.parametrize("outcome, expected", [
    ({"result": {"status": "error", "message": "private provider text", "failure_reason": "batch_llm_failed",
                 "diagnostic": {"cause": "model_truncated", "category": "permanent", "phase": "generation",
                                "attempts": {"generation": 2, "correction": 1, "transient_retry": 0}}}},
     {"cause": "model_truncated", "category": "unknown", "phase": "generation",
      "attempts": {"generation": 2, "correction": 1, "transient_retry": 0}}),
    ({"result": {"status": "error", "message": "stopped", "failure_reason": "batch_llm_failed",
                 "diagnostic": {"cause": "private provider text", "phase": "generation"}}}, None),
    ({"result": {"status": "error", "message": "stopped", "diagnostic": "private provider text"}}, None),
    ({"error": "control_capacity"}, {"cause": "write_capacity_exceeded", "category": "unknown", "phase": "unknown"}),
    ({"error": "control_capacity", "phase": "collection"},
     {"cause": "capacity_exceeded", "category": "permanent", "phase": "collection"}),
    ({"error": "control_authority", "phase": "admission"},
     {"cause": "authority_refused", "category": "unknown", "phase": "admission"}),
])
async def test_job_status_relays_only_the_closed_stop_cause(outcome, expected):
    from live_mem.core.control_errors import ControlError
    from live_mem.core.stop_diagnostics import tag_phase

    if "error" in outcome:
        error = ControlError(outcome["error"])
        consolidator = _OutcomeConsolidator(error=tag_phase(error, outcome["phase"]) if "phase" in outcome else error)
    else:
        consolidator = _OutcomeConsolidator(result=outcome["result"])
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        accepted = await queue.enqueue("project", "agent-a", "agent-a")
        status = await _terminal_status(queue, accepted["job_id"], "failed")

    assert status["status"] == "failed" and status["progress"]["phase"] == "failed"
    assert status.get("diagnostic") == expected
    if "error" in outcome:
        # The crash keeps its generic message and stable reason; no exception text.
        assert status["result"]["failure_reason"] == "consolidation_crashed"
        assert status["result"].get("diagnostic") == expected
        assert outcome["error"] not in json.dumps(status)
    elif expected is None:
        assert "private provider text" not in json.dumps({k: v for k, v in status.items() if k != "result"})


@pytest.mark.asyncio
async def test_worker_crash_marks_job_failed_with_terminal_failed_phase():
    # The injected detail mimics provider/storage diagnostics that must
    # NEVER reach a read-authorized client through bank_consolidation_status.
    secret_detail = (
        "boto3 EndpointConnectionError https://sk-SECRET:token@s3.internal:9000"
    )
    consolidator = _OutcomeConsolidator(error=RuntimeError(secret_detail))
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        accepted = await queue.enqueue("project", "agent-a", "agent-a")
        status = await _terminal_status(queue, accepted["job_id"], "failed")

    assert status["status"] == "failed"
    assert status["progress"]["phase"] == "failed"
    assert status["result"]["status"] == "error"
    # Raw exception text stays server-side. The client
    # payload carries only a generic message and a stable failure reason.
    import json as _json

    assert "sk-SECRET" not in _json.dumps(status)
    assert "s3.internal" not in _json.dumps(status)
    assert status["result"]["failure_reason"] == "consolidation_crashed"
    assert "server logs" in status["error"]
    # CONS-1: an arbitrary exception is not a fixed-code refusal: no cause.
    assert "diagnostic" not in status and "diagnostic" not in status["result"]


@pytest.mark.asyncio
async def test_job_cancellation_marks_job_terminal_and_runs_queued_sibling():
    # No compaction runs inside a consolidation, so a job-level
    # cancellation carries no rollback diagnostics to relay.
    cancelled = asyncio.CancelledError()

    class CancelThenSucceedConsolidator:
        def __init__(self):
            self.calls = []
            self.first_started = asyncio.Event()
            self.release_first = asyncio.Event()

        async def consolidate(
            self, space_id, agent="", enforce_cooldown=True, progress_callback=None
        ):
            self.calls.append(agent)
            if len(self.calls) == 1:
                self.first_started.set()
                await self.release_first.wait()
                raise cancelled
            return {"status": "ok", "space_id": space_id, "notes_processed": 1}

    consolidator = CancelThenSucceedConsolidator()
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        cancelled_job = await queue.enqueue("project", "agent-a", "agent-a")
        await asyncio.wait_for(consolidator.first_started.wait(), timeout=1)
        sibling = await queue.enqueue("project", "agent-b", "agent-b")
        assert sibling["status"] == "queued"

        consolidator.release_first.set()
        status = await _terminal_status(queue, cancelled_job["job_id"], "failed")
        sibling_status = await _terminal_status(queue, sibling["job_id"], "succeeded")

    assert status["status"] == "failed"
    assert status["progress"]["phase"] == "failed"
    assert status["result"] == {
        "status": "partial",
        "message": (
            "Consolidation was cancelled; bank recovery may be incomplete. "
            "Check the server logs before retrying."
        ),
        "failure_reason": "consolidation_cancelled",
    }
    assert sibling_status["status"] == "succeeded"
    assert consolidator.calls == ["agent-a", "agent-b"]


@pytest.mark.asyncio
async def test_worker_task_cancellation_propagates_and_drains_queued_sibling():
    consolidator = FakeConsolidator()
    queue = ConsolidationQueueService()

    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        accepted = await queue.enqueue("project", "agent-a", "agent-a")
        await asyncio.wait_for(consolidator.started.wait(), timeout=1)
        sibling = await queue.enqueue("project", "agent-b", "agent-b")
        worker = queue._workers["project"]
        worker.cancel()
        with pytest.raises(asyncio.CancelledError):
            await worker
        status = await queue.get_job(accepted["job_id"])
        consolidator.release.set()
        sibling_status = await _terminal_status(queue, sibling["job_id"], "succeeded")

    assert status["status"] == "failed"
    assert status["progress"]["phase"] == "failed"
    assert status["result"]["failure_reason"] == "consolidation_cancelled"
    assert sibling_status["status"] == "succeeded"
    assert len(consolidator.calls) == 2


@pytest.mark.asyncio
async def test_terminal_progress_keeps_notes_total_when_nothing_was_processed():
    """A run stopped at its first batch processed 0 notes out of N.

    The queue must not overwrite ``notes_total`` with ``notes_processed``,
    otherwise the console would read "0/0" and show "nothing to consolidate"
    for a failure that left every note waiting.
    """
    consolidator = _OutcomeConsolidator(
        result={
            "status": "error",
            "message": "Consolidation stopped at batch 1/2 (batch_llm_failed)",
            "failure_reason": "batch_llm_failed",
            "failed_batch": 1,
            "notes_total": 4,
            "notes_processed": 0,
            "notes_discarded_count": 0,
            "notes_deleted": 0,
            "notes_remaining": 4,
            "batch_size": 2,
            "batches_total": 2,
            "batches_completed": 0,
        }
    )
    queue = ConsolidationQueueService()
    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        accepted = await queue.enqueue("project", "agent-a", "agent-a")
        status = await _terminal_status(queue, accepted["job_id"], "failed")
    assert status["progress"]["notes_total"] == 4
    assert status["progress"]["notes_done"] == 0
    assert status["result"]["notes_total"] == 4
    assert status["result"]["notes_remaining"] == 4


@pytest.mark.asyncio
async def test_job_status_projects_the_bank_size_advisory_as_is():
    """A consolidation result carries no compaction envelope any more;
    the queue relays the server-owned size advisory untouched."""
    consolidator = _OutcomeConsolidator(
        result={
            "status": "ok",
            "notes_total": 2,
            "notes_processed": 2,
            "bank_size_advisory": [
                {"filename": "progress.md", "utf8_bytes": 42553, "max_size": 35000}
            ],
        }
    )
    queue = ConsolidationQueueService()
    with patch(
        "live_mem.core.consolidation_queue.get_consolidator",
        return_value=consolidator,
    ):
        accepted = await queue.enqueue("space-a", "alice", "alice")
        status = await _terminal_status(queue, accepted["job_id"], "succeeded")
    assert status["result"]["bank_size_advisory"] == [
        {"filename": "progress.md", "utf8_bytes": 42553, "max_size": 35000}
    ]
    for banned in ("compaction_failures", "compaction_advisory", "preimage_id", "recovery_required"):
        assert banned not in status["result"], banned
