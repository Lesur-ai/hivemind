"""Inspect provider-native requests from actual extraction with networkless transports."""

import json
from types import SimpleNamespace
import httpx
import pytest
from hivemind_inference.registry import CHAT_PROVIDER_IDS, build_chat_provider
from tests.test_p13_inference_adapters import (
    anthropic_chat_profile,
    openai_chat_profile,
)
from tests.fakes.inference_emulator import (
    anthropic_message_payload,
    openai_chat_payload,
)


@pytest.mark.parametrize("provider_id", CHAT_PROVIDER_IDS)
async def test_extract_without_ontology_has_closed_schema_or_explicit_refusal(
    monkeypatch, provider_id
):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env

    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core import inference_runtime
    from mcp_memory.core.extractor import ExtractorService, FrozenOntologyOutputError

    profile = (
        anthropic_chat_profile("http://127.0.0.1")
        if provider_id == "anthropic"
        else openai_chat_profile("http://127.0.0.1", provider=provider_id)
    )
    adapter = build_chat_provider(profile)
    await adapter.aclose()
    replies = [
        {"entities": [], "relations": [], "summary": "A.", "key_topics": []},
        {"unrelated": True},
    ]
    replies.extend([{"text": "Graph answer."}, {"wrong": "answer"}])
    requests = []

    def reply(request):
        requests.append(json.loads(request.content))
        encoded = json.dumps(replies[len(requests) - 1])
        message = (
            anthropic_message_payload(encoded)
            if provider_id == "anthropic"
            else openai_chat_payload(encoded)
        )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            stream=httpx.ByteStream(json.dumps(message).encode()),
        )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(reply), trust_env=False
    ) as client:
        adapter._owned_http_client = client
        extractor = object.__new__(ExtractorService)
        extractor._chat_profile, extractor._timeout = profile, 5
        monkeypatch.setattr(
            inference_runtime,
            "get_inference_runtime",
            lambda: SimpleNamespace(chat_provider=lambda: adapter),
        )
        good = await extractor.extract_from_text("A.")
        assert good.summary == "A." and good.entities == []
        with pytest.raises(FrozenOntologyOutputError, match="Invalid extraction") as rejected:
            await extractor.extract_from_text("B.")
        assert rejected.value.completion is None
        assert await extractor.generate_answer("Question?") == "Graph answer."
        with pytest.raises(ValueError, match="Invalid or incomplete structured graph answer"):
            await extractor.generate_answer("Question?")
    assert len(requests) == 4
    for ordinal, request in enumerate(requests):
        if provider_id == "anthropic":
            fmt = request["output_config"]["format"]
        else:
            assert request["response_format"]["type"] == "json_schema"
            fmt = request["response_format"]["json_schema"]
            assert fmt["strict"] is True
        schema = fmt["schema"]
        assert schema["additionalProperties"] is False
        assert set(schema["required"]) == (
            {"entities", "relations", "summary", "key_topics"}
            if ordinal < 2
            else {"text"}
        )


@pytest.mark.parametrize("include_entities, category", [
    (True, "temporal_validation"),
    (False, "extraction_schema"),
])
async def test_missing_temporal_fields_with_or_without_graph_shape(
    monkeypatch, include_entities, category
):
    from unittest.mock import AsyncMock
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env

    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core import inference_runtime
    from mcp_memory.core.extractor import ExtractorService, FrozenOntologyOutputError
    from mcp_memory.core.ingest_schemas import graph_schema

    data = {"relations": [], "summary": None, "key_topics": []}
    if include_entities:
        data["entities"] = []
    provider = SimpleNamespace(complete=AsyncMock(return_value=SimpleNamespace(
        text=json.dumps(data), finish_reason="stop",
    )))
    monkeypatch.setattr(inference_runtime, "get_inference_runtime",
                        lambda: SimpleNamespace(chat_provider=lambda: provider))
    extractor = object.__new__(ExtractorService)
    extractor._timeout = 5
    with pytest.raises(FrozenOntologyOutputError) as rejected:
        await extractor._complete([{"role": "user", "content": "Extract."}],
                                  response_schema=graph_schema(temporal=True))
    assert rejected.value.safe_payload()["category"] == category


