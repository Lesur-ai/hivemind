"""Actual simple/chunked extraction must honor the supplied frozen catalogue."""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def extractor(monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core.extractor import ExtractorService
    return object.__new__(ExtractorService)


def payload(entity="Device", relation="CONNECTS"):
    return json.dumps({"entities": [{"name": "Switch", "type": entity}, {"name": "Router", "type": "Device"}], "relations": [{"from_entity": "Switch", "to_entity": "Router", "type": relation}]})


@pytest.mark.parametrize("bad, category, finish_reason", [
    (payload(relation="INVENTED"), "catalogue_validation", None),
    (payload(entity="Invented"), "catalogue_validation", None),
    (payload(relation="SIGNED_BY"), "catalogue_validation", None),
    ("not-json", "malformed_json", "length"),
    ('{"entities": [], "entities": [], "relations": []}', "malformed_json", None),
    ("[]", "extraction_schema", None),
    ('{"entities": [42], "relations": []}', "extraction_schema", None),
    (payload().replace('"Switch"', '42'), "extraction_schema", None),
    (payload().replace('"name": "Switch"', '"name": "Switch", "description": {}'), "model_validation", "PRIVATE-provider-detail"),
])
async def test_one_correction_then_explicit_failure(extractor, bad, category, finish_reason):
    from tests.test_automatic_ontology_state import YAML
    extractor._complete = AsyncMock(side_effect=[
        SimpleNamespace(text=bad, finish_reason="other"),
        SimpleNamespace(text=bad, finish_reason=finish_reason),
    ])
    with pytest.raises(ValueError, match="frozen ontology") as raised:
        await extractor.extract_with_ontology("A switch connects to a router.", YAML)
    assert extractor._complete.await_count == 2
    assert "CONNECTS" in str(extractor._complete.await_args)
    assert raised.value.safe_payload() == {
        "phase": "llm_extract", "category": category,
        "finish_reason": "length" if finish_reason == "length" else None,
    }
    assert bad not in str(raised.value)


@pytest.mark.parametrize("unresolved", [False, True])
async def test_valid_correction_does_not_change_catalogue(extractor, unresolved):
    from tests.test_automatic_ontology_state import YAML
    corrected = payload()
    if unresolved:
        # One targeted repair remains. An unanswered gap still goes to Graph.
        corrected = payload().replace('"to_entity": "Router"', '"to_entity": "Ghost"')
    replies = [SimpleNamespace(text=payload(relation="INVENTED")), SimpleNamespace(text=corrected)]
    if unresolved:
        replies.append(SimpleNamespace(text=json.dumps({"entities": [], "relations": [], "withdrawn": []})))
    extractor._complete = AsyncMock(side_effect=replies)
    result = await extractor.extract_with_ontology("A switch connects to a router.", YAML)
    assert [r.type for r in result.relations] == ["CONNECTS"]
    assert [r.to_entity for r in result.relations] == ["Ghost" if unresolved else "Router"]
    assert (result.endpoint_corrections, result.relations_withdrawn) == (int(unresolved), 0)
    assert extractor._complete.await_count == 2 + int(unresolved)
    messages = extractor._complete.await_args.args[0][:4]
    assert [message["role"] for message in messages] == ["system", "user", "assistant", "user"]
    assert messages[2]["content"] == payload(relation="INVENTED")


@pytest.mark.parametrize("empty", ["", None, " \n\t"])
async def test_empty_completion_can_be_corrected_without_empty_assistant(extractor, empty):
    from tests.test_automatic_ontology_state import YAML
    calls = 0
    async def strict_provider(messages, *, response_schema, **validation_options):
        nonlocal calls
        calls += 1
        if any(message["role"] == "assistant" and not message["content"].strip() for message in messages):
            raise RuntimeError("Endpoint rejects empty assistant content")
        return SimpleNamespace(text=empty if calls == 1 else payload())
    extractor._complete = AsyncMock(side_effect=strict_provider)
    result = await extractor.extract_with_ontology("A switch connects to a router.", YAML)
    assert [relation.type for relation in result.relations] == ["CONNECTS"]
    assert calls == 2
    messages = extractor._complete.await_args.args[0]
    assert [message["role"] for message in messages] == ["system", "user", "user"]
    assert "corrected complete JSON" in messages[-1]["content"]


async def test_correction_output_is_bounded_and_not_logged(extractor, capsys):
    from tests.test_automatic_ontology_state import YAML
    marker = "PRIVATE-FAULTY-OUTPUT:"
    bad = marker + "é" * 20_000
    extractor._complete = AsyncMock(side_effect=[SimpleNamespace(text=bad), SimpleNamespace(text=payload())])
    await extractor.extract_with_ontology("A switch connects to a router.", YAML)
    messages = extractor._complete.await_args.args[0]
    assert messages[-2]["role"] == "assistant"
    excerpt = messages[-2]["content"]
    assert excerpt.startswith(marker)
    assert len(excerpt.encode("utf-8")) <= 16_384
    assert "corrected complete JSON" in messages[-1]["content"]
    captured = capsys.readouterr()
    assert marker not in captured.out + captured.err


async def test_valid_catalogue_relation_punctuation_is_preserved(extractor):
    from tests.test_automatic_ontology_state import YAML
    catalogue = YAML.replace("CONNECTS", "CONNECTS-TO")
    extractor._complete = AsyncMock(return_value=SimpleNamespace(text=payload(relation="CONNECTS-TO")))
    result = await extractor.extract_with_ontology("A switch connects to a router.", catalogue)
    assert result.relations[0].type == "CONNECTS-TO"


@pytest.mark.parametrize("relation", ["RELATED_TO", "Other"])
async def test_explicit_fallbacks_are_retained(extractor, relation):
    from tests.test_automatic_ontology_state import YAML
    extractor._complete = AsyncMock(return_value=SimpleNamespace(text=payload("Other", relation)))
    result = await extractor.extract_with_ontology("Ambiguous sourced statement.", YAML)
    assert result.entities[0].type == "Other"
    assert result.relations[0].type == relation.upper()
    assert extractor._complete.await_count == 1


@pytest.mark.parametrize("bad, reason", [
    (payload(relation="INVENTED"), "catalogue_validation"),
    ("{", "malformed_json"),
    ("[]", "extraction_schema"),
])
async def test_chunked_path_has_same_guard(extractor, monkeypatch, capsys, bad, reason):
    from tests.test_automatic_ontology_state import YAML
    from mcp_memory.core import extractor as module
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(extraction_chunk_size=5, extraction_max_text_length=1000))
    chunks = [f"section {i}" for i in range(1, 30)]
    monkeypatch.setattr(extractor, "_split_text_for_extraction", lambda *_: chunks)
    extractor._complete = AsyncMock(side_effect=[
        SimpleNamespace(text=text) for text in [payload()] * 18 + [bad, bad]
    ])
    with pytest.raises(ValueError, match="frozen ontology") as raised:
        await extractor.extract_with_ontology_chunked(" ".join(chunks), YAML)
    assert extractor._complete.await_count == 20
    assert raised.value.safe_payload()["category"] == reason
    assert raised.value.safe_payload()["finish_reason"] is None
    logs = capsys.readouterr().err
    assert f"Chunk 19/29 rejected: category={reason} finish_reason=None" in logs
    assert "INVENTED" not in logs


