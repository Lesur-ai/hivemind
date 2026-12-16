"""Product-path proofs: real server, queue, construction, parser and ingestion.

Only the Graph/S3/vector backends and the normalized inference provider are
doubled. The Graph checkpoint methods reuse their existing conditional-write
backend fixture; no construction/pipeline/extractor operation is mocked.
"""
import asyncio
import base64
from collections import Counter
from copy import deepcopy
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from hivemind_inference import ChatResult, EmbeddingResult, InferenceError
from tests.fakes.inference_fakes import make_chat_profile, make_embedding_profile, temporal_unknown_payload
from tests.test_automatic_ontology_state import graph_env, YAML  # noqa: F401


def documents(count):
    result = []
    for i in range(count):
        content = f"Instrument {i} measures temperature with a sensor.".encode()
        result.append({"filename": f"instrument-{i}.md", "source_path": f"manual/{i}.md",
                       "sha256": hashlib.sha256(content).hexdigest(),
                       "content_base64": base64.b64encode(content).decode()})
    return result


@pytest.fixture
def product(graph_env, monkeypatch):
    from hivemind_storage.references import DocumentReferenceResolver
    from mcp_memory import server
    from mcp_memory.auth.context import current_auth
    from mcp_memory.core import automatic_ontology, graph as graph_module
    from mcp_memory.core import inference_runtime, ingest_pipeline, ingest_queue, ontology
    from mcp_memory.core.extractor import ExtractorService
    from mcp_memory.core.embedder import EmbeddingService
    from mcp_memory.core.chunker import SemanticChunker

    from tests.fakes.inference_fakes import enable_occurrence_extraction
    enable_occurrence_extraction(monkeypatch)  # this harness answers the T03 temporal packet
    graph, backend, _ = graph_env
    state = SimpleNamespace(
        calls=[], events=[], stored={}, vectors={}, graph_docs={}, extractions=[],
        structured_catalogue=True, fail_d2=False, invalid_labels=False, require_frozen=False,
        pause_first_extraction=False,
        extraction_entered=asyncio.Event(), extraction_release=asyncio.Event(),
    )
    manager = ontology.OntologyManager(str(
        Path(__file__).resolve().parents[1] / "services/graph-memory/ONTOLOGIES"))
    monkeypatch.setattr(ontology, "_ontology_manager", manager)
    token = current_auth.set({"permissions": ["read", "write"], "memory_ids": ["test"]})

    async def memory(memory_id):
        created = backend.node["created_at"]
        return SimpleNamespace(id=memory_id, name="Synthetic", ontology=backend.node["ontology"],
                               created_at=created.to_native() if hasattr(created, "to_native") else created,
                               ontology_setup_mode=backend.node.get("ontology_setup_mode"),
                               ontology_setup_yaml=backend.node.get("ontology_setup_yaml"))

    async def stats(_):
        return SimpleNamespace(document_count=len(state.graph_docs), entity_count=0, relation_count=0)

    async def by_source(_, path):
        return next((deepcopy(d) for d in state.graph_docs.values() if d["source_path"] == path), None)

    async def by_id(memory_id, doc_id):
        doc = state.graph_docs.get(doc_id)
        return deepcopy(doc) if doc and doc["memory_id"] == memory_id else None

    async def add_document(**kwargs):
        if state.require_frozen:
            frozen = await graph.load_automatic_ontology("test")
            assert frozen["ontology_yaml"] is not None
            assert frozen["checkpoint"]["diagnostics"]["catalogue_sha256"]
            assert "construction" not in frozen["checkpoint"]
            assert backend.node["ontology"].startswith("auto_")
        state.events.append("graph_document")
        state.graph_docs[kwargs["doc_id"]] = {
            "id": kwargs["doc_id"], "source_path": kwargs["source_path"],
            "memory_id": kwargs["memory_id"], "uri": kwargs["uri"],
            "hash": kwargs["doc_hash"], "ingestion_status": kwargs["ingestion_status"],
            "metadata": deepcopy(kwargs.get("metadata")),
        }
        backend.documents = len(state.graph_docs)

    async def enrich(**kwargs):
        state.extractions.append(kwargs["extraction"])
        state.events.append("graph_facts")
        return {"entities_created": len(kwargs["extraction"].entities),
                "relations_created": len(kwargs["extraction"].relations)}

    async def finalize(**kwargs):
        document = state.graph_docs.get(kwargs["doc_id"])
        if document is not None:
            document["ingestion_status"] = kwargs["ingestion_status"]

    async def delete_graph(_, doc_id):
        deleted = state.graph_docs.pop(doc_id, None) is not None
        backend.documents = len(state.graph_docs)
        return {"deleted": deleted, "entities_deleted": 0, "relations_deleted": 0,
                "occurrences_deleted": 0}

    async def has_other_original_reference(memory_id, doc_id, aliases):
        return any(
            doc["memory_id"] == memory_id and doc["id"] != doc_id and doc["uri"] in aliases
            for doc in state.graph_docs.values()
        )

    original_save = graph.save_automatic_ontology
    async def save(*args, **kwargs):
        await original_save(*args, **kwargs)
        state.events.append("freeze" if kwargs.get("ontology_yaml") else "checkpoint")

    graph.get_memory = memory
    graph.get_memory_stats = stats
    graph.get_document = by_id
    graph.get_document_by_source_path = by_source
    graph.add_document = add_document
    graph.add_entities_and_relations = enrich
    graph.update_document_ingestion = finalize
    graph.delete_document = delete_graph
    graph.has_other_original_reference = has_other_original_reference
    graph.save_automatic_ontology = save
    monkeypatch.setattr(graph_module, "get_graph_service", lambda: graph)
    monkeypatch.setattr(automatic_ontology, "get_graph_service", lambda: graph)
    monkeypatch.setattr(server, "_graph_service", graph)  # get_graph() caches across tests

    references = DocumentReferenceResolver(native_bucket="synthetic")

    def generation_key(memory_id, doc_id):
        return references.key(memory_id, f"{memory_id}/documents/by-id/{doc_id}")

    async def upload(**kwargs):
        if state.require_frozen:
            assert "freeze" in state.events
        document_id = kwargs.get("document_id")
        if document_id is None:
            digest = hashlib.sha256(kwargs["content"]).hexdigest()
            key = f"{kwargs['memory_id']}/documents/{digest[:8]}_{kwargs['filename']}"
        else:
            key = generation_key(kwargs["memory_id"], document_id)
        uri = references.reference(key)
        if kwargs.get("archive_token") and uri in state.stored:
            assert state.stored[uri] == kwargs["content"]
            return {"uri": uri, "size_bytes": len(state.stored[uri])}
        state.stored[uri] = kwargs["content"]
        state.events.append("s3_upload")
        return {"uri": uri, "size_bytes": len(kwargs["content"])}

    async def delete(_, uri):
        state.stored.pop(uri)
        state.events.append("s3_rollback")
        return True

    texts = {}  # T04b retained texts, keyed by generation

    async def put_text(memory_id, doc_id, text):
        texts[doc_id] = text
        return f"{memory_id}/extracted_text/{doc_id}.txt"

    async def delete_text(memory_id, doc_id):
        texts.pop(doc_id, None)
        return True

    storage = SimpleNamespace(upload_document=upload, delete_document=delete,
                              references=references, generation_key=generation_key,
                              put_extracted_text=put_text, delete_extracted_text=delete_text,
                              compute_hash=lambda content: hashlib.sha256(content).hexdigest())
    monkeypatch.setattr(server, "get_storage", lambda: storage)
    monkeypatch.setattr(ingest_pipeline, "_storage", lambda: storage)

    async def store_vectors(**kwargs):
        state.vectors[kwargs["doc_id"]] = kwargs["chunks"]
        state.events.append("vectors")
        return len(kwargs["chunks"])
    monkeypatch.setattr(ingest_pipeline, "_vector_store", lambda: SimpleNamespace(store_chunks=store_vectors))

    class Provider:
        async def complete(self, request):
            try:
                packet = json.loads(request.messages[1].content)
            except json.JSONDecodeError:
                packet = None
            if isinstance(packet, dict) and "schema" in packet:
                assert request.retry_policy == "none"
                assert request.reasoning_effort == runtime.config.chat.reasoning_effort
                data = packet["data"]
                if "candidate_assertions" in data:
                    phase = "d2" if "existing_ontology" in data else "d1"
                    state.calls.append(phase)
                    if state.structured_catalogue:
                        schema = json.loads(request.response_schema_json)
                        fields = {"entity_types", "relation_types"}
                        if phase == "d2":
                            fields.add("mode")
                            assert schema["properties"]["mode"] == {"type": "string", "enum": ["complete"]}
                        assert schema["type"] == "object" and schema["additionalProperties"] is False
                        assert set(schema["properties"]) == set(schema["required"]) == fields
                        for field in ("entity_types", "relation_types"):
                            array = schema["properties"][field]
                            assert array["type"] == "array"
                            assert array["items"] == {
                                "type": "object", "additionalProperties": False,
                                "properties": {"name": {"type": "string"}, "description": {"type": "string"}},
                                "required": ["name", "description"],
                            }
                    else:
                        assert request.response_schema_json is None
                    if phase == "d2" and state.fail_d2:
                        raise InferenceError(category="unavailable", role="chat",
                            provider_id="openai-compatible", adapter_id="openai-compatible",
                            retryable=False, correlation_id="synthetic-d2")
                    payload = {
                        "entity_types": [{"name": "Sensor" if phase == "d2" else "Device",
                                          "description": "An identified measuring device."}],
                        "relation_types": [{"name": "MEASURES", "description": "Subject measures object."}],
                    }
                    if phase == "d2":
                        payload["mode"] = "complete"
                else:
                    assert "assertions" in json.loads(request.response_schema_json)["properties"]
                    state.calls.append("open_extract")
                    if state.pause_first_extraction and state.calls == ["open_extract"]:
                        state.extraction_entered.set()
                        await state.extraction_release.wait()
                    payload = {"assertions": [{
                        "subject": "Instrument", "predicate": "measures", "object": "temperature",
                        "polarity": "affirmed", "condition": None,
                        "evidence": [{"passage_id": p["passage_id"]}],
                    } for p in data["passages"]]}
            else:
                shape = json.loads(request.response_schema_json)
                fields = {"entities", "relations"}
                if "TEMPORAL CONTRACT" in request.messages[1].content:
                    fields.update({"occurrences", "temporal_schema_version"})
                assert fields <= shape["properties"].keys()
                state.calls.append("document_extract")
                frozen = await graph.load_automatic_ontology("test")
                entity = (yaml.safe_load(frozen["ontology_yaml"])["entity_types"][0]["name"]
                          if frozen is not None and frozen["ontology_yaml"] else "Device")
                assert f'"{entity}"' in request.messages[0].content
                payload = {
                    "entities": [{"name": "Instrument", "type": "Invented" if state.invalid_labels else entity},
                                 {"name": "Temperature", "type": "Other"}],
                    "relations": [{"from_entity": "Instrument", "to_entity": "Temperature", "type": "RELATED_TO"}],
                    "summary": "Instrument measures temperature.", "key_topics": ["Measurement"],
                }
                for row in payload["entities"] + payload["relations"]:
                    row["description"] = None
                payload = temporal_unknown_payload(payload, request.messages[1].content)
            return ChatResult(text=json.dumps(payload), configured_model="synthetic-chat",
                model_evidence="configured_only", finish_reason="stop",
                input_tokens=10, output_tokens=5, total_tokens=15)

        async def embed(self, request):
            return EmbeddingResult(vectors=tuple((1., 0.) for _ in request.inputs),
                configured_model="synthetic-embedding", model_evidence="configured_only",
                effective_dimensions=2, input_tokens=len(request.inputs), total_tokens=len(request.inputs))

    provider = Provider()
    runtime = SimpleNamespace(config=SimpleNamespace(
        chat=make_chat_profile(configured_model="synthetic-chat", reasoning_effort="low"),
        embedding=make_embedding_profile(configured_model="synthetic-embedding", expected_dimensions=2)),
        chat_provider=lambda: provider, embedding_provider=lambda: provider)
    monkeypatch.setattr(inference_runtime, "get_inference_runtime", lambda: runtime)
    monkeypatch.setattr(automatic_ontology, "get_inference_runtime", lambda: runtime)
    extractor, embedder, chunker = ExtractorService(), EmbeddingService(), SemanticChunker()
    monkeypatch.setattr(ingest_pipeline, "_extractor", lambda: extractor)
    monkeypatch.setattr(ingest_pipeline, "_embedder", lambda: embedder)
    monkeypatch.setattr(ingest_pipeline, "_chunker", lambda: chunker)

    queue = ingest_queue.IngestQueueService()
    state.queue, state.server, state.graph, state.backend = queue, server, graph, backend
    state.runtime = runtime
    monkeypatch.setattr(ingest_queue, "get_ingest_queue", lambda: state.queue)
    yield state
    current_auth.reset(token)


