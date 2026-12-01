"""LONG contract gaps the Portal surfaces (#605).

Effective ontology through ``ontology_get(scope=...)``, explicit document
origin on ``long_document_list`` / ``long_document_get`` with a server-side
origin filter, and the ``long_ingest_cancel`` write contract. Memory IDs stay
server-resolved; LONG stays derived and non-authoritative.
"""
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from live_mem.auth.context import current_token_info
from live_mem.core.engines import get_engine_registry
from live_mem.core.graph_bridge import GraphBridgeService
from live_mem.tools import call_tool_direct
from live_mem.tools.exposure import TOOL_EXPOSURES
from tests.fakes import GraphLongFakeStorage
from tests.fakes.neo4j_fakes import bind_fake_neo4j
from tests.test_mid_archive_bridge import archive_case  # noqa: F401
from tests.test_mid_archive_retrieval import retrieval_case  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
AUTO_YAML = "name: auto_feedfacefeedface\nversion: '1.0'\nentity_types:\n- name: Thing\nrelation_types:\n- name: RELATES\n"
AUTO_LABEL = "auto_" + hashlib.sha256(AUTO_YAML.encode()).hexdigest()[:16]


def _token(perms=None, spaces=None):
    return {"client_name": "reader", "token_hash": "sha256:reader",
            "permissions": perms or ["read"], "allowed_resources": spaces or ["space-a"]}


@pytest.fixture
def as_token():
    tokens = []

    def bind(**kwargs):
        tokens.append(current_token_info.set(_token(**kwargs)))
    yield bind
    for token in reversed(tokens):
        try:
            current_token_info.reset(token)
        except ValueError:
            pass  # set inside the async test's own context, already discarded


# ─────────────────────────────────────────────────────────────
# Document origin
# ─────────────────────────────────────────────────────────────

def _archive_calls(c):
    return [args for name, args in c.read_calls if name == "document_list" and args["memory_id"] == c.archive_id]


def _document_calls(c):
    return [args for name, args in c.read_calls if name == "document_list" and args["memory_id"] == "documentary"]


async def test_merged_listing_reports_server_known_origin_per_row(retrieval_case):
    c = retrieval_case
    result = await c.engine.list_documents("space-a", limit=2, offset=2)
    assert [(d["document_id"], d["origin"]) for d in result["documents"]] == [
        ("doc-2", "document"), ("archive-0", "mid_archive")]
    # Compatibility: the merged view keeps its existing namespace field.
    assert [d["memory_id"] for d in result["documents"]] == ["documentary", c.archive_id]


async def test_origin_document_filter_never_reads_the_archive(retrieval_case):
    c = retrieval_case
    result = await c.engine.list_documents("space-a", limit=10, offset=0, origin="document")
    assert result["status"] == "ok" and result["total_count"] == 3
    assert {d["origin"] for d in result["documents"]} == {"document"}
    assert "partial" not in result and all("memory_id" not in d for d in result["documents"])
    assert _archive_calls(c) == []


@pytest.mark.parametrize("offset,expected", [(0, ["archive-0", "archive-1"]), (2, ["archive-2"]), (3, [])])
async def test_origin_mid_archive_filter_pages_only_the_archive(retrieval_case, offset, expected):
    c = retrieval_case
    result = await c.engine.list_documents("space-a", limit=2, offset=offset, origin="mid_archive")
    assert result["status"] == "ok" and result["total_count"] == 3
    assert [d["document_id"] for d in result["documents"]] == expected
    assert {d["origin"] for d in result["documents"]} <= {"mid_archive"}
    assert all("memory_id" not in d for d in result["documents"])
    assert _document_calls(c) == []
    assert _archive_calls(c) == [{"memory_id": c.archive_id, "limit": 2, "offset": offset}]


