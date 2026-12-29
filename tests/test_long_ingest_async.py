# -*- coding: utf-8 -*-
"""
Tests unitaires et d'intégration pour l'ingestion asynchrone et le remplacement transactionnel (Issue #450).

Vérifie :
1. Enregistrement MCPServer des 4 outils :
   - long_ingest_async
   - long_ingest_status
   - long_ingest_list
   - long_ingest_cancel
2. Gouvernance Auth & Contrôle d'accès :
   - Rejet unauthenticated fail-closed (0 appel bridge).
   - Rejet unauthorized space fail-closed (0 appel bridge).
   - Exigence inconditionnelle de la permission 'manage' sur long_ingest_async.
   - Garde volatile : rejet par défaut de activeContext.md / progress.md.
   - Opt-in volatile : manage requis et émission de l'événement d'audit.
3. Validation des entrées et typage strict (R2-F3, R2-F4) :
   - Rejet strict des coercions ambiguës sur options.replace_existing ("false", "0", list, dict).
   - Validation stricte des bornes de pagination sur limit (1..100) et offset (>= 0).
4. Délégations LongEngine et GraphBridge :
   - Délégations fidèles de LongEngine vers GraphBridge.
   - Alignement exact avec les outils MCPServer Graph Memory :
     * memory_ingest_batch_async(memory_id, documents, replace_existing)
     * ingest_job_status(job_id, expected_memory_id)
     * ingest_job_list(memory_id, status, source_path, batch_id, limit, offset)
     * ingest_job_cancel(job_id, expected_memory_id)
   - Résolution unlinked space en fallback sur runtime embarqué pour la lecture/statut.
   - Protection anti-SSRF via _guard_url (rejet avant création de client).
5. Remplacement transactionnel (Safe Replace / Double-Buffering / Atomic Swap) dans IngestPipeline (R2-F1, R2-F2) :
   - Candidat créé sans source_path actif (source_path=None) pour respecter l'unicité (memory_id, source_path).
   - Commutation atomique promote_candidate_document exécutée après validation complète du candidat (S3, LLM, Neo4j, Qdrant).
   - Purge de l'ancienne version exécutée post-commutation et traçabilité des purge_errors / cleanup_pending.
   - Rollback isolé en cas d'erreur ou d'annulation à chaque étape (S3, LLM, graphe, Qdrant) préservant l'ancien document 100% intact.
6. Backend Graph Memory MCPServer Server & Memory Scoping Contract :
   - Cloisonnement strict par expected_memory_id.
"""

import asyncio
import json
import pytest
from unittest.mock import AsyncMock, patch, MagicMock

from mcp.server.mcpserver import MCPServer
from live_mem.tools import register_all_tools
from live_mem.auth.context import current_token_info
from live_mem.core.engines import get_engine_registry
from live_mem.core.graph_bridge import GraphBridgeService, get_graph_bridge
from live_mem.core.models import GraphMemoryConfig
from live_mem.config import Settings


@pytest.mark.parametrize('limit', [25, 50, 51, True])
async def test_public_pending_file_read_is_bounded_and_never_reads_sources(mcp_server, auth_read_token, limit):
    from tests.test_mid_archive_projection import setup_case, SPACE
    from live_mem.tools import call_tool_direct
    storage, docs, key, long, now, worker = await setup_case()
    before = storage.snapshot()
    storage.get = AsyncMock(wraps=storage.get)
    context = current_token_info.set({**current_token_info.get(), 'allowed_resources': [SPACE]})
    try:
        with patch('live_mem.core.storage.get_storage', return_value=storage) as selected, \
             patch.object(get_engine_registry(), 'long_engine', return_value=long):
            response = await call_tool_direct('long_pending_list', {'space_id': SPACE, 'limit': limit})
            if type(limit) is bool or limit > 50:
                assert response['status'] == 'error'
                selected.assert_not_called()
            else:
                assert response['status'] == 'ok' and response['file_count'] == 1
                assert response['captures'][0]['files'][0]['bank_path'] == 'nested/progress.md'
                assert 'Historical MID' not in repr(response)
        assert storage.snapshot() == before
        assert all(not call.args[0].startswith('_backups/') for call in storage.get.await_args_list)
    finally:
        current_token_info.reset(context)


@pytest.mark.parametrize("archive", [False, True])
async def test_public_ingest_status_selects_requested_memory(mcp_server, auth_read_token, archive):
    from live_mem.tools import call_tool_direct
    engine = get_engine_registry().long_engine()
    with patch.object(engine, "ingest_status", new_callable=AsyncMock, return_value={"status": "ok", "scope": "primary"}) as primary, \
         patch.object(engine, "archive_ingest_status", new_callable=AsyncMock, return_value={"status": "ok", "scope": "archive"}) as captured:
        result = await call_tool_direct("long_ingest_status", {"space_id": "test-space", "job_id": " job-123 ", "archive": archive})
        assert result == {"status": "ok", "scope": "archive" if archive else "primary"}
        chosen, other = (captured, primary) if archive else (primary, captured)
        chosen.assert_awaited_once_with(space_id="test-space", job_id="job-123")
        other.assert_not_awaited()


@pytest.mark.parametrize("archive", ["false", 0, 1, None, {}, []])
async def test_public_ingest_status_rejects_non_boolean_selector(mcp_server, auth_read_token, archive):
    from live_mem.tools import call_tool_direct
    engine = get_engine_registry().long_engine()
    with patch.object(engine, "ingest_status", new_callable=AsyncMock) as primary, \
         patch.object(engine, "archive_ingest_status", new_callable=AsyncMock) as captured:
        result = await call_tool_direct("long_ingest_status", {"space_id": "test-space", "job_id": "job-123", "archive": archive})
        assert result["status"] == "error"
        primary.assert_not_awaited()
        captured.assert_not_awaited()


@pytest.mark.parametrize("token", [None, {"permissions": ["read"], "allowed_resources": ["other-space"], "client_name": "reader"}])
async def test_public_archive_job_status_checks_access_before_dispatch(mcp_server, token):
    from live_mem.tools import call_tool_direct
    context = current_token_info.set(token)
    engine = get_engine_registry().long_engine()
    try:
        with patch.object(engine, "archive_ingest_status", new_callable=AsyncMock) as captured:
            result = await call_tool_direct("long_ingest_status", {"space_id": "test-space", "job_id": "job-123", "archive": True})
            assert result["status"] == "error"
            captured.assert_not_awaited()
    finally:
        current_token_info.reset(context)


@pytest.fixture(autouse=True)
def mock_gm_env(monkeypatch):
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://127.0.0.1:9000")
    monkeypatch.setenv("S3_BUCKET_NAME", "test-bucket")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "mock-s3-key")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "mock-s3-secret")
    monkeypatch.setenv("NEO4J_PASSWORD", "mock-neo4j-pass")


@pytest.fixture
def mcp_server():
    mcp = MCPServer("test-async-ingest-mcp")
    register_all_tools(mcp)
    return mcp


@pytest.fixture
def auth_manage_token():
    token_dict = {
        "client_name": "test-admin",
        "permissions": ["read", "write", "manage"],
        "allowed_resources": ["test-space"],
        "token_hash": "sha256:dummy",
    }
    tok = current_token_info.set(token_dict)
    try:
        yield token_dict
    finally:
        current_token_info.reset(tok)


@pytest.fixture
def auth_write_token():
    token_dict = {
        "client_name": "test-writer",
        "permissions": ["read", "write"],
        "allowed_resources": ["test-space"],
        "token_hash": "sha256:dummy",
    }
    tok = current_token_info.set(token_dict)
    try:
        yield token_dict
    finally:
        current_token_info.reset(tok)


@pytest.fixture
def auth_read_token():
    token_dict = {
        "client_name": "test-reader",
        "permissions": ["read"],
        "allowed_resources": ["test-space"],
        "token_hash": "sha256:dummy",
    }
    tok = current_token_info.set(token_dict)
    try:
        yield token_dict
    finally:
        current_token_info.reset(tok)


# =============================================================================
# 1. Enregistrement MCPServer
# =============================================================================

@pytest.mark.asyncio
async def test_async_ingest_tools_registered(mcp_server):
    """Vérifie que les 4 outils long_ingest_* sont enregistrés sur MCPServer."""
    tool_names = set(mcp_server._tool_manager._tools.keys())
    assert "long_ingest_async" in tool_names
    assert "long_ingest_status" in tool_names
    assert "long_ingest_list" in tool_names
    assert "long_ingest_cancel" in tool_names


def test_async_ingest_mcp_description_requires_backend_document_fields(mcp_server):
    """The public MCP description must not promise a plain-text conversion."""
    description = mcp_server._tool_manager._tools["long_ingest_async"].description
    for required in ("filename", "source_path", "content_base64", "sha256"):
        assert required in description
    assert "content/content_base64" not in description
    assert "does not convert plain content" in description
    assert "does not compute a missing checksum" in description


# =============================================================================
# 2. Gouvernance Auth & Contrôle d'accès
# =============================================================================

@pytest.mark.parametrize("tool_name,args", [
    ("long_ingest_async", {"space_id": "test-space", "documents": [{"source_path": "doc.md", "content": "text"}]}),
    ("long_ingest_status", {"space_id": "test-space", "job_id": "job-123"}),
    ("long_ingest_list", {"space_id": "test-space"}),
    ("long_pending_list", {"space_id": "test-space"}),
    ("long_ingest_cancel", {"space_id": "test-space", "job_id": "job-123"}),
])
@pytest.mark.asyncio
async def test_async_ingest_unauthenticated_rejected(mcp_server, tool_name, args):
    """Vérifie le rejet immédiat d'un appel non authentifié sans aucun appel bridge."""
    tok = current_token_info.set(None)
    try:
        tool_fn = mcp_server._tool_manager._tools[tool_name].fn
        with patch.object(get_graph_bridge(), "ingest_async", new_callable=AsyncMock) as mock_async, \
             patch.object(get_graph_bridge(), "ingest_status", new_callable=AsyncMock) as mock_status, \
             patch.object(get_graph_bridge(), "ingest_list", new_callable=AsyncMock) as mock_list, \
             patch.object(get_graph_bridge(), "ingest_cancel", new_callable=AsyncMock) as mock_cancel:

            res = await tool_fn(**args)
            assert res["status"] == "error"
            assert "authentication required" in res["message"].lower()
            mock_async.assert_not_called()
            mock_status.assert_not_called()
            mock_list.assert_not_called()
            mock_cancel.assert_not_called()
    finally:
        current_token_info.reset(tok)


@pytest.mark.parametrize("tool_name,args", [
    ("long_ingest_async", {"space_id": "forbidden-space", "documents": [{"source_path": "doc.md", "content": "text"}]}),
    ("long_ingest_status", {"space_id": "forbidden-space", "job_id": "job-123"}),
    ("long_ingest_list", {"space_id": "forbidden-space"}),
    ("long_pending_list", {"space_id": "forbidden-space"}),
    ("long_ingest_cancel", {"space_id": "forbidden-space", "job_id": "job-123"}),
])
@pytest.mark.asyncio
async def test_async_ingest_access_denied_matrix(mcp_server, auth_manage_token, tool_name, args):
    """Vérifie le rejet d'accès sur un espace non autorisé sans aucun appel bridge."""
    tool_fn = mcp_server._tool_manager._tools[tool_name].fn
    with patch.object(get_graph_bridge(), "ingest_async", new_callable=AsyncMock) as mock_async, \
         patch.object(get_graph_bridge(), "ingest_status", new_callable=AsyncMock) as mock_status, \
         patch.object(get_graph_bridge(), "ingest_list", new_callable=AsyncMock) as mock_list, \
         patch.object(get_graph_bridge(), "ingest_cancel", new_callable=AsyncMock) as mock_cancel:

        res = await tool_fn(**args)
        assert res["status"] == "error"
        assert "not authorized" in res["message"].lower() or "access denied" in res["message"].lower()
        mock_async.assert_not_called()
        mock_status.assert_not_called()
        mock_list.assert_not_called()
        mock_cancel.assert_not_called()