async def test_chunked_path_refuses_text_over_the_extraction_ceiling_before_any_call(extractor, monkeypatch):
    """#2533: ingestion now checks the ceiling earlier; the extractor keeps its own guard."""
    from tests.test_automatic_ontology_state import YAML
    from mcp_memory.core import extractor as module
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(extraction_chunk_size=5, extraction_max_text_length=10))
    extractor._complete = AsyncMock(side_effect=AssertionError("no provider call over the ceiling"))
    with pytest.raises(ValueError, match="too large for extraction"):
        await extractor.extract_with_ontology_chunked("x" * 11, YAML)
    extractor._complete.assert_not_called()


def test_legacy_parser_remains_tolerant(extractor):
    assert extractor._parse_extraction("not-json").entities == []
    assert extractor._parse_extraction(payload(relation="INVENTED")).relations[0].type == "INVENTED"


@pytest.mark.parametrize("failed_chunk", [0, 1, 2])
@pytest.mark.parametrize("category", ["timeout", "invalid_response"])
async def test_chunk_failure_never_returns_partial_success(
    extractor, monkeypatch, failed_chunk, category,
):
    from hivemind_inference import InferenceError
    from tests.test_automatic_ontology_state import YAML
    from mcp_memory.core import extractor as module
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(
        extraction_chunk_size=5, extraction_max_text_length=1000,
    ))
    chunks = ["first", "second", "third"]
    monkeypatch.setattr(extractor, "_split_text_for_extraction", lambda *_: chunks)
    error = InferenceError(
        category=category, role="chat", provider_id="openai-compatible",
        adapter_id="openai-compatible", retryable=False,
        correlation_id="chunk-completeness-test",
    )
    responses = [SimpleNamespace(text=payload()) for _ in chunks]
    responses[failed_chunk] = error
    extractor._complete = AsyncMock(side_effect=responses)
    progress = AsyncMock()

    with pytest.raises(InferenceError) as raised:
        await extractor.extract_with_ontology_chunked(
            "first second third", YAML, progress_callback=progress,
        )

    assert raised.value is error
    assert extractor._complete.await_count == failed_chunk + 1
    completed = [call.args[1]["chunk"] for call in progress.await_args_list
                 if call.args[0] == "extraction_chunk_done"]
    assert completed == list(range(1, failed_chunk + 1))