async def submit_and_finish(state, docs, mode):
    response = await state.server.memory_ingest_batch_async("test", docs, ontology=mode)
    assert response["status"] == "ok", response
    # Submission has not run the worker's provider calls; no arbitrary sleep.
    workers = list(state.queue._workers.values())
    if workers:
        await asyncio.wait_for(asyncio.gather(*workers), timeout=15)
    statuses = [await state.queue.get_job(item["job_id"]) for item in response["items"]]
    return response, statuses


@pytest.mark.parametrize("setup_mode", [None, "automatic"])
async def test_first_automatic_batch_reports_pending_then_frozen_ontology(product, monkeypatch, tmp_path, setup_mode):
    # The implicit archive path has no Graph setup; both paths must expose the
    # admitted construction rather than the untouched general library default.
    from neo4j.time import DateTime
    product.backend.node.update(ontology_setup_mode=setup_mode, name="Synthetic",
        created_at=DateTime.from_native(product.backend.node["created_at"]))
    async def vector_info(_):
        return {"state": "missing"}
    monkeypatch.setattr(product.server, "get_vector_store", lambda: SimpleNamespace(get_collection_info=vector_info))
    product.pause_first_extraction = True
    response = await product.server.memory_ingest_batch_async("test", documents(1), ontology="auto" if setup_mode is None else None)
    assert response["status"] == "ok", response
    worker = product.queue._workers["test"]
    try:
        assert product.calls == []
        assert await product.graph.load_automatic_ontology("test") is None
        admitted = await product.server.ontology_get(memory_id="test")
        assert (admitted["kind"], admitted["state"], admitted["can_change"]) == ("automatic", "pending", False)
        await asyncio.wait_for(product.extraction_entered.wait(), timeout=3)
        construction = await product.graph.load_automatic_ontology("test")
        assert construction is None or construction["ontology_yaml"] is None
        pending = await product.server.ontology_get(memory_id="test")
        assert pending["status"] == "ok", pending
        assert (pending["kind"], pending["state"], pending["frozen"]) == ("automatic", "pending", False)
        assert pending["name"] == pending["content"] == ""
        assert pending["usage"] == "empty" and pending["can_change"] is False
        if setup_mode is None:
            snapshot = await product.server._memory_snapshot_ontology("test")
            assert (snapshot["kind"], snapshot["name"], snapshot["state"]) == ("named", "general", "ready")
            # Legacy exports use the default reader, unlike native private
            # snapshots. Exercise both real exporters, never mock this reader.
            from mcp_memory.core.space_snapshot import export_snapshot
            from mcp_memory.core.space_snapshot_records import export_records
            async def export_vectors(_, **limits):
                return {"identity": {}, "points": []}
            async def export_page(_):
                return {"identity": {}, "points": [], "count": 0, "next": None}
            vectors = SimpleNamespace(export_collection=export_vectors, export_snapshot_page=export_page)
            storage = SimpleNamespace(_bucket="synthetic")
            backup = await export_snapshot(product.graph, vectors, storage, "test", product.server._memory_default_ontology)
            assert (backup["ontology"]["kind"], backup["ontology"]["name"], backup["ontology"]["state"]) == ("named", "general", "ready")
            path = tmp_path / "construction.ndjson"
            await export_records(path, product.graph, vectors, storage, "test", product.server._memory_default_ontology)
            header = json.loads(path.read_text().splitlines()[0])["value"]
            assert header["ontology"] == backup["ontology"]
    finally:
        product.extraction_release.set()
        await asyncio.wait_for(worker, timeout=15)
    assert (await product.queue.get_job(response["items"][0]["job_id"]))["status"] == "succeeded"
    ready = await product.server.ontology_get(memory_id="test")
    frozen = await product.graph.load_automatic_ontology("test")
    assert (ready["kind"], ready["state"], ready["frozen"]) == ("automatic", "ready", True)
    assert ready["content"] == frozen["ontology_yaml"]
    assert ready["name"] == "auto_" + hashlib.sha256(ready["content"].encode()).hexdigest()[:16]
    assert ready["usage"] == "used" and ready["can_change"] is False