@pytest.mark.asyncio
async def test_long_ingest_async_requires_manage_permission(mcp_server, auth_write_token):
    """Vérifie que long_ingest_async exige la permission manage (le token write seul est rejeté)."""
    tool_fn = mcp_server._tool_manager._tools["long_ingest_async"].fn
    with patch.object(get_graph_bridge(), "ingest_async", new_callable=AsyncMock) as mock_async:
        res = await tool_fn(space_id="test-space", documents=[{"source_path": "doc.md", "content": "text"}])
        assert res["status"] == "error"
        assert "manage" in res["message"].lower() and "permission" in res["message"].lower()
        mock_async.assert_not_called()


@pytest.mark.asyncio
async def test_long_ingest_async_volatile_guard(mcp_server, auth_manage_token):
    """Vérifie le rejet des fichiers volatils par défaut et l'audit lors de l'opt-in."""
    tool_fn = mcp_server._tool_manager._tools["long_ingest_async"].fn
    docs = [{"source_path": "docs/activeContext.md", "content": "context"}]

    # 1. Rejet par défaut
    res = await tool_fn(space_id="test-space", documents=docs, include_volatile=False)
    assert res["status"] == "error"
    assert "volatile files" in res["message"].lower()

    # 2. Succès avec include_volatile=True et manage permission
    with patch.object(get_graph_bridge(), "ingest_async", new_callable=AsyncMock) as mock_async, \
         patch("live_mem.tools.graph._emit_long_ingest_volatile_optin_audit") as mock_audit:
        mock_async.return_value = {"status": "ok", "batch_id": "b-1", "jobs": []}
        res_ok = await tool_fn(space_id="test-space", documents=docs, include_volatile=True)
        assert res_ok["status"] == "ok"
        mock_audit.assert_called_once_with("test-space", ["docs/activeContext.md"])
        mock_async.assert_called_once()
        # #3098: the caller reaches the bridge as the operation's requester.
        assert mock_async.await_args.kwargs["requested_by"] == "test-admin"


@pytest.mark.parametrize("token_info,expected", [
    ({"type": "auth17", "mode": "browser", "user_id": "person-1", "client_name": "person@example.org"}, "person-1"),
    ({"type": "auth17", "mode": "browser", "client_name": "person@example.org"}, None),
    ({"type": "auth17", "client_name": "agent-1"}, "agent-1"),
    ({"type": "local_declared", "client_name": "codex", "permissions": []}, "codex"),
    ({"client_name": "test-admin", "permissions": ["manage"]}, "test-admin"),
    ({"client_name": ""}, None),
    ({"client_name": 7}, None),
    (None, None),
])
def test_long_requester_follows_the_consolidation_rule(monkeypatch, token_info, expected):
    """#3098: a browser session records its user ID (never its email), any other caller its client_name."""
    from live_mem.auth import context
    from live_mem.tools.graph import _long_requester
    monkeypatch.setattr(context, "get_effective_token_info", lambda: token_info)
    assert _long_requester() == expected


# =============================================================================
# 3. Validation des entrées et typage strict (R2-F3, R2-F4)
# =============================================================================

@pytest.mark.parametrize("invalid_opt", [
    {"replace_existing": "false"},
    {"replace_existing": "0"},
    {"replace_existing": [False]},
    {"replace_existing": {"value": False}},
    "not_a_dict",
])
@pytest.mark.asyncio
async def test_graph_bridge_rejects_malformed_replace_existing(invalid_opt):
    """Vérifie que les options malformées ou les coercions ambiguës sur replace_existing sont rejetées fail-closed."""
    from tests.fakes.fake_storage import GraphLongFakeStorage
    bridge = GraphBridgeService()
    with patch("live_mem.core.graph_bridge.get_storage", return_value=GraphLongFakeStorage()), \
         patch.object(bridge, "_load_gm_config", new_callable=AsyncMock) as mock_load, \
         patch.object(bridge, "_guard_url", return_value=None):
        mock_load.return_value = (GraphMemoryConfig(url="http://127.0.0.1:8765/mcp", token="tok", memory_id="m1"), None)
        res = await bridge.ingest_async("test-space", documents=[{"filename": "a.md"}], options=invalid_opt)
        assert res["status"] == "error"
        assert "must be a boolean" in res["message"] or "must be a dict" in res["message"]


@pytest.mark.parametrize("limit,offset", [
    (0, 0),
    (-1, 0),
    (101, 0),
    (50, -1),
    ("50", 0),
    (50, "0"),
])
@pytest.mark.asyncio
@pytest.mark.parametrize('tool_name', ['long_ingest_list', 'long_pending_list'])
async def test_long_ingest_list_rejects_out_of_bounds_pagination(mcp_server, auth_read_token, limit, offset, tool_name):
    """Vérifie que long_ingest_list rejette fail-closed toute pagination hors bornes ou mal typée."""
    tool_fn = mcp_server._tool_manager._tools[tool_name].fn
    res = await tool_fn(space_id="test-space", limit=limit, offset=offset)
    assert res["status"] == "error"
    if tool_name == 'long_pending_list':
        assert res['message'] == 'limit must be 1-50 and offset a non-negative integer'
    else:
        assert "limit must be an integer between 1 and 100" in res["message"] or "offset must be a non-negative integer" in res["message"]


@pytest.mark.asyncio
async def test_long_ingest_list_archive_scope_requires_read_access(mcp_server, auth_read_token):
    tool_fn = mcp_server._tool_manager._tools["long_ingest_list"].fn
    engine = get_engine_registry().long_engine()
    with patch.object(engine, "ingest_list", new_callable=AsyncMock, return_value={"status": "ok", "jobs": []}) as listed:
        valid = await tool_fn(space_id="test-space", archive=True, status="running", limit=10)
        assert valid["status"] == "ok"
        listed.assert_awaited_once_with(
            space_id="test-space", batch_id=None, status="running",
            limit=10, offset=0, archive=True,
        )
        denied = await tool_fn(space_id="forbidden-space", archive=True)
        assert denied["status"] == "error"
        assert listed.await_count == 1


# =============================================================================
# 4. Intégration LongEngine & GraphBridge
# =============================================================================

@pytest.fixture
def unbound_ingest_bridge(monkeypatch):
    from types import SimpleNamespace
    from live_mem.core import graph_bridge as bridge_module
    from tests.test_write_sink import WriteSinkFakeStorage

    storage = WriteSinkFakeStorage()
    storage.objects["test-space/_meta.json"] = '{"space_id":"test-space","created_at":"2026-09-16T08:00:00+00:00"}'
    settings = Settings(long_embedded_url="http://graph-memory:8002")
    monkeypatch.setattr(bridge_module, "get_storage", lambda: storage)
    monkeypatch.setattr(bridge_module, "get_settings", lambda: settings)
    monkeypatch.setattr(bridge_module, "resolve_embedded_token", lambda *a, **kw: "live-test-secret")
    token_service = MagicMock()
    token_service.register_internal_long_token = AsyncMock(
        return_value={"status": "ok", "current_active": True}
    )
    monkeypatch.setattr("live_mem.core.tokens.get_token_service", lambda: token_service)
    monkeypatch.setattr(
        "live_mem.core.inference_runtime.protected_certification_graph_health_timeout_seconds",
        lambda: None,
    )

    async def call_tool(name, arguments):
        if name == "system_health":
            return {"status": "healthy"}
        if name == "memory_list":
            return {"status": "ok", "memories": []}
        if name == "memory_create":
            return {"status": "created"}
        if name == "memory_ingest_batch_async":
            return {"status": "ok", "items": [{"status": "queued"}]}
        if name == "document_get":
            return {"status": "ok", "document": {"id": "doc-1"}}
        raise AssertionError(name)

    client = MagicMock()
    client.call_tool = AsyncMock(side_effect=call_tool)
    bridge = GraphBridgeService(
        client_factory=lambda *a, **kw: client,
        url_validator=lambda *a, **kw: None,
    )
    return SimpleNamespace(storage=storage, client=client, bridge=bridge)


async def test_unbound_document_list_reports_uninspected_catalogue(unbound_ingest_bridge):
    case = unbound_ingest_bridge
    before = dict(case.storage.objects)
    result = await case.bridge.list_documents('test-space', origin='document', limit=10)
    assert result['status'] == 'not_configured'
    assert result['code'] == 'long_not_bound'
    assert result['space_id'] == 'test-space'
    assert 'graph_connect' not in result['message']
    assert not {'documents', 'count', 'total_count'} & result.keys()
    assert case.storage.objects == before
    case.client.call_tool.assert_not_awaited()


@pytest.mark.parametrize('fault', ['missing_space', 'reserved_space', 'missing_runtime', 'invalid_setup', 'empty_binding', 'broken_reference'])
async def test_document_list_never_labels_invalid_state_as_waiting(unbound_ingest_bridge, monkeypatch, fault):
    from live_mem.core import graph_bridge as bridge_module
    case = unbound_ingest_bridge
    sid = 'test-space'
    if fault == 'missing_space':
        sid = 'absent'
    elif fault == 'reserved_space':
        sid = 'mid_' + 'a' * 40
        case.storage.objects[f'{sid}/_meta.json'] = case.storage.objects['test-space/_meta.json']
    elif fault == 'missing_runtime':
        monkeypatch.setattr(bridge_module.get_settings(), 'long_embedded_url', '')
    elif fault == 'broken_reference':
        monkeypatch.setattr(case.bridge, '_reference_metadata_error', AsyncMock(return_value={'status': 'error', 'message': 'broken reference'}))
    else:
        meta = json.loads(case.storage.objects['test-space/_meta.json'])
        meta['ontology_setup' if fault == 'invalid_setup' else 'graph_memory'] = {'mode': 'invalid'} if fault == 'invalid_setup' else {}
        case.storage.objects['test-space/_meta.json'] = json.dumps(meta)
    before = dict(case.storage.objects)
    result = await case.bridge.list_documents(sid)
    assert result['status'] in ('error', 'not_found')
    assert result.get('code') != 'long_not_bound'
    assert not {'documents', 'count', 'total_count'} & result.keys()
    assert case.storage.objects == before
    case.client.call_tool.assert_not_awaited()


async def test_unbound_archive_job_list_is_normal_waiting_state(unbound_ingest_bridge):
    case = unbound_ingest_bridge
    before = dict(case.storage.objects)
    result = await case.bridge.ingest_list("test-space", archive=True, status="running", limit=10)
    assert result["reason"] == "archive_not_configured"
    assert "graph_connect" not in result.get("message", "")
    assert case.storage.objects == before
    case.client.call_tool.assert_not_awaited()


async def test_unbound_archive_job_list_preserves_reserved_space_guard(unbound_ingest_bridge):
    case = unbound_ingest_bridge
    space_id = "mid_" + "a" * 40
    case.storage.objects[f"{space_id}/_meta.json"] = '{"space_id":"%s","created_at":"2026-09-16T08:00:00+00:00"}' % space_id
    before = dict(case.storage.objects)
    result = await case.bridge.ingest_list(space_id, archive=True)
    assert result["recovery_required"] is True
    assert result.get("reason") != "archive_not_configured"
    assert case.storage.objects == before
    case.client.call_tool.assert_not_awaited()


async def test_unbound_archive_without_embedded_runtime_is_not_a_waiting_state(
    unbound_ingest_bridge, monkeypatch,
):
    from live_mem.core import graph_bridge as bridge_module

    monkeypatch.setattr(bridge_module.get_settings(), "long_embedded_url", "")
    result = await unbound_ingest_bridge.bridge.ingest_list("test-space", archive=True)
    assert result["status"] == "error"
    assert result.get("reason") != "archive_not_configured"
    unbound_ingest_bridge.client.call_tool.assert_not_awaited()


