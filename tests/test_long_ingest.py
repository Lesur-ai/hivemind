# -*- coding: utf-8 -*-
"""
P4-7 — ``long_ingest`` / ``long_query`` MCP tools + the ``LongEngine.plan_ingest``
planning method, proven SAFE, deterministic, and strictly downstream (ADR-0010).

``long_ingest`` is canonical document ingestion as a FIRST-CLASS long-tier
capability, DISTINCT from the filename-keyed ``graph_push`` bank mirror.
Documents are keyed by a stable ``source_path`` (NOT the mutable bank filename)
and carry an optional SHA-256. The ENGINE plans; the server is NOT a blind proxy.
Three modes:

- ``dry-run``     — return the planned ``{source_path, sha256}`` set with ZERO
                    transport write (no GM call at all).
- ``check-remote``— SKIP / UPDATE / INGEST plan by comparing each doc's sha256
                    against the remote (read-only ``document_list``). No writes.
- ``apply``       — unavailable in this release: a structured ``applied: false``
                    result with a clear reason. NO blind ingestion write.

``long_query`` is a READ-ONLY tool over ``LongEngine.query`` (``memory_query``).

Volatile files (``activeContext.md`` / ``progress.md`` —
``config.GRAPH_PUSH_VOLATILE_FILES``, matched by BASENAME) are REJECTED from
canonical ingestion by default; an opt-in requires the ``manage`` permission and
emits a structured ``long_ingest_volatile_optin`` audit event (reusing the P4-8
``tools/graph.py`` audit pattern on ``logging.getLogger("live_mem.audit")``).
This path NEVER imports or calls the commit path (negative-import AST test).

This suite drives the REAL tool functions (extracted from a real MCPServer built by
``tools.graph.register``) over the same deterministic seam the P4-4 / P4-8 suites
use: a real :class:`LongEngine` wrapping a real :class:`GraphBridgeService` wired
to a :class:`FakeGraphTransport`, over an in-memory :class:`FakeStorage`. NO
network / S3 / Neo4j / Qdrant / LLM. This phase suite asserts only that its
``long_ingest`` / ``long_query`` additions are registered directly by
``tools/graph.py`` and not via ALIAS_MAP; the global registered surface and
count are owned by ``test_mcp_tool_surface.py`` and its canonical fixture.
"""

from __future__ import annotations

import ast
import hashlib
import inspect
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import pytest

from mcp.server.mcpserver import MCPServer

from live_mem.auth.context import current_token_info
from live_mem.core.graph_bridge import GraphBridgeService
from live_mem.core.engines.long_engine import LongEngine
from live_mem.tools import graph as graph_tools
from live_mem.tools import register_all_tools
from tests.fakes import (
    FakeGraphTransport,
    GraphLongFakeStorage as FakeStorage,
    validate_fake_graph_url,
)


# =============================================================================
# Fixtures / helpers
# =============================================================================

_SPACE = "space-a"
_MEM = "mem-1"
_URL = "https://gm.example.com"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _meta_connected() -> dict:
    """A connected-space ``_meta.json`` (local-only graph_memory block)."""
    return {
        "space_id": _SPACE,
        "version": 1,
        "graph_memory": {
            "url": _URL,
            "token": "tok-secret",
            "memory_id": _MEM,
            "ontology": "general",
            "last_push": None,
            "push_count": 0,
            "files_pushed": 0,
        },
    }


def _token(name: str, permissions: list[str]) -> dict:
    """A token scoped to _SPACE so check_access passes for non-admin tokens.

    ``token_hash`` lets the fresh-token store key it (the check_* helpers read
    the fresh store first); the bytes are deterministic per name."""
    return {
        "client_name": name,
        "permissions": permissions,
        "allowed_resources": [_SPACE],
        "token_hash": "sha256:" + (name[:1] * 64)[:64],
    }


def _set_token(tok: dict):
    """Set both the contextvar and the fresh-token store, mirroring
    test_graph_push_volatile_tool.py. Returns a reset callable."""
    from live_mem.auth.context import update_fresh_token, invalidate_token_in_store

    ctx_tok = current_token_info.set(tok)
    update_fresh_token(tok)

    def _reset():
        current_token_info.reset(ctx_tok)
        invalidate_token_in_store(tok["token_hash"])

    return _reset


class _FakeRegistry:
    """Stands in for the EngineRegistry: ``long_engine()`` returns a real
    LongEngine over a real bridge wired to the fake transport factory."""

    def __init__(self, factory) -> None:
        self._engine = LongEngine(bridge=GraphBridgeService(
            client_factory=factory, url_validator=validate_fake_graph_url,
        ))

    def long_engine(self) -> LongEngine:
        return self._engine


def _wire(storage: "FakeStorage", **factory_kwargs):
    """Patch get_engine_registry (the tool imports it locally from
    live_mem.core.engines) + get_storage (bridge module). Returns
    ``(patches, storage_patch, factory)`` so tests can inspect built instances."""
    factory = FakeGraphTransport.factory(**factory_kwargs)
    registry = _FakeRegistry(factory)
    patches = patch.multiple(
        "live_mem.core.engines",
        get_engine_registry=lambda: registry,
    )
    storage_patch = patch(
        "live_mem.core.graph_bridge.get_storage", return_value=storage
    )
    return patches, storage_patch, factory


