# -*- coding: utf-8 -*-
"""
Tests unitaires et d'intégration pour le catalogue documentaire et l'index SHA-256 (Issue #464).

Vérifie :
1. Enregistrement MCPServer des 2 nouveaux outils :
   - long_document_list
   - long_document_get
2. Gouvernance Auth & Contrôle d'accès :
   - Rejet unauthenticated fail-closed.
   - Rejet unauthorized space fail-closed.
   - Autorisation avec permission 'read'.
3. Validation des entrées et typage strict :
   - Bornes de pagination sur limit (1..100) et offset (>= 0).
   - Exigence d'au moins un de 'document_id' ou 'source_path' sur long_document_get.
   - Rejet direct-dispatch des types invalides pour include_content (ex: "false", 123).
4. Délégations LongEngine et GraphBridge :
   - Délégations fidèles de LongEngine vers GraphBridge.
   - Alignement avec les outils MCPServer Graph Memory :
     * document_list(memory_id, limit, offset, status, query)
     * document_get(memory_id, document_id, source_path, include_content)
   - Résolution unlinked space en fallback sur runtime embarqué pour la lecture.
   - Protection anti-SSRF via _guard_url.
   - Projection propre cachant les secrets d'infrastructure (uri, memory_id interne).
   - Projection fidèle des champs de contenu (content, content_format, content_base64, content_note).
   - Résolution atomique unique isolée (_resolve_read_client_and_memory) sur toutes les opérations de lecture.
5. GraphService & Support d'inventaire complet :
   - get_documents_meta retourne bien le dictionnaire de métadonnées.
   - list_documents_catalog sans limit (limit=None) génère un Cypher sans SKIP/LIMIT (inventaire complet).
   - Validation mutationnelle stricte de la clause Cypher (ORDER BY d.ingested_at DESC, d.id ASC SKIP $offset LIMIT $limit) et du dictionnaire exhaustif de paramètres.
"""

import base64
import hashlib
import json
from io import BytesIO
import sys
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch, MagicMock


import pytest

from mcp.server.mcpserver import MCPServer
from live_mem.tools import register_all_tools, call_tool_direct
from live_mem.auth.context import current_token_info
from live_mem.core.engines import get_engine_registry
from live_mem.core.graph_bridge import GraphBridgeService, get_graph_bridge
from live_mem.core.models import GraphMemoryConfig
from tests.fakes.neo4j_fakes import bind_fake_neo4j


@pytest.mark.parametrize("fallback", [False, True])
@pytest.mark.parametrize(("query", "identifiers"), [
    ("Quelle validation pour le dossier #7 ?", {"7"}),
    ("Comment la demande #395 et le changement #411 ont-ils été validés ?", {"395", "411"}),
    ("Quel logiciel utilise le matériel R9700 ?", {"r9700"}),
    ("Quel changement correspond à a8d44a2d0a70ca1a83698b44130dce1351de991f ?", {"a8d44a2d0a70ca1a83698b44130dce1351de991f"}),
])
async def test_graph_entity_search_preserves_numeric_identifiers(query, identifiers, fallback, capfd):
    import re
    from mcp_memory.core.graph import GraphService
    service = GraphService()
    service._fulltext_index_ready = True
    with patch.object(service, "_search_fulltext", new_callable=AsyncMock) as fulltext, \
         patch.object(service, "_search_contains", new_callable=AsyncMock) as contains:
        fulltext.return_value = [] if fallback else [{"name": "Matching entity"}]
        contains.return_value = [{"name": "Matching entity"}]
        result = await service.search_entities("mem-search", query, limit=8)
    assert result == [{"name": "Matching entity"}]
    assert identifiers <= set(fulltext.await_args.args[1])
    assert fulltext.await_args.args[0] == "mem-search" and fulltext.await_args.args[2] == 8
    if fallback:
        assert identifiers <= set(contains.await_args.args[1])
        assert identifiers <= set(contains.await_args.args[2])
        assert contains.await_args.args[0] == "mem-search" and contains.await_args.args[3] == 8
    else:
        contains.assert_not_awaited()
    # #2530: the query, its tokens and matched entity names never reach ordinary logs.
    logs = capfd.readouterr().err.lower()
    assert "matching entity" not in logs
    for word in re.findall(r"[a-zA-ZÀ-ÿ0-9]+", query.lower()):
        if len(word) > 3:
            assert word not in logs, word


async def test_catalog_text_query_uses_neo4j_parameter_mapping():
    """AsyncSession.run names its first argument query: kwargs cannot reuse it."""
    from mcp_memory.core.graph import GraphService
    service = GraphService()
    calls = []
    count_result = MagicMock()
    count_result.single = AsyncMock(return_value={"total_count": 0})
    documents_result = MagicMock()
    documents_result.__aiter__.return_value = []

    async def run(query, parameters=None, **kwargs):
        calls.append((query, parameters, kwargs))
        return count_result if len(calls) == 1 else documents_result

    session = SimpleNamespace(run=run)
    with patch.object(service, "session") as context:
        context.return_value.__aenter__.return_value = session
        result = await service.list_documents_catalog("mem-query", query="  progress  ", status="succeeded", limit=8, offset=0)
    assert result["total_count"] == 0
    assert len(calls) == 2
    for cypher, parameters, kwargs in calls:
        assert "$query" in cypher
        assert parameters == {"memory_id": "mem-query", "query": "progress", "status": "succeeded", "limit": 8, "offset": 0}
        assert kwargs == {}


@pytest.fixture(autouse=True)
def isolated_bridge_storage(monkeypatch):
    # Public reads now inspect the optional local archive marker as well.
    from tests.fakes import GraphLongFakeStorage
    storage = GraphLongFakeStorage()
    monkeypatch.setattr("live_mem.core.graph_bridge.get_storage", lambda: storage)


@pytest.fixture(autouse=True)
def fake_neo4j(monkeypatch, mock_gm_env):
    # The neo4j driver is a service-runtime dependency absent from the root test
    # environment. Bind a per-test fake on the graph module instead of mutating
    # sys.modules at import time, which leaked into every later test module.
    return bind_fake_neo4j(
        monkeypatch,
        graph_database=MagicMock(),
        driver=MagicMock(),
        session=MagicMock(),
        query=MagicMock(),
    )


@pytest.fixture(autouse=True)
def mock_gm_env(monkeypatch):
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://127.0.0.1:9000")
    monkeypatch.setenv("S3_BUCKET_NAME", "test-bucket")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "mock-s3-key")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "mock-s3-secret")
    monkeypatch.setenv("NEO4J_PASSWORD", "mock-neo4j-pass")


@pytest.fixture
def mcp_server():
    mcp = MCPServer("test-doc-catalog-mcp")
    register_all_tools(mcp)
    return mcp