async def test_chosen_yaml_reaches_pipeline_without_any_calibration(product):
    _, jobs = await submit_and_finish(product, documents(2), YAML)
    assert {job["status"] for job in jobs} == {"succeeded"}
    assert product.calls == ["document_extract", "document_extract"]
    assert await product.graph.load_automatic_ontology("test") is None
    assert product.backend.node["ontology"] == "general"
    assert len(product.graph_docs) == len(product.vectors) == 2
    assert [row.entities[0].type for row in product.extractions] == ["Device", "Device"]
    for row in product.extractions:
        assert row.temporal_schema_version == 1
        assert len(row.occurrences) == 1
        assert row.occurrences[0].occurrence_id.startswith("occ1:")
        assert row.occurrences[0].event_time.status == "unknown"


@pytest.mark.parametrize('authority', ['legacy', 'legacy-cloud-temple', 'browser', 'browser-push', 'browser-checkpoint-lost', 'browser-freeze-lost',
                                          'agent', 'agent-checkpoint-lost', 'agent-freeze-lost',
                                          'agent-document-lost', 'browser-document-lost'])
async def test_automatic_batch_freezes_once_before_document_ingestion(product, monkeypatch, authority):
    tickets = []
    ticket_errors = []
    if authority == 'legacy-cloud-temple':
        product.runtime.config.chat = make_chat_profile(
            provider_id='cloud-temple', endpoint='https://api.ai.cloud-temple.com/v1',
        )
        product.structured_catalogue = True
        authority = 'legacy'
    if authority != 'legacy':
        from mcp_memory.auth import native_reader
        from mcp_memory.auth.context import current_auth
        caller = dict(session_id='s', user_id='u', binding_id='b', space_id='space', memory_id='test',
                      operation='long_push' if authority == 'browser-push' else 'long_ingest_async', level='write')
        if authority.startswith('agent'):
            caller = dict(agent_id='agent', credential_id='credential', association_revision=1,
                          space_id='space', memory_id='test', level='write', ingest=True)
        current_auth.set(dict(type='auth17-bridge' if authority.startswith('agent') else 'auth17-session-bridge',
                              permissions=['read', 'write'], memory_ids=['test'], caller=caller))
        class Ticket:
            confirmed = False
            async def open(self):
                tickets.append(['open'])
                self.events = tickets[-1]
                return self
            async def settled(self, outcome):
                self.events.append(outcome)
                if authority == authority.split('-')[0] + '-' + outcome.get('phase', 'document') + '-lost':
                    return None
                self.confirmed = True
                return {'status': 'settled'}
            async def fenced(self):
                raise AssertionError('successful browser effects must not be fenced')
        monkeypatch.setattr(native_reader, 'caller_commit', lambda bound: Ticket() if bound == caller else None)
        from mcp_memory.auth import session_writer
        original_effect = session_writer.commit_effect
        async def observed_effect(*args):
            try:
                return await original_effect(*args)
            except Exception as error:
                ticket_errors.append(repr(error))
                raise
        monkeypatch.setattr(session_writer, 'commit_effect', observed_effect)
    product.require_frozen = True
    submitted = documents(12)
    provenance = [{"author": {"agent": "qualification"}}]
    for doc in submitted:
        doc["metadata"] = {"authorship_sources": provenance}
    response = await product.server.memory_ingest_batch_async("test", submitted, ontology="auto")
    assert response["status"] == "ok"
    assert product.calls == []
    await asyncio.wait_for(asyncio.gather(*list(product.queue._workers.values())), timeout=15)
    jobs = [await product.queue.get_job(item["job_id"]) for item in response["items"]]
    if authority.endswith('-lost'):
        assert {job['status'] for job in jobs} == {'held'}, jobs
        assert {job['error'] for job in jobs} == {'auth17_ticket_unavailable'}
        if authority.endswith('-document-lost'):
            # Promotion is durable but its Core report is unconfirmed. Keep
            # every active document/source and ID; do not claim completion.
            assert len(product.graph_docs) == len(product.vectors) == len(product.stored) == 12
            assert {job['document_id'] for job in jobs} == set(product.graph_docs)
            assert all(job['current_step'] == 'held' for job in jobs)
            assert product.events.count('freeze') == 1
            assert 's3_rollback' not in product.events
            return
        assert all(job['automatic_ontology']['preparation']['status'] == 'held'
                   and job['automatic_ontology']['preparation']['catalogue_frozen'] is None for job in jobs)
        retained = await product.graph.load_automatic_ontology('test')
        assert retained['checkpoint']
        assert (retained['ontology_yaml'] is not None) == ('freeze' in authority)
        assert not product.graph_docs and not product.vectors and not product.stored
        assert 'graph_document' not in product.events
        return
    assert {job["status"] for job in jobs} == {"succeeded"}, ticket_errors
    assert Counter(product.calls) == {"open_extract": 12, "d1": 1, "d2": 1, "document_extract": 12}
    assert all(row.temporal_schema_version == 1 and len(row.occurrences) == 1 for row in product.extractions)
    assert len({row.occurrences[0].source_ref.doc_id for row in product.extractions}) == 12
    assert product.events.index("freeze") < product.events.index("s3_upload") < product.events.index("graph_document")
    assert product.events.count("freeze") == 1
    frozen = await product.graph.load_automatic_ontology("test")
    assert set(frozen["checkpoint"]) == {"profile_sha256", "diagnostics"}
    attempts = frozen["checkpoint"]["diagnostics"]["usage"]["attempts"]
    assert sum("response_schema_sha256" in attempt for attempt in attempts) == 14
    assert "Instrument 0 measures" not in json.dumps(frozen)
    assert [x["name"] for x in yaml.safe_load(frozen["ontology_yaml"])["entity_types"]] == ["Sensor"]
    assert len(product.graph_docs) == len(product.vectors) == 12
    assert all(d["metadata"]["authorship_sources"] == provenance for d in product.graph_docs.values())
    assert {row.entities[0].type for row in product.extractions} == {"Sensor"}
    assert all(job["ontology_diagnostics"]["relation_related_to"] == {"count": 1, "denominator": 1, "rate": 1.0} for job in jobs)
    if authority != 'legacy':
        phases = Counter(t[-1].get('phase', 'document') for t in tickets)
        assert phases == dict(checkpoint=product.events.count('checkpoint'), freeze=1, document=12)
        assert all(len(t) == 2 and t[0] == 'open' for t in tickets)
        assert [await product.queue.job_owner(item['job_id']) for item in response['items']] == (['agent'] if authority.startswith('agent') else ['user:u']) * 12