def _tool_fn(name: str):
    """Extract a real tool function from a freshly-registered graph MCPServer
    (the tool body carries the mode dispatch, permission gates, and audit emit)."""
    mcp = MCPServer(name="test-long-ingest")
    graph_tools.register(mcp)
    return mcp._tool_manager._tools[name].fn


def _doc_list_response(documents: list[dict]) -> dict:
    """Canned ``document_list`` payload shaped like the real GM list response.
    The real GM list surfaces ``filename`` + ``sha256`` (the latter on the node);
    check-remote compares the planned doc's sha256 against this remote set keyed
    by source_path-or-filename."""
    return {"status": "ok", "memory_id": _MEM, "documents": documents}


# A small canonical document set, keyed by stable source_path (NOT bank filename).
_DOC_A = {"source_path": "docs/rfc-0007-routing.md", "content": "routing rules v1"}
_DOC_B = {"source_path": "docs/incident-2031.md", "content": "postmortem body"}


# =============================================================================
# (7) PHASE DELTA — long_ingest + long_query are net-new long_* tools
# registered directly in tools/graph.py (NOT via ALIAS_MAP). The global MCP
# surface/count authority lives in test_mcp_tool_surface.py.
# =============================================================================


def _build_full():
    mcp = MCPServer(name="test")
    register_all_tools(mcp)
    return mcp


def test_long_ingest_and_long_query_registered() -> None:
    mcp = _build_full()
    names = set(mcp._tool_manager._tools)
    assert "long_ingest" in names
    assert "long_query" in names


def test_new_long_tools_are_not_aliases() -> None:
    """long_ingest / long_query are NET-NEW long_* tools with NO graph_* twin:
    they must NOT be wired through the compatibility ALIAS_MAP."""
    from live_mem.tools.aliases import ALIAS_MAP

    assert "long_ingest" not in ALIAS_MAP.values()
    assert "long_query" not in ALIAS_MAP.values()


def test_graph_register_returns_nineteen() -> None:
    """The graph category registers the legacy four and fifteen direct LONG tools."""
    mcp = MCPServer(name="test-graph-count")
    n = graph_tools.register(mcp)
    assert n == 19
    names = set(mcp._tool_manager._tools)
    assert {
        "long_ingest",
        "long_query",
        "long_reindex",
        "long_archive_reindex",
        "long_ontology_set",
        "ontology_list",
        "ontology_get",
        "ontology_validate",
        "long_ingest_async",
        "long_ingest_status",
        "long_ingest_list",
        "long_ingest_cancel",
        "long_document_list",
        "long_document_get",
        "long_pending_list",
    } <= names
    # The legacy four are still there.
    assert {"graph_connect", "graph_push", "graph_status", "graph_disconnect"} <= names



# =============================================================================
# (1) DRY-RUN — returns the planned {source_path, sha256} set and makes ZERO
# transport calls (no GM client built at all).
# =============================================================================


async def test_dry_run_returns_plan_and_makes_zero_transport_calls() -> None:
    """mode='dry-run': the response enumerates the planned docs as
    {source_path, sha256}, computes sha256 server-side when omitted, and builds
    NO GM client (factory.instances == []) — proving zero transport contact."""
    long_ingest = _tool_fn("long_ingest")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    patches, storage_patch, factory = _wire(storage)

    documents = [
        {"source_path": _DOC_A["source_path"], "content": _DOC_A["content"]},
        # sha256 supplied explicitly by the caller -> must be echoed verbatim.
        {
            "source_path": _DOC_B["source_path"],
            "content": _DOC_B["content"],
            "sha256": _sha256(_DOC_B["content"]),
        },
    ]

    reset = _set_token(_token("writer", ["read", "write"]))
    try:
        with patches, storage_patch:
            result = await long_ingest(
                space_id=_SPACE, documents=documents, mode="dry-run"
            )
    finally:
        reset()

    assert result["status"] == "ok"
    assert result["mode"] == "dry-run"
    # The planned set is the {source_path, sha256} pairs (sha256 computed when
    # absent, echoed when present), keyed by the STABLE source_path.
    planned = {d["source_path"]: d["sha256"] for d in result["planned"]}
    assert planned == {
        _DOC_A["source_path"]: _sha256(_DOC_A["content"]),
        _DOC_B["source_path"]: _sha256(_DOC_B["content"]),
    }
    # ── The load-bearing assertion: ZERO transport calls on dry-run ──────────
    assert factory.instances == []


async def test_dry_run_is_plan_only_no_apply_no_writes() -> None:
    """dry-run never reports applied:true and never issues a write call. Even if
    a client were built (it must not be), no memory_ingest / document_delete is
    recorded."""
    long_ingest = _tool_fn("long_ingest")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    patches, storage_patch, factory = _wire(storage)

    reset = _set_token(_token("writer", ["read", "write"]))
    try:
        with patches, storage_patch:
            result = await long_ingest(
                space_id=_SPACE,
                documents=[{"source_path": _DOC_A["source_path"], "content": _DOC_A["content"]}],
                mode="dry-run",
            )
    finally:
        reset()

    assert result.get("applied", False) is False
    # No client, hence no write tool name anywhere.
    flat = [n for inst in factory.instances for n in inst.tool_names()]
    assert "memory_ingest" not in flat
    assert "document_delete" not in flat


