# -*- coding: utf-8 -*-
"""
P7-3 — auto-bind interne du runtime long embarqué (ADR-0019).

Drive le VRAI GraphBridgeService via le seam client (FakeGraphTransport) sur un
FakeStorage in-memory. Aucun réseau / S3 / Neo4j / Qdrant / LLM.

Couvre les invariants suivants :
- provision UNIQUEMENT au 1er long_push (status reste read-only, ne mute rien) ;
- token embarqué VIVANT jamais persisté (sentinel at-rest → backups bruts sûrs) ;
- binding EXPLICITE (embedded|explicit), jamais inféré depuis url/token ;
- garde SSRF sur CHAQUE URL résolue (embedded + explicite persisté) ;
- race memory_create "existe déjà" (dict d'erreur MCP) → succès ;
- fail-closed : health malformé / secret absent / URL embedded incohérente ;
- token interne enregistré read+write (jamais admin) via le store S3 (Model B).
"""

from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from typing import Any
from unittest.mock import patch

import pytest

from hivemind_inference.certification_budget import (
    PROTECTED_CERTIFICATION_GRAPH_HEALTH_TIMEOUT_SECONDS,
)
from live_mem.config import Settings
from live_mem.core.graph_bridge import (
    GraphBridgeService,
    _BINDING_EMBEDDED,
    _BINDING_EXPLICIT,
)
from live_mem.core.models import EMBEDDED_TOKEN_SENTINEL, INTERNAL_LONG_TOKEN_NAME
from live_mem.core.memory_id import derive_memory_id
from live_mem.core.tokens import TOKENS_KEY
from tests.fakes import FakeGraphTransport, validate_fake_graph_url

_SPACE = "space-a"
_META = f"{_SPACE}/_meta.json"
_EMBEDDED_URL = "http://graph-memory:8002"
_EMBEDDED_TOKEN = "tok-embedded-xyz"
_CERTIFICATION_ENV = (
    "HIVEMIND_CERTIFICATION_BUDGET_PATH",
    "HIVEMIND_CERTIFICATION_RUN_ID",
    "HIVEMIND_CERTIFICATION_SOURCE_SHA",
    "HIVEMIND_CERTIFICATION_PROFILE_ID",
)


class FakeStorage:
    """In-memory storage : get/put(_json) + list_and_get (bank) + list/copy (backup)."""

    def __init__(self, bank: dict[str, str] | None = None) -> None:
        self.objects: dict[str, str] = {}
        # bank : relpath -> content, exposés sous {space}/bank/<relpath>
        self._bank = bank or {}

    async def put(self, key: str, content: str, content_type: str = "text/plain") -> None:
        self.objects[key] = content

    async def put_json(self, key: str, data: dict[str, Any]) -> None:
        await self.put(key, json.dumps(data, indent=2, ensure_ascii=False))

    async def get(self, key: str):
        return self.objects.get(key)

    async def read_exact_bytes(self, key, *, max_bytes):
        raw = await self.get(key)
        if raw is None:
            return None
        data = raw.encode("utf8")
        if len(data) > max_bytes:
            raise ValueError("bounded read")
        return data

    async def get_json(self, key: str):
        raw = await self.get(key)
        return None if raw is None else json.loads(raw)

    async def list_and_get(self, prefix: str, exclude_keep: bool = True) -> list[dict]:
        out = []
        for rel, content in self._bank.items():
            out.append({"key": f"{_SPACE}/bank/{rel}", "content": content})
        return out

    def snapshot(self) -> dict[str, str]:
        return deepcopy(self.objects)

    def raw_meta(self) -> dict:
        return json.loads(self.objects[_META])


def _settings(**kw) -> Settings:
    base = dict(
        long_embedded_url=_EMBEDDED_URL,
        long_embedded_token=_EMBEDDED_TOKEN,
        long_embedded_token_file="/nonexistent/never-written",
    )
    base.update(kw)
    return Settings(**base)


def _bridge(**factory_kwargs):
    factory = FakeGraphTransport.factory(**factory_kwargs)
    return GraphBridgeService(
        client_factory=factory, url_validator=validate_fake_graph_url,
    ), factory


