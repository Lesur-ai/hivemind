"""#804: the owned Core heartbeat probes; public/MCP readers only read it.

Existing P13 health cases own adapter/redaction semantics. This file adds the
missing shared-lifecycle execution condition, not another provider harness.
"""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from mcp.server.mcpserver import MCPServer

from live_mem.auth.middleware import StaticFilesMiddleware
from live_mem.tools import system
from live_mem.core import service_health as health
from tests.fakes.inference_fakes import core_inference_runtime, make_chat_profile, make_embedding_profile
from tests.fakes.inference_emulator import InferenceEmulator


async def public_health():
    sent = []

    async def send(message):
        sent.append(message)

    await StaticFilesMiddleware(app=None)._handle_health(send)
    return sent[0]["status"], json.loads(sent[1]["body"])


def authenticated_health():
    mcp = MCPServer(name="heartbeat-804")
    system.register(mcp)
    return mcp._tool_manager._tools["system_health"].fn


@pytest.mark.asyncio
async def test_health_readers_never_start_or_repeat_dependency_probes(monkeypatch):
    storage = SimpleNamespace(
        test_connection=AsyncMock(return_value={"status": "ok", "bucket": "qa-804"}),
        list_prefixes=AsyncMock(return_value=[]),
    )
    inference = AsyncMock(return_value={"status": "ok"})
    monkeypatch.setattr("live_mem.core.storage.get_storage", lambda: storage)
    monkeypatch.setattr("live_mem.core.inference_runtime.build_llmaas_health_block", inference)
    reads = await asyncio.gather(*(public_health() for _ in range(5)))
    private = await authenticated_health()()
    assert storage.test_connection.await_count == 0
    assert storage.list_prefixes.await_count == 0
    assert inference.await_count == 0
    assert all(code == 503 and body["freshness"] == "unavailable" for code, body in reads)
    assert private["freshness"] == "unavailable"
    assert not private["services"]


@pytest.mark.asyncio
async def test_shared_sample_keeps_private_identity_and_public_redaction_independent(monkeypatch):
    storage = SimpleNamespace(
        test_connection=AsyncMock(return_value={"status": "ok", "bucket": "qa-804", "latency_ms": 0}),
        list_prefixes=AsyncMock(return_value=["project/", "_system/"]),
    )
    monkeypatch.setattr("live_mem.core.storage.get_storage", lambda: storage)
    async with InferenceEmulator() as emulator:
        with core_inference_runtime(
            chat=make_chat_profile(endpoint=emulator.v1_url, configured_model="emulated-chat-model"),
            embedding=make_embedding_profile(endpoint=emulator.v1_url, configured_model="emulated-embedding-model"),
        ) as runtime:
            try:
                await health._heartbeat.sample()
                reads = await asyncio.gather(*(public_health() for _ in range(5)))
                private = await authenticated_health()()
            finally:
                await runtime.aclose()
    from live_mem.core.analytics.writer import _default_s3_probe, _default_inference_probe
    assert (await _default_s3_probe(storage))["status"] == "ok"
    assert (await _default_inference_probe())["status"] == "ok"
    assert storage.test_connection.await_count == storage.list_prefixes.await_count == 1
    assert len(emulator.requests) == 2
    assert all(r["method"] == "GET" and r["url"].endswith("/models") and r["body"] == b"" for r in emulator.requests)
    assert all(code == 200 and body["checked_at"] == private["checked_at"] for code, body in reads)
    public = reads[0][1]
    assert "spaces_count" not in public
    assert private["spaces_count"] == 1
    for role in ("chat", "embedding"):
        assert "configured_model" not in public["services"]["llmaas"][role]
        assert private["services"]["llmaas"][role]["configured_model"] == f"emulated-{role}-model"
    assert private["services"]["llmaas"]["embedding"]["expected_dimensions"] > 0
    public["services"]["llmaas"].clear()
    assert health._heartbeat.snapshot()["services"]["llmaas"]["chat"]["status"] == "ok"
    assert health._heartbeat.snapshot(authenticated=True)["services"]["llmaas"]["chat"]["configured_model"]