# =============================================================================
# (2) CHECK-REMOTE — SKIP / UPDATE / INGEST plan vs a fake remote document_list
# (seeded remote sha256s); a READ-ONLY document_list, NO write calls.
# =============================================================================


async def test_check_remote_classifies_skip_update_ingest() -> None:
    """mode='check-remote' compares each planned doc's sha256 against the remote
    document_list (seeded) and yields a per-doc action:

    - SKIP   — remote sha256 matches the planned sha256 (already current);
    - UPDATE — remote has the doc but the sha256 differs (content changed);
    - INGEST — remote has no entry for this source_path (net-new).

    It issues a single read-only document_list and ZERO write calls."""
    long_ingest = _tool_fn("long_ingest")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())

    skip_doc = {"source_path": "docs/skip.md", "content": "unchanged"}
    update_doc = {"source_path": "docs/update.md", "content": "new body"}
    ingest_doc = {"source_path": "docs/new.md", "content": "brand new"}

    # Remote already holds skip.md at the SAME sha256 and update.md at a STALE one.
    responses = {
        "document_list": _doc_list_response(
            [
                {"source_path": "docs/skip.md", "sha256": _sha256(skip_doc["content"])},
                {"source_path": "docs/update.md", "sha256": _sha256("OLD body")},
            ]
        )
    }
    patches, storage_patch, factory = _wire(storage, responses=responses)

    reset = _set_token(_token("writer", ["read", "write"]))
    try:
        with patches, storage_patch:
            result = await long_ingest(
                space_id=_SPACE,
                documents=[skip_doc, update_doc, ingest_doc],
                mode="check-remote",
            )
    finally:
        reset()

    assert result["status"] == "ok"
    assert result["mode"] == "check-remote"
    plan = {d["source_path"]: d["action"] for d in result["plan"]}
    assert plan == {
        "docs/skip.md": "SKIP",
        "docs/update.md": "UPDATE",
        "docs/new.md": "INGEST",
    }

    # ── Read-only: exactly one document_list, ZERO writes ────────────────────
    inst = factory.instances[-1]
    assert inst.tool_names() == ["document_list"]
    flat = inst.tool_names()
    assert "memory_ingest" not in flat
    assert "document_delete" not in flat


async def test_check_remote_makes_no_write_calls_when_remote_empty() -> None:
    """An empty remote means every planned doc is INGEST — still a read-only
    plan, never a write."""
    long_ingest = _tool_fn("long_ingest")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    # Default FakeGraphTransport document_list is {"status":"ok","documents":[]}.
    patches, storage_patch, factory = _wire(storage)

    reset = _set_token(_token("writer", ["read", "write"]))
    try:
        with patches, storage_patch, patch(
            "live_mem.core.url_guard._resolve_bounded",
            side_effect=AssertionError("fake transport must not resolve DNS"),
        ):
            result = await long_ingest(
                space_id=_SPACE,
                documents=[
                    {"source_path": _DOC_A["source_path"], "content": _DOC_A["content"]},
                    {"source_path": _DOC_B["source_path"], "content": _DOC_B["content"]},
                ],
                mode="check-remote",
            )
    finally:
        reset()

    actions = {d["source_path"]: d["action"] for d in result["plan"]}
    assert actions == {
        _DOC_A["source_path"]: "INGEST",
        _DOC_B["source_path"]: "INGEST",
    }
    inst = factory.instances[-1]
    assert inst.tool_names() == ["document_list"]
    assert "memory_ingest" not in inst.tool_names()


# =============================================================================
# (3) APPLY — DEFERRED in v1: applied:false with a clear reason, NO blind ingest.
# =============================================================================


async def test_apply_is_deferred_no_blind_ingest() -> None:
    """mode='apply' returns status ok + applied:false + a clear plan-only reason.
    It must NOT perform any ingestion write — no GM client built, no
    memory_ingest issued."""
    long_ingest = _tool_fn("long_ingest")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    patches, storage_patch, factory = _wire(storage)

    reset = _set_token(_token("manager", ["read", "write", "manage"]))
    try:
        with patches, storage_patch:
            result = await long_ingest(
                space_id=_SPACE,
                documents=[{"source_path": _DOC_A["source_path"], "content": _DOC_A["content"]}],
                mode="apply",
            )
    finally:
        reset()

    assert result["status"] == "ok"
    assert result["mode"] == "apply"
    assert result["applied"] is False
    # A clear, structured reason — not a silent no-op.
    assert isinstance(result.get("reason"), str) and result["reason"]
    assert "defer" in result["reason"].lower() or "plan-only" in result["reason"].lower()
    assert result["reason"] == (
        "apply is unavailable in this release; this tool is plan-only. "
        "Use mode='dry-run' or mode='check-remote' to plan. "
        "No documents were ingested."
    )
    assert set(result) == {"status", "space_id", "mode", "applied", "reason"}
    assert result["space_id"] == _SPACE
    for private_or_future_detail in ("D13", "EVOLUTION", "codex-gated", "v2.7.0+"):
        assert private_or_future_detail not in result["reason"]

    # ── No blind ingest: nothing was written to GM ───────────────────────────
    assert factory.instances == []
    flat = [n for inst in factory.instances for n in inst.tool_names()]
    assert "memory_ingest" not in flat


# =============================================================================
# (4) LONG_QUERY — read-only, returns FakeGraphTransport (memory_query) results.
# =============================================================================