def _token(name="test", perms=None, spaces=None):
    return {
        "client_name": name,
        "token_hash": f"sha256:{name}",
        "permissions": perms if perms is not None else ["read"],
        "allowed_resources": spaces if spaces is not None else ["test-space"],
    }


# ─────────────────────────────────────────────────────────────
# 1. Enregistrement MCPServer
# ─────────────────────────────────────────────────────────────

def test_document_catalog_tools_registered(mcp_server):
    tools = mcp_server._tool_manager._tools
    assert "long_document_list" in tools
    assert "long_document_get" in tools


# ─────────────────────────────────────────────────────────────
# 2. Gouvernance Auth & Contrôle d'accès
# ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_document_list_unauthenticated_fails_closed():
    tok = current_token_info.set(None)
    try:
        res = await call_tool_direct("long_document_list", {"space_id": "test-space"})
        assert res["status"] == "error"
        assert "Authentication required" in res["message"] or "Access denied" in res["message"]
    finally:
        current_token_info.reset(tok)


@pytest.mark.asyncio
async def test_document_get_unauthenticated_fails_closed():
    tok = current_token_info.set(None)
    try:
        res = await call_tool_direct(
            "long_document_get",
            {"space_id": "test-space", "source_path": "/docs/test.md"},
        )
        assert res["status"] == "error"
        assert "Authentication required" in res["message"] or "Access denied" in res["message"]
    finally:
        current_token_info.reset(tok)


@pytest.mark.asyncio
async def test_document_list_unauthorized_space_fails_closed():
    tok = current_token_info.set(_token(spaces=["other-space"]))
    try:
        res = await call_tool_direct("long_document_list", {"space_id": "test-space"})
        assert res["status"] == "error"
        assert "Access denied" in res["message"]
    finally:
        current_token_info.reset(tok)


# ─────────────────────────────────────────────────────────────
# 3. Validation des entrées et typage strict
# ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_document_list_limit_and_offset_bounds():
    tok = current_token_info.set(_token(spaces=["test-space"]))
    try:
        # Limit out of bounds (< 1)
        res = await call_tool_direct("long_document_list", {"space_id": "test-space", "limit": 0})
        assert res["status"] == "error"
        assert "limit must be an integer between 1 and 100" in res["message"]

        # Limit out of bounds (> 100)
        res = await call_tool_direct("long_document_list", {"space_id": "test-space", "limit": 101})
        assert res["status"] == "error"
        assert "limit must be an integer between 1 and 100" in res["message"]

        # Offset negative (< 0)
        res = await call_tool_direct("long_document_list", {"space_id": "test-space", "offset": -1})
        assert res["status"] == "error"
        assert "offset must be a non-negative integer" in res["message"]
    finally:
        current_token_info.reset(tok)


@pytest.mark.asyncio
async def test_document_get_requires_identifier_or_path():
    tok = current_token_info.set(_token(spaces=["test-space"]))
    try:
        res = await call_tool_direct("long_document_get", {"space_id": "test-space"})
        assert res["status"] == "error"
        assert "At least one of 'document_id' or 'source_path' must be provided" in res["message"]
    finally:
        current_token_info.reset(tok)


@pytest.mark.asyncio
async def test_document_get_rejects_non_boolean_include_content():
    tok = current_token_info.set(_token(spaces=["test-space"]))
    try:
        res = await call_tool_direct(
            "long_document_get",
            {
                "space_id": "test-space",
                "source_path": "/docs/test.md",
                "include_content": "false",
            },
        )
        # #2476: /api/tool now refuses a wrong type with the tool's model,
        # before the handler, naming the argument.
        assert res == {"status": "error", "code": "invalid_arguments",
                       "message": "Invalid tool arguments", "arguments": ["include_content"]}

        res2 = await call_tool_direct(
            "long_document_get",
            {
                "space_id": "test-space",
                "source_path": "/docs/test.md",
                "include_content": 123,
            },
        )
        assert res2 == res
    finally:
        current_token_info.reset(tok)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, "RAW", "html", 1])
async def test_document_get_refuses_invalid_content_format_before_engine(value, monkeypatch):
    from live_mem.core import engines
    lookup = MagicMock(side_effect=AssertionError("invalid format reached engine"))
    monkeypatch.setattr(engines, "get_engine_registry", lookup)
    tok = current_token_info.set(_token(spaces=["test-space"]))
    try:
        result = await call_tool_direct("long_document_get", {
            "space_id": "test-space", "source_path": "/docs/test.md", "content_format": value,
        })
        if isinstance(value, str):
            assert result == {"status": "error", "message": "content_format must be 'text' or 'raw'"}
        else:  # #2476: a wrong type is refused by the tool's model first.
            assert result == {"status": "error", "code": "invalid_arguments",
                              "message": "Invalid tool arguments", "arguments": ["content_format"]}
        lookup.assert_not_called()
    finally:
        current_token_info.reset(tok)


# ─────────────────────────────────────────────────────────────
# 4. Délégations LongEngine et GraphBridge
# ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_long_engine_delegates_list_documents():
    mock_bridge = MagicMock()
    mock_bridge.list_documents = AsyncMock(return_value={"status": "ok", "documents": [], "total_count": 0})
    from live_mem.core.engines.long_engine import LongEngine

    engine = LongEngine(bridge=mock_bridge)
    res = await engine.list_documents(
        space_id="test-space",
        limit=20,
        offset=5,
        status="succeeded",
        query="report",
    )
    assert res["status"] == "ok"
    mock_bridge.list_documents.assert_awaited_once_with(
        space_id="test-space",
        limit=20,
        offset=5,
        status="succeeded",
        query="report",
    )


@pytest.mark.asyncio
async def test_long_engine_delegates_get_document():
    mock_bridge = MagicMock()
    mock_bridge.get_document = AsyncMock(return_value={"status": "ok", "document": {"document_id": "doc1"}})
    from live_mem.core.engines.long_engine import LongEngine

    engine = LongEngine(bridge=mock_bridge)
    res = await engine.get_document(
        space_id="test-space",
        document_id="doc1",
        source_path="/docs/file.pdf",
        include_content=True,
    )
    assert res["status"] == "ok"
    mock_bridge.get_document.assert_awaited_once_with(
        space_id="test-space",
        document_id="doc1",
        source_path="/docs/file.pdf",
        include_content=True,
        content_format="text",
    )