@pytest.mark.parametrize("scenario", [
    "standard", "entities", "relations", "withdraw_scalar", "withdraw_items",
    "repair_entity_label", "repair_relation_type", "large_temporal",
])
async def test_frozen_catalogue_wire(monkeypatch, capsys, scenario):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, temporal_unknown_payload
    from mcp_memory.core.temporal import ExtractionSource, temporal_prompt
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core import inference_runtime
    from mcp_memory.core.extractor import ExtractorService, FrozenOntologyOutputError
    from jsonschema import Draft202012Validator

    profile = openai_chat_profile("http://127.0.0.1", provider="openai")
    adapter = build_chat_provider(profile)
    await adapter.aclose()
    entities = {"Device"} | {f"Label{i}" for i in range(35)}
    large = scenario == "large_temporal"
    relations = {"CONNECTS"} | {f"REL_{i}" for i in range(299 if large else 112)}
    passage = "A connects to B."
    source_slice = ExtractionSource(passage).slice(0, len(passage)) if large else None
    initial_type_error = scenario in {"entities", "relations"}
    terminal = {
        "withdraw_scalar": "extraction_schema",
        "withdraw_items": "extraction_schema",
        "repair_entity_label": "catalogue_validation",
        "repair_relation_type": "extraction_schema",
    }
    schemas = []

    def reply(request):
        fmt = json.loads(request.content)["response_format"]["json_schema"]
        assert fmt["strict"] is True
        schemas.append(fmt["schema"])
        # Leave a valid third response available to expose an erroneous retry.
        if initial_type_error or len(schemas) == 1:
            body = dict(entities=[dict(name="A", type="Device", description=None)],
                        relations=[dict(from_entity="A", to_entity="B", type="CONNECTS", description=None)],
                        summary=None, key_topics=[])
            if initial_type_error:
                body[scenario][0]["type"] = "INVENTED"
            if large:
                body = temporal_unknown_payload(body, temporal_prompt(source_slice))
        else:
            body = dict(entities=[dict(name="B", type="Device", description=None)], relations=[], withdrawn=[])
            if len(schemas) == 2:
                if scenario == "withdraw_scalar":
                    body["withdrawn"] = "PRIVATE_REJECTED_WITHDRAWAL"
                elif scenario == "withdraw_items":
                    body["withdrawn"] = ["PRIVATE_REJECTED_WITHDRAWAL", 1]
                    body["malformed_extra"] = True
                elif scenario == "repair_entity_label":
                    body["entities"][0]["type"] = "INVENTED"
                    body["malformed_extra"] = True
                elif scenario == "repair_relation_type":
                    body["relations"] = [
                        dict(from_entity="A", to_entity="B", type=1, description=None)
                    ]
        return httpx.Response(200, headers={"content-type": "application/json"},
                              stream=httpx.ByteStream(json.dumps(openai_chat_payload(json.dumps(body))).encode()))

    async with httpx.AsyncClient(transport=httpx.MockTransport(reply), trust_env=False) as client:
        adapter._owned_http_client = client
        monkeypatch.setattr(inference_runtime, "get_inference_runtime", lambda: SimpleNamespace(chat_provider=lambda: adapter))
        extractor = object.__new__(ExtractorService)
        extractor._chat_profile, extractor._timeout = profile, 5
        task = extractor._extract_frozen_catalogue(passage, entities, relations, source_slice=source_slice)
        if initial_type_error or scenario in terminal:
            with pytest.raises(FrozenOntologyOutputError) as err:
                await task
            assert err.value.safe_payload() == {
                "phase": "llm_extract",
                "category": terminal.get(scenario, "catalogue_validation"),
                "finish_reason": "stop",
            }
        else:
            result = await task
            assert {e.name for e in result.entities} == {"A", "B"}
            if large:
                assert [occurrence.fact.type for occurrence in result.occurrences] == ["CONNECTS"]
    logs = capsys.readouterr().err
    assert "PRIVATE_REJECTED_WITHDRAWAL" not in logs and "INVENTED" not in logs
    assert len(schemas) == 2
    for schema in schemas:
        Draft202012Validator.check_schema(schema)
        for key, allowed in [("entities", entities | {"Other"}), ("relations", relations | {"OTHER", "RELATED_TO"})]:
            field = schema["properties"][key]["items"]["properties"]["type"]
            if "$ref" in field:
                field = schema["$defs"][field["$ref"].split("/")[-1]]
            if len(allowed) <= 250:
                assert field["enum"] == sorted(allowed)
            else:
                branches = field["anyOf"]
                assert all(0 < len(branch["enum"]) <= 250 for branch in branches)
                assert [label for branch in branches for label in branch["enum"]] == sorted(allowed)
            assert not Draft202012Validator(field).is_valid("INVENTED")

    if large:
        definitions = schemas[0]["$defs"]
        fact_type = definitions["Fact"]["properties"]["type"]
        fact_validator = Draft202012Validator({**fact_type, "$defs": definitions})
        assert all(fact_validator.is_valid(label) for label in relations | {"OTHER", "RELATED_TO"})
        assert not fact_validator.is_valid("INVENTED")
        assert "$defs" not in schemas[1]
