"""HTTP200 invalid content must use the existing bounded application recovery."""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from hivemind_inference.adapters.openai_compatible import OpenAICompatibleChatProvider
from hivemind_inference.errors import InferenceError
from live_mem.core import inference_runtime
from tests.test_note_disposition import (
    SPACE, RecordingStorage, _seed_bank, _seed_notes, _service,
    _bind_direct_local, _plan, _edit,
)
from tests.test_p13_inference_adapters import openai_chat_profile as chat_profile


def _body(content, **message_fields):
    return json.dumps({
        "choices": [{"finish_reason": "stop", "message": {
            "role": "assistant", "content": content, **message_fields,
        }}],
        "usage": {"prompt_tokens": 9, "completion_tokens": 1, "total_tokens": 10},
    }).encode()


def _error(category="invalid_response", role="chat"):
    return InferenceError(category=category, role=role,
        provider_id="openai-compatible", adapter_id="openai-compatible",
        retryable=False, correlation_id="a" * 32)


# CONS-1: a stop on the first batch of two notes acquired nothing.
_NOTHING_ACQUIRED = {"acquired": {"notes": 0, "batches": 0}, "remaining": {"notes": 2, "batches": 1}}


def _stop(cause, category, **attempts):
    return {"cause": cause, "category": category, "phase": "generation",
            "attempts": {"generation": 1, "correction": 0, "transient_retry": 0} | attempts,
            **_NOTHING_ACQUIRED}


def _setup(monkeypatch, count=2):
    storage = RecordingStorage()
    _seed_bank(storage)
    notes = _seed_notes(storage, count)
    _bind_direct_local(monkeypatch, storage)
    service = _service()
    service._batch_size = 2
    return storage, notes, service


@pytest.mark.parametrize("content", [None, [], {"text": "not a valid wire answer"}])
async def test_invalid_http200_recovers_before_any_write_and_continues(
    monkeypatch, caplog, content,
):
    storage, notes, service = _setup(monkeypatch, count=4)
    before = dict(storage.objects)
    provider = OpenAICompatibleChatProvider(chat_profile(
        "https://example.test/v1", max_output_tokens=4096,
    ))
    responses = iter([
        _body(content, reasoning_content="PRIVATE_REASONING_NOT_A_PLAN"),
        _body(json.dumps(_plan([_edit([1, 2], content="- first batch")]))),
        _body(json.dumps(_plan([_edit([1, 2], content="- next batch")]))),
    ])
    requests = []
    async def request(*args, **kwargs):
        requests.append(kwargs["json_body"])
        if len(requests) <= 2:
            assert storage.objects == before, "invalid response must not cause a write"
        return 200, {}, next(responses)
    monkeypatch.setattr(provider, "_request", request)
    monkeypatch.setattr(inference_runtime, "get_inference_runtime", lambda:
        SimpleNamespace(chat_provider=lambda: provider))
    try:
        result = await service.consolidate(SPACE, enforce_cooldown=False)
    finally:
        await provider.aclose()
    assert result["status"] == "ok"
    assert "diagnostic" not in result  # a recovered run reports no stop
    assert len(requests) == 3  # batch1 initial + recovery, batch2 initial
    assert result["notes_deleted"] == 4 and result["notes_remaining"] == 0
    assert all(note not in storage.objects for note in notes)
    bank = storage.objects[f"{SPACE}/bank/facts.md"]
    assert bank.count("- first batch") == bank.count("- next batch") == 1
    # The corrective context retains the original logical messages; each
    # generation adds its own fresh wire-only request metadata suffix.
    initial_context = [dict(message) for message in requests[0]["messages"]]
    initial_context[-1]["content"] = initial_context[-1]["content"].rsplit(
        "\n\nRequest metadata", 1,
    )[0]
    assert requests[1]["messages"][:-1] == initial_context
    assert requests[1]["model"] == requests[0]["model"]
    assert "invalid_normal_provider_response" in requests[1]["messages"][-1]["content"]
    assert "PRIVATE_REASONING_NOT_A_PLAN" not in json.dumps(requests)
    assert "PRIVATE_REASONING_NOT_A_PLAN" not in caplog.text
    assert "usage unavailable" in caplog.text
    assert result["llm_tokens_used"] == 20  # only the two available usage reports