@pytest.mark.asyncio
async def test_graph_bridge_list_documents_calls_mcp_and_projects_clean_schema():
    bridge = GraphBridgeService()
    mock_client = MagicMock()
    mock_client.call_tool = AsyncMock(return_value={
        "status": "ok",
        "memory_id": "secret-backend-id",
        "total_count": 1,
        "limit": 50,
        "offset": 0,
        "documents": [
            {
                "id": "doc1",
                "filename": "guide.md",
                "uri": "s3://secret-bucket/guide.md",
                "hash": "abc123sha",
                "source_path": "/docs/guide.md",
                "status": "succeeded",
            }
        ],
    })

    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(mock_client, "test-space", None))):
        res = await bridge.list_documents(
            space_id="test-space",
            limit=10,
            offset=0,
            status="succeeded",
            query="guide",
        )
        assert res["status"] == "ok"
        assert res["space_id"] == "test-space"
        assert "memory_id" not in res  # Verifying no backend memory_id leak
        assert res["total_count"] == 1
        assert len(res["documents"]) == 1
        doc = res["documents"][0]
        assert doc["document_id"] == "doc1"
        assert doc["sha256"] == "abc123sha"
        assert "uri" not in doc  # Verifying no s3 uri leak
        mock_client.call_tool.assert_awaited_once_with(
            "document_list",
            {
                "memory_id": "test-space",
                "limit": 10,
                "offset": 0,
                "status": "succeeded",
                "query": "guide",
            },
        )


@pytest.mark.asyncio
async def test_graph_bridge_get_document_calls_mcp_and_projects_clean_schema():
    bridge = GraphBridgeService()
    mock_client = MagicMock()
    mock_client.call_tool = AsyncMock(return_value={
        "status": "ok",
        "memory_id": "secret-backend-id",
        "document": {
            "id": "doc1",
            "filename": "guide.md",
            "uri": "s3://secret-bucket/guide.md",
            "sha256": "abc123sha",
            "source_path": "/docs/guide.md",
            "status": "succeeded",
        },
    })

    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(mock_client, "test-space", None))):
        res = await bridge.get_document(
            space_id="test-space",
            source_path="/docs/guide.md",
            include_content=False,
        )
        assert res["status"] == "ok"
        assert res["space_id"] == "test-space"
        assert "memory_id" not in res
        assert res["document"]["sha256"] == "abc123sha"
        assert "uri" not in res["document"]
        mock_client.call_tool.assert_awaited_once_with(
            "document_get",
            {
                "memory_id": "test-space",
                "source_path": "/docs/guide.md",
                "include_content": False,
                "content_format": "text",
            },
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["document", "mid_archive"])
async def test_scoped_document_read_never_checks_other_corpus(origin):
    bridge = GraphBridgeService()
    reply = {"status": "error", "message": "Document 'same-id' not found"}
    client = MagicMock(call_tool=AsyncMock(return_value=reply))
    primary = AsyncMock(return_value=(client, "documentary", None))
    archive = AsyncMock(return_value=(client, "archive", None))
    with patch.object(bridge, "_resolve_read_client_and_memory", primary), \
         patch.object(bridge, "_optional_archive_reader", archive):
        result = await bridge.get_document("test-space", document_id="same-id", origin=origin)
    assert result == reply
    expected = "archive" if origin == "mid_archive" else "documentary"
    client.call_tool.assert_awaited_once_with("document_get", {
        "memory_id": expected, "document_id": "same-id", "include_content": False, "content_format": "text",
    })
    (archive if origin == "mid_archive" else primary).assert_awaited_once_with("test-space")
    (primary if origin == "mid_archive" else archive).assert_not_awaited()


@pytest.mark.asyncio
async def test_graph_bridge_get_document_projects_extracted_content_fields():
    """Vérifie que GraphBridge projette fidèlement le contenu extrait de Graph Memory (R1-03)."""
    bridge = GraphBridgeService()
    mock_client = MagicMock()
    mock_client.call_tool = AsyncMock(return_value={
        "status": "ok",
        "memory_id": "secret-backend-id",
        "document": {
            "id": "doc1",
            "filename": "guide.docx",
            "uri": "s3://secret-bucket/guide.docx",
            "sha256": "abc123sha",
            "source_path": "/docs/guide.docx",
            "status": "succeeded",
        },
        "content": "# Extracted Title\n\nExtracted body content from docx.",
        "content_format": "text",
        "content_note": "Text extracted from binary document.",
    })

    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(mock_client, "test-space", None))):
        res = await bridge.get_document(
            space_id="test-space",
            source_path="/docs/guide.docx",
            include_content=True,
            content_format="text",
        )
        assert res["status"] == "ok"
        assert res["space_id"] == "test-space"
        assert "memory_id" not in res
        assert "uri" not in res
        assert "uri" not in res["document"]
        assert res["content"] == "# Extracted Title\n\nExtracted body content from docx."
        assert res["document"]["content"] == "# Extracted Title\n\nExtracted body content from docx."
        assert res["content_format"] == "text"
        assert res["content_note"] == "Text extracted from binary document."


@pytest.mark.asyncio
async def test_graph_bridge_get_document_projects_binary_raw_content():
    """Vérifie que GraphBridge projette les bytes raw en base64 pour les fichiers binaires."""
    bridge = GraphBridgeService()
    mock_client = MagicMock()
    mock_client.call_tool = AsyncMock(return_value={
        "status": "ok",
        "memory_id": "secret-backend-id",
        "document": {
            "id": "doc2",
            "filename": "archive.tar",
            "uri": "s3://secret-bucket/archive.tar",
            "sha256": "raw123sha",
            "source_path": "/docs/archive.tar",
            "status": "succeeded",
        },
        "content_base64": "H4sICDY521wCA...",
        "content_format": "raw",
        "content_note": "Original binary file encoded as base64",
    })

    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(mock_client, "test-space", None))):
        res = await bridge.get_document(
            space_id="test-space",
            source_path="/docs/archive.tar",
            include_content=True,
            content_format="raw",
        )
        assert res["status"] == "ok"
        assert res["space_id"] == "test-space"
        assert "memory_id" not in res
        assert "uri" not in res
        assert res["content_base64"] == "H4sICDY521wCA..."
        assert res["document"]["content_base64"] == "H4sICDY521wCA..."
        assert res["content_format"] == "raw"
        assert res["content_note"] == "Original binary file encoded as base64"


@pytest.mark.asyncio
async def test_graph_bridge_ingest_status_atomic_resolution():
    bridge = GraphBridgeService()
    mock_client = MagicMock()
    mock_client.call_tool = AsyncMock(return_value={"status": "ok"})
    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(mock_client, "mem-A", None))) as mock_resolve:
        with patch.object(bridge, "_load_gm_config", AsyncMock(side_effect=AssertionError("Separate load!"))):
            await bridge.ingest_status("test-space", "j-1")
            mock_resolve.assert_awaited_once_with("test-space")
            mock_client.call_tool.assert_awaited_once_with("ingest_job_status", {"job_id": "j-1", "expected_memory_id": "mem-A"})