@pytest.mark.parametrize("scope", [None, "document"])
async def test_long_query_returns_memory_query_results(scope) -> None:
    """long_query is a thin READ-ONLY tool over LongEngine.query: it issues a
    single memory_query and returns the GM payload verbatim."""
    long_query = _tool_fn("long_query")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    canned = {"status": "ok", "memory_id": _MEM, "results": [{"id": 1, "text": "routing answer"}]}
    patches, storage_patch, factory = _wire(storage, responses={"memory_query": canned})

    reset = _set_token(_token("reader", ["read"]))
    try:
        with patches, storage_patch:
            result = await long_query(space_id=_SPACE, query="how does routing work", limit=5, **({"scope": scope} if scope else {}))
    finally:
        reset()

    # Returned verbatim from the fake transport.
    assert result == (canned if scope is None else {**canned, "space_id": _SPACE, "scope": scope})
    inst = factory.instances[-1]
    assert inst.tool_names() == ["memory_query"]
    (args,) = inst.args_for("memory_query")
    assert args == {"memory_id": _MEM, "query": "how does routing work", "limit": 5}


def test_long_query_is_read_only_annotation() -> None:
    """long_query carries readOnlyHint=True (the contract: a thin read tool)."""
    mcp = MCPServer(name="test-ro")
    graph_tools.register(mcp)
    tool = mcp._tool_manager._tools["long_query"]
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is True


@pytest.mark.parametrize("scopes", [["document"], ["mid_archive"], ["mid_archive", "document"]])
async def test_long_query_answer_synthesizes_only_selected_scoped_passages(scopes):
    def receipt(space_id, query, *, limit, scope, capture_selection="all"):
        return {"status": "ok", "space_id": space_id, "scope": scope, "memory_id": "mem-" + scope,
                "rag_chunks": [{"doc_id": f"doc-{n}", "filename": "same-name.md", "text": f"{scope} evidence {n}"}
                               for n in range(1, limit + 1)],
                "source_documents": [{"id": "same-id", "filename": "same-name.md"}]}

    engine = SimpleNamespace(query=AsyncMock(side_effect=receipt), answer_graph=AsyncMock(return_value={"status": "ok"}))
    citations = [6, len(scopes) * 8]
    answer = {"text": "One grounded answer", "citations": citations}
    provider = SimpleNamespace(
        profile=SimpleNamespace(max_output_tokens=32768, context_window=64000),
        complete=AsyncMock(return_value=SimpleNamespace(finish_reason="stop", text=json.dumps(answer))),
    )
    reset = _set_token(_token("reader", ["read"]))
    try:
        with (patch("live_mem.core.engines.get_engine_registry",
                    return_value=SimpleNamespace(long_engine=lambda: engine)),
              patch("live_mem.core.graph_answer.get_inference_runtime",
                    return_value=SimpleNamespace(chat_provider=lambda: provider))):
            result = await _tool_fn("long_query")(space_id=_SPACE, query="What changed?", answer_scopes=scopes)
    finally:
        reset()

    # Memory is first read over the latest capture of each bank file (#3022); documents as before.
    assert engine.query.call_args_list == [
        call(_SPACE, "What changed?", limit=8, scope=scope,
             **({"capture_selection": "latest"} if scope == "mid_archive" else {})) for scope in scopes]
    if len(scopes) == 1:
        engine.answer_graph.assert_awaited_once_with(_SPACE, scopes[0], "mem-" + scopes[0],
                                                    {"doc-6": "same-name.md", "doc-8": "same-name.md"}, answer["text"])
        assert result["answer_graph"] == {"status": "ok"}
    else:
        engine.answer_graph.assert_not_awaited()
        assert "answer_graph" not in result
    provider.complete.assert_awaited_once()
    request = provider.complete.call_args.args[0]
    policy = request.messages[0].content
    if scopes == ["document"]:
        assert "Answer every part" in policy and "State exactly what is unknown" in policy
        assert "unresolved conflict" in policy and "ingestion time" in policy
        assert "empty text and an empty list" in policy and "cite an unrelated excerpt" in policy
    else:
        assert "If there is insufficient evidence" in policy and "Answer every part" not in policy
    assert request.max_output_tokens == (16384 if scopes == ["document"] else 1000)
    assert request.retry_policy == "none"
    assert set(json.loads(request.response_schema_json)["required"]) == {"text", "citations"}
    assert json.loads(request.messages[1].content) == {
        "question": "What changed?",
        "excerpts": [{"number": index * 8 + n, "origin": scope,
                      "text": f"{scope} evidence {n}", "complete": True}
                     for index, scope in enumerate(scopes) for n in range(1, 9)],
    }
    assert result["answer"] == {"status": "ok", **answer}
    assert [(s["number"], s["scope"], s["filename"]) for s in result["sources"]] == [
        (index * 8 + n, scope, "same-name.md")
        for index, scope in enumerate(scopes) for n in range(1, 9)]