async def test_first_async_ingest_persists_binding_before_projection_and_reads_same_memory(
    unbound_ingest_bridge,
):
    from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL
    from live_mem.core.memory_id import derive_memory_id

    case = unbound_ingest_bridge
    original_call = case.client.call_tool.side_effect

    async def inspect_binding(name, arguments):
        if name == "memory_create":
            await case.storage.put_json(
                "test-space/_meta.json", {
                    "space_id": "test-space", "created_at": "2026-09-16T08:00:00+00:00", "description": "fresh",
                }
            )
        if name == "memory_ingest_batch_async":
            meta = await case.storage.get_json("test-space/_meta.json")
            assert meta["graph_memory"]["token"] == EMBEDDED_TOKEN_SENTINEL
            assert meta["graph_memory"]["memory_id"] == arguments["memory_id"]
            assert meta["description"] == "fresh"
        return await original_call(name, arguments)

    case.client.call_tool.side_effect = inspect_binding
    result = await case.bridge.ingest_async("test-space", documents=[{"filename": "facts.md"}])
    document = await case.bridge.get_document("test-space", source_path="archive/facts.md")

    assert result["status"] == "ok"
    assert document["status"] == "ok"
    reads = [call.args[1] for call in case.client.call_tool.await_args_list
             if call.args[0] == "document_get"]
    assert reads[0]["memory_id"] == derive_memory_id("test-space")
    assert "live-test-secret" not in case.storage.objects["test-space/_meta.json"]


async def test_prepare_ingest_persists_binding_without_submitting_document(unbound_ingest_bridge):
    from live_mem.core.engines.long_engine import LongEngine
    from live_mem.core.memory_id import derive_memory_id

    case = unbound_ingest_bridge
    result = await LongEngine(bridge=case.bridge).prepare_ingest("test-space")
    assert result == {"status": "ok"}
    meta = await case.storage.get_json("test-space/_meta.json")
    assert meta["graph_memory"]["memory_id"] == derive_memory_id("test-space")
    assert not any(call.args[0] == "memory_ingest_batch_async"
                   for call in case.client.call_tool.await_args_list)


@pytest.mark.parametrize("fault", ["removed", "recreated", "rebound", "write_failed", "readback_changed"])
async def test_first_async_ingest_refuses_unverified_or_changed_binding(
    unbound_ingest_bridge, monkeypatch, fault,
):
    case = unbound_ingest_bridge
    original_call = case.client.call_tool.side_effect
    explicit = {"url": "https://example.test/mcp", "token": "operator", "memory_id": "elsewhere"}

    async def change_during_provision(name, arguments):
        if name == "memory_create":
            if fault == "removed":
                await case.storage.delete("test-space/_meta.json")
            elif fault == "recreated":
                await case.storage.put_json(
                    "test-space/_meta.json", {"space_id": "test-space", "created_at": "new"}
                )
            elif fault == "rebound":
                await case.storage.put_json("test-space/_meta.json", {"graph_memory": explicit})
        return await original_call(name, arguments)

    case.client.call_tool.side_effect = change_during_provision
    original_put = case.storage.put_json

    async def faulty_put(key, data):
        if fault == "write_failed":
            raise RuntimeError("do not reflect storage credentials")
        await original_put(key, {**data, "graph_memory": explicit})

    if fault in {"write_failed", "readback_changed"}:
        monkeypatch.setattr(case.storage, "put_json", faulty_put)

    result = await case.bridge.ingest_async("test-space", documents=[{"filename": "facts.md"}])

    assert result["status"] in {"error", "not_found"}
    assert "credentials" not in str(result)
    assert not any(call.args[0] == "memory_ingest_batch_async"
                   for call in case.client.call_tool.await_args_list)
    meta = await case.storage.get_json("test-space/_meta.json")
    if fault == "removed":
        assert meta is None
    elif fault == "recreated":
        assert meta == {"space_id": "test-space", "created_at": "new"}
    elif fault in {"rebound", "readback_changed"}:
        assert meta["graph_memory"] == explicit


async def test_async_ingest_does_not_rewrite_existing_binding(unbound_ingest_bridge, monkeypatch):
    case = unbound_ingest_bridge
    await case.storage.put_json("test-space/_meta.json", {
        "space_id": "test-space", "created_at": "2026-09-16T08:00:00+00:00",
        "graph_memory": {
            "url": "https://example.test/mcp", "token": "operator", "memory_id": "chosen-memory",
        },
    })
    write = AsyncMock(wraps=case.storage.put_json)
    monkeypatch.setattr(case.storage, "put_json", write)
    result = await case.bridge.ingest_async("test-space", documents=[{"filename": "facts.md"}])
    assert result["status"] == "ok"
    write.assert_not_awaited()
    case.client.call_tool.assert_awaited_once_with("memory_ingest_batch_async", {
        "memory_id": "chosen-memory", "documents": [{"filename": "facts.md"}], "replace_existing": False,
    })


@pytest.mark.parametrize("mutation", ["binding", "credential"])
async def test_cancelled_first_ingest_finishes_started_local_mutation(
    unbound_ingest_bridge, monkeypatch, mutation,
):
    import asyncio
    from live_mem.core.tokens import get_token_service

    case = unbound_ingest_bridge
    entered, release, persisted = asyncio.Event(), asyncio.Event(), asyncio.Event()
    owner = case.storage if mutation == "binding" else get_token_service()
    method = "put_json" if mutation == "binding" else "register_internal_long_token"
    original = getattr(owner, method)

    async def delayed_mutation(*args, **kwargs):
        entered.set()
        await release.wait()
        result = await original(*args, **kwargs)
        persisted.set()
        return result

    monkeypatch.setattr(owner, method, delayed_mutation)
    task = asyncio.create_task(case.bridge.ingest_async("test-space", documents=[{"filename": "facts.md"}]))
    await asyncio.wait_for(entered.wait(), timeout=1)
    try:
        task.cancel()
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        assert not task.done(), "the caller released a still-running local mutation"
    finally:
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert persisted.is_set()
    assert not any(call.args[0] == "memory_ingest_batch_async"
                   for call in case.client.call_tool.await_args_list)


@pytest.mark.parametrize("operation", ["connect", "disconnect"])
async def test_graph_binding_changes_wait_for_space_lifecycle(
    unbound_ingest_bridge, monkeypatch, operation,
):
    import asyncio
    from live_mem.core.locks import LockManager, get_lock_manager

    case = unbound_ingest_bridge
    monkeypatch.setattr("live_mem.core.locks._lock_manager", LockManager())
    entered = AsyncMock()
    monkeypatch.setattr("live_mem.core.graph_bridge.assert_space_not_reserved", entered)

    async def change(space_id):
        if operation == "connect":
            return await case.bridge.connect(
                space_id, "http://graph-memory:8002", "operator", "chosen-memory",
            )
        return await case.bridge.disconnect(space_id)

    async with get_lock_manager().space_lifecycle("test-space"):
        task = asyncio.create_task(change("test-space"))
        try:
            await asyncio.sleep(0)
            entered.assert_not_awaited()
            # A pinned projection in one space must not stall another space.
            await asyncio.wait_for(change("other-space"), timeout=1)
            entered.assert_awaited_once_with("other-space")
        finally:
            if task.done():
                await task
    await asyncio.wait_for(task, timeout=1)
    assert entered.await_args_list[-1].args == ("test-space",)


@pytest.mark.asyncio
async def test_long_engine_async_ingest_delegations():
    """Vérifie la délégation fidèle de LongEngine vers GraphBridge."""
    long_eng = get_engine_registry().long_engine()
    bridge = get_graph_bridge()

    with patch.object(bridge, "ingest_async", new_callable=AsyncMock) as mock_async, \
         patch.object(bridge, "ingest_status", new_callable=AsyncMock) as mock_status, \
         patch.object(bridge, "ingest_list", new_callable=AsyncMock) as mock_list, \
         patch.object(bridge, "ingest_cancel", new_callable=AsyncMock) as mock_cancel:

        mock_async.return_value = {"status": "ok", "batch_id": "b-1"}
        mock_status.return_value = {"status": "ok", "job_id": "j-1"}
        mock_list.return_value = {"status": "ok", "jobs": []}
        mock_cancel.return_value = {"status": "ok", "cancelled": True}

        # 1. async
        r1 = await long_eng.ingest_async("test-space", documents=[{"source_path": "a.md"}], options={"replace_existing": True})
        assert r1["status"] == "ok"
        mock_async.assert_called_once_with(space_id="test-space", documents=[{"source_path": "a.md"}], options={"replace_existing": True})
        # #3098: a requester is forwarded verbatim when the tool layer supplies one.
        await long_eng.ingest_async("test-space", documents=[{"source_path": "a.md"}], requested_by="codex")
        assert mock_async.await_args.kwargs == dict(space_id="test-space", documents=[{"source_path": "a.md"}],
                                                    options=None, requested_by="codex")
        mock_async.reset_mock()

        # 2. status
        r2 = await long_eng.ingest_status("test-space", "j-1")
        assert r2["status"] == "ok"
        mock_status.assert_called_once_with(space_id="test-space", job_id="j-1")

        # 3. list
        r3 = await long_eng.ingest_list("test-space", limit=10, offset=5)
        assert r3["status"] == "ok"
        mock_list.assert_called_once_with(space_id="test-space", batch_id=None, status=None, limit=10, offset=5)

        # 4. cancel
        r4 = await long_eng.ingest_cancel("test-space", "j-1")
        assert r4["status"] == "ok"
        mock_cancel.assert_called_once_with(space_id="test-space", job_id="j-1")


@pytest.mark.asyncio
async def test_graph_bridge_calls_real_gm_tool_names():
    """Vérifie que GraphBridge appelle les vrais noms d'outils Graph Memory avec leurs arguments exacts."""
    mock_settings = Settings(long_embedded_enabled=False)
    gm_config = GraphMemoryConfig(url="http://127.0.0.1:8765/mcp", token="secret", memory_id="mem-123")
    from tests.fakes.fake_storage import GraphLongFakeStorage

    with patch("live_mem.core.graph_bridge.get_settings", return_value=mock_settings), \
         patch("live_mem.core.graph_bridge.get_storage", return_value=GraphLongFakeStorage()), \
         patch("live_mem.core.graph_bridge.GraphMemoryClient") as mock_client_cls:

        mock_instance = MagicMock()
        mock_instance.call_tool = AsyncMock(return_value={"status": "ok"})
        mock_client_cls.return_value = mock_instance

        bridge = GraphBridgeService(client_factory=mock_client_cls)
        with patch.object(bridge, "_load_gm_config", new_callable=AsyncMock) as mock_load, \
             patch.object(bridge, "_guard_url", return_value=None):

            mock_load.return_value = (gm_config, None)

            # 1. memory_ingest_batch_async
            await bridge.ingest_async("test-space", documents=[{"filename": "a.md"}], options={"replace_existing": True})
            mock_instance.call_tool.assert_called_with(
                "memory_ingest_batch_async",
                {"memory_id": "mem-123", "documents": [{"filename": "a.md"}], "replace_existing": True},
            )

            # 2. ingest_job_status
            await bridge.ingest_status("test-space", "job-999")
            mock_instance.call_tool.assert_called_with(
                "ingest_job_status",
                {"job_id": "job-999", "expected_memory_id": "mem-123"},
            )

            # 3. ingest_job_list
            await bridge.ingest_list("test-space", limit=20, offset=10)
            mock_instance.call_tool.assert_called_with(
                "ingest_job_list",
                {"memory_id": "mem-123", "limit": 20, "offset": 10},
            )

            # 4. ingest_job_cancel
            await bridge.ingest_cancel("test-space", "job-999")
            mock_instance.call_tool.assert_called_with(
                "ingest_job_cancel",
                {"job_id": "job-999", "expected_memory_id": "mem-123"},
            )

            # 5. memory_ingest_batch_async with ontology option
            await bridge.ingest_async("test-space", documents=[{"filename": "a.md"}], options={"ontology": "cloud"})
            mock_instance.call_tool.assert_called_with(
                "memory_ingest_batch_async",
                {"memory_id": "mem-123", "documents": [{"filename": "a.md"}], "replace_existing": False, "ontology": "cloud"},
            )


