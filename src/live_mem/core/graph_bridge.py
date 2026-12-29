# -*- coding: utf-8 -*-
"""
Service Graph Bridge — Pont entre Live Memory et Graph Memory.

Ce service permet à un space de pousser ses fichiers bank consolidés
dans une instance Graph Memory (graphe de connaissances) pour la
mémoire long terme.

Flux de push :
    1. Connexion MCP Streamable HTTP à graph-memory
    2. Vérification/création de la mémoire cible
    3. Synchronisation : delete + re-ingest pour chaque fichier bank
    4. Nettoyage des fichiers obsolètes dans graph-memory
    5. Mise à jour des métadonnées du space

Communication : protocole MCP via Streamable HTTP (SDK officiel mcp==2.3.0).
Graph Memory est un service externe, on utilise son API MCP telle quelle.

Migration SSE → Streamable HTTP (issue #1) :
    - Remplace httpx + httpx-sse par mcp.client.streamable_http
    - Endpoint : /sse → /mcp
    - Plus de handshake manuel (le SDK gère initialize automatiquement)
    - Chaque call_tool crée sa propre session (évite les conflits
      de cancel scope quand appelé depuis le serveur MCP)

Voir le README de graph-memory pour les outils disponibles :
    - memory_create, memory_list, memory_stats
    - memory_ingest, document_list, document_delete
"""

import os
import json
import math
import time
import base64
import hashlib
import asyncio
import inspect
from contextlib import AsyncExitStack, ExitStack, asynccontextmanager
from contextvars import ContextVar
import logging
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Optional, Any

from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
import httpx2

from ..config import get_settings
from .storage import get_storage, bank_relpath
from .models import GraphMemoryConfig, EMBEDDED_TOKEN_SENTINEL
from .auth_long_ingest import managed_ingest_caller, put_managed_ingest_binding
from .chunk_render import rebound
from .memory_id import derive_memory_id, reserved_space_error
from .embedded_secret import resolve_embedded_token
from .graph_secret_refs import (
    GraphSecretRefError, REF_ERROR, ReferenceClient, reference_context,
    resolve_graph_secret, parse_reference_metadata,
)
from .url_guard import validate_gm_url
from .reservation_guard import assert_space_not_reserved

logger = logging.getLogger("live_mem.graph_bridge")
_GRAPH_REQUEST_HEADERS: ContextVar[dict | None] = ContextVar("graph_request_headers", default=None)
_GRAPH_REQUEST_TIMEOUT: ContextVar[float | None] = ContextVar("graph_request_timeout", default=None)


def _graph_http_limits():
    # Bundled Uvicorn expires idle sockets at 5s. Leave a client-side margin
    # instead of racing its close; retain HTTPX's existing connection caps.
    return httpx2.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=4.0)


async def _apply_graph_request_headers(request) -> None:
    """Apply call-scoped credentials and discard cookies retained by the pool."""
    request.headers.pop("cookie", None)
    headers = _GRAPH_REQUEST_HEADERS.get()
    if headers:
        request.headers.update(headers)
    timeout = _GRAPH_REQUEST_TIMEOUT.get()
    if timeout is not None and isinstance(getattr(request, 'extensions', None), dict):
        request.extensions['timeout'] = {key: timeout for key in ('connect', 'read', 'write', 'pool')}


async def _finish_local_mutation(operation):
    """Drain a started local write before cancellation releases its caller's lock."""
    task = asyncio.create_task(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        while not task.done():
            try:
                await asyncio.shield(task)
            except asyncio.CancelledError:
                continue
            except Exception:
                break
        if not task.cancelled():
            task.exception()  # Consume any write error; cancellation remains visible.
        raise

def _local_store_caller(space_id=None) -> bool:
    """#2223: the ingress-bound ``off`` caller on the authority-store runtime.

    #2913: or, for ``space_id``, the local job of this task (an ``off`` capture
    whose captured submission was proven for this epoch and common space).
    """
    from ..auth.context import get_local_caller
    from .auth_runtime import get_auth_runtime
    from .local_mode import current_local_job
    runtime = get_auth_runtime()
    local = get_local_caller() is not None or (
        space_id is not None and current_local_job(space_id) is not None)
    return local and runtime is not None and getattr(runtime, '_store_only', False)


def _local_job_storage(space_id, storage):
    """#2913 (§7.5): the storage of an ``off`` job's LONG bookkeeping.

    Inside a local job scope (an ``off`` capture being projected) every write
    re-proves the job's epoch and common space first; elsewhere unchanged.
    """
    from .local_mode import LocalJobStorage, current_local_job
    submission = current_local_job(space_id)
    return storage if submission is None else LocalJobStorage(storage, submission, space_id)


async def _prove_local_job(space_id):
    """Re-prove an ``off`` job's epoch and space before a remote LONG effect."""
    from .local_mode import LocalJobStorage, current_local_job
    submission = current_local_job(space_id)
    if submission is not None:
        await LocalJobStorage(get_storage(), submission, space_id).prove()


_long_listener: Optional[Callable[[str, float], None]] = None


def set_long_listener(listener: Optional[Callable[[str, float], None]]) -> None:
    """Register the one OP3 observer told about confirmed LONG outcomes."""
    global _long_listener
    _long_listener = listener


def _long_changed(space_id: str, delay: float = 0.0) -> None:
    """Tell the operational observer a LONG outcome was confirmed for a space.

    Synchronous, I/O-free and swallowed: the confirmed business result is never
    altered by an observation notice, and nothing here awaits Graph or the store.
    """
    listener = _long_listener
    if listener is None or type(space_id) is not str:
        return
    try:
        listener(space_id, delay)
    except Exception:
        logger.warning("LONG observation notice failed; the outcome is unaffected")


_JOB_SETTLED = frozenset({"succeeded", "failed", "cancelled", "skipped", "changed_skipped", "held"})


def _job_settled(reply: object) -> bool:
    """A Graph job reply showing a settled job: a confirmed source outcome."""
    if type(reply) is not dict:
        return False
    if reply.get("status") in _JOB_SETTLED:
        return True
    jobs = reply.get("jobs")
    return type(jobs) is list and any(type(job) is dict and job.get("status") in _JOB_SETTLED for job in jobs)


# P7-3 — classification EXPLICITE du binding persisté dans le bloc
# ``graph_memory`` (jamais inférée depuis url/token).
_BINDING_EMBEDDED = "embedded"
_BINDING_EXPLICIT = "explicit"
_BANK_PROJECTION_PREFIX = "__hivemind_bank__/"
_GRAPH_VIEW_MAX_NODES = 160
_GRAPH_VIEW_MAX_EDGES = 320


# P4-6: every long/graph status response carries this explicit marker so callers
# can never mistake the long graph for an authority. It is protocol-derived only
# and never on the commit / rollback / audit / recovery path (ADR-0010).
_LONG_AUTHORITY_MARKER: dict = {
    "derived": True,
    "authoritative": False,
    "authority_note": (
        "long graph is protocol-derived, not authoritative — never on the "
        "commit / rollback / audit / recovery path (ADR-0010)"
    ),
}

# Space incarnation shape written by ``datetime.now(timezone.utc).isoformat()``.
_INCARNATION_SHAPE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{6})?(?:Z|\+00:00)")


def _document_fields(d: dict) -> dict:
    """Allowlisted catalogue fields; backend URIs, hashes and metadata stay out."""
    return {
        "document_id": d.get("document_id") or d.get("id"),
        "filename": d.get("filename"),
        "sha256": d.get("sha256") or d.get("hash"),
        "source_path": d.get("source_path"),
        "repo_path": d.get("repo_path"),
        "source_modified_at": d.get("source_modified_at"),
        "ingested_at": d.get("ingested_at"),
        "ingestion_status": d.get("ingestion_status") or d.get("status") or "unknown",
        "last_ingest_job_id": d.get("last_ingest_job_id"),
        "chunk_count": d.get("chunk_count", 0),
        "size_bytes": d.get("size_bytes", 0),
        "text_length": d.get("text_length", 0),
        "content_type": d.get("content_type"),
    }


def _archive_capture_field(document: dict) -> dict:
    stamp = document.get("captured_at")
    return {"captured_at": stamp} if isinstance(stamp, str) and _INCARNATION_SHAPE.fullmatch(stamp) else {}


_EMBEDDING_COLLECTION_ERROR_REASONS: dict[str, frozenset[str]] = {
    # Exact reason/state pairs reachable from
    # VectorStoreService.get_collection_info(). Mutation, restore, export, and
    # per-call dynamic-evidence failures are deliberately not status values.
    "reindex_required": frozenset(
        {
            "active_alias_invalid",
            "fingerprint_mismatch",
            "invalid_metadata",
            "legacy_nonempty",
            "legacy_unreadable",
            "memory_namespace_mismatch",
            "payload_ownership_mismatch",
            "shadow_invalid",
            "static_profile_mismatch",
            "vector_config_mismatch",
        }
    ),
    "unavailable": frozenset(
        {
            "active_alias_unreadable",
            "canonical_unreadable",
            "embedding_profile_unavailable",
            "qdrant_unreadable",
            "shadow_validation_failed",
        }
    ),
}
_LOWER_HEX_DIGITS = frozenset("0123456789abcdef")
_REINDEX_PHASES = frozenset(
    {
        "admission",
        "snapshot",
        "rebuild",
        "validate",
        "pre_switch",
        "activated",
        "verified",
    }
)
_REINDEX_ACTIVE_STATES = frozenset(
    {"missing", "ready", "reindex_required", "unavailable"}
)
_REINDEX_MAX_SOURCE_DOCUMENTS = 10_000
_REINDEX_MAX_SOURCE_CHUNKS = 250_000
_REINDEX_ERROR_REASONS = frozenset(
    {
        "active_target_changed",
        "activation_unverified",
        # #1281: Core refused the managed caller's ticket right before the switch.
        "auth17_ticket_denied",
        "backend_unavailable",
        "chunking_config_changed",
        "chunking_config_unavailable",
        "embedding_failed",
        "embedding_identity_changed",
        "embedding_invalid",
        "embedding_profile_changed",
        "initial_state_invalid",
        "maintenance_unavailable",
        "namespace_busy",
        "post_switch_unverified",
        "shadow_collision",
        "shadow_creation_failed",
        "shadow_invalid",
        "shadow_write_failed",
        "source_changed",
        "source_chunk_accounting_mismatch",
        "source_chunking_failed",
        "source_chunks_empty",
        "source_document_duplicate",
        "source_extraction_failed",
        "source_hash_mismatch",
        "source_inventory_empty",
        "source_inventory_invalid",
        "source_inventory_unavailable",
        "source_metadata_mismatch",
        "source_object_duplicate",
        "source_object_mismatch",
        "source_object_unavailable",
        "source_ownership_invalid",
        "source_size_limit_exceeded",
        "source_size_mismatch",
        "source_status_invalid",
    }
)
_REINDEX_POST_SWITCH_ERROR_REASONS = frozenset(
    {"activation_unverified", "post_switch_unverified"}
)
_REINDEX_BOUNDARY_ERROR_REASONS = frozenset(
    {
        "archive_destination_changed",
        "archive_not_configured",
        "archive_unavailable",
        "binding_unavailable",
        "invalid_result",
        "reindex_failed",
        "runtime_unavailable",
        "space_not_found",
        "unsupported_runtime",
    }
)
_REINDEX_RESULT_KEYS = frozenset(
    {
        "status",
        "phase",
        "reason",
        "operation_id",
        "source_documents",
        "source_chunks",
        "vectors_written",
        "activated",
        "active_state",
    }
)
# A bounded source can still require tens of thousands of sequential provider
# batches. The ordinary 120-second Graph Memory client deadline would make the
# public maintenance path unusable and manufacture an ambiguous activation.
# Keep a finite ceiling, but make it maintenance-sized; operator-facing MCP
# clients and proxies must keep their own request open for the same call.
_REINDEX_CLIENT_TIMEOUT_SECONDS = 7 * 24 * 60 * 60


def _reindex_error(reason: str) -> dict:
    if reason not in _REINDEX_ERROR_REASONS | _REINDEX_BOUNDARY_ERROR_REASONS:
        reason = "reindex_failed"
    return {
        "status": "error",
        "phase": "admission",
        "reason": reason,
        "operation_id": None,
        "source_documents": 0,
        "source_chunks": 0,
        "vectors_written": 0,
        "activated": False,
        "active_state": "unavailable",
    }


def _reindex_uncertain(reason: str) -> dict:
    """Return a retry-unsafe envelope once non-idempotent dispatch may have run."""
    result = _reindex_error(reason)
    result.update({"phase": "activated", "activated": True})
    return result


def _invalid_reindex_result() -> dict:
    return _reindex_uncertain("invalid_result")


def _reindex_result_view(raw: object) -> dict:
    """Project the embedded maintenance response onto one exact safe schema."""
    if type(raw) is not dict or set(raw) != _REINDEX_RESULT_KEYS:
        return _invalid_reindex_result()
    status = raw.get("status")
    phase = raw.get("phase")
    reason = raw.get("reason")
    operation_id = raw.get("operation_id")
    active_state = raw.get("active_state")
    activated = raw.get("activated")
    counts = (
        raw.get("source_documents"),
        raw.get("source_chunks"),
        raw.get("vectors_written"),
    )
    if (
        status not in {"ok", "error"}
        or phase not in _REINDEX_PHASES
        or active_state not in _REINDEX_ACTIVE_STATES
        or type(activated) is not bool
        or any(type(value) is not int or value < 0 for value in counts)
        or counts[0] > _REINDEX_MAX_SOURCE_DOCUMENTS
        or counts[1] > _REINDEX_MAX_SOURCE_CHUNKS
        or counts[2] > counts[1]
        or (
            operation_id is not None
            and (
                type(operation_id) is not str
                or len(operation_id) != 32
                or any(character not in _LOWER_HEX_DIGITS for character in operation_id)
            )
        )
    ):
        return _invalid_reindex_result()
    if status == "ok":
        if (
            phase != "verified"
            or reason is not None
            or operation_id is None
            or activated is not True
            or active_state != "ready"
            or counts[0] < 1
            or counts[1] < 1
            or counts[1] < counts[0]
            or counts[1] != counts[2]
        ):
            return _invalid_reindex_result()
    elif (
        type(reason) is not str
        or reason not in _REINDEX_ERROR_REASONS
        or phase == "verified"
        or (phase == "activated") != activated
        or (reason in _REINDEX_POST_SWITCH_ERROR_REASONS) != activated
        or (activated and active_state != "unavailable")
    ):
        return _invalid_reindex_result()
    return {
        "status": status,
        "phase": phase,
        "reason": reason,
        "operation_id": operation_id,
        "source_documents": counts[0],
        "source_chunks": counts[1],
        "vectors_written": counts[2],
        "activated": activated,
        "active_state": active_state,
    }


def _invalid_embedding_collection_view() -> dict:
    """Return a fresh fixed failure; never reflect malformed backend values."""
    return {"state": "unavailable", "reason": "invalid_status"}


def _embedding_identity_view(raw: object) -> dict | None:
    """Only model diagnostics may cross this service boundary, never raw metadata."""
    from hivemind_inference.registry import EMBEDDING_PROVIDER_IDS

    def model(value):
        return (type(value) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/@+-]{0,255}", value)
                and "://" not in value and not value.startswith(("sk-", "gsk_", "AIza")))

    def role(value, persisted=False):
        keys = {"provider", "model", "dimensions"}
        if persisted:
            keys |= {"resolved_model", "model_evidence", "profile_fingerprint"}
        if type(value) is not dict or any(type(key) is not str for key in value) or set(value) != keys:
            return None
        if (type(value["provider"]) is not str or value["provider"] not in EMBEDDING_PROVIDER_IDS
                or not model(value["model"]) or type(value["dimensions"]) is not int
                or not 1 <= value["dimensions"] <= 2**31 - 1):
            return None
        if persisted:
            resolved = value["resolved_model"]
            evidence = value["model_evidence"]
            fingerprint = value["profile_fingerprint"]
            if (type(evidence) is not str or evidence not in {"configured_only", "provider_reported", "immutable_digest"}
                    or (resolved is not None and not model(resolved))
                    or (evidence == "provider_reported" and resolved is None)
                    or (evidence == "configured_only" and resolved is not None)
                    or type(fingerprint) is not str or len(fingerprint) != 64
                    or any(character not in _LOWER_HEX_DIGITS for character in fingerprint)):
                return None
        return dict(value)

    if type(raw) is not dict or any(type(key) is not str for key in raw) or set(raw) != {"configured", "persisted"}:
        return None
    configured = role(raw["configured"])
    persisted = role(raw["persisted"], True) if raw["persisted"] is not None else None
    if configured is None or (raw["persisted"] is not None and persisted is None):
        return None
    return {"configured": configured, "persisted": persisted}


def _embedding_collection_view(raw: object) -> dict:
    """Project one strict, value-free ``memory_stats`` collection status."""
    if type(raw) is not dict:
        return _invalid_embedding_collection_view()

    keys = tuple(dict.keys(raw))
    if any(type(key) is not str for key in keys):
        return _invalid_embedding_collection_view()
    state = dict.get(raw, "state")
    if type(state) is not str:
        return _invalid_embedding_collection_view()

    if state == "missing":
        if len(keys) == 1 and "state" in raw:
            return {"state": "missing"}
        return _invalid_embedding_collection_view()

    if state == "ready":
        if (
            len(keys) != 3
            or "state" not in raw
            or "profile_fingerprint" not in raw
            or "points_count" not in raw
        ):
            return _invalid_embedding_collection_view()
        fingerprint = dict.get(raw, "profile_fingerprint")
        points_count = dict.get(raw, "points_count")
        if (
            type(fingerprint) is not str
            or len(fingerprint) != 64
            or any(character not in _LOWER_HEX_DIGITS for character in fingerprint)
            or type(points_count) is not int
            or points_count < 0
        ):
            return _invalid_embedding_collection_view()
        return {
            "state": "ready",
            "profile_fingerprint": fingerprint,
            "points_count": points_count,
        }

    if state in _EMBEDDING_COLLECTION_ERROR_REASONS:
        if (
            len(keys) != 2
            or "state" not in raw
            or "reason" not in raw
        ):
            return _invalid_embedding_collection_view()
        reason = dict.get(raw, "reason")
        if (
            type(reason) is not str
            or reason not in _EMBEDDING_COLLECTION_ERROR_REASONS[state]
        ):
            return _invalid_embedding_collection_view()
        return {"state": state, "reason": reason}

    return _invalid_embedding_collection_view()


def _watermark_view(gm_config: dict) -> dict:
    """Read-only view of the P4-5 derived watermark recorded in the local
    ``graph_memory`` block. Coords are ``null`` when not yet recorded / "not
    available" — never fabricated."""
    return {
        "bank_version": gm_config.get("bank_version"),
        "commit_id": gm_config.get("commit_id"),
        "term": gm_config.get("term"),
        "provenance": gm_config.get("provenance"),
        "recorded_at": gm_config.get("recorded_at"),
        "flagged": bool(gm_config.get("flagged", False)),
    }


def _binding_view(gm_config: dict) -> str:
    """Return the effective persisted binding classification for read views.

    P8-3/G4 exposes this already-authoritative classification without deriving
    it from the URL.  Pre-P7-3 embedded bindings did not persist ``binding``;
    their token sentinel remains the only supported legacy fallback, matching
    ``_resolve_or_embedded`` exactly.  Every other bound record is explicit.
    """
    binding = gm_config.get("binding")
    if binding == _BINDING_EMBEDDED or (
        binding is None and gm_config.get("token") == EMBEDDED_TOKEN_SENTINEL
    ):
        return _BINDING_EMBEDDED
    return _BINDING_EXPLICIT


def _graph_view_text(value: object, limit: int = 280) -> str:
    """Normalize one display-only graph value without exposing raw objects."""
    if value is None:
        return ""
    if not isinstance(value, (str, int, float, bool)):
        return ""
    return str(value).replace("\x00", "")[:limit]


def _graph_view_mentions(value: object) -> int:
    try:
        return max(0, min(int(value or 0), 1_000_000_000))
    except (TypeError, ValueError):
        return 0