@pytest.mark.parametrize("transport_error", [False, True])
async def test_origin_mid_archive_failure_is_an_error_never_an_empty_page(retrieval_case, transport_error):
    c = retrieval_case
    c.error = ConnectionError("unreachable") if transport_error else {"status": "error", "message": "boom mid_x"}
    result = await c.engine.list_documents("space-a", origin="mid_archive")
    assert result["status"] == "error" and result["reason"] == "archive_unavailable"
    assert "documents" not in result and "mid_" not in result["message"]


async def test_origin_mid_archive_changed_incarnation_is_refused_before_listing(retrieval_case):
    c = retrieval_case
    c.remote[c.archive_id]["created_at"] = "2026-10-01T00:00:00.123456"
    result = await c.engine.list_documents("space-a", origin="mid_archive")
    assert result["status"] == "error" and result["reason"] == "archive_destination_changed"
    assert _archive_calls(c) == []


async def test_origin_mid_archive_without_a_pin_is_a_positive_empty_page(archive_case):
    c = archive_case
    result = await c.engine.list_documents("space-a", limit=5, origin="mid_archive")
    assert result == {"status": "ok", "space_id": "space-a", "count": 0, "total_count": 0,
                      "documents": [], "limit": 5, "offset": 0}
    assert not [name for name, _ in c.calls if name == "document_list"]


async def _drop_meta_field(c, field):
    meta = await c.storage.get_json("space-a/_meta.json")
    del meta[field]
    await c.storage.put_json("space-a/_meta.json", meta)


# R1-F1: a pinned archive whose binding metadata can no longer derive the pin
# is unverifiable, never a confirmed absence.
@pytest.mark.parametrize("field", ["created_at", "graph_memory"])
@pytest.mark.parametrize("read", ["list", "ontology"])
async def test_archive_only_reads_never_report_absence_for_an_unresolvable_pin(retrieval_case, monkeypatch, field, read):
    c = retrieval_case
    monkeypatch.setenv("LONG_EMBEDDED_URL", "https://embedded.example.test/mcp")
    await _drop_meta_field(c, field)
    c.read_calls.clear()
    if read == "list":
        result = await c.engine.list_documents("space-a", origin="mid_archive")
        assert "documents" not in result
    else:
        result = await c.engine.get_effective_ontology("space-a", "mid_archive")
        assert not {"content", "usage", "can_change", "selection_etag"} & result.keys()
        assert result.get("reason") != "archive_not_configured"
    assert result["status"] in ("error", "not_found")
    assert c.read_calls == []


@pytest.mark.parametrize("fault", ["missing_binding", "changed_binding", "pin_inventory"])
async def test_vault_selection_refuses_stale_empty_choice_before_provisioning(
    archive_case, as_token, monkeypatch, fault,
):
    c = archive_case
    monkeypatch.setenv("LONG_EMBEDDED_URL", "https://embedded.example.test/mcp")
    monkeypatch.setattr(get_engine_registry(), "long_engine", lambda: c.engine)
    as_token(perms=["read", "manage"])
    choice = await call_tool_direct("ontology_get", {"space_id": "space-a", "scope": "mid_archive"})
    assert choice["status"] == "ok" and choice["can_change"] is True

    if fault == "pin_inventory":
        list_objects = c.storage.list_objects

        async def unavailable_inventory(prefix, max_keys=0):
            if prefix == "space-a/_mid_archive_bindings/":
                raise ConnectionError("pin inventory failed")
            return await list_objects(prefix, max_keys=max_keys)

        monkeypatch.setattr(c.storage, "list_objects", unavailable_inventory)
    else:
        assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "ok"
        if fault == "missing_binding":
            await _drop_meta_field(c, "graph_memory")
        else:
            meta = await c.storage.get_json("space-a/_meta.json")
            meta["graph_memory"]["memory_id"] = "replacement"
            await c.storage.put_json("space-a/_meta.json", meta)

    parent_provision = AsyncMock()
    archive_provision = AsyncMock()
    monkeypatch.setattr(c.bridge, "_provision_embedded", parent_provision)
    monkeypatch.setattr(c.bridge, "_provision_selection_archive", archive_provision)
    before = c.storage.snapshot()
    c.client.call_tool.reset_mock()
    result = await call_tool_direct("long_ontology_set", {
        "space_id": "space-a", "scope": "mid_archive", "ontology": "auto",
        "expected_selection": choice["selection_etag"],
    })
    parent_provision.assert_not_awaited()
    archive_provision.assert_not_awaited()
    c.client.call_tool.assert_not_awaited()
    assert c.storage.snapshot() == before  # Includes the retained pin and parent metadata.
    assert result["status"] == "error" and result["reason"] == "archive_unavailable"

    if fault != "missing_binding":  # The original #605 regression above covers this read.
        current = await c.engine.get_effective_ontology("space-a", "mid_archive")
        assert current["status"] == "error" and current["reason"] == "archive_unavailable"
        assert not {"content", "usage", "can_change", "selection_etag"} & current.keys()
        c.client.call_tool.assert_not_awaited()


