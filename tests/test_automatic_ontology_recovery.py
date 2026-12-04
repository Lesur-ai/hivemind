"""Shared automatic-preparation failures resume explicitly without replay (#1094).

The real queue, ``AutomaticOntologyBatch.prepare`` and constructor run against
an in-memory Graph state and scripted providers; the native tests reach the
real Anthropic adapter through the loopback emulator. No network, no real
provider, synthetic corpus only.
"""
import asyncio
import json
import logging
import re
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from types import SimpleNamespace

import pytest

from hivemind_inference.errors import InferenceError
from hivemind_inference.records import ChatResult
from tests.test_automatic_ontology_construction import string_values

CREATED = datetime(2026, 10, 20, tzinfo=timezone.utc)
SOURCE_MARK = "Pump-synthetic-1094"
MALFORMED = '{"assertions": [{"evidence">[]}]}'
CATALOGUE = {"entity_types": [{"name": "Equipment", "description": "Plant equipment."}],
             "relation_types": [{"name": "FEEDS", "description": "Subject feeds object."}]}


def doc(i):
    content = f"{SOURCE_MARK} {i} feeds tank {i}. Valve {i} isolates it.".encode()
    return {"filename": f"d{i}.md", "source_path": f"plant/d{i}.md", "content": content,
            "sha256": sha256(content).hexdigest()}


DOCS = [doc(i) for i in range(3)]


def answer(packet, extra_evidence=None):
    """A valid extraction or catalogue for the request's own passage ids."""
    data = packet["data"]
    if "candidate_assertions" in data:
        return dict(CATALOGUE, **({"mode": "complete"} if "existing_ontology" in data else {}))
    evidence = {"passage_id": data["passages"][0]["passage_id"], **(extra_evidence or {})}
    return {"assertions": [{"subject": "Pump", "predicate": "feeds", "object": "tank",
                            "polarity": "affirmed", "condition": None, "evidence": [evidence]}]}


def text(value, finish="stop"):
    return ChatResult(text=value, configured_model="synthetic", model_evidence="configured_only",
                      finish_reason=finish, input_tokens=3, output_tokens=2, total_tokens=5)


def error(category, retryable=False, correlation_id="corr-1094"):
    return InferenceError(category=category, role="chat", provider_id="openai-compatible",
                          adapter_id="openai-compatible", retryable=retryable,
                          correlation_id=correlation_id)


class Provider:
    """Scripted chat provider; ``script(n, packet)`` returns a result or raises."""

    def __init__(self, script=None):
        self.script = script or (lambda n, packet: text(json.dumps(answer(packet))))
        self.packets = []

    async def complete(self, request):
        packet = json.loads(request.messages[1].content)
        self.packets.append(packet)
        step = self.script(len(self.packets), packet)
        if asyncio.iscoroutine(step):
            step = await step
        if isinstance(step, BaseException):
            raise step
        return step


class Graph:
    """Memory-node automatic state with the freeze immutability of GraphService."""

    def __init__(self, state=None):
        self.state = deepcopy(state)
        self.fail_save = None

    async def get_memory(self, memory_id):
        return SimpleNamespace(created_at=CREATED, ontology="general")

    async def get_memory_stats(self, memory_id):
        return SimpleNamespace(document_count=0, entity_count=0, relation_count=0)

    async def load_automatic_ontology(self, memory_id):
        return deepcopy(self.state)

    async def save_automatic_ontology(self, memory_id, *, expected_created_at, batch_fingerprint,
                                      checkpoint, ontology_yaml=None):
        if self.fail_save and self.fail_save(checkpoint):
            raise OSError("synthetic storage failure")
        candidate = {"batch_fingerprint": batch_fingerprint, "checkpoint": deepcopy(checkpoint),
                     "ontology_yaml": ontology_yaml}
        if self.state and self.state["ontology_yaml"] is not None and self.state != candidate:
            raise ValueError("automatic ontology catalogue is already frozen")
        self.state = candidate