@pytest.mark.asyncio
async def test_graph_bridge_async_ingest_ssrf_protection():
    """Vérifie que _guard_url bloque les URL interdites sur les outils d'ingestion asynchrone."""
    mock_settings = Settings(long_embedded_enabled=False)
    blocked_config = GraphMemoryConfig(url="http://169.254.169.254/mcp", token="secret")
    from tests.fakes.fake_storage import GraphLongFakeStorage

    with patch("live_mem.core.graph_bridge.get_settings", return_value=mock_settings), \
         patch("live_mem.core.graph_bridge.get_storage", return_value=GraphLongFakeStorage()), \
         patch("live_mem.core.graph_bridge.GraphMemoryClient") as mock_client_cls:
        bridge = GraphBridgeService(client_factory=mock_client_cls)
        with patch.object(bridge, "_load_gm_config", new_callable=AsyncMock) as mock_load:
            mock_load.return_value = (blocked_config, None)
            res = await bridge.ingest_async("test-space", documents=[{"filename": "a.md"}])
            assert res["status"] == "error"
            assert "not allowed" in res["message"].lower() or "blocked" in res["message"].lower()
            mock_client_cls.assert_not_called()


@pytest.mark.asyncio
async def test_graph_bridge_ingest_status_unlinked_refuses_raw_id_fallback():
    """Un espace non lié ne peut pas lire les jobs d’un identifiant Graph brut homonyme."""
    mock_settings = Settings(
        long_embedded_url="http://127.0.0.1:8765/mcp",
        long_embedded_enabled=True,
    )
    mock_storage = MagicMock()
    mock_storage.get_json = AsyncMock(return_value={"space_id": "test-space"})

    with patch("live_mem.core.graph_bridge.get_settings", return_value=mock_settings), \
         patch("live_mem.core.graph_bridge.get_storage", return_value=mock_storage), \
         patch("live_mem.core.graph_bridge.resolve_embedded_token", return_value="token-123") as mock_tok, \
         patch("live_mem.core.graph_bridge.GraphMemoryClient") as mock_client_cls:

        mock_instance = MagicMock()
        mock_instance.call_tool = AsyncMock(return_value={"status": "ok", "job_id": "j-1", "job_status": "queued"})
        mock_client_cls.return_value = mock_instance

        bridge = GraphBridgeService(client_factory=mock_client_cls)
        with patch.object(bridge, "_load_gm_config", new_callable=AsyncMock) as mock_load, \
             patch.object(bridge, "_guard_url", return_value=None):

            mock_load.return_value = (None, {"status": "error", "message": "Space 'test-space' is not connected to Graph Memory"})
            res = await bridge.ingest_status("test-space", "j-1")
            assert res["status"] == "error"
            mock_client_cls.assert_not_called()
            mock_instance.call_tool.assert_not_called()
            mock_tok.assert_not_called()


# =============================================================================
# 5. Backend Graph Memory MCPServer Server & Memory Scoping Contract
# =============================================================================

@pytest.mark.asyncio
async def test_gm_server_ingest_job_status_and_cancel_memory_scoping():
    """Vérifie que ingest_job_status et ingest_job_cancel rejettent les accès cross-memory via expected_memory_id."""
    from mcp_memory.server import ingest_job_status, ingest_job_cancel

    mock_queue = MagicMock()
    mock_queue.get_job = AsyncMock(return_value={"status": "ok", "job_id": "j-1", "memory_id": "space-A"})
    mock_queue.cancel = AsyncMock(return_value={"status": "ok", "job_id": "j-1"})

    with patch("mcp_memory.core.ingest_queue.get_ingest_queue", return_value=mock_queue), \
         patch("mcp_memory.server.check_memory_access", return_value=None), \
         patch("mcp_memory.server.check_write_permission", return_value=None):

        # 1. Succès quand expected_memory_id correspond
        res_ok = await ingest_job_status(job_id="j-1", expected_memory_id="space-A")
        assert res_ok["status"] == "ok"

        # 2. Rejet quand expected_memory_id ne correspond pas
        res_err = await ingest_job_status(job_id="j-1", expected_memory_id="space-B")
        assert res_err["status"] == "error"
        assert "does not belong to memory" in res_err["message"]

        # 3. Cancel rejeté quand expected_memory_id ne correspond pas
        cancel_err = await ingest_job_cancel(job_id="j-1", expected_memory_id="space-B")
        assert cancel_err["status"] == "error"
        assert "does not belong to memory" in cancel_err["message"]
        mock_queue.cancel.assert_not_called()


# =============================================================================
# 6. Remplacement transactionnel (Safe Replace / Candidate Staging / Atomic Promotion)
# =============================================================================

def _legacy_memory():
    """Memory without a creation-time ontology setup (legacy path)."""
    return MagicMock(ontology="general", ontology_setup_mode=None,
                     ontology_setup_id=None, ontology_setup_yaml=None)


@pytest.fixture
def occurrence_extraction_on(monkeypatch):
    """These pipeline doubles were written for the T03 occurrence path (#999)."""
    from mcp_memory.config import get_settings
    monkeypatch.setattr(get_settings(), "temporal_occurrence_extraction", True)


@pytest.mark.asyncio
@pytest.mark.usefixtures("occurrence_extraction_on")
@pytest.mark.parametrize("source_shape", ["short", "converted_multiline"])
async def test_run_ingest_pipeline_safe_replace_candidate_staging_and_atomic_promotion(source_shape):
    """Vérifie que le candidat est créé sans source_path actif (staging), promu atomiquement, puis l'ancien doc purgé."""
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    from mcp_memory.core.models import ExtractedEntity, ExtractedRelation, ExtractionResult

    execution_order = []

    mock_memory = _legacy_memory()

    mock_graph = MagicMock()
    mock_graph.get_memory = AsyncMock(return_value=mock_memory)

    async def mock_add_doc(*args, **kwargs):
        execution_order.append(("add_document", kwargs.get("doc_id"), kwargs.get("source_path")))
        execution_order.append(("text_record", kwargs.get("extracted_text")))
        return True

    async def mock_promote(*args, **kwargs):
        execution_order.append(("promote_candidate_document", kwargs.get("old_doc_id"), kwargs.get("new_doc_id")))
        return True

    mock_graph.add_document = AsyncMock(side_effect=mock_add_doc)
    mock_graph.promote_candidate_document = AsyncMock(side_effect=mock_promote)
    mock_graph.add_entities_and_relations = AsyncMock(
        return_value={"entities_created": 1, "entities_merged": 0, "relations_created": 1, "relations_merged": 0}
    )
    mock_graph.update_document_ingestion = AsyncMock()

    mock_storage = MagicMock()
    mock_storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/new-doc.md", "size_bytes": 100})

    async def mock_put_text(memory_id, doc_id, text):
        execution_order.append(("put_extracted_text", doc_id, text))
        return f"{memory_id}/extracted_text/{doc_id}.txt"
    mock_storage.put_extracted_text = AsyncMock(side_effect=mock_put_text)

    # Reuse the safe-replace harness with the real extractor/parser. The
    # controlled provider proves the candidate handoff, not semantic quality.
    import hashlib
    import json
    from types import SimpleNamespace
    from mcp_memory.core.extractor import ExtractorService
    unknown = {"status": "unknown", "expression": None, "expression_evidence": [],
               "precision": "unknown", "normalized": None, "anchor": None,
               "anchor_candidates": []}
    fact = {"from_entity": "E1", "to_entity": "E1", "type": "RELATED_TO"}
    body = {"entities": [{"name": "E1", "type": "Other"}], "relations": [fact],
            "temporal_schema_version": 1, "occurrences": [{
                "fact": fact, "fact_evidence": ["p0"], "scope_id": "s0",
                "source_time": unknown, "event_time": unknown, "valid_time": None}]}
    mock_extractor = object.__new__(ExtractorService)
    source_text = "some text" if source_shape == "short" else "Converted paragraph, one line.\n" * 1400
    async def completion(messages, *, response_schema, **validation_options):
        packet = json.loads(messages[1]["content"].split("TEMPORAL_SOURCE_JSON\n", 1)[1])
        passage = next(p for p in packet["passages"] if p["in_slice"])
        row = body["occurrences"][0]
        row["fact_evidence"] = [passage["passage_id"]]
        row["scope_id"] = passage["scope_id"]
        return SimpleNamespace(text=json.dumps(body))
    mock_extractor._complete = AsyncMock(side_effect=completion)

    mock_chunker = MagicMock()
    mock_chunker.chunk_document = MagicMock(return_value=[])

    mock_vector = MagicMock()
    mock_vector.store_chunks = AsyncMock(return_value=0)

    async def mock_delete_everywhere(memory_id, doc_id, **kwargs):
        execution_order.append(("delete_document_everywhere", doc_id))
        return {"neo4j_deleted": True, "qdrant_chunks_deleted": 1, "s3_deleted": True, "errors": []}

    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=mock_graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=mock_storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=mock_extractor), \
         patch("mcp_memory.core.ingest_pipeline._chunker", return_value=mock_chunker), \
         patch("mcp_memory.core.ingest_pipeline._vector_store", return_value=mock_vector), \
         patch("mcp_memory.server._extract_text", return_value=source_text), \
         patch("mcp_memory.core.ingest_pipeline.delete_document_everywhere", side_effect=mock_delete_everywhere):

        res = await run_ingest_pipeline(
            memory_id="test-mem",
            content=b"new content",
            filename="doc.md",
            doc_hash=hashlib.sha256(b"new content").hexdigest(),
            source_path="docs/doc.md",
            replace_doc_id="old-doc-456",
        )

        assert res["status"] == "ok"
        assert mock_storage.upload_document.call_args.kwargs["document_id"] == res["document_id"]
        assert res["purge_status"] == "purged"
        handoff = mock_graph.add_entities_and_relations.call_args.kwargs["extraction"]
        assert handoff.temporal_schema_version == 1
        assert len(handoff.occurrences) == (1 if source_shape == "short" else 2)
        record = handoff.occurrences[0]
        assert record.source_ref.doc_id == res["document_id"]
        assert record.source_ref.memory_id == "test-mem"
        assert record.source_ref.sha256 == hashlib.sha256(b"new content").hexdigest()
        assert record.source_ref.text_sha256 == hashlib.sha256(source_text.encode()).hexdigest()
        assert record.occurrence_id.startswith("occ1:")
        assert handoff.source_text == source_text
        assert handoff.text_provenance["converter_id"].endswith(":md")
        assert handoff.text_provenance["encoding"] == "utf-8"
        assert mock_extractor._complete.await_count == (1 if source_shape == "short" else 2)
        if source_shape == "converted_multiline":
            assert handoff.context_status == "partial"
            assert handoff.context_warnings == ["context_budget_exceeded"]

        # T04b: the exact text is retained under the candidate's derived key
        # before any graph write, and the Document carries its record.
        put = ("put_extracted_text", res["document_id"], source_text)
        add_index = next(i for i, e in enumerate(execution_order) if e[0] == "add_document")
        assert execution_order.index(put) < add_index
        assert execution_order[add_index + 1] == ("text_record", {
            "sha256": hashlib.sha256(source_text.encode()).hexdigest(), "encoding": "utf-8",
            "converter_id": handoff.text_provenance["converter_id"],
            "converter_version": handoff.text_provenance["converter_version"],
            "storage_ref": f"test-mem/extracted_text/{res['document_id']}.txt",
            "occurrences": "extracted"})  # occurrences were requested for this generation (#999)

        # 1. Le candidat DOIT être créé avec source_path=None (staging, pas de conflit d'unicité)
        add_entry = next(e for e in execution_order if e[0] == "add_document")
        assert add_entry[2] is None, f"Candidate doc must be created with source_path=None (got {add_entry[2]})"

        # 2. La promotion atomique DOIT précéder la purge de l'ancien document
        promote_entry = ("promote_candidate_document", "old-doc-456", res["document_id"])
        purge_entry = ("delete_document_everywhere", "old-doc-456")
        assert promote_entry in execution_order
        assert purge_entry in execution_order

        prom_idx = execution_order.index(promote_entry)
        purge_idx = execution_order.index(purge_entry)
        assert prom_idx < purge_idx, f"Promotion ({prom_idx}) must precede post-activation purge ({purge_idx})"