@pytest.mark.parametrize("withdraw", [False, True])
async def test_complete_chunked_extraction_retains_every_chunk(extractor, monkeypatch, withdraw):
    from tests.test_automatic_ontology_state import YAML
    from mcp_memory.core import extractor as module
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(
        extraction_chunk_size=5, extraction_max_text_length=1000,
    ))
    names = ["FirstSwitch", "SecondSwitch", "ThirdSwitch"]
    monkeypatch.setattr(extractor, "_split_text_for_extraction", lambda *_: names)
    responses = [SimpleNamespace(text=payload().replace('"Switch"', json.dumps(name))) for name in names]
    if withdraw:
        # #2743: only the second chunk asserts an undeclared endpoint, and its
        # model withdraws it at the targeted correction of that chunk alone.
        body = json.loads(responses[1].text)
        body["relations"].append({"from_entity": "SecondSwitch", "to_entity": "Ghost", "type": "CONNECTS"})
        responses[1] = SimpleNamespace(text=json.dumps(body))
        responses.insert(2, SimpleNamespace(text=json.dumps({"entities": [], "relations": [], "withdrawn": ["Ghost"]})))
    seen = []
    async def complete(messages, *, response_schema, **validation_options):
        seen.append([dict(message) for message in messages])  # Snapshot: the list is reused.
        fields = set(response_schema["required"])
        if withdraw and len(seen) == 3:
            assert fields == {"entities", "relations", "withdrawn"}
            assert response_schema["properties"]["withdrawn"]["items"]["type"] == "string"
        else:
            assert fields == {"entities", "relations", "summary", "key_topics"}
        return responses[len(seen) - 1]
    extractor._complete = AsyncMock(side_effect=complete)
    progress = AsyncMock()

    result = await extractor.extract_with_ontology_chunked(
        "first second third", YAML, progress_callback=progress,
    )

    assert {entity.name for entity in result.entities} == set(names) | {'Router'}
    assert extractor._complete.await_count == 3 + withdraw
    completed = [call.args[1]["chunk"] for call in progress.await_args_list
                 if call.args[0] == "extraction_chunk_done"]
    assert completed == [1, 2, 3]
    counts = [(call.args[1]["endpoint_corrections"], call.args[1]["relations_withdrawn"])
              for call in progress.await_args_list if call.args[0] == "extraction_chunk_done"]
    assert counts == [(0, 0), (int(withdraw), int(withdraw)), (0, 0)]
    assert (result.endpoint_corrections, result.relations_withdrawn) == (int(withdraw), int(withdraw))
    assert [(r.from_entity, r.to_entity) for r in result.relations] == [(name, "Router") for name in names]
    if withdraw:
        correction = seen[2]
        assert correction[:2] == seen[1]  # The failing chunk's own request, nothing re-extracted.
        assert "SecondSwitch" in correction[1]["content"] and "ThirdSwitch" not in correction[1]["content"]
        assert json.dumps(["Ghost"]) in correction[-1]["content"]
        assert len(seen[3]) == 2  # The next chunk starts a fresh, uncorrected request.


@pytest.mark.parametrize("withdrawn, expected", [
    (None, set()),                      # Absent: no withdrawal.
    ("null", set()),                    # Explicit null: no withdrawal.
    (["Ghost", "Router"], {"Ghost"}),   # Only names the server listed.
    (["ghost"], set()),                 # Exact spelling only, never a guess.
    (["Ghost", "Fog"], {"Ghost"}),      # A name declared in the same answer stays.
    ('"Ghost"', "error"),
    ([["Ghost"]], "error"),
])
def test_endpoint_withdrawal_contract(extractor, withdrawn, expected):
    # #2743: shape of the explicit withdrawal; no other test feeds this field directly.
    body = {"entities": [], "relations": []}
    if withdrawn == "null":
        body["withdrawn"] = None
    elif isinstance(withdrawn, str):
        body["withdrawn"] = json.loads(withdrawn)
    elif withdrawn is not None:
        body["withdrawn"] = withdrawn
    call = lambda: extractor._endpoint_withdrawals(json.dumps(body), ["Fog", "Ghost"], {"fog"})
    if expected == "error":
        with pytest.raises(ValueError, match="frozen ontology") as raised:
            call()
        assert raised.value.safe_payload()["category"] == "extraction_schema"
    else:
        assert call() == expected


async def test_entity_complement_cannot_materialize_an_empty_endpoint(extractor):
    from tests.test_automatic_ontology_state import YAML
    body = json.loads(payload())
    body['relations'][0]['to_entity'] = ''
    empty_complement = json.dumps({'entities': [{'name': '', 'type': 'Other'}], 'relations': []})
    extractor._complete = AsyncMock(side_effect=[
        SimpleNamespace(text=json.dumps(body)),
        # #2743: an unresolved endpoint now gets a second targeted correction.
        SimpleNamespace(text=empty_complement),
        SimpleNamespace(text=empty_complement),
    ])
    result = await extractor.extract_with_ontology('A switch connects to a router.', YAML)
    assert '' not in {entity.name for entity in result.entities}
    assert result.relations[0].to_entity == ''  # The final Graph guard must still refuse it.
    assert extractor._complete.await_count == 3