async def test_unresolvable_pin_marks_merged_reads_partial_and_lookups_unavailable(retrieval_case):
    c = retrieval_case
    await _drop_meta_field(c, "created_at")
    listed = await c.engine.list_documents("space-a")
    assert listed["status"] == "ok" and listed["partial"] is True
    assert listed["warnings"][0]["reason"] == "archive_unavailable"
    for method in ("search", "query"):
        merged = await getattr(c.engine, method)("space-a", "Same name")
        assert merged["status"] == "ok" and merged["partial"] is True
        assert merged["warnings"][0]["reason"] == "archive_unavailable"
    found = await c.engine.get_document("space-a", source_path="archive/1")
    assert found["status"] == "error" and found["reason"] == "archive_unavailable"
    assert (await c.engine.get_document("space-a", document_id="doc-1"))["status"] == "ok"


async def _set_incarnation(c, value):
    meta = await c.storage.get_json("space-a/_meta.json")
    meta["created_at"] = value
    await c.storage.put_json("space-a/_meta.json", meta)


_MALFORMED_INCARNATIONS = [
    " ", "not-a-timestamp", " 2026-09-16T08:00:00+00:00", 20260916, None,
    # R3: separators and forms the permissive ISO parser accepts.
    "2026-09-16X08:00:00+00:00", "2026-09-16\t08:00:00+00:00", "2026-09-16 08:00:00+00:00",
    "2026-09-16", "2026-09-16T08:00:00+00:00\n", "２０２６-09-16T08:00:00+00:00",
    "2026-09-16T08+00:00", "2026-02-30T08:00:00+00:00",
    "2026-09-16T08:00:00+00:00:00", "2026-09-16T08:00:00+0000", "2026-09-16T08:00:00,123456+00:00",
    "2026-09-16T08:00:00.1234567+00:00", "2026-09-16T08:00:00.123+00:00",
    # R4: values the parser normalizes instead of rejecting.
    "2026-09-16T08:00:00+00:60", "2026-09-16T08:00:00-00:99", "2026-09-16T08:00:00+01:60",
    "2026-09-16T08:00:00-00:60", "2026-09-16T08:00:00.000000+00:00", "2026-09-16T08:00:00Z",
    # R5: shapes the round-trip alone accepts but the UTC producer never writes.
    "2026-09-16T08:00:00+00:00:01", "2026-09-16T08:00:00-05:30:12", "2026-09-16T08:00:00+00:00:01.500000",
    "2026-09-16T08:00:00-05:30", "2026-09-16T08:00:00+23:59", "2026-09-16T08:00:00",
]


# Exact producer forms (``datetime.now(timezone.utc).isoformat()``) keep resolving the pinned archive.
@pytest.mark.parametrize("value", ["2026-09-16T08:00:00+00:00", "2026-09-16T08:00:00.123456+00:00",
                                   "0001-01-01T00:00:00+00:00", "9999-12-31T23:59:59.999999+00:00"])