@pytest.mark.asyncio
@pytest.mark.usefixtures("occurrence_extraction_on")
async def test_run_ingest_pipeline_safe_replace_purge_warning_is_observable():
    """Vérifie que les erreurs de purge post-commutation sont capturées et renvoyées (cleanup_pending)."""
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    from mcp_memory.core.models import ExtractedEntity, ExtractedRelation, ExtractionResult

    mock_memory = _legacy_memory()

    mock_graph = MagicMock()
    mock_graph.get_memory = AsyncMock(return_value=mock_memory)
    mock_graph.add_document = AsyncMock()
    mock_graph.promote_candidate_document = AsyncMock(return_value=True)
    mock_graph.add_entities_and_relations = AsyncMock(return_value={})

    mock_storage = MagicMock()
    mock_storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/new.md", "size_bytes": 50})

    mock_extractor = MagicMock()
    mock_extractor.extract_with_ontology_chunked = AsyncMock(
        return_value=ExtractionResult(entities=[], relations=[], summary="S", key_topics=[])
    )

    mock_chunker = MagicMock()
    mock_chunker.chunk_document = MagicMock(return_value=[])

    mock_vector = MagicMock()
    mock_vector.store_chunks = AsyncMock(return_value=0)

    async def mock_delete_with_errors(memory_id, doc_id, **kwargs):
        return {"neo4j_deleted": True, "qdrant_chunks_deleted": 0, "s3_deleted": False, "errors": ["S3 DeleteObject timeout"]}

    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=mock_graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=mock_storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=mock_extractor), \
         patch("mcp_memory.core.ingest_pipeline._chunker", return_value=mock_chunker), \
         patch("mcp_memory.core.ingest_pipeline._vector_store", return_value=mock_vector), \
         patch("mcp_memory.server._extract_text", return_value="some text"), \
         patch("mcp_memory.core.ingest_pipeline.delete_document_everywhere", side_effect=mock_delete_with_errors):

        res = await run_ingest_pipeline(
            memory_id="test-mem",
            content=b"content",
            filename="doc.md",
            doc_hash="sha",
            replace_doc_id="old-doc-456",
        )

        assert res["status"] == "ok"
        assert res["purge_status"] == "cleanup_pending"
        assert "S3 DeleteObject timeout" in res["purge_errors"]


@pytest.mark.parametrize("oversized", [True, False])
@pytest.mark.asyncio
async def test_run_ingest_pipeline_gates_text_size_before_indexing_the_source_off_the_loop(oversized, monkeypatch):
    """#2533 (AUDIT-11-R1): no source index of a text over the extraction ceiling; the index is built off the loop."""
    from mcp_memory.config import get_settings
    from mcp_memory.core import temporal
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    from mcp_memory.core.models import ExtractionResult

    monkeypatch.setattr(get_settings(), "extraction_max_text_length", 20)
    built = []
    real_source = temporal.ExtractionSource

    def source(text, **kwargs):
        try:
            asyncio.get_running_loop()
            built.append("event_loop")
        except RuntimeError:
            built.append("worker")
        return real_source(text, **kwargs)

    monkeypatch.setattr(temporal, "ExtractionSource", source)
    mock_graph = MagicMock()
    mock_graph.get_memory = AsyncMock(return_value=_legacy_memory())
    mock_storage = MagicMock()
    mock_storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/cand.md", "size_bytes": 10})
    mock_storage.delete_document = AsyncMock(return_value=True)
    mock_extractor = MagicMock()
    mock_extractor.extract_with_ontology_chunked = AsyncMock(
        return_value=ExtractionResult(entities=[], relations=[], summary="S", key_topics=[]))
    text = "# h\nline\n" * (5 if oversized else 1)
    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=mock_graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=mock_storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=mock_extractor), \
         patch("mcp_memory.server._extract_text", return_value=text):
        res = await run_ingest_pipeline(memory_id="test-mem", content=b"x", filename="doc.md", doc_hash="a" * 64)

    if oversized:
        assert res["status"] == "error" and "too large for extraction" in res["message"]
        assert built == []
        mock_extractor.extract_with_ontology_chunked.assert_not_called()
        mock_storage.delete_document.assert_awaited_once_with("test-mem", "s3://bucket/cand.md")
    else:
        assert built == ["worker"]
        mock_extractor.extract_with_ontology_chunked.assert_awaited_once()


@pytest.mark.parametrize("fault_stage", ["llm", "embedding", "embedding_provider", "graph_write", "vector_store"])
@pytest.mark.asyncio
async def test_run_ingest_pipeline_safe_replace_fault_injections_preserve_old_document(fault_stage):
    """Vérifie qu'un échec à n'importe quel stade (LLM, embedding, graph, vector) nettoie le candidat sans toucher à l'ancien doc."""
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    from mcp_memory.core.models import ExtractedEntity, ExtractedRelation, ExtractionResult

    deleted_docs = []

    mock_memory = _legacy_memory()

    mock_graph = MagicMock()
    mock_graph.get_memory = AsyncMock(return_value=mock_memory)
    mock_graph.add_document = AsyncMock()
    mock_graph.promote_candidate_document = AsyncMock()

    if fault_stage == "graph_write":
        mock_graph.add_entities_and_relations = AsyncMock(side_effect=RuntimeError("Neo4j Lock Timeout"))
    else:
        mock_graph.add_entities_and_relations = AsyncMock(return_value={})

    mock_storage = MagicMock()
    mock_storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/cand.md", "size_bytes": 100})
    mock_storage.delete_document = AsyncMock(return_value=True)
    mock_storage.put_extracted_text = AsyncMock()

    mock_extractor = MagicMock()
    if fault_stage == "llm":
        mock_extractor.extract_with_ontology_chunked = AsyncMock(side_effect=RuntimeError("LLM 500 error"))
    else:
        mock_extractor.extract_with_ontology_chunked = AsyncMock(
            return_value=ExtractionResult(
                entities=[ExtractedEntity(name="E1", type="Concept", description="D1")],
                relations=[],
                summary="S",
                key_topics=[],
            )
        )

    mock_chunker = MagicMock()
    from mcp_memory.core.models import Chunk
    mock_chunk = Chunk(text="some text", index=0, source_spans=[{"start": 0, "end": 9}])
    mock_chunker.chunk_document = MagicMock(return_value=[mock_chunk])

    mock_embedder = MagicMock()
    if fault_stage == "embedding_provider":
        from hivemind_inference import InferenceError
        failure = InferenceError(category="unavailable", role="embedding",
            provider_id="openai-compatible", adapter_id="openai-compatible",
            retryable=False, correlation_id="embedding-502")
        mock_embedder.embed_texts_result = AsyncMock(side_effect=failure)
    elif fault_stage == "embedding":
        mock_embedder.embed_texts_result = AsyncMock(side_effect=RuntimeError("Embedding Rate Limit"))
    else:
        from hivemind_inference import EmbeddingResult
        mock_embedder.embed_texts_result = AsyncMock(
            return_value=EmbeddingResult(
                vectors=((0.1,)*1536,),
                configured_model="mock",
                model_evidence="configured_only",
                effective_dimensions=1536,
            )
        )

    mock_vector = MagicMock()
    if fault_stage == "vector_store":
        mock_vector.store_chunks = AsyncMock(side_effect=RuntimeError("Qdrant Connection Reset"))
    else:
        mock_vector.store_chunks = AsyncMock(return_value=1)

    async def mock_delete_everywhere(memory_id, doc_id, **kwargs):
        deleted_docs.append(doc_id)
        return {"neo4j_deleted": True, "qdrant_chunks_deleted": 0, "s3_deleted": True, "errors": []}

    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=mock_graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=mock_storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=mock_extractor), \
         patch("mcp_memory.core.ingest_pipeline._chunker", return_value=mock_chunker), \
         patch("mcp_memory.core.ingest_pipeline._embedder", return_value=mock_embedder), \
         patch("mcp_memory.core.ingest_pipeline._vector_store", return_value=mock_vector), \
         patch("mcp_memory.server._extract_text", return_value="some text"), \
         patch("mcp_memory.core.ingest_pipeline.delete_document_everywhere", side_effect=mock_delete_everywhere):

        res = await run_ingest_pipeline(
            memory_id="test-mem",
            content=b"candidate bytes",
            filename="doc.md",
            doc_hash="a" * 64,
            source_path="docs/doc.md",
            replace_doc_id="old-doc-456",
        )

        assert res["status"] == "error"
        if fault_stage == "embedding_provider":
            mock_embedder.embed_texts_result.assert_awaited_once()
            assert res["code"] == "inference_unavailable"
            assert res["inference_error"] == failure.safe_payload()
        if fault_stage == "llm":
            mock_extractor.extract_with_ontology_chunked.assert_awaited_once()
            mock_storage.delete_document.assert_awaited_once_with("test-mem", "s3://bucket/cand.md")
            assert deleted_docs == []
        else:
            if fault_stage in ("embedding", "embedding_provider"):
                mock_embedder.embed_texts_result.assert_awaited_once()
            elif fault_stage == "graph_write":
                mock_graph.add_entities_and_relations.assert_awaited_once()
            else:
                mock_vector.store_chunks.assert_awaited_once()
            candidate = mock_storage.put_extracted_text.call_args.args[1]
            assert deleted_docs == [candidate]
        # L'ancien document ne doit JAMAIS avoir été supprimé ou promu
        assert "old-doc-456" not in deleted_docs
        mock_graph.promote_candidate_document.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.usefixtures("occurrence_extraction_on")
async def test_run_ingest_pipeline_post_promotion_error_preserves_new_active_document():
    """Vérifie qu'une erreur post-promotion (ex: erreur de purge) ne détruit JAMAIS le nouveau document actif."""
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    from mcp_memory.core.models import ExtractionResult

    rolled_back_docs = []

    mock_memory = _legacy_memory()

    mock_graph = MagicMock()
    mock_graph.get_memory = AsyncMock(return_value=mock_memory)
    mock_graph.add_document = AsyncMock()
    mock_graph.promote_candidate_document = AsyncMock(return_value=True)
    mock_graph.add_entities_and_relations = AsyncMock(return_value={})

    mock_storage = MagicMock()
    mock_storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/new.md", "size_bytes": 100})
    mock_storage.delete_document = AsyncMock()

    mock_extractor = MagicMock()
    mock_extractor.extract_with_ontology_chunked = AsyncMock(
        return_value=ExtractionResult(entities=[], relations=[], summary="S", key_topics=[])
    )

    mock_chunker = MagicMock()
    mock_chunker.chunk_document = MagicMock(return_value=[])

    mock_vector = MagicMock()
    mock_vector.store_chunks = AsyncMock(return_value=0)

    async def mock_delete_throws(memory_id, doc_id, **kwargs):
        raise RuntimeError("Post-promotion S3 delete catastrophic failure")

    async def mock_rollback(memory_id, doc_id, *args, **kwargs):
        rolled_back_docs.append(doc_id)
        return {"neo4j_deleted": True}

    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=mock_graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=mock_storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=mock_extractor), \
         patch("mcp_memory.core.ingest_pipeline._chunker", return_value=mock_chunker), \
         patch("mcp_memory.core.ingest_pipeline._vector_store", return_value=mock_vector), \
         patch("mcp_memory.server._extract_text", return_value="some text"), \
         patch("mcp_memory.core.ingest_pipeline.delete_document_everywhere", side_effect=mock_delete_throws), \
         patch("mcp_memory.core.ingest_pipeline._rollback", side_effect=mock_rollback):

        res = await run_ingest_pipeline(
            memory_id="test-mem",
            content=b"content",
            filename="doc.md",
            doc_hash="sha-new",
            source_path="docs/doc.md",
            replace_doc_id="old-doc-456",
        )

        assert res["status"] == "ok"
        assert res["purge_status"] == "cleanup_pending"
        # Le nouveau document actif ne doit JAMAIS être rollbacké
        assert res["document_id"] not in rolled_back_docs