@pytest.mark.asyncio
async def test_expired_or_failed_sample_never_reuses_available_services(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(health, "_monotonic", lambda: now[0])
    services = {"s3": {"status": "ok"}, "llmaas": {"chat": {"status": "ok"}, "embedding": {"status": "ok"}}}
    collect = AsyncMock(return_value=(services, services, 2))
    monkeypatch.setattr(health, "_collect", collect)
    owner = health.ServiceHealthHeartbeat()
    await owner.sample()
    assert health.overall_status(owner.snapshot()) == "healthy"
    now[0] += health.STALE_AFTER_SECONDS
    for authenticated in (False, True):
        expired = owner.snapshot(authenticated=authenticated)
        assert expired["freshness"] == "stale" and expired["services"] == {}
        assert health.overall_status(expired) == "unhealthy"
    collect.side_effect = RuntimeError("offline")
    await owner.sample()
    assert owner.snapshot()["freshness"] == "unavailable"
    assert owner.snapshot()["services"] == {}
    assert owner.snapshot(authenticated=True)["services"] == {}


@pytest.mark.asyncio
async def test_nonblocking_single_owner_repeats_without_readers_and_cancels_pending_sample(monkeypatch):
    entered = asyncio.Queue()
    release = asyncio.Event()
    cancelled = asyncio.Event()
    calls = 0

    async def collect():
        nonlocal calls
        calls += 1
        await entered.put(calls)
        try:
            await release.wait()
        except asyncio.CancelledError:
            cancelled.set()
            raise
        release.clear()
        return {"s3": {"status": "ok"}}, {"s3": {"status": "ok"}}, 0

    monkeypatch.setattr(health, "_collect", collect)
    monkeypatch.setattr(health, "INTERVAL_SECONDS", 0)
    owner = health.ServiceHealthHeartbeat()
    await asyncio.wait_for(owner.start(), 0.1)
    await owner.start()
    assert await asyncio.wait_for(entered.get(), 0.1) == 1
    assert owner.snapshot()["freshness"] == "unavailable"
    release.set()
    assert await asyncio.wait_for(entered.get(), 0.1) == 2
    assert owner.snapshot()["freshness"] == "fresh"
    assert calls == 2
    await asyncio.wait_for(owner.close(), 1)
    assert cancelled.is_set() and owner._task is None
    assert owner.snapshot()["services"] == {}


@pytest.mark.asyncio
async def test_a_held_job_degrades_health_without_making_core_unhealthy(monkeypatch):
    """#3133: a lane blocked for 5 minutes shows in /health as a count; it never yields 503.

    Search: the cases above own freshness and redaction; none had a jobs block. The
    store-backed count is exercised on every backend by
    test_live_worker_reconciles_its_own_unsettled_effect_without_restart[*-delete].
    """
    from datetime import datetime, timezone
    from live_mem.core import auth_runtime
    ok = {"s3": {"status": "ok"}, "llmaas": {"chat": {"status": "ok"}, "embedding": {"status": "ok"}}}
    fresh = lambda services: {"freshness": "fresh", "services": services}
    assert health.overall_status(fresh(ok)) == "healthy"
    assert health.overall_status(fresh(ok | {"jobs": {"status": "ok", "held_jobs": 0}})) == "healthy"
    for block in ({"status": "warning", "held_jobs": 2}, {"status": "error", "held_jobs": -1}):
        assert health.overall_status(fresh(ok | {"jobs": block})) == "degraded"
    assert health.overall_status(fresh({"s3": {"status": "error"}, "jobs": {"status": "ok"}})) == "unhealthy"
    now = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)
    rows = [{"lease_until": "2026-11-28T11:55:00.000000Z"}, {"lease_until": "2026-11-28T11:55:00.000001Z"},
            {"lease_until": "2026-11-28T12:00:30.000000Z"}]
    store = SimpleNamespace(read=lambda tenant, fn: fn(SimpleNamespace(running_jobs=lambda: rows)))
    monkeypatch.setattr(auth_runtime, "get_auth_runtime", lambda: SimpleNamespace(authority=store))
    assert await health.held_jobs(now) == {"status": "warning", "held_jobs": 1}
    def broken(tenant, fn):
        raise RuntimeError("authority offline")
    store.read = broken
    assert await health.held_jobs(now) == {"status": "error", "held_jobs": -1}
    monkeypatch.setattr(auth_runtime, "get_auth_runtime", lambda: None)
    assert await health.held_jobs(now) is None  # Local mode: no authority store, no block.