async def test_exact_iso_incarnations_still_resolve_their_archive(archive_case, value):
    c = archive_case
    await _set_incarnation(c, value)
    assert (await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1"))["status"] == "ok"
    result = await c.engine.get_effective_ontology("space-a", "mid_archive")
    assert result.get("reason") != "archive_unavailable" and result.get("reason") != "archive_not_configured"


# R2 (R1-F1 incomplete fix): a nonempty but malformed incarnation must not derive a pin key.
@pytest.mark.parametrize("value", _MALFORMED_INCARNATIONS)
async def test_malformed_incarnation_never_derives_a_pin_key(retrieval_case, value):
    c = retrieval_case
    await _set_incarnation(c, value)
    c.read_calls.clear()
    archive_only = await c.engine.list_documents("space-a", origin="mid_archive")
    assert archive_only["status"] == "error" and archive_only["reason"] == "archive_unavailable"
    scoped = await c.engine.get_effective_ontology("space-a", "mid_archive")
    assert scoped["status"] == "error" and "content" not in scoped
    merged = await c.engine.list_documents("space-a")
    assert merged["partial"] is True and merged["warnings"][0]["reason"] == "archive_unavailable"
    assert all(args["memory_id"] != c.archive_id for _, args in c.read_calls)


@pytest.mark.parametrize("value", _MALFORMED_INCARNATIONS)
async def test_malformed_incarnation_never_pins_a_new_archive(archive_case, value):
    c = archive_case
    await _set_incarnation(c, value)
    before = c.storage.snapshot()
    result = await c.engine.prepare_archive_ingest("space-a", preimage_id="capture-1")
    assert result["status"] == "error"
    assert c.storage.snapshot() == before
    assert not [name for name, _ in c.calls if name == "memory_create"]


async def test_pin_inventory_failure_is_unavailable_not_absent(retrieval_case, monkeypatch):
    c = retrieval_case
    await _drop_meta_field(c, "created_at")
    monkeypatch.setattr(c.storage, "list_objects", AsyncMock(side_effect=OSError("listing down")))
    result = await c.engine.list_documents("space-a", origin="mid_archive")
    assert result["status"] == "error" and result["reason"] == "archive_unavailable"


async def test_legacy_bound_space_without_incarnation_or_pins_stays_documentary(archive_case):
    c = archive_case
    await _drop_meta_field(c, "created_at")
    assert (await c.engine.list_documents("space-a", limit=5, origin="mid_archive"))["documents"] == []
    result = await c.engine.get_effective_ontology("space-a", "mid_archive")
    assert result["reason"] == "archive_not_configured"


@pytest.mark.parametrize("read", ["list", "ontology"])
async def test_mid_archive_reads_of_an_unknown_space_are_not_found(monkeypatch, read):
    storage = GraphLongFakeStorage()
    monkeypatch.setattr("live_mem.core.graph_bridge.get_storage", lambda: storage)
    client = SimpleNamespace(call_tool=AsyncMock())
    bridge = GraphBridgeService(client_factory=lambda *a, **kw: client, url_validator=lambda *a, **kw: None)
    if read == "list":
        result = await bridge.list_documents("ghost", origin="mid_archive")
    else:
        result = await bridge.get_effective_ontology("ghost", "mid_archive")
    assert result["status"] == "not_found" and "documents" not in result
    client.call_tool.assert_not_awaited()


async def test_legacy_space_rows_report_document_origin(monkeypatch):
    storage = GraphLongFakeStorage()
    monkeypatch.setattr("live_mem.core.graph_bridge.get_storage", lambda: storage)
    client = SimpleNamespace(call_tool=AsyncMock(return_value={
        "status": "ok", "total_count": 1, "documents": [{"id": "doc-1", "source_path": "a.md"}]}))
    bridge = GraphBridgeService(client_factory=lambda *a, **kw: client, url_validator=lambda *a, **kw: None)
    with patch.object(bridge, "_resolve_read_client_and_memory", AsyncMock(return_value=(client, "mem-1", None))):
        result = await bridge.list_documents("space-a")
    assert [d["origin"] for d in result["documents"]] == ["document"]
    assert "memory_id" not in result["documents"][0]


@pytest.mark.parametrize("lookup,origin", [
    ({"document_id": "doc-1"}, "document"),
    ({"source_path": "archive/1"}, "mid_archive"),
])
async def test_document_get_reports_the_namespace_that_answered(retrieval_case, lookup, origin):
    c = retrieval_case
    result = await c.engine.get_document("space-a", **lookup)
    assert result["status"] == "ok" and result["document"]["origin"] == origin


async def test_document_list_tool_validates_and_forwards_origin(as_token):
    as_token()
    engine = get_engine_registry().long_engine()
    with patch.object(engine, "list_documents", AsyncMock(return_value={"status": "ok"})) as listed:
        for bad in ("archive", "DOCUMENT", "", 1, ["document"]):
            result = await call_tool_direct("long_document_list", {"space_id": "space-a", "origin": bad})
            assert result["status"] == "error"
        listed.assert_not_awaited()
        assert await call_tool_direct("long_document_list", {"space_id": "space-a", "origin": "mid_archive"}) == {
            "status": "ok"}
        listed.assert_awaited_once_with(space_id="space-a", limit=50, offset=0, status=None, query=None,
                                        origin="mid_archive")


async def test_document_list_origin_filter_checks_space_access_first(as_token):
    as_token(spaces=["other-space"])
    engine = get_engine_registry().long_engine()
    with patch.object(engine, "list_documents", AsyncMock()) as listed:
        result = await call_tool_direct("long_document_list", {"space_id": "space-a", "origin": "mid_archive"})
    assert result["status"] == "error" and "Access denied" in result["message"]
    listed.assert_not_awaited()


# ─────────────────────────────────────────────────────────────
# Effective ontology
# ─────────────────────────────────────────────────────────────

@pytest.fixture
def ontology_case(retrieval_case):
    c = retrieval_case
    c.ontology_rows = {
        "documentary": {"status": "ok", "memory_id": "documentary", "kind": "named", "name": "cloud",
                        "version": "1.2", "description": "Cloud", "filename": "cloud.yaml",
                        "entity_types_count": 4, "relation_types_count": 3, "content": "name: cloud\n"},
        c.archive_id: {"status": "ok", "memory_id": c.archive_id, "kind": "automatic", "name": AUTO_LABEL,
                       "version": "1.0", "description": "Corpus-derived", "entity_types_count": 1,
                       "relation_types_count": 1, "content": AUTO_YAML,
                       "checkpoint": {"construction": "verbatim source quote"}},
    }
    c.ontology_calls = []
    read = c.client.call_tool.side_effect

    async def call(name, args):
        if name == "ontology_get":
            c.ontology_calls.append(dict(args))
            row = c.ontology_rows[args["memory_id"]]
            if isinstance(row, Exception):
                raise row
            return row
        return await read(name, args)
    c.client.call_tool.side_effect = call
    return c


def _assert_derived(result):
    assert result["derived"] is True and result["authoritative"] is False


async def test_document_scope_returns_the_applied_named_catalogue(ontology_case):
    c = ontology_case
    result = await c.engine.get_effective_ontology("space-a", "document")
    assert c.ontology_calls == [{"memory_id": "documentary"}]
    assert {k: result[k] for k in ("status", "space_id", "scope", "kind", "frozen", "name", "content")} == {
        "status": "ok", "space_id": "space-a", "scope": "document", "kind": "named", "frozen": False,
        "name": "cloud", "content": "name: cloud\n"}
    assert "memory_id" not in result and "filename" not in result
    _assert_derived(result)


async def test_mid_archive_scope_returns_the_frozen_automatic_catalogue_only(ontology_case):
    c = ontology_case
    result = await c.engine.get_effective_ontology("space-a", "mid_archive")
    assert c.ontology_calls == [{"memory_id": c.archive_id}]
    assert result["status"] == "ok" and result["kind"] == "automatic" and result["frozen"] is True
    assert result["name"] == AUTO_LABEL and result["content"] == AUTO_YAML
    assert (result["entity_types_count"], result["relation_types_count"]) == (1, 1)
    assert "checkpoint" not in result and "verbatim" not in repr(result)
    assert c.archive_id not in repr(result)
    _assert_derived(result)


@pytest.mark.parametrize("tamper", [
    {"name": "auto_0000000000000000"},       # label not bound to the content
    {"kind": "named"},                       # automatic label reported as named
    {"kind": "automatic", "name": "cloud"},  # named label reported as automatic
    {"kind": None},                          # older Graph without the field
    {"content": None},
])
async def test_inconsistent_graph_catalogue_fails_closed(ontology_case, tamper):
    c = ontology_case
    c.ontology_rows[c.archive_id] = {**c.ontology_rows[c.archive_id], **tamper}
    result = await c.engine.get_effective_ontology("space-a", "mid_archive")
    assert result["status"] == "error" and "content" not in result
    _assert_derived(result)


@pytest.mark.parametrize("failure", [
    {"status": "not_found", "message": "Memory 'mid_secret' not found"},
    {"status": "error", "message": "Ontology get failed for mid_secret"},
    ConnectionError("unreachable mid_secret"),
])
async def test_graph_failure_messages_never_leak_backend_identifiers(ontology_case, failure):
    c = ontology_case
    c.ontology_rows["documentary"] = failure
    result = await c.engine.get_effective_ontology("space-a", "document")
    assert result["status"] == "error" and "mid_secret" not in repr(result)
    assert result["message"] == "The effective ontology is unavailable."


async def test_mid_archive_scope_refuses_a_changed_incarnation_before_reading_or_writing(ontology_case):
    c = ontology_case
    c.remote[c.archive_id]["created_at"] = "2026-10-01T00:00:00.123456"
    result = await c.engine.get_effective_ontology("space-a", "mid_archive")
    assert result["status"] == "error" and result["reason"] == "archive_destination_changed"
    assert c.ontology_calls == []
    before = c.storage.snapshot()
    c.client.call_tool.reset_mock()
    result = await c.engine.set_ontology("space-a", "mid_archive", "auto", "a" * 64)
    assert result["status"] == "error" and result["reason"] == "archive_destination_changed"
    assert c.ontology_calls == [] and c.storage.snapshot() == before
    assert [call.args[0] for call in c.client.call_tool.await_args_list] == ["memory_list"]


async def test_mid_archive_scope_without_a_pin_is_explicitly_not_configured(archive_case, monkeypatch):
    c = archive_case
    monkeypatch.setattr("live_mem.core.graph_bridge.get_settings", lambda: SimpleNamespace(long_embedded_url=""))
    result = await c.engine.get_effective_ontology("space-a", "mid_archive")
    assert result["status"] == "error" and result["reason"] == "archive_not_configured"
    assert not [name for name, _ in c.calls if name == "ontology_get"]


async def test_ontology_scopes_on_an_unbound_space_never_provision_or_infer(monkeypatch):
    monkeypatch.setattr("live_mem.core.graph_bridge.get_settings", lambda: SimpleNamespace(
        long_embedded_url="https://graph.example.invalid/mcp",
    ))
    storage = GraphLongFakeStorage()
    await storage.put_json("space-a/_meta.json", {"space_id": "space-a", "created_at": "2026-09-16T08:00:00+00:00"})
    monkeypatch.setattr("live_mem.core.graph_bridge.get_storage", lambda: storage)
    client = SimpleNamespace(call_tool=AsyncMock())
    bridge = GraphBridgeService(client_factory=lambda *a, **kw: client, url_validator=lambda *a, **kw: None)
    before = storage.snapshot()
    result = await bridge.get_effective_ontology("space-a", "document")
    assert {key: result[key] for key in (
        "status", "scope", "kind", "state", "name", "content", "usage", "can_change",
    )} == {
        "status": "ok", "scope": "document", "kind": "unconfigured", "state": "pending",
        "name": "", "content": "", "usage": "empty", "can_change": True,
    }
    vault = await bridge.get_effective_ontology("space-a", "mid_archive")
    assert vault["status"] == "ok" and vault["kind"] == "automatic"
    assert vault["usage"] == "empty" and vault["can_change"] is True
    assert vault["selection_etag"] != result["selection_etag"]
    client.call_tool.assert_not_awaited()
    assert storage.snapshot() == before


async def test_ontology_get_tool_selects_exactly_one_reader(as_token):
    as_token()
    engine = get_engine_registry().long_engine()
    with patch.object(engine, "get_ontology", AsyncMock(return_value={"status": "ok", "by": "name"})) as named, \
         patch.object(engine, "get_effective_ontology", AsyncMock(return_value={"status": "ok", "by": "scope"})) as scoped:
        for bad in ({}, {"name": "cloud", "scope": "document"}, {"scope": "documents"},
                    {"scope": "mid_" + "0" * 40}, {"scope": 1}):
            result = await call_tool_direct("ontology_get", {"space_id": "space-a", **bad})
            assert result["status"] == "error"
        named.assert_not_awaited()
        scoped.assert_not_awaited()
        assert (await call_tool_direct("ontology_get", {"space_id": "space-a", "name": "cloud"}))["by"] == "name"
        assert (await call_tool_direct("ontology_get", {"space_id": "space-a", "scope": "mid_archive"}))["by"] == "scope"
    named.assert_awaited_once_with("space-a", "cloud")
    scoped.assert_awaited_once_with("space-a", "mid_archive")


async def test_ontology_get_scope_checks_space_access_first(as_token):
    as_token(spaces=["other-space"])
    engine = get_engine_registry().long_engine()
    with patch.object(engine, "get_effective_ontology", AsyncMock()) as scoped:
        result = await call_tool_direct("ontology_get", {"space_id": "space-a", "scope": "document"})
    assert result["status"] == "error" and "Access denied" in result["message"]
    scoped.assert_not_awaited()


# ─────────────────────────────────────────────────────────────
# Graph Memory memory-scoped ontology read
# ─────────────────────────────────────────────────────────────

@pytest.fixture
def graph_server(monkeypatch):
    for key, value in {
        "S3_ENDPOINT_URL": "http://127.0.0.1:9000",
        "S3_BUCKET_NAME": "test-bucket",
        "S3_ACCESS_KEY_ID": "mock-s3-key",
        "S3_SECRET_ACCESS_KEY": "mock-s3-secret",
        "NEO4J_PASSWORD": "mock-neo4j-pass",
    }.items():
        monkeypatch.setenv(key, value)
    bind_fake_neo4j(monkeypatch, graph_database=MagicMock(), driver=MagicMock(),
                    session=MagicMock(), query=MagicMock())
    from mcp_memory import server
    graph = MagicMock()
    graph.get_memory = AsyncMock()
    graph.load_automatic_ontology = AsyncMock()
    monkeypatch.setattr(server, "get_graph", lambda: graph)
    monkeypatch.setattr(server, "check_memory_access", lambda memory_id: None)
    return SimpleNamespace(server=server, graph=graph)


async def test_graph_memory_read_returns_frozen_yaml_never_the_checkpoint(graph_server):
    g = graph_server
    g.graph.get_memory.return_value = SimpleNamespace(ontology=AUTO_LABEL)
    g.graph.load_automatic_ontology.return_value = {
        "version": 1, "created_at": "x", "batch_fingerprint": "f" * 64,
        "checkpoint": {"construction": "verbatim source quote"}, "ontology_yaml": AUTO_YAML}
    result = await g.server.ontology_get(memory_id="mem-1")
    assert result["status"] == "ok" and result["kind"] == "automatic"
    assert result["name"] == AUTO_LABEL and result["content"] == AUTO_YAML
    assert "checkpoint" not in result and "verbatim" not in repr(result)
    g.graph.load_automatic_ontology.assert_awaited_once_with("mem-1")


async def test_graph_memory_read_refuses_unfinished_automatic_state(graph_server):
    g = graph_server
    g.graph.get_memory.return_value = SimpleNamespace(ontology=AUTO_LABEL)
    g.graph.load_automatic_ontology.return_value = None
    result = await g.server.ontology_get(memory_id="mem-1")
    assert result["status"] == "error" and "content" not in result


async def test_graph_memory_read_resolves_a_named_default_from_the_library(graph_server, monkeypatch):
    from mcp_memory.core import ingest_queue

    g = graph_server
    created_at = datetime(2026, 1, 1, tzinfo=timezone.utc)
    queue = ingest_queue.IngestQueueService()
    monkeypatch.setattr(ingest_queue, "get_ingest_queue", lambda: queue)
    g.graph.get_memory.return_value = SimpleNamespace(ontology="general", created_at=created_at)
    result = await g.server.ontology_get(memory_id="mem-1")
    assert result["status"] == "ok" and result["kind"] == "named" and result["name"] == "general"
    assert result["content"] == (await g.server.ontology_get(name="general"))["content"]
    g.graph.load_automatic_ontology.assert_not_awaited()


async def test_graph_memory_read_is_memory_access_gated(graph_server, monkeypatch):
    g = graph_server
    monkeypatch.setattr(g.server, "check_memory_access",
                        lambda memory_id: {"status": "error", "message": "Access denied to memory"})
    result = await g.server.ontology_get(memory_id="mem-foreign")
    assert result == {"status": "error", "message": "Access denied to memory"}
    g.graph.get_memory.assert_not_awaited()


async def test_graph_memory_read_missing_memory_does_not_echo_its_identifier(graph_server):
    g = graph_server
    g.graph.get_memory.return_value = None
    result = await g.server.ontology_get(memory_id="mem-1")
    assert result["status"] == "not_found" and "mem-1" not in repr(result)


@pytest.mark.parametrize("args", [{}, {"name": "general", "memory_id": "mem-1"}])
async def test_graph_ontology_get_requires_exactly_one_selector(graph_server, args):
    result = await graph_server.server.ontology_get(**args)
    assert result["status"] == "error"
    graph_server.graph.get_memory.assert_not_awaited()


# ─────────────────────────────────────────────────────────────
# long_ingest_cancel write contract and spec permission markers
# ─────────────────────────────────────────────────────────────

async def test_long_ingest_cancel_refuses_a_read_only_token(as_token):
    as_token(perms=["read"])
    engine = get_engine_registry().long_engine()
    with patch.object(engine, "ingest_cancel", AsyncMock()) as cancel:
        result = await call_tool_direct("long_ingest_cancel", {"space_id": "space-a", "job_id": "job-1"})
    assert result["status"] == "error"
    cancel.assert_not_awaited()
    as_token(perms=["write"])
    with patch.object(engine, "ingest_cancel", AsyncMock(return_value={"status": "ok"})) as cancel:
        assert (await call_tool_direct("long_ingest_cancel", {"space_id": "space-a", "job_id": "job-1"}))["status"] == "ok"
    cancel.assert_awaited_once_with(space_id="space-a", job_id="job-1")


_EMOJI = {"🔓": "public", "🔑": "read", "✏️": "write", "🛠️": "manage", "👑": "admin"}
def test_spec_tool_headings_match_registry_minimum_permissions():
    spec = (ROOT / "docs" / "MCP_TOOLS_SPEC.md").read_text(encoding="utf-8")
    exposures = {e.canonical_name: e for e in TOOL_EXPOSURES}
    checked = {}
    for name, marker in re.findall(r"^#{3,4} `([a-z_]+)` (🔓|🔑|✏️|🛠️|👑)", spec, flags=re.M):
        if name in exposures:
            checked[name] = (_EMOJI[marker], str(exposures[name].minimum_permission))
    mismatched = {name: pair for name, pair in checked.items() if pair[0] != pair[1]}
    assert {"long_ingest", "long_ingest_cancel", "ontology_get", "long_document_list", "long_document_get"} <= set(checked)
    assert len(checked) >= 40
    assert mismatched == {}