async def test_invalid_document_labels_never_reach_graph_or_vectors(product):
    product.invalid_labels = True
    _, jobs = await submit_and_finish(product, documents(12), "auto")
    assert {job["status"] for job in jobs} == {"failed"}
    assert Counter(product.calls)["document_extract"] == 24
    assert product.graph_docs == product.vectors == product.stored == {}
    assert product.events.count("s3_rollback") == 12
    assert "graph_document" not in product.events
    assert (await product.graph.load_automatic_ontology("test"))["ontology_yaml"] is not None
    backup = await product.graph.export_memory_data("test")
    exported = json.loads(backup["memory"]["automatic_ontology_json"])
    assert "construction" not in exported["checkpoint"]
    assert "Instrument 0 measures" not in json.dumps(exported)


async def test_resubmission_recovers_d2_then_reuses_frozen_success_without_calls(product):
    docs = documents(12)
    product.fail_d2 = True
    _, failed = await submit_and_finish(product, docs, "auto")
    assert {job["status"] for job in failed} == {"failed"}
    assert Counter(product.calls) == {"open_extract": 12, "d1": 1, "d2": 1}
    assert product.graph_docs == product.stored == {}
    pending = await product.graph.load_automatic_ontology("test")
    assert pending["ontology_yaml"] is None
    assert "frozen" not in pending["checkpoint"]["construction"]
    assert len(pending["checkpoint"]["construction"]["calls"]) == 13

    # A fresh in-memory queue represents a client retry after service restart.
    from mcp_memory.core import ingest_queue
    product.queue = ingest_queue.IngestQueueService()
    product.fail_d2 = False
    product.require_frozen = True
    _, resumed = await submit_and_finish(product, docs, "auto")
    assert {job["status"] for job in resumed} == {"succeeded"}
    assert Counter(product.calls) == {"open_extract": 12, "d1": 1, "d2": 2, "document_extract": 12}
    calls = list(product.calls)
    frozen = deepcopy(await product.graph.load_automatic_ontology("test"))
    assert "construction" not in frozen["checkpoint"]
    _, repeated = await submit_and_finish(product, docs, "auto")
    assert {job["status"] for job in repeated} == {"skipped"}
    assert product.calls == calls
    assert await product.graph.load_automatic_ontology("test") == frozen