@pytest.mark.asyncio
async def test_ingest_queue_propagates_cleanup_pending_to_job_status():
    """Vérifie que IngestJob et ingest_job_status propagent purge_status et purge_errors."""
    from mcp_memory.core.ingest_queue import IngestQueueService, IngestJob
    from mcp_memory.server import ingest_job_status

    q = IngestQueueService()
    job = IngestJob(
        job_id="job-cleanup-test",
        memory_id="mem-test",
        source_path="docs/doc.md",
        sha256="sha-123",
        filename="doc.md",
    )
    async with q._state_lock:
        q._jobs[job.job_id] = job
        q._apply_result_locked(
            job,
            {
                "status": "ok",
                "document_id": "doc-new-123",
                "purge_status": "cleanup_pending",
                "purge_errors": ["S3 DeleteObject connection reset"],
            },
        )

    with patch("mcp_memory.core.ingest_queue.get_ingest_queue", return_value=q), \
         patch("mcp_memory.server.check_memory_access", return_value=None):

        res = await ingest_job_status(job_id="job-cleanup-test", expected_memory_id="mem-test")
        assert res["status"] == "succeeded"
        assert res["purge_status"] == "cleanup_pending"
        assert res["purge_errors"] == ["S3 DeleteObject connection reset"]


@pytest.mark.asyncio
async def test_run_ingest_pipeline_ambiguous_promotion_reconciliation():
    """Vérifie qu'une exception lors de la promotion avec succès effectif dans Neo4j préserve le document actif."""
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    from mcp_memory.core.models import ExtractionResult

    rolled_back_docs = []

    mock_memory = _legacy_memory()

    mock_graph = MagicMock()
    mock_graph.get_memory = AsyncMock(return_value=mock_memory)
    mock_graph.add_document = AsyncMock()
    mock_graph.promote_candidate_document = AsyncMock(side_effect=RuntimeError("Neo4j TCP connection reset after commit"))
    mock_graph.add_entities_and_relations = AsyncMock(return_value={})

    # Simuler que la relecture après exception confirme que le candidat EST actif dans Neo4j
    async def mock_get_doc_by_source_path(memory_id, source_path):
        return {"id": "cand-doc-999", "ingestion_status": "succeeded"}

    mock_graph.get_document_by_source_path = AsyncMock(side_effect=mock_get_doc_by_source_path)

    mock_storage = MagicMock()
    mock_storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/cand.md", "size_bytes": 100})
    mock_storage.delete_document = AsyncMock()

    mock_extractor = MagicMock()
    mock_extractor.extract_with_ontology_chunked = AsyncMock(
        return_value=ExtractionResult(entities=[], relations=[], summary="S", key_topics=[])
    )
    mock_chunker = MagicMock()
    mock_chunker.chunk_document = MagicMock(return_value=[])
    mock_vector = MagicMock()
    mock_vector.store_chunks = AsyncMock(return_value=0)

    async def mock_rollback(memory_id, doc_id, *args, **kwargs):
        rolled_back_docs.append(doc_id)
        return {"neo4j_deleted": True}

    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=mock_graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=mock_storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=mock_extractor), \
         patch("mcp_memory.core.ingest_pipeline._chunker", return_value=mock_chunker), \
         patch("mcp_memory.core.ingest_pipeline._vector_store", return_value=mock_vector), \
         patch("mcp_memory.server._extract_text", return_value="some text"), \
         patch("mcp_memory.core.ingest_pipeline.delete_document_everywhere", new_callable=AsyncMock), \
         patch("mcp_memory.core.ingest_pipeline._rollback", side_effect=mock_rollback), \
         patch("uuid.uuid4", return_value="cand-doc-999"):

        res = await run_ingest_pipeline(
            memory_id="test-mem",
            content=b"content",
            filename="doc.md",
            doc_hash="sha-cand",
            source_path="docs/doc.md",
            replace_doc_id="old-doc-456",
        )

        assert res["status"] == "ok"
        assert res["document_id"] == "cand-doc-999"
        assert res["purge_status"] == "cleanup_pending"
        assert "cand-doc-999" not in rolled_back_docs


@pytest.mark.asyncio
async def test_run_ingest_pipeline_cancellation_before_promote_cleans_candidate():
    """Vérifie qu'une annulation déclenchée à la frontière before_promote nettoie le candidat sans toucher à l'ancien doc."""
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    from mcp_memory.core.models import ExtractionResult

    rolled_back_docs = []
    deleted_docs = []

    mock_memory = _legacy_memory()

    mock_graph = MagicMock()
    mock_graph.get_memory = AsyncMock(return_value=mock_memory)
    mock_graph.add_document = AsyncMock()
    mock_graph.promote_candidate_document = AsyncMock()
    mock_graph.add_entities_and_relations = AsyncMock(return_value={})

    mock_storage = MagicMock()
    mock_storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/cand.md", "size_bytes": 100})
    mock_storage.delete_document = AsyncMock()

    mock_extractor = MagicMock()
    mock_extractor.extract_with_ontology_chunked = AsyncMock(
        return_value=ExtractionResult(entities=[], relations=[], summary="S", key_topics=[])
    )
    mock_chunker = MagicMock()
    mock_chunker.chunk_document = MagicMock(return_value=[])
    mock_vector = MagicMock()
    mock_vector.store_chunks = AsyncMock(return_value=0)

    # Simuler une annulation demandée
    cancel_count = 0
    def cancel_check():
        nonlocal cancel_count
        cancel_count += 1
        return cancel_count >= 3  # s'active aux frontières

    async def mock_rollback(memory_id, doc_id, *args, **kwargs):
        rolled_back_docs.append(doc_id)
        return {"neo4j_deleted": True}

    async def mock_delete_everywhere(memory_id, doc_id, *args, **kwargs):
        deleted_docs.append(doc_id)
        return {"neo4j_deleted": True}

    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=mock_graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=mock_storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=mock_extractor), \
         patch("mcp_memory.core.ingest_pipeline._chunker", return_value=mock_chunker), \
         patch("mcp_memory.core.ingest_pipeline._vector_store", return_value=mock_vector), \
         patch("mcp_memory.server._extract_text", return_value="some text"), \
         patch("mcp_memory.core.ingest_pipeline.delete_document_everywhere", side_effect=mock_delete_everywhere), \
         patch("mcp_memory.core.ingest_pipeline._rollback", side_effect=mock_rollback):

        res = await run_ingest_pipeline(
            memory_id="test-mem",
            content=b"content",
            filename="doc.md",
            doc_hash="sha-cand",
            source_path="docs/doc.md",
            replace_doc_id="old-doc-456",
            cancel_check=cancel_check,
        )

        assert res["status"] == "cancelled"
        mock_graph.promote_candidate_document.assert_not_called()
        assert "old-doc-456" not in deleted_docs


@pytest.mark.asyncio
async def test_memory_query_filters_by_active_doc_ids():
    """Vérifie que memory_query filtre les recherches vectorielles pour exclure les candidats non promus."""
    from mcp_memory.server import memory_query
    from hivemind_inference import EmbeddingResult

    mock_graph = MagicMock()
    mock_graph.get_active_doc_ids = AsyncMock(return_value=["doc-active-1", "doc-active-2"])
    mock_graph.search_entities = AsyncMock(return_value=[])

    mock_embedder = MagicMock()
    mock_embedder.embed_query_result = AsyncMock(
        return_value=EmbeddingResult(
            vectors=((0.1,)*1536,),
            configured_model="mock",
            model_evidence="configured_only",
            effective_dimensions=1536,
        )
    )

    mock_vector = MagicMock()
    mock_vector.search = AsyncMock(return_value=[])

    with patch("mcp_memory.server.get_graph", return_value=mock_graph), \
         patch("mcp_memory.server.get_embedder", return_value=mock_embedder), \
         patch("mcp_memory.server.get_vector_store", return_value=mock_vector), \
         patch("mcp_memory.server.check_memory_access", return_value=None), \
         patch("mcp_memory.server.validate_memory_id", return_value=None):

        res = await memory_query(memory_id="test-mem", query="test query?")
        assert res["status"] == "ok"
        mock_graph.get_active_doc_ids.assert_called_once_with("test-mem")
        # Vérifier que search a bien reçu la liste des doc_ids actifs
        mock_vector.search.assert_called_once()
        call_kwargs = mock_vector.search.call_args[1]
        assert call_kwargs["doc_ids"] == ["doc-active-1", "doc-active-2"]


@pytest.mark.asyncio
@pytest.mark.usefixtures("occurrence_extraction_on")
async def test_run_ingest_pipeline_with_ontology_override():
    """Vérifie que run_ingest_pipeline utilise l'ontologie fournie en override lors de l'extraction."""
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    from mcp_memory.core.models import ExtractedEntity, ExtractionResult

    mock_memory = _legacy_memory()

    mock_graph = MagicMock()
    mock_graph.get_memory = AsyncMock(return_value=mock_memory)
    mock_graph.add_document = AsyncMock()
    mock_graph.add_entities_and_relations = AsyncMock(return_value={})
    mock_graph.finalize_document = AsyncMock()
    mock_graph.update_document_ingestion = AsyncMock()

    mock_storage = MagicMock()
    mock_storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/doc.md", "size_bytes": 100})

    mock_extractor = MagicMock()
    mock_extractor.extract_with_ontology_chunked = AsyncMock(
        return_value=ExtractionResult(
            entities=[ExtractedEntity(name="App", type="Software", description="An app")],
            relations=[],
            summary="App doc",
            key_topics=["tech"],
        )
    )

    mock_chunker = MagicMock()
    mock_chunker.chunk_document = MagicMock(return_value=[])

    from hivemind_inference import EmbeddingResult
    mock_embedder = MagicMock()
    mock_embedder.embed_texts_result = AsyncMock(
        return_value=EmbeddingResult(
            vectors=((0.1,)*1536,),
            configured_model="mock",
            model_evidence="configured_only",
            effective_dimensions=1536,
        )
    )

    mock_vector = MagicMock()
    mock_vector.store_chunks = AsyncMock(return_value=0)

    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=mock_graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=mock_storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=mock_extractor), \
         patch("mcp_memory.core.ingest_pipeline._chunker", return_value=mock_chunker), \
         patch("mcp_memory.core.ingest_pipeline._embedder", return_value=mock_embedder), \
         patch("mcp_memory.core.ingest_pipeline._vector_store", return_value=mock_vector), \
         patch("mcp_memory.server._extract_text", return_value="some text"):

        res = await run_ingest_pipeline(
            memory_id="test-mem",
            content=b"content",
            filename="doc.md",
            doc_hash="sha",
            ontology="cloud",
        )

        assert res["status"] == "ok"
        mock_extractor.extract_with_ontology_chunked.assert_called_once()
        assert mock_extractor.extract_with_ontology_chunked.call_args[0][1] == "cloud"


# ── #1281: a bridged managed caller's flip runs only under a Core commit ticket ──

class _FakeTicket:
    """Records the barrier calls the pipeline makes around its final flip."""

    def __init__(self, deny=False):
        self.deny, self.calls = deny, []

    async def open(self):
        from mcp_memory.auth.native_reader import TicketDenied
        self.calls.append("open")
        if self.deny:
            raise TicketDenied()
        return self

    async def settled(self, outcome):
        self.calls.append(("settled", outcome))

    async def fenced(self, outcome=None):
        self.calls.append("fenced")


def _pipeline_mocks(promote=True):
    from mcp_memory.core.models import ExtractedEntity, ExtractionResult
    from hivemind_inference import EmbeddingResult
    memory = _legacy_memory()
    graph = MagicMock()
    graph.get_memory = AsyncMock(return_value=memory)
    graph.add_document = AsyncMock()
    graph.add_entities_and_relations = AsyncMock(return_value={})
    graph.promote_candidate_document = AsyncMock(return_value=promote)
    graph.update_document_ingestion = AsyncMock()
    graph.get_document_by_source_path = AsyncMock(return_value=None)
    storage = MagicMock()
    storage.upload_document = AsyncMock(return_value={"uri": "s3://bucket/cand.md", "size_bytes": 100})
    storage.delete_document = AsyncMock(return_value=True)
    extractor = MagicMock()
    extractor.extract_with_ontology_chunked = AsyncMock(return_value=ExtractionResult(
        entities=[ExtractedEntity(name="E1", type="Concept", description="D1")], relations=[], summary="S", key_topics=[]))
    chunk = MagicMock()
    chunk.text = "chunk text"
    chunker = MagicMock()
    chunker.chunk_document = MagicMock(return_value=[chunk])
    embedder = MagicMock()
    embedder.embed_texts_result = AsyncMock(return_value=EmbeddingResult(
        vectors=((0.1,) * 1536,), configured_model="mock", model_evidence="configured_only", effective_dimensions=1536))
    vector = MagicMock()
    vector.store_chunks = AsyncMock(return_value=1)
    return graph, storage, extractor, chunker, embedder, vector