@pytest.mark.parametrize(("window", "limit", "expected"), [
    (64000, 32768, 16384), (64000, 512, 512), (3500, 16384, None), (12000, 16384, None),
])
async def test_long_query_answer_flags_an_excerpt_shortened_to_its_bound(window, limit, expected):
    """#2140 R1-F1: the excerpt is LONG's rendered passage, bounded; a shortened one is
    partial, never silent (the far_header context case lives with the private bundle
    in test_long_chunk_annotation)."""
    from live_mem.core.graph_answer import answer_question

    rendered = 'Source context [introduction; 0:42]: {"recorded": "2022-04-12"}\nMira adopted Pip last week.\n'
    chunk = {"doc_id": "note", "chunk_text": "Mira adopted Pip last week.", "text": rendered + "x" * 6000}
    engine = SimpleNamespace(answer_graph=AsyncMock(return_value={}), query=AsyncMock(return_value={
        "status": "ok", "space_id": _SPACE, "scope": "document", "partial": False, "rag_chunks": [chunk],
        "source_documents": [{"id": "note", "filename": "note.md"}],
    }))
    provider = SimpleNamespace(
        profile=SimpleNamespace(max_output_tokens=limit, context_window=window),
        complete=AsyncMock(return_value=SimpleNamespace(
            finish_reason="stop", text='{"text":"In early April 2022.","citations":[1]}')),
    )
    with patch("live_mem.core.graph_answer.get_inference_runtime",
               return_value=SimpleNamespace(chat_provider=lambda: provider)):
        result = await answer_question(engine, _SPACE, "When did Mira adopt Pip?", ["document"], AsyncMock(return_value=None))
    request = provider.complete.call_args.args[0]
    system, payload = (m.content for m in request.messages)
    remaining = window - len(system) - len(request.response_schema_json) - len(payload) - 1
    assert request.max_output_tokens == (expected if expected is not None else remaining)
    assert request.max_output_tokens >= min(1000, limit)
    if window == 12000:
        assert 1000 < request.max_output_tokens < 16384
    (excerpt,) = json.loads(payload)["excerpts"]
    (source,) = result["sources"]
    assert excerpt["text"] == source["passage"]
    assert chunk["text"].startswith(source["passage"])
    assert source["passage"].startswith(rendered)
    assert excerpt["complete"] is source["complete"] is (window != 3500)
    assert (source["passage"] == chunk["text"]) is (window != 3500)
    assert result["corpora"] == [{"scope": "document", "status": "ok", "partial": window == 3500}]


@pytest.mark.parametrize(("body", "window"), [("x", 16000), ("記", 131072), ("記", 2000)])
async def test_long_query_answer_fits_the_aggregate_prompt_to_the_provider_budget(body, window):
    """#2140 R2-F1 / #2241: all sixteen excerpts (both corpora) fit the provider window
    whole-prompt, keeping each rendered source context first and marking what was
    shortened; a window too small for any evidence is unavailable, never sent."""
    from live_mem.core.graph_answer import _INSTRUCTIONS, answer_question

    header = "Source context [introduction; 0:42]: 2022-04-12\n"

    def receipt(space_id, query, *, limit, scope, capture_selection="all"):
        return {"status": "ok", "space_id": space_id, "scope": scope, "partial": False,
                "rag_chunks": [{"doc_id": f"{scope}-{n}", "filename": f"{n}.md",
                                "text": header + body * (4000 - len(header))} for n in range(limit)]}

    engine = SimpleNamespace(query=AsyncMock(side_effect=receipt))
    provider = SimpleNamespace(
        profile=SimpleNamespace(max_output_tokens=1000, context_window=window),
        complete=AsyncMock(return_value=SimpleNamespace(
            finish_reason="stop", text='{"text":"On 2022-04-12.","citations":[1,16]}')),
    )
    with patch("live_mem.core.graph_answer.get_inference_runtime",
               return_value=SimpleNamespace(chat_provider=lambda: provider)):
        result = await answer_question(engine, _SPACE, "When?", ["mid_archive", "document"],
                                       AsyncMock(return_value=None))
    assert len(result["sources"]) == 16
    if window == 2000:
        assert result["answer"] == {"status": "unavailable"}
        provider.complete.assert_not_awaited()
        return
    request = provider.complete.call_args.args[0]
    payload = request.messages[1].content
    assert len(payload) + len(_INSTRUCTIONS) + request.max_output_tokens < window
    excerpts = json.loads(payload)["excerpts"]
    assert [e["text"] for e in excerpts] == [s["passage"] for s in result["sources"]]
    assert all(e["text"].startswith(header) and e["complete"] is False for e in excerpts)
    assert result["answer"] == {"status": "ok", "text": "On 2022-04-12.", "citations": [1, 16]}
    # This engine does not echo a latest-only selection, so its archive read covered history (#3022).
    assert result["corpora"] == [{"scope": "mid_archive", "status": "ok", "partial": True, "captures": "history"},
                                 {"scope": "document", "status": "ok", "partial": True}]