@pytest.mark.asyncio
async def test_graph_bridge_ingest_list_atomic_resolution():
    bridge = GraphBridgeService()
    mock_client = MagicMock()
    mock_client.call_tool = AsyncMock(return_value={"status": "ok", "jobs": []})
    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(mock_client, "mem-A", None))) as mock_resolve:
        with patch.object(bridge, "_load_gm_config", AsyncMock(side_effect=AssertionError("Separate load!"))):
            await bridge.ingest_list("test-space")
            mock_resolve.assert_awaited_once_with("test-space")
            mock_client.call_tool.assert_awaited_once_with("ingest_job_list", {"memory_id": "mem-A", "limit": 50, "offset": 0})


@pytest.mark.asyncio
async def test_graph_bridge_list_documents_atomic_resolution():
    bridge = GraphBridgeService()
    mock_client = MagicMock()
    mock_client.call_tool = AsyncMock(return_value={"status": "ok", "documents": []})
    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(mock_client, "mem-A", None))) as mock_resolve:
        with patch.object(bridge, "_load_gm_config", AsyncMock(side_effect=AssertionError("Separate load!"))):
            await bridge.list_documents("test-space")
            mock_resolve.assert_awaited_once_with("test-space")
            mock_client.call_tool.assert_awaited_once_with("document_list", {"memory_id": "mem-A"})


@pytest.mark.asyncio
async def test_graph_bridge_get_document_atomic_resolution():
    bridge = GraphBridgeService()
    mock_client = MagicMock()
    mock_client.call_tool = AsyncMock(return_value={"status": "ok", "document": {}})
    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(mock_client, "mem-A", None))) as mock_resolve:
        with patch.object(bridge, "_load_gm_config", AsyncMock(side_effect=AssertionError("Separate load!"))):
            await bridge.get_document("test-space", source_path="/test.md")
            mock_resolve.assert_awaited_once_with("test-space")
            mock_client.call_tool.assert_awaited_once_with("document_get", {"memory_id": "mem-A", "include_content": False, "content_format": "text", "source_path": "/test.md"})


# ─────────────────────────────────────────────────────────────
# 5. MCPServer Execution End-to-End avec Token Autorisé
# ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_mcp_tool_execution_authorized():
    tok = current_token_info.set(_token(spaces=["test-space"]))
    mock_long_engine = MagicMock()
    mock_long_engine.list_documents = AsyncMock(return_value={
        "status": "ok",
        "space_id": "test-space",
        "total_count": 2,
        "documents": [
            {"document_id": "doc1", "sha256": "hash1"},
            {"document_id": "doc2", "sha256": "hash2"},
        ],
    })
    mock_long_engine.get_document = AsyncMock(return_value={
        "status": "ok",
        "space_id": "test-space",
        "document": {"document_id": "doc1", "sha256": "hash1", "source_path": "/docs/doc1.md"},
    })

    try:
        with patch.object(get_engine_registry(), "long_engine", return_value=mock_long_engine):
            list_res = await call_tool_direct(
                "long_document_list",
                {"space_id": "test-space", "limit": 10, "status": "succeeded"},
            )
            assert list_res["status"] == "ok"
            assert list_res["total_count"] == 2
            mock_long_engine.list_documents.assert_awaited_once_with(
                space_id="test-space",
                limit=10,
                offset=0,
                status="succeeded",
                query=None,
            )

            get_res = await call_tool_direct(
                "long_document_get",
                {"space_id": "test-space", "source_path": "/docs/doc1.md"},
            )
            assert get_res["status"] == "ok"
            assert get_res["document"]["sha256"] == "hash1"
            mock_long_engine.get_document.assert_awaited_once_with(
                space_id="test-space",
                document_id=None,
                source_path="/docs/doc1.md",
                include_content=False,
            )
    finally:
        current_token_info.reset(tok)


# Actual embedded document reads through the public facade, with synthetic I/O.
@pytest.mark.parametrize("uri", [
    "s3://foreign-bucket/test-space/documents/guide.txt",
    "s3://test-bucket/test-space/bank/activeContext.md",
    "s3://test-bucket/other-space/documents/guide.txt",
])
@pytest.mark.parametrize("route", ["backend", "bridge", "public"])
async def test_document_read_refuses_foreign_storage_without_get(document_read_runtime, uri, route):
    runtime = document_read_runtime
    runtime.document["uri"] = uri
    result = await runtime.read(route=route)
    assert result["status"] == "error"
    runtime.storage._client.get_object.assert_not_called()


@pytest.fixture
def document_read_runtime(monkeypatch, mcp_server):
    import dotenv

    monkeypatch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    from mcp_memory import server
    from mcp_memory.core.storage import StorageService
    from live_mem.core.engines.long_engine import LongEngine

    document = {
        "document_id": "doc1",
        "filename": "guide.txt",
        "source_path": "docs/guide.txt",
        "uri": "s3://test-bucket/test-space/documents/guide.txt",
        "content_type": "txt",
    }
    graph = MagicMock()
    graph.get_document_details = AsyncMock(side_effect=lambda **kwargs: dict(document))
    # Bypass construction: use the real storage method but never create an S3
    # client, consult credentials or perform network I/O.
    storage = StorageService.__new__(StorageService)
    storage._bucket = "test-bucket"
    storage._client = MagicMock()
    storage._client.get_object.return_value = {"Body": BytesIO(b"Readable text")}
    monkeypatch.setattr(server, "check_memory_access", lambda memory_id: None)
    monkeypatch.setattr(server, "get_graph", lambda: graph)
    monkeypatch.setattr(server, "get_storage", lambda: storage)
    backend_results = []

    async def backend_tool(name, arguments):
        assert name == "document_get"
        result = await server.document_get(**arguments)
        backend_results.append(result)
        return result

    bridge = GraphBridgeService()
    client = SimpleNamespace(call_tool=backend_tool)
    monkeypatch.setattr(
        bridge, "_resolve_read_client_and_memory",
        AsyncMock(return_value=(client, "test-space", None)),
    )
    monkeypatch.setattr(get_engine_registry(), "long_engine", lambda: LongEngine(bridge=bridge))

    async def read(route="public", *, include_content=True, by_path=False, content_format="text"):
        selector = {"source_path": "docs/guide.txt"} if by_path else {"document_id": "doc1"}
        if route == "backend":
            return await server.document_get(
                memory_id="test-space", **selector,
                include_content=include_content, content_format=content_format,
            )
        if route == "bridge":
            return await bridge.get_document(
                space_id="test-space", **selector,
                include_content=include_content, content_format=content_format,
            )
        assert route == "public"
        tok = current_token_info.set(_token())
        try:
            arguments = {"space_id": "test-space", **selector, "include_content": include_content}
            if content_format != "text":
                arguments["content_format"] = content_format
            return await call_tool_direct("long_document_get", arguments)
        finally:
            current_token_info.reset(tok)

    yield SimpleNamespace(
        server=server, document=document, graph=graph, storage=storage,
        read=read, backend_results=backend_results,
    )
    # Read success and failure must never repair, delete or reingest source data.
    assert all(call[0] == "get_document_details" for call in graph.mock_calls)
    assert all(call[0] == "get_object" for call in storage._client.mock_calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["backend", "public"])