def _graph_view_payload(raw: dict) -> dict:
    """Build the bounded, browser-safe subset of ``memory_graph``.

    Graph Memory's full response intentionally contains document URIs, hashes,
    repository paths, source document lists, and backend identifiers. The admin
    console needs none of them. This boundary uses synthetic node IDs and an
    explicit display-field allowlist so those values cannot reach the browser.
    The one deliberate exception is the bare ``document_id`` of document nodes.
    """
    if not isinstance(raw, dict) or raw.get("status") != "ok" or raw.get("format") != "preview":
        return {"status": "unavailable", "message": "Bounded graph data is unavailable; update Graph Memory."}

    raw_nodes = raw.get("nodes") if isinstance(raw.get("nodes"), list) else []
    raw_edges = raw.get("edges") if isinstance(raw.get("edges"), list) else []
    entities = [
        node
        for node in raw_nodes
        if isinstance(node, dict) and node.get("node_type") != "document"
    ]
    documents = [
        node
        for node in raw_nodes
        if isinstance(node, dict) and node.get("node_type") == "document"
    ]
    entities.sort(key=lambda node: _graph_view_mentions(node.get("mentions")), reverse=True)

    document_budget = min(24, _GRAPH_VIEW_MAX_NODES // 4)
    selected = entities[: _GRAPH_VIEW_MAX_NODES - document_budget]
    selected.extend(documents[:document_budget])
    if len(selected) < _GRAPH_VIEW_MAX_NODES:
        entity_ids = {id(node) for node in selected}
        remainder = [node for node in entities if id(node) not in entity_ids]
        remainder.extend(documents[document_budget:])
        selected.extend(remainder[: _GRAPH_VIEW_MAX_NODES - len(selected)])

    public_nodes: list[dict] = []
    public_id_by_raw: dict[str, str] = {}
    for index, node in enumerate(selected):
        raw_id = str(node.get("id") or "")
        if not raw_id or raw_id in public_id_by_raw:
            continue
        public_id = f"n{len(public_nodes) + 1}"
        public_id_by_raw[raw_id] = public_id
        node_type = "document" if node.get("node_type") == "document" else "entity"
        display_node = {
            "id": public_id,
            "label": _graph_view_text(node.get("label") or node.get("name") or "Untitled", 120),
            "type": _graph_view_text(node.get("type") or ("Document" if node_type == "document" else "Unknown"), 80),
            "description": "" if node_type == "document" else _graph_view_text(node.get("description"), 500),
            "mentions": _graph_view_mentions(node.get("mentions")),
            "node_type": node_type,
        }
        if node_type == "document":
            display_node["filename"] = _graph_view_text(node.get("filename") or node.get("label"), 160)
            # Graph Memory names document nodes ``doc:<document_id>``. The bare
            # document identifier is the one backend id this view exposes: the
            # Portal matches it with the document catalogue, because filenames
            # repeat across archive captures (#2693). Derived view only.
            if raw_id.startswith("doc:") and len(raw_id) > 4:
                display_node["document_id"] = raw_id[4:]
        public_nodes.append(display_node)

    public_edges: list[dict] = []
    for edge in raw_edges:
        if not isinstance(edge, dict):
            continue
        source = public_id_by_raw.get(str(edge.get("from") or ""))
        target = public_id_by_raw.get(str(edge.get("to") or ""))
        if not source or not target:
            continue
        try:
            weight = float(edge.get("weight") or 1)
        except (TypeError, ValueError):
            weight = 1.0
        if not math.isfinite(weight):
            weight = 1.0
        public_edges.append(
            {
                "id": f"e{len(public_edges) + 1}",
                "from": source,
                "to": target,
                "type": _graph_view_text(
                    edge.get("type") or edge.get("label") or "RELATED_TO", 80
                ),
                "weight": max(0.1, min(weight, 1000.0)),
            }
        )
        if len(public_edges) >= _GRAPH_VIEW_MAX_EDGES:
            break

    total_nodes = raw.get("total_node_count", len(raw_nodes))
    total_edges = raw.get("total_edge_count", len(raw_edges))
    total_nodes = max(len(raw_nodes), total_nodes) if type(total_nodes) is int else len(raw_nodes)
    total_edges = max(len(raw_edges), total_edges) if type(total_edges) is int else len(raw_edges)
    return {
        "status": "ok",
        "nodes": public_nodes,
        "edges": public_edges,
        "node_count": len(public_nodes),
        "edge_count": len(public_edges),
        "total_node_count": total_nodes,
        "total_edge_count": total_edges,
        "truncated": len(public_nodes) < total_nodes or len(public_edges) < total_edges,
    }


# ─────────────────────────────────────────────────────────────
# Client MCP léger pour communiquer avec Graph Memory
# ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class _TimedGraphRead:
    name: str
    arguments: dict
    timeout: float


class GraphMemoryClient:
    """
    Client MCP Streamable HTTP pour appeler les outils de Graph Memory.

    Chaque appel garde son propre transport MCP et sa session complète
    (initialize + appels + fermeture), sur le pool HTTPX détenu par le Core.

    C'est volontaire : le SDK MCP utilise des anyio TaskGroups qui ne
    supportent pas d'être ouvertes dans une task et fermées dans une
    autre (erreur "cancel scope in different task"). Le pool partage les
    connexions TCP, pas les sessions MCP ni leurs scopes d'annulation.

    Pour les opérations multi-appels (push), on utilise call_tools_batch()
    qui exécute tout dans un seul scope asyncio.

    Usage :
        gm = GraphMemoryClient("http://localhost:8080", "token")
        result = await gm.call_tool("memory_list", {})
    """

    def __init__(self, base_url: str, token: str, timeout: float = 120.0, *,
                 http_client_provider=None, observer_proof: str | None = None):
        """
        Args:
            base_url: URL de base de graph-memory (ex: "http://localhost:8080")
            token: Bearer token pour l'authentification
            timeout: Timeout par appel d'outil en secondes
        """
        # NOTE: ce pont Hivemind→graph-memory est du trafic INTERNE (réseau
        # Compose) et reste TOUJOURS direct, même si PROXY_URL est défini —
        # c'est la classification P12-3 (#268). Le pool HTTPX2 Core utilise
        # trust_env=False; les credentials restent attachés à chaque appel.
        # L'egress Internet du service graph-memory lui-même (LLM, S3) honore
        # PROXY_URL depuis P12-3 côté service embarqué.

        # Normaliser l'URL : retirer /sse ou /mcp si présent en fin
        self._base_url = base_url.rstrip("/")
        for suffix in ("/sse", "/mcp"):
            if self._base_url.endswith(suffix):
                self._base_url = self._base_url[: -len(suffix)]
        self._token = token
        self._timeout = timeout
        self._http_client_provider = http_client_provider
        self._observer_proof = observer_proof

    @asynccontextmanager
    async def _http_client(self):
        if self._http_client_provider is not None:
            client = await self._http_client_provider(self._base_url)
            token = _GRAPH_REQUEST_HEADERS.set(self._headers)
            timeout_token = _GRAPH_REQUEST_TIMEOUT.set(self._timeout)
            try:
                yield client
            finally:
                _GRAPH_REQUEST_TIMEOUT.reset(timeout_token)
                _GRAPH_REQUEST_HEADERS.reset(token)
            return
        verify = httpx2.create_ssl_context(trust_env=True) if self._base_url.startswith("https://") else True
        async with httpx2.AsyncClient(headers=self._headers, timeout=self._timeout, trust_env=False,
                follow_redirects=False, verify=verify, limits=_graph_http_limits()) as client:
            yield client

    async def call_library_tool(self, name: str, arguments: dict) -> dict:
        """Native embedded models have no memory namespace or end-user bearer.

        External bindings and legacy runtimes keep their existing MCP contract.
        The private route only receives the installed transport, never a caller
        header, and cannot read a memory's applied ontology.
        """
        from .auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        settings = get_settings()
        embedded = GraphMemoryClient(settings.long_embedded_url, '')._base_url
        if (runtime is None or not runtime.native_route_ready or self._base_url != embedded
                or self._token != resolve_embedded_token(settings, generate=False)):
            return await self.call_tool(name, arguments)
        async with asyncio.timeout(self._timeout):
            async with self._http_client() as client:
                async with client.stream('POST', self._base_url + '/internal/ontology-library',
                        json={'tool': name, 'arguments': arguments}) as response:
                    if response.status_code == 400:
                        return {'status': 'error', 'code': 'ontology_library_refused',
                                'message': 'The shared ontology request was refused.'}
                    if response.status_code != 200:
                        raise ConnectionError('Ontology library is unavailable.')
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        body.extend(chunk)
                        if len(body) > settings.response_max_bytes:
                            raise ConnectionError('Ontology library response is too large.')
        result = json.loads(body)
        if type(result) is not dict:
            raise ConnectionError('Ontology library response is invalid.')
        return result

    @property
    def _headers(self) -> dict:
        """Headers HTTP avec authentification Bearer."""
        h = {}
        if self._token:
            h["Authorization"] = f"Bearer {self._token}"
        from hivemind_inference.selective_maintenance import CURRENT, PARENT_HEADER
        parent = CURRENT.get()
        if parent is not None and not parent.closed:
            settings = get_settings()
            embedded = settings.long_embedded_url.rstrip('/')
            for suffix in ('/sse', '/mcp'):
                if embedded.endswith(suffix):
                    embedded = embedded[:-len(suffix)]
            # Never forward this local capability to an explicit external LONG.
            if self._base_url == embedded and self._token == resolve_embedded_token(settings, generate=False):
                h[PARENT_HEADER] = parent.identifier
        if self._observer_proof is not None:
            settings = get_settings()
            embedded = GraphMemoryClient(settings.long_embedded_url, '')._base_url
            if self._base_url != embedded or self._token != resolve_embedded_token(settings, generate=False):
                raise ConnectionError('The LONG observer proof requires the embedded Core transport.')
            h["X-Hivemind-Auth17-Caller"] = json.dumps(
                {'kind': 'long_observer', 'proof': self._observer_proof}, separators=(',', ':'))
            return h
        from ..auth.context import graph_caller, graph_session_caller
        caller = graph_caller()
        if caller is not None:
            settings = get_settings()
            embedded = settings.long_embedded_url.rstrip('/')
            for suffix in ('/sse', '/mcp'):
                if embedded.endswith(suffix):
                    embedded = embedded[:-len(suffix)]
            if (self._base_url != embedded
                    or self._token != resolve_embedded_token(settings, generate=False)):
                raise ConnectionError('A managed Graph caller requires the embedded Core transport.')
            # The bound managed caller of an admitted Graph read or mutation; only
            # set once the embedded binding resolved its memory.
            if "memory_id" not in caller:
                raise ConnectionError("Graph caller binding has no resolved memory.")
            h["X-Hivemind-Auth17-Caller"] = json.dumps(caller, sort_keys=True, separators=(",", ":"))
        session = graph_session_caller()
        bound = [(name, value) for name, value in (("X-Hivemind-Auth17-Session-Caller", session),)
                 if value is not None and "memory_id" in value]
        if bound and caller is None:
            # #1592: only to the embedded Graph with Core's own transport; an
            # explicit external LONG binding keeps its own credential and no header.
            settings = get_settings()
            embedded = settings.long_embedded_url.rstrip('/')
            for suffix in ('/sse', '/mcp'):
                if embedded.endswith(suffix):
                    embedded = embedded[:-len(suffix)]
            if self._base_url == embedded and self._token == resolve_embedded_token(settings, generate=False):
                name, value = bound[0]
                h[name] = json.dumps(value, sort_keys=True, separators=(",", ":"))
        return h

    @property
    def _mcp_url(self) -> str:
        return f"{self._base_url}/mcp"

    async def call_tool(self, tool_name: str, arguments: dict) -> dict:
        """
        Appelle un outil MCP sur Graph Memory (session auto-contenue).

        Ouvre une session MCP sur le pool HTTP partagé :
        transport → session → initialize → call_tool → fermeture.

        Args:
            tool_name: Nom de l'outil (ex: "memory_create")
            arguments: Paramètres de l'outil

        Returns:
            Résultat de l'outil (dict)
        """
        try:
            async with self._http_client() as http_client, streamable_http_client(
                self._mcp_url, http_client=http_client,
                # SDK 1 allowed large backup/export responses; only requests are size-bounded.
                max_sse_event_size=None,
            ) as (read, write):
                async with ClientSession(
                    read, write, read_timeout_seconds=self._timeout,
                ) as session:
                    await session.initialize()

                    result = await asyncio.wait_for(
                        session.call_tool(tool_name, arguments),
                        timeout=self._timeout,
                    )

                    # Extraire le résultat (SDK MCP encapsule dans content[0].text)
                    if result.content and len(result.content) > 0:
                        text = result.content[0].text
                        try:
                            return json.loads(text)
                        except (json.JSONDecodeError, TypeError):
                            return {"status": "ok", "raw": text}

                    return {"status": "ok", "raw": ""}

        except asyncio.TimeoutError:
            raise TimeoutError(
                f"Timed out after {self._timeout}s calling '{tool_name}' on Graph Memory"
            )
        except Exception as e:
            raise ConnectionError(f"Graph Memory MCP error for '{tool_name}': {e}")

    async def call_tools_batch(self, calls: list[tuple[str, dict] | _TimedGraphRead], on_result=None) -> list[dict]:
        """
        Exécute plusieurs appels d'outils dans une seule session MCP.

        Utile pour les opérations multi-appels (push) : une seule
        connexion pour N appels, tout dans le même scope asyncio.

        Args:
            calls: Liste de (tool_name, arguments) tuples
            on_result: optional ``(index, reply)`` callback, awaited if async,
                before advancing to the next call. It may append dependent reads
                to ``calls``. A caller whose own deadline
                cancels the batch keeps what already completed. A callback
                fault never alters a reply.

        Returns:
            Liste de résultats (même ordre que les appels)
        """
        results = []

        async def keep(reply):
            results.append(reply)
            if on_result is not None:
                try:
                    delivered = on_result(len(results) - 1, reply)
                    if inspect.isawaitable(delivered):
                        await delivered
                except Exception:
                    logger.warning("call_tools_batch: result callback failed; the reply is unaffected")
        try:
            async with self._http_client() as http_client, streamable_http_client(
                self._mcp_url, http_client=http_client,
                # SDK 1 allowed large backup/export responses; only requests are size-bounded.
                max_sse_event_size=None,
            ) as (read, write):
                async with ClientSession(
                    read, write, read_timeout_seconds=self._timeout,
                ) as session:
                    await session.initialize()

                    for call in calls:
                        if isinstance(call, _TimedGraphRead):
                            tool_name, arguments, timeout = call.name, call.arguments, min(call.timeout, self._timeout)
                        else:
                            tool_name, arguments = call
                            timeout = self._timeout
                        timeout_token = _GRAPH_REQUEST_TIMEOUT.set(timeout)
                        try:
                            result = await asyncio.wait_for(
                                session.call_tool(tool_name, arguments),
                                timeout=timeout,
                            )
                            if result.content and len(result.content) > 0:
                                text = result.content[0].text
                                try:
                                    await keep(json.loads(text))
                                except (json.JSONDecodeError, TypeError):
                                    await keep({"status": "ok", "raw": text})
                            else:
                                await keep({"status": "ok", "raw": ""})
                        except asyncio.TimeoutError:
                            await keep(
                                {
                                    "status": "error",
                                    "message": f"Timed out after {timeout}s running '{tool_name}'",
                                }
                            )
                        except Exception as e:
                            await keep(
                                {
                                    "status": "error",
                                    "message": f"'{tool_name}' error: {e}",
                                }
                            )
                        finally:
                            _GRAPH_REQUEST_TIMEOUT.reset(timeout_token)

        except Exception as e:
            # Si la connexion elle-même échoue, remplir tous les résultats manquants
            while len(results) < len(calls):
                await keep(
                    {
                        "status": "error",
                        "message": f"Graph Memory connection failed: {e}",
                    }
                )

        return results

    # Context manager pour compatibilité (délègue à call_tool par appel)
    async def __aenter__(self):
        logger.info(
            "GraphMemoryClient connected (self-contained call mode): %s",
            self._base_url,
        )
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        pass  # Rien à fermer — chaque call_tool gère sa propre session


# ─────────────────────────────────────────────────────────────
# Service Graph Bridge
# ─────────────────────────────────────────────────────────────


_SPACE_LONG_TIMEOUT = 3.0
_SPACE_LONG_CONCURRENCY = 4
_OBSERVE_RESOLVE_TIMEOUT = 10.0  # one space's metadata resolution; frees its permit if it stalls
_OBSERVE_CALL_TIMEOUT = 10.0  # one Graph call; GraphMemoryClient turns an expired call into an error entry
_OBSERVE_SESSION_SLACK = 15.0  # session backstop = (calls + 1) * call timeout + this: the connection and the
                               # MCP initialize each take up to the client's own 10 s before the first call
_OBSERVE_SESSION_SPACES = 25  # spaces per Graph session: bounds what one stall can cost
_INGEST_NUDGE_SECONDS = 30.0
_MAX_DOCUMENT_COUNT = 2**53 - 1


@dataclass(frozen=True)
class LongReading:
    """One background LONG observation: never a URL, token or memory id.

    ``binding`` is the non-secret identity of the Graph binding that was read
    (None when it could not be resolved, so a transient fault keeps the current
    source epoch instead of retiring a good value).
    """
    state: str  # known | not_connected | unknown | unavailable
    reason: Optional[str] = None
    documents: Optional[int] = None
    binding: Optional[str] = None


def _constant_binding(name: str) -> str:
    return hashlib.sha256(f"graph.long.v1|{name}".encode()).hexdigest()


def _session_backstop(spaces: int) -> float:
    """Longest a healthy-or-stalled session of `spaces` memories may take: every call
    bounded on its own, the listing included, plus slack for the connection."""
    return (spaces + 1) * _OBSERVE_CALL_TIMEOUT + _OBSERVE_SESSION_SLACK


def _fetch_budget(group_sizes: list[int]) -> float:
    """Default fetch-phase budget: the sequential worst case of every session.

    Groups share a few permits and a group holds one for all its sessions, so the real
    schedule can need several waves; an average or a longest-group bound can fall below
    it. The sum is an upper bound whatever the scheduling, and it is only a safety net:
    each session already carries its own backstop."""
    return sum(_session_backstop(min(_OBSERVE_SESSION_SPACES, size - start))
               for size in group_sizes for start in range(0, size, _OBSERVE_SESSION_SPACES))


def _resolve_budget(spaces: int) -> float:
    """Default resolution-phase budget: every concurrency wave of per-space bounds."""
    return -(-spaces // _SPACE_LONG_CONCURRENCY) * _OBSERVE_RESOLVE_TIMEOUT + _OBSERVE_SESSION_SLACK


class GraphBridgeService:
    """
    Service orchestrateur pour le pont live-memory → graph-memory.

    Gère la configuration de connexion, la synchronisation des fichiers
    bank, et les métriques de push.
    """

    def __init__(
        self,
        *,
        client_factory: Optional[Callable[..., "GraphMemoryClient"]] = None,
        url_validator: Optional[Callable[[str], Optional[str]]] = None,
    ) -> None:
        # Seam d'injection (P4-4). Les défauts reproduisent EXACTEMENT la
        # production : la vraie classe GraphMemoryClient et le vrai validateur
        # SSRF. AUCUN client n'est construit ici (lazy) — la factory n'est
        # invoquée qu'aux sites d'usage, donc `GraphBridgeService()` (singleton
        # + EngineRegistry) ne crée aucun client MCP/réseau à la construction.
        #
        # `client_factory` par défaut est l'OBJET classe GraphMemoryClient (pas
        # un lambda) : zéro frame intermédiaire, la preuve byte-for-byte tient.
        self._client_factory = client_factory or GraphMemoryClient
        self._url_validator = url_validator or validate_gm_url
        self._http_client = None
        self._http_client_loop = None
        self._http_client_creations = 0
        self._http_ssl_context = None
        self._archive_pin_cache: dict[tuple[str, str], tuple[str, ...] | None] = {}
        self._archive_meta_generation: dict[str, int] = {}

    def _make_client(self, url: str, token: str, **kwargs) -> "GraphMemoryClient":
        # Site unique de construction. La factory par défaut EST la classe
        # GraphMemoryClient, donc cet appel est byte-for-byte identique à la
        # construction inline historique, y compris le kwarg timeout=180.0 du
        # chemin push/ingest (forwardé via **kwargs).
        if self._client_factory is GraphMemoryClient:
            kwargs.setdefault('http_client_provider', self._pooled_http_client)
        return self._client_factory(url, token, **kwargs)

    async def _pooled_http_client(self, url: str):
        """Lazily share one connection pool while keeping credentials call-scoped."""
        loop = asyncio.get_running_loop()
        if self._http_client is not None:
            if self._http_client_loop is not loop:
                raise RuntimeError("Graph HTTP client belongs to another event loop")
            return self._http_client
        # The pooled client can serve both schemes; derive TLS trust once from
        # the process environment even when its first request is plain HTTP.
        if self._http_ssl_context is None:
            self._http_ssl_context = httpx2.create_ssl_context(trust_env=True)
        self._http_client = httpx2.AsyncClient(
            timeout=180.0, trust_env=False, follow_redirects=False, verify=self._http_ssl_context,
            limits=_graph_http_limits(),
            event_hooks={"request": [_apply_graph_request_headers]},
        )
        self._http_client_loop = loop
        self._http_client_creations += 1
        return self._http_client

    async def close_http_client(self) -> None:
        """Close the process pool after Core has drained its Graph callers."""
        client, self._http_client = self._http_client, None
        self._http_client_loop = None
        if client is not None:
            await client.aclose()

    def invalidate_pinned_archive(self, space_id: str) -> None:
        self._archive_meta_generation[space_id] = self._archive_meta_generation.get(space_id, 0) + 1
        for key in tuple(self._archive_pin_cache):
            if key[0] == space_id:
                del self._archive_pin_cache[key]

    async def pinned_archive(self, space_id: str, incarnation: str | None = None) -> list[str]:
        """Return a previously verified archive pin for this space incarnation."""
        def normalized(value):
            if type(value) is not str:
                return None
            try:
                stamp = datetime.fromisoformat(value.replace('Z', '+00:00'))
                if stamp.tzinfo is None:
                    return None
                return stamp.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
            except ValueError:
                return None

        expected_incarnation = normalized(incarnation) if incarnation is not None else None
        if incarnation is not None:
            if expected_incarnation is None:
                return []
            key = (space_id, expected_incarnation)
            if key in self._archive_pin_cache:
                cached = self._archive_pin_cache[key]
                return [] if cached is None else list(cached)
        else:
            cached = next((value for (sid, _), value in self._archive_pin_cache.items() if sid == space_id), ...)
            if cached is not ...:
                return [] if cached is None else list(cached)
        generation = self._archive_meta_generation.get(space_id, 0)
        try:
            raw_meta = await get_storage().get(f"{space_id}/_meta.json")
            if generation != self._archive_meta_generation.get(space_id, 0):
                return []
            if raw_meta is None:
                if expected_incarnation is not None:
                    self._archive_pin_cache[(space_id, expected_incarnation)] = None
                return []
            _, meta, marker, error = await self._archive_context(space_id, raw_meta=raw_meta)
            if generation != self._archive_meta_generation.get(space_id, 0):
                return []
            actual_incarnation = meta.get('created_at') if isinstance(meta, dict) else None
            cache_incarnation = normalized(actual_incarnation)
            if (error is not None or marker is None or type(actual_incarnation) is not str
                    or cache_incarnation is None
                    or (expected_incarnation is not None and cache_incarnation != expected_incarnation)):
                if (error is None and type(actual_incarnation) is str and cache_incarnation is not None
                        and expected_incarnation is not None):
                    self._archive_pin_cache[(space_id, expected_incarnation)] = None
                elif (error is None and marker is None and cache_incarnation is not None):
                    self._archive_pin_cache[(space_id, cache_incarnation)] = None
                return []
            value = (marker['memory_id'],)
            if generation != self._archive_meta_generation.get(space_id, 0):
                return []
            self._archive_pin_cache[(space_id, cache_incarnation)] = value
            return list(value)
        except Exception:
            return []

    def _make_bound_client(self, config: GraphMemoryConfig, **kwargs):
        if config.secret_ref is None:
            return self._make_client(config.url, config.token, **kwargs)
        secret = config._reference_token
        if not secret:
            raise GraphSecretRefError()
        with reference_context(secret):
            try:
                return ReferenceClient(self._make_client(config.url, secret, **kwargs), secret)
            except Exception:
                raise ConnectionError("Graph reference client is unavailable.") from None

    async def _reference_metadata_error(self, space_id, metadata, *, raw_metadata=None):
        try:
            # Inspect raw keys too: duplicate graph_memory can hide a reference
            # behind null OR a truthy legacy block. Never select that fallback.
            if raw_metadata is None:
                raw_metadata = await get_storage().get(f"{space_id}/_meta.json")
            exact = parse_reference_metadata(raw_metadata)
            if exact is None:
                return None
            block = metadata.get("graph_memory")
            if exact == metadata and isinstance(block, dict) and "secret_ref" in block:
                return None
        except GraphSecretRefError:
            pass
        return {"status": "error", "connected": False, "message": REF_ERROR}

    async def _load_gm_config(
        self, space_id: str, *, provision: bool = False
    ) -> tuple[Optional[GraphMemoryConfig], Optional[dict]]:
        """Charge la config Graph Memory locale d'un space (READ par défaut, write si provision=True).

        Thin wrapper sur le seam unique ``_resolve_or_embedded`` (P7-3) :
        conserve la signature ``(config, err)`` pour les méthodes typées de
        projection. ``provision=False`` → aucune écriture ; un space non lié
        renvoie le refus historique not_found / non-connecté, avec un code
        explicite lorsque le catalogue attend sa première liaison embarquée.
        """
        # Only the first asynchronous ingest needs to publish its newly
        # provisioned binding. Reads and already-bound calls stay unchanged.
        original_meta = None
        if provision:
            original_meta = await get_storage().get_json(f"{space_id}/_meta.json")
        config, block, err = await self._resolve_or_embedded(
            space_id, provision=provision
        )
        if err is not None or not provision or (
            original_meta is not None and original_meta.get("graph_memory")
        ):
            return config, err
        if original_meta is None or config is None or block is None:
            return None, {"status": "error", "message": "Long binding was not established."}

        # The caller's lifecycle lock protects automatic projection. Keep a
        # drift check for direct callers too; never recreate a removed space
        # or overwrite an operator's binding after remote provisioning.
        storage = get_storage()
        key = f"{space_id}/_meta.json"
        try:
            latest = await storage.get_json(key)
            if latest is None:
                return None, {"status": "not_found", "message": "Space removed during provisioning."}
            if latest.get("created_at") != original_meta.get("created_at") or (
                latest.get("graph_memory") != original_meta.get("graph_memory")
            ):
                return None, {"status": "error", "message": "Space or long binding changed during provisioning."}
            persisted = self._sentinelize_for_persist(block)
            from ..auth.context import graph_caller, graph_session_caller
            if graph_session_caller() is not None and 'operation' in graph_session_caller():
                from ..auth.long_session import put_metadata
                await put_metadata(space_id, latest, {**latest, 'graph_memory': persisted})
            elif graph_caller() is not None and graph_caller().get('kind') == 'mid_capture':
                from .auth_capture import put_metadata
                await put_metadata(key, latest, {**latest, 'graph_memory': persisted})
            elif graph_caller() is not None and original_meta.get('owner_user_id'):
                from .auth_personal_graph import put_metadata
                await put_metadata(space_id, latest, {**latest, 'graph_memory': persisted})
            elif managed_ingest_caller(space_id) is not None:
                await put_managed_ingest_binding(space_id, latest, {**latest, 'graph_memory': persisted})
            else:
                await _finish_local_mutation(_local_job_storage(space_id, storage).put_json(
                    key, {**latest, "graph_memory": persisted}))
            observed = await storage.get_json(key)
            if observed is None or observed.get("created_at") != original_meta.get("created_at") or (
                observed.get("graph_memory") != persisted
            ):
                return None, {"status": "error", "message": "Long binding persistence could not be verified."}
        except Exception as error:
            from .control_errors import ControlError
            result = {"status": "error", "message": "Long binding persistence failed."}
            if isinstance(error, ControlError):
                result['code'] = str(error)
            return None, result
        _long_changed(space_id)
        return config, err

    def _guard_url(self, url: str) -> Optional[dict]:
        """Applique la garde SSRF AVANT toute connexion (chemin adaptateur).

        Retourne ``None`` si l'URL est sûre, sinon un dict d'erreur prêt à
        renvoyer. Doit être appelé AVANT ``_make_client`` dans toute nouvelle
        méthode, en miroir de la validation que fait le tool layer pour connect.

        L'URL du runtime « long » embarqué
        (config OPÉRATEUR, défaut ``http://graph-memory:8002``) pointe
        LÉGITIMEMENT vers une IP privée du réseau Docker. Le garde SSRF renforcé
        (HM-11, qui résout le DNS et bloque les IP privées) la rejetait, cassant
        l'auto-bind embedded P7 (ADR-0019). On reconnaît cette URL de CONFIANCE
        par forme canonique et on la valide en mode ``allow_private_hosts``.
        Toute AUTRE url (``graph_connect`` explicite, non fiable) reste pleinement
        gardée — même niveau de confiance que S3 / LLMaaS (config opérateur).
        """
        from ..config import get_settings

        embedded = get_settings().long_embedded_url
        trusted = bool(embedded) and self._canonical_url(url) == self._canonical_url(
            embedded
        )
        err = self._url_validator(url, allow_private_hosts=trusted)
        if err:
            return {"status": "error", "message": err}
        return None

    # ─────────────────────────────────────────────────────────
    # P7-3 — Seam de résolution embedded/explicit (source UNIQUE)
    # ─────────────────────────────────────────────────────────

    @staticmethod
    def _canonical_url(url: str) -> str:
        """Forme canonique pour comparer embedded vs explicit.

        Strip trailing ``/`` et un suffixe ``/mcp`` ou ``/sse`` (le client les
        retire aussi), casse-insensible. Évite qu'un override explicite sur la
        MÊME URL (à un slash/suffixe près) soit mésclassifié comme embedded.
        """
        u = (url or "").strip().rstrip("/")
        for suffix in ("/mcp", "/sse"):
            if u.endswith(suffix):
                u = u[: -len(suffix)]
        return u.rstrip("/").lower()

    @staticmethod
    def _health_ok(health: object) -> bool:
        """Fail-closed : santé GM valide UNIQUEMENT si ``status ∈ {ok, healthy}``.

        Une réponse malformée (non-dict, ou sans ``status``) → ``False`` : jamais
        de fail-open sur « pas explicitement error »."""
        return isinstance(health, dict) and health.get("status") in ("ok", "healthy")

    def _sentinelize_for_persist(self, block: dict) -> dict:
        """Retourne une COPIE du bloc ``graph_memory`` SÛRE à persister.

        Pour un binding embedded (``binding == _BINDING_EMBEDDED``), remplace le
        token par le sentinel : le token embarqué VIVANT n'est JAMAIS écrit dans
        ``_meta.json`` (ni donc dans les backups qui copient ``_meta.json`` brut,
        backup.py). No-op pour un binding explicite (token opérateur conservé,
        masqué seulement à l'egress)."""
        if not isinstance(block, dict):
            return block
        if block.get("binding") == _BINDING_EMBEDDED:
            return {**block, "token": EMBEDDED_TOKEN_SENTINEL}
        return dict(block)

    async def _local_memory_namespace_error(self, memory_id: str) -> Optional[dict]:
        """Refuse Hivemind-owned prefixes before contacting embedded Graph.

        Probe both the commit marker and creation/protocol sentinels: an
        interrupted or corrupt Hivemind prefix is not free Graph storage.
        Reads are bounded to fixed keys and never consume document payloads.
        """
        storage = get_storage()
        try:
            for suffix in (
                "_meta.json", "_rules.md", "live/.keep", "bank/.keep",
                "_hivemind/node.json", "_hivemind/members.json",
                "_hivemind/node_status.json", "_hivemind/bank_version.json",
            ):
                if await storage.get(f"{memory_id}/{suffix}") is not None:
                    break
            else:
                return None
        except Exception:
            pass
        return {
            "status": "error", "connected": False, "recovery_required": True,
            "message": (
                "Embedded Graph storage ownership is conflicting or unverifiable. "
                "Preserve the prefix and request separately authorized operator recovery."
            ),
            "long_authority": _LONG_AUTHORITY_MARKER,
        }

    async def _resolve_or_embedded(
        self, space_id: str, *, provision: bool = False, guard_in_thread: bool = False,
        raw_meta=None, vault_status: bool = False,
    ) -> tuple[Optional[GraphMemoryConfig], Optional[dict], Optional[dict]]:
        """SOURCE UNIQUE de résolution de la config ``graph_memory`` d'un space.

        Retourne ``(config, block, None)`` — ``config`` porte le token VIVANT
        (dé-sentinelisé, pour construire le client) ; ``block`` est le dict brut
        (token = sentinel pour un embedded) que l'appelant ré-persiste — ou
        ``(None, None, error_dict)``.

        Précédence : (1) override explicite persisté → tel quel ; (2) binding
        embedded persisté → injecte le token vivant (URL doit matcher l'URL
        embarquée, sinon fail-closed) ; (3) absent → ``provision=False`` : erreur
        historique ; ``provision=True`` (chemin d'écriture ``push`` UNIQUEMENT) :
        auto-bind embedded.

        Toute URL résolue passe la garde SSRF AVANT construction du client —
        embedded ET explicite (corrige le trou pré-P7-3 où push/status
        construisaient un client sans ``_guard_url``, graph_bridge.py:638/:907).
        """
        async def guard_url(url):
            # Page reads must not block the event loop on synchronous DNS.
            if guard_in_thread:
                return await asyncio.to_thread(self._guard_url, url)
            return self._guard_url(url)

        namespace_error = reserved_space_error(space_id)
        if namespace_error is not None:
            return None, None, namespace_error
        storage = get_storage()
        if raw_meta is None:
            # Preserve the archive mutation path's independently observable
            # metadata read; the raw duplicate-key check follows below.
            meta_data = await storage.get_json(f"{space_id}/_meta.json")
        else:
            try:
                meta_data = json.loads(raw_meta)
            except (TypeError, ValueError):
                return None, None, self._archive_error()
        if meta_data is None:
            return None, None, {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        if meta_data.get("ontology_setup") is not None:
            from .ontology_setup import OntologySetup
            try:
                OntologySetup.model_validate(meta_data["ontology_setup"])
            except ValueError:
                return None, None, {"status": "error", "message": "Ontology setup is invalid"}

        reference_error = await self._reference_metadata_error(space_id, meta_data, raw_metadata=raw_meta)
        if reference_error is not None:
            return None, None, reference_error

        block = meta_data.get("graph_memory")
        settings = get_settings()
        embedded_url = settings.long_embedded_url

        from ..auth.context import graph_session_caller
        session = graph_session_caller()
        if session is not None and 'operation' in session and block:
            # Inspect the binding before resolving any explicit credential or
            # constructing an external client. Browser authority stays in Core.
            from .memory_id import derive_memory_id
            if (not isinstance(block, dict) or block.get('binding') != _BINDING_EMBEDDED
                    or block.get('memory_id') != derive_memory_id(space_id)
                    or 'secret_ref' in block or block.get('token') != EMBEDDED_TOKEN_SENTINEL):
                return None, None, {'status': 'error', 'code': 'auth17_remote_unqualified',
                    'message': 'Session LONG operations require the embedded primary memory.'}

        from ..auth.context import graph_caller
        capture_write = graph_caller() is not None and graph_caller().get('kind') == 'mid_capture'
        if block and meta_data.get('owner_user_id') and graph_caller() is not None and not capture_write:
            from .auth_personal_graph import authority
            try:
                _, _, _, expected_memory = authority(space_id)
                if (not isinstance(block, dict) or block.get('memory_id') != expected_memory
                        or block.get('binding') != 'embedded' or block.get('token') != EMBEDDED_TOKEN_SENTINEL
                        or 'secret_ref' in block):
                    raise ValueError
            except Exception:
                return None, None, {'status': 'error', 'code': 'auth17_personal_long_binding',
                    'message': 'Personal LONG binding requires separately authorized operator recovery.'}

        if block:
            if isinstance(block, dict) and "secret_ref" in block:
                try:
                    secret = resolve_graph_secret(space_id, block)
                    cfg = GraphMemoryConfig(**block)
                    cfg._reference_token = secret
                except (GraphSecretRefError, ValueError):
                    return None, None, {"status": "error", "connected": False, "message": REF_ERROR}
                guard = await guard_url(cfg.url)
                if guard is not None:
                    return None, None, guard
                if self._canonical_url(cfg.url) == self._canonical_url(embedded_url):
                    namespace_error = await self._local_memory_namespace_error(cfg.memory_id)
                    if namespace_error is not None:
                        return None, None, namespace_error
                return cfg, block, None
            if self._canonical_url(block.get("url", "")) == self._canonical_url(embedded_url):
                namespace_error = await self._local_memory_namespace_error(block.get("memory_id", ""))
                if namespace_error is not None:
                    return None, None, namespace_error
            binding = block.get("binding")
            token = block.get("token")
            # Classification EXPLICITE : embedded ssi binding=embedded (ou legacy
            # token==sentinel). Jamais inférée depuis l'URL seule.
            is_embedded = binding == _BINDING_EMBEDDED or (
                binding is None and token == EMBEDDED_TOKEN_SENTINEL
            )

            from ..auth.context import graph_caller, _graph_caller
            caller = graph_caller()
            if not is_embedded and caller is not None:
                # #1281: only the embedded native Graph carries the ticket barrier.
                return None, None, {
                    "status": "error", "code": "auth17_remote_unqualified",
                    "message": "A managed caller can mutate only the embedded Graph binding.",
                    "long_authority": _LONG_AUTHORITY_MARKER,
                }
            if not is_embedded:
                # (1) Override explicite → tel quel, garde SSRF sur l'URL persistée.
                guard = await guard_url(block.get("url", ""))
                if guard is not None:
                    return None, None, guard
                return GraphMemoryConfig(**block), block, None

            # (2) Binding embedded : l'URL persistée DOIT correspondre à l'URL
            # embarquée courante, sinon fail-closed (ne JAMAIS envoyer le token
            # embarqué à une URL non-embarquée — anti-leak).
            if self._canonical_url(block.get("url", "")) != self._canonical_url(
                embedded_url
            ):
                return None, None, {
                    "status": "error",
                    "connected": False,
                    "message": (
                        "Inconsistent embedded binding: the persisted URL does "
                        "not match the embedded long runtime — refusing fail-closed."
                    ),
                    "long_authority": _LONG_AUTHORITY_MARKER,
                }
            # Chemin lecture (provision=False) : NE GÉNÈRE PAS de secret (status
            # reste read-only). Chemin write (provision=True) : peut générer.
            live_token = resolve_embedded_token(settings, generate=provision and session is None and not capture_write
                and managed_ingest_caller(space_id) is None and not _local_store_caller(space_id))
            if not live_token:
                return None, None, {
                    "status": "error",
                    "connected": False,
                    "reachable": False,
                "message": "Embedded long-runtime secret is unavailable.",
                    "long_authority": _LONG_AUTHORITY_MARKER,
                }
            guard = await guard_url(block.get("url", ""))
            if guard is not None:
                return None, None, guard
            cfg = GraphMemoryConfig(**{**block, "token": live_token})
            if caller is not None:
                _graph_caller.set({**caller, "memory_id": cfg.memory_id})
            from ..auth.context import _graph_session_caller
            session = _graph_session_caller.get()
            if session is not None:
                _graph_session_caller.set({**session, "memory_id": cfg.memory_id})
            return cfg, block, None

        # (3) Aucun bloc persisté.
        if not provision:
            # #3096: with the embedded runtime the first write binds LONG, so
            # the read must not send the agent to graph_connect. Keep the words
            # "is not connected to Graph Memory": _resolve_read_client matches them.
            auto_binds = block is None and bool(embedded_url)
            error = {"status": "error"}
            if auto_binds:
                error["code"] = "long_not_bound"
            elif vault_status and block is None:
                # Status alone needs to recognize absence without an embedded runtime.
                error["code"] = "long_not_configured"
            return None, None, {
                **error,
                "message": (
                    f"Space '{space_id}' is not connected to Graph Memory. "
                    + ("The embedded long runtime is configured; the first long_push "
                       "or ingestion creates the binding automatically."
                       if auto_binds else "Use graph_connect first.")
                ),
            }

        # (3b) provision=True — chemin d'écriture (graph_push) UNIQUEMENT.
        from ..auth.context import graph_caller
        if graph_caller() is not None and not capture_write:
            if meta_data.get('owner_user_id'):
                from .auth_personal_graph import provision as provision_personal
                return await provision_personal(self, space_id, meta_data, settings)
            if managed_ingest_caller(space_id) is None:
                return None, None, {
                    "status": "error",
                    "message": f"Space '{space_id}' is not connected to Graph Memory.",
                }
        return await self._provision_embedded(space_id, meta_data, settings)

    async def _provision_embedded(
        self, space_id: str, meta_data: dict, settings
    ) -> tuple[Optional[GraphMemoryConfig], Optional[dict], Optional[dict]]:
        """Auto-bind embedded (P7-3). Appelé UNIQUEMENT depuis le chemin write.

        Ordre : résoudre le token (rejet sentinel) → garde
        SSRF → ENREGISTRER le hash du token AVANT tout appel GM authentifié
        (Model B : le GM valide via le store S3) → health strict → memory_list →
        memory_create (exists=succès via re-check) → retourne le bloc sentinelisé
        que l'appelant persiste EN DERNIER. Toute erreur → aucun bloc « bound »
        persisté (l'appelant n'atteint pas la persistance) ; le token enregistré
        est un état infra idempotent bénin, réutilisé au bind suivant.
        """
        from .ontology_setup import OntologySetup
        setup_data = meta_data.get("ontology_setup")
        try:
            setup = OntologySetup.model_validate(setup_data) if setup_data is not None else None
        except ValueError:
            return None, None, {"status": "error", "message": "Ontology setup is invalid"}
        setup_id = hashlib.sha256((space_id + "\n" + str(meta_data.get("created_at", "")) + "\n" + (setup.model_dump_json() if setup else "")).encode()).hexdigest()
        selected_name = setup.name if setup and setup.mode == "named" else "general"
        setup_arguments = ({"ontology_setup_mode": setup.mode, "ontology_setup_id": setup_id,
                            "ontology_setup_yaml": setup.content if setup.mode == "named" else None}
                           if setup else {})
        memory_id = derive_memory_id(space_id)
        namespace_error = await self._local_memory_namespace_error(memory_id)
        if namespace_error is not None:
            return None, None, namespace_error
        # #2913: an ``off`` job re-proves its epoch before any remote effect.
        await _prove_local_job(space_id)
        url = settings.long_embedded_url
        from ..auth.context import graph_session_caller, _graph_session_caller
        session = graph_session_caller()
        session_write = session is not None and 'operation' in session
        from ..auth.context import graph_caller
        capture_write = graph_caller() is not None and graph_caller().get('kind') == 'mid_capture'
        ingest_caller = managed_ingest_caller(space_id)
        qualified_write = session_write or capture_write or ingest_caller is not None
        # #2223: under ``off`` the store runtime is the only identity authority;
        # its installed machine credential is proven, never registered again.
        local_store_write = not qualified_write and _local_store_caller(space_id)
        token = resolve_embedded_token(settings, generate=not (qualified_write or local_store_write))
        if not url or not token or token == EMBEDDED_TOKEN_SENTINEL:
            return None, None, {
                "status": "error",
                "connected": False,
                "message": "Embedded long runtime is not configured (URL/token).",
                "long_authority": _LONG_AUTHORITY_MARKER,
            }

        guard = self._guard_url(url)
        if guard is not None:
            return None, None, guard

        # Enregistrer le hash AVANT tout appel GM authentifié (le token ne peut
        # appeler system_health/memory_list/memory_create qu'une fois enregistré
        # dans _system/tokens.json). Idempotent + rotation (P7-3 R1/R5).
        from .tokens import get_token_service

        if qualified_write or local_store_write:
            # Use the already installed machine transport. A browser journey
            # never creates or rotates an MCP credential, and an ``off`` local
            # caller never reaches the retired JSON registry (#2223).
            from .auth_runtime import get_auth_runtime
            from .auth_policy import RuntimeRefusal
            runtime = get_auth_runtime()
            unavailable = {'status': 'error', 'code': 'auth17_remote_unqualified',
                           'message': 'The existing LONG transport is unavailable.'}
            try:
                if runtime is None or (await runtime.authenticate(token, internal=True)).mode != 'internal':
                    return None, None, unavailable
            except RuntimeRefusal:
                if not local_store_write:
                    raise
                # A revoked or unknown machine credential is an explicit refusal.
                return None, None, unavailable
            if session_write:
                _graph_session_caller.set({**session, 'memory_id': memory_id})
            if ingest_caller is not None:
                from ..auth.context import _graph_caller
                _graph_caller.set({**ingest_caller, 'memory_id': memory_id})
            reg = {'status': 'ok', 'current_active': True}
        else:
            reg = await _finish_local_mutation(get_token_service().register_internal_long_token(token))
        if reg.get("status") != "ok" or reg.get("current_active") is not True:
            return None, None, {
                "status": "error",
                "connected": False,
                "message": (
                    "Internal long token is unavailable or inactive: "
                    f"{reg.get('message', '')}"
                ),
                "long_authority": _LONG_AUTHORITY_MARKER,
            }

        try:
            # Protected certification runs two sequential provider-discovery
            # probes inside Graph Memory's ``system_health``.  A complete,
            # validated strict-certification environment grants that one
            # auto-bind call its larger bound.  Ordinary runtimes
            # retain the historical constructor byte-for-byte (no timeout
            # kwarg, therefore GraphMemoryClient's 120-second default), while
            # a partial strict environment raises here before any health call.
            # Route through the existing core inference seam.  This keeps the
            # long bridge structurally independent of the commit-state
            # ``live_mem.core.hivemind`` package without hiding a dynamic
            # import from the negative-import guards.
            from .inference_runtime import (
                protected_certification_graph_health_timeout_seconds,
            )

            graph_health_timeout = (
                protected_certification_graph_health_timeout_seconds()
            )
            if graph_health_timeout is None:
                gm = self._make_client(url, token)
            else:
                gm = self._make_client(
                    url,
                    token,
                    timeout=graph_health_timeout,
                )

            health = None if qualified_write else await gm.call_tool("system_health", {})
            if not qualified_write and not self._health_ok(health):
                return None, None, {
                    "status": "error",
                    "connected": False,
                    "reachable": False,
                    "message": "Embedded long runtime is unavailable (health check).",
                    "long_authority": _LONG_AUTHORITY_MARKER,
                }

            memories = await gm.call_tool("memory_list", {})
            existing_ids = []
            if isinstance(memories, dict) and memories.get("status") == "ok":
                existing_ids = [
                    m.get("memory_id", m.get("id", ""))
                    for m in memories.get("memories", [])
                ]

            if memory_id not in existing_ids:
                # #2913: re-prove an ``off`` job's epoch and space after the
                # awaited health/list calls, immediately before the mutation.
                await _prove_local_job(space_id)
                create = await gm.call_tool(
                    "memory_create",
                    {
                        "memory_id": memory_id,
                        "name": f"Hivemind long — {space_id}",
                        "description": (
                            f"Embedded long memory for Hivemind space '{space_id}'"
                        ),
                        "ontology": selected_name,
                        **setup_arguments,
                    },
                )
                # Race (P7-3 R4) : GM renvoie « existe déjà » en DICT d'erreur
                # (server.py:247, pas une exception). Re-check via memory_list →
                # présence = succès (robuste, sans matcher le message localisé).
                if isinstance(create, dict) and create.get("status") == "error":
                    recheck = await gm.call_tool("memory_list", {})
                    recheck_ids = []
                    if isinstance(recheck, dict) and recheck.get("status") == "ok":
                        recheck_ids = [
                            m.get("memory_id", m.get("id", ""))
                            for m in recheck.get("memories", [])
                        ]
                    if memory_id not in recheck_ids:
                        return None, None, {
                            "status": "error",
                            "connected": False,
                            "message": (
                                "Embedded memory creation failed: "
                                f"{create.get('message', '')}"
                            ),
                            "long_authority": _LONG_AUTHORITY_MARKER,
                        }
            if setup:
                # A managed agent uses the existing read proof for this exact
                # derived namespace, before publishing its first binding.
                from ..auth.context import graph_caller, graph_caller_scope
                with ExitStack() as reads:
                    if ingest_caller is not None:
                        reads.enter_context(graph_caller_scope({**graph_caller(), 'level': 'read'}))
                    applied = await gm.call_tool("ontology_get", {"memory_id": memory_id})
                matches = (isinstance(applied, dict) and applied.get("status") == "ok"
                           and applied.get("setup_id") == setup_id)
                if setup.mode == "named":
                    matches = matches and applied.get("frozen") is True and applied.get("content") == setup.content
                else:
                    matches = matches and applied.get("kind") == "automatic" and (applied.get("state") == "pending" or applied.get("frozen") is True)
                if not matches:
                    return None, None, {"status": "error", "message": "Embedded memory does not match the space ontology setup"}
        except ConnectionError as e:
            return None, None, {
                "status": "error",
                "connected": False,
                "reachable": False,
                "message": f"Could not connect to the embedded long runtime: {e}",
                "long_authority": _LONG_AUTHORITY_MARKER,
            }
        except Exception as e:
            return None, None, {
                "status": "error",
                "connected": False,
                "message": f"Embedded auto-bind error: {e}",
                "long_authority": _LONG_AUTHORITY_MARKER,
            }

        # Bloc sentinelisé retourné à l'appelant (push) qui le persiste EN
        # DERNIER, avec ses métriques. Le token vivant n'est JAMAIS dans le bloc.
        block = {
            "binding": _BINDING_EMBEDDED,
            "url": url,
            "token": EMBEDDED_TOKEN_SENTINEL,
            "memory_id": memory_id,
            "ontology": "auto" if setup and setup.mode == "automatic" else selected_name,
        }
        cfg = GraphMemoryConfig(**{**block, "token": token})
        return cfg, block, None

    # ─────────────────────────────────────────────────────────
    # CONNECT — Configurer la connexion graph-memory
    # ─────────────────────────────────────────────────────────

    async def connect(
        self,
        space_id: str,
        url: str,
        token: str,
        memory_id: str,
        ontology: str = "general",
        secret_ref: Optional[str] = None,
    ) -> dict:
        """Change the binding outside any active space lifecycle operation."""
        from .locks import get_lock_manager

        async with get_lock_manager().space_lifecycle(space_id):
            return await self._connect_locked(space_id, url, token, memory_id, ontology,
                **({"secret_ref": secret_ref} if secret_ref is not None else {}))

    async def _connect_locked(
        self,
        space_id: str,
        url: str,
        token: str,
        memory_id: str,
        ontology: str = "general",
        secret_ref: Optional[str] = None,
    ) -> dict:
        """
        Connecte un space à une instance Graph Memory.

        Opérations :
        1. Vérifie que le space existe
        2. Teste la connexion à graph-memory (health check)
        3. Vérifie/crée la mémoire cible dans graph-memory
        4. Sauvegarde la config dans _meta.json

        Args:
            space_id: Identifiant du space live-memory
            url: URL de graph-memory (ex: "http://localhost:8080" ou "/mcp")
            token: Bearer token pour graph-memory
            memory_id: Memory cible dans graph-memory
            ontology: Ontologie à utiliser (défaut: "general")

        Returns:
            {"status": "connected", ...} ou erreur
        """
        namespace_error = reserved_space_error(space_id)
        if namespace_error is not None:
            return namespace_error
        await assert_space_not_reserved(space_id)
        # P7-3 : un token opérateur ne peut JAMAIS valoir le sentinel embarqué
        # (sinon un override explicite deviendrait indistinguable d'un embedded
        # et le sentinel serait persisté comme bearer). Fail-closed.
        if token == EMBEDDED_TOKEN_SENTINEL:
            return {
                "status": "error",
                "message": (
                    f"Reserved token is forbidden ('{EMBEDDED_TOKEN_SENTINEL}') — "
                    "it is the embedded long-runtime sentinel value."
                ),
            }

        storage = get_storage()

        # Vérifier que le space existe
        meta_data = await storage.get_json(f"{space_id}/_meta.json")
        if meta_data and meta_data.get("ontology_setup") is not None:
            return {"status": "error", "code": "ontology_locked", "message": "Ontology and memory destination are fixed at space creation"}

        if meta_data is None:
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        graph_config = None
        if secret_ref is not None:
            try:
                secret = resolve_graph_secret(space_id, {
                    "url": url, "memory_id": memory_id, "token": token,
                    "binding": _BINDING_EXPLICIT, "secret_ref": secret_ref,
                })
                graph_config = GraphMemoryConfig(url=url, token="", memory_id=memory_id,
                    ontology=ontology, secret_ref=secret_ref)
                graph_config._reference_token = secret
            except (GraphSecretRefError, ValueError):
                return {"status": "error", "message": REF_ERROR}

        # Garde SSRF sur l'URL fournie AVANT toute construction de client.
        guard = self._guard_url(url)
        if guard is not None:
            return guard

        if self._canonical_url(url) == self._canonical_url(get_settings().long_embedded_url):
            namespace_error = await self._local_memory_namespace_error(memory_id)
            if namespace_error is not None:
                return namespace_error

        # Tester la connexion à graph-memory
        try:
            gm = (self._make_client(url, token) if graph_config is None
                  else self._make_bound_client(graph_config))

            # Vérifier la santé — fail-closed : healthy UNIQUEMENT si status ∈
            # {ok, healthy} (une réponse malformée n'est PAS un succès, MINOR-1).
            health = await gm.call_tool("system_health", {})
            if not self._health_ok(health):
                return {
                    "status": "error",
                    "message": (
                        "Graph Memory is unavailable: "
                        f"{health.get('message', 'unknown error') if isinstance(health, dict) else 'invalid response'}"
                    ),
                }

            # Vérifier si la mémoire existe déjà
            memories = await gm.call_tool("memory_list", {})
            existing_ids = []
            if memories.get("status") == "ok":
                existing_ids = [
                    m.get("memory_id", m.get("id", ""))
                    for m in memories.get("memories", [])
                ]

            memory_created = False
            if memory_id not in existing_ids:
                # Créer la mémoire dans graph-memory
                create_result = await gm.call_tool(
                    "memory_create",
                    {
                        "memory_id": memory_id,
                        "name": f"Live Memory — {space_id}",
                        "description": (
                            f"Memory Bank synchronized from live-memory space '{space_id}'"
                        ),
                        "ontology": ontology,
                    },
                )

                if create_result.get("status") == "error":
                    return {
                        "status": "error",
                        "message": (
                            f"Could not create memory '{memory_id}' in Graph Memory: "
                            f"{create_result.get('message', '')}"
                        ),
                    }
                memory_created = True
                logger.info(
                    "Memory '%s' created in Graph Memory (ontology: %s)",
                    memory_id,
                    ontology,
                )

        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"Connection test failed: {e}",
            }

        # Sauvegarder la config dans _meta.json — binding EXPLICITE (P7-3) :
        # un override opérateur est classé "explicit", jamais confondu avec un
        # embedded. _sentinelize_for_persist est un no-op ici (token conservé).
        if graph_config is None:
            graph_config = GraphMemoryConfig(url=url, token=token, memory_id=memory_id, ontology=ontology)
        meta_data["graph_memory"] = self._sentinelize_for_persist(
            {**graph_config.model_dump(), "binding": _BINDING_EXPLICIT}
        )
        await storage.put_json(f"{space_id}/_meta.json", meta_data)
        _long_changed(space_id)

        logger.info(
            "Space '%s' connected to Graph Memory '%s' (%s)",
            space_id,
            memory_id,
            url,
        )

        return {
            "status": "connected",
            "space_id": space_id,
            "graph_memory": {
                "url": url,
                "memory_id": memory_id,
                "ontology": ontology,
                "memory_created": memory_created,
                **({"secret_ref": secret_ref} if secret_ref is not None else {}),
            },
        }

    # ─────────────────────────────────────────────────────────
    # WATERMARK — Lecture READ-ONLY des coords committées (ADR-0017)
    # ─────────────────────────────────────────────────────────

    async def _read_committed_coords(
        self, space_id: str
    ) -> tuple[Optional[int], Optional[str], Optional[int]]:
        """Latest COMMITTED (bank_version, commit_id, term) or (None,None,None).

        Read-only downstream consumption (ADR-0017). Best-effort: any
        absence/malformation/exception degrades to all-None, never raises,
        never fabricates, never feeds commit validity.

        Source : le pointeur courant ``bank_version.json`` + l'entrée du journal
        des commits ``commits/{bank_version:020d}.json`` sous
        ``{space_id}/_hivemind/`` — lues via ``storage.get_json``.

        Les chemins sont construits EN DUR ici (et NON via ``hivemind.layout``)
        pour que le tier ``long`` n'importe RIEN du sous-paquet ``hivemind`` :
        ``hivemind/__init__`` exécute ``from .state import …`` au chargement, donc
        importer ``layout`` tirerait transitivement le module d'ÉTAT de commit
        dans le graphe d'import du bridge downstream. La concordance avec
        ``layout.bank_version_key`` / ``layout.commit_key`` (autorité canonique)
        est verrouillée par un test anti-drift (test_long_watermark). All-or-
        nothing : si term ou commit_id manque, on dégrade les trois.
        """
        try:
            storage = get_storage()

            pointer = await storage.get_json(f"{space_id}/_hivemind/bank_version.json")
            if not pointer:
                return None, None, None

            bank_version = pointer.get("bank_version")
            if not isinstance(bank_version, int) or bank_version < 0:
                return None, None, None

            commit = await storage.get_json(
                f"{space_id}/_hivemind/commits/{bank_version:020d}.json"
            )
            if not commit:
                return None, None, None

            term = commit.get("term")
            if not isinstance(term, int) or term < 0:
                return None, None, None

            # commit_id autoritatif du journal, repli sur le pointeur.
            commit_id = commit.get("commit_id") or pointer.get("commit_id")
            if not commit_id:
                return None, None, None

            return bank_version, commit_id, term
        except Exception:
            # Best-effort : aucune erreur de lecture ne doit faire échouer un
            # push GM réussi — on dégrade silencieusement à "non disponible".
            return None, None, None

    # ─────────────────────────────────────────────────────────
    # PUSH — Pousser la bank dans graph-memory
    # ─────────────────────────────────────────────────────────

    async def push(self, space_id: str, *, include_volatile: bool = False,
                   requested_by: Optional[str] = None) -> dict:
        """
        Pousse les fichiers bank du space dans graph-memory.

        Synchronisation intelligente (delete + re-ingest) :
        1. Liste les documents existants dans graph-memory
        2. Pour chaque fichier bank :
           - Si existe dans graph-memory → delete puis re-ingest
           - Sinon → ingest
        3. Supprime les documents orphelins du namespace bank-mirror
           (nettoyage SCOPÉ : seuls les docs précédemment mirrorés ET sans
           ``source_path`` peuvent être supprimés — un doc canonique P4-7 ou
           archive n'est JAMAIS supprimé même s'il n'a plus de fichier bank
           correspondant). Data-loss critical (P4-8).
        4. Met à jour _meta.json avec les métriques de push + le ledger
           ``bank_mirror`` (set des relpaths réellement mirrorés cette fois).

        Garde-fou volatil (P4-8) : par défaut, les fichiers volatils configurés
        (``GRAPH_PUSH_VOLATILE_FILES``, ex. activeContext.md / progress.md) sont
        SAUTÉS — jamais ingérés, jamais supprimés — et reportés dans
        ``skipped_volatile``. Le filtre s'applique sur le BASENAME du relpath
        normalisé (après bank_relpath). ``include_volatile=True`` force le push
        de tous les fichiers ; la garde de permission 'manage' + l'audit
        structuré vivent au tool layer (ADR-0010 : le bridge reste pass-through).

        Utilise call_tools_batch() pour exécuter tous les appels
        dans une seule session MCP (performance).

        Args:
            space_id: Identifiant du space live-memory
            include_volatile: si True, n'applique PAS le filtre volatil (force le
                push de tous les fichiers bank). Le gating 'manage' + l'audit
                sont assurés en amont par le tool layer.

        Returns:
            {"status": "ok", "pushed": N, "pushed_files": [...],
             "skipped_volatile": [...], "cleaned_orphans": N, "errors": N, ...}
        """
        await assert_space_not_reserved(space_id)
        storage = get_storage()
        t0 = time.monotonic()

        # Lire la config
        meta_data = await storage.get_json(f"{space_id}/_meta.json")
        if meta_data is None:
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        # P7-3 : la résolution de la config (embedded/explicit + auto-bind) est
        # DÉFÉRÉE après le court-circuit "bank vide" ci-dessous, pour préserver
        # l'invariant "bank ORIGINALE vide → aucun contact GM, aucune écriture"
        # (test_empty_bank_skips_push_and_records_no_watermark). Un push dont la
        # bank est non-vide provisionne le binding embedded au besoin.

        # Lire tous les fichiers bank depuis S3
        bank_data = await storage.list_and_get(f"{space_id}/bank/")
        bank_files = {
            bank_relpath(item["key"], space_id): item["content"] for item in bank_data
        }

        from .auth_authorship import read_sources
        from .control_errors import ControlError
        authorship_by_file, skipped_authorship = {}, set()
        for name, content in bank_files.items():
            try:
                authorship_by_file[name] = read_sources(content)
            except ControlError:
                skipped_authorship.add(name)
        original_empty = not bank_files
        bank_files = {name: content for name, content in bank_files.items()
                      if name not in skipped_authorship}
        if skipped_authorship and not bank_files:
            return {"status": "ok", "space_id": space_id, "pushed": 0,
                    "pushed_files": [], "errors": len(skipped_authorship),
                    "skipped_authorship": sorted(skipped_authorship)}

        # Le test d'early-return s'appuie sur l'emptiness ORIGINALE de la bank
        # (avant filtrage volatil), de sorte qu'une bank vide → no-write path
        # (pas de contact GM, pas d'orphelins, pas de watermark), invariant pinné
        # par test_empty_bank_skips_push_and_records_no_watermark. Une bank
        # NON-vide mais 100% volatile, elle, PROCÈDE jusqu'à GM pour que les
        # orphelins bank-mirror enregistrés soient quand même réconciliés.

        # Garde-fou volatil (P4-8) : partition APRÈS bank_relpath, match sur le
        # BASENAME du relpath normalisé (un "1.MEMORY_BANK/activeContext.md" est
        # donc filtré). Le gating 'manage' + l'audit vivent au tool layer.
        volatile_basenames = set(get_settings().graph_push_volatile_files)
        skipped_volatile: list[str] = []
        if not include_volatile:
            kept: dict[str, str] = {}
            for relpath, content in bank_files.items():
                if os.path.basename(relpath) in volatile_basenames:
                    skipped_volatile.append(relpath)
                else:
                    kept[relpath] = content
            bank_files = kept
        skipped_volatile.sort()

        if original_empty:
            return {
                "status": "ok",
                "space_id": space_id,
                "message": "No bank files to push",
                "pushed": 0,
                "pushed_files": [],
                "skipped_volatile": skipped_volatile,
                "deleted": 0,
                "errors": 0,
            }

        if meta_data.get("ontology_setup") is not None:
            documents = []
            for filename, content in bank_files.items():
                raw = content.encode("utf-8")
                documents.append({"filename": filename, "source_path": _BANK_PROJECTION_PREFIX + filename,
                                  "content_base64": base64.b64encode(raw).decode("ascii"),
                                  "sha256": hashlib.sha256(raw).hexdigest(),
                                  **({"metadata": {"authorship_sources": authorship_by_file[filename]}} if authorship_by_file[filename] else {})})
            result = await self.ingest_async(space_id, documents=documents, options={"replace_existing": True},
                                             _bank_projection=True, requested_by=requested_by)
            if result.get("status") != "ok":
                return result
            return {**result, "space_id": space_id, "status": "queued",
                    "message": "Bank batch admitted; follow ingestion jobs for completion.",
                    "pushed": 0, "pushed_files": [], "deleted": 0, "errors": len(result.get("errors", [])),
                    "skipped_volatile": skipped_volatile}

        if managed_ingest_caller(space_id) is not None:
            # #4404, owner decision of 2026-12-29: an agent projects its bank only through the
            # admitted batch above. A space created before ontology setups existed keeps the
            # synchronous projection below, which was never fenced for a store credential; it is
            # refused here, before any binding, Graph call or metadata write.
            return {"status": "error", "code": "ontology_setup_required", "space_id": space_id, "errors": 0,
                    "message": f"Space '{space_id}' has no ontology setup; an agent cannot send its "
                               "bank to long memory from it."}

        # P7-3 : chemin d'écriture → résout (et auto-bind embedded si non lié).
        # ``gm_config`` est le bloc brut (token sentinel pour un embedded) que le
        # tail ré-persiste ; ``config`` porte le token VIVANT pour le client.
        config, gm_config, err = await self._resolve_or_embedded(
            space_id, provision=True
        )
        if err is not None:
            return err
        memory_id = config.memory_id

        # Connexion à graph-memory
        gm = self._make_bound_client(config, timeout=180.0)

        try:
            # 1. Lister les documents existants dans graph-memory
            doc_list = await gm.call_tool(
                "document_list",
                {
                    "memory_id": memory_id,
                },
            )
            # P7-8 : le VRAI ``document_delete`` de Graph Memory est keyé par
            # ``document_id`` (UUID), PAS par ``filename`` — un delete par
            # filename est rejeté par le serveur. On résout donc ici la map
            # filename → [document_id, ...] depuis le ``document_list``, qui
            # expose ``id``, ``filename`` ET ``source_path`` (clé TOUJOURS
            # présente, ``None`` si absente — contrat homogène GM,
            # core/graph.py). SEULS les docs SANS ``source_path`` sont des
            # copies bank-mirror candidates à suppression : un doc canonique
            # P4-7 porte un ``source_path`` et n'est JAMAIS supprimé, même
            # s'il partage le filename d'un fichier bank. Une entrée mirror
            # sans ``id`` résolvable reste visible dans ``existing_docs``
            # mais n'est JAMAIS candidate (fail-closed : aucune destruction
            # sans preuve positive d'identité).
            existing_docs = set()
            mirror_ids_by_filename: dict[str, list[str]] = {}
            if doc_list.get("status") == "ok":
                for doc in doc_list.get("documents", []):
                    fname = doc.get("filename", "")
                    existing_docs.add(fname)
                    if doc.get("source_path") is not None:
                        continue  # canonique/archive : jamais candidat
                    doc_id = doc.get("id")
                    if doc_id:
                        mirror_ids_by_filename.setdefault(fname, []).append(doc_id)

            logger.info(
                "Push '%s' → '%s': %d bank files, %d existing documents",
                space_id,
                memory_id,
                len(bank_files),
                len(existing_docs),
            )

            # 2. Construire le batch d'appels (delete + ingest pour chaque fichier)
            calls = []
            call_metadata = []  # Pour tracker quel appel fait quoi

            for filename, content in bank_files.items():
                # Si une copie MIRROR existe → supprimer d'abord. Le delete est
                # keyé par ``document_id`` résolu depuis ``document_list``
                # (P7-8), et restreint aux docs sans ``source_path`` : un doc
                # canonique qui partage le filename n'est jamais touché.
                # Plusieurs ids mirror pour un même filename = copies
                # dupliquées (héritées du bug delete-par-filename) : toutes
                # remplacées. Un doc présent (filename connu) mais sans id
                # mirror résolvable → PAS de delete (fail-closed), l'ingest
                # procède quand même (dupliquer est visible et réparable ;
                # supprimer sans preuve d'identité ne l'est pas).
                if filename in existing_docs:
                    resolved_ids = mirror_ids_by_filename.get(filename, [])
                    if not resolved_ids:
                        logger.warning(
                            "Document '%s' is present in GM without an "
                            "identifiable mirror copy (null id + source_path) — "
                            "skipping delete before re-ingestion (fail-closed)",
                            filename,
                        )
                    for doc_id in resolved_ids:
                        calls.append(
                            (
                                "document_delete",
                                {
                                    "memory_id": memory_id,
                                    "document_id": doc_id,
                                },
                            )
                        )
                        call_metadata.append(("delete", filename))

                # Encoder en base64 et ingérer
                content_bytes = content.encode("utf-8")
                content_b64 = base64.b64encode(content_bytes).decode("ascii")
                metadata = {"authorship_sources": authorship_by_file[filename]} if authorship_by_file[filename] else {}
                # LOCAL-2 (§4.4): the pushing local caller's closed provenance.
                [projected], refusal = _with_submission([{"metadata": metadata}], None)
                if refusal is not None:
                    return refusal
                metadata = projected.get("metadata") or {}
                calls.append(
                    (
                        "memory_ingest",
                        {
                            "memory_id": memory_id,
                            "content_base64": content_b64,
                            "filename": filename,
                            **({"metadata": metadata} if metadata else {}),
                        },
                    )
                )
                call_metadata.append(("ingest", filename))

            # 3. Nettoyage des orphelins — SCOPÉ au namespace bank-mirror
            #    (data-loss critical, P4-8).
            #
            # DOUBLE PROTECTION : un doc n'est éligible au nettoyage QUE s'il
            # (a) était dans le set bank-mirror PRÉCÉDEMMENT enregistré
            # (ledger ``bank_mirror`` du bloc local graph_memory) ET est
            # absent de la bank courante, ET (b) est identifié côté GM comme
            # copie mirror (``source_path`` nul + ``id`` résolu, cf. la map
            # ci-dessus — P7-8). Les docs canoniques (P4-7, ``source_path``
            # non nul) ne sont ni dans le ledger ni dans la map : jamais
            # candidats. Le complément naïf ``existing_docs -
            # bank_files.keys()`` est INTERDIT : il supprimerait des docs
            # canoniques/archive.
            prior_mirror = set(gm_config.get("bank_mirror") or [])
            orphan_candidates = (prior_mirror & existing_docs) - set(bank_files.keys()) - skipped_authorship
            # Garde-fou volatil : ne jamais évincer un volatil déjà présent dans
            # GM — comparaison par basename pour couvrir les noms préfixés.
            orphan_docs = {
                d
                for d in orphan_candidates
                if os.path.basename(d) not in volatile_basenames
            }
            # P7-8 : le nettoyage aussi est keyé par ``document_id``. Un orphelin
            # du ledger sans id mirror résolvable n'est PAS supprimé
            # (fail-closed) ; il est CONSERVÉ dans le ledger réécrit (voir le
            # tail) pour rester candidat au prochain push — jamais de delete
            # sans preuve positive d'identité, jamais d'oubli silencieux.
            unresolved_orphans: set[str] = set()
            for orphan in sorted(orphan_docs):
                resolved_ids = mirror_ids_by_filename.get(orphan, [])
                if not resolved_ids:
                    logger.warning(
                        "bank-mirror orphan '%s' has no identifiable mirror "
                        "copy (null id + source_path) — skipping cleanup "
                        "(fail-closed); retaining it in the ledger",
                        orphan,
                    )
                    unresolved_orphans.add(orphan)
                    continue
                for doc_id in resolved_ids:
                    calls.append(
                        (
                            "document_delete",
                            {
                                "memory_id": memory_id,
                                "document_id": doc_id,
                            },
                        )
                    )
                    call_metadata.append(("clean", orphan))

            # 4. Exécuter tout le batch dans une seule session
            results = await gm.call_tools_batch(calls)

            # 5. Analyser les résultats
            pushed = 0
            pushed_files: list[str] = []
            deleted_before_reingest = 0
            cleaned = 0
            errors = len(skipped_authorship)
            error_details = [{"filename": name, "error": "invalid_authorship"}
                             for name in sorted(skipped_authorship)]

            for (action, filename), result in zip(call_metadata, results):
                if result.get("status") == "error":
                    if action == "ingest":
                        errors += 1
                        error_details.append(
                            {
                                "filename": filename,
                                "error": result.get("message", ""),
                            }
                        )
                        logger.error(
                            "%s failed for '%s': %s",
                            action,
                            filename,
                            result.get("message", ""),
                        )
                    else:
                        logger.warning(
                            "%s failed for '%s': %s",
                            action,
                            filename,
                            result.get("message", ""),
                        )
                else:
                    if action == "ingest":
                        pushed += 1
                        pushed_files.append(filename)
                        logger.info("Ingested '%s'", filename)
                    elif action == "delete":
                        deleted_before_reingest += 1
                    elif action == "clean":
                        cleaned += 1
                        logger.info("Cleaned orphan '%s'", filename)

        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"Push failed: {e}",
            }

        duration = round(time.monotonic() - t0, 1)

        # 6. Mettre à jour _meta.json avec les métriques
        now = datetime.now(timezone.utc).isoformat()
        gm_config["last_push"] = now
        gm_config["push_count"] = gm_config.get("push_count", 0) + 1
        gm_config["files_pushed"] = pushed

        # P4-5 (ADR-0017, refines ADR-0010) — watermark dérivé READ-ONLY :
        # enregistre les coords du commit mid consommé, à PLAT dans le bloc
        # local-only graph_memory (hérite de la localité via SHARED_META_FIELDS,
        # cf. test_meta_shared_local.py). Strictement downstream : jamais lu par
        # le chemin de commit, jamais fabriqué, monotone-ou-absent.
        bv, cid, term = await self._read_committed_coords(space_id)
        prev_bv = gm_config.get("bank_version")
        if skipped_authorship:
            # A partial source projection cannot claim the newer commit.
            gm_config["flagged"] = True
        elif bv is None:
            # Coords absentes (cas courant : #8 production de commits non landé).
            if isinstance(prev_bv, int):
                # Préserve les coords réelles antérieures ; ne régresse pas.
                gm_config["provenance"] = "not available"
            else:
                gm_config["bank_version"] = None
                gm_config["commit_id"] = None
                gm_config["term"] = None
                gm_config["provenance"] = "not available"
            gm_config["flagged"] = False
        elif isinstance(prev_bv, int) and bv < prev_bv:
            # Régression stricte (rollback / split-brain) : FLAG, ne clobber pas
            # le high-water mark déjà enregistré.
            gm_config["flagged"] = True
            gm_config["provenance"] = "mid-consolidation"
        else:
            # Avance ou égalité : enregistre les coords consommées, efface le flag.
            gm_config["bank_version"] = bv
            gm_config["commit_id"] = cid
            gm_config["term"] = term
            gm_config["provenance"] = "mid-consolidation"
            gm_config["flagged"] = False

        # Horodatage de la dernière projection (local, downstream-only).
        gm_config["recorded_at"] = now

        # Ledger bank-mirror (P4-8) : set des relpaths réellement mirrorés cette
        # fois (post-filtre volatil). Local-only dans le bloc graph_memory
        # (hérite de la localité via SHARED_META_FIELDS — jamais committé).
        # Sert de gate primaire au nettoyage d'orphelins du push SUIVANT.
        # P7-8 : les orphelins dont le nettoyage a été SAUTÉ faute d'id mirror
        # résolvable RESTENT au ledger — ils redeviennent candidats au prochain
        # push au lieu de sortir silencieusement du périmètre de nettoyage.
        gm_config["bank_mirror"] = sorted(set(bank_files.keys()) | unresolved_orphans
                                         | (prior_mirror & skipped_authorship))

        # P7-3 : re-persistance SENTINELISÉE — pour un binding embedded, le token
        # vivant (dé-sentinelisé dans ``config``) n'est JAMAIS réécrit sur disque
        # (donc jamais copié tel quel dans un backup brut de _meta.json). No-op
        # pour un binding explicite (token opérateur conservé).
        updated_meta = {**meta_data, 'graph_memory': self._sentinelize_for_persist(gm_config)}
        from ..auth.context import graph_caller, graph_session_caller
        if graph_session_caller() is not None and 'operation' in graph_session_caller():
            from ..auth.long_session import put_metadata
            await put_metadata(space_id, meta_data, updated_meta)
        elif graph_caller() is not None and meta_data.get('owner_user_id'):
            from .auth_personal_graph import put_metadata
            await put_metadata(space_id, meta_data, updated_meta)
        else:
            await storage.put_json(f"{space_id}/_meta.json", updated_meta)

        result = {
            "status": "ok",
            "space_id": space_id,
            "memory_id": memory_id,
            "pushed": pushed,
            "pushed_files": pushed_files,
            "skipped_volatile": skipped_volatile,
            "skipped_authorship": sorted(skipped_authorship),
            "deleted_before_reingest": deleted_before_reingest,
            "cleaned_orphans": cleaned,
            "errors": errors,
            "duration_seconds": duration,
        }
        _long_changed(space_id)

        if error_details:
            result["error_details"] = error_details

        logger.info(
            "Push completed '%s' → '%s': %d pushed, %d cleaned, %d errors (%.1fs)",
            space_id,
            memory_id,
            pushed,
            cleaned,
            errors,
            duration,
        )

        return result

    # ─────────────────────────────────────────────────────────
    # STATUS — Vérifier la connexion et les stats
    # ─────────────────────────────────────────────────────────

    async def document_counts(self, space_ids: list[str], *, personal_session: bool = False) -> dict[str, dict]:
        """Read display-only counts for an already authorized page (at most 100).

        No provisioning, document listing or protocol decisions. The page budget
        covers local binding resolution, session setup and all stats calls.
        The personal path accepts one space already authorized for its owner.
        """
        from ..auth.context import (
            _graph_caller, graph_caller, graph_session_caller, get_effective_token_info, is_managed,
        )
        from ..tools.exposure import _managed_personal_long_read

        def view(state, documents=None, reason=None):
            return dict(state=state, documents=documents,
                        as_of=datetime.now(timezone.utc).isoformat(), reason=reason)

        if len(space_ids) > 100 or (personal_session and len(space_ids) != 1):
            raise ValueError('LONG counts require a bounded space page')
        counts = {sid: view('unavailable', reason='timeout') for sid in space_ids}
        groups = {}
        semaphore = asyncio.Semaphore(_SPACE_LONG_CONCURRENCY)
        managed = is_managed(get_effective_token_info())
        deadline = asyncio.get_running_loop().time() + _SPACE_LONG_TIMEOUT

        async def resolve(sid):
            async with semaphore:
                async def read():
                    storage = get_storage()
                    key = f'{sid}/_meta.json'
                    raw_meta = None
                    if personal_session:
                        if graph_session_caller() is None:
                            counts[sid] = view('unavailable', reason='error')
                            return
                        raw_meta = await storage.get(key)
                        meta = json.loads(raw_meta) if raw_meta is not None else None
                    else:
                        meta = await storage.get_json(key)
                    if not isinstance(meta, dict):
                        counts[sid] = view('unavailable', reason='error')
                        return
                    block = meta.get('graph_memory')
                    unbound = block is None if personal_session else not block
                    if unbound:
                        error = await self._reference_metadata_error(sid, meta, raw_metadata=raw_meta)
                        counts[sid] = (view('unavailable', reason='error') if error
                                       else view('not_connected'))
                        return
                    if personal_session:
                        from .auth_native_values import validate_long_graph_block
                        validate_long_graph_block(block, sid)
                        if block['url'] != get_settings().long_embedded_url:
                            counts[sid] = view('unavailable', reason='error')
                            return
                    resolution = {'raw_meta': raw_meta} if personal_session else {}
                    config, _, error = await self._resolve_or_embedded(
                        sid, provision=False, guard_in_thread=True, **resolution)
                    if error or config is None:
                        counts[sid] = view('unavailable', reason='error')
                        return
                    caller = graph_caller()
                    # #1592: a browser session caller is bound to one memory, so
                    # it travels with its own space's batch (R1-F2).
                    session = graph_session_caller()
                    # Match the client's suffix normalization, preserving URL case.
                    url = config.url.rstrip('/')
                    for suffix in ('/mcp', '/sse'):
                        if url.endswith(suffix):
                            url = url[:-len(suffix)]
                    credential = config._reference_token if config.secret_ref else config.token
                    key = (url, credential, json.dumps(caller, sort_keys=True),
                           sid if managed or session is not None else None)
                    groups.setdefault(key, []).append((sid, config, caller, session))

                try:
                    # Reuse the existing personal read authority, never the
                    # global embedded token alone for a managed personal space.
                    result = await _managed_personal_long_read(read, sid, (), {})
                    if isinstance(result, dict):
                        counts[sid] = view('unavailable', reason='error')
                except Exception:
                    counts[sid] = view('unavailable', reason='error')

        async def fetch(rows):
            from ..auth.context import _graph_session_caller
            async with semaphore:
                token = _graph_caller.set(rows[0][2])
                session = _graph_session_caller.set(rows[0][3])
                try:
                    remaining = max(0.001, deadline - asyncio.get_running_loop().time())
                    client = self._make_bound_client(rows[0][1], timeout=remaining)
                    calls = [('memory_stats', {'memory_id': config.memory_id}) for _, config, _, _ in rows]
                    if personal_session:
                        calls.append(('memory_list', {}))
                    results = await client.call_tools_batch(calls)
                    for index, (sid, config, _, _) in enumerate(rows):
                        stats = results[index] if isinstance(results, list) and index < len(results) else None
                        if not isinstance(stats, dict) or stats.get('status') != 'ok':
                            counts[sid] = view('unavailable', reason='error')
                            continue
                        count = stats.get('document_count')
                        if type(count) is not int or not 0 <= count <= _MAX_DOCUMENT_COUNT:
                            counts[sid] = view('unknown', reason='invalid_response')
                        elif personal_session and count == 0:
                            # Graph can also return zero for a missing memory.
                            inventory = results[1] if len(results) > 1 else None
                            memories = inventory.get('memories') if isinstance(inventory, dict) and inventory.get('status') == 'ok' else None
                            confirmed = isinstance(memories, list) and any(
                                isinstance(memory, dict) and memory.get('id') == config.memory_id for memory in memories)
                            counts[sid] = (view('known', 0) if confirmed
                                           else view('unknown', reason='memory_unconfirmed'))
                        else:
                            counts[sid] = view('known', count)
                except TimeoutError:
                    for sid, *_ in rows:
                        counts[sid] = view('unavailable', reason='timeout')
                except Exception:
                    for sid, *_ in rows:
                        counts[sid] = view('unavailable', reason='unreachable')
                finally:
                    _graph_session_caller.reset(session)
                    _graph_caller.reset(token)

        try:
            async with asyncio.timeout(_SPACE_LONG_TIMEOUT):
                await asyncio.gather(*(resolve(sid) for sid in space_ids))
                await asyncio.gather(*(fetch(rows) for rows in groups.values()))
        except TimeoutError:
            pass  # Unfinished entries retain their explicit timeout observation.
        return counts

    async def vault_counts(self, space_ids: list[str]) -> dict[str, dict]:
        """Read a page's already authorized Vaults through the existing scoped reader."""
        from ..tools.exposure import _managed_personal_long_read

        if len(space_ids) > 100:
            raise ValueError('Vault counts require a bounded space page')
        counts = {sid: dict(state='unavailable', reason='timeout', documents=None, freshness='unknown')
                  for sid in space_ids}
        semaphore = asyncio.Semaphore(_SPACE_LONG_CONCURRENCY)

        async def inspect(sid):
            async with semaphore:
                try:
                    reading = await _managed_personal_long_read(self._archive_graph_status, sid, (sid,),
                                                                {'include_graph': False, 'capture_count_only': True})
                except Exception:
                    counts[sid]['reason'] = 'error'
                    return
                count = (reading.get('graph_stats') or {}).get('capture_count')
                if reading.get('reason') == 'archive_not_configured':
                    state = 'not_connected'
                elif reading.get('reachable') is not True:
                    state = 'unavailable'
                elif type(count) is int and 0 <= count <= _MAX_DOCUMENT_COUNT:
                    state = 'known'
                else:
                    state = 'unknown'
                counts[sid] = dict(state=state, documents=count if state == 'known' else None,
                                   freshness='fresh', as_of=datetime.now(timezone.utc).isoformat())

        try:
            async with asyncio.timeout(_SPACE_LONG_TIMEOUT):
                await asyncio.gather(*(inspect(sid) for sid in space_ids))
        except TimeoutError:
            pass
        return counts

    async def observe_long(self, space_ids: list[str], *, timeout: Optional[float] = None) -> dict[str, LongReading]:
        """Background LONG counts for the operational observer (OP3), at most 100 spaces.

        Unlike `document_counts` this has no request principal and mints none.
        A managed personal space needs a per-principal Graph identity and a
        sealed local-mode space is absent from every count, so both are reported
        unobservable without a Graph call. It never provisions or writes. Graph
        answers `memory_stats` with `ok` and zeros for a memory that does not
        exist, so a zero is accepted only when the same session lists the memory.
        """
        from . import local_mode
        from .auth_runtime import get_auth_runtime
        from .authority_reads import long_observer_proof

        runtime = get_auth_runtime()
        native = runtime is not None and runtime.native_route_ready

        if len(space_ids) > 100:
            raise ValueError('LONG observations require a bounded space batch')
        loop = asyncio.get_running_loop()
        # An explicit `timeout` bounds the whole call (split between the two phases);
        # by default each phase gets a budget derived from its own bounds.
        resolve_budget = timeout / 2 if timeout is not None else _resolve_budget(len(space_ids))
        deadline = loop.time() + timeout if timeout is not None else None
        readings = {sid: LongReading('unavailable', 'timeout') for sid in space_ids}
        groups: dict = {}
        semaphore = asyncio.Semaphore(_SPACE_LONG_CONCURRENCY)

        async def resolve_one(sid):
            try:
                if not local_mode.space_visible(sid):
                    readings[sid] = LongReading('unavailable', 'unobservable', binding=_constant_binding('unobservable'))
                    return
                meta = await get_storage().get_json(f'{sid}/_meta.json')
                if not isinstance(meta, dict):
                    readings[sid] = LongReading('unavailable', 'error')
                    return
                if meta.get('owner_user_id'):
                    readings[sid] = LongReading('unavailable', 'unobservable', binding=_constant_binding('unobservable'))
                    return
                if not meta.get('graph_memory'):
                    error = await self._reference_metadata_error(sid, meta)
                    readings[sid] = (LongReading('unavailable', 'error') if error
                                     else LongReading('not_connected', binding=_constant_binding('unbound')))
                    return
                config, block, error = await self._resolve_or_embedded(sid, provision=False, guard_in_thread=True)
                if error or config is None or not isinstance(block, dict):
                    readings[sid] = LongReading('unavailable', 'error')
                    return
                # Identity of the binding, never its credential: replacing the
                # target or kind retires the source epoch, rotating a secret does not.
                kind, url = _binding_view(block), self._canonical_url(config.url)
                binding = hashlib.sha256(json.dumps(['graph.long.v1', kind, url, config.memory_id],
                    separators=(',', ':')).encode()).hexdigest()
                scoped = native and kind == _BINDING_EMBEDDED
                if scoped and (config.memory_id != derive_memory_id(sid) or config.secret_ref is not None
                               or block.get('token') != EMBEDDED_TOKEN_SENTINEL):
                    readings[sid] = LongReading('unavailable', 'error', binding=binding)
                    return
                credential = config._reference_token if config.secret_ref else config.token
                groups.setdefault((url, credential, scoped), []).append((sid, config, binding))
                readings[sid] = LongReading('unavailable', 'timeout', binding=binding)  # until its session answers
            except Exception:
                readings[sid] = LongReading('unavailable', 'error')

        async def resolve(sid):
            async with semaphore:
                try:
                    # Bounded per space: a stalled read frees its permit instead of holding it
                    # until the phase ends, so spaces queued behind it still resolve.
                    await asyncio.wait_for(resolve_one(sid), _OBSERVE_RESOLVE_TIMEOUT)
                except TimeoutError:
                    readings[sid] = LongReading('unavailable', 'timeout')

        async def fetch(group, scoped):
            async with semaphore:
                # Short sessions, each applied as soon as it ends: a stall or a
                # whole-call deadline only costs the session in flight, never the
                # readings of earlier sessions or of healthy memories.
                group = sorted(group, key=lambda row: row[0])  # reproducible sessions
                for start in range(0, len(group), _OBSERVE_SESSION_SPACES):
                    await session(group[start:start + _OBSERVE_SESSION_SPACES], scoped)

        def settle(rows, answered, failure, finished):
            """Turn the replies obtained so far into readings. Synchronous on purpose: it
            also runs when the whole-call deadline cancels a session, so what completed is kept."""
            listing = answered.get(0)
            memories = listing.get('memories') if isinstance(listing, dict) and listing.get('status') == 'ok' else None
            listed = ({m.get('id') for m in memories if isinstance(m, dict)}
                      if isinstance(memories, list) else None)
            for index, (sid, config, binding) in enumerate(rows, start=1):
                if index not in answered:
                    if failure:
                        readings[sid] = LongReading('unavailable', failure, binding=binding)
                    elif finished:
                        readings[sid] = LongReading('unknown', 'invalid_response', binding=binding)
                    continue  # cancelled before it answered: its provisional timeout reading stands
                stats = answered[index]
                if not isinstance(stats, dict) or stats.get('status') != 'ok':
                    readings[sid] = LongReading('unavailable', 'error', binding=binding)
                    continue
                count = stats.get('document_count')
                if type(count) is not int or not 0 <= count <= _MAX_DOCUMENT_COUNT:
                    readings[sid] = LongReading('unknown', 'invalid_response', binding=binding)
                elif count == 0 and (listed is None or config.memory_id not in listed):
                    readings[sid] = LongReading('unknown', 'memory_unconfirmed', binding=binding)
                else:
                    readings[sid] = LongReading('known', documents=count, binding=binding)

        async def session(rows, scoped):
            answered: dict = {}
            failure, finished = None, False
            budget = _session_backstop(len(rows))

            async def read_batch():
                async with AsyncExitStack() as stack:
                    options = {}
                    if scoped:
                        options['observer_proof'] = await stack.enter_async_context(
                            long_observer_proof(runtime, [sid for sid, _, _ in rows], timeout=budget))
                    client = self._make_bound_client(rows[0][1], timeout=_OBSERVE_CALL_TIMEOUT, **options)
                    return await client.call_tools_batch(
                        [('memory_list', {})]
                        + [('memory_stats', {'memory_id': config.memory_id}) for _, config, _ in rows],
                        on_result=answered.__setitem__)

            try:
                # The session cap covers proof issuance and all Graph calls. The
                # phase deadline can still settle replies obtained before cancellation.
                returned = await asyncio.wait_for(read_batch(), budget)
                if isinstance(returned, list):
                    for index, reply in enumerate(returned):
                        answered.setdefault(index, reply)
                finished = True
            except TimeoutError:
                failure = 'timeout'
            except Exception:
                failure = 'unreachable'
            finally:
                settle(rows, answered, failure, finished)

        # Two phases with their own budgets: a stalled metadata read costs only its
        # own space (resolved ones keep going), and a stalled session only its own.
        try:
            async with asyncio.timeout(resolve_budget):
                await asyncio.gather(*(resolve(sid) for sid in space_ids))
        except TimeoutError:
            pass  # Unresolved entries keep their explicit timeout reading.
        if groups:  # unbound, sealed and personal spaces need no Graph session at all
            fetch_budget = (max(0.001, deadline - loop.time()) if deadline is not None
                            else _fetch_budget([len(rows) for rows in groups.values()]))
            try:
                async with asyncio.timeout(fetch_budget):
                    await asyncio.gather(*(fetch(rows, scoped) for (_, _, scoped), rows in groups.items()))
            except TimeoutError:
                pass  # Unfinished entries keep their explicit timeout reading.
        return readings

    async def status(self, space_id: str, *, include_graph: bool = False, archive: bool = False) -> dict:
        """Read connection state and the independent MID archive backlog."""
        from .mid_archive import archive_index_hold, projection_status
        from .mid_automation import automation_policy

        result = (await self._archive_graph_status(space_id, include_graph=include_graph)
                  if archive else await self._connection_status(space_id, include_graph=include_graph))
        if result.get("status") != "not_found":
            result["mid_automation"] = await automation_policy(space_id)
            result["mid_archive_projection"] = await projection_status(get_storage(), space_id)
            index = result if archive else result.get("mid_archive_index")
            hold = archive_index_hold(index) if isinstance(index, dict) else None
            if hold:
                result["mid_archive_projection"]["hold"] = hold
        return result

    async def _archive_graph_status(self, space_id: str, *, include_graph: bool, capture_count_only: bool = False) -> dict:
        """Inspect an existing archive through its read-only incarnation guard."""
        client, memory_id, _, err = await self._resolve_archive_destination(space_id, vault_status=True)
        base = {"status": "ok", "space_id": space_id, "archive": True}
        if err is not None:
            absent = err.get("reason") == "archive_not_configured" or err.get("status") == "not_configured"
            if err.get("code") in ("long_not_bound", "long_not_configured"):
                absent = await self._archive_pin_inventory_empty(space_id)
            return {**base, "connected": not absent, "reachable": False,
                    "reason": "archive_not_configured" if absent else "archive_unavailable",
                    "message": "Memory Vault has not been created yet." if absent else "Memory Vault is unavailable."}
        try:
            arguments = {"memory_id": memory_id}
            if capture_count_only:
                arguments["archive_captures"] = True
            stats = await client.call_tool("memory_stats", arguments)
            if not isinstance(stats, dict) or stats.get("status") != "ok":
                raise ValueError("archive statistics unavailable")
            if capture_count_only:
                return {**base, "connected": True, "reachable": True,
                        "graph_stats": {"capture_count": stats.get("capture_count")}}
            result = {**base, "connected": True, "reachable": True,
                      "graph_stats": {"document_count": stats.get("document_count", 0),
                                      "entity_count": stats.get("entity_count", 0),
                                      "relation_count": stats.get("relation_count", 0)},
                      "embedding_collection": _embedding_collection_view(stats.get("embedding_collection")),
                      "embedding_identity": _embedding_identity_view(stats.get("embedding_identity"))}
            result["graph_stats"]["entity_types"] = stats.get("entity_types", {})
            if include_graph:
                raw = await client.call_tool("memory_graph", {"memory_id": memory_id, "format": "preview"})
                result["graph_view"] = _graph_view_payload(raw)
            return result
        except Exception:
            return {**base, "connected": True, "reachable": False,
                    "reason": "archive_unavailable", "message": "Memory Vault is unavailable."}

    async def _connection_status(self, space_id: str, *, include_graph: bool = False) -> dict:
        """
        Vérifie le statut de la connexion graph-memory d'un space.

        Récupère :
        - Statistiques de la mémoire (documents, entités, relations)
        - État sûr de la collection d'embeddings
        - Liste des documents ingérés avec leurs métadonnées
        - Top entités du graphe de connaissances
        - Vue graphe plafonnée et assainie quand ``include_graph`` est vrai
        - Historique des pushs

        Args:
            space_id: Identifiant du space live-memory

        Returns:
            {"status": "ok", "connected": bool, "graph_stats": {...},
             "graph_documents": [...], "top_entities": [...], ...}
        """
        storage = get_storage()

        meta_data = await storage.get_json(f"{space_id}/_meta.json")
        if meta_data is None:
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        gm_config = meta_data.get("graph_memory")
        if not gm_config:
            reference_error = await self._reference_metadata_error(space_id, meta_data)
            if reference_error is not None:
                return reference_error
            # P7-3 : non lié → rapport READ-ONLY (aucun réseau, aucune écriture,
            # aucune génération de secret). Si le runtime embarqué est configuré,
            # on signale la liaison automatique au premier long_push.
            if get_settings().long_embedded_url:
                return {
                    "status": "ok",
                    "space_id": space_id,
                    "connected": False,
                    "bound": False,
                    "embedded": True,
                    "message": (
                        "The embedded long runtime is configured; it will bind "
                        "automatically on the first long_push (graph_connect is not required)."
                    ),
                    "long_authority": _LONG_AUTHORITY_MARKER,
                }
            return {
                "status": "ok",
                "space_id": space_id,
                "connected": False,
                "message": "No Graph Memory connection is configured",
                "long_authority": _LONG_AUTHORITY_MARKER,
            }

        # P7-3 : lié → résout via le seam unique (dé-sentinelise un token embedded
        # + garde SSRF). provision=False → JAMAIS d'écriture ni de génération.
        config, gm_config, err = await self._resolve_or_embedded(
            space_id, provision=False
        )
        if err is not None:
            return err

        # G4 (P8-3): additive read-only visibility for bound spaces.  This is
        # the persisted classification (plus the legacy sentinel fallback),
        # never an inference from the URL and never a new source of truth.
        binding = _binding_view(gm_config)

        # Tester la connexion et récupérer les stats + documents
        try:
            gm = self._make_bound_client(config)

            calls = [
                ("memory_stats", {"memory_id": config.memory_id}),
                ("document_list", {"memory_id": config.memory_id}),
            ]
            if include_graph:
                calls.append(
                    (
                        "memory_graph",
                        {"memory_id": config.memory_id, "format": "preview"},
                    )
                )
            results, mid_archive_index = await self._status_reads(space_id, config, gm, calls, include_graph=include_graph)

            stats = results[0]
            doc_list = results[1]

            graph_stats = None
            top_entities = []
            embedding_collection = _invalid_embedding_collection_view()
            embedding_identity = None
            if stats.get("status") == "ok":
                graph_stats = {
                    "document_count": stats.get("document_count", 0),
                    "entity_count": stats.get("entity_count", 0),
                    "relation_count": stats.get("relation_count", 0),
                    "entity_types": stats.get("entity_types", {}),
                }
                top_entities = stats.get("top_entities", [])
                embedding_collection = _embedding_collection_view(
                    stats.get("embedding_collection")
                )
                embedding_identity = _embedding_identity_view(stats.get("embedding_identity"))

            graph_documents = []
            if doc_list.get("status") == "ok":
                for doc in doc_list.get("documents", []):
                    graph_documents.append(
                        {
                            "filename": doc.get("filename", "?"),
                            "entity_count": doc.get("entity_count", 0),
                            "ingested_at": doc.get("ingested_at", ""),
                            "size": doc.get("size_bytes", doc.get("size", 0)),
                        }
                    )

            graph_view = _graph_view_payload(results[2]) if include_graph else None
            if mid_archive_index is None:
                mid_archive_index = await self.archive_index_status(space_id)

        except ConnectionError as e:
            return {
                "status": "ok",
                "space_id": space_id,
                "connected": True,
                "reachable": False,
                "binding": binding,
                "config": {
                    "url": config.url,
                    "memory_id": config.memory_id,
                    "ontology": config.ontology,
                    **({"secret_ref": config.secret_ref} if config.secret_ref is not None else {}),
                },
                "last_push": config.last_push,
                "push_count": config.push_count,
                "files_pushed": config.files_pushed,
                "long_authority": _LONG_AUTHORITY_MARKER,
                "watermark": _watermark_view(gm_config),
                "error": str(e),
            }
        except Exception as e:
            return {
                "status": "ok",
                "space_id": space_id,
                "connected": True,
                "reachable": False,
                "binding": binding,
                "config": {
                    "url": config.url,
                    "memory_id": config.memory_id,
                    "ontology": config.ontology,
                    **({"secret_ref": config.secret_ref} if config.secret_ref is not None else {}),
                },
                "long_authority": _LONG_AUTHORITY_MARKER,
                "watermark": _watermark_view(gm_config),
                "error": str(e),
            }

        return {
            "status": "ok",
            "space_id": space_id,
            "connected": True,
            "reachable": True,
            "binding": binding,
            "config": {
                "url": config.url,
                "memory_id": config.memory_id,
                "ontology": config.ontology,
                **({"secret_ref": config.secret_ref} if config.secret_ref is not None else {}),
            },
            "last_push": config.last_push,
            "push_count": config.push_count,
            "files_pushed": config.files_pushed,
            "graph_stats": graph_stats,
            "embedding_collection": embedding_collection,
            "embedding_identity": embedding_identity,
            "mid_archive_index": mid_archive_index,
            "graph_documents": graph_documents,
            "top_entities": top_entities,
            **({"graph_view": graph_view} if include_graph else {}),
            "long_authority": _LONG_AUTHORITY_MARKER,
            "watermark": _watermark_view(gm_config),
        }

    async def _status_reads(self, space_id, config, client, calls, *, include_graph):
        """Continue one plain read's batch only while its binding/caller agree.

        The batch owns every MCP cancellation scope. No session escapes into
        another call/task, and transport faults retain batch error handling.
        Reference clients and full-graph reads retain their existing contract.
        """
        if include_graph or not isinstance(client, GraphMemoryClient):
            return await client.call_tools_batch(calls), None

        archive = self._archive_error("archive_unavailable")
        marker = None
        fallback = False
        headers = client._headers

        async def continue_read(index, reply):
            nonlocal archive, marker, fallback
            if index == 1:
                # Preserve the second binding resolution, at the same point as
                # the old archive read. Its ContextVar rebinding must not change
                # the identity carried by the already opened batch.
                from ..auth.context import _graph_caller, _graph_session_caller
                caller_token = _graph_caller.set(_graph_caller.get())
                session_token = _graph_session_caller.set(_graph_session_caller.get())
                try:
                    archive_config, _, marker, error = await self._archive_context(space_id)
                    if error is not None:
                        archive = error
                    elif marker is None:
                        archive = {"status": "error", "reason": "archive_not_configured",
                                   "message": "No archive destination is configured."}
                    elif archive_config.model_dump() != config.model_dump() or client._headers != headers:
                        fallback = True
                    else:
                        calls.append(_TimedGraphRead("memory_list", {}, 60.0))
                except Exception:
                    archive = self._archive_error("archive_unavailable")
                finally:
                    _graph_session_caller.reset(session_token)
                    _graph_caller.reset(caller_token)
            elif index == 2:
                try:
                    remote = self._archive_remote_memory_result(reply, marker["memory_id"])
                    if not self._archive_destination_matches(marker, remote):
                        archive = self._archive_error()
                    else:
                        calls.append(_TimedGraphRead("memory_embedding_status", {"memory_id": marker["memory_id"]}, 60.0))
                except Exception:
                    archive = self._archive_error("archive_unavailable")
            elif index == 3:
                archive = self._archive_embedding_status(reply)

        results = await client.call_tools_batch(calls, on_result=continue_read)
        return results[:2], None if fallback else archive

    # ─────────────────────────────────────────────────────────
    # DISCONNECT — Retirer la connexion graph-memory
    # ─────────────────────────────────────────────────────────

    async def disconnect(
        self, space_id: str, *, use_embedded: bool = False
    ) -> dict:
        """Change the binding outside any active space lifecycle operation."""
        from .locks import get_lock_manager

        async with get_lock_manager().space_lifecycle(space_id):
            return await self._disconnect_locked(space_id, use_embedded=use_embedded)

    async def _disconnect_locked(
        self, space_id: str, *, use_embedded: bool = False
    ) -> dict:
        """
        Déconnecte un space de Graph Memory.

        Par défaut, retire la configuration graph_memory de _meta.json.
        Avec ``use_embedded=True``, remplace un override explicite par le
        runtime long embarqué APRÈS avoir prouvé que celui-ci est disponible.
        Dans les deux cas, ne supprime PAS les données dans graph-memory.

        Args:
            space_id: Identifiant du space live-memory

        Returns:
            {"status": "disconnected", ...} ou {"status": "connected", ...}
        """
        await assert_space_not_reserved(space_id)
        storage = get_storage()

        meta_data = await storage.get_json(f"{space_id}/_meta.json")
        if meta_data and meta_data.get("ontology_setup") is not None:
            return {"status": "error", "code": "ontology_locked", "message": "Ontology and memory destination are fixed at space creation"}

        if meta_data is None:
            return {
                "status": "not_found",
                "message": f"Space '{space_id}' not found",
            }

        if use_embedded:
            return await self._replace_with_embedded(
                space_id=space_id,
                meta_data=meta_data,
                previous_config=meta_data.get("graph_memory"),
            )

        if "graph_memory" not in meta_data or meta_data["graph_memory"] is None:
            return {
                "status": "ok",
                "message": (f"Space '{space_id}' is not connected to Graph Memory"),
            }

        old_config = meta_data["graph_memory"]
        meta_data["graph_memory"] = None
        await storage.put_json(f"{space_id}/_meta.json", meta_data)
        _long_changed(space_id)

        logger.info(
            "Space '%s' disconnected from Graph Memory '%s'",
            space_id,
            old_config.get("memory_id", ""),
        )

        return {
            "status": "disconnected",
            "space_id": space_id,
            "was_connected_to": {
                "url": old_config.get("url", ""),
                "memory_id": old_config.get("memory_id", ""),
                "push_count": old_config.get("push_count", 0),
            },
        }

    async def _replace_with_embedded(
        self,
        *,
        space_id: str,
        meta_data: dict,
        previous_config: object,
    ) -> dict:
        """Replace one space-local long override with the embedded binding.

        The previous block is retained until the embedded runtime has passed
        token registration, SSRF validation, health, and memory provisioning.
        No graph-side data is deleted or ingested.  The final write stores only
        the embedded token sentinel and preserves unrelated ``_meta.json``
        fields from the freshest read.
        """
        settings = get_settings()
        config, embedded_block, err = await self._provision_embedded(
            space_id, meta_data, settings
        )
        if err is not None:
            return {
                **err,
                "space_id": space_id,
                "previous_binding_preserved": previous_config is not None,
            }

        if config is None or embedded_block is None:  # defensive fail-closed
            return {
                "status": "error",
                "space_id": space_id,
                "message": "Embedded long-runtime provisioning is incomplete.",
                "previous_binding_preserved": previous_config is not None,
                "long_authority": _LONG_AUTHORITY_MARKER,
            }

        storage = get_storage()
        latest_meta = await storage.get_json(f"{space_id}/_meta.json")
        if latest_meta is None:
            return {
                "status": "not_found",
                "space_id": space_id,
                "message": f"Space '{space_id}' not found after provisioning",
            }

        # The remote checks above can be slow.  Refuse to overwrite a binding
        # changed by another operator while they were running.  This is a
        # best-effort drift guard over the existing S3 metadata contract; the
        # storage layer has no compare-and-swap primitive.
        if latest_meta.get("graph_memory") != previous_config:
            return {
                "status": "error",
                "space_id": space_id,
                "message": (
                    "The long configuration changed during provisioning; the local "
                    "switch was refused. Verify the configuration and retry."
                ),
                "long_authority": _LONG_AUTHORITY_MARKER,
            }

        persisted_block = self._sentinelize_for_persist(embedded_block)
        latest_meta["graph_memory"] = persisted_block
        await storage.put_json(f"{space_id}/_meta.json", latest_meta)
        _long_changed(space_id)

        previous_view: dict | None = None
        if isinstance(previous_config, dict):
            previous_view = {
                "binding": _binding_view(previous_config),
                "url": previous_config.get("url", ""),
                "memory_id": previous_config.get("memory_id", ""),
                "push_count": previous_config.get("push_count", 0),
            }
        elif previous_config is not None:
            previous_view = {"binding": "invalid"}

        logger.info(
            "Space '%s' switched to embedded long runtime '%s'",
            space_id,
            config.memory_id,
        )

        return {
            "status": "connected",
            "space_id": space_id,
            "binding": _BINDING_EMBEDDED,
            "changed": True,
            "graph_memory": {
                "url": config.url,
                "memory_id": config.memory_id,
                "ontology": config.ontology,
                **({"secret_ref": config.secret_ref} if config.secret_ref is not None else {}),
            },
            "previous_graph_memory": previous_view,
            "note": (
                "The previous local configuration was replaced; no remote Graph "
                "Memory data was deleted and no document was ingested."
            ),
            "long_authority": _LONG_AUTHORITY_MARKER,
        }

    # ─────────────────────────────────────────────────────────
    # P4-4 — Méthodes typées de projection Graph Memory
    # ─────────────────────────────────────────────────────────
    #
    # Chaque méthode : charge la config locale → applique la garde SSRF AVANT
    # toute construction de client (_guard_url before _make_client) → appelle
    # l'outil Graph Memory → retourne le dict GM TEL QUEL (aucun reshape).
    #
    # Ce sont des projections pures côté GM (downstream-only, ADR-0010) : elles
    # ne lisent/écrivent jamais commit_id/bank_version/term, n'appellent jamais
    # assert_commit_allowed, ne touchent jamais _hivemind/.

    async def analytics_target(self, space_id: str, *, archive: bool = False):
        """Resolve local, guarded analytics routing without a Graph session.

        Archive remote-incarnation validation travels in the observer's one
        batched session; this method never provisions, lists Graph memories,
        consumes content or supplies business authority.
        """
        from .analytics.activity import destination
        if archive:
            config, _, marker, error = await self._archive_context(space_id)
            if error is not None or marker is None or not marker.get('remote_created_at'):
                return None
            memory_id = marker['memory_id']
        else:
            config, error = await self._load_gm_config(space_id)
            if error is not None or config is None or self._guard_url(config.url) is not None:
                return None
            marker, memory_id = None, config.memory_id
        client = self._make_bound_client(config, timeout=60.0)
        return destination(config.url,memory_id), client, memory_id, marker

    async def _resolve_read_client_and_memory(
        self, space_id: str
    ) -> tuple[Any, Optional[str], Optional[dict]]:
        """Résout un client Graph Memory et le memory_id correspondant en une seule transaction de configuration."""
        config, err = await self._load_gm_config(space_id)
        if err is None and config is not None:
            guard = self._guard_url(config.url)
            if guard is not None:
                return None, None, guard
            return self._make_bound_client(config), config.memory_id, None

        return None, None, err or {"status": "error", "message": "Graph Memory binding is unavailable"}

    async def _resolve_read_client(self, space_id: str) -> tuple[Any, Optional[dict]]:
        """Resolve global ontology access, without granting a memory namespace."""
        if space_id:
            client, _, err = await self._resolve_read_client_and_memory(space_id)
            if err is None:
                return client, None
            if "is not connected to Graph Memory" not in (err or {}).get("message", ""):
                return None, err
            if await get_storage().get_json(f"{space_id}/_meta.json") is None:
                return None, {"status": "not_found", "message": "Space not found"}

        settings = get_settings()
        embedded_url = settings.long_embedded_url
        live_token = resolve_embedded_token(settings, generate=False)
        if not live_token:
            return None, {
                "status": "error",
                "message": "Embedded long-runtime secret is unavailable.",
            }
        guard = self._guard_url(embedded_url)
        if guard is not None:
            return None, guard
        return self._make_client(embedded_url, live_token), None


    async def list_ontologies(self, space_id: str) -> dict:
        """Liste les ontologies disponibles dans Graph Memory.

        Outil GM : ``ontology_list`` — AUCUN argument (le schéma ne prend pas
        de ``memory_id`` ; en passer un ferait échouer l'appel côté GM).
        """
        gm, err = await self._resolve_read_client(space_id)
        if err is not None:
            return err

        try:
            return await gm.call_library_tool("ontology_list", {})
        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"ontology_list error: {e}",
            }

    async def get_ontology(self, space_id: str, name: str) -> dict:
        """Récupère la définition d'une ontologie par son nom.

        Outil GM : ``ontology_get`` — args ``{name}``.
        """
        gm, err = await self._resolve_read_client(space_id)
        if err is not None:
            return err

        try:
            return await gm.call_library_tool("ontology_get", {"name": name})
        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"ontology_get error: {e}",
            }

    async def get_effective_ontology(self, space_id: str, scope: str) -> dict:
        """Read the default catalogue applied to one server-resolved namespace.

        ``scope`` is ``document`` (the space's documentary memory) or
        ``mid_archive`` (its pinned MID-archive memory). The memory ID never
        comes from the caller and never leaves this method.
        """
        unavailable = {"status": "error", "scope": scope,
                       "message": "The effective ontology is unavailable.", **_LONG_AUTHORITY_MARKER}
        meta = None
        if scope == "document":
            meta = await get_storage().get_json(f"{space_id}/_meta.json")
            if meta and meta.get("ontology_setup") is not None and not meta.get("graph_memory"):
                from .ontology_setup import OntologySetup
                try:
                    setup = OntologySetup.model_validate(meta["ontology_setup"])
                except ValueError:
                    return unavailable
                return {"status": "ok", "space_id": space_id, "scope": scope,
                        "kind": setup.mode, "state": "pending" if setup.mode == "automatic" else "ready",
                        "frozen": setup.mode == "named", "name": setup.name, "content": setup.content,
                        "usage": "empty", "can_change": True,
                        "selection_etag": self._unbound_ontology_etag(meta, scope),
                        **_LONG_AUTHORITY_MARKER}
            if isinstance(meta, dict) and not meta.get('graph_memory') and get_settings().long_embedded_url:
                return {'status': 'ok', 'space_id': space_id, 'scope': scope,
                    'kind': 'unconfigured', 'state': 'pending', 'frozen': False,
                    'name': '', 'content': '', 'usage': 'empty', 'can_change': True,
                    'selection_etag': self._unbound_ontology_etag(meta, scope), **_LONG_AUTHORITY_MARKER}
        if scope == "document":
            client, memory_id, err = await self._resolve_read_client_and_memory(space_id)
        elif scope == "mid_archive":
            try:
                client, memory_id, err = await self._optional_archive_reader(space_id)
                if err is None and client is None:
                    err = await self._absent_archive_error(space_id) or {
                        "status": "error", "reason": "archive_not_configured",
                        "message": "No archive destination is configured."}
                if err is not None and (
                    err.get("reason") == "archive_not_configured" or err.get("code") == "long_not_bound"
                ):
                    if not await self._archive_pin_inventory_empty(space_id):
                        err = self._archive_error("archive_unavailable")
                    elif get_settings().long_embedded_url:
                        meta = await get_storage().get_json(f"{space_id}/_meta.json")
                        if isinstance(meta, dict) and self._valid_incarnation(meta.get("created_at")):
                            return {"status": "ok", "space_id": space_id, "scope": scope,
                                    "kind": "automatic", "state": "pending", "frozen": False,
                                    "name": "", "content": "", "usage": "empty", "can_change": True,
                                    "selection_etag": self._unbound_ontology_etag(meta, scope),
                                    **_LONG_AUTHORITY_MARKER}
            except Exception:
                client, memory_id, err = None, None, self._archive_error("archive_unavailable")
        else:
            return {"status": "error", "message": "scope must be 'document' or 'mid_archive'"}
        if err is not None:
            return {**err, "scope": scope, **_LONG_AUTHORITY_MARKER}
        try:
            res = await client.call_tool("ontology_get", {"memory_id": memory_id})
        except Exception:
            return unavailable
        if not isinstance(res, dict) or res.get("status") != "ok":
            # Graph messages may name the backend memory: keep them out.
            return unavailable
        selection = {"usage": res.get("usage") if res.get("usage") in ("empty", "used") else "unknown",
                     "can_change": res.get("can_change") is True,
                     "selection_etag": res.get("selection_etag") if isinstance(res.get("selection_etag"), str) else "",
                     "selection_origin": "saved" if isinstance(res.get('setup_id'), str) and re.fullmatch('[a-f0-9]{64}', res['setup_id'])
                        else "restored" if isinstance(meta, dict) and isinstance(meta.get('catalog_restore_origin'), dict) else "unknown"}
        if res.get("kind") == "automatic" and res.get("state") == "pending":
            return {"status": "ok", "space_id": space_id, "scope": scope, "kind": "automatic",
                    "state": "pending", "frozen": False, "name": "", "content": "", **selection, **_LONG_AUTHORITY_MARKER}
        kind, name, content = res.get("kind"), res.get("name"), res.get("content")
        if kind not in ("named", "automatic") or not isinstance(name, str) or not isinstance(content, str):
            return unavailable
        automatic = re.fullmatch(r"auto_[0-9a-f]{16}", name) is not None
        if automatic != (kind == "automatic") or (
            automatic and name != "auto_" + hashlib.sha256(content.encode()).hexdigest()[:16]
        ):
            return unavailable
        return {
            "status": "ok",
            "space_id": space_id,
            "scope": scope,
            "kind": kind,
            "state": "ready",
            "frozen": automatic or res.get("frozen") is True,
            "name": name,
            "version": res.get("version") if isinstance(res.get("version"), str) else "",
            "description": res.get("description") if isinstance(res.get("description"), str) else "",
            "entity_types_count": res.get("entity_types_count") if type(res.get("entity_types_count")) is int else 0,
            "relation_types_count": res.get("relation_types_count") if type(res.get("relation_types_count")) is int else 0,
            "content": content,
            **selection,
            **_LONG_AUTHORITY_MARKER,
        }

    @staticmethod
    def _unbound_ontology_etag(meta, scope):
        return hashlib.sha256(json.dumps([meta.get('created_at'), meta.get('ontology_setup'), scope],
            sort_keys=True).encode()).hexdigest()

    async def set_ontology(self, space_id, scope, ontology, expected_selection):
        """Resolve the exact corpus; Graph alone changes its stored definition."""
        from .locks import get_lock_manager
        from .ontology_setup import prepare_ontology_setup
        from ..auth.context import (graph_caller, graph_caller_scope,
            graph_session_caller, graph_session_caller_scope)
        if scope not in ('document', 'mid_archive'):
            return {'status': 'error', 'code': 'invalid_ontology_scope'}
        try:
            setup = await prepare_ontology_setup(ontology, None)
        except ValueError:
            return {'status': 'error', 'code': 'invalid_ontology', 'message': 'The selected ontology model is unavailable.'}
        session, caller = graph_session_caller(), graph_caller()
        async with get_lock_manager().space_lifecycle(space_id):
            meta = await get_storage().get_json(f'{space_id}/_meta.json')
            if not isinstance(meta, dict):
                return {'status': 'not_found'}
            unbound = not meta.get('graph_memory')
            initial_archive = False
            if scope == 'mid_archive':
                if unbound:
                    if (meta.get('graph_memory') is not None or not self._valid_incarnation(meta.get('created_at'))
                            or not await self._archive_pin_inventory_empty(space_id)):
                        return {**self._archive_error('archive_unavailable'), 'scope': scope}
                    if expected_selection != self._unbound_ontology_etag(meta, scope):
                        return {'status': 'error', 'code': 'ontology_selection_changed'}
                    _, error = await self._load_gm_config(space_id, provision=True)
                    if error is not None:
                        return error
                _, archive_meta, marker, error = await self._archive_context(space_id)
                if error is not None:
                    return error
                if marker is None and not await self._archive_pin_inventory_empty(space_id):
                    return {**self._archive_error('archive_unavailable'), 'scope': scope}
                initial_archive = marker is None or not marker.get('remote_created_at')
                if initial_archive:
                    if expected_selection != self._unbound_ontology_etag(meta, scope):
                        return {'status': 'error', 'code': 'ontology_selection_changed'}
                    error = await self._provision_selection_archive(space_id, archive_meta, marker)
                    if error is not None:
                        return error
            elif unbound:
                if expected_selection != self._unbound_ontology_etag(meta, scope):
                    return {'status': 'error', 'code': 'ontology_selection_changed'}
                config, error = await self._load_gm_config(space_id, provision=True)
                if error is not None:
                    return error
            with ExitStack() as reads:
                if scope == 'mid_archive' and session is not None:
                    reads.enter_context(graph_session_caller_scope({k:session[k] for k in
                        ('user_id', 'session_id', 'binding_id', 'space_id')}))
                if scope == 'mid_archive' and caller is not None:
                    reads.enter_context(graph_caller_scope({**caller, 'level': 'read'}))
                if scope == 'document':
                    client, memory_id, error = await self._resolve_read_client_and_memory(space_id)
                else:
                    client, memory_id, error = await self._resolve_archive_read_client_and_memory(space_id)
                if error is not None:
                    return {**error, 'scope': scope}
                if unbound or initial_archive:
                    initial = await client.call_tool('ontology_get', {'memory_id': memory_id})
                    if initial.get('can_change') is not True:
                        return {'status': 'error', 'code': 'ontology_in_use', 'scope': scope}
                    expected_selection = initial.get('selection_etag')
            with ExitStack() as write:
                if session is not None:
                    write.enter_context(graph_session_caller_scope({**session, 'memory_id': memory_id,
                        'operation': 'long_archive_ontology_set' if scope == 'mid_archive' else 'long_ontology_set'}))
                if caller is not None:
                    write.enter_context(graph_caller_scope({**caller, 'memory_id': memory_id}))
                result = await client.call_tool('memory_ontology_set', {'memory_id': memory_id,
                    'expected_selection': expected_selection, 'mode': setup.mode,
                    'content': setup.content if setup.mode == 'named' else None})
            if not isinstance(result, dict) or result.get('status') != 'ok':
                return {'status': 'error', 'scope': scope,
                    'code': result.get('code', 'ontology_selection_unavailable') if isinstance(result, dict) else 'ontology_selection_unavailable',
                    'message': 'The ontology change was refused or could not be confirmed. Refresh before repeating.'}
            _long_changed(space_id)
            return {'status': 'ok', 'space_id': space_id, 'scope': scope}

    async def _provision_selection_archive(self, space_id, meta, marker):
        """The ordinary archive shell, explicitly chosen before its first capture."""
        from ..auth.context import graph_session_caller, graph_session_caller_scope
        session = graph_session_caller()
        if session is None:
            return {'status': 'error', 'code': 'auth17_user_session_required',
                'message': 'The first Memory Vault setup requires a current user session.'}
        config, _, _, error = await self._archive_context(space_id)
        if error is not None:
            return error
        memory_id = self._archive_memory_id(space_id, meta)
        if marker is None:
            marker = {'memory_id': memory_id, 'initial_preimage_id': 'ontology_setup'}
            await self._persist_archive_marker(space_id, meta, marker, previous=None)
        if marker.get('initial_preimage_id') != 'ontology_setup':
            return self._archive_error('initial_capture_pending')
        identity = self._unbound_ontology_etag(meta, 'mid_archive')
        client = self._make_bound_client(config, timeout=60.0)
        with graph_session_caller_scope({**session, 'operation': 'long_archive_ontology_set', 'memory_id': memory_id}):
            created = await client.call_tool('memory_create', {'memory_id': memory_id,
                'name': f'MID archives — {space_id}', 'description': 'Retained working-memory captures',
                'ontology': 'general', 'ontology_setup_mode': 'automatic', 'ontology_setup_id': identity})
            if created.get('status') not in ('created', 'exists'):
                return self._archive_error('archive_unavailable')
            choice = await client.call_tool('ontology_get', {'memory_id': memory_id})
            remote = await self._archive_remote_memory(client, memory_id)
        if choice.get('setup_id') != identity or remote is None:
            return self._archive_error()
        await self._persist_archive_marker(space_id, meta, {**marker, 'remote_created_at': remote['created_at']}, previous=marker)
        return None

    async def validate_ontology(self, space_id: str, content_yaml: str) -> dict:
        """Valide une ontologie YAML sans persistance.

        Outil GM : ``ontology_validate`` — args ``{content_yaml}``.
        """
        gm, err = await self._resolve_read_client(space_id)
        if err is not None:
            return err

        try:
            return await gm.call_library_tool("ontology_validate", {"content_yaml": content_yaml})
        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"ontology_validate error: {e}",
            }


    async def _absent_archive_error(self, space_id: str) -> Optional[dict]:
        """After the reader found no pin, None only for a bound space without archive.

        An unknown space, a missing or unusable binding (including after a
        disconnect that left a pin behind) returns the documentary binding
        error, so an archive-only read never reports a confirmed absence.
        """
        _, err = await self._load_gm_config(space_id)
        return err

    async def _optional_archive_reader(self, space_id: str):
        # Legacy/documentary-only spaces keep their original transport contract.
        storage = get_storage()
        meta = await storage.get_json(f"{space_id}/_meta.json")
        if not meta or not isinstance(meta.get("graph_memory"), dict):
            return None, None, None
        if not self._valid_incarnation(meta.get("created_at")):
            # Without a valid incarnation the pin key cannot be derived. Absence
            # is proven only by an empty pin inventory; any pin is unverifiable.
            if await self._archive_pin_inventory_empty(space_id):
                return None, None, None
            return None, None, self._archive_error("archive_unavailable")
        if await storage.get_json(self._archive_binding_key(space_id, meta)) is None:
            return None, None, None
        return await self._resolve_archive_read_client_and_memory(space_id)

    @staticmethod
    def _interleave_evidence(left: list, right: list, memory_ids: list[str], limit: int) -> list:
        # Preserve each graph's rank without comparing incomparable scores or
        # merging same-named entities that may have different ontology types.
        combined = []
        for index in range(max(len(left), len(right))):
            for rows, memory_id in zip((left, right), memory_ids):
                if index < len(rows):
                    combined.append({**rows[index], "memory_id": memory_id})
                    if len(combined) >= limit:
                        return combined
        return combined

    @staticmethod
    def _archive_partial(result: dict, error: dict | None = None) -> dict:
        reason = (error or {}).get("reason")
        if reason not in ("archive_destination_changed", "archive_not_configured"):
            reason = "archive_unavailable"
        return {**result, "partial": True, "warnings": [*result.get("warnings", []), {"scope": "mid_archive", "reason": reason,
            "message": "Archive evidence is unavailable; documentary results only."}]}

    @staticmethod
    async def _pending_archive_warning(space_id: str) -> dict | None:
        from .mid_archive import pending_prefix
        try:
            # Presence is enough: only the projector's exact document proof
            # removes an intent. Never scan bodies or guess from job status.
            pending = await get_storage().list_objects(pending_prefix(space_id), max_keys=1)
            if not isinstance(pending, list):
                raise ValueError
            if not pending:
                return None
            reason = "archive_projection_pending"
            message = "Retained MID captures are not yet verified in LONG; results may omit compacted facts."
        except Exception:
            reason = "archive_projection_unavailable"
            message = "Retained MID capture availability could not be verified; results may omit compacted facts."
        return {"scope": "mid_archive", "reason": reason, "message": message, "action": "long_pending_list"}

    async def _with_pending_archive(self, space_id: str, before: dict | None, result: dict) -> dict:
        # Keep a pending observation even if ACK completes during Graph I/O,
        # and also notice captures created while these indexes were read.
        after = await self._pending_archive_warning(space_id)
        if before is None and after is None:
            return result
        warnings = list(result.get("warnings", []))
        for warning in (before, after):
            if warning is not None and warning not in warnings:
                warnings.append(warning)
        return {**result, "partial": True, "warnings": warnings}

    async def _query_with_archives(self, space_id: str, query: str, limit: int, tool: str) -> dict:
        config, err = await self._load_gm_config(space_id)
        if err is not None:
            return err
        guard = self._guard_url(config.url)
        if guard is not None:
            return guard
        before = await self._pending_archive_warning(space_id)

        async def finish(result):
            return await self._with_pending_archive(space_id, before, result)

        try:
            gm = self._make_bound_client(config)
            result = await gm.call_tool(tool, {"memory_id": config.memory_id, "query": query, "limit": limit})
            if not isinstance(result, dict) or result.get("status") != "ok":
                return result
            try:
                archive, archive_id, err = await self._optional_archive_reader(space_id)
                if err is not None:
                    return await finish(self._archive_partial(result, err))
                if archive is None:
                    return await finish(result)
                other = await archive.call_tool(tool, {"memory_id": archive_id, "query": query, "limit": limit})
                if not isinstance(other, dict) or other.get("status") != "ok":
                    return await finish(self._archive_partial(result, other if isinstance(other, dict) else None))
            except Exception:
                return await finish(self._archive_partial(result))
            ids = [config.memory_id, archive_id]
            out = {**result, "memory_ids": ids}
            if any('partial' in r or 'warnings' in r for r in (result, other)):
                out['partial'] = bool(result.get('partial') or other.get('partial'))
                out['warnings'] = []
                for response, mid in zip((result, other), ids):
                    for warning in response.get('warnings', []):
                        qualified = {**warning, 'memory_id': mid}
                        if qualified not in out['warnings']:
                            out['warnings'].append(qualified)
            if 'legacy_context_cost' in result or 'legacy_context_cost' in other:
                out.pop('legacy_context_cost', None)
                out['legacy_context_costs'] = [
                    {'memory_id': mid, **response['legacy_context_cost']}
                    for response, mid in zip((result, other), ids) if 'legacy_context_cost' in response]
            if tool == "memory_search":
                out["results"] = self._interleave_evidence(result["results"], other["results"], ids, limit)
                out["result_count"] = len(out["results"])
            else:
                out["entities"] = self._interleave_evidence(result["entities"], other["entities"], ids, limit)
                chunk_limit = max(result["stats"]["rag_chunk_limit"], other["stats"]["rag_chunk_limit"])
                out["rag_chunks"] = self._interleave_evidence(result["rag_chunks"], other["rag_chunks"], ids, chunk_limit)
                # Each namespace was bounded alone: the response-wide occurrence
                # bounds apply again to the interleaved result.
                out["rag_chunks"], trimmed = rebound(out["rag_chunks"])
                if trimmed:
                    out["partial"] = True
                    out["warnings"] = [*out.get("warnings", []), *[w for w in trimmed if w not in out.get("warnings", [])]]
                # Keep source evidence resolvable, including graph-only sources.
                out["source_documents"] = [
                    {**doc, "memory_id": mid}
                    for response, mid in zip((result, other), ids)
                    for doc in response["source_documents"]
                ]
                out["stats"] = {**result["stats"], "entities_found": len(out["entities"]),
                    "rag_chunks_retained": len(out["rag_chunks"]), "rag_chunk_limit": chunk_limit,
                    "rag_chunks_filtered": result["stats"]["rag_chunks_filtered"] + other["stats"]["rag_chunks_filtered"]}
            return await finish(out)
        except ConnectionError as e:
            return {"status": "error", "message": f"Could not connect to Graph Memory: {e}"}
        except Exception as e:
            return {"status": "error", "message": f"{tool} error: {e}"}

    async def answer_graph(self, space_id, scope, expected_memory, documents, text):
        """Use the guarded binding of the cited corpus. Older servers can supply only citations."""
        nodes = [{"id": "doc:" + ident, "label": title, "filename": title, "node_type": "document"}
                 for ident, title in documents.items()]
        raw = {"status": "ok", "format": "preview", "nodes": nodes, "edges": []}
        partial = True
        try:
            # The text is ready. Bound optional graph enrichment, including archive resolution.
            async with asyncio.timeout(5):
                resolve = (self._resolve_archive_read_client_and_memory if scope == "mid_archive"
                           else self._resolve_read_client_and_memory)
                client, memory_id, error = await resolve(space_id)
                if not error and memory_id and memory_id == expected_memory:
                    result = await client.call_tool("memory_graph", {
                        "memory_id": memory_id, "format": "preview", "document_ids": list(documents), "answer_text": text})
                    if (result.get("status") == "ok" and result.get("memory_id") == memory_id
                            and result.get("format") == "answer"):
                        raw["nodes"] = nodes + [n for n in result["nodes"] if n.get("node_type") == "entity"]
                        raw["edges"] = result["edges"]
                        partial = result.get("truncated", False)
        except Exception:
            # The cited passages already establish the document nodes.
            pass
        view = _graph_view_payload(raw)
        view["truncated"] |= partial
        return view

    async def query(self, space_id: str, query: str, limit: int = 10, *, scope: str = "all",
                    capture_selection: str = "all") -> dict:
        """Structured retrieval across documents and archives, without an LLM.

        ``capture_selection="latest"`` asks Graph Memory for the latest
        succeeded capture of each bank file only (#3022). The response's
        ``capture_selection`` then states what was really searched.
        """
        # Omitted scope is the established agent contract. A page's explicit
        # selection must never turn into a fallback to the other namespace.
        if scope == "all" and capture_selection == "all":
            return await self._query_with_archives(space_id, query, limit, "memory_query")
        # Only the archive holds successive captures of the same bank file.
        latest = capture_selection == "latest" and scope == "mid_archive"
        if (not isinstance(scope, str) or scope not in {"document", "mid_archive"}
                or not isinstance(query, str) or not 0 < len(query) <= 4000 or not query.strip()
                or type(limit) is not int or not 1 <= limit <= 20
                or not (latest or capture_selection == "all")):
            return {"status": "error", "message": "Invalid query scope or bounds"}
        if scope == "mid_archive":
            client, memory_id, err = await self._resolve_archive_read_client_and_memory(space_id)
            if err is not None:
                return err
        else:
            config, err = await self._load_gm_config(space_id)
            if err is not None:
                return err
            guard = self._guard_url(config.url)
            if guard is not None:
                return guard
            client, memory_id = self._make_bound_client(config), config.memory_id
        # A Memory-only read keeps the combined read's retained-capture
        # observation: an older readable archive is not evidence for a newer
        # capture. Documents are another corpus and carry no such warning.
        archive = scope == "mid_archive"
        before = await self._pending_archive_warning(space_id) if archive else None
        try:
            arguments = {"memory_id": memory_id, "query": query, "limit": limit}
            # The default call stays byte-identical for every existing caller.
            result = await client.call_tool(
                "memory_query", {**arguments, "capture_selection": "latest"} if latest else arguments)
            answered = (isinstance(result, dict) and result.get("status") == "ok"
                        and result.get("memory_id") == memory_id)
            if latest and not answered:
                # A Graph Memory that predates capture selection may refuse the
                # argument; one plain read keeps the corpus available.
                result = await client.call_tool("memory_query", arguments)
            if not isinstance(result, dict) or result.get("status") != "ok":
                return {"status": "error", "message": "Graph query is unavailable"}
            rows = [row for key in ("entities", "rag_chunks", "source_documents")
                    for row in result.get(key, [])] if all(isinstance(result.get(key, []), list)
                    for key in ("entities", "rag_chunks", "source_documents")) else [None]
            if result.get("memory_id") != memory_id or any(
                not isinstance(row, dict) or row.get("memory_id", memory_id) != memory_id for row in rows
            ):
                return {"status": "error", "message": "Graph query scope mismatch"}
            out = {**result, "space_id": space_id, "scope": scope}
            if latest:
                # Only the echo of the answering call proves a latest-only read:
                # a Graph Memory that ignored the argument searched full history,
                # and that read must never be presented as the latest captures.
                if not (answered and result.get("capture_selection") == "latest"):
                    out.pop("capture_selection_documents", None)
                    out["capture_selection"] = "all"
            return await self._with_pending_archive(space_id, before, out) if archive else out
        except Exception:
            # Upstream errors may contain credentials or private endpoint URLs.
            return {"status": "error", "message": "Graph query is unavailable"}

    async def search(self, space_id: str, query: str, limit: int = 10) -> dict:
        """Graph-first retrieval across independently typed document/archive graphs."""
        return await self._query_with_archives(space_id, query, limit, "memory_search")

    async def ingest(
        self,
        space_id: str,
        *,
        filename: str,
        content: Optional[str] = None,
        content_base64: Optional[str] = None,
        source_path: Optional[str] = None,
        source_modified_at: Optional[str] = None,
        metadata: Optional[dict] = None,
        force: bool = False,
    ) -> dict:
        """Ingère UN document dans Graph Memory (projection GM-side).

        XOR strict : fournir exactement un de ``content`` ou ``content_base64``.
        ``content`` est encodé en base64 comme dans push (extraction LLM côté
        GM → ``timeout=180.0``). Les args optionnels (``source_path`` /
        ``source_modified_at`` / ``metadata``) ne sont ajoutés que s'ils sont
        non-``None``.

        Outil GM : ``memory_ingest``. Projection pure : ne lit jamais
        ``source_path`` depuis le disque, n'implémente pas de dry-run (ces
        responsabilités sont au tool layer P4-7).
        """
        if (content is None) == (content_base64 is None):
            return {
                "status": "error",
                "message": "Provide exactly one of content or content_base64",
            }

        if isinstance(source_path, str) and source_path.strip().lstrip("/").startswith(_BANK_PROJECTION_PREFIX):
            meta = await get_storage().get_json(f"{space_id}/_meta.json")
            if meta and meta.get("ontology_setup") is not None:
                return {"status": "error", "message": "Source path is reserved for internal MID indexing"}

        config, err = await self._load_gm_config(space_id)
        if err is not None:
            return err

        guard = self._guard_url(config.url)
        if guard is not None:
            return guard

        if content_base64 is None:
            content_bytes = content.encode("utf-8")
            content_base64 = base64.b64encode(content_bytes).decode("ascii")

        arguments: dict = {
            "memory_id": config.memory_id,
            "content_base64": content_base64,
            "filename": filename,
            "force": force,
        }
        if source_path is not None:
            arguments["source_path"] = source_path
        if source_modified_at is not None:
            arguments["source_modified_at"] = source_modified_at
        # LOCAL-2 (§4.4): same server-written provenance as asynchronous work.
        [projected], refusal = _with_submission(
            [{} if metadata is None else {"metadata": metadata}], None)
        if refusal is not None:
            return refusal
        metadata = projected.get("metadata")
        if metadata is not None:
            arguments["metadata"] = metadata

        try:
            gm = self._make_bound_client(config, timeout=180.0)
            return await gm.call_tool("memory_ingest", arguments)
        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"memory_ingest error: {e}",
            }

    async def reindex(self, space_id: str) -> dict:
        """Run bounded embedding maintenance on a persisted embedded binding.

        This method never provisions a binding. Custom ``graph_connect``
        endpoints are unsupported because Hivemind cannot prove their
        single-runtime maintenance boundary. For a valid embedded binding it
        constructs one client and issues exactly one non-idempotent
        ``memory_reindex`` call with the persisted target memory identifier.
        """
        try:
            return await self._reindex_embedded(space_id)
        except (ConnectionError, TimeoutError):
            return _reindex_error("runtime_unavailable")
        except Exception:
            # This wrapper covers storage, binding resolution, client creation,
            # and dispatch. Never reflect or log an exception's raw text.
            logger.error("Embedded long-memory reindex failed")
            return _reindex_error("reindex_failed")

    async def _reindex_embedded(self, space_id: str) -> dict:
        """Execute the post-auth embedded-only path under fixed envelopes."""
        storage = get_storage()
        meta_data = await storage.get_json(f"{space_id}/_meta.json")
        if meta_data is None:
            return _reindex_error("space_not_found")

        persisted = meta_data.get("graph_memory")
        if (
            not isinstance(persisted, dict)
            or persisted.get("binding") != _BINDING_EMBEDDED
            or persisted.get("token") != EMBEDDED_TOKEN_SENTINEL
        ):
            return _reindex_error("unsupported_runtime")

        # Resolve the live embedded token only after the persisted classification
        # has passed. ``provision=False`` forbids auto-binding or secret creation.
        config, resolved, err = await self._resolve_or_embedded(
            space_id, provision=False
        )
        if err is not None:
            return _reindex_error("binding_unavailable")
        if (
            config is None
            or not isinstance(resolved, dict)
            or resolved.get("binding") != _BINDING_EMBEDDED
            or resolved.get("token") != EMBEDDED_TOKEN_SENTINEL
            or config.memory_id != derive_memory_id(space_id)
        ):
            # A concurrent binding replacement between the two reads cannot
            # redirect this maintenance operation to an explicit endpoint.
            return _reindex_error("unsupported_runtime")

        return await self._dispatch_reindex(config, config.memory_id)

    async def reindex_archive(self, space_id: str) -> dict:
        """Resolve the existing embedded pin, then maintain only its archive index."""
        from ..auth.context import (graph_caller, graph_caller_scope, graph_session_caller,
                                   graph_session_caller_scope)
        from .locks import get_lock_manager

        lifecycle = get_lock_manager().space_lifecycle(space_id)
        meta_key = f"{space_id}/_meta.json"
        session, caller = graph_session_caller(), graph_caller()
        try:
            storage = get_storage()
            with ExitStack() as scope:
                # The remote pin proof is a read in the same caller's space.
                if session is not None:
                    scope.enter_context(graph_session_caller_scope({
                        key: session[key] for key in ("user_id", "session_id", "binding_id", "space_id")
                    }))
                if caller is not None:
                    scope.enter_context(graph_caller_scope({**caller, "level": "read"}))
                async with lifecycle:
                    raw_meta = await storage.get(meta_key)
                    if raw_meta is None:
                        return _reindex_error("space_not_found")
                    block = json.loads(raw_meta).get("graph_memory")
                    if not isinstance(block, dict):
                        return _reindex_error("archive_not_configured")
                    if (block.get("binding") != _BINDING_EMBEDDED
                            or block.get("token") != EMBEDDED_TOKEN_SENTINEL or "secret_ref" in block):
                        return _reindex_error("unsupported_runtime")
                    config, meta, marker, error = await self._archive_context(space_id, raw_meta=raw_meta)
                    if error is not None:
                        return _reindex_error("binding_unavailable")
                    if marker is None:
                        return _reindex_error("archive_not_configured")
                memory_id = marker["memory_id"]
                remote = await self._archive_remote_memory(
                    self._make_bound_client(config, timeout=60.0), memory_id)
                if not self._archive_destination_matches(marker, remote):
                    return _reindex_error("archive_destination_changed")

            # Recheck the local pin after Graph I/O. Operational metadata may
            # change without changing the archive's identity.
            if not await self._archive_pin_current(space_id, meta, block, marker):
                return _reindex_error("archive_destination_changed")
        except Exception:
            return _reindex_error("archive_unavailable")

        # Graph serializes maintenance for this exact namespace. Holding the
        # space lock during rebuild would also stall unrelated receipt and worker paths.
        with ExitStack() as scope:
            if session is not None:
                scope.enter_context(graph_session_caller_scope({**session, "memory_id": memory_id}))
            if caller is not None:
                scope.enter_context(graph_caller_scope({**caller, "memory_id": memory_id}))
            return await self._dispatch_reindex(config, memory_id)

    async def _archive_pin_current(self, space_id, meta, block, marker):
        """Recheck the local incarnation and complete archive pin after the remote read."""
        from .locks import get_lock_manager
        storage = get_storage()
        async with get_lock_manager().space_lifecycle(space_id):
            latest = await storage.get_json(f"{space_id}/_meta.json")
            current = latest.get("graph_memory") if isinstance(latest, dict) else None
            return (isinstance(current, dict) and latest.get("created_at") == meta["created_at"]
                    and self._archive_parent_identity(current) == self._archive_parent_identity(block)
                    and current.get("binding") == _BINDING_EMBEDDED
                    and current.get("token") == EMBEDDED_TOKEN_SENTINEL and "secret_ref" not in current
                    and await storage.get_json(self._archive_binding_key(space_id, meta)) == marker)

    async def _dispatch_reindex(self, config: GraphMemoryConfig, memory_id: str) -> dict:
        gm = self._make_bound_client(
            config,
            timeout=_REINDEX_CLIENT_TIMEOUT_SECONDS,
        )
        try:
            raw_result = await gm.call_tool(
                "memory_reindex", {"memory_id": memory_id}
            )
        except (ConnectionError, TimeoutError):
            return _reindex_uncertain("runtime_unavailable")
        except Exception:
            logger.error("Embedded long-memory reindex dispatch failed")
            return _reindex_uncertain("reindex_failed")
        return _reindex_result_view(raw_result)

    # ─────────────────────────────────────────────────────────
    # Planification d'ingestion canonique (PLAN-ONLY, downstream-only)
    # ─────────────────────────────────────────────────────────
    #
    # plan_ingest PLANIFIE l'ingestion canonique d'un SET de documents, keyés
    # par un ``source_path`` stable (PAS le nom de fichier bank mutable). Le
    # serveur n'est PAS un proxy aveugle : l'ENGINE planifie.
    # Trois modes, tous downstream-only (ADR-0010) — JAMAIS sur le chemin
    # commit/rollback/audit/recovery, AUCUN import du sous-paquet hivemind :
    #
    # - ``dry-run``     : renvoie le plan ``{source_path, sha256}`` SANS aucun
    #                     contact GM (pas de _load_gm_config / _guard_url /
    #                     _make_client — ZÉRO transport).
    # - ``check-remote``: plan SKIP/UPDATE/INGEST par comparaison du sha256 de
    #                     chaque doc au remote (UN seul ``document_list``
    #                     read-only, AUCUNE écriture).
    # - ``apply``       : indisponible dans cette release —
    #                     ``applied: false`` + raison
    #                     explicite, AUCUNE écriture aveugle.
    #
    # La garde volatile, la permission 'manage' et l'audit vivent UNIQUEMENT au
    # tool layer (ADR-0010) ; ``include_volatile`` est accepté ici puis ignoré
    # pour garder l'engine en pass-through pur.

    async def plan_ingest(
        self,
        space_id: str,
        documents: list[dict],
        *,
        mode: str = "dry-run",
        include_volatile: bool = False,
    ) -> dict:
        """Planifie l'ingestion canonique d'un set de documents (PLAN-ONLY).

        Voir le bloc P4-7 ci-dessus pour le contrat des trois modes. Le sha256
        est calculé INLINE (``hashlib.sha256(content.encode("utf-8")).hexdigest()``,
        hex nu, sans préfixe) quand ``content`` est fourni, sur les octets décodés
        quand ``content_base64`` est fourni, ou échoé verbatim quand le caller
        fournit déjà ``sha256``. Le ``source_path`` est la clé canonique stable.
        """

        def _plan_pair(doc: dict) -> dict:
            source_path = doc.get("source_path")
            sha256 = doc.get("sha256")
            if sha256 is None:
                content = doc.get("content")
                if content is not None:
                    raw = content.encode("utf-8")
                else:
                    raw = base64.b64decode(doc.get("content_base64") or "")
                sha256 = hashlib.sha256(raw).hexdigest()
            return {"source_path": source_path, "sha256": sha256}

        if mode == "dry-run":
            # ZÉRO transport : on ne charge AUCUNE config, on ne construit AUCUN
            # client. Le plan est purement local (source_path + sha256).
            return {
                "status": "ok",
                "space_id": space_id,
                "mode": "dry-run",
                "planned": [_plan_pair(d) for d in documents],
                "applied": False,
            }

        if mode == "apply":
            # DÉFÉRÉ en v1 : pas d'écriture aveugle, AUCUN transport construit.
            return {
                "status": "ok",
                "space_id": space_id,
                "mode": "apply",
                "applied": False,
                "reason": (
                    "apply is unavailable in this release; this tool is plan-only. "
                    "Use mode='dry-run' or mode='check-remote' to plan. "
                    "No documents were ingested."
                ),
            }

        if mode == "check-remote":
            config, err = await self._load_gm_config(space_id)
            if err is not None:
                return err

            guard = self._guard_url(config.url)
            if guard is not None:
                return guard

            try:
                gm = self._make_bound_client(config)
                # UN seul read read-only : document_list.
                doc_list = await gm.call_tool(
                    "document_list", {"memory_id": config.memory_id}
                )
            except ConnectionError as e:
                return {
                    "status": "error",
                    "message": f"Could not connect to Graph Memory: {e}",
                }
            except Exception as e:
                return {
                    "status": "error",
                    "message": f"document_list error: {e}",
                }

            # Map remote keyée par source_path (jamais par le nom de fichier
            # bank). Seules les entrées qui portent un source_path comptent ;
            # absent → INGEST (fail-open-to-INGEST, jamais une écriture).
            # NOTE (P7-8) : le ``document_list`` réel de Graph Memory EXPOSE
            # ``source_path`` (clé toujours présente, ``None`` si absente —
            # cf. core/graph.py, contrat homogène avec document_get). Un doc
            # mirror (source_path nul) reste donc hors de ``remote`` → classé
            # INGEST (conservateur, ZÉRO écriture) ; les docs canoniques sont
            # comparés par sha256 pour SKIP/UPDATE.
            remote: dict = {}
            if isinstance(doc_list, dict) and doc_list.get("status") == "ok":
                for rdoc in doc_list.get("documents", []):
                    sp = rdoc.get("source_path")
                    if sp is not None:
                        remote[sp] = rdoc.get("sha256")

            plan: list[dict] = []
            for doc in documents:
                pair = _plan_pair(doc)
                sp = pair["source_path"]
                if sp not in remote:
                    action = "INGEST"
                elif remote[sp] == pair["sha256"]:
                    action = "SKIP"
                else:
                    action = "UPDATE"
                plan.append(
                    {"source_path": sp, "sha256": pair["sha256"], "action": action}
                )

            return {
                "status": "ok",
                "space_id": space_id,
                "mode": "check-remote",
                "plan": plan,
            }

        return {
            "status": "error",
            "message": "mode must be one of dry-run|check-remote|apply",
        }

    async def prepare_ingest(self, space_id: str) -> dict:
        """Persist the first LONG binding without submitting a document."""
        _, err = await self._load_gm_config(space_id, provision=True)
        return err if err is not None else {"status": "ok"}

    @staticmethod
    def _archive_error(reason: str = "archive_destination_changed") -> dict:
        return {"status": "error", "reason": reason, "message": {
            "archive_destination_changed": "The pinned archive destination is inconsistent or changed.",
            "initial_capture_pending": "The initial archive capture must finish its automatic catalogue first.",
            "archive_unavailable": "The archive destination could not be verified.",
        }[reason]}

    @staticmethod
    def _valid_incarnation(value) -> bool:
        """Only a value the space producer writes may derive a pin key.

        Legacy metadata uses ``+00:00`` and authority-store spaces use the
        canonical microsecond ``Z`` form. Both must round-trip unchanged.
        """
        if not isinstance(value, str) or _INCARNATION_SHAPE.fullmatch(value) is None:
            return False
        try:
            if value.endswith('Z'):
                parsed = datetime.fromisoformat(value[:-1] + '+00:00')
                return parsed.isoformat(timespec='microseconds').replace('+00:00', 'Z') == value
            return datetime.fromisoformat(value).isoformat() == value
        except ValueError:
            return False

    def _archive_memory_id(self, space_id: str, meta: dict) -> str:
        block = meta["graph_memory"]
        identity = [space_id, meta["created_at"], self._canonical_url(block["url"]), block["memory_id"]]
        return "mid_" + hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:40]

    def _archive_binding_key(self, space_id: str, meta: dict) -> str:
        return f"{space_id}/_mid_archive_bindings/{self._archive_memory_id(space_id, meta)}.json"

    @staticmethod
    async def _archive_pin_inventory_empty(space_id: str) -> bool:
        # The expected key can disappear when the parent or incarnation
        # changes. A retained pin anywhere under the prefix blocks first setup.
        try:
            pins = await get_storage().list_objects(f"{space_id}/_mid_archive_bindings/", max_keys=1)
        except Exception:
            return False
        return isinstance(pins, list) and not pins

    def _archive_parent_identity(self, block):
        if not isinstance(block, dict):
            return None
        binding = block.get("binding")
        if binding is None:
            binding = "embedded" if block.get("token") == EMBEDDED_TOKEN_SENTINEL else "explicit"
        return binding, self._canonical_url(block.get("url", "")), block.get("memory_id")

    def _valid_archive_marker(self, marker, space_id, meta):
        """Validate the existing Core-owned MID archive pin without effects."""
        return marker is None or not (
            not isinstance(marker, dict)
            or set(marker) - {"memory_id", "initial_preimage_id", "remote_created_at"}
            or marker.get("memory_id") != self._archive_memory_id(space_id, meta)
            or not isinstance(marker.get("initial_preimage_id"), str)
            or not marker["initial_preimage_id"]
            or ("remote_created_at" in marker and (
                not isinstance(marker["remote_created_at"], str) or not marker["remote_created_at"]
            ))
        )

    async def _archive_context(self, space_id: str, *, raw_meta=None, vault_status: bool = False):
        """Read the parent binding and validate its local archive marker, without provisioning."""
        if raw_meta is None:
            # Archive mutations retain the second read so a metadata change in
            # the middle of validation cannot authorize a mixed incarnation.
            if vault_status:
                config, block, err = await self._resolve_or_embedded(space_id, vault_status=True)
            else:
                config, block, err = await self._resolve_or_embedded(space_id)
            meta = await get_storage().get_json(f"{space_id}/_meta.json")
        else:
            config, block, err = await self._resolve_or_embedded(space_id, raw_meta=raw_meta)
            try:
                meta = json.loads(raw_meta)
            except (TypeError, ValueError):
                return None, None, None, self._archive_error()
        if err is not None:
            return None, None, None, err
        # Resolve credentials/SSRF once, then choose the pin belonging to this
        # parent and space incarnation. Operational counters are not identity.
        if not meta or not self._valid_incarnation(meta.get("created_at")) or (
            self._archive_parent_identity(meta.get("graph_memory")) != self._archive_parent_identity(block)
        ):
            return None, None, None, self._archive_error()
        marker = await get_storage().get_json(self._archive_binding_key(space_id, meta))
        if not self._valid_archive_marker(marker, space_id, meta):
            return None, None, None, self._archive_error()
        if self._canonical_url(config.url) == self._canonical_url(get_settings().long_embedded_url):
            namespace_error = await self._local_memory_namespace_error(self._archive_memory_id(space_id, meta))
            if namespace_error is not None:
                return None, None, None, namespace_error
        return config, meta, marker, None

    async def _persist_archive_marker(self, space_id: str, meta: dict, marker: dict, *, previous) -> None:
        """Caller holds the existing space lifecycle lock; verify the pin before egress."""
        storage, meta_key = get_storage(), f"{space_id}/_meta.json"
        key = self._archive_binding_key(space_id, meta)
        latest = await storage.get_json(meta_key)
        if not latest or latest.get("created_at") != meta["created_at"] or (
            self._archive_parent_identity(latest.get("graph_memory")) != self._archive_parent_identity(meta["graph_memory"])
            or await storage.get_json(key) != previous
        ):
            raise ValueError("archive binding changed")
        # Push/disconnect rewrite metadata independently. They must never own
        # the archive pin, including while construction is still resumable.
        from ..auth.context import graph_caller, graph_session_caller
        if graph_session_caller() is not None and graph_session_caller().get('operation') == 'long_ontology_set':
            from ..auth.long_session import put_archive_marker
            await put_archive_marker(space_id, key, previous, marker)
        elif graph_caller() is not None and graph_caller().get('kind') == 'mid_capture':
            from .auth_capture import put_metadata
            await put_metadata(key, previous, marker)
        else:
            await _finish_local_mutation(_local_job_storage(space_id, storage).put_json(key, marker))
        self.invalidate_pinned_archive(space_id)
        observed = await storage.get_json(meta_key)
        if not observed or observed.get("created_at") != meta["created_at"] or (
            self._archive_parent_identity(observed.get("graph_memory")) != self._archive_parent_identity(meta["graph_memory"])
            or await storage.get_json(key) != marker
        ):
            raise ValueError("archive pin not verified")

    @staticmethod
    async def _archive_remote_memory(client, memory_id: str):
        result = await client.call_tool("memory_list", {})
        return GraphBridgeService._archive_remote_memory_result(result, memory_id)

    @staticmethod
    def _archive_remote_memory_result(result, memory_id: str):
        if not isinstance(result, dict) or result.get("status") != "ok" or (
            not isinstance(result.get("memories"), list)
        ):
            raise ValueError("archive listing unavailable")
        rows = [row for row in result["memories"] if isinstance(row, dict)
                and row.get("memory_id", row.get("id")) == memory_id]
        if not rows:
            return None
        if len(rows) != 1 or not isinstance(rows[0].get("created_at"), str) or not rows[0]["created_at"]:
            raise ValueError("archive incarnation unavailable")
        return rows[0]

    @staticmethod
    def _archive_frozen(remote: dict) -> bool:
        name = remote.get("ontology")
        return isinstance(name, str) and (re.fullmatch(r"auto_[0-9a-f]{16}", name) is not None
            or remote.get('ontology_setup_mode') == 'named')

    @staticmethod
    def _archive_destination_matches(marker: dict, remote: dict | None) -> bool:
        return remote is not None and marker.get("remote_created_at") == remote["created_at"] and (
            remote.get("ontology") == "general" or GraphBridgeService._archive_frozen(remote)
        )

    async def prepare_archive_ingest(self, space_id: str, *, preimage_id: str) -> dict:
        """Pin the first complete capture, then bootstrap its independent archive catalogue."""
        try:
            if not isinstance(preimage_id, str) or not preimage_id:
                return self._archive_error()
            _, err = await self._load_gm_config(space_id, provision=True)
            if err is not None:
                return err
            config, meta, marker, err = await self._archive_context(space_id)
            if err is not None:
                return err
            client = self._make_bound_client(config, timeout=60.0)
            memory_id = marker["memory_id"] if marker else self._archive_memory_id(space_id, meta)
            remote = await self._archive_remote_memory(client, memory_id)
            if marker is None:
                marker = {"memory_id": memory_id, "initial_preimage_id": preimage_id}
                if remote is not None:
                    # Loss or restoration of older local archive-binding state may remove the marker,
                    # while the deterministic namespace and its catalogue survive.
                    # Only an already frozen catalogue can be safely readopted;
                    # an unknown bootstrap must not acquire a new initial corpus.
                    if not self._archive_frozen(remote):
                        return self._archive_error()
                    marker["remote_created_at"] = remote["created_at"]
                await self._persist_archive_marker(space_id, meta, marker, previous=None)
            if remote is None:
                if marker.get("remote_created_at"):
                    return self._archive_error()
                if marker["initial_preimage_id"] != preimage_id:
                    return self._archive_error("initial_capture_pending")
                # The shell has no content. Only the complete initial batch may
                # replace this temporary default with the automatic catalogue.
                await _prove_local_job(space_id)  # #2913: an ``off`` job's epoch first.
                await client.call_tool("memory_create", {
                    "memory_id": marker["memory_id"], "name": f"MID archives — {space_id}",
                    "description": "Retained working-memory captures", "ontology": "general",
                })
                remote = await self._archive_remote_memory(client, marker["memory_id"])
                if remote is None:
                    return self._archive_error("archive_unavailable")
            if marker.get("remote_created_at") not in (None, remote["created_at"]):
                return self._archive_error()
            frozen = self._archive_frozen(remote)
            if not frozen and remote.get("ontology") != "general":
                return self._archive_error()
            if not marker.get("remote_created_at"):
                if frozen:
                    return self._archive_error()
                updated = {**marker, "remote_created_at": remote["created_at"]}
                await self._persist_archive_marker(space_id, meta, updated, previous=marker)
                marker = updated
            if not frozen and remote.get('ontology_setup_mode') != 'automatic' and marker["initial_preimage_id"] != preimage_id:
                return self._archive_error("initial_capture_pending")
            return {"status": "ok", "ontology_mode": "frozen" if frozen else "auto"}
        except Exception:
            return self._archive_error("archive_unavailable")

    async def _resolve_archive_destination(self, space_id: str, *, vault_status: bool = False):
        """Resolve only a previously pinned namespace; never recreate or retarget it."""
        try:
            if vault_status:
                context = await self._archive_context(space_id, vault_status=True)
            else:
                context = await self._archive_context(space_id)
            config, _, marker, err = context
            if err is not None:
                return None, None, None, err
            if marker is None:
                return None, None, None, {"status": "error", "reason": "archive_not_configured",
                                          "message": "No archive destination is configured."}
            client = self._make_bound_client(config, timeout=60.0)
            remote = await self._archive_remote_memory(client, marker["memory_id"])
            if not self._archive_destination_matches(marker, remote):
                return None, None, None, self._archive_error()
            return client, marker["memory_id"], remote, None
        except Exception:
            return None, None, None, self._archive_error("archive_unavailable")

    async def _resolve_archive_read_client_and_memory(self, space_id: str):
        """Read seam for common LONG retrieval, with the archive incarnation guard."""
        client, memory_id, _, err = await self._resolve_archive_destination(space_id)
        return client, memory_id, err

    async def archive_index_status(self, space_id: str) -> dict:
        """Read model provenance only from the owned, already pinned archive."""
        client, memory_id, err = await self._resolve_archive_read_client_and_memory(space_id)
        if err is not None:
            return err
        try:
            stats = await client.call_tool("memory_embedding_status", {"memory_id": memory_id})
            return self._archive_embedding_status(stats)
        except Exception:
            return self._archive_error("archive_unavailable")

    def _archive_embedding_status(self, stats):
        if not isinstance(stats, dict) or stats.get("status") != "ok":
            return self._archive_error("archive_unavailable")
        return {"status": "ok",
                "embedding_collection": _embedding_collection_view(stats.get("embedding_collection")),
                "embedding_identity": _embedding_identity_view(stats.get("embedding_identity"))}

    async def ingest_archive(self, space_id: str, *, documents: list[dict], automatic: bool,
                             _submission: Optional[dict] = None) -> dict:
        documents, refusal = _with_submission(documents, _submission)
        if refusal is not None:
            return refusal
        client, memory_id, remote, err = await self._resolve_archive_destination(space_id)
        if err is not None:
            return err
        if not automatic and not self._archive_frozen(remote) and remote.get('ontology_setup_mode') != 'automatic':
            return self._archive_error("initial_capture_pending")
        arguments = {"memory_id": memory_id, "documents": documents, "replace_existing": False}
        if automatic and remote.get('ontology_setup_mode') != 'automatic':
            arguments["ontology"] = "auto"
        try:
            return await client.call_tool("memory_ingest_batch_async", arguments)
        except Exception:
            return self._archive_error("archive_unavailable")

    async def archive_ingest_status(self, space_id: str, job_id: str) -> dict:
        client, memory_id, err = await self._resolve_archive_read_client_and_memory(space_id)
        if err is not None:
            return err
        try:
            return await client.call_tool("ingest_job_status", {"job_id": job_id, "expected_memory_id": memory_id})
        except Exception:
            return self._archive_error("archive_unavailable")

    async def get_archive_document(self, space_id: str, *, source_path: str) -> dict:
        client, memory_id, err = await self._resolve_archive_read_client_and_memory(space_id)
        if err is not None:
            return err
        try:
            result = await client.call_tool("document_get", {"memory_id": memory_id,
                "source_path": source_path, "include_content": False, "content_format": "text"})
            if not isinstance(result, dict) or result.get("status") != "ok":
                return result
            doc = result.get("document", {})
            return {"status": "ok", "space_id": space_id, "document": {
                **doc, "document_id": doc.get("document_id") or doc.get("id"),
                "sha256": doc.get("sha256") or doc.get("hash"),
            }}
        except Exception:
            return self._archive_error("archive_unavailable")

    async def ingest_async(
        self,
        space_id: str,
        *,
        documents: list[dict],
        options: Optional[dict] = None,
        _bank_projection: bool = False,
        _submission: Optional[dict] = None,
        requested_by: Optional[str] = None,
    ) -> dict:
        """Soumet un lot de documents pour ingestion asynchrone dans Graph Memory.

        Outil GM : ``memory_ingest_batch_async``. ``_submission`` is the closed
        provenance of a retained ``off`` capture (projector only); a request
        uses its own local caller (LOCAL-2 §7.5). ``requested_by`` (#3098) is
        the tool caller recorded on Core's operation row only; it is never
        sent to Graph Memory.
        """
        documents, refusal = _with_submission(documents, _submission)
        if refusal is not None:
            return refusal
        meta = await get_storage().get_json(f"{space_id}/_meta.json")
        if meta and meta.get("ontology_setup") is not None and isinstance(options, dict) and ("ontology" in options or "ontology_yaml" in options):
            # Ingest may repeat the space's automatic choice. Use that saved
            # choice; never treat this as permission to override its definition.
            if (managed_ingest_caller(space_id) is not None
                    and meta["ontology_setup"].get("mode") == "automatic"
                    and options.get("ontology") == "auto" and "ontology_yaml" not in options):
                options = {key: value for key, value in options.items() if key != "ontology"}
            else:
                return {"status": "error", "code": "ontology_locked", "message": "Ontology is fixed at space creation"}
        if meta and meta.get("ontology_setup") is not None and not _bank_projection and isinstance(documents, list):
            if any(isinstance(doc, dict) and isinstance(doc.get("source_path"), str)
                   and doc["source_path"].strip().lstrip("/").startswith(_BANK_PROJECTION_PREFIX)
                   for doc in documents):
                return {"status": "error", "message": "Source path is reserved for internal MID indexing"}
        from .analytics.activity import binding_for
        analytics_binding = binding_for(space_id)
        config, err = await self._load_gm_config(space_id, provision=True)
        if err is not None:
            return err

        guard = self._guard_url(config.url)
        if guard is not None:
            return guard

        replace_existing = False
        ontology = None
        if options is not None:
            if not isinstance(options, dict):
                return {
                    "status": "error",
                    "message": f"options must be a dict (got {type(options).__name__})",
                }
            if "replace_existing" in options:
                val = options["replace_existing"]
                if type(val) is not bool:
                    return {
                        "status": "error",
                        "message": f"options.replace_existing must be a boolean (got {type(val).__name__})",
                    }
                replace_existing = val
            if "ontology" in options:
                val = options["ontology"]
                if not isinstance(val, str) or not val.strip():
                    return {
                        "status": "error",
                        "message": "options.ontology must be a non-empty string",
                    }
                ontology = val
            elif "ontology_yaml" in options:
                val = options["ontology_yaml"]
                if not isinstance(val, str) or not val.strip():
                    return {
                        "status": "error",
                        "message": "options.ontology_yaml must be a non-empty string",
                    }
                ontology = val

        arguments: dict = {
            "memory_id": config.memory_id,
            "documents": documents,
            "replace_existing": replace_existing,
        }
        if ontology is not None:
            arguments["ontology"] = ontology

        from .analytics import records as analytics_records
        from .analytics.activity import submitted
        queued_at = analytics_records.utc_now()
        result = None
        try:
            gm = self._make_bound_client(config, timeout=60.0)
            result = await gm.call_tool("memory_ingest_batch_async", arguments)
            return result
        except ConnectionError as e:
            result = {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
            return result
        except Exception as e:
            result = {
                "status": "error",
                "message": f"memory_ingest_batch_async error: {e}",
            }
            return result
        finally:
            submitted(space_id, config, documents, result, queued_at=queued_at, binding=analytics_binding,
                      requested_by=requested_by)
            if type(result) is dict and result.get("status") != "error":
                # An accepted submission: one nudge after the job likely settled;
                # the settled state itself is confirmed by ingest_status/list.
                _long_changed(space_id, _INGEST_NUDGE_SECONDS)

    async def ingest_status(self, space_id: str, job_id: str) -> dict:
        """Consulte l'état d'avancement d'un job d'ingestion asynchrone.

        Outil GM : ``ingest_job_status``.
        """
        client, memory_id, err = await self._resolve_read_client_and_memory(space_id)
        if err is not None:
            return err

        try:
            reply = await client.call_tool(
                "ingest_job_status",
                {"job_id": job_id, "expected_memory_id": memory_id},
            )
            if _job_settled(reply):
                _long_changed(space_id)
            return reply
        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"ingest_job_status error: {e}",
            }

    async def ingest_list(
        self,
        space_id: str,
        *,
        batch_id: Optional[str] = None,
        status: Optional[str] = None,
        limit: int = 50,
        offset: int = 0,
        archive: bool = False,
    ) -> dict:
        """List asynchronous jobs in the primary or pinned MID archive memory.

        Read-only Graph tool: ``ingest_job_list``.
        """
        if archive:
            namespace_error = reserved_space_error(space_id)
            if namespace_error is not None:
                return namespace_error
            meta = await get_storage().get_json(f"{space_id}/_meta.json")
            if (isinstance(meta, dict) and meta.get("graph_memory") is None
                    and get_settings().long_embedded_url):
                return {"status": "error", "reason": "archive_not_configured",
                        "message": "No archive destination is configured."}
        resolver = (self._resolve_archive_read_client_and_memory if archive
                    else self._resolve_read_client_and_memory)
        client, memory_id, err = await resolver(space_id)
        if err is not None:
            return err

        arguments: dict = {
            "memory_id": memory_id,
            "limit": limit,
            "offset": offset,
        }
        if batch_id is not None:
            arguments["batch_id"] = batch_id
        if status is not None:
            arguments["status"] = status

        try:
            reply = await client.call_tool("ingest_job_list", arguments)
            if not archive and _job_settled(reply):
                _long_changed(space_id)  # the pinned MID archive is a separate memory
            return reply
        except ConnectionError as e:
            if archive:
                return self._archive_error("archive_unavailable")
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            if archive:
                return self._archive_error("archive_unavailable")
            return {
                "status": "error",
                "message": f"ingest_job_list error: {e}",
            }

    async def ingest_cancel(self, space_id: str, job_id: str) -> dict:
        """Demande l'annulation d'un job d'ingestion asynchrone.

        Outil GM : ``ingest_job_cancel``.
        """
        config, err = await self._load_gm_config(space_id)
        if err is not None:
            return err

        guard = self._guard_url(config.url)
        if guard is not None:
            return guard

        try:
            gm = self._make_bound_client(config, timeout=30.0)
            return await gm.call_tool(
                "ingest_job_cancel",
                {"job_id": job_id, "expected_memory_id": config.memory_id},
            )
        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"ingest_job_cancel error: {e}",
            }

    async def list_documents(
        self,
        space_id: str,
        *,
        limit: Optional[int] = None,
        offset: int = 0,
        status: Optional[str] = None,
        query: Optional[str] = None,
        origin: Optional[str] = None,
    ) -> dict:
        """Liste les documents indexés dans la Long Memory d'un espace.

        Outil GM : ``document_list``. Each row carries ``origin`` from the
        namespace that served it; ``origin`` filters to one namespace.
        """
        if origin not in (None, "document", "mid_archive"):
            return {"status": "error", "message": "origin must be 'document' or 'mid_archive'"}
        arguments: dict = {}
        if limit is not None:
            arguments["limit"] = limit
            arguments["offset"] = offset
        if status is not None:
            arguments["status"] = status
        if query is not None:
            arguments["query"] = query

        if origin == "mid_archive":
            return await self._list_archive_documents(space_id, arguments, limit=limit, offset=offset)

        client, memory_id, err = await self._resolve_read_client_and_memory(space_id)
        if err is not None:
            if err.get("code") == "long_not_bound":
                # No binding is not proof of an empty remote catalogue. Keep
                # this read effect-free and let the first ingestion bind LONG.
                return {"status": "not_configured", "code": "long_not_bound", "space_id": space_id,
                        "message": "LONG will connect automatically on the first ingestion. No catalogue has been inspected."}
            return err
        arguments["memory_id"] = memory_id

        try:
            res = await client.call_tool("document_list", arguments)
            if not isinstance(res, dict) or res.get("status") != "ok":
                return res

            raw_docs = [{**d, "_origin": "document"} for d in res.get("documents", []) if isinstance(d, dict)]
            total_count = res.get("total_count", len(raw_docs))
            try:
                archive, archive_id, err = (None, None, None) if origin == "document" else (
                    await self._optional_archive_reader(space_id))
                if err is not None:
                    res = self._archive_partial(res, err)
                elif archive is not None:
                    archive_args = {**arguments, "memory_id": archive_id}
                    if limit is not None:
                        archive_args["offset"] = max(0, offset - total_count)
                    other = await archive.call_tool("document_list", archive_args)
                    if not isinstance(other, dict) or other.get("status") != "ok":
                        res = self._archive_partial(res, other if isinstance(other, dict) else None)
                    else:
                        raw_docs = [{**d, "memory_id": memory_id} for d in raw_docs] + [
                            {**d, "memory_id": archive_id, "_origin": "mid_archive"}
                            for d in other["documents"] if isinstance(d, dict)]
                        if limit is not None:
                            raw_docs = raw_docs[:limit]
                        total_count += other.get("total_count", len(other["documents"]))
            except Exception:
                res = self._archive_partial(res)
            return self._document_page(space_id, raw_docs, total_count, res, limit=limit, offset=offset)
        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"document_list error: {e}",
            }

    async def _list_archive_documents(self, space_id: str, arguments: dict, *, limit, offset) -> dict:
        """List only the pinned archive; a failed archive read is never an empty page."""
        try:
            archive, archive_id, err = await self._optional_archive_reader(space_id)
            if err is not None:
                return err
            if archive is None:
                # No local pin: positively no archive namespace for this space.
                return await self._absent_archive_error(space_id) or self._document_page(
                    space_id, [], 0, {}, limit=limit, offset=offset)
            other = await archive.call_tool("document_list", {**arguments, "memory_id": archive_id})
            if not isinstance(other, dict) or other.get("status") != "ok" or (
                not isinstance(other.get("documents"), list)
            ):
                return self._archive_error("archive_unavailable")
            raw_docs = [{**d, "_origin": "mid_archive"} for d in other["documents"] if isinstance(d, dict)]
            return self._document_page(space_id, raw_docs, other.get("total_count", len(raw_docs)), other,
                                       limit=limit, offset=offset)
        except Exception:
            return self._archive_error("archive_unavailable")

    @staticmethod
    def _document_page(space_id: str, raw_docs: list, total_count, res: dict, *, limit, offset) -> dict:
        projected = [{
            **({"memory_id": d["memory_id"]} if "memory_id" in d else {}),
            "origin": d["_origin"],
            **_document_fields(d),
            **(_archive_capture_field(d) if d["_origin"] == "mid_archive" else {}),
        } for d in raw_docs]
        out = {
            "status": "ok",
            "space_id": space_id,
            "count": len(projected),
            "total_count": total_count,
            "documents": projected,
            **({"partial": True, "warnings": res["warnings"]} if res.get("partial") else {}),
        }
        if limit is not None:
            out["limit"] = limit
            out["offset"] = offset
        return out

    async def get_document(
        self,
        space_id: str,
        *,
        document_id: Optional[str] = None,
        source_path: Optional[str] = None,
        include_content: bool = False,
        content_format: str = "text",
        origin: Optional[str] = None,
    ) -> dict:
        """Récupère les détails d'un document indexé par document_id ou source_path.

        Outil GM : ``document_get``.
        """
        if origin not in (None, "document", "mid_archive"):
            return {"status": "error", "message": "origin must be 'document' or 'mid_archive'"}
        try:
            if origin == "mid_archive":
                client, memory_id, err = await self._optional_archive_reader(space_id)
                if err is None and client is None:
                    err = await self._absent_archive_error(space_id) or {"status": "not_found"}
            else:
                client, memory_id, err = await self._resolve_read_client_and_memory(space_id)
            if err is not None:
                return err

            arguments = {"memory_id": memory_id, "include_content": include_content, "content_format": content_format}
            if document_id is not None:
                arguments["document_id"] = document_id
            if source_path is not None:
                arguments["source_path"] = source_path
            res = await client.call_tool("document_get", arguments)
            target = document_id or source_path
            missing = isinstance(res, dict) and (res.get("status") == "not_found" or (
                res.get("status") == "error" and res.get("message") == f"Document '{target}' not found"))
            archive_id = memory_id if origin == "mid_archive" else None
            # The unscoped MCP contract still searches the pinned archive on a primary miss.
            if origin is None and missing:
                archive, archive_id, err = await self._optional_archive_reader(space_id)
                if err is not None:
                    return err
                if archive is not None:
                    res = await archive.call_tool("document_get", {**arguments, "memory_id": archive_id})
            if not isinstance(res, dict) or res.get("status") != "ok":
                return res

            raw_doc = res.get("document", {})
            doc_dict = {
                **({"memory_id": archive_id} if archive_id is not None and origin is None else {}),
                "origin": "mid_archive" if archive_id is not None else "document",
                **_document_fields(raw_doc),
                **(_archive_capture_field(raw_doc) if archive_id is not None else {}),
            }

            out = {
                "status": "ok",
                "space_id": space_id,
                "document": doc_dict,
            }

            # Projection des champs de contenu autorisés (top-level dans la réponse GM)
            content_val = res.get("content") if "content" in res else raw_doc.get("content")
            if content_val is not None:
                out["content"] = content_val
                doc_dict["content"] = content_val

            fmt_val = res.get("content_format") if "content_format" in res else raw_doc.get("content_format")
            if fmt_val is not None:
                out["content_format"] = fmt_val
                doc_dict["content_format"] = fmt_val

            b64_val = res.get("content_base64") if "content_base64" in res else raw_doc.get("content_base64")
            if b64_val is not None:
                out["content_base64"] = b64_val
                doc_dict["content_base64"] = b64_val

            note_val = res.get("content_note") if "content_note" in res else raw_doc.get("content_note")
            if note_val is not None:
                out["content_note"] = note_val
                doc_dict["content_note"] = note_val

            return out
        except ConnectionError as e:
            return {
                "status": "error",
                "message": f"Could not connect to Graph Memory: {e}",
            }
        except Exception as e:
            return {
                "status": "error",
                "message": f"document_get error: {e}",
            }


