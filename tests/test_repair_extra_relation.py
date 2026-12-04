"""Endpoint completion may supply an entity or a withdrawal, never another fact."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.mark.asyncio
@pytest.mark.parametrize("temporal_mode", ["off", "off-spurious", "on"])
async def test_endpoint_repair_preserves_original_facts(monkeypatch, temporal_mode):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, temporal_unknown_payload

    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core import inference_runtime
    from mcp_memory.core.extractor import ExtractorService

    def device(name):
        return {"name": name, "type": "Device", "description": None}

    def connects(source, destination):
        return {
            "from_entity": source,
            "to_entity": destination,
            "type": "CONNECTS",
            "description": None,
        }

    initial = {
        "entities": [device("Switch")],
        "relations": [connects("Switch", "Router")],
        "summary": None,
        "key_topics": [],
    }
    from mcp_memory.core.temporal import ExtractionSource, temporal_prompt

    passage = "Switch connects to Router."
    source_slice = None
    if temporal_mode == "on":
        source_slice = ExtractionSource(passage).slice(0, len(passage))
        initial = temporal_unknown_payload(initial, temporal_prompt(source_slice))
    elif temporal_mode == "off-spurious":
        initial.update(temporal_schema_version="unrequested", occurrences="unvalidated")
    correction = {
        "entities": [device("Router")],
        "relations": [connects("Router", "Switch")],
        "withdrawn": [],
        "temporal_schema_version": "unrequested",
        "occurrences": "unvalidated",
    }
    provider = SimpleNamespace(
        complete=AsyncMock(
            side_effect=[
                SimpleNamespace(text=json.dumps(data), finish_reason="stop")
                for data in (initial, correction)
            ]
        )
    )
    monkeypatch.setattr(
        inference_runtime,
        "get_inference_runtime",
        lambda: SimpleNamespace(chat_provider=lambda: provider),
    )
    extractor = object.__new__(ExtractorService)
    extractor._timeout = 5
    result = await extractor._extract_frozen_catalogue(
        passage, {"Device"}, {"CONNECTS"},
        source_slice=source_slice, discard_temporal_output=source_slice is None,
    )
    assert [(r.from_entity, r.to_entity) for r in result.relations] == [("Switch", "Router")]
    assert {e.name for e in result.entities} == {"Router", "Switch"}
    assert result.temporal_output_discarded == (2 if temporal_mode == "off-spurious" else 0)
    assert result.temporal_schema_version == (1 if temporal_mode == "on" else None)
    assert len(result.occurrences) == (1 if temporal_mode == "on" else 0)
    assert provider.complete.await_count == 2
    repair_schema = json.loads(
        provider.complete.await_args.args[0].response_schema_json
    )
    assert set(repair_schema["required"]) == {"entities", "relations", "withdrawn"}