@pytest.mark.parametrize("failure", [
    "missing-object", "download-timeout", "body-read", "ownership", "checksum", "extractor",
])
async def test_document_read_failures_are_sanitized_errors(
    document_read_runtime, monkeypatch, route, failure,
):
    from botocore.exceptions import ClientError

    runtime = document_read_runtime
    # Deliberately include distinct internal values: none may enter the public
    # error, even after the storage layer's existing proxy redaction.
    detail = "synthetic-private-key https://user:password@example.test/object?signature=private"
    client = runtime.storage._client
    if failure == "missing-object":
        client.get_object.side_effect = ClientError(
            {"Error": {"Code": "NoSuchKey", "Message": detail}}, "GetObject",
        )
    elif failure == "download-timeout":
        client.get_object.side_effect = TimeoutError(detail)
    elif failure == "body-read":
        client.get_object.return_value = {"Body": SimpleNamespace(read=MagicMock(side_effect=OSError(detail)))}
    elif failure == "ownership":
        runtime.document["uri"] = "s3://test-bucket/another-space/documents/private-key"
    elif failure == "checksum":
        runtime.document["sha256"] = hashlib.sha256(b"different stored bytes").hexdigest()
    else:
        runtime.document.update(filename="guide.pdf", content_type="pdf")
        monkeypatch.setattr(runtime.server, "_extract_text", MagicMock(side_effect=RuntimeError(detail)))

    result = await runtime.read(route)
    assert result == {"status": "error", "message": "Document content could not be read."}
    if route == "public":
        assert runtime.backend_results == [result]
    if failure == "ownership":
        client.get_object.assert_not_called()
    else:
        client.get_object.assert_called_once()


async def test_document_read_returns_bytes_matching_recorded_hash(document_read_runtime):
    runtime = document_read_runtime
    runtime.document["sha256"] = hashlib.sha256(b"Readable text").hexdigest()
    result = await runtime.read(content_format="raw")
    assert result["status"] == "ok"
    assert base64.b64decode(result["content_base64"]) == b"Readable text"


@pytest.mark.asyncio
@pytest.mark.parametrize("by_path", [False, True], ids=["document-id", "source-path"])
async def test_document_read_metadata_only_never_downloads(document_read_runtime, by_path):
    runtime = document_read_runtime
    runtime.storage._client.get_object.side_effect = AssertionError("Metadata must not download content")
    result = await runtime.read(include_content=False, by_path=by_path)
    assert result["status"] == "ok"
    assert result["document"]["document_id"] == "doc1"
    assert "uri" not in result["document"]
    assert "content" not in result and "content_base64" not in result
    runtime.storage._client.get_object.assert_not_called()
    runtime.graph.get_document_details.assert_awaited_once_with(
        memory_id="test-space", doc_id=None if by_path else "doc1",
        source_path="docs/guide.txt" if by_path else None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("uri_state", ["missing", None, ""], ids=["absent", "null", "empty"])
@pytest.mark.parametrize("route", ["backend", "bridge", "public"])
@pytest.mark.parametrize("by_path", [False, True], ids=["document-id", "source-path"])
@pytest.mark.parametrize("include_content", [True, False], ids=["content", "metadata"])
async def test_document_read_without_storage_uri(
    document_read_runtime, monkeypatch, uri_state, route, by_path, include_content,
):
    runtime = document_read_runtime
    if uri_state == "missing":
        runtime.document.pop("uri")
    else:
        runtime.document["uri"] = uri_state
    before = dict(runtime.document)
    storage_factory = MagicMock(side_effect=AssertionError("Missing URI must not access storage"))
    monkeypatch.setattr(runtime.server, "get_storage", storage_factory)

    result = await runtime.read(route, include_content=include_content, by_path=by_path)

    if include_content:
        assert result == {"status": "error", "message": "Document content could not be read."}
    else:
        assert result["status"] == "ok"
        assert result["document"]["document_id"] == "doc1"
        assert "content" not in result and "content_base64" not in result
    assert runtime.document == before
    storage_factory.assert_not_called()
    runtime.storage._client.get_object.assert_not_called()
    runtime.graph.get_document_details.assert_awaited_once_with(
        memory_id="test-space", doc_id=None if by_path else "doc1",
        source_path="docs/guide.txt" if by_path else None,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [
    "Ordinary document text.",
    "[S3 read error: Document not found: test-space/documents/guide.txt]",
    "A troubleshooting example: [S3 read error: example] is literal document text.",
    "",
])
async def test_document_read_preserves_literal_text(document_read_runtime, content):
    runtime = document_read_runtime
    runtime.storage._client.get_object.return_value = {"Body": BytesIO(content.encode())}
    result = await runtime.read(by_path=True)
    assert result["status"] == "ok"
    assert result["content"] == result["document"]["content"] == content
    assert "content_base64" not in result


@pytest.mark.asyncio
async def test_document_read_extracts_real_pdf(document_read_runtime):
    from tests.test_document_dependency_runtime import _pdf

    runtime = document_read_runtime
    runtime.document.update(filename="guide.pdf", content_type="pdf")
    runtime.storage._client.get_object.return_value = {"Body": BytesIO(_pdf())}
    result = await runtime.read()
    assert result["status"] == "ok" and result["content_format"] == "text"
    assert result["content"] == result["document"]["content"]
    assert result["content"].strip() == "A"
    assert "content_base64" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [b"", b"not a PDF"])
async def test_document_read_malformed_pdf_preserves_raw_fallback(document_read_runtime, content):
    runtime = document_read_runtime
    runtime.document.update(filename="guide.pdf", content_type="pdf")
    runtime.storage._client.get_object.return_value = {"Body": BytesIO(content)}
    result = await runtime.read()
    assert result["status"] == "ok" and result["content_format"] == "raw"
    assert result["content_base64"] == result["document"]["content_base64"]
    assert base64.b64decode(result["content_base64"]) == content
    assert "content" not in result and "content" not in result["document"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["backend", "bridge", "public"])
async def test_document_read_binary_raw_bypasses_extraction(document_read_runtime, monkeypatch, route):
    runtime = document_read_runtime
    content = b"\x00\xfforiginal binary bytes"
    runtime.document.update(filename="guide.pdf", content_type="pdf")
    runtime.storage._client.get_object.return_value = {"Body": BytesIO(content)}
    extractor = MagicMock(side_effect=AssertionError("Raw reads must not extract text"))
    monkeypatch.setattr(runtime.server, "_extract_text", extractor)
    result = await runtime.read(route, content_format="raw")
    assert result["status"] == "ok" and result["content_format"] == "raw"
    assert base64.b64decode(result["content_base64"]) == content
    assert "content" not in result
    extractor.assert_not_called()