@pytest.mark.parametrize("failure", ["wrong_scope", "empty", "partial_empty", "partial_irrelevant", "partial_supported", "failed_read", "vector_failure", "revoked_before", "revoked_after", "forged_citation"])
async def test_long_query_answer_refuses_unproven_evidence_or_access(failure):
    from live_mem.core.graph_answer import answer_question

    engine = SimpleNamespace(answer_graph=AsyncMock(return_value={}), query=AsyncMock(return_value={
        "status": "error" if failure == "failed_read" else "ok", "space_id": _SPACE,
        "partial": failure.startswith("partial"),
        "rag_unavailable": failure == "vector_failure",
        "scope": "mid_archive" if failure == "wrong_scope" else "document",
        "rag_chunks": [] if failure in {"empty", "partial_empty"} else [{"doc_id": "doc", "filename": "report.md", "text": "Private evidence"}],
    }))
    denied = {"status": "error", "code": "access_denied"}
    authorize = AsyncMock(side_effect=[denied if failure == "revoked_before" else None,
                                       denied if failure == "revoked_after" else None, None])
    provider = SimpleNamespace(
        profile=SimpleNamespace(max_output_tokens=1000, context_window=16000),
        complete=AsyncMock(return_value=SimpleNamespace(
            finish_reason="stop", text=({'partial_irrelevant': '{"text":"","citations":[]}',
                                         'partial_supported': '{"text":"Answer","citations":[1]}'}.get(failure, '{"text":"Answer","citations":[99]}')))),
    )
    with patch("live_mem.core.graph_answer.get_inference_runtime",
               return_value=SimpleNamespace(chat_provider=lambda: provider)):
        result = await answer_question(engine, _SPACE, "What changed?", ["document"], authorize)
    engine.query.assert_awaited_once_with(_SPACE, "What changed?", limit=8, scope="document")
    if failure.startswith("revoked"):
        assert result == denied
    elif failure == "empty":
        assert result["answer"] == {"status": "insufficient"}
        assert result["corpora"] == [{"scope": "document", "status": "empty", "partial": False}]
    elif failure.startswith("partial"):
        assert result["answer"] == ({"status": "ok", "text": "Answer", "citations": [1]}
                                     if failure == "partial_supported" else {"status": "insufficient"})
        assert result["corpora"][0]["partial"] is True
    elif failure in {"wrong_scope", "failed_read", "vector_failure"}:
        assert result["answer"] == {"status": "unavailable"}
        assert result["sources"] == []
        assert result["corpora"] == [{"scope": "document", "status": "unavailable"}]
    else:
        assert result["answer"] == {"status": "unavailable"}
        assert result["sources"][0]["passage"] == "Private evidence"
    assert engine.answer_graph.await_count == int(failure == "partial_supported")
    assert provider.complete.await_count == int(failure in {"revoked_after", "forged_citation", "partial_irrelevant", "partial_supported"})


# =============================================================================
# (5) VOLATILE — source_path basename activeContext.md / progress.md is REJECTED
# by default; include_volatile opt-in requires 'manage' (refused without) and
# emits the long_ingest_volatile_optin audit.
# =============================================================================


async def test_ingest_permission_floor_including_empty_volatile_optin() -> None:
    """Read is insufficient; write admits ordinary plans and opt-in needs manage."""
    long_ingest = _tool_fn('long_ingest')
    storage = FakeStorage()
    await storage.put_json(f'{_SPACE}/_meta.json', _meta_connected())
    patches, storage_patch, factory = _wire(storage)
    documents = [{'source_path': _DOC_A['source_path'], 'content': _DOC_A['content']}]
    with patches, storage_patch:
        for permissions, volatile, expected in [
            (['read'], False, 'error'), (['read', 'write'], False, 'ok'),
            (['read', 'write'], True, 'error'), (['read', 'write'], 1, 'error'),
            (['read', 'write', 'manage'], True, 'ok'),
        ]:
            reset = _set_token(_token('floor', permissions))
            try:
                result = await long_ingest(space_id=_SPACE, documents=documents,
                                           include_volatile=volatile)
            finally:
                reset()
            assert result['status'] == expected
    assert factory.instances == []


async def test_volatile_source_path_rejected_by_default() -> None:
    """A planned doc whose source_path basename is a configured volatile file
    (activeContext.md / progress.md) is REJECTED from canonical ingestion by
    default — even on a harmless dry-run, the guard fires before planning."""
    long_ingest = _tool_fn("long_ingest")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    patches, storage_patch, factory = _wire(storage)

    reset = _set_token(_token("writer", ["read", "write"]))
    try:
        with patches, storage_patch:
            result = await long_ingest(
                space_id=_SPACE,
                documents=[
                    {"source_path": "memory-bank/activeContext.md", "content": "ctx"},
                    {"source_path": _DOC_A["source_path"], "content": _DOC_A["content"]},
                ],
                mode="dry-run",
            )
    finally:
        reset()

    assert result["status"] == "error"
    # The rejected volatile basename is named in the message.
    assert "activeContext.md" in result["message"]
    assert "volatile" in result["message"].lower()
    # Refused before any transport contact.
    assert factory.instances == []


async def test_volatile_optin_refused_without_manage() -> None:
    """include_volatile=True requires the 'manage' permission. A write-only
    token is REFUSED with the manage error; nothing is planned, no audit fires,
    no transport built (gate is BEFORE the audit emit)."""
    long_ingest = _tool_fn("long_ingest")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    patches, storage_patch, factory = _wire(storage)

    reset = _set_token(_token("writer", ["read", "write"]))
    try:
        with patches, storage_patch:
            result = await long_ingest(
                space_id=_SPACE,
                documents=[{"source_path": "memory-bank/progress.md", "content": "prog"}],
                mode="dry-run",
                include_volatile=True,
            )
    finally:
        reset()

    assert result["status"] == "error"
    assert "manage" in result["message"]
    assert factory.instances == []