@pytest.mark.asyncio
@pytest.mark.usefixtures("occurrence_extraction_on")
@pytest.mark.parametrize("case", ["replace", "new", "denied", "promote_failed", "cancelled_after_open", "purge_ambiguous",
                                  "promote_failed_rollback_ambiguous"])
async def test_run_ingest_pipeline_flip_runs_only_under_an_allowed_ticket(case):
    from mcp_memory.core.ingest_pipeline import run_ingest_pipeline
    graph, storage, extractor, chunker, embedder, vector = _pipeline_mocks(promote=not case.startswith("promote_failed"))
    deleted = []

    async def delete_everywhere(memory_id, doc_id, **kwargs):
        deleted.append(doc_id)
        if case == "promote_failed_rollback_ambiguous":
            return {"neo4j_deleted": False, "qdrant_chunks_deleted": 0, "s3_deleted": False, "errors": ["qdrant timeout"]}
        if case == "purge_ambiguous" and doc_id == "old-doc":
            return {"neo4j_deleted": True, "qdrant_chunks_deleted": 1, "s3_deleted": False, "errors": ["s3 timeout"]}
        return {"neo4j_deleted": True, "qdrant_chunks_deleted": 1, "s3_deleted": True, "errors": []}

    ticket = _FakeTicket(deny=case == "denied")
    cancel = {"now": False}
    if case == "cancelled_after_open":
        opened = ticket.open
        async def open_then_cancelled():
            result = await opened()
            cancel["now"] = True  # the job is cancelled while the ticket was being granted
            return result
        ticket.open = open_then_cancelled
    with patch("mcp_memory.core.ingest_pipeline._graph", return_value=graph), \
         patch("mcp_memory.core.ingest_pipeline._storage", return_value=storage), \
         patch("mcp_memory.core.ingest_pipeline._extractor", return_value=extractor), \
         patch("mcp_memory.core.ingest_pipeline._chunker", return_value=chunker), \
         patch("mcp_memory.core.ingest_pipeline._embedder", return_value=embedder), \
         patch("mcp_memory.core.ingest_pipeline._vector_store", return_value=vector), \
         patch("mcp_memory.server._extract_text", return_value="some text"), \
         patch("mcp_memory.core.ingest_pipeline.delete_document_everywhere", side_effect=delete_everywhere):
        res = await run_ingest_pipeline(memory_id="test-mem", content=b"bytes", filename="doc.md", doc_hash="sha",
                                        source_path="docs/doc.md", replace_doc_id=None if case == "new" else "old-doc",
                                        commit_ticket=ticket, cancel_check=lambda: cancel["now"])
    succeeded = [c for c in graph.update_document_ingestion.await_args_list if c.kwargs.get("ingestion_status") == "succeeded"]
    if case == "promote_failed_rollback_ambiguous":
        # Failed promotion whose candidate rollback is ambiguous: never fenced, pending.
        assert res["status"] == "error" and not succeeded and ticket.calls == ["open"]
        return
    if case == "purge_ambiguous":
        # The replace is current, but its superseded version's purge is ambiguous: pending.
        assert res["status"] == "ok" and res["purge_status"] == "cleanup_pending" and ticket.calls == ["open"]
        return
    if case == "cancelled_after_open":
        # Cancelled after the ticket opened, before the flip: rolled back and fenced.
        assert res["status"] == "cancelled" and not succeeded and ticket.calls == ["open", "fenced"]
        graph.promote_candidate_document.assert_not_called()
        return
    if case in ("replace", "new"):
        assert res["status"] == "ok"
        assert ticket.calls[0] == "open" and ticket.calls[1][0] == "settled" and len(ticket.calls) == 2
        assert ticket.calls[1][1] == {"memory_id": "test-mem", "document_id": res["document_id"],
                                      "replaced_document_id": None if case == "new" else "old-doc"}
    else:
        # Denied before the flip, or a definitely failed promotion: nothing becomes
        # current, the candidate is rolled back and the old document survives.
        assert res["status"] == "error" and not succeeded and "old-doc" not in deleted and deleted
        if case == "denied":
            assert ticket.calls == ["open"] and res["code"] == "auth17_ticket_denied"
            graph.promote_candidate_document.assert_not_called()
        else:
            assert ticket.calls == ["open", "fenced"]


@pytest.mark.asyncio
async def test_ingest_worker_commits_each_job_under_its_own_caller_without_request_context(monkeypatch):
    from mcp_memory.core import ingest_queue as queue_module
    from mcp_memory.auth.context import current_auth
    seen = []

    async def pipeline(**kwargs):
        ticket = kwargs["commit_ticket"]
        from mcp_memory.auth.session_writer import owner
        seen.append((current_auth.get(), None if ticket is None else (owner(ticket.caller), ticket.actions)))
        return {"status": "ok", "document_id": "doc-" + kwargs["doc_hash"][:4]}

    async def resolve(memory_id, source_path, sha256, replace_existing):
        return {"action": "ingest"}

    monkeypatch.setattr(queue_module, "run_ingest_pipeline", pipeline)
    monkeypatch.setattr(queue_module, "resolve_ingestion", resolve)
    queue = queue_module.IngestQueueService()
    caller = {"agent_id": "a" * 8, "credential_id": "c", "association_revision": 0, "space_id": "s",
              "memory_id": "test-mem", "level": "write", "ingest": True}
    token = current_auth.set({"type": "auth17-bridge", "caller": caller})
    try:
        first = await queue.submit(memory_id="test-mem", content=b"one", filename="a.md", sha256="1111" + "0" * 60,
                                   source_path="a.md", replace_existing=False, commit_caller=caller)
    finally:
        current_auth.reset(token)
    second = await queue.submit(memory_id="test-mem", content=b"two", filename="b.md", sha256="2222" + "0" * 60,
                                source_path="b.md", replace_existing=False)
    for _ in range(200):
        if len(seen) == 2:
            break
        await asyncio.sleep(0.01)
    assert {first["status"], second["status"]} <= {"queued", "running"}
    # The worker never inherits the first submitter's request identity, and only the
    # bridged job carries its caller's ticket.
    assert seen == [(None, ("a" * 8, ("read", "write"))), (None, None)]
    manage_caller = dict(caller, level="manage", agent_id="m" * 8)
    third = await queue.submit(memory_id="test-mem", content=b"three", filename="c.md", sha256="3333" + "0" * 60,
                               source_path="c.md", replace_existing=False, commit_caller=manage_caller)
    for _ in range(200):
        if len(seen) == 3:
            break
        await asyncio.sleep(0.01)
    # Volatile/manage admission keeps the manage level at commit time.
    assert third["status"] in ("queued", "running") and seen[2] == (None, ("m" * 8, ("manage", "read", "write")))
    assert await queue.job_owner(first["job_id"]) == ""
    for submitted, doc in ((first, 'doc-1111'), (third, 'doc-3333')):
        uncertain = await queue.get_job(submitted['job_id'])
        assert uncertain['status'] == 'held' and uncertain['document_id'] == doc
        assert uncertain['error'] == 'auth17_ticket_unavailable'
    assert (await queue.get_job(second['job_id']))['status'] == 'succeeded'
    # #1613: the identical worker retains a human binding without an ambient
    # session or any agent/credential fields. Its original three oracles above
    # continue to qualify the agent and unbound paths.
    browser = dict(session_id="session", user_id="person", binding_id="binding", space_id="s",
                   memory_id="test-mem", operation="long_ingest_async", level="write")
    fourth = await queue.submit(memory_id="test-mem", content=b"four", filename="d.md", sha256="4444" + "0" * 60,
                                source_path="d.md", replace_existing=False, commit_caller=browser,
                                requested_by="user:person")
    for _ in range(200):
        if len(seen) == 4:
            break
        await asyncio.sleep(0.01)
    assert fourth["status"] in ("queued", "running")
    assert seen[3] == (None, ("user:person", ("read", "write")))
    assert await queue.job_owner(fourth["job_id"]) == "user:person"
    # The synthetic pipeline returned an active document without a Core report.
    # Completion must remain uncertain, with its document ID retained.
    unconfirmed = await queue.get_job(fourth["job_id"])
    assert unconfirmed['status'] == 'held' and unconfirmed['document_id'] == 'doc-4444'
    assert unconfirmed['error'] == 'auth17_ticket_unavailable'

    # The same existing worker also retains a capture binding and its uncertain effect.
    capture = dict(kind='mid_capture', space_id='s', preimage_id='s/capture', capture_sha256='e' * 64,
                   memory_id='test-mem', level='write')
    fifth = await queue.submit(memory_id='test-mem', content=b'five', filename='e.md', sha256='5555' + '0' * 60,
                               source_path='e.md', replace_existing=False, commit_caller=capture,
                               requested_by='capture:' + 'e' * 64)
    for _ in range(200):
        if len(seen) == 5:
            break
        await asyncio.sleep(0.01)
    assert seen[4] == (None, ('capture:' + 'e' * 64, ('read', 'write')))
    unconfirmed = await queue.get_job(fifth['job_id'])
    assert unconfirmed['status'] == 'held' and unconfirmed['document_id'] == 'doc-5555'
    assert unconfirmed['error'] == 'auth17_ticket_unavailable'


@pytest.mark.asyncio
async def test_browser_job_ownership_filters_before_pagination_and_coalescing(monkeypatch):
    """#1613 gap: the agent bridge test has no cross-person queue/list oracle."""
    from mcp_memory import server
    from mcp_memory.auth.context import current_auth
    from mcp_memory.core import ingest_queue as module
    from mcp_memory.auth.native_reader import session_caller, NativeReadRefusal
    import json
    from uuid import uuid4

    monkeypatch.setattr(module, "resolve_ingestion", AsyncMock(return_value={"action": "ingest"}))
    queue = module.IngestQueueService()
    monkeypatch.setattr(queue, "_ensure_worker_locked", lambda memory: None)
    monkeypatch.setattr(module, "get_ingest_queue", lambda: queue)
    arguments = dict(memory_id="test-mem", content=b"one", filename="a.md", sha256="1" * 64,
                     source_path="a.md", replace_existing=False)
    first = await queue.submit(**arguments, requested_by="user:person-one")
    same = await queue.submit(**arguments, requested_by="user:person-one")
    other = await queue.submit(**arguments, requested_by="user:person-two")
    assert same["job_id"] == first["job_id"] and same["coalesced"] is True
    assert other["job_id"] != first["job_id"]
    assert await queue.job_owner(first["job_id"]) == "user:person-one"
    auth = dict(type="auth17-session-bridge", memory_ids=["test-mem"], permissions=["read"],
                caller=dict(session_id="s", user_id="person-one"), job_access="own")
    token = current_auth.set(auth)
    try:
        page = await server.ingest_job_list("test-mem", limit=1)
        assert page["total"] == 1 and [job["job_id"] for job in page["jobs"]] == [first["job_id"]]
        assert (await server.ingest_job_status(first["job_id"]))["status"] == "running"
        assert await server.ingest_job_status(other["job_id"]) == {"status": "not_found", "message": "Job not found"}
        assert (await server.ingest_job_status(first["job_id"], expected_memory_id="foreign"))["status"] == "error"
        # Manager status comes only from Core's fresh proof, never a browser argument.
        current_auth.set(dict(auth, job_access="manage"))
        assert (await server.ingest_job_list("test-mem"))["total"] == 2
    finally:
        current_auth.reset(token)
    caller = dict(session_id=str(uuid4()), user_id=str(uuid4()),
                  binding_id=str(uuid4()), space_id="s", memory_id="test-mem")
    assert session_caller(json.dumps(caller).encode()) == caller
    write = dict(caller, operation="long_ingest_async", level="write")
    assert session_caller(json.dumps(write).encode()) == write
    for malformed in (dict(write, operation="short_note"), dict(write, level="read"),
                      dict(write, operation="long_reindex"), dict(write, ingest=True),
                      dict(write, session_id="forged")):
        with pytest.raises(NativeReadRefusal):
            session_caller(json.dumps(malformed).encode())