async def test_cancel_during_construction_keeps_admitted_work_and_releases_memory(product, caplog):
    from mcp_memory.core.maintenance import get_maintenance_coordinator
    docs = documents(2)
    product.pause_first_extraction = True
    response = await product.server.memory_ingest_batch_async("test", docs, ontology="auto")
    assert response["status"] == "ok"
    worker = product.queue._workers["test"]
    await asyncio.wait_for(product.extraction_entered.wait(), timeout=3)
    first_id = response["items"][0]["job_id"]
    try:
        cancellation = await product.queue.cancel(first_id)
        assert cancellation["status"] == "cancelling"
    finally:
        product.extraction_release.set()
        await asyncio.wait_for(worker, timeout=10)
    first, second = [await product.queue.get_job(item["job_id"]) for item in response["items"]]
    assert first["status"] == "cancelled"
    assert second["status"] == "failed"
    assert second["error"] == "automatic_ontology_interrupted_resubmit_batch"
    assert product.calls == ["open_extract"]
    assert not any(first_id in record.getMessage() and record.exc_info for record in caplog.records)
    pending = await product.graph.load_automatic_ontology("test")
    assert pending["ontology_yaml"] is None
    assert len(pending["checkpoint"]["construction"]["calls"]) == 1
    assert product.graph_docs == product.vectors == product.stored == {}
    assert await product.queue.is_idle_for_memory("test")
    async with get_maintenance_coordinator().ordinary("test"):
        pass
    _, resumed = await submit_and_finish(product, docs, "auto")
    assert {job["status"] for job in resumed} == {"succeeded"}
    assert Counter(product.calls) == {"open_extract": 2, "d1": 1, "document_extract": 2}


@pytest.mark.parametrize('provider_error', [False, True, 'reference'])
async def test_constructor_failure_categories_reach_every_sibling_job(product, monkeypatch, caplog, provider_error):
    from mcp_memory.core import automatic_ontology
    provider=automatic_ontology.get_inference_runtime().chat_provider()
    original=provider.complete
    async def malformed(request):
        packet=json.loads(request.messages[1].content)
        if 'schema' in packet:
            if provider_error is True:
                raise InferenceError(category='invalid_response', role='chat',
                    provider_id='openai-compatible', adapter_id='openai-compatible',
                    retryable=False, correlation_id='synthetic-preparation-failure', diagnostic='reasoning_only')
            if provider_error == 'reference':
                return ChatResult(text=json.dumps({'assertions': [{
                    'subject': 'PRIVATE SOURCE', 'predicate': 'knows', 'object': None,
                    'polarity': 'affirmed', 'condition': None,
                    'evidence': [{'passage_id': 'unknown'}]}]}), configured_model='synthetic-chat',
                    model_evidence='configured_only', finish_reason='stop')
            return ChatResult(text='{"PRIVATE SOURCE":', configured_model='synthetic-chat',
                              model_evidence='configured_only', finish_reason='stop')
        return await original(request)
    monkeypatch.setattr(provider,'complete',malformed)
    _,jobs=await submit_and_finish(product,documents(4),'auto')
    code = 'inference_invalid_response' if provider_error is True else 'invalid_output'
    reason = None if provider_error is True else 'evidence_failure' if provider_error == 'reference' else 'malformed_json'
    validation = None if provider_error is True else 'evidence_reference_unknown' if provider_error == 'reference' else 'malformed_json'
    assert all(j['status']=='failed' and j['error']==code for j in jobs)
    # #1094 adds the shared batch record beside the two unchanged reasons.
    shared = jobs[0]['automatic_ontology']['preparation']
    assert all(j['automatic_ontology']=={'failure_reason':code,**({'rejection_reason':reason} if reason else {}),
                                         'preparation':shared} for j in jobs)
    assert (shared['scope'], shared['code'], shared['rejection_reason'], shared['resume_action']) == (
        'batch', code, reason, 'resubmit_same_batch')
    assert shared['diagnostic'] == ('reasoning_only' if provider_error is True else None)
    assert shared['validation_reason'] == validation
    if provider_error is True:
        assert shared['correlation_id'] == 'synthetic-preparation-failure'
    else:
        assert shared['correlation_id']  # The rejected completion already has a generated correlation.
    assert 'PRIVATE SOURCE' not in json.dumps(jobs)
    assert 'PRIVATE SOURCE' not in caplog.text
    state=await product.graph.load_automatic_ontology('test')
    assert state['ontology_yaml'] is None
    if provider_error is not True:
        construction = state['checkpoint']['construction']
        assert [a['rejection_reason'] for a in construction['attempts']] == [reason] * 2
        assert [a['validation_reason'] for a in construction['attempts']] == [validation] * 2
        assert 'PRIVATE SOURCE' not in json.dumps(construction['attempts'])
        assert 'PRIVATE SOURCE' in json.dumps(construction['rejected_outputs'])
        backup = await product.graph.export_memory_data('test')
        assert 'PRIVATE SOURCE' in backup['memory']['automatic_ontology_json']
    assert not product.graph_docs and not product.vectors
    if provider_error is not True:
        monkeypatch.setattr(provider, 'complete', original)
        _, resumed = await submit_and_finish(product, documents(4), 'auto')
        assert {job['status'] for job in resumed} == {'succeeded'}
        frozen = await product.graph.load_automatic_ontology('test')
        assert set(frozen['checkpoint']) == {'profile_sha256', 'diagnostics'}
        assert 'PRIVATE SOURCE' not in json.dumps(frozen)