async def test_volatile_optin_with_manage_emits_audit_and_plans(caplog) -> None:
    """include_volatile=True + a 'manage' token PROCEEDS: the volatile doc is
    planned (dry-run), and EXACTLY one structured long_ingest_volatile_optin
    audit line fires on live_mem.audit (reuse of the P4-8 tool-layer pattern)."""
    long_ingest = _tool_fn("long_ingest")

    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    patches, storage_patch, factory = _wire(storage)

    def _optin_lines() -> list:
        return [
            r
            for r in caplog.records
            if r.name == "live_mem.audit" and "long_ingest_volatile_optin" in r.message
        ]

    vol_doc = {"source_path": "memory-bank/activeContext.md", "content": "ctx"}

    reset = _set_token(_token("manager", ["read", "write", "manage"]))
    try:
        with caplog.at_level(logging.INFO, logger="live_mem.audit"), patches, storage_patch:
            result = await long_ingest(
                space_id=_SPACE,
                documents=[vol_doc],
                mode="dry-run",
                include_volatile=True,
            )
    finally:
        reset()

    # The opt-in let the volatile doc through the plan.
    assert result["status"] == "ok"
    planned = {d["source_path"] for d in result["planned"]}
    assert "memory-bank/activeContext.md" in planned
    # dry-run is still zero-transport even on the opt-in path.
    assert factory.instances == []

    # ── Exactly one audit line, structured, naming the volatile source_path ──
    lines = _optin_lines()
    assert len(lines) == 1
    payload = json.loads(lines[-1].message)
    assert payload["event"] == "long_ingest_volatile_optin"
    assert payload["space_id"] == _SPACE
    assert payload["caller"] == "manager"
    # The audit enumerates the volatile source_paths that were force-admitted.
    assert "memory-bank/activeContext.md" in payload["volatile_source_paths"]


async def test_volatile_optin_no_audit_on_default_or_refused(caplog) -> None:
    """The audit fires ONLY on an authorized opt-in: never on a default (no
    include_volatile) ingest of durable docs, and never on a refused opt-in
    (write-only token) — the audit is emitted AFTER the manage gate."""
    long_ingest = _tool_fn("long_ingest")

    def _optin_lines() -> list:
        return [
            r
            for r in caplog.records
            if r.name == "live_mem.audit" and "long_ingest_volatile_optin" in r.message
        ]

    # ── (a) default dry-run of a durable doc -> no audit ─────────────────────
    storage = FakeStorage()
    await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    patches, storage_patch, _f = _wire(storage)
    reset = _set_token(_token("writer", ["read", "write"]))
    try:
        with caplog.at_level(logging.INFO, logger="live_mem.audit"), patches, storage_patch:
            await long_ingest(
                space_id=_SPACE,
                documents=[{"source_path": _DOC_A["source_path"], "content": _DOC_A["content"]}],
                mode="dry-run",
            )
    finally:
        reset()
    assert _optin_lines() == []

    # ── (b) refused opt-in (write-only) -> no audit (gate first) ─────────────
    caplog.clear()
    storage2 = FakeStorage()
    await storage2.put_json(f"{_SPACE}/_meta.json", _meta_connected())
    patches2, storage_patch2, _f2 = _wire(storage2)
    reset2 = _set_token(_token("writer", ["read", "write"]))
    try:
        with caplog.at_level(logging.INFO, logger="live_mem.audit"), patches2, storage_patch2:
            res = await long_ingest(
                space_id=_SPACE,
                documents=[{"source_path": "memory-bank/progress.md", "content": "prog"}],
                mode="dry-run",
                include_volatile=True,
            )
    finally:
        reset2()
    assert res["status"] == "error"
    assert _optin_lines() == []


# =============================================================================
# (6) NEGATIVE-IMPORT — no long_ingest/long_query code path imports the commit
# path. AST over tools/graph.py + long_engine.py + graph_bridge.py.
# =============================================================================

import live_mem.core.graph_bridge as _gb_mod  # noqa: E402

_GRAPH_TOOLS_SRC = Path(inspect.getsourcefile(graph_tools)).read_text(encoding="utf-8")  # type: ignore[arg-type]
_GRAPH_TOOLS_TREE = ast.parse(_GRAPH_TOOLS_SRC)

_LONG_SRC = Path(inspect.getsourcefile(LongEngine)).read_text(encoding="utf-8")  # type: ignore[arg-type]
_LONG_TREE = ast.parse(_LONG_SRC)

_BRIDGE_SRC = Path(inspect.getsourcefile(_gb_mod)).read_text(encoding="utf-8")  # type: ignore[arg-type]
_BRIDGE_TREE = ast.parse(_BRIDGE_SRC)


def _imports_of(tree: ast.AST) -> list[str]:
    out: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out.append("import " + ", ".join(a.name for a in node.names))
        elif isinstance(node, ast.ImportFrom):
            prefix = "." * (node.level or 0)
            out.append(
                f"from {prefix}{node.module or ''} import "
                + ", ".join(a.name for a in node.names)
            )
    return out


# Commit-path modules the long/graph tool + engine + bridge path must never
# import. ``hivemind`` is the strict blanket marker (its __init__ eagerly loads
# the commit-state module), matching test_long_engine.py.
# Immutable IDs, plus the selective-maintenance context propagated to Graph
# (#1419); neither module imports the commit path.
_INDEPENDENT_INFERENCE_IMPORTS = frozenset({
    "from hivemind_inference.registry import EMBEDDING_PROVIDER_IDS",
    "from hivemind_inference.selective_maintenance import CURRENT, PARENT_HEADER",
})