@pytest.mark.asyncio
async def test_public_raw_read_preserves_original_non_utf8_text_bytes(document_read_runtime):
    runtime = document_read_runtime
    content = b"\x00\xfforiginal bytes"
    runtime.document.update(filename="guide.txt", content_type="txt")
    runtime.storage._client.get_object.return_value = {"Body": BytesIO(content)}
    result = await runtime.read("public", content_format="raw")
    assert result["status"] == "ok" and result["content_format"] == "raw"
    assert base64.b64decode(result["content_base64"]) == content
    assert "content" not in result


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["backend", "public"])
@pytest.mark.parametrize("by_path", [False, True])
async def test_document_read_not_found_never_downloads(document_read_runtime, route, by_path):
    runtime = document_read_runtime
    runtime.graph.get_document_details.side_effect = None
    runtime.graph.get_document_details.return_value = None
    result = await runtime.read(route, by_path=by_path)
    target = "docs/guide.txt" if by_path else "doc1"
    # The MID archive projector also consumes this legacy absence envelope.
    assert result == {"status": "error", "message": f"Document '{target}' not found"}
    runtime.storage._client.get_object.assert_not_called()


# ─────────────────────────────────────────────────────────────
# 6. Graph Memory Core: Métadonnées, Pagination & Tie-Breaker
# ─────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_get_documents_meta_returns_populated_dict():
    """Vérifie la correction du fallthrough dans get_documents_meta (R1-02)."""
    from mcp_memory.core.graph import GraphService

    service = GraphService()
    mock_record = {
        "id": "doc-uuid-1",
        "filename": "test.txt",
        "uri": "s3://bucket/test.txt",
        "hash": "sha256-hash-val",
        "source_path": "/path/test.txt",
        "source_modified_at": "2026-09-02T10:00:00Z",
        "ingested_at": None,
        "ingestion_status": "succeeded",
        "last_ingest_job_id": "job-1",
        "chunk_count": 3,
        "size_bytes": 1024,
        "text_length": 500,
        "content_type": "text/plain",
    }

    mock_result = MagicMock()
    async def _async_records():
        yield mock_record
    mock_result.__aiter__.side_effect = _async_records

    mock_session = AsyncMock()
    mock_session.run = AsyncMock(return_value=mock_result)

    with patch.object(service, "session") as mock_session_ctx:
        mock_session_ctx.return_value.__aenter__.return_value = mock_session
        res = await service.get_documents_meta("mem-1", ["doc-uuid-1"])
        assert isinstance(res, dict)
        assert "doc-uuid-1" in res
        meta = res["doc-uuid-1"]
        assert meta["filename"] == "test.txt"
        assert meta["sha256"] == "sha256-hash-val"
        assert meta["source_path"] == "path/test.txt"


@pytest.mark.parametrize("raw,expected", [
    (json.dumps({"provenance": "mid_archive", "captured_at": "2026-09-24T20:42:48.429919Z",
                 "preimage_id": "capture-1", "bank_path": "bank/activeContext.md", "secret": "do-not-export"}),
     {"provenance": "mid_archive", "captured_at": "2026-09-24T20:42:48.429919Z",
      "preimage_id": "capture-1", "bank_path": "bank/activeContext.md"}),
    ("not-json", {}), ("[]", {}), ("null", {}),
    (json.dumps({"provenance": "documentary", "captured_at": "2026-09-24T20:42:48Z"}), {}),
    (json.dumps({"provenance": "mid_archive", "captured_at": {}, "preimage_id": 7}),
     {"provenance": "mid_archive"}),
])
async def test_archive_provenance_reads_existing_metadata_without_exporting_arbitrary_fields(raw, expected):
    from mcp_memory.core.graph import GraphService
    service = GraphService()
    doc = {"id": "archive-doc", "filename": "activeContext.md", "uri": "s3://private/archive",
           "hash": "a" * 64, "source_path": "archives/capture/bank/activeContext.md",
           "source_modified_at": None, "ingested_at": "2026-10-05T17:31:49Z",
           "ingestion_status": "succeeded", "last_ingest_job_id": "job-1", "chunk_count": 3,
           "size_bytes": 1024, "text_length": 500, "content_type": "text/markdown", "metadata_json": raw}
    result = MagicMock()
    result.__aiter__.return_value = [doc]
    result.single = AsyncMock(return_value={"e": {"name": "Atlas", "type": "Project"},
                                          "docs": [doc], "related": []})
    session = AsyncMock()
    session.run = AsyncMock(return_value=result)
    with patch.object(service, "session") as context:
        context.return_value.__aenter__.return_value = session
        bulk = (await service.get_documents_meta("mem-1", ["archive-doc"]))["archive-doc"]
        entity_doc = (await service.get_entity_context("mem-1", "Atlas")).documents[0]
        session.run.side_effect = [
            SimpleNamespace(single=AsyncMock(return_value={"total_count": 1})),
            result,
            SimpleNamespace(single=AsyncMock(return_value=doc)),
        ]
        catalogue = (await service.list_documents_catalog("mem-1"))["documents"][0]
        detail = await service.get_document_details("mem-1", doc_id="archive-doc")
    cypher, = session.run.await_args_list[0].args
    assert "d.metadata_json" in cypher
    assert session.run.await_args_list[0].kwargs == {"memory_id": "mem-1", "doc_ids": ["archive-doc"]}
    for projected in (bulk, entity_doc):
        assert {k: projected[k] for k in ("provenance", "captured_at", "preimage_id", "bank_path") if k in projected} == expected
        assert "metadata_json" not in projected and "secret" not in projected
        assert projected["sha256"] == "a" * 64
    assert bulk["ingested_at"] == "2026-10-05T17:31:49Z"
    for projected in (catalogue, detail):
        assert projected.get("captured_at") == expected.get("captured_at")
        assert not {"metadata_json", "preimage_id", "bank_path", "secret"}.intersection(projected)


def _capture_document(doc_id, bank_path, captured_at, *, status="succeeded", memory_id="mem-1", **metadata):
    """One stored Document row as the archive projection writes it (#3022)."""
    stored = {"provenance": "mid_archive", "preimage_id": f"capture-{doc_id}",
              "bank_path": bank_path, "captured_at": captured_at, **metadata}
    return {"id": doc_id, "memory_id": memory_id, "ingestion_status": status,
            "metadata_json": json.dumps({k: v for k, v in stored.items() if v is not None})}


def _graph_serving(documents):
    """A GraphService whose session honours the scope the Cypher text declares.

    The status clause is applied only when the query states it, so removing the
    ``succeeded`` guard from the Cypher is observable without a live Neo4j.
    """
    from mcp_memory.core.graph import GraphService

    service = GraphService()
    session = AsyncMock()

    async def run(cypher, **params):
        scoped = [d for d in documents if d["memory_id"] == params["memory_id"]
                  and ("ingestion_status: 'succeeded'" not in cypher or d["ingestion_status"] == "succeeded")]
        result = MagicMock()
        result.data = AsyncMock(return_value=[{"id": d["id"], "metadata_json": d["metadata_json"]} for d in scoped])
        return result

    session.run = AsyncMock(side_effect=run)
    return service, session