@pytest.mark.parametrize('mode', ['auto', 'frozen'])
@pytest.mark.parametrize('cleanup_failed', [False, True])
@pytest.mark.parametrize('rejection', ['vocabulary', 'endpoints'])
async def test_real_invalid_ingestion_job_is_retried_by_the_system_after_three_cycles(product, monkeypatch, mode, cleanup_failed, rejection, capsys):
    from unittest.mock import AsyncMock
    from live_mem.core.graph_bridge import GraphBridgeService
    from live_mem.core.mid_archive import projection_status
    from tests.test_mid_archive_auto_projection import auto_case
    from tests.test_mid_archive_projection import SPACE, PREIMAGE, TEXT
    from mcp_memory.core import ingest_pipeline

    if mode == 'frozen':
        await submit_and_finish(product, documents(1), 'auto')
    original_docs = deepcopy(product.graph_docs)
    product.invalid_labels = rejection == 'vocabulary'
    if rejection == 'endpoints':
        from contextlib import asynccontextmanager
        from mcp_memory.core import automatic_ontology, graph as graph_module
        from tests.test_long_temporal_graph import _Session, _write_responder
        provider = automatic_ontology.get_inference_runtime().chat_provider()
        original_complete = provider.complete
        unresolved = [True]
        async def missing_endpoint(request):
            try:
                packet = json.loads(request.messages[1].content)
            except json.JSONDecodeError:
                packet = None
            if isinstance(packet, dict) and 'schema' in packet:
                return await original_complete(request)
            product.calls.append('document_extract')
            body = {'entities': [{'name': 'Instrument', 'type': 'Device'}, {'name': 'Temperature', 'type': 'Other'}],
                    'relations': [{'from_entity': 'Instrument',
                                   'to_entity': 'PRIVATE_UNRESOLVED_ENDPOINT' if unresolved[0] else 'Temperature',
                                   'type': 'RELATED_TO'}]}
            if "withdrawn" in json.loads(request.response_schema_json)["properties"]:
                body = {"entities": [], "relations": [], "withdrawn": []}
            else:
                body.update(summary=None, key_topics=[])
                for row in body["entities"] + body["relations"]:
                    row["description"] = None
            return ChatResult(text=json.dumps(body), configured_model='synthetic-chat',
                              model_evidence='configured_only', finish_reason='stop')
        monkeypatch.setattr(provider, 'complete', missing_endpoint)
        # Real Graph endpoint check and mutations; only Bolt records are doubled.
        graph_session = _Session(_write_responder())
        original_session = product.graph.session
        @asynccontextmanager
        async def session():
            async with original_session() as backend_session:
                class Session:
                    async def run(self, query, **params):
                        if 'e:Entity' in query or '(from:Entity' in query:
                            return await graph_session.run(query, **params)
                        return await backend_session.run(query, **params)
                yield Session()
        monkeypatch.setattr(product.graph, 'session', session)
        product.graph.add_entities_and_relations = graph_module.GraphService.add_entities_and_relations.__get__(product.graph)
        async def delete_candidate(memory_id, doc_id):
            assert memory_id == 'test'
            deleted = product.graph_docs.pop(doc_id, None) is not None
            product.backend.documents = len(product.graph_docs)
            return {'deleted': deleted, 'entities_deleted': 0, 'relations_deleted': 0}
        monkeypatch.setattr(product.graph, 'delete_document', delete_candidate)
        monkeypatch.setattr(ingest_pipeline.get_settings(), 'temporal_occurrence_extraction', False)
    if cleanup_failed:
        async def failed_cleanup(memory_id, uri):
            raise RuntimeError("synthetic cleanup unavailable")
        monkeypatch.setattr(ingest_pipeline._storage(), 'delete_document', failed_cleanup)

    storage, _, key, long, now, worker = await auto_case()
    original_capture = await storage.get_json(key)
    if rejection == 'endpoints':
        # The pilot had availability failures first: they cannot spend this budget.
        original_capture.update(failures=4, error='projection_unavailable', next_attempt_at=now[0])
        await storage.put_json(key, original_capture)
    bridge = object.__new__(GraphBridgeService)
    submissions = []
    async def call_tool(name, arguments):
        if name == 'memory_ingest_batch_async':
            response = await product.server.memory_ingest_batch_async(**arguments)
            submissions.append((deepcopy(arguments), response))
            return response
        assert name == 'ingest_job_status'
        return await product.queue.get_job(arguments['job_id'])
    async def destination(_):
        return SimpleNamespace(call_tool=call_tool), 'test', {'ontology': product.backend.node['ontology']}, None
    bridge._resolve_archive_destination = destination
    long.prepare_archive_ingest = AsyncMock(return_value={'status': 'ok', 'ontology_mode': mode})
    long.ingest_archive = bridge.ingest_archive
    long.archive_ingest_status = bridge.archive_ingest_status

    for cycle in range(1, 4):
        await worker.run_space(SPACE)
        workers = list(product.queue._workers.values())
        await asyncio.wait_for(asyncio.gather(*workers), timeout=15)
        jobs = [await product.queue.get_job(item['job_id']) for _, response in submissions
                for item in response['items']]
        code = 'unresolved_relation_endpoints' if rejection == 'endpoints' else 'invalid_output'
        assert jobs and all(j['status'] == 'failed' and j['error'] == code for j in jobs)
        if rejection == 'endpoints':
            assert all('MERGE' not in query for query, _ in graph_session.calls)
            assert 'PRIVATE_UNRESOLVED_ENDPOINT' not in json.dumps(jobs)
        if cleanup_failed:
            assert all(j.get('purge_status') == 'cleanup_pending' and
                       j.get('purge_errors') == [('s3: ' if rejection == 'endpoints' else '') + 'synthetic cleanup unavailable'] for j in jobs)
            assert product.stored  # The real failed rollback retains an S3 orphan.
        else:
            assert all(not j.get('purge_errors') for j in jobs)
        now[0] += 30
        await worker.run_space(SPACE)
        pending = await storage.get_json(key)
        assert pending['error'] == 'invalid_output'
        assert pending['invalid_output_failures'] == cycle
        if rejection == 'endpoints':
            assert pending['failures'] == 4 + cycle
            assert pending['rejection_reason'] == 'unresolved_relation_endpoints'
            assert pending['diagnostic']['phase'] == 'extraction'
            assert pending['diagnostic']['reason'] == 'unresolved_relation_endpoints'
            operational = {'error', 'failures', 'invalid_output_failures', 'rejection_reason', 'diagnostic', 'next_attempt_at', 'jobs', 'completed'}
            assert all(pending[k] == value for k, value in original_capture.items() if k not in operational)
            assert (await projection_status(storage, SPACE))['blocked'] == 1  # failing for long, still retried
        now[0] = pending['next_attempt_at']
    # #3737: the capture is not paused: the system tries it again when its delay is over,
    # with no human action, and the status says when.
    from live_mem.core.mid_archive import retry_delay
    failing = await storage.get_json(key)
    status = await projection_status(storage, SPACE)
    assert status['blocked'] == 1 and status['retrying'] == 1 and status['next_attempt_at'] == failing['next_attempt_at']
    assert failing['next_attempt_at'] > now[0] - 1 and status['failures'] == failing['failures']
    submissions_before = len(submissions)
    now[0] = failing['next_attempt_at'] - 1
    await worker.run_space(SPACE)
    assert len(submissions) == submissions_before  # no provider call before next_attempt_at
    now[0] = failing['next_attempt_at']
    await worker.run_space(SPACE)
    assert len(submissions) > submissions_before
    await asyncio.wait_for(asyncio.gather(*list(product.queue._workers.values())), timeout=15)
    assert retry_delay('invalid_output', failing['failures'] + 1) <= 12 * 3600
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT
    assert product.graph_docs == original_docs
    assert (await product.graph.load_automatic_ontology('test'))['ontology_yaml']
    assert not product.extractions or mode == 'frozen'  # No invalid facts persisted.
    if rejection == 'endpoints':
        from live_mem.core.mid_archive import pending_files
        visible = await pending_files(storage, long, SPACE)
        assert visible['captures'][0]['diagnostic']['reason'] == 'unresolved_relation_endpoints'
        assert visible['captures'][0]['next_attempt_at'] is not None and visible['captures'][0]['blocked'] == 1
        assert 'PRIVATE_UNRESOLVED_ENDPOINT' not in json.dumps(visible)
        captured = capsys.readouterr()
        assert 'PRIVATE_UNRESOLVED_ENDPOINT' not in captured.out + captured.err
        # An explicit retry only schedules: it clears the wait and never ingests.
        retried_at = len(submissions)
        before_retry = await storage.get_json(key)
        assert (await worker.retry_capture(SPACE, PREIMAGE))['resumed'] is True
        resumed = await storage.get_json(key)
        assert all(resumed[k] == before_retry[k] for k in ('documents', 'jobs', 'completed', 'binding_sha256'))
        assert resumed['next_attempt_at'] == 0 and len(submissions) == retried_at
        unresolved[0] = False
        for _ in range(3):  # the failed job of the system retry is recorded first, then the capture is sent again
            await worker.run_space(SPACE)
            await asyncio.wait_for(asyncio.gather(*list(product.queue._workers.values())), timeout=15)
            now[0] += 7200
            if len(submissions) > retried_at:
                break
        assert len(submissions) > retried_at