def _patches(storage: FakeStorage, settings: Settings):
    """Patch storage (bridge+tokens) + settings (bridge)."""
    return (
        patch("live_mem.core.graph_bridge.get_storage", return_value=storage),
        patch("live_mem.core.tokens.get_storage", return_value=storage),
        patch("live_mem.core.graph_bridge.get_settings", return_value=settings),
    )


def _space_meta() -> dict:
    return {"space_id": _SPACE, "version": 1}


def _record_long_notices(monkeypatch) -> list:
    """OP3: confirmed binding outcomes tell the operational observer (restored by monkeypatch)."""
    seen: list = []
    monkeypatch.setattr("live_mem.core.graph_bridge._long_listener",
                        lambda space, delay: seen.append((space, delay)))
    return seen


def _clear_certification_environment(monkeypatch) -> None:
    for name in _CERTIFICATION_ENV:
        monkeypatch.delenv(name, raising=False)


async def _run(coro, storage, settings):
    p1, p2, p3 = _patches(storage, settings)
    with p1, p2, p3:
        return await coro()


@pytest.mark.parametrize("marker", ["_meta.json", "_rules.md", "live/.keep", "bank/.keep", "_hivemind/node.json"])
async def test_embedded_namespace_collision_refuses_before_network_or_writes(marker):
    storage = FakeStorage(bank={"brief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    storage.objects[f"{derive_memory_id(_SPACE)}/{marker}"] = "foreign authority"
    before = storage.snapshot()
    bridge, factory = _bridge()
    result = await _run(lambda: bridge.push(_SPACE), storage, _settings())
    assert result["status"] == "error"
    assert result.get("recovery_required") is True
    assert storage.snapshot() == before
    assert factory.instances == []


async def test_bound_embedded_collision_refuses_document_read():
    storage = FakeStorage()
    storage.objects[_META] = json.dumps({**_space_meta(), "graph_memory": {
        "url": _EMBEDDED_URL, "token": EMBEDDED_TOKEN_SENTINEL,
        "memory_id": derive_memory_id(_SPACE), "binding": _BINDING_EMBEDDED,
    }})
    storage.objects[f"{derive_memory_id(_SPACE)}/_meta.json"] = "null"
    bridge, factory = _bridge()
    result = await _run(lambda: bridge.get_document(_SPACE, document_id="doc-1"), storage, _settings())
    assert result["status"] == "error"
    assert result.get("recovery_required") is True
    assert factory.instances == []


async def test_embedded_namespace_probe_unavailable_fails_closed(monkeypatch):
    storage = FakeStorage(bank={"brief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    original_get = storage.get

    async def failed_get(key):
        if key == f"{derive_memory_id(_SPACE)}/_meta.json":
            raise PermissionError("storage access denied")
        return await original_get(key)

    monkeypatch.setattr(storage, "get", failed_get)
    before = storage.snapshot()
    bridge, factory = _bridge()
    result = await _run(lambda: bridge.push(_SPACE), storage, _settings())
    assert result["status"] == "error" and result.get("recovery_required") is True
    assert storage.snapshot() == before
    assert factory.instances == []


async def test_explicit_binding_to_embedded_prefix_has_same_ownership_guard():
    storage = FakeStorage()
    storage.objects[_META] = json.dumps(_space_meta())
    storage.objects["other-space/_rules.md"] = "authoritative rules"
    bridge, factory = _bridge()
    result = await _run(lambda: bridge.connect(
        _SPACE, _EMBEDDED_URL, "operator-token", "other-space"
    ), storage, _settings())
    assert result["status"] == "error" and result.get("recovery_required") is True
    assert factory.instances == []


_UNBOUND_EMBEDDED_MESSAGE = (
    f"Space '{_SPACE}' is not connected to Graph Memory. The embedded long runtime "
    "is configured; the first long_push or ingestion creates the binding automatically."
)
_UNBOUND_WITHOUT_RUNTIME_MESSAGE = (
    f"Space '{_SPACE}' is not connected to Graph Memory. Use graph_connect first."
)


@pytest.mark.parametrize("embedded", [True, False], ids=["embedded", "no-runtime"])
@pytest.mark.parametrize("operation", ["document", "documents", "jobs", "job", "query"])
async def test_unbound_memory_scoped_reads_never_use_raw_space_id(operation, embedded):
    storage = FakeStorage()
    storage.objects[_META] = json.dumps(_space_meta())
    bridge, factory = _bridge()
    calls = {
        "document": lambda: bridge.get_document(_SPACE, document_id="d"),
        "documents": lambda: bridge.list_documents(_SPACE),
        "jobs": lambda: bridge.ingest_list(_SPACE),
        "job": lambda: bridge.ingest_status(_SPACE, "j"),
        "query": lambda: bridge.query(_SPACE, "test"),
    }
    settings = _settings() if embedded else _settings(long_embedded_url="")
    before = storage.snapshot()
    result = await _run(calls[operation], storage, settings)
    if not embedded:
        # #3096: without an embedded runtime the historical answer is unchanged.
        assert result == {"status": "error", "message": _UNBOUND_WITHOUT_RUNTIME_MESSAGE}
    elif operation == 'documents':
        assert result['status'] == 'not_configured'
        assert result['code'] == 'long_not_bound'
        assert not {'documents', 'count', 'total_count'} & result.keys()
        assert 'graph_connect' not in result['message']
    else:
        # #3096: every read sharing the resolver gives the same actionable
        # message, which keeps the words _resolve_read_client matches on.
        assert result["status"] == "error"
        assert result['code'] == 'long_not_bound'
        assert "not connected" in result["message"]
        assert 'graph_connect' not in result['message']
        assert result['message'] == _UNBOUND_EMBEDDED_MESSAGE
    assert factory.instances == []
    assert storage.snapshot() == before


async def test_unbound_global_ontology_catalog_still_works_without_memory_scope():
    storage = FakeStorage()
    storage.objects[_META] = json.dumps(_space_meta())
    bridge, factory = _bridge(responses={"ontology_list": {"status": "ok", "ontologies": []}})
    result = await _run(lambda: bridge.list_ontologies(_SPACE), storage, _settings())
    assert result["status"] == "ok"
    assert [call for inst in factory.instances for call in inst.args_for("ontology_list")] == [{}]


# ─────────────────────────────────────────────────────────────
# status : READ-ONLY — ne provisionne jamais, ne mute rien
# ─────────────────────────────────────────────────────────────


async def test_status_unbound_reports_embedded_without_write_or_network() -> None:
    storage = FakeStorage()
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge()

    res = await _run(lambda: bridge.status(_SPACE), storage, settings)

    assert res["connected"] is False
    assert res.get("bound") is False
    assert res.get("embedded") is True
    # AUCUN client construit (aucun réseau), AUCUNE écriture (pas de bloc, pas de token).
    assert factory.instances == []
    assert "graph_memory" not in storage.raw_meta()
    assert TOKENS_KEY not in storage.objects


# ─────────────────────────────────────────────────────────────
# push : auto-bind au 1er write
# ─────────────────────────────────────────────────────────────


async def test_first_push_provisions_embedded_bind(monkeypatch) -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge()
    notices = _record_long_notices(monkeypatch)

    res = await _run(lambda: bridge.push(_SPACE), storage, settings)
    assert res["status"] == "ok"
    assert notices and {space for space, _ in notices} == {_SPACE}  # auto-bind and push, once confirmed

    block = storage.raw_meta()["graph_memory"]
    assert block["binding"] == _BINDING_EMBEDDED
    assert block["url"] == _EMBEDDED_URL
    assert block["memory_id"] == derive_memory_id(_SPACE)
    # memory_create appelé avec le memory_id dérivé.
    created = [c for inst in factory.instances for c in inst.args_for("memory_create")]
    assert any(a.get("memory_id") == derive_memory_id(_SPACE) for a in created)


async def test_ordinary_autobind_preserves_historical_client_construction(
    monkeypatch,
) -> None:
    _clear_certification_environment(monkeypatch)
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    backing_factory = FakeGraphTransport.factory()
    constructor_kwargs: list[dict[str, Any]] = []

    def factory(url: str, token: str, **kwargs: Any):
        constructor_kwargs.append(dict(kwargs))
        return backing_factory(url, token, **kwargs)

    bridge = GraphBridgeService(client_factory=factory)
    result = await _run(lambda: bridge.push(_SPACE), storage, settings)

    assert result["status"] == "ok"
    assert constructor_kwargs[0] == {}
    assert backing_factory.instances[0].timeout == 120.0
    assert backing_factory.instances[0].tool_names()[0] == "system_health"


async def test_strict_certification_autobind_uses_reviewed_health_timeout_and_fails_closed(
    monkeypatch,
) -> None:
    _clear_certification_environment(monkeypatch)
    for name, value in zip(
        _CERTIFICATION_ENV,
        (
            "/run/hivemind-provider-certification/budget.sqlite3",
            "12345.1",
            "a" * 40,
            "cloud-temple-reference",
        ),
        strict=True,
    ):
        monkeypatch.setenv(name, value)
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    backing_factory = FakeGraphTransport.factory(
        responses={"system_health": {"status": "error"}}
    )
    constructor_kwargs: list[dict[str, Any]] = []

    def factory(url: str, token: str, **kwargs: Any):
        constructor_kwargs.append(dict(kwargs))
        return backing_factory(url, token, **kwargs)

    bridge = GraphBridgeService(client_factory=factory)
    result = await _run(lambda: bridge.push(_SPACE), storage, settings)

    assert PROTECTED_CERTIFICATION_GRAPH_HEALTH_TIMEOUT_SECONDS == 180.0
    assert result["status"] == "error"
    assert result["connected"] is False
    assert constructor_kwargs == [
        {"timeout": PROTECTED_CERTIFICATION_GRAPH_HEALTH_TIMEOUT_SECONDS}
    ]
    assert backing_factory.instances[0].timeout == 180.0
    assert backing_factory.instances[0].tool_names() == ["system_health"]
    assert "graph_memory" not in storage.raw_meta()


async def test_partial_strict_certification_environment_refuses_before_graph_health(
    monkeypatch,
) -> None:
    _clear_certification_environment(monkeypatch)
    monkeypatch.setenv(
        "HIVEMIND_CERTIFICATION_BUDGET_PATH",
        "/run/hivemind-provider-certification/budget.sqlite3",
    )
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge()

    result = await _run(lambda: bridge.push(_SPACE), storage, settings)

    assert result["status"] == "error"
    assert result["connected"] is False
    assert factory.instances == []
    assert "graph_memory" not in storage.raw_meta()


async def test_autobind_persists_sentinel_not_literal_token() -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, _ = _bridge()

    await _run(lambda: bridge.push(_SPACE), storage, settings)

    # Le token VIVANT n'apparaît NULLE PART dans le _meta.json au repos
    # (donc jamais copié tel quel dans un backup brut de _meta.json).
    raw = storage.objects[_META]
    assert _EMBEDDED_TOKEN not in raw
    assert storage.raw_meta()["graph_memory"]["token"] == EMBEDDED_TOKEN_SENTINEL


async def test_second_push_keeps_sentinel_and_no_recreate() -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge()

    await _run(lambda: bridge.push(_SPACE), storage, settings)
    await _run(lambda: bridge.push(_SPACE), storage, settings)

    assert _EMBEDDED_TOKEN not in storage.objects[_META]
    assert storage.raw_meta()["graph_memory"]["token"] == EMBEDDED_TOKEN_SENTINEL
    # memory_create appelé UNE seule fois au total (idempotent : le 2e push voit
    # le binding persisté et ne re-crée pas).
    total_creates = sum(len(inst.args_for("memory_create")) for inst in factory.instances)
    assert total_creates == 1


async def test_push_then_status_reports_connected() -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, _ = _bridge()

    await _run(lambda: bridge.push(_SPACE), storage, settings)
    res = await _run(lambda: bridge.status(_SPACE), storage, settings)
    assert res["connected"] is True
    assert res["config"]["memory_id"] == derive_memory_id(_SPACE)
    # status ne fuit jamais le token.
    assert EMBEDDED_TOKEN_SENTINEL not in json.dumps(res)
    assert _EMBEDDED_TOKEN not in json.dumps(res)


# ─────────────────────────────────────────────────────────────
# maintenance : override legacy -> runtime embedded, sans push
# ─────────────────────────────────────────────────────────────


async def test_use_embedded_replaces_legacy_override_without_ingestion_or_delete(monkeypatch) -> None:
    storage = FakeStorage()
    meta = _space_meta()
    meta["description"] = "preserve me"
    meta["graph_memory"] = {
        "binding": _BINDING_EXPLICIT,
        "url": "https://legacy-gm.example.com",
        "token": "legacy-secret-must-not-leak",
        "memory_id": "legacy-memory",
        "ontology": "general",
        "push_count": 3,
    }
    storage.objects[_META] = json.dumps(meta)
    settings = _settings()
    bridge, factory = _bridge()
    notices = _record_long_notices(monkeypatch)

    res = await _run(
        lambda: bridge.disconnect(_SPACE, use_embedded=True), storage, settings
    )

    assert res["status"] == "connected"
    assert notices == [(_SPACE, 0.0)]  # the replaced binding is told once, after its persistence
    assert res["binding"] == _BINDING_EMBEDDED
    assert res["previous_graph_memory"] == {
        "binding": _BINDING_EXPLICIT,
        "url": "https://legacy-gm.example.com",
        "memory_id": "legacy-memory",
        "push_count": 3,
    }
    assert "legacy-secret-must-not-leak" not in json.dumps(res)

    persisted = storage.raw_meta()
    assert persisted["description"] == "preserve me"
    assert persisted["graph_memory"] == {
        "binding": _BINDING_EMBEDDED,
        "url": _EMBEDDED_URL,
        "token": EMBEDDED_TOKEN_SENTINEL,
        "memory_id": derive_memory_id(_SPACE),
        "ontology": "general",
    }
    assert "legacy-secret-must-not-leak" not in storage.objects[_META]

    names = [name for inst in factory.instances for name in inst.tool_names()]
    assert names == ["system_health", "memory_list", "memory_create"]
    assert "memory_ingest" not in names
    assert "document_delete" not in names
    assert "memory_delete" not in names


async def test_use_embedded_failure_preserves_legacy_binding_byte_for_byte(monkeypatch) -> None:
    storage = FakeStorage()
    meta = _space_meta()
    meta["graph_memory"] = {
        "binding": _BINDING_EXPLICIT,
        "url": "https://legacy-gm.example.com",
        "token": "legacy-secret",
        "memory_id": "legacy-memory",
        "ontology": "general",
        "push_count": 7,
    }
    storage.objects[_META] = json.dumps(meta, sort_keys=True)
    before = storage.objects[_META]
    settings = _settings()
    bridge, factory = _bridge(
        responses={"system_health": {"status": "error", "message": "down"}}
    )
    notices = _record_long_notices(monkeypatch)

    res = await _run(
        lambda: bridge.disconnect(_SPACE, use_embedded=True), storage, settings
    )

    assert res["status"] == "error"
    assert notices == []  # an unconfirmed outcome is never announced
    assert res["previous_binding_preserved"] is True
    assert storage.objects[_META] == before
    assert "legacy-secret" not in json.dumps(res)
    names = [name for inst in factory.instances for name in inst.tool_names()]
    assert names == ["system_health"]


async def test_use_embedded_refuses_to_overwrite_concurrent_binding_change() -> None:
    class DriftingStorage(FakeStorage):
        def __init__(self) -> None:
            super().__init__()
            self.meta_reads = 0

        async def get_json(self, key: str):
            data = await super().get_json(key)
            if key == _META:
                self.meta_reads += 1
                if self.meta_reads == 2 and isinstance(data, dict):
                    data["graph_memory"] = {
                        "binding": _BINDING_EXPLICIT,
                        "url": "https://concurrent.example.com",
                        "token": "concurrent-secret",
                        "memory_id": "concurrent-memory",
                    }
                    self.objects[_META] = json.dumps(data)
            return data

    storage = DriftingStorage()
    meta = _space_meta()
    meta["graph_memory"] = {
        "binding": _BINDING_EXPLICIT,
        "url": "https://legacy-gm.example.com",
        "token": "legacy-secret",
        "memory_id": "legacy-memory",
    }
    storage.objects[_META] = json.dumps(meta)
    settings = _settings()
    bridge, _ = _bridge()

    res = await _run(
        lambda: bridge.disconnect(_SPACE, use_embedded=True), storage, settings
    )

    assert res["status"] == "error"
    assert "changed" in res["message"]
    assert storage.raw_meta()["graph_memory"]["memory_id"] == "concurrent-memory"


# ─────────────────────────────────────────────────────────────
# fail-closed
# ─────────────────────────────────────────────────────────────


async def test_missing_embedded_service_fail_closed_no_write() -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge(responses={"system_health": {"status": "error"}})

    res = await _run(lambda: bridge.push(_SPACE), storage, settings)
    assert res["connected"] is False
    # Aucun bloc "bound" persisté.
    assert "graph_memory" not in storage.raw_meta()


async def test_malformed_health_fail_closed() -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    # Réponse sans clé "status" → NE DOIT PAS être traitée comme healthy.
    bridge, _ = _bridge(responses={"system_health": {"weird": "shape"}})

    res = await _run(lambda: bridge.push(_SPACE), storage, settings)
    assert res.get("connected") is False
    assert "graph_memory" not in storage.raw_meta()


@pytest.mark.parametrize('journey', ['read', 'browser_bound', 'browser_unbound'])
async def test_empty_env_token_read_path_fail_closed(journey, monkeypatch) -> None:
    # Bloc embedded restauré, mais aucun secret résolvable (env vide + fichier
    # inexistant) sur le chemin LECTURE (status) → fail-closed, aucun client.
    storage = FakeStorage()
    meta = _space_meta()
    meta["graph_memory"] = {
        "binding": _BINDING_EMBEDDED,
        "url": _EMBEDDED_URL,
        "token": EMBEDDED_TOKEN_SENTINEL,
        "memory_id": derive_memory_id(_SPACE),
        "ontology": "general",
    }
    storage.objects[_META] = json.dumps(meta)
    if journey == 'browser_unbound':
        storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings(long_embedded_token="")  # pas de secret résolvable
    bridge, factory = _bridge()

    def unavailable_secret(settings, *, generate=True):
        assert generate is False, 'Browser authority must never generate a transport secret'
        return None

    monkeypatch.setattr('live_mem.core.graph_bridge.resolve_embedded_token', unavailable_secret)
    from live_mem.auth.context import graph_session_caller_scope
    caller = None if journey == 'read' else {
        'operation': 'long_ingest_async', 'space_id': _SPACE, 'level': 'write',
    }
    from contextlib import nullcontext
    with graph_session_caller_scope(caller) if caller else nullcontext():
        if journey == 'read':
            res = await _run(lambda: bridge.status(_SPACE), storage, settings)
        else:
            _, _, res = await _run(lambda: bridge._resolve_or_embedded(_SPACE, provision=True), storage, settings)
    assert res.get("connected") is False
    assert factory.instances == []  # jamais de client avec token=""


async def test_embedded_marker_url_mismatch_fail_closed() -> None:
    # binding=embedded mais URL persistée != URL embarquée → ne JAMAIS injecter
    # le token embarqué vers une URL non-embarquée (anti-leak).
    storage = FakeStorage()
    meta = _space_meta()
    meta["graph_memory"] = {
        "binding": _BINDING_EMBEDDED,
        "url": "http://evil.example.com:9999",
        "token": EMBEDDED_TOKEN_SENTINEL,
        "memory_id": derive_memory_id(_SPACE),
        "ontology": "general",
    }
    storage.objects[_META] = json.dumps(meta)
    settings = _settings()
    bridge, factory = _bridge()

    res = await _run(lambda: bridge.status(_SPACE), storage, settings)
    assert res["status"] == "error"
    assert factory.instances == []


# ─────────────────────────────────────────────────────────────
# Race: memory_create returns an "already exists" MCP error dictionary.
# ─────────────────────────────────────────────────────────────


async def test_memory_create_exists_errordict_converges() -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    mid = derive_memory_id(_SPACE)
    # First memory_list is empty, create reports "already exists", and the
    # follow-up memory_list finds the converged memory.
    responses = {
        "memory_list": [
            {"status": "ok", "memories": []},
            {"status": "ok", "memories": [{"memory_id": mid}]},
        ],
        "memory_create": {"status": "error", "message": f"Memory '{mid}' already exists"},
    }
    bridge, _ = _bridge(responses=responses)

    res = await _run(lambda: bridge.push(_SPACE), storage, settings)
    assert res["status"] == "ok"
    assert storage.raw_meta()["graph_memory"]["memory_id"] == mid


# ─────────────────────────────────────────────────────────────
# token interne : enregistré scopé read+write (Model B), jamais admin
# ─────────────────────────────────────────────────────────────


async def test_internal_token_registered_scoped_readwrite() -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, _ = _bridge()

    await _run(lambda: bridge.push(_SPACE), storage, settings)

    store = json.loads(storage.objects[TOKENS_KEY])
    internal = [t for t in store["tokens"] if t["name"] == INTERNAL_LONG_TOKEN_NAME]
    assert len(internal) == 1
    entry = internal[0]
    assert entry["hash"] == "sha256:" + hashlib.sha256(_EMBEDDED_TOKEN.encode()).hexdigest()
    assert set(entry["permissions"]) == {"read", "write"}
    assert "admin" not in entry["permissions"]
    assert entry["revoked"] is False


async def test_provision_registers_token_before_any_gm_call() -> None:
    # Ordre : l'enregistrement du token PRÉCÈDE tout appel GM
    # authentifié. Preuve : si register échoue, AUCUN client GM n'est construit
    # et AUCUN bloc "bound" n'est persisté (fail-closed avant contact GM).
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge()

    class _FailingTokens:
        async def register_internal_long_token(self, *a, **k):
            return {"status": "error", "message": "boom"}

    p1, p2, p3 = _patches(storage, settings)
    with p1, p2, p3, patch(
        "live_mem.core.tokens.get_token_service", return_value=_FailingTokens()
    ):
        res = await bridge.push(_SPACE)

    assert res.get("connected") is False
    assert factory.instances == []  # aucun client GM construit → register d'abord
    assert "graph_memory" not in storage.raw_meta()  # aucun bloc bound persisté


async def test_provision_rejects_inactive_exact_internal_token() -> None:
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge()

    class _InactiveTokens:
        async def register_internal_long_token(self, *a, **k):
            return {
                "status": "ok",
                "registered": False,
                "current_active": False,
                "rotated_out": 0,
            }

    p1, p2, p3 = _patches(storage, settings)
    with p1, p2, p3, patch(
        "live_mem.core.tokens.get_token_service", return_value=_InactiveTokens()
    ):
        res = await bridge.push(_SPACE)

    assert res.get("connected") is False
    assert "inactive" in res.get("message", "")
    assert factory.instances == []
    assert "graph_memory" not in storage.raw_meta()


async def test_status_does_not_register_token() -> None:
    # status (read) ne provisionne pas → aucun token interne enregistré.
    storage = FakeStorage()
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, _ = _bridge()

    await _run(lambda: bridge.status(_SPACE), storage, settings)
    assert TOKENS_KEY not in storage.objects


# ─────────────────────────────────────────────────────────────
# override explicite + SSRF
# ─────────────────────────────────────────────────────────────


async def test_explicit_connect_marks_explicit_and_overrides_embedded(monkeypatch) -> None:
    storage = FakeStorage()
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, _ = _bridge()
    notices = _record_long_notices(monkeypatch)

    with patch(
        "live_mem.core.url_guard._resolve_bounded",
        side_effect=AssertionError("fake transport must not resolve DNS"),
    ):
        await _run(
            lambda: bridge.connect(
                _SPACE, url="https://gm.example.com", token="op-token", memory_id="op-mem"
            ),
            storage,
            settings,
        )
        assert notices == [(_SPACE, 0.0)]
        block = storage.raw_meta()["graph_memory"]
        assert block["binding"] == _BINDING_EXPLICIT
        assert block["token"] == "op-token"  # token opérateur conservé (masqué à l'egress)
        assert block["url"] == "https://gm.example.com"

        res = await _run(lambda: bridge.status(_SPACE), storage, settings)
    assert res["config"]["url"] == "https://gm.example.com"
    assert res["config"]["memory_id"] == "op-mem"


async def test_connect_rejects_token_equal_to_sentinel() -> None:
    storage = FakeStorage()
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge()

    res = await _run(
        lambda: bridge.connect(
            _SPACE, url="https://ops.example.com", token=EMBEDDED_TOKEN_SENTINEL, memory_id="m"
        ),
        storage,
        settings,
    )
    assert res["status"] == "error"
    assert factory.instances == []
    assert "graph_memory" not in storage.raw_meta()


async def test_resolver_guards_persisted_explicit_ssrf_url_on_status() -> None:
    # Un bloc explicite persisté avec une URL RFC-1918 doit être refusé AVANT
    # toute construction de client (push ET status), pas seulement à connect.
    storage = FakeStorage(bank={"projectbrief.md": "hello"})
    meta = _space_meta()
    meta["graph_memory"] = {
        "binding": _BINDING_EXPLICIT,
        "url": "http://169.254.169.254",
        "token": "op-token",
        "memory_id": "op-mem",
        "ontology": "general",
    }
    storage.objects[_META] = json.dumps(meta)
    settings = _settings()

    bridge, factory = _bridge()
    res = await _run(lambda: bridge.status(_SPACE), storage, settings)
    assert res["status"] == "error"
    assert factory.instances == []

    bridge2, factory2 = _bridge()
    res2 = await _run(lambda: bridge2.push(_SPACE), storage, settings)
    assert res2["status"] == "error"
    assert factory2.instances == []


async def test_connect_explicit_loopback_ssrf_refused() -> None:
    storage = FakeStorage()
    storage.objects[_META] = json.dumps(_space_meta())
    settings = _settings()
    bridge, factory = _bridge()

    res = await _run(
        lambda: bridge.connect(
            _SPACE, url="http://127.0.0.1:8002", token="op-token", memory_id="m"
        ),
        storage,
        settings,
    )
    assert res["status"] == "error"
    assert factory.instances == []


async def test_embedded_binding_is_observed_in_the_background_without_provisioning_or_writes() -> None:
    """OP3 (#1489): the dominant production binding kind, read with the live embedded token."""
    memory = derive_memory_id(_SPACE)
    storage = FakeStorage()
    storage.objects[_META] = json.dumps({**_space_meta(), "graph_memory": {
        "url": _EMBEDDED_URL, "token": EMBEDDED_TOKEN_SENTINEL, "memory_id": memory, "binding": _BINDING_EMBEDDED}})
    bridge, factory = _bridge(responses={
        "memory_list": {"status": "ok", "memories": [{"id": memory}]},
        "memory_stats": {"status": "ok", "document_count": 4}})
    before = storage.snapshot()
    readings = await _run(lambda: bridge.observe_long([_SPACE]), storage, _settings())
    reading = readings[_SPACE]
    assert (reading.state, reading.documents) == ("known", 4)
    assert len(factory.instances) == 1 and factory.instances[0].token == _EMBEDDED_TOKEN   # the live token, resolved at read
    assert factory.instances[0].tool_names() == ["memory_list", "memory_stats"]
    assert storage.snapshot() == before                          # never provisions, never writes
    assert _EMBEDDED_TOKEN not in repr(reading) and EMBEDDED_TOKEN_SENTINEL not in repr(reading)