@pytest.mark.parametrize("outcomes, cause", [
    ([_error(), _error()], "provider_invalid_response"),
    ([_error(), _body("not JSON")], "model_invalid_json"),
    ([_body("not JSON"), _error()], "provider_invalid_response"),
])
async def test_mixed_second_failure_never_gets_a_third_attempt_or_changes_state(
    monkeypatch, outcomes, cause,
):
    storage, notes, service = _setup(monkeypatch)
    before = dict(storage.objects)
    provider = OpenAICompatibleChatProvider(chat_profile(
        "https://example.test/v1", max_output_tokens=4096))
    calls = []
    async def complete(request):
        calls.append(request)
        response = outcomes[len(calls) - 1]
        if isinstance(response, Exception):
            raise response
        return provider._normalize_chat_response(response, request)
    monkeypatch.setattr(provider, "complete", complete)
    monkeypatch.setattr(inference_runtime, "get_inference_runtime", lambda:
        SimpleNamespace(chat_provider=lambda: provider))
    try:
        result = await service.consolidate(SPACE, enforce_cooldown=False)
    finally:
        await provider.aclose()
    assert len(calls) == 2
    assert result["status"] == "error"
    assert result["notes_remaining"] == 2
    assert storage.objects == before
    assert all(note in storage.objects for note in notes)
    # CONS-1: the stop is named by the LAST outcome, with the requests it spent.
    assert result["failure_reason"] == "batch_llm_failed"
    assert result["diagnostic"] == _stop(cause, "unknown", generation=2, correction=1)


@pytest.mark.parametrize("error, cause, category", [
    (_error("auth"), "provider_auth", "permanent"),
    (_error("quota_exhausted"), "provider_quota_exhausted", "permanent"),
    (_error("rate_limited"), "provider_rate_limited", "transient"),
    (_error("timeout"), "provider_timeout", "transient"),
    (_error("unsupported"), "provider_unsupported", "permanent"),
    (_error("invalid_request"), "provider_invalid_request", "permanent"),
    (_error("content_rejected"), "provider_content_rejected", "unknown"),
    (_error("unavailable"), "provider_unavailable", "transient"),
    # Not a chat provider refusal: no cause is derived from it.
    (_error(role="embedding"), "unknown", "unknown"),
    (RuntimeError("PRIVATE_EXCEPTION"), "unknown", "unknown"),
])
async def test_other_provider_failures_remain_terminal(monkeypatch, error, cause, category):
    storage, _, service = _setup(monkeypatch)
    before = dict(storage.objects)
    service._complete_chat = AsyncMock(side_effect=error)
    result = await service.consolidate(SPACE, enforce_cooldown=False)
    assert service._complete_chat.await_count == 1
    assert result["status"] == "error" and storage.objects == before
    assert "PRIVATE_EXCEPTION" not in repr(result)
    # CONS-1: each refusal keeps its own closed cause; only the frozen
    # category is read, never the exception text or its correlation id.
    assert result["failure_reason"] == "batch_llm_failed"
    assert result["diagnostic"] == _stop(cause, category)
    assert "a" * 32 not in repr(result)


async def test_cancellation_during_recovery_propagates_without_writes(monkeypatch):
    storage, _, service = _setup(monkeypatch)
    before = dict(storage.objects)
    service._complete_chat = AsyncMock(side_effect=[_error(), asyncio.CancelledError()])
    with pytest.raises(asyncio.CancelledError):
        await service.consolidate(SPACE, enforce_cooldown=False)
    assert service._complete_chat.await_count == 2
    assert storage.objects == before