def _bridge_auth(level="write", ingest=False, agent="a" * 8):
    caller = {"agent_id": agent, "credential_id": "c", "association_revision": 0, "space_id": "s",
              "memory_id": "test-mem", "level": level, "ingest": ingest}
    return {"type": "auth17-bridge", "client_name": agent, "memory_ids": ["test-mem"],
            "permissions": ["read", "write"] + (["manage"] if level == "manage" else []), "caller": caller}


@pytest.mark.asyncio
@pytest.mark.parametrize('memory,archive_allowed', [
    ('test-mem', True), ('mid_verified', True), ('foreign', True), ('mid_verified', False)])
async def test_reader_job_status_uses_current_proven_memories(monkeypatch, memory, archive_allowed):
    """#1924: the job handler uses both proved namespaces, without exposing other jobs."""
    from mcp_memory import server
    from mcp_memory.auth.context import current_auth
    from mcp_memory.core import ingest_queue as module

    monkeypatch.setattr(module, 'resolve_ingestion', AsyncMock(return_value={'action': 'ingest'}))
    queue = module.IngestQueueService()
    monkeypatch.setattr(queue, '_ensure_worker_locked', lambda selected: None)
    monkeypatch.setattr(module, 'get_ingest_queue', lambda: queue)
    job = await queue.submit(memory_id=memory, content=b'source', filename='a.md',
        sha256='1' * 64, source_path='a.md', replace_existing=False)
    before = await queue.get_job(job['job_id'])
    auth = _bridge_auth(level='read')
    auth.update(permissions=['read'], memory_ids=['test-mem'] + (['mid_verified'] if archive_allowed else []))
    token = current_auth.set(auth)
    try:
        result = await server.ingest_job_status(job['job_id'], expected_memory_id=memory)
        if memory in auth['memory_ids']:
            assert result == before and result['status'] == 'running'
            assert result['job_id'] == job['job_id'] and result['memory_id'] == memory
            wrong = await server.ingest_job_status(job['job_id'], expected_memory_id='wrong-target')
            assert wrong['status'] == 'error' and 'does not belong to memory' in wrong['message']
        else:
            assert result == {'status': 'not_found', 'message': 'Job not found'}
        assert await queue.get_job(job['job_id']) == before
    finally:
        current_auth.reset(token)


@pytest.mark.asyncio
@pytest.mark.parametrize('actor', ['agent', 'session'])
async def test_bridged_graph_handlers_enforce_ingestion_binding_cancel_ownership_and_reindex_level(monkeypatch, actor):
    from mcp_memory import server
    from mcp_memory.auth.context import current_auth
    from mcp_memory.core import ingest_queue as queue_module
    from mcp_memory.core import reindex as reindex_module
    cancelled, reindexed = [], []
    report_confirmed = True
    def auth(level='write', ingest=False, agent='a' * 8):
        value = _bridge_auth(level, ingest, agent)
        if actor == 'session':
            value.update(type='auth17-session-bridge', job_access='manage' if level == 'manage' else 'own')
            value['caller'] = dict(session_id='session', user_id=agent, binding_id='binding',
                space_id='s', memory_id='test-mem', level=level,
                operation='long_reindex' if level == 'manage' else 'long_ingest_cancel')
        return value

    class Queue:
        async def get_job(self, job_id):
            return {"status": "queued", "job_id": job_id, "memory_id": "test-mem"}
        async def job_owner(self, job_id):
            return ('user:' if actor == 'session' else '') + "o" * 8
        async def cancel(self, job_id):
            cancelled.append(job_id)
            return {"status": "cancelled", "job_id": job_id}
        async def submit(self, **kwargs):
            raise AssertionError("no admission without a valid ingestion binding and document")

    class Service:
        async def reindex(self, memory_id, **kwargs):
            reindexed.append(kwargs["commit_ticket"].actions)
            kwargs['commit_ticket'].confirmed = report_confirmed
            return {"status": "ok", "activated": True, "phase": "verified"}

    monkeypatch.setattr(queue_module, "get_ingest_queue", lambda: Queue())
    monkeypatch.setattr(reindex_module, "get_reindex_service", lambda: Service())
    async def as_caller(auth, call):
        token = current_auth.set(auth)
        try:
            return await call()
        finally:
            current_auth.reset(token)
    docs = [{"content_base64": "aGk=", "filename": "a.md", "source_path": "a.md", "sha256": "0" * 64}]
    if actor == 'agent':
        result = await as_caller(auth(), lambda: server.memory_ingest_batch_async("test-mem", docs))
        assert result == {"status": "error", "message": "auth17_bridge_refused"}
    # A writer cannot cancel another agent's job (same answer as an unknown job); its own or manage can.
    assert (await as_caller(auth(), lambda: server.ingest_job_cancel("job-1")))["status"] == "not_found"
    assert (await as_caller(auth(agent="o" * 8), lambda: server.ingest_job_cancel("job-2")))["status"] == "cancelled"
    assert (await as_caller(auth("manage"), lambda: server.ingest_job_cancel("job-3")))["status"] == "cancelled"
    assert cancelled == ["job-2", "job-3"]
    assert (await as_caller(auth(), lambda: server.memory_reindex("test-mem")))["status"] == "error"
    assert (await as_caller(auth("manage"), lambda: server.memory_reindex("test-mem")))["status"] == "ok"
    assert reindexed == [("manage", "read", "write")]
    if actor == 'session':
        report_confirmed = False
        uncertain = await as_caller(auth('manage'), lambda: server.memory_reindex('test-mem'))
        assert uncertain['status'] == 'error' and uncertain['code'] == 'auth17_ticket_unavailable'
        assert uncertain['completion_uncertain'] is True and uncertain['activated'] is True
    if actor == 'agent':
        from mcp_memory.auth import native_reader
        opened = []
        def forbidden_commit(caller):
            opened.append(caller)
            raise AssertionError('invalid shell must never open a ticket')
        monkeypatch.setattr(native_reader, 'caller_commit', forbidden_commit)
        wrong = await as_caller(auth(ingest=True), lambda: server.memory_create(
            'test-mem', 'Wrong shell name', 'general', "Embedded long memory for Hivemind space 's'",
            ontology_setup_mode='automatic'))
        assert wrong == {'status': 'error', 'message': 'auth17_bridge_refused'}
        assert opened == []
        # The bound ingestion operation reaches validation; malformed source
        # hashes still refuse before queue admission or backend writes.
        from types import SimpleNamespace
        monkeypatch.setattr(server, 'get_graph', lambda: SimpleNamespace(get_memory=AsyncMock(return_value=None)))
        auto = await as_caller(auth(ingest=True), lambda: server.memory_ingest_batch_async("test-mem", docs, ontology="auto"))
        assert auto['status'] == 'error' and auto['code'] == 'invalid_automatic_batch'


@pytest.mark.asyncio
async def test_legacy_graph_refuses_a_bridged_caller_instead_of_committing_without_tickets(monkeypatch):
    """#1281: only native Graph has the ticket barrier; a legacy Graph never serves the binding."""
    from types import SimpleNamespace
    from mcp_memory.auth import middleware as graph_middleware
    reached, sent = [], []
    async def app(scope, receive, send):
        reached.append(scope["path"])
    settings = SimpleNamespace(admin_bootstrap_key="bootstrap-test-only", hivemind_auth_core_url=None,
                               hivemind_auth_deployment_id=None, hivemind_auth_transport_token=None,
                               graph_auth_mode="legacy")  # #2776: declared, never inferred
    monkeypatch.setattr(graph_middleware, "get_settings", lambda: settings)
    middleware = graph_middleware.AuthMiddleware(app)
    async def receive():
        return {"type": "http.request", "body": b""}
    async def send(message):
        sent.append(message)
    scope = {"type": "http", "method": "POST", "path": "/mcp", "client": ("10.0.0.1", 1),
             "headers": [(b"authorization", b"Bearer bootstrap-test-only"), (b"x-hivemind-auth17-caller", b"{}")]}
    await middleware(scope, receive, send)
    assert reached == [] and sent[0]["status"] == 403 and b"auth17_bridge_refused" in sent[1]["body"]


async def test_managed_graph_mutation_reaches_only_an_existing_embedded_binding(unbound_ingest_bridge):
    """#1281: no provisioning, no explicit (external) binding; the embedded memory joins the binding."""
    import json as _json
    from live_mem.auth.context import graph_caller, graph_caller_scope
    from live_mem.core.memory_id import derive_memory_id
    case = unbound_ingest_bridge
    caller = {"agent_id": "a" * 8, "credential_id": "c", "association_revision": 0, "space_id": "test-space",
              "level": "write", "ingest": True}
    docs = [{"source_path": "a.md", "content_base64": "aGk=", "filename": "a.md", "sha256": "0" * 64}]
    with graph_caller_scope(caller):
        unbound = await case.bridge.ingest_async("test-space", documents=docs)
    assert unbound["status"] == "error" and "not connected" in unbound["message"]
    case.client.call_tool.assert_not_awaited()
    meta = _json.loads(case.storage.objects["test-space/_meta.json"])
    meta["graph_memory"] = {"url": "https://external.example/mcp", "token": "operator-test-only", "memory_id": "ext"}
    case.storage.objects["test-space/_meta.json"] = _json.dumps(meta)
    with graph_caller_scope(caller):
        explicit = await case.bridge.ingest_async("test-space", documents=docs)
    assert explicit["code"] == "auth17_remote_unqualified"
    case.client.call_tool.assert_not_awaited()
    seen = []
    async def call_tool(name, arguments):
        seen.append((name, graph_caller()))
        return {"status": "ok", "items": [{"status": "queued"}]}
    case.client.call_tool = AsyncMock(side_effect=call_tool)
    memory = derive_memory_id("test-space")
    meta["graph_memory"] = {"url": "http://graph-memory:8002", "binding": "embedded", "memory_id": memory}
    case.storage.objects["test-space/_meta.json"] = _json.dumps(meta)
    with graph_caller_scope(caller):
        await case.bridge.ingest_async("test-space", documents=docs)
        assert graph_caller() == dict(caller, memory_id=memory)
    assert seen and all(bound == dict(caller, memory_id=memory) for _, bound in seen)
    assert graph_caller() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome,calls", [
    ({"neo4j_deleted": True, "qdrant_chunks_deleted": 1, "s3_deleted": True, "errors": []},
     ["open", ("settled", {"memory_id": "test-mem", "deleted_document_id": "doc-1"})]),
    # A backend error (a lost response may still land) is not proof of absence: pending.
    ({"neo4j_deleted": False, "qdrant_chunks_deleted": 0, "s3_deleted": False, "errors": ["timeout"]}, ["open"]),
    # Every backend answered and nothing existed: fenced.
    ({"neo4j_deleted": False, "qdrant_chunks_deleted": 0, "s3_deleted": False, "errors": []}, ["open", "fenced"]),
    # Graph commit confirmed but another backend ambiguous (S3 timeout): pending, never settled.
    ({"neo4j_deleted": True, "qdrant_chunks_deleted": 1, "s3_deleted": False, "errors": ["s3 timeout"]}, ["open"]),
    # Partial effect without the graph commit: unreported, the ticket stays pending.
    ({"neo4j_deleted": False, "qdrant_chunks_deleted": 2, "s3_deleted": False, "errors": ["x"]}, ["open"]),
    ({"neo4j_deleted": False, "qdrant_chunks_deleted": 2, "s3_deleted": False, "errors": []}, ["open"]),
])
async def test_bridged_document_delete_reports_only_what_it_knows(monkeypatch, outcome, calls):
    from mcp_memory import server
    from mcp_memory.auth import native_reader
    from mcp_memory.auth.context import current_auth
    ticket = _FakeTicket()
    monkeypatch.setattr(native_reader, "bridge_commit", lambda: ticket)
    async def delete_everywhere(memory_id, doc_id, **kwargs):
        return dict(outcome)
    monkeypatch.setattr("mcp_memory.core.ingest_pipeline.delete_document_everywhere", delete_everywhere)
    token = current_auth.set(_bridge_auth())
    try:
        await server.document_delete("test-mem", "doc-1")
    finally:
        current_auth.reset(token)
    assert ticket.calls == calls