async def _latest_capture_ids(documents):
    service, session = _graph_serving(documents)
    with patch.object(service, "session") as context:
        context.return_value.__aenter__.return_value = session
        selected = await service.get_latest_capture_doc_ids("mem-1")
    return selected, session


async def test_latest_capture_selection_keeps_one_succeeded_capture_per_bank_file():
    documents = [
        _capture_document("active-1", "activeContext.md", "2026-11-20T10:00:00+00:00"),
        _capture_document("active-3", "activeContext.md", "2026-11-22T10:00:00.500000+00:00"),
        _capture_document("active-2", "activeContext.md", "2026-11-21T10:00:00+00:00"),
        _capture_document("progress-1", "progress.md", "2026-11-21T09:00:00+00:00"),
        _capture_document("progress-2", "progress.md", "2026-11-22T09:00:00+00:00"),
        # A newer capture that is not searchable yet must not hide the older searchable one.
        _capture_document("progress-3", "progress.md", "2026-11-23T09:00:00+00:00", status="running"),
        _capture_document("active-4", "activeContext.md", "2026-11-24T10:00:00+00:00", status="failed"),
        _capture_document("active-5", "activeContext.md", "2026-11-25T10:00:00+00:00", status="deprecated"),
        # Another memory never leaks in, however recent.
        _capture_document("foreign-1", "activeContext.md", "2026-12-01T00:00:00+00:00", memory_id="mem-2"),
    ]
    selected, session = await _latest_capture_ids(documents)
    assert selected == ["active-3", "progress-2"]  # one per bank_path, ordered by bank_path
    cypher, = session.run.await_args.args
    assert "ingestion_status: 'succeeded'" in cypher and "d.metadata_json" in cypher
    assert session.run.await_args.kwargs == {"memory_id": "mem-1"}


@pytest.mark.parametrize("legacy_metadata", [
    "{}", "not-json", "[]", "null",
    json.dumps({"provenance": "documentary", "bank_path": "progress.md", "captured_at": "2026-11-30T00:00:00Z"}),
    json.dumps({"provenance": "mid_archive", "captured_at": "2026-11-30T00:00:00Z"}),
    json.dumps({"provenance": "mid_archive", "bank_path": "progress.md"}),
    json.dumps({"provenance": "mid_archive", "bank_path": "progress.md", "captured_at": ""}),
    json.dumps({"provenance": "mid_archive", "bank_path": "progress.md", "captured_at": "not-a-date"}),
    # No timezone: the instant is ambiguous, so it can never outrank a dated capture.
    json.dumps({"provenance": "mid_archive", "bank_path": "progress.md", "captured_at": "2026-11-30T00:00:00"}),
])
async def test_latest_capture_selection_ignores_documents_without_usable_capture_metadata(legacy_metadata):
    documents = [
        _capture_document("progress-1", "progress.md", "2026-11-21T09:00:00+00:00"),
        {"id": "legacy", "memory_id": "mem-1", "ingestion_status": "succeeded", "metadata_json": legacy_metadata},
    ]
    selected, _ = await _latest_capture_ids(documents)
    assert selected == ["progress-1"]
    only_legacy, _ = await _latest_capture_ids(documents[1:])
    assert only_legacy == []


@pytest.mark.parametrize(("older", "newer"), [
    # Zero microseconds are omitted by isoformat(); "Z" sorts after "." as text.
    ("2026-11-22T10:00:00Z", "2026-11-22T10:00:00.250000Z"),
    ("2026-11-22T10:00:00+00:00", "2026-11-22T10:00:00.000001+00:00"),
    # A later wall clock in a positive offset is an earlier instant.
    ("2026-11-22T11:00:00+02:00", "2026-11-22T10:00:00Z"),
])
async def test_latest_capture_selection_orders_by_instant_not_by_text(older, newer):
    for rows in ([("old", older), ("new", newer)], [("new", newer), ("old", older)]):
        selected, _ = await _latest_capture_ids(
            [_capture_document(doc_id, "progress.md", stamp) for doc_id, stamp in rows])
        assert selected == ["new"]


async def test_latest_capture_selection_breaks_equal_instants_by_greatest_document_id():
    # The same instant spelled two ways: only the document id may decide.
    spellings = [("doc-a", "2026-11-22T10:00:00Z"), ("doc-c", "2026-11-22T10:00:00+00:00"),
                 ("doc-b", "2026-11-22T12:00:00+02:00")]
    for rows in (spellings, spellings[::-1], spellings[1:] + spellings[:1]):
        selected, _ = await _latest_capture_ids(
            [_capture_document(doc_id, "progress.md", stamp) for doc_id, stamp in rows])
        assert selected == ["doc-c"]


@pytest.mark.parametrize("raw_metadata", [None, "{}"])
async def test_latest_capture_selection_is_empty_for_a_memory_without_captures(raw_metadata):
    documents = [{"id": "plain", "memory_id": "mem-1", "ingestion_status": "succeeded", "metadata_json": raw_metadata}]
    selected, _ = await _latest_capture_ids(documents)
    assert selected == []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["exact", "tolerant"])
async def test_entity_context_projects_relation_endpoints_and_direction_on_both_routes(route):
    """James -[MANAGES]-> Ned : lire Ned garde source=James, target=Ned, sens entrant ; un voisin n'est jamais renommé en target."""
    from mcp_memory.core.graph import GraphService

    service = GraphService()
    ned = {"name": "Ned", "type": "Person"}
    record = {"e": ned, "docs": [], "related": [
        {"entity": {"name": "James", "type": "Person"}, "relation": {"type": "MANAGES", "description": None},
         "source": "James", "target": "Ned", "direction": "incoming"},
        {"entity": {"name": "Ada", "type": "Team"}, "relation": {"type": "OWNS", "description": "since 2026"},
         "source": "Ned", "target": "Ada", "direction": "outgoing"},
        # Boucle sur soi (E -> E) : direction contractuelle "self", voisin = l'entité lue elle-même.
        {"entity": {"name": "Ned", "type": "Person"}, "relation": {"type": "NOTE_TO_SELF", "description": "reminder"},
         "source": "Ned", "target": "Ned", "direction": "self"},
    ]}
    result = MagicMock()
    # Route exacte : un seul appel. Route tolérante (CONTAINS) : la recherche exacte ne trouve rien, puis la seconde trouve Ned.
    result.single = AsyncMock(side_effect=[record] if route == "exact" else [None, record])
    session = AsyncMock()
    session.run = AsyncMock(return_value=result)
    with patch.object(service, "session") as context:
        context.return_value.__aenter__.return_value = session
        ctx = await service.get_entity_context("mem-1", "Ned")

    assert len(session.run.await_args_list) == (1 if route == "exact" else 2)
    for call in session.run.await_args_list:
        cypher = call.args[0]
        # Oracle directionnel : inverser ou retirer source/target fait échouer ces assertions.
        assert "source: startNode(r).name, target: endNode(r).name" in cypher
        assert "WHEN startNode(r) = endNode(r) THEN 'self' WHEN startNode(r) = e THEN 'outgoing' ELSE 'incoming'" in cypher
        assert "other:Entity {memory_id: $memory_id}" in cypher
    assert ctx.related_entities == [{"name": "James", "type": "Person"}, {"name": "Ada", "type": "Team"}, {"name": "Ned", "type": "Person"}]
    assert ctx.relations == [
        {"type": "MANAGES", "description": None, "source": "James", "target": "Ned", "direction": "incoming"},
        {"type": "OWNS", "description": "since 2026", "source": "Ned", "target": "Ada", "direction": "outgoing"},
        {"type": "NOTE_TO_SELF", "description": "reminder", "source": "Ned", "target": "Ned", "direction": "self"},
    ]