_COMMIT_MODULE_MARKERS = (
    "consolidator",
    "hivemind",
    "write_sink",
    "engines.mid",
    "mid_engine",
)


@pytest.mark.parametrize(
    "label, tree",
    [
        ("tools/graph.py", _GRAPH_TOOLS_TREE),
        ("long_engine.py", _LONG_TREE),
        ("graph_bridge.py", _BRIDGE_TREE),
    ],
)
def test_long_path_imports_no_commit_module(label: str, tree: ast.AST) -> None:
    """No module on the long_ingest / long_query code path imports a commit-path
    module (consolidator / hivemind / write_sink / mid engine)."""
    for imp in _imports_of(tree):
        # Only these exact imports from the independent inference package are
        # allowed; test_p13_inference_package.py pins its dependency direction.
        if imp in _INDEPENDENT_INFERENCE_IMPORTS:
            continue
        low = imp.lower()
        for marker in _COMMIT_MODULE_MARKERS:
            assert marker not in low, f"{label}: forbidden commit-path import: {imp}"


@pytest.mark.parametrize(
    "label, tree",
    [
        ("tools/graph.py", _GRAPH_TOOLS_TREE),
        ("long_engine.py", _LONG_TREE),
        ("graph_bridge.py", _BRIDGE_TREE),
    ],
)
def test_long_path_has_no_commit_authority_symbols(label: str, tree: ast.AST) -> None:
    """No commit-authority name/attr (assert_commit_allowed) appears anywhere on
    the long path — the AST ignores docstring/comment prose that merely NAMES the
    forbidden symbol as forbidden."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            assert node.id != "assert_commit_allowed", label
        if isinstance(node, ast.Attribute):
            assert node.attr != "assert_commit_allowed", label


def test_plan_ingest_is_async_and_adds_no_apply_authority() -> None:
    """P4-7 contributes a planner, never an apply seam.

    The complete ten-member public async surface is owned by
    test_long_engine.py; this phase test asserts only its unique delta.
    """
    assert inspect.iscoroutinefunction(LongEngine.plan_ingest)
    assert not hasattr(LongEngine, "apply")


# =============================================================================
# Determinism — same inputs, same plan + same recorded calls (no clock/uuid).
# =============================================================================


async def test_check_remote_is_deterministic() -> None:
    async def run() -> tuple[dict, list[str]]:
        storage = FakeStorage()
        await storage.put_json(f"{_SPACE}/_meta.json", _meta_connected())
        responses = {
            "document_list": _doc_list_response(
                [{"source_path": _DOC_A["source_path"], "sha256": _sha256("stale")}]
            )
        }
        patches, storage_patch, factory = _wire(storage, responses=responses)
        long_ingest = _tool_fn("long_ingest")
        reset = _set_token(_token("writer", ["read", "write"]))
        try:
            with patches, storage_patch:
                result = await long_ingest(
                    space_id=_SPACE,
                    documents=[
                        {"source_path": _DOC_A["source_path"], "content": _DOC_A["content"]},
                        {"source_path": _DOC_B["source_path"], "content": _DOC_B["content"]},
                    ],
                    mode="check-remote",
                )
        finally:
            reset()
        names = [n for inst in factory.instances for n in inst.tool_names()]
        return result, names

    r1, names1 = await run()
    r2, names2 = await run()
    assert r1 == r2
    assert names1 == names2


@pytest.mark.parametrize("outcome", ["measured", "no_usage", "raised"])
async def test_long_query_answer_reports_its_model_tokens_to_the_space(monkeypatch, outcome):
    """#2170: a document answer's tokens count for its space; a call without usage is unmeasured."""
    from live_mem.core import analytics
    from live_mem.core.graph_answer import answer_question

    seen = []
    meter = SimpleNamespace(add=lambda space, counts: seen.append((space, counts)))
    monkeypatch.setattr(analytics, "get_writer", lambda: SimpleNamespace(usage=meter))
    engine = SimpleNamespace(answer_graph=AsyncMock(return_value={}), query=AsyncMock(return_value={
        "status": "ok", "space_id": _SPACE, "scope": "document", "partial": False,
        "rag_chunks": [{"doc_id": "note", "text": "Mira adopted Pip."}],
        "source_documents": [{"id": "note", "filename": "note.md"}],
    }))
    reply = SimpleNamespace(finish_reason="stop", text='{"text":"Last week.","citations":[1]}',
                            **({"input_tokens": 40, "output_tokens": 8} if outcome == "measured" else {}))
    provider = SimpleNamespace(
        profile=SimpleNamespace(max_output_tokens=1000, context_window=64000),
        complete=AsyncMock(side_effect=RuntimeError("provider down") if outcome == "raised" else None,
                           return_value=reply),
    )
    with patch("live_mem.core.graph_answer.get_inference_runtime",
               return_value=SimpleNamespace(chat_provider=lambda: provider)):
        try:
            await answer_question(engine, _SPACE, "When?", ["document"], AsyncMock(return_value=None))
        except RuntimeError:
            assert outcome == "raised"
    assert seen == [(_SPACE, (40, 8, 0, 0, 0) if outcome == "measured" else (0, 0, 1, 0, 0))]