async def test_exhausted_recovery_finalizes_only_the_previous_verified_batch(monkeypatch):
    from hivemind_inference.records import ChatResult

    storage, notes, service = _setup(monkeypatch, count=4)
    original_notes = {key: storage.objects[key] for key in notes}
    first = ChatResult(text=json.dumps(_plan([_edit([1, 2], content="- verified prefix")])),
        configured_model="test-model", model_evidence="configured_only",
        finish_reason="stop", input_tokens=9, output_tokens=1, total_tokens=10)
    service._complete_chat = AsyncMock(side_effect=[first, _error(), _error()])
    result = await service.consolidate(SPACE, enforce_cooldown=False)
    assert service._complete_chat.await_count == 3
    assert result["status"] == "partial" and result["failed_batch"] == 2
    assert result["notes_deleted"] == 2 and result["notes_remaining"] == 2
    assert result["notes_applied"] == [1, 2]
    assert all(key not in storage.objects for key in notes[:2])
    assert {key: storage.objects[key] for key in notes[2:]} == {
        key: original_notes[key] for key in notes[2:]}
    assert storage.objects[f"{SPACE}/bank/facts.md"].count("- verified prefix") == 1
    assert result["llm_tokens_used"] == 10
    # CONS-1: the verified prefix is reported as acquired, the rest as remaining.
    assert result["diagnostic"] == {
        "cause": "provider_invalid_response", "category": "unknown", "phase": "generation",
        "attempts": {"generation": 2, "correction": 1, "transient_retry": 0},
        "acquired": {"notes": 2, "batches": 1}, "remaining": {"notes": 2, "batches": 1}}


def _completion(text="", finish_reason="stop"):
    from hivemind_inference.records import ChatResult

    return ChatResult(text=text, configured_model="test-model", model_evidence="configured_only",
        finish_reason=finish_reason, input_tokens=9, output_tokens=1, total_tokens=10)


# Search: the cases above cover a provider invalid_response and non-JSON text.
# No existing case tells an empty answer, a truncated answer, a filtered answer
# and an exhausted window apart (CONS-1, AC-1): these are the missing oracles.
@pytest.mark.parametrize("completions, calls, stop", [
    ([_completion("   "), _completion("")], 2,
     _stop("model_empty_response", "unknown", generation=2, correction=1)),
    ([_completion('{"file_edits": [', "length")] * 2, 2,
     _stop("model_truncated", "unknown", generation=2, correction=1)),
    ([_completion("not JSON"), _completion("still not JSON")], 2,
     _stop("model_invalid_json", "unknown", generation=2, correction=1)),
    ([_completion("{}", "other")] * 2, 2,
     _stop("provider_invalid_response", "unknown", generation=2, correction=1)),
    # A filtered answer has no corrective completion.
    ([_completion("{}", "content_rejected")], 1, _stop("provider_content_rejected", "unknown")),
])
async def test_each_unusable_completion_keeps_its_own_closed_cause(monkeypatch, completions, calls, stop):
    storage, notes, service = _setup(monkeypatch)
    before = dict(storage.objects)
    service._complete_chat = AsyncMock(side_effect=completions)
    result = await service.consolidate(SPACE, enforce_cooldown=False)
    assert service._complete_chat.await_count == calls
    assert result["status"] == "error" and result["failure_reason"] == "batch_llm_failed"
    assert result["diagnostic"] == stop
    assert storage.objects == before and all(note in storage.objects for note in notes)
    for text in ("not JSON", "file_edits"):
        assert text not in repr(result["diagnostic"])


async def test_exhausted_context_window_is_a_local_permanent_stop_without_any_request(monkeypatch):
    # Search: no existing run-level witness of the window refusal. The window is
    # estimated locally from the prompt, so the same job would stop again.
    storage, _, service = _setup(monkeypatch)
    before = dict(storage.objects)
    service._context_window = 1
    service._complete_chat = AsyncMock()
    result = await service.consolidate(SPACE, enforce_cooldown=False)
    assert service._complete_chat.await_count == 0
    assert result["status"] == "error" and storage.objects == before
    assert result["diagnostic"] == _stop("context_window_exhausted", "permanent")


async def test_transient_retries_are_counted_in_the_stop_without_changing_the_budget(monkeypatch):
    # Search: the transient budget itself is owned by the existing retry
    # witnesses. New oracle: the stop reports the retries really spent.
    storage, _, service = _setup(monkeypatch)
    before = dict(storage.objects)
    service._transient_retries = 2
    sleeps = []
    async def no_wait(delay):
        sleeps.append(delay)
    monkeypatch.setattr(asyncio, "sleep", no_wait)
    service._complete_chat = AsyncMock(side_effect=_error("timeout"))
    result = await service.consolidate(SPACE, enforce_cooldown=False)
    assert service._complete_chat.await_count == 3 and sleeps == [60, 120]
    assert result["status"] == "error" and storage.objects == before
    assert result["diagnostic"] == _stop("provider_timeout", "transient", generation=3, transient_retry=2)