@pytest.mark.asyncio
async def test_list_documents_catalog_pagination_and_tiebreaker_cypher_inspection():
    """Vérifie la pagination sur grand volume (>50 docs), le tri déterministe et inspecte le Cypher généré (R1-01, R1-06)."""
    from mcp_memory.core.graph import GraphService

    service = GraphService()

    # Créer 75 faux documents
    all_docs = []
    for i in range(75):
        all_docs.append({
            "id": f"doc-{i:03d}",
            "filename": f"file_{i:03d}.md",
            "uri": f"s3://bucket/file_{i:03d}.md",
            "hash": f"sha256-{i:03d}",
            "source_path": f"/docs/file_{i:03d}.md",
            "source_modified_at": "2026-09-02T10:00:00Z",
            "ingested_at": None,
            "ingestion_status": "succeeded",
            "last_ingest_job_id": "job-0",
            "chunk_count": 1,
            "size_bytes": 100,
            "text_length": 50,
            "content_type": "text/markdown",
        })

    def make_mock_session(docs_slice, total):
        mock_count_res = MagicMock()
        mock_count_res.single = AsyncMock(return_value={"total_count": total})

        mock_docs_res = MagicMock()
        async def _async_docs():
            for d in docs_slice:
                yield d
        mock_docs_res.__aiter__.side_effect = _async_docs

        mock_session = AsyncMock()
        mock_session.run = AsyncMock(side_effect=[mock_count_res, mock_docs_res])
        return mock_session

    # Test page 1 (limit 50, offset 0) -> Vérifier Cypher et paramètres exacts
    session_p1 = make_mock_session(all_docs[:50], 75)
    with patch.object(service, "session") as mock_ctx:
        mock_ctx.return_value.__aenter__.return_value = session_p1
        p1 = await service.list_documents_catalog("mem-1", limit=50, offset=0)
        assert p1["total_count"] == 75
        assert len(p1["documents"]) == 50
        assert p1["documents"][0]["document_id"] == "doc-000"
        assert p1["documents"][49]["document_id"] == "doc-049"

        call_count, call_docs = session_p1.run.call_args_list
        docs_query, docs_params = call_docs.args
        assert call_docs.kwargs == {}
        normalized_query = " ".join(docs_query.split())
        assert "ORDER BY d.ingested_at DESC, d.id ASC SKIP $offset LIMIT $limit" in normalized_query
        assert docs_params == {"memory_id": "mem-1", "limit": 50, "offset": 0}

    # Test page 2 (limit 50, offset 50 -> 25 restants)
    session_p2 = make_mock_session(all_docs[50:], 75)
    with patch.object(service, "session") as mock_ctx:
        mock_ctx.return_value.__aenter__.return_value = session_p2
        p2 = await service.list_documents_catalog("mem-1", limit=50, offset=50)
        assert p2["total_count"] == 75
        assert len(p2["documents"]) == 25
        assert p2["documents"][0]["document_id"] == "doc-050"
        assert p2["documents"][24]["document_id"] == "doc-074"

        call_count, call_docs = session_p2.run.call_args_list
        docs_query, docs_params = call_docs.args
        assert call_docs.kwargs == {}
        normalized_query = " ".join(docs_query.split())
        assert "ORDER BY d.ingested_at DESC, d.id ASC SKIP $offset LIMIT $limit" in normalized_query
        assert docs_params == {"memory_id": "mem-1", "limit": 50, "offset": 50}

    # Test sans limit (limit=None -> inventaire complet sans SKIP/LIMIT pour synchronisation interne)
    session_all = make_mock_session(all_docs, 75)
    with patch.object(service, "session") as mock_ctx:
        mock_ctx.return_value.__aenter__.return_value = session_all
        all_res = await service.list_documents_catalog("mem-1", limit=None)
        assert all_res["total_count"] == 75
        assert len(all_res["documents"]) == 75
        assert all_res["limit"] is None

        call_count, call_docs = session_all.run.call_args_list
        docs_query, docs_params = call_docs.args
        assert call_docs.kwargs == {}
        normalized_query = " ".join(docs_query.split())
        assert "ORDER BY d.ingested_at DESC, d.id ASC" in normalized_query
        assert "SKIP" not in docs_query
        assert "LIMIT" not in docs_query
        assert docs_params == {"memory_id": "mem-1"}


@pytest.mark.parametrize("status", ["running", "succeeded", "deprecated", "cleanup_pending"])
async def test_documents_portal_status_filters_use_graph_exact_equality(status):
    """#641 F1: every Portal option reaches both real GraphService queries unchanged."""
    from mcp_memory.core.graph import GraphService

    service = GraphService()
    row = dict(id="doc-status", filename="state.md", uri=None, hash="sha-state", source_path="/state.md",
               source_modified_at=None, ingested_at=None, ingestion_status=status, last_ingest_job_id=None,
               chunk_count=0, size_bytes=0, text_length=0, content_type="md")
    count_result = MagicMock()
    count_result.single = AsyncMock(return_value={"total_count": 1})
    docs_result = MagicMock()

    async def rows():
        yield row

    docs_result.__aiter__.side_effect = rows
    session = AsyncMock()
    session.run = AsyncMock(side_effect=[count_result, docs_result])
    with patch.object(service, "session") as ctx:
        ctx.return_value.__aenter__.return_value = session
        result = await service.list_documents_catalog("mem-status", status=status, limit=50, offset=0)
    assert result["total_count"] == 1
    assert result["documents"][0]["ingestion_status"] == status
    for call in session.run.call_args_list:
        assert "d.ingestion_status = $status" in call.args[0]
        assert call.args[1] == {"memory_id": "mem-status", "status": status, "limit": 50, "offset": 0}
        assert call.kwargs == {}