# ─────────────────────────────────────────────────────────────
# Singleton
# ─────────────────────────────────────────────────────────────

_graph_bridge: GraphBridgeService | None = None


def get_graph_bridge() -> GraphBridgeService:
    """Retourne le singleton GraphBridgeService."""
    global _graph_bridge
    if _graph_bridge is None:
        _graph_bridge = GraphBridgeService()
    return _graph_bridge


def _invalidate_space_archive_pin(key: str) -> None:
    suffix = '/_meta.json'
    if type(key) is str and key.endswith(suffix):
        space_id = key[:-len(suffix)]
        if space_id and _graph_bridge is not None:
            _graph_bridge.invalidate_pinned_archive(space_id)


from .storage import register_space_meta_write_listener as _register_space_meta_write_listener
_register_space_meta_write_listener(_invalidate_space_archive_pin)


SUBMISSION_METADATA_KEY = "hivemind_submission"
MODE_METADATA_KEY = "hivemind_mode"


def _with_submission(documents, submission):
    """LOCAL-2 (§4.4, §7.5): server-written provenance on every document sent to Graph.

    The key is reserved: a caller-supplied value is refused in both modes.
    Under ``off`` the submission is the request's local caller, or the retained
    capture's provenance for the projector; an ``off`` submission without
    either is refused. Graph gates a job carrying it on the mode epoch.
    Returns ``(documents, refusal)``.
    """
    from ..auth.context import get_local_caller
    from .local_mode import local_mode_active, capture_job_context

    if not isinstance(documents, list):
        return documents, None  # Existing validation reports the shape.
    if any(isinstance(doc, dict) and isinstance(doc.get("metadata"), dict)
           and any(key in doc["metadata"] for key in (SUBMISSION_METADATA_KEY, MODE_METADATA_KEY)) for doc in documents):
        return documents, {"status": "error", "code": "reserved_metadata",
                           "message": "metadata.hivemind_submission is written by the server"}
    caller = get_local_caller()
    if submission is None and caller is not None:
        submission = caller.submission()
    if submission is None:
        if local_mode_active():
            return documents, {"status": "error", "code": "local_caller_required",
                               "message": "Local mode submits LONG work only with its provenance"}
        if capture_job_context() is None:
            return documents, None
    projected = []
    for doc in documents:
        if not isinstance(doc, dict):
            projected.append(doc)
            continue
        metadata = doc.get("metadata")
        metadata = dict(metadata) if isinstance(metadata, dict) else {}
        if submission is not None:
            metadata[SUBMISSION_METADATA_KEY] = dict(submission)
        context = capture_job_context()
        if context is not None and submission is None:
            metadata[MODE_METADATA_KEY] = context
        projected.append({**doc, "metadata": metadata})
    return projected, None