@pytest.fixture
def env(monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env, make_chat_profile
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core import automatic_ontology, ingest_queue
    from mcp_memory.core import graph as graph_module
    from mcp_memory.core.maintenance import reset_maintenance_coordinator_for_tests
    reset_maintenance_coordinator_for_tests()
    ctx = SimpleNamespace(graph=Graph(), provider=Provider(), profile=make_chat_profile(),
                          runtime=None, ingested=set(), writes=[], module=ingest_queue)
    monkeypatch.setattr(graph_module, "get_graph_service", lambda: ctx.graph)
    monkeypatch.setattr(automatic_ontology, "get_graph_service", lambda: ctx.graph)
    monkeypatch.setattr(automatic_ontology, "get_inference_runtime", lambda: ctx.runtime or SimpleNamespace(
        config=SimpleNamespace(chat=ctx.profile), chat_provider=lambda: ctx.provider))

    async def resolve(memory_id, source_path, sha, replace_existing):
        if (source_path, sha) in ctx.ingested:
            return {"action": "skip", "norm_source_path": source_path, "reason": "unchanged",
                    "existing": {"id": "doc-" + source_path}}
        return {"action": "ingest", "norm_source_path": source_path, "reason": "new"}

    async def pipeline(**kwargs):
        key = (kwargs["source_path"], kwargs["doc_hash"])
        assert key not in ctx.ingested, "a document was written twice"
        ctx.ingested.add(key)
        ctx.writes.append(kwargs)
        return {"status": "ok", "document_id": "doc-" + kwargs["source_path"]}

    monkeypatch.setattr(ingest_queue, "resolve_ingestion", resolve)
    monkeypatch.setattr(ingest_queue, "run_ingest_pipeline", pipeline)
    yield ctx
    reset_maintenance_coordinator_for_tests()


async def run(ctx, docs=DOCS, queue=None):
    queue = queue or ctx.module.IngestQueueService()
    await queue.submit_automatic_batch(memory_id="m", documents=deepcopy(docs), batch_id="b",
                                       replace_existing=False, requested_by="tester")
    if worker := queue._workers.get("m"):
        await worker
    return [queue._job_payload(job) for job in queue._jobs.values()]


def preparation(jobs):
    records = [job["automatic_ontology"]["preparation"] for job in jobs]
    assert all(record == records[0] for record in records), "one shared batch record"
    return records[0]


def attempts(ctx):
    return ctx.graph.state["checkpoint"]["construction"]["attempts"]


def expect(record, **fields):
    assert set(record) == {
        "status", "scope", "phase", "code", "category", "diagnostic", "rejection_reason", "validation_reason",
        "correlation_id", "response_sha256", "logical_call_sha256", "logical_call_attempts",
        "admitted_calls", "catalogue_frozen", "resumable", "resume_action"}
    fields.setdefault("diagnostic", None)  # #1372: only a provider failure carries one
    fields.setdefault("validation_reason", None)
    assert {k: record[k] for k in fields} == fields
    assert record["status"] == "failed" and record["scope"] == "batch"


async def test_overload_fails_batch_once_then_explicit_resubmission_resumes(env, caplog):
    env.provider = Provider(lambda n, packet: error("unavailable", correlation_id="corr-529")
                            if n == 2 else text(json.dumps(answer(packet))))
    with caplog.at_level(logging.WARNING):
        jobs = await run(env)
    assert [(job["status"], job["error"]) for job in jobs] == [("failed", "inference_unavailable")] * 3
    record = preparation(jobs)
    expect(record, phase="extraction", code="inference_unavailable", category="unavailable",
           correlation_id="corr-529", logical_call_attempts=1, admitted_calls=1,
           catalogue_frozen=False, resumable=True, resume_action="resubmit_same_batch",
           rejection_reason=None, response_sha256=None)
    assert re.fullmatch(r"[0-9a-f]{64}", record["logical_call_sha256"])
    assert env.writes == []  # the boundary: nothing reaches document ingestion
    assert [(row["status"], row.get("correlation_id")) for row in attempts(env)][1] == (
        "inference_unavailable", "corr-529")
    batch_lines = [r for r in caplog.records if "whole batch" in r.getMessage()]
    assert len(batch_lines) == 1
    assert not any(r.exc_info for r in caplog.records if r.name.startswith("mcp_memory"))
    assert SOURCE_MARK not in caplog.text and SOURCE_MARK not in json.dumps(jobs)

    admitted = env.provider.packets[0]["data"]["source_id"]
    env.provider = Provider()
    jobs = await run(env)
    assert {job["status"] for job in jobs} == {"succeeded"}
    assert len(env.provider.packets) == 3  # two remaining extractions and the catalogue
    assert admitted not in [packet["data"].get("source_id") for packet in env.provider.packets]
    assert sorted(write["source_path"] for write in env.writes) == [d["source_path"] for d in DOCS]
    assert {write["ontology"] for write in env.writes} == {env.graph.state["ontology_yaml"]}

    async def forbidden(*_):
        raise AssertionError("a frozen preparation was replayed")
    env.provider = Provider(lambda n, packet: forbidden())
    jobs = await run(env)
    assert {job["status"] for job in jobs} == {"skipped"}
    assert len(env.writes) == 3 and env.provider.packets == []


async def test_off_schema_then_malformed_correction_is_rejected_then_resumed(env, caplog):
    def script(n, packet):
        if n == 1:
            return text(json.dumps(answer(packet, {"passage_id_note": "x", "passage_id2": "y"})))
        return text(MALFORMED) if n == 2 else text(json.dumps(answer(packet)))
    env.provider = Provider(script)
    jobs = await run(env)
    assert {job["error"] for job in jobs} == {"invalid_output"}
    # MID archive projection reads this whitelisted top-level reason.
    assert {job["automatic_ontology"]["rejection_reason"] for job in jobs} == {"malformed_json"}
    expect(preparation(jobs), phase="extraction", code="invalid_output", category=None,
           rejection_reason="malformed_json", validation_reason="malformed_json", logical_call_attempts=2, admitted_calls=0,
           response_sha256=sha256(MALFORMED.encode()).hexdigest(), resumable=True,
           resume_action="resubmit_same_batch", catalogue_frozen=False)
    first, correction = attempts(env)
    assert (first["status"], first["rejection_reason"]) == ("rejected", "schema_failure")
    assert (correction["status"], correction["rejection_reason"]) == ("rejected", "malformed_json")
    assert correction["correction_of"] == {"request_sha256": first["request_sha256"],
                                           "rejection_reason": "schema_failure", "validation_reason": "extraction_schema"}
    assert "correction_of" not in first
    construction = env.graph.state['checkpoint']['construction']
    [private] = construction['rejected_outputs'].values()
    assert len(private) == 2 and private[-1]['text'] == MALFORMED
    assert all(sha256(row['text'].encode()).hexdigest() == row['response_sha256'] for row in private)
    public = deepcopy(env.graph.state)
    del public['checkpoint']['construction']['rejected_outputs']
    assert not any(MALFORMED in value for value in string_values([public, jobs]))
    assert MALFORMED not in caplog.text
    assert env.writes == []

    env.provider = Provider()
    jobs = await run(env)
    assert {job["status"] for job in jobs} == {"succeeded"}
    assert len(env.writes) == 3


@pytest.mark.parametrize("failure, code, action, phase", [
    (lambda: error("auth"), "inference_auth", "correct_cause_then_resubmit_same_batch", "extraction"),
    (lambda: error("content_rejected"), "inference_content_rejected", None, "extraction"),
    (lambda: text("", finish="other"), "inference_incomplete",
     "correct_cause_then_resubmit_same_batch", "extraction"),
    pytest.param(lambda: error("content_rejected"), "inference_content_rejected", None,
                 "catalogue", id="catalogue-refusal"),
])
async def test_persistent_provider_failure_is_classified_and_never_retried(env, failure, code, action, phase):
    def respond(n, packet):
        is_catalogue = "candidate_assertions" in packet["data"]
        if is_catalogue == (phase == "catalogue"):
            return failure()
        return text(json.dumps(answer(packet)))

    env.provider = Provider(respond)
    jobs = await run(env)
    assert {job["error"] for job in jobs} == {code}
    expect(preparation(jobs), code=code, phase=phase, resumable=action is not None,
           resume_action=action, logical_call_attempts=1)
    assert len(env.provider.packets) == (len(DOCS) + 1 if phase == "catalogue" else 1)
    assert env.graph.state["ontology_yaml"] is None and env.writes == []


async def test_retry_bound_exhaustion_reports_cumulative_attempts(env, monkeypatch):
    from mcp_memory.core import ontology_construction
    async def no_wait(_):
        pass
    monkeypatch.setattr(ontology_construction.asyncio, "sleep", no_wait)
    env.provider = Provider(lambda n, packet: error("rate_limited", retryable=True))
    jobs = await run(env)
    expect(preparation(jobs), code="inference_rate_limited", category="rate_limited",
           logical_call_attempts=4, resumable=True, resume_action="resubmit_same_batch")
    assert len(env.provider.packets) == 4
    jobs = await run(env)  # each explicit resubmission gets one more bounded run
    assert preparation(jobs)["logical_call_attempts"] == 8
    assert len(env.provider.packets) == 8


async def test_identity_change_or_tampered_checkpoint_is_terminal_without_inference(env):
    env.provider = Provider(lambda n, packet: error("unavailable") if n == 2
                            else text(json.dumps(answer(packet))))
    await run(env)
    saved = deepcopy(env.graph.state)
    env.provider = Provider(lambda n, packet: pytest.fail("a refused resumption reached inference"))

    env.profile = replace(env.profile, configured_model="another-model")
    jobs = await run(env)
    expect(preparation(jobs), code="automatic_ontology_profile_changed", phase="checkpoint",
           resumable=False, resume_action=None, catalogue_frozen=False)

    env.profile = replace(env.profile, configured_model="test-chat-model")
    construction = env.graph.state["checkpoint"]["construction"]
    call = next(iter(construction["calls"].values()))
    call["payload"]["assertions"][0]["subject"] = "Tampered"
    jobs = await run(env)
    expect(preparation(jobs), code="checkpoint_admitted_output_invalid", phase="checkpoint",
           resumable=False, resume_action=None)
    assert env.provider.packets == [] and env.writes == []

    env.graph.state = saved
    env.provider = Provider()
    assert {job["status"] for job in await run(env)} == {"succeeded"}


async def test_storage_failure_before_a_call_stops_before_paid_work(env):
    # Fail the write-ahead receipt of the second logical call.
    env.graph.fail_save = lambda checkpoint: len(checkpoint.get("construction", {}).get("attempts", [])) == 2
    jobs = await run(env)
    expect(preparation(jobs), code="automatic_ontology_state_or_storage_failed",
           phase="construction", resumable=True,
           resume_action="correct_cause_then_resubmit_same_batch", admitted_calls=1)
    assert len(env.provider.packets) == 1


async def test_cancelled_preparation_is_resumable_and_reuses_completed_calls(env):
    gate, entered = asyncio.Event(), asyncio.Event()
    async def blocked(packet):
        entered.set()
        await gate.wait()
        return text(json.dumps(answer(packet)))
    env.provider = Provider(lambda n, packet: blocked(packet) if n == 2 else text(json.dumps(answer(packet))))
    queue = env.module.IngestQueueService()
    task = asyncio.create_task(run(env, queue=queue))
    await asyncio.wait_for(entered.wait(), timeout=5)
    running = next(job for job in queue._jobs.values() if job.status == "running")
    await queue.cancel(running.job_id)
    gate.set()
    jobs = await task
    assert sorted(job["status"] for job in jobs) == ["cancelled", "failed", "failed"]
    assert {job.get("error") for job in jobs if job["status"] == "failed"} == {
        "automatic_ontology_interrupted_resubmit_batch"}
    expect(preparation(jobs), code="automatic_ontology_interrupted_resubmit_batch",
           resumable=True, resume_action="resubmit_same_batch", admitted_calls=2)

    env.provider = Provider()
    assert {job["status"] for job in await run(env)} == {"succeeded"}
    assert len(env.provider.packets) == 2  # the last extraction and the catalogue


async def test_restart_during_a_call_keeps_a_durable_ambiguous_receipt(env):
    gate, entered = asyncio.Event(), asyncio.Event()
    async def in_flight():
        entered.set()
        await gate.wait()
    env.provider = Provider(lambda n, packet: in_flight() if n == 2 else text(json.dumps(answer(packet))))
    task = asyncio.create_task(run(env))
    await asyncio.wait_for(entered.wait(), timeout=5)
    # The process stops here: only already-durable Graph state survives.
    durable = deepcopy(env.graph.state)
    pending = durable["checkpoint"]["construction"]["attempts"]
    assert [row["status"] for row in pending] == ["admitted", "interrupted"]
    assert pending[1]["input_tokens"] is None
    lost_request = pending[1]["request_sha256"]
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    env.graph = Graph(durable)  # restart: fresh queue, durable checkpoint only
    env.provider = Provider()
    jobs = await run(env)
    assert {job["status"] for job in jobs} == {"succeeded"}
    assert len(env.provider.packets) == 3  # the ambiguous call is requested again
    usage = jobs[0]["automatic_ontology"]["usage"]
    assert usage["attempts"][1]["request_sha256"] == lost_request
    assert usage["attempts"][1]["status"] == "interrupted"
    assert usage["total_tokens"] is None  # never understated as exhaustive


def test_unknown_failure_code_is_never_resumable(env):
    from mcp_memory.core.automatic_ontology import AutomaticOntologyBatch
    batch = AutomaticOntologyBatch(CREATED.isoformat(), "a" * 64, [])
    batch._record_failure("future_unclassified_code", "construction", {}, None, None)
    record = batch.diagnostics["preparation"]
    assert (record["resumable"], record["resume_action"], record["catalogue_frozen"]) == (False, None, None)


# --- Native Anthropic adapter through the loopback emulator -----------------

def native_profile(endpoint):
    from hivemind_inference.profiles import ResolvedChatProfile
    profile = ResolvedChatProfile(
        provider_id="anthropic", adapter_id="anthropic", endpoint="https://api.anthropic.com",
        api_key="emulated-anthropic-key", configured_model="emulated-anthropic-model",
        context_window=200_000, max_output_tokens=4096, temperature=None)
    object.__setattr__(profile, "endpoint", endpoint)
    return profile


def native(step=None):
    """Emulator entry answering a native request from its own packet."""
    from tests.fakes.inference_emulator import anthropic_message_payload
    def entry(record):
        packet = json.loads(record["json"]["messages"][0]["content"])
        return step(packet) if step else {"body": anthropic_message_payload(json.dumps(answer(packet)))}
    return entry


OVERLOADED = {"status": 529, "body": {"type": "error", "error": {
    "type": "overloaded_error", "message": "Overloaded"}}}


@pytest.mark.parametrize("failing", ["overloaded", "malformed_correction"])
async def test_native_anthropic_failure_then_resubmission_recovers(env, failing):
    from tests.fakes.inference_emulator import InferenceEmulator, anthropic_message_payload
    from tests.fakes.inference_fakes import make_runtime
    if failing == "overloaded":
        first = [native(), native(lambda packet: OVERLOADED)]
    else:
        first = [native(lambda packet: {"body": anthropic_message_payload(
                     json.dumps(answer(packet, {"passage_id_note": "x"})))}),
                 native(lambda packet: {"body": anthropic_message_payload(MALFORMED)})]
    async with InferenceEmulator(first + [native() for _ in range(4)]) as emulator:
        env.runtime = make_runtime(chat=native_profile(emulator.url))
        try:
            jobs = await run(env)
            record = preparation(jobs)
            if failing == "overloaded":
                assert len(emulator.requests) == 2  # HTTP 5xx: one attempt (ADR-0027)
                expect(record, code="inference_unavailable", category="unavailable",
                       admitted_calls=1, resumable=True)
                assert re.fullmatch(r"[A-Za-z0-9._-]{1,128}", record["correlation_id"])
            else:
                assert len(emulator.requests) == 2  # one bounded correction
                expect(record, code="invalid_output", rejection_reason="malformed_json",
                       validation_reason="malformed_json", admitted_calls=0, resumable=True)
            assert env.writes == []
            jobs = await run(env)
        finally:
            await env.runtime.aclose()
    assert {job["status"] for job in jobs} == {"succeeded"}
    assert len(env.writes) == 3
    assert len(emulator.requests) == (5 if failing == "overloaded" else 6)


async def test_construction_of_another_auth_mode_epoch_leaves_no_durable_effect(env, monkeypatch):
    """Hivemind LOCAL-2 (#756): an off submission whose epoch moves while the
    shared catalogue is being built writes no checkpoint and no frozen
    catalogue, and every job of the batch is held, never ingested."""
    from hivemind_identity import local_mode_values as values
    from mcp_memory.auth import local_mode_gate

    origin = "44444444-4444-4444-8444-444444444444"
    submission = values.submission("claude", origin, 1)
    records = iter([1] + [2] * 50)  # Current at job start, moved during construction.
    monkeypatch.setattr(local_mode_gate, "_read_record", lambda: values.ModeRecord(
        "off", next(records), origin, (), "2026-10-28T00:00:00Z", None).to_bytes())
    docs = [dict(d, metadata={"hivemind_submission": submission}) for d in DOCS]
    jobs = await run(env, docs=docs)
    assert [(job["status"], job["error"]) for job in jobs] == [("held", "mode_changed")] * 3
    assert env.graph.state is None  # No checkpoint and no catalogue freeze.
    assert env.writes == []


async def test_construction_at_the_current_epoch_still_freezes_and_ingests(env, monkeypatch):
    from hivemind_identity import local_mode_values as values
    from mcp_memory.auth import local_mode_gate

    origin = "44444444-4444-4444-8444-444444444444"
    monkeypatch.setattr(local_mode_gate, "_read_record", lambda: values.ModeRecord(
        "off", 1, origin, (), "2026-10-28T00:00:00Z", None).to_bytes())
    docs = [dict(d, metadata={"hivemind_submission": values.submission("claude", origin, 1)})
            for d in DOCS]
    jobs = await run(env, docs=docs)
    assert {job["status"] for job in jobs} == {"succeeded"}
    assert env.graph.state["ontology_yaml"] is not None


async def test_catalogue_freeze_rechecks_the_epoch_after_construction(env, monkeypatch):
    """The freeze is its own durable effect: an epoch moved after the last
    checkpoint still prevents it (Hivemind LOCAL-2 #756)."""
    from hivemind_identity import local_mode_values as values
    from mcp_memory.auth import local_mode_gate
    from mcp_memory.core import ontology_construction

    origin = "44444444-4444-4444-8444-444444444444"
    epoch = {"value": 1}
    monkeypatch.setattr(local_mode_gate, "_read_record", lambda: values.ModeRecord(
        "off", epoch["value"], origin, (), "2026-10-28T00:00:00Z", None).to_bytes())
    real = ontology_construction.construct_ontology

    async def construct_then_move(*args, **kwargs):
        result = await real(*args, **kwargs)
        epoch["value"] = 2  # Between the last checkpoint and the freeze.
        return result

    monkeypatch.setattr(ontology_construction, "construct_ontology", construct_then_move)
    docs = [dict(d, metadata={"hivemind_submission": values.submission("claude", origin, 1)})
            for d in DOCS]
    jobs = await run(env, docs=docs)
    assert [(job["status"], job["error"]) for job in jobs] == [("held", "mode_changed")] * 3
    assert env.graph.state is not None and env.graph.state["ontology_yaml"] is None
    assert env.writes == []