def test_stop_description_never_pairs_an_observation_with_another_reason():
    # Search: no witness reaches the defensive finalization-mismatch branch, which
    # replaces the reason of an earlier failed batch. New oracle: the cause and
    # attempts observed for that batch are not reported beside the later reason.
    from live_mem.core.consolidator import _normal_stop_diagnostic

    spent = {"generation": 2, "correction": 1, "transient_retry": 0}
    work = {"acquired": {"notes": 2, "batches": 1}, "remaining": {"notes": 2, "batches": 1}}
    assert _normal_stop_diagnostic(
        "note_finalization_plan_failed", None, cause="provider_timeout", attempts=spent, **work,
    ) == {"cause": "finalization_failed", "category": "unknown", "phase": "finalization", **work}
    assert _normal_stop_diagnostic(
        "metadata_update_failed", None, cause="provider_auth", attempts=spent, **work,
    ) == {"cause": "metadata_update_failed", "category": "unknown", "phase": "finalization", **work}
    # A cause consumed while finalizing is read under its own reason only
    # (PR #2232 R1-F2), and it never brings a batch's attempts with it.
    late = {"metadata_update_failed": "maintenance_paused", "note_delete_failed": "effect_unsettled"}
    assert _normal_stop_diagnostic("metadata_update_failed", None, observed=late, attempts=spent, **work) == {
        "cause": "maintenance_paused", "category": "intervention", "phase": "finalization", **work}
    assert _normal_stop_diagnostic("trash_retention_failed", None, observed=late, **work) == {
        "cause": "storage_failed", "category": "unknown", "phase": "finalization", **work}
    assert _normal_stop_diagnostic("batch_llm_failed", None, observed={"batch_llm_failed": "provider_auth"}, **work)[
        "cause"] == "provider_auth"  # keyed exactly: only a reason's own entry is read
    assert _normal_stop_diagnostic("metadata_update_failed", None, observed={
        "metadata_update_failed": "private provider text"}, **work)["cause"] == "metadata_update_failed"
    # The same observation beside its own reason is kept.
    assert _normal_stop_diagnostic("batch_llm_failed", None, cause="provider_timeout", attempts=spent, **work) == {
        "cause": "provider_timeout", "category": "transient", "phase": "generation", "attempts": spent, **work}
    # A reason outside the closed tables is an unknown cause, never a guess.
    assert _normal_stop_diagnostic("partial_consolidation", None, **work) == {
        "cause": "unknown", "category": "unknown", "phase": "unknown", **work}
    assert _normal_stop_diagnostic("private provider text", None, cause="private provider text") == {
        "cause": "unknown", "category": "unknown", "phase": "unknown"}
    assert _normal_stop_diagnostic(None, None, cause="provider_auth") is None


# ── R1-F1: an exhausted window is deterministic only for the ORIGINAL prompt ──

# Larger than the slack the window leaves after the original prompt.
_OVERSIZED = "x" * 40_000


def _estimated_tokens(messages) -> int:
    return sum(len(message.get("content", "")) for message in messages) // 4


