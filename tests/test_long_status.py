# -*- coding: utf-8 -*-
"""
P4-6 (EPIC #6) — long_status observability surface (protocol-derived, read-only).

Extends the long status surface to report, alongside the existing connection /
stats / documents, the P4-5 derived watermark and an EXPLICIT
"protocol-derived, not authoritative" marker (ADR-0010). Read-only: status never
writes, never leaks the token, and a disconnected space returns a clean
"not connected", not a crash.

Drives the REAL GraphBridgeService through the P4-4 client seam
(client_factory=FakeGraphTransport.factory(...)) over an in-memory FakeStorage.
No network / S3 / Neo4j / Qdrant / LLM.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from copy import deepcopy
from typing import Any
from unittest.mock import patch

import pytest

from live_mem.auth.context import _graph_caller, graph_caller_scope
from live_mem.core.engines.long_engine import LongEngine
from live_mem.core.graph_bridge import GraphBridgeService
from tests.fakes import FakeGraphTransport, validate_fake_graph_url

_SPACE = "space-a"
_META = f"{_SPACE}/_meta.json"
_URL = "https://gm.example.com"

_OK_STATS = {"memory_stats": {"status": "ok", "document_count": 3,
                              "entity_count": 10, "relation_count": 4},
             "document_list": {"status": "ok", "documents": []}}


class FakeStorage:
    def __init__(self) -> None:
        self.objects: dict[str, str] = {}

    async def put(self, key: str, content: str, content_type: str = "text/plain") -> None:
        self.objects[key] = content

    async def put_json(self, key: str, data: dict[str, Any]) -> None:
        await self.put(key, json.dumps(data, indent=2, ensure_ascii=False))

    async def get(self, key: str):
        return self.objects.get(key)

    async def get_json(self, key: str):
        raw = await self.get(key)
        return None if raw is None else json.loads(raw)

    async def list_and_get(self, prefix: str, exclude_keep: bool = True) -> list[dict]:
        return []

    def snapshot(self) -> dict[str, str]:
        return deepcopy(self.objects)


def _meta_connected(extra_gm: dict | None = None) -> dict:
    gm = {
        "url": _URL, "token": "tok-secret", "memory_id": "mem-1",
        "ontology": "general", "last_push": None, "push_count": 2, "files_pushed": 5,
    }
    if extra_gm:
        gm.update(extra_gm)
    return {"space_id": _SPACE, "version": 1, "graph_memory": gm}


def _build(**factory_kwargs):
    factory = FakeGraphTransport.factory(**factory_kwargs)
    bridge = GraphBridgeService(
        client_factory=factory, url_validator=validate_fake_graph_url,
    )
    return LongEngine(bridge=bridge), factory


def _patch(storage: FakeStorage):
    return patch("live_mem.core.graph_bridge.get_storage", return_value=storage)


async def test_status_includes_protocol_derived_marker() -> None:
    storage = FakeStorage()
    await storage.put_json(_META, _meta_connected())
    engine, _ = _build(responses=_OK_STATS)
    with _patch(storage), patch(
        "live_mem.core.url_guard._resolve_bounded",
        side_effect=AssertionError("fake transport must not resolve DNS"),
    ):
        r = await engine.status(_SPACE)
    assert r["connected"] is True
    marker = r["long_authority"]
    assert marker["derived"] is True
    assert marker["authoritative"] is False
    assert "not authoritative" in marker["authority_note"].lower()
    assert "watermark" in r


async def test_status_surfaces_recorded_watermark() -> None:
    storage = FakeStorage()
    await storage.put_json(_META, _meta_connected({
        "bank_version": 7, "commit_id": "c-7", "term": 3,
        "provenance": "mid-consolidation",
        "recorded_at": "2026-06-18T12:00:00+00:00", "flagged": False,
    }))
    engine, _ = _build(responses=_OK_STATS)
    with _patch(storage):
        r = await engine.status(_SPACE)
    wm = r["watermark"]
    assert wm["bank_version"] == 7
    assert wm["commit_id"] == "c-7"
    assert wm["term"] == 3
    assert wm["provenance"] == "mid-consolidation"
    assert wm["recorded_at"] == "2026-06-18T12:00:00+00:00"
    assert wm["flagged"] is False


async def test_status_watermark_absent_is_null_not_fabricated() -> None:
    storage = FakeStorage()
    await storage.put_json(_META, _meta_connected())  # never pushed -> no coords
    engine, _ = _build(responses=_OK_STATS)
    with _patch(storage):
        r = await engine.status(_SPACE)
    wm = r["watermark"]
    assert wm["bank_version"] is None
    assert wm["commit_id"] is None
    assert wm["flagged"] is False


async def test_status_never_leaks_token() -> None:
    storage = FakeStorage()
    await storage.put_json(_META, _meta_connected())
    engine, _ = _build(responses=_OK_STATS)
    with _patch(storage):
        r = await engine.status(_SPACE)
    assert "tok-secret" not in json.dumps(r)


async def test_disconnected_space_clean_not_connected() -> None:
    storage = FakeStorage()
    await storage.put_json(_META, {"space_id": _SPACE, "version": 1})  # no graph_memory
    engine, _ = _build()
    with _patch(storage):
        r = await engine.status(_SPACE)
    assert r["status"] == "ok"
    assert r["connected"] is False
    assert r["long_authority"]["authoritative"] is False
    assert "watermark" not in r  # not connected -> nothing to derive


async def test_status_performs_no_writes() -> None:
    storage = FakeStorage()
    await storage.put_json(_META, _meta_connected())
    engine, _ = _build(responses=_OK_STATS)
    before = storage.snapshot()
    with _patch(storage):
        await engine.status(_SPACE)
    assert storage.snapshot() == before  # read-only surface


# #1428: page counts reuse the status transport/storage seam. These oracles
# concern multi-space batching, strict missing counts and deadlines, not status.
def _count_bridge(storage, **factory_kwargs):
    for sid in ('space-a', 'space-b'):
        storage.objects[f'{sid}/_meta.json'] = json.dumps(_meta_connected({'memory_id': 'mem-' + sid}))
    factory = FakeGraphTransport.factory(**factory_kwargs)
    return GraphBridgeService(client_factory=factory, url_validator=validate_fake_graph_url), factory


@pytest.mark.parametrize('stats,state,count', [
    ({'status': 'ok', 'document_count': 7}, 'known', 7),
    ({'status': 'ok', 'document_count': 0}, 'known', 0),
    ({'status': 'ok'}, 'unknown', None),
    ({'status': 'ok', 'document_count': -1}, 'unknown', None),
    ({'status': 'ok', 'document_count': True}, 'unknown', None),
    ({'status': 'ok', 'document_count': 1.5}, 'unknown', None),
    ({'status': 'ok', 'document_count': '2'}, 'unknown', None),
    ({'status': 'ok', 'document_count': 2**53}, 'unknown', None),
    ({'status': 'error', 'message': 'tok-secret https://private mem-secret'}, 'unavailable', None),
])
async def test_page_long_count_states_and_batch_are_read_only(stats, state, count):
    storage = FakeStorage()
    bridge, factory = _count_bridge(storage, responses={'memory_stats': stats})
    storage.objects['unbound/_meta.json'] = json.dumps({'space_id': 'unbound'})
    before = storage.snapshot()
    with _patch(storage):
        result = await bridge.document_counts(['space-a', 'space-b', 'unbound'])
    assert storage.snapshot() == before
    assert len(factory.instances) == 1
    assert factory.instances[0].tool_names() == ['memory_stats', 'memory_stats']
    assert sorted(factory.instances[0].args_for('memory_stats'), key=lambda args: args['memory_id']) == [
        {'memory_id': 'mem-space-a'}, {'memory_id': 'mem-space-b'}]
    assert 0 < factory.instances[0].timeout <= 3
    for sid in ('space-a', 'space-b'):
        assert result[sid]['state'] == state and result[sid]['documents'] == count
        datetime.fromisoformat(result[sid]['as_of'])
    assert result['unbound']['state'] == 'not_connected' and result['unbound']['documents'] is None
    for secret in ('tok-secret', 'https://', 'mem-space', 'mem-secret'):
        assert secret not in json.dumps(result)


@pytest.mark.parametrize("isolation", ["credential", "managed"])
async def test_page_long_groups_do_not_cross_credentials_or_caller_context(monkeypatch, isolation):
    storage = FakeStorage()
    bridge, factory = _count_bridge(storage)
    block = json.loads(storage.objects['space-b/_meta.json'])
    if isolation == 'credential':
        block['graph_memory']['token'] = 'different-secret'
    else:
        from tests.test_auth_runtime_policy import MANAGED, ManagedRuntime
        from live_mem.config import get_settings
        runtime = ManagedRuntime({'space-a': ('read',), 'space-b': ('read',)})
        monkeypatch.setattr('live_mem.auth.context.get_effective_token_info',
                            lambda: dict(MANAGED))
        monkeypatch.setattr('live_mem.core.auth_runtime.get_auth_runtime', lambda: runtime)
        monkeypatch.setattr(get_settings(), 'long_embedded_url', _URL)
        monkeypatch.setattr(get_settings(), 'long_embedded_token', block['graph_memory']['token'])
        from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL
        for sid in ('space-a', 'space-b'):
            metadata = json.loads(storage.objects[f'{sid}/_meta.json'])
            metadata['graph_memory'].update(binding='embedded', token=EMBEDDED_TOKEN_SENTINEL)
            storage.objects[f'{sid}/_meta.json'] = json.dumps(metadata)
        block['graph_memory'].update(binding='embedded', token=EMBEDDED_TOKEN_SENTINEL)
    storage.objects['space-b/_meta.json'] = json.dumps(block)
    with _patch(storage):
        result = await bridge.document_counts(['space-a', 'space-b'])
    assert len(factory.instances) == 2
    assert all(row['state'] == 'known' for row in result.values())


async def test_page_long_managed_resolution_preserves_each_memory_context(monkeypatch):
    from live_mem.core.models import GraphMemoryConfig
    from live_mem.auth.context import graph_caller
    storage = FakeStorage()
    bridge, factory = _count_bridge(storage)
    observed = []
    original = bridge._make_bound_client

    async def resolve(sid, *, provision=False, guard_in_thread=False):
        assert provision is False
        _graph_caller.set({'space_id': sid, 'memory_id': 'mem-' + sid})
        return GraphMemoryConfig(**_meta_connected({'memory_id': 'mem-' + sid})['graph_memory']), None, None

    def client(config, **kwargs):
        observed.append(dict(graph_caller()))
        return original(config, **kwargs)

    monkeypatch.setattr(bridge, '_resolve_or_embedded', resolve)
    monkeypatch.setattr(bridge, '_make_bound_client', client)
    with _patch(storage), graph_caller_scope({'space_id': 'parent', 'memory_id': 'parent'}):
        result = await bridge.document_counts(['space-a', 'space-b'])
        assert graph_caller()['memory_id'] == 'parent'
    assert len(factory.instances) == 2
    assert sorted(observed, key=lambda c: c['space_id']) == [
        {'space_id': sid, 'memory_id': 'mem-' + sid} for sid in ('space-a', 'space-b')]
    assert all(row['state'] == 'known' for row in result.values())


@pytest.mark.parametrize('phase', ['binding', 'transport'])
async def test_page_long_deadline_cancels_work_and_retains_explicit_unknowns(monkeypatch, phase):
    import live_mem.core.graph_bridge as module
    storage = FakeStorage()
    bridge, factory = _count_bridge(storage)
    cancelled = asyncio.Event()

    async def slow(*args, **kwargs):
        try:
            await asyncio.sleep(10)
        finally:
            cancelled.set()

    monkeypatch.setattr(module, '_SPACE_LONG_TIMEOUT', .03)
    if phase == 'binding':
        monkeypatch.setattr(bridge, '_resolve_or_embedded', slow)
    else:
        def client(*args, **kwargs):
            instance = factory(*args, **kwargs)
            instance.call_tools_batch = slow
            return instance
        monkeypatch.setattr(bridge, '_client_factory', client)
    start = asyncio.get_running_loop().time()
    with _patch(storage):
        result = await bridge.document_counts(['space-a', 'space-b'])
    assert asyncio.get_running_loop().time() - start < .5
    assert cancelled.is_set()
    assert all(row['state'] == 'unavailable' and row['reason'] == 'timeout'
               and row['documents'] is None for row in result.values())


async def test_page_long_connection_error_is_neutral_and_cancellation_propagates(monkeypatch):
    storage = FakeStorage()
    bridge, _ = _count_bridge(storage)
    def unavailable(*args, **kwargs):
        raise ConnectionError('tok-secret https://private mem-secret')
    monkeypatch.setattr(bridge, '_make_bound_client', unavailable)
    with _patch(storage):
        result = await bridge.document_counts(['space-a'])
    assert result['space-a']['state'] == 'unavailable' and result['space-a']['reason'] == 'unreachable'
    assert 'tok-secret' not in json.dumps(result)
    async def cancelled(*args, **kwargs):
        raise asyncio.CancelledError
    monkeypatch.setattr(bridge, '_resolve_or_embedded', cancelled)
    with _patch(storage), pytest.raises(asyncio.CancelledError):
        await bridge.document_counts(['space-a'])


async def test_page_long_embedded_binding_never_generates_or_writes(monkeypatch):
    from tests.test_graph_status_binding import _settings, _graph_block
    storage = FakeStorage()
    storage.objects[_META] = json.dumps({'graph_memory': _graph_block('embedded')})
    factory = FakeGraphTransport.factory()
    bridge = GraphBridgeService(client_factory=factory, url_validator=lambda *a, **kw: None)
    monkeypatch.setattr('live_mem.core.graph_bridge.get_settings', _settings)
    before = storage.snapshot()
    with _patch(storage):
        result = await bridge.document_counts([_SPACE])
    assert result[_SPACE]['state'] == 'known' and result[_SPACE]['documents'] == 0
    assert factory.instances[0].token == 'live-embedded-secret'
    assert storage.snapshot() == before


async def test_page_long_group_concurrency_is_bounded_and_failure_preserves_other_groups(monkeypatch):
    storage = FakeStorage()
    bridge, _ = _count_bridge(storage)
    for index in range(8):
        storage.objects[f's{index}/_meta.json'] = json.dumps(_meta_connected({'token': f'token-{index}'}))
    active, peak, calls = 0, 0, 0
    class Client:
        def __init__(self, url, token, **kwargs):
            self.token = token
        async def call_tools_batch(self, batch):
            nonlocal active, peak, calls
            active += 1
            peak = max(peak, active)
            calls += len(batch)
            try:
                await asyncio.sleep(.01)
                if self.token == 'token-0':
                    raise ConnectionError('private transport error')
                return [{'status': 'ok', 'document_count': 4} for _ in batch]
            finally:
                active -= 1
    monkeypatch.setattr(bridge, '_client_factory', Client)
    with _patch(storage):
        result = await bridge.document_counts([f's{i}' for i in range(8)])
    assert peak == 4 and active == 0 and calls == 8
    assert result['s0']['state'] == 'unavailable'
    assert all(result[f's{i}']['documents'] == 4 for i in range(1, 8))


async def test_page_long_50_counts_use_one_real_mcp_session_within_budget(monkeypatch, record_property):
    from mcp.server.mcpserver import MCPServer
    from tests.test_mcp2_transport import _running_http
    from live_mem.core.graph_bridge import GraphMemoryClient
    mcp = MCPServer('page-count-cost-witness')
    calls = []
    @mcp.tool()
    async def memory_stats(memory_id: str) -> dict:
        calls.append(memory_id)
        return {'status': 'ok', 'document_count': 3}
    storage = FakeStorage()
    instances = []
    def factory(*args, **kwargs):
        client = GraphMemoryClient(*args, **kwargs)
        instances.append(client)
        return client
    async with _running_http(mcp.streamable_http_app()) as url:
        for index in range(50):
            storage.objects[f's{index}/_meta.json'] = json.dumps(_meta_connected({'url': url, 'memory_id': f'm{index}'}))
        bridge = GraphBridgeService(client_factory=factory, url_validator=lambda *a, **kw: None)
        started = asyncio.get_running_loop().time()
        with _patch(storage):
            result = await bridge.document_counts([f's{i}' for i in range(50)])
        elapsed = asyncio.get_running_loop().time() - started
    assert len(instances) == 1 and len(calls) == 50 and len(set(calls)) == 50
    assert all(row['documents'] == 3 and row['state'] == 'known' for row in result.values())
    assert elapsed < 3
    record_property('50_memory_loopback_seconds', elapsed)
    # F1: the real batch client encodes a closed-port failure as error entries;
    # unlike a raising fake, it therefore reaches the generic diagnostic branch.
    with _patch(storage):
        disconnected = await bridge.document_counts(['s0'])
    assert disconnected['s0']['state'] == 'unavailable'
    assert disconnected['s0']['documents'] is None and disconnected['s0']['reason'] == 'error'
    assert len(instances) == 2 and len(calls) == 50


async def test_page_long_deadline_includes_synchronous_url_guard(monkeypatch):
    import time
    import live_mem.core.graph_bridge as module
    storage = FakeStorage()
    bridge, factory = _count_bridge(storage)
    reached = []
    def slow_guard(*args, **kwargs):
        reached.append(True)
        time.sleep(.2)
        return None
    monkeypatch.setattr(module, '_SPACE_LONG_TIMEOUT', .02)
    monkeypatch.setattr(bridge, '_url_validator', slow_guard)
    with _patch(storage):
        started = asyncio.get_running_loop().time()
        result = await bridge.document_counts(['space-a'])
        elapsed = asyncio.get_running_loop().time() - started
    assert reached and elapsed < .1 and not factory.instances
    assert result['space-a']['reason'] == 'timeout'