@pytest.mark.parametrize('mode', ['auto', 'frozen'])
@pytest.mark.parametrize('role,category', [('chat', c) for c in
    ('timeout', 'rate_limited', 'unavailable', 'invalid_response')] + [('embedding', 'timeout')])
@pytest.mark.parametrize('cleanup_failed', [False, True])
async def test_real_inference_ingestion_failure_reaches_archive_policy(
        product, monkeypatch, mode, role, category, cleanup_failed):
    from unittest.mock import AsyncMock
    from live_mem.core.graph_bridge import GraphBridgeService
    from live_mem.core.mid_archive import projection_status
    from tests.test_mid_archive_auto_projection import auto_case
    from tests.test_mid_archive_projection import SPACE, PREIMAGE, TEXT
    from mcp_memory.core import automatic_ontology, ingest_pipeline

    if mode == 'frozen':
        await submit_and_finish(product, documents(1), 'auto')
    original_docs = deepcopy(product.graph_docs)
    provider = automatic_ontology.get_inference_runtime().chat_provider()
    original_complete = provider.complete
    original_embed = provider.embed
    failing = True

    async def complete(request):
        try:
            packet = json.loads(request.messages[1].content)
        except json.JSONDecodeError:
            packet = None
        if failing and role == 'chat' and not (isinstance(packet, dict) and 'schema' in packet):
            raise InferenceError(category=category, role='chat',
                provider_id='openai-compatible', adapter_id='openai-compatible',
                retryable=False, correlation_id='synthetic-document-failure',
                diagnostic='reasoning_only' if category == 'invalid_response' else None)
        return await original_complete(request)
    async def embed(request):
        if failing and role == 'embedding':
            raise InferenceError(category=category, role=role,
                provider_id='openai-compatible', adapter_id='openai-compatible',
                retryable=False, correlation_id='synthetic-document-failure')
        return await original_embed(request)
    monkeypatch.setattr(provider, 'complete', complete)
    monkeypatch.setattr(provider, 'embed', embed)
    original_delete = ingest_pipeline._storage().delete_document
    if cleanup_failed:
        async def failed_cleanup(memory_id, uri):
            raise RuntimeError('synthetic cleanup unavailable')
        monkeypatch.setattr(ingest_pipeline._storage(), 'delete_document', failed_cleanup)

    storage, docs, key, long, now, worker = await auto_case()
    bridge = object.__new__(GraphBridgeService)
    submissions = []
    async def call_tool(name, arguments):
        if name == 'memory_ingest_batch_async':
            response = await product.server.memory_ingest_batch_async(**arguments)
            submissions.append(response)
            return response
        assert name == 'ingest_job_status'
        return await product.queue.get_job(arguments['job_id'])
    async def destination(_):
        return SimpleNamespace(call_tool=call_tool), 'test', {'ontology': product.backend.node['ontology']}, None
    async def archive_document(_, *, source_path):
        # Read the actual persisted fake backend, not an injected success ACK.
        doc = await product.graph.get_document_by_source_path('test', source_path)
        return ({'status': 'ok', 'document': {**doc, 'sha256': doc['hash']}}
                if doc else {'status': 'not_found'})
    bridge._resolve_archive_destination = destination
    long.prepare_archive_ingest = AsyncMock(return_value={'status': 'ok', 'ontology_mode': mode})
    long.ingest_archive = bridge.ingest_archive
    long.archive_ingest_status = bridge.archive_ingest_status
    long.get_archive_document = archive_document

    for cycle in range(1, 4):
        await worker.run_space(SPACE)
        await asyncio.wait_for(asyncio.gather(*list(product.queue._workers.values())), timeout=15)
        jobs = [await product.queue.get_job(item['job_id']) for response in submissions
                for item in response['items']]
        assert jobs and all(j['status'] == 'failed' for j in jobs)
        if category != 'invalid_response':
            assert all(j['error'] == 'inference_' + category for j in jobs)
        assert all(j['inference_error']['category'] == category and
                   j['inference_error']['correlation_id'] == 'synthetic-document-failure' and
                   j['inference_error'].get('diagnostic') == ('reasoning_only' if category == 'invalid_response' else None)
                   for j in jobs)
        if cleanup_failed:
            cleanup_error = ('s3: ' if role == 'embedding' else '') + 'synthetic cleanup unavailable'
            assert all(j.get('purge_status') == 'cleanup_pending' and
                       j.get('purge_errors') == [cleanup_error] for j in jobs), jobs
        now[0] += 30
        await worker.run_space(SPACE)
        pending = await storage.get_json(key)
        assert pending['error'] == ('projection_unavailable' if category == 'invalid_response' or role == 'embedding' else 'inference_' + category)
        assert pending['failures'] == cycle
        detail = (await projection_status(storage, SPACE))['diagnostic']
        assert detail['phase'] == ('embedding' if role == 'embedding' else 'extraction') and detail['category'] == category
        assert detail['correlation_id'] == 'synthetic-document-failure'
        assert detail['reason'] == ('reasoning_only' if category == 'invalid_response' else None)
        assert pending.get('invalid_output_failures', 0) == 0
        now[0] = pending['next_attempt_at']
    assert product.graph_docs == original_docs
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT
    status = await projection_status(storage, SPACE)
    assert status['blocked'] == 1 and status['next_attempt_at'] == pending['next_attempt_at']  # failing, never paused
    if category != 'timeout' or role == 'embedding':
        # Transient categories preserve the existing backoff and stay retryable.
        before = len(submissions)
        if role == 'embedding':
            worker = type(worker)(storage=storage, long_engine=long, registry=worker.registry,
                                  locks=worker.locks, clock=lambda: now[0])
            failing = False
            monkeypatch.setattr(ingest_pipeline._storage(), 'delete_document', original_delete)
        await worker.run_space(SPACE)
        await asyncio.wait_for(asyncio.gather(*list(product.queue._workers.values())), timeout=15)
        assert len(submissions) > before
        if role == 'embedding':
            now[0] += 4000
            await worker.run_space(SPACE)
            assert await storage.get(key) is None
        return

    before = deepcopy(pending)
    submission_count = len(submissions)
    worker = type(worker)(storage=storage, long_engine=long, registry=worker.registry,
                          locks=worker.locks, clock=lambda: now[0])
    # #3737: a timeout is not a pause: it waits for its (long) delay and is then tried by the system.
    from live_mem.core.mid_archive import retry_delay
    assert status['next_attempt_at'] == before['next_attempt_at'] > 0
    now[0] = before['next_attempt_at'] - 1
    await worker.run_space(SPACE)
    assert len(submissions) == submission_count and await storage.get_json(key) == before  # no call before the time
    now[0] = before['next_attempt_at']
    await worker.run_space(SPACE)
    assert len(submissions) > submission_count  # tried again with no human action
    await asyncio.wait_for(asyncio.gather(*list(product.queue._workers.values())), timeout=15)
    assert retry_delay('inference_timeout', 4) == 240 and retry_delay('inference_timeout', 99) == 12 * 3600
    # An explicit retry clears the wait and only schedules: it never ingests.
    submission_count = len(submissions)
    before = await storage.get_json(key)
    assert (await worker.retry_capture(SPACE, PREIMAGE))['resumed'] is True
    assert len(submissions) == submission_count
    after = await storage.get_json(key)
    for field in ('documents', 'jobs', 'completed', 'binding_sha256', 'preimage_id'):
        assert after[field] == before[field]
    assert after['failures'] == 0 and after['error'] is None and after['next_attempt_at'] == 0
    failing = False
    monkeypatch.setattr(ingest_pipeline._storage(), 'delete_document', original_delete)
    # Let real ingestion succeed and acknowledge every exact persisted source.
    for _ in range(len(docs) + 3):
        await worker.run_space(SPACE)
        await asyncio.wait_for(asyncio.gather(*list(product.queue._workers.values())), timeout=15)
        now[0] += 4000
        if await storage.get(key) is None:
            break
    assert await storage.get(key) is None
    assert len(product.graph_docs) == len(original_docs) + len(docs)
    assert await storage.get('_backups/' + PREIMAGE + '/bank/nested/progress.md') == TEXT
    assert product.events.count('freeze') == 1  # Resume never rebuilds the ontology.