# Search: test_exhausted_context_window_is_a_local_permanent_stop_without_any_request
# covers a window the ORIGINAL prompt exhausts (kept: still permanent). No case
# exhausts the window with the corrective prompt, which replays the sampled
# rejected plan. New oracle (PR #2232 R1-F1): that stop is not proven repeatable,
# keeps an unknown category, and the same original prompt can then succeed.
async def test_window_exhausted_by_the_corrective_prompt_is_not_permanent_and_a_fresh_run_succeeds(monkeypatch):
    storage, notes, service = _setup(monkeypatch)
    # A fixed input fence (#3281) keeps "the unchanged original prompt" exact.
    monkeypatch.setattr("live_mem.core.consolidator._new_prompt_fence", lambda: "f" * 32)
    before = dict(storage.objects)
    service._context_window = 8_000
    # A parsed plan that leaves note 2 without a disposition: a model form
    # fault, so the single correction replays this plan as the assistant turn.
    rejected = _completion(json.dumps(_plan([_edit([1])], synthesis=_OVERSIZED)))
    service._complete_chat = AsyncMock(side_effect=[rejected])

    result = await service.consolidate(SPACE, enforce_cooldown=False)

    original = service._complete_chat.await_args_list[0].args[0]
    assert service._complete_chat.await_count == 1  # the correction was refused locally
    assert _estimated_tokens(original) < service._context_window < _estimated_tokens(original) + len(_OVERSIZED) // 4
    assert result["status"] == "error" and result["failure_reason"] == "batch_llm_failed"
    assert result["diagnostic"] == _stop(
        "correction_window_exhausted", "unknown", generation=2, correction=1)
    assert storage.objects == before and all(note in storage.objects for note in notes)
    assert "xxxx" not in repr(result)

    # A fresh run sends the unchanged original prompt, and this time the model
    # answers with a usable plan: the earlier stop did not describe the job.
    service._complete_chat = AsyncMock(side_effect=[
        _completion(json.dumps(_plan([_edit([1, 2], content="- fresh run")])))])
    fresh = await service.consolidate(SPACE, enforce_cooldown=False)
    assert service._complete_chat.await_args_list[0].args[0] == original
    assert fresh["status"] == "ok" and "diagnostic" not in fresh
    assert fresh["notes_deleted"] == 2 and all(note not in storage.objects for note in notes)


async def test_window_exhausted_while_replaying_an_isolated_note_is_not_permanent(monkeypatch):
    # Search: the isolation witnesses of test_note_disposition use a fake
    # _call_llm and never reach the window check. New oracle (R1-F1 sibling): a
    # note replayed alone exists only after a sampled refusal, and its prompt
    # includes what the previous replayed note just wrote. Its exhaustion is
    # not claimed permanent for the job either.
    storage, notes, service = _setup(monkeypatch)
    service._context_window = 8_000
    service._validation_enabled = False
    omits_note_two = _completion(json.dumps(_plan([_edit([1])])))
    service._complete_chat = AsyncMock(side_effect=[
        omits_note_two, omits_note_two,  # the batch is refused twice, then replayed note by note
        _completion(json.dumps(_plan([_edit([1], content=_OVERSIZED)]))),  # note 1 alone: a large write
    ])

    result = await service.consolidate(SPACE, enforce_cooldown=False)

    assert service._complete_chat.await_count == 3  # note 2 alone was refused locally
    assert result["status"] == "partial" and result["failure_reason"] == "batch_llm_failed"
    assert (result["isolated_batches"], result["failed_batch"], result["failed_note"]) == (1, 1, 2)
    assert result["diagnostic"] == {
        "cause": "correction_window_exhausted", "category": "unknown", "phase": "generation",
        "attempts": {"generation": 1, "correction": 0, "transient_retry": 0},
        "acquired": {"notes": 1, "batches": 0}, "remaining": {"notes": 1, "batches": 1}}
    assert notes[0] not in storage.objects and notes[1] in storage.objects


def test_only_the_original_prompt_of_an_original_batch_makes_window_exhaustion_permanent():
    from hivemind_authority.job_diagnostics import CAUSES
    from live_mem.core.consolidator import _normal_generation_stop_cause

    exhausted = {"status": "error", "reason": "normal_context_window_exhausted"}
    assert _normal_generation_stop_cause(exhausted, original_prompt=True) == "context_window_exhausted"
    assert _normal_generation_stop_cause(exhausted, original_prompt=False) == "correction_window_exhausted"
    assert (CAUSES["context_window_exhausted"], CAUSES["correction_window_exhausted"]) == ("permanent", "unknown")
    # Every other outcome names the same cause whichever prompt was sent.
    for outcome, cause in (
        ({"status": "error", "transient_failure": "timeout"}, "provider_timeout"),
        ({"status": "error", "provider_failure": "auth"}, "provider_auth"),
        ({"status": "error", "reason": "invalid_normal_consolidation_json"}, "model_invalid_json"),
        ({"status": "error", "message": "LLM call failed"}, None),
    ):
        assert _normal_generation_stop_cause(outcome, original_prompt=True) == cause
        assert _normal_generation_stop_cause(outcome, original_prompt=False) == cause
