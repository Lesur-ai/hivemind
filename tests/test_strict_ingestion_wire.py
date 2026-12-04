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
