"""End to end: a relative fact keeps its anchor and proof from ingestion to long_query (T05 / #922).

Real: extractor parser, source scopes, chunker, annotation, ingestion pipeline,
vector store on a local Qdrant, ``memory_query`` rendering, restart, export and
import, and the maintenance reindex. Doubled: the chat provider (a controlled
structural oracle: it proves preservation, never that a model chose the right
anchor), the embedding provider, Neo4j and S3 transports.
"""
import asyncio
import copy
import hashlib
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from qdrant_client import QdrantClient

from tests.fakes.inference_fakes import make_embedding_profile
from tests.test_mid_archive_bridge import archive_case  # noqa: F401  (fixture)
from tests.test_mid_archive_retrieval import retrieval_case  # noqa: F401  (fixture)
from tests.test_automatic_ontology_state import YAML
from tests.test_long_temporal_extraction import TEXT, response
from tests.test_ontology_closed_vocabulary import extractor, payload  # noqa: F401  (fixture)
from tests.test_p13_qdrant_reindex import (
    _FakeGraph, _FakeStorage, _alias_map, _embedding_result, _fix_operation_id, _seed_legacy, _service,
)

MEMORY = "memory-a"
FILENAME = "sessions.md"


@pytest.fixture(autouse=True)
def _maintenance():
    from mcp_memory.core.maintenance import reset_maintenance_coordinator_for_tests
    reset_maintenance_coordinator_for_tests()
    yield
    reset_maintenance_coordinator_for_tests()


@pytest.fixture
def profile():
    return make_embedding_profile(expected_dimensions=3)


class Embedder:
    """Deterministic vectors from the embedded string only."""

    def __init__(self):
        self.inputs = []

    async def embed_texts_result(self, texts):
        self.inputs.extend(texts)
        return _embedding_result(list(texts))

    async def embed_query_result(self, query):
        return _embedding_result([query])


class World:
    """Fake Neo4j and S3 holding exactly what the real pipeline hands them."""

    def __init__(self):
        from hivemind_storage.references import DocumentReferenceResolver
        from mcp_memory.core.graph import GraphService
        self.references = DocumentReferenceResolver(native_bucket="test-bucket")
        self.normalize_source_path = GraphService.normalize_source_path
        self.documents, self.extractions, self.texts, self.objects, self.originals = {}, {}, {}, {}, {}

    # graph
    async def get_memory(self, memory_id):
        return SimpleNamespace(ontology="general")

    async def get_document(self, memory_id, doc_id):
        return await self.get_document_details(memory_id=memory_id, doc_id=doc_id)

    async def has_other_original_reference(self, memory_id, doc_id, aliases):
        return any(d["memory_id"] == memory_id and key != doc_id and d["uri"] in aliases
                   for key, d in self.documents.items())

    async def add_document(self, **fields):
        self.documents[fields["doc_id"]] = dict(fields)

    async def add_entities_and_relations(self, *, memory_id, doc_id, extraction):
        self.extractions[doc_id] = extraction
        return {"entities_created": 0, "entities_merged": 0, "relations_created": 0, "relations_merged": 0}

    async def update_document_ingestion(self, *, doc_id, **fields):
        self.documents[doc_id].update(fields)

    async def get_active_doc_ids(self, memory_id):
        return [d for d, f in self.documents.items()
                if f.get("memory_id") == memory_id and f.get("ingestion_status") == "succeeded"]

    async def get_documents_meta(self, memory_id, doc_ids):
        return {d: {"source_path": self.documents[d].get("source_path"),
                    "ingested_at": "2026-10-15T08:00:00Z"} for d in doc_ids if d in self.documents}

    async def search_entities(self, *_args, **_kwargs):
        return []

    # storage
    @staticmethod
    def compute_hash(content):
        return hashlib.sha256(content).hexdigest()

    def generation_key(self, memory_id, document_id):
        return self.references.key(memory_id, f"{memory_id}/documents/by-id/{document_id}")

    async def upload_document(self, *, memory_id, filename, content, metadata=None,
                              document_id, archive_token=None):
        digest = hashlib.sha256(content).hexdigest()
        key = self.generation_key(memory_id, document_id)
        if archive_token and key in self.originals:
            assert self.originals[key] == content
            return {"uri": self.objects[key]["uri"], "size_bytes": len(content)}
        self.originals[key] = content
        self.objects[key] = {"key": key, "uri": f"s3://test-bucket/{key}", "size_bytes": len(content),
                             "metadata": {"memory_id": memory_id, "original_filename": filename, "doc_hash": digest}}
        return {"uri": self.objects[key]["uri"], "size_bytes": len(content)}

    async def put_extracted_text(self, memory_id, doc_id, text):
        self.texts[doc_id] = text
        return f"{memory_id}/extracted_text/{doc_id}.txt"

    async def read_extracted_text(self, memory_id, doc_id, record):
        text = self.texts[doc_id]
        if hashlib.sha256(text.encode()).hexdigest() != record["sha256"]:
            raise ValueError("retained extracted text does not match its record")
        return text

    async def get_document_details(self, *, memory_id, doc_id):
        d = self.documents.get(doc_id)
        if not d or d.get("memory_id") != memory_id:
            return None
        return {"id": doc_id, "memory_id": memory_id, "sha256": d["doc_hash"], "uri": d["uri"],
                "filename": d["filename"], "ingestion_status": d.get("ingestion_status")}

    def document_key(self, memory_id, uri):
        return uri

    async def read_legacy_document(self, memory_id, uri, expected_hash, max_bytes, deadline):
        key = next(o["key"] for o in self.objects.values() if o["uri"] == uri)
        return self.originals[key]

    async def delete_document(self, memory_id, uri):
        return True

    async def delete_extracted_text(self, memory_id, doc_id):
        return True


def wire(monkeypatch, world, store, embedder, extractor_service, settings):
    from mcp_memory import server
    from mcp_memory.core import ingest_pipeline
    from mcp_memory.core.chunker import SemanticChunker
    chunker = SemanticChunker()
    for module, name, value in [
        (ingest_pipeline, "_graph", lambda: world), (ingest_pipeline, "_storage", lambda: world),
        (ingest_pipeline, "_extractor", lambda: extractor_service), (ingest_pipeline, "_chunker", lambda: chunker),
        (ingest_pipeline, "_embedder", lambda: embedder), (ingest_pipeline, "_vector_store", lambda: store),
        (ingest_pipeline, "get_settings", lambda: settings),
        (server, "check_memory_access", lambda _memory_id: None),
        (server, "get_graph", lambda: world), (server, "get_embedder", lambda: embedder),
        (server, "get_storage", lambda: world),
        (server, "get_vector_store", lambda: store),
        (server, "settings", SimpleNamespace(rag_score_threshold=None, rag_chunk_limit=8)),
    ]:
        monkeypatch.setattr(module, name, value)
    return server


def sessions_response(source):
    body = response(source, 0)
    body["occurrences"].append(response(source, 1)["occurrences"][0])  # same triple, second session
    return body


async def ingest(world, extractor_service, source_text=TEXT, filename=FILENAME, memory_id=MEMORY, complete=None):
    from mcp_memory.core import ingest_pipeline
    from mcp_memory.core.temporal import ExtractionSource
    content = source_text.encode("utf-8")
    extractor_service._complete = complete or AsyncMock(return_value=SimpleNamespace(
        text=json.dumps(sessions_response(ExtractionSource(source_text, markdown=filename.endswith(".md"))))))
    return await ingest_pipeline.run_ingest_pipeline(
        memory_id=memory_id, content=content, filename=filename, doc_hash=hashlib.sha256(content).hexdigest(),
        ontology=YAML)


@pytest.fixture
def journey(tmp_path, monkeypatch, profile, extractor):
    from mcp_memory.core.vector_store import VectorStoreService
    raw = QdrantClient(path=str(tmp_path / "qdrant"))
    store = VectorStoreService(client=raw, profile=profile, legacy_prefix="memory_")
    world, embedder = World(), Embedder()
    # The T05 journeys below run the occurrence path; T11 journeys turn it off (#999).
    settings = SimpleNamespace(temporal_occurrence_extraction=True)
    server = wire(monkeypatch, world, store, embedder, extractor, settings)
    yield SimpleNamespace(raw=raw, store=store, world=world, embedder=embedder, server=server,
                          extractor=extractor, path=tmp_path / "qdrant", profile=profile, monkeypatch=monkeypatch,
                          settings=settings)
    raw.close()


def two_anchors(rows):
    by_chunk = sorted(rows, key=lambda r: r["chunk_index"])
    return [[a["event_time"]["anchor"]["expression"] for a in r["temporal_annotations"]] for r in by_chunk]


async def query(journey):
    result = await journey.server.memory_query(memory_id=MEMORY, query="Mira adopted Pip", limit=5)
    assert result["status"] == "ok", result
    return result


async def test_each_session_passage_returns_with_its_own_anchor_and_proof(journey):
    ingested = await ingest(journey.world, journey.extractor)
    assert ingested["status"] == "ok" and ingested["chunks_stored"] == 2
    result = await query(journey)
    rows = sorted(result["rag_chunks"], key=lambda r: r["chunk_index"])
    assert two_anchors(rows) == [["12 April 2022"], ["12 January 2024"]]
    assert (result["partial"], result["warnings"]) == (False, [])
    for row, anchor, other in zip(rows, ("12 April 2022", "12 January 2024"), ("12 January 2024", "12 April 2022")):
        assert row["annotation_origin"] == "extracted" and row["context_status"] == "complete"
        assert f"Selected anchor: {anchor}" in row["text"] and other not in row["text"]
        assert "Event time: anchored_relative; expression=\"last week\"; precision=week; normalized=null" in row["text"]
        assert f"Anchor evidence [{row['temporal_annotations'][0]['event_time']['anchor']['expression_evidence'][0]['start']}:" in row["text"]
        assert "Technical ingestion time (not historical): 2026-10-15T08:00:00Z" in row["text"]
        source = journey.world.texts[row["doc_id"]]
        assert [source[s["start"]:s["end"]] for s in row["source_spans"]] == [s["quote"] for s in row["source_spans"]]
        assert row["chunk_text"] == row["source_spans"][0]["quote"] != row["indexed_text"]
        assert row["source_ref"]["text_sha256"] == hashlib.sha256(source.encode()).hexdigest()
        # The fact, its time and its proof arrive together, in text and in structure.
        assert row["temporal_annotations"][0]["fact_evidence"][0]["quote"] in row["text"]
    # No model was called to produce the answer; the extractor ran once at ingestion.
    assert journey.extractor._complete.await_count == 1


async def test_unavailable_embedding_keeps_graph_search_and_signals_failed_passage_read(journey):
    journey.embedder.embed_query_result = AsyncMock(side_effect=TimeoutError("private endpoint"))
    result = await query(journey)
    assert result["status"] == "ok" and result["rag_unavailable"] is True
    assert "entities" in result and result["rag_chunks"] == []
    assert "private endpoint" not in json.dumps(result)


async def test_embedding_input_and_ranking_are_unchanged_by_the_annotation(journey, tmp_path):
    from mcp_memory.core.vector_store import VectorStoreService
    await ingest(journey.world, journey.extractor)
    doc_id = next(iter(journey.world.documents))
    annotated = await journey.store.search(
        MEMORY, embedding_result=_embedding_result(["Mira adopted Pip"]), doc_ids=[doc_id], limit=5)
    # Same chunks, annotation removed, stored in a second namespace of the same index.
    plain = [c.chunk.model_copy(update={"annotation": None, "memory_id": "memory-b"}) for c in annotated]
    other = QdrantClient(path=str(tmp_path / "plain"))
    try:
        store = VectorStoreService(client=other, profile=journey.profile, legacy_prefix="memory_")
        vectors = _embedding_result([c.text for c in plain])
        await store.store_chunks("memory-b", doc_id, FILENAME, plain, embedding_result=vectors)
        baseline = await store.search("memory-b", embedding_result=_embedding_result(["Mira adopted Pip"]), limit=5)
    finally:
        other.close()
    assert [(r.chunk.text, r.chunk.index, r.score) for r in annotated] == \
           [(r.chunk.text, r.chunk.index, r.score) for r in baseline]
    assert all(r.chunk.annotation for r in annotated) and not any(r.chunk.annotation for r in baseline)
    # The embedded strings are exactly the chunk texts.
    assert journey.embedder.inputs == [c.chunk.text for c in sorted(annotated, key=lambda r: r.chunk.index)]


def stable(rows):
    return [{k: v for k, v in row.items() if k != "score"}
            for row in sorted(rows, key=lambda r: r["chunk_index"])]


@pytest.mark.parametrize("origin", ["extracted", "context_only"])
async def test_annotations_survive_restart_export_and_import(journey, tmp_path, origin):
    from mcp_memory.core.vector_store import VectorStoreService
    journey.settings.temporal_occurrence_extraction = origin == "extracted"  # #999
    await ingest(journey.world, journey.extractor)
    before = stable((await query(journey))["rag_chunks"])
    assert len(before) == 2
    assert {row["annotation_origin"] for row in before} == {origin}

    # Restart: a new client and store over the same files.
    journey.raw.close()
    journey.raw = QdrantClient(path=str(journey.path))
    restarted = VectorStoreService(client=journey.raw, profile=journey.profile, legacy_prefix="memory_")
    journey.monkeypatch.setattr(journey.server, "get_vector_store", lambda: restarted)
    assert stable((await query(journey))["rag_chunks"]) == before

    # Export, then import into a fresh index of the same embedding identity.
    bundle = await restarted.export_collection(MEMORY)
    assert all(set(p["payload"]) >= {"source_ref", "temporal_annotations"} for p in bundle["points"])
    target = QdrantClient(path=str(tmp_path / "imported"))
    try:
        imported = VectorStoreService(client=target, profile=journey.profile, legacy_prefix="memory_")
        assert await imported.import_collection(MEMORY, bundle["points"], identity=bundle["identity"]) == 2
        journey.monkeypatch.setattr(journey.server, "get_vector_store", lambda: imported)
        assert stable((await query(journey))["rag_chunks"]) == before
    finally:
        target.close()


async def test_memory_query_reports_the_response_wide_occurrence_bound(journey, monkeypatch):
    from mcp_memory.core import temporal
    await ingest(journey.world, journey.extractor)
    whole = await query(journey)
    sizes = [len(json.dumps(r["temporal_annotations"][0], ensure_ascii=False, separators=(",", ":"),
                            sort_keys=True).encode()) for r in whole["rag_chunks"]]
    monkeypatch.setattr(temporal, "OCCURRENCE_BYTES_PER_RESPONSE", sizes[0] + 1)  # only the first fits
    result = await query(journey)
    kept = [bool(r["temporal_annotations"]) for r in result["rag_chunks"]]
    assert kept == [True, False]
    lost = result["rag_chunks"][1]
    assert lost["occurrences_partial"] is True and lost["context_status"] == "partial"
    assert "Derived temporal annotation" not in lost["text"]
    assert result["partial"] is True
    assert result["warnings"] == [
        {"memory_id": MEMORY, "doc_id": lost["doc_id"], "reason": "occurrence_budget_exceeded"}]


@pytest.mark.parametrize("fault", ["record_tampered", "foreign_namespace", "version_two", "partial_keys", "span_quote",
                                   "span_quote_same_length", "swapped_annotation", "record_quote_same_length"])
async def test_a_forged_or_foreign_annotation_is_refused_before_import_writes(journey, tmp_path, fault):
    from mcp_memory.core.vector_store import EmbeddingCollectionReindexRequired, VectorStoreService
    await ingest(journey.world, journey.extractor)
    bundle = await journey.store.export_collection(MEMORY)
    points = copy.deepcopy(bundle["points"])
    payload = points[0]["payload"]
    if fault == "record_tampered":
        payload["temporal_annotations"][0]["fact"]["to_entity"] = "Someone else"
    elif fault == "foreign_namespace":
        payload["source_ref"]["memory_id"] = "memory-z"
    elif fault == "version_two":
        payload["temporal_schema_version"] = 2
    elif fault == "partial_keys":
        del payload["source_context"]
    elif fault == "span_quote":
        payload["source_spans"][0]["quote"] = "forged"
    elif fault == "span_quote_same_length":
        quote = payload["source_spans"][0]["quote"]
        payload["source_spans"][0]["quote"] = "X" * len(quote)  # round-1 F2: length alone is not a check
    elif fault == "swapped_annotation":
        other = points[1]["payload"]
        for key in ("source_ref", "source_spans", "source_context", "temporal_annotations"):
            payload[key] = other[key]  # a real annotation of the other passage
    elif fault == "record_quote_same_length":
        evidence = payload["temporal_annotations"][0]["fact_evidence"][0]
        evidence["quote"] = "X" * len(evidence["quote"])
    target = QdrantClient(path=str(tmp_path / "refused"))
    try:
        store = VectorStoreService(client=target, profile=journey.profile, legacy_prefix="memory_")
        with pytest.raises(EmbeddingCollectionReindexRequired):
            await store.import_collection(MEMORY, points, identity=bundle["identity"])
        assert target.get_collections().collections == []  # nothing was created or written
    finally:
        target.close()


async def test_the_annotation_of_another_passage_never_reaches_the_index(journey):
    await ingest(journey.world, journey.extractor)
    found = await journey.store.search(MEMORY, embedding_result=_embedding_result(["Mira adopted Pip"]), limit=5)
    first, second = sorted((r.chunk for r in found), key=lambda c: c.index)
    swapped = [first.model_copy(update={"annotation": second.annotation}),
               second.model_copy(update={"annotation": first.annotation})]
    before = journey.raw.count(collection_name=journey.store._resolve_collection(MEMORY).name, exact=True).count
    with pytest.raises(ValueError, match="invalid chunk annotation"):
        await journey.store.store_chunks(MEMORY, first.doc_id, FILENAME, swapped,
                                         embedding_result=_embedding_result([c.text for c in swapped]))
    assert journey.raw.count(collection_name=journey.store._resolve_collection(MEMORY).name, exact=True).count == before


async def test_an_invalid_annotation_never_reaches_the_index(journey):
    from mcp_memory.core.models import Chunk
    chunk = Chunk(text="x", index=0, total_chunks=1, annotation={"temporal_schema_version": 1})
    with pytest.raises(ValueError, match="invalid chunk annotation"):
        await journey.store.store_chunks(MEMORY, "doc", FILENAME, [chunk], embedding_result=_embedding_result(["x"]))
    assert journey.raw.get_collections().collections == []


# --- reindex -------------------------------------------------------------------

class ReindexGraph(_FakeGraph):
    """The persisted facts the maintenance reindex may read: records, never a model."""

    def __init__(self, world, rows):
        super().__init__(rows, memory_id=MEMORY)
        self.world = world
        self.reads = []

    async def list_reindex_text_records(self, memory_id):
        # Exactly what the pipeline stored on each Document, serialized as the graph does.
        return {doc_id: json.dumps(fields["extracted_text"], sort_keys=True, separators=(",", ":"))
                for doc_id, fields in self.world.documents.items() if fields.get("extracted_text") is not None}

    async def list_reindex_occurrences(self, memory_id, doc_id):
        self.reads.append(doc_id)
        return list(self.world.extractions[doc_id].occurrences)


def reindex_rows(world, doc_id):
    document = world.documents[doc_id]
    return [{"memory_id": MEMORY, "document_id": doc_id, "filename": document["filename"],
             "uri": document["uri"], "sha256": document["doc_hash"], "size_bytes": document["size_bytes"],
             "status": "succeeded", "chunk_count": document["chunk_count"]}]


class ReindexStorage(_FakeStorage):
    def __init__(self, world):
        super().__init__(list(world.objects.values()), world.originals, memory_id=MEMORY)
        self.world = world

    async def read_extracted_text(self, memory_id, doc_id, record):
        return await self.world.read_extracted_text(memory_id, doc_id, record)


async def rebuild(journey, doc_ids, mutate=None):
    """Reindex the memory's documents into a shadow index from what is persisted."""
    from mcp_memory.core.chunker import SemanticChunker
    from mcp_memory.core.maintenance import get_maintenance_coordinator
    from mcp_memory.core.vector_store import VectorStoreService
    # A different index of the same memory that needs rebuilding: reindex fills a shadow.
    other = QdrantClient(path=str(journey.path.parent / "rebuilt"))
    legacy = _seed_legacy(other, MEMORY)
    store = VectorStoreService(client=other, profile=journey.profile, legacy_prefix="memory_")
    graph = ReindexGraph(journey.world, [row for doc_id in doc_ids for row in reindex_rows(journey.world, doc_id)])
    storage = ReindexStorage(journey.world)
    if mutate:
        mutate(journey.world, doc_ids[0], graph, storage)
    extracted = []
    service = _service(graph=graph, storage=storage, chunker=SemanticChunker(), embedder=journey.embedder, vectors=store,
                       text_extractor=lambda content, name: extracted.append(name) or content.decode("utf-8"),
                       coordinator=get_maintenance_coordinator())
    result = await service.reindex(MEMORY)
    return SimpleNamespace(result=result, store=store, other=other, graph=graph, extracted=extracted, legacy=legacy)


async def reindexed(journey, mutate=None):
    await ingest(journey.world, journey.extractor)
    doc_id = next(iter(journey.world.documents))
    before = stable((await query(journey))["rag_chunks"])
    run = await rebuild(journey, [doc_id], mutate)
    run.before, run.doc_id = before, doc_id
    return run


@pytest.mark.parametrize("origin", ["extracted", "context_only"])
async def test_reindex_rebuilds_the_same_annotations_from_retained_text_and_stored_records(journey, monkeypatch, origin):
    _fix_operation_id(monkeypatch)
    journey.settings.temporal_occurrence_extraction = origin == "extracted"  # #999
    run = await reindexed(journey)
    try:
        assert {row["annotation_origin"] for row in run.before} == {origin}
        assert run.result["status"] == "ok" and run.result["activated"] is True, run.result
        assert run.graph.reads == [run.doc_id]
        assert run.extracted == []  # the retained text is used: no re-conversion, no re-extraction
        assert journey.extractor._complete.await_count == 1
        monkeypatch.setattr(journey.server, "get_vector_store", lambda: run.store)
        assert stable((await query(journey))["rag_chunks"]) == run.before
        assert _alias_map(run.other)
    finally:
        run.other.close()


async def test_a_document_ingested_before_retention_reindexes_as_legacy_without_annotation(journey, monkeypatch):
    _fix_operation_id(monkeypatch)

    def forget(world, doc_id, graph, storage):
        world.extractions[doc_id] = world.extractions[doc_id].model_copy(update={"occurrences": []})
        graph.list_reindex_text_records = AsyncMock(return_value={})

    run = await reindexed(journey, forget)
    try:
        assert run.result["status"] == "ok", run.result
        assert run.extracted == [FILENAME]  # legacy path: converted from the original, as before
        monkeypatch.setattr(journey.server, "get_vector_store", lambda: run.store)
        result = await query(journey)
        rows = result["rag_chunks"]
        assert {r["annotation_origin"] for r in rows} == {"legacy_unannotated"}
        assert all(r["temporal_annotations"] == [] for r in rows)
        # Not annotated, not guessed: context is rebuilt from the verified original.
        assert all(r["context_status"] == "complete" and r["chunk_text"] for r in rows)
        assert all(r["text"].startswith("Legacy context: legacy_unannotated; complete") for r in rows)
        assert result["partial"] is False
        assert {w["reason"] for w in result["warnings"]} == {"legacy_unannotated"}
    finally:
        run.other.close()


@pytest.mark.parametrize(("fault", "reason"), [
    ("text_corrupt", "retained_text_invalid"),
    ("text_missing", "retained_text_unavailable"),
    ("record_foreign_document", "source_annotation_invalid"),
    ("record_other_text_version", "source_annotation_invalid"),
    ("record_unreadable", "source_annotation_invalid"),
    ("record_altered_anchor", "source_annotation_invalid"),
    ("record_borrowed_sibling_anchor", "source_annotation_invalid"),
    ("disabled_with_records", "source_annotation_invalid"),
])
async def test_reindex_refuses_unverifiable_sources_and_activates_nothing(journey, monkeypatch, fault, reason):
    _fix_operation_id(monkeypatch)

    def damage(world, doc_id, graph, storage):
        if fault == "text_corrupt":
            world.texts[doc_id] = world.texts[doc_id] + " "
        elif fault == "text_missing":
            del world.texts[doc_id]
        elif fault == "record_foreign_document":
            async def foreign(memory_id, requested):
                row = world.extractions[requested].occurrences[0]
                return [row.model_copy(update={"source_ref": row.source_ref.model_copy(update={"doc_id": "other"})})]
            graph.list_reindex_occurrences = foreign
        elif fault == "record_other_text_version":
            async def stale(memory_id, requested):
                row = world.extractions[requested].occurrences[0]
                return [row.model_copy(update={"source_ref": row.source_ref.model_copy(update={"text_sha256": "b" * 64})})]
            graph.list_reindex_occurrences = stale
        elif fault == "record_unreadable":
            from mcp_memory.core.temporal import TemporalOutputError

            async def unreadable(memory_id, requested):
                raise TemporalOutputError("unsupported_temporal_schema")
            graph.list_reindex_occurrences = unreadable
        elif fault == "record_altered_anchor":
            from mcp_memory.core.chunk_render import canonical
            from mcp_memory.core.temporal import load_record

            # An equal-length change of a stored anchor, outside every passage
            # and introduction. The record identity does not cover anchors, so
            # the altered record still loads as a valid record of this document.
            def altered(row):
                event = row.event_time
                if not (event and event.anchor and event.anchor.expression == "12 April 2022"):
                    return row
                anchor = event.anchor.model_copy(update={
                    "expression": "12 April 2023",
                    "expression_evidence": [s.model_copy(update={"quote": s.quote.replace("2022", "2023")})
                                            for s in event.anchor.expression_evidence]})
                return row.model_copy(update={"event_time": event.model_copy(update={"anchor": anchor})})

            rows = [altered(row) for row in world.extractions[doc_id].occurrences]
            changed = [row for row, old in zip(rows, world.extractions[doc_id].occurrences) if row is not old]
            assert changed and all(
                load_record(canonical(row.model_dump(mode="json")), MEMORY, doc_id, row.occurrence_id)
                for row in changed)

            async def stored(memory_id, requested):
                return list(rows)
            graph.list_reindex_occurrences = stored
        elif fault == "record_borrowed_sibling_anchor":
            from mcp_memory.core.chunk_render import canonical
            from mcp_memory.core.temporal import Scope, load_record

            # Exact-head R1 C3-F1: the other session's authentic anchor, its scope
            # widened to the document so the source-independent invariants pass.
            original = world.extractions[doc_id].occurrences
            other = next(r.event_time.anchor for r in original if r.event_time.anchor.expression == "12 January 2024")
            widened = other.model_copy(update={"scope": Scope(start=0, end=len(TEXT))})
            rows = [row.model_copy(update={"event_time": row.event_time.model_copy(update={"anchor": widened})})
                    if row.event_time.anchor.expression == "12 April 2022" else row for row in original]
            changed = [row for row, old in zip(rows, original) if row is not old]
            assert changed and all(
                load_record(canonical(row.model_dump(mode="json")), MEMORY, doc_id, row.occurrence_id)
                for row in changed)

            async def borrowed(memory_id, requested):
                return list(rows)
            graph.list_reindex_occurrences = borrowed
        elif fault == "disabled_with_records":
            # #999: authentic records under a generation whose record says they were never requested.
            world.documents[doc_id]["extracted_text"] = dict(world.documents[doc_id]["extracted_text"],
                                                             occurrences="disabled")

    run = await reindexed(journey, damage)
    try:
        assert run.result["status"] == "error" and run.result["reason"] == reason, run.result
        assert run.result["activated"] is False
        assert _alias_map(run.other) == {}
    finally:
        run.other.close()


# --- occurrence extraction off by default (T11 / #999) ---------------------------

# Provider messages of the 1.6.2 extractor (private main c4a50a5d, VERSION 1.6.2)
# for TEXT, the YAML catalogue and the replies below. #1887 fixes the shared
# reply fixture to declare Router; recaptured from that same 1.6.2 extractor,
# with the old fixture/hash pair reproduced as a control. No prompt hash was
# derived from the implementation under test (PLAN-999).
PROMPT_1_6_2 = {
    "single_with_correction": "76473fedda1b9b53a50079d261d3e9c1c6334617f8e97206ca965ebb353fa225",
    "chunked_cumulative": "56ebbde04711cad7866c611a970433e34c4470ba445ab3036890208cdb4e01ea",
}


def recording(replies):
    seen = []

    async def complete(messages, *, response_schema, **validation_options):
        seen.append(copy.deepcopy(messages))  # the extractor appends its correction turn in place
        return SimpleNamespace(text=replies[len(seen) - 1])
    return seen, complete


def spontaneous_response(source):
    """Temporal fields nobody asked for, in the shape that rejected whole documents (#925)."""
    body = sessions_response(source)
    event = body["occurrences"][0]["event_time"]
    event["anchor_candidates"] = [event["anchor"]]  # anchor and candidates: invalid when requested
    return body


@pytest.mark.parametrize(("case", "chunk_size", "replies"), [
    ("single_with_correction", 25_000, [payload(relation="INVENTED"), payload()]),
    ("chunked_cumulative", 60, [payload(), payload()]),
])
async def test_default_ingestion_sends_the_1_6_2_prompt_bytes(journey, monkeypatch, case, chunk_size, replies):
    from mcp_memory.config import Settings
    from mcp_memory.core import extractor as module
    assert Settings.model_fields["temporal_occurrence_extraction"].default is False
    monkeypatch.setenv("TEMPORAL_OCCURRENCE_EXTRACTION", "true")
    assert Settings().temporal_occurrence_extraction is True  # the documented variable switches it on
    monkeypatch.setattr(module, "get_settings", lambda: SimpleNamespace(
        extraction_chunk_size=chunk_size, extraction_max_text_length=950_000))
    journey.settings.temporal_occurrence_extraction = False
    seen, complete = recording(replies)
    result = await ingest(journey.world, journey.extractor, complete=complete)
    assert result["status"] == "ok", result
    encoded = json.dumps(seen, ensure_ascii=False, separators=(",", ":"))
    assert hashlib.sha256(encoded.encode()).hexdigest() == PROMPT_1_6_2[case]
    assert "TEMPORAL" not in encoded and "temporal_schema_version" not in encoded
    # Requested, the same document carries the occurrence contract: the switch is causal.
    journey.settings.temporal_occurrence_extraction = True
    requested, complete = recording([payload()] * 4)
    await ingest(journey.world, journey.extractor, complete=complete)
    assert "TEMPORAL CONTRACT v1" in requested[0][1]["content"]


async def test_default_ingestion_keeps_source_context_without_requesting_occurrences(journey):
    from mcp_memory.core.temporal import ExtractionSource
    reply = SimpleNamespace(text=json.dumps(spontaneous_response(ExtractionSource(TEXT, markdown=True))))
    # Requested, this output fails the whole document (after its bounded correction).
    refused = await ingest(journey.world, journey.extractor, complete=AsyncMock(return_value=reply))
    assert refused["status"] == "error" and journey.world.documents == {}

    journey.settings.temporal_occurrence_extraction = False
    provider = AsyncMock(return_value=reply)
    ingested = await ingest(journey.world, journey.extractor, complete=provider)
    assert ingested["status"] == "ok" and ingested["chunks_stored"] == 2, ingested
    assert provider.await_count == 1  # accepted as returned: no correction turn, no temporal rejection
    (doc_id, document), = journey.world.documents.items()
    extraction = journey.world.extractions[doc_id]
    assert (extraction.temporal_schema_version, extraction.occurrences) == (1, [])
    assert extraction.temporal_output_discarded == 2  # counted, never validated or stored
    # The exact text is retained, bound by its hash, and the record says occurrences were not requested.
    record = document["extracted_text"]
    assert journey.world.texts[doc_id] == TEXT
    assert record["sha256"] == hashlib.sha256(TEXT.encode()).hexdigest() and record["occurrences"] == "disabled"
    assert await journey.world.read_extracted_text(MEMORY, doc_id, record) == TEXT

    result = await query(journey)
    rows = sorted(result["rag_chunks"], key=lambda r: r["chunk_index"])
    assert (result["partial"], result["warnings"]) == (False, [])
    for row, heading, date, other in zip(rows, ("# Session A", "# Session B"), ("12 April 2022", "12 January 2024"),
                                         ("12 January 2024", "12 April 2022")):
        assert row["annotation_origin"] == "context_only" and row["temporal_annotations"] == []
        assert (row["context_status"], row["occurrences_partial"]) == ("complete", False)
        assert {(e["role"], e["evidence"][0]["quote"]) for e in row["source_context"]} == {
            ("heading", heading), ("introduction", date)}
        assert f"Source context [heading; " in row["text"] and f"]: {date}\n" in row["text"]
        assert other not in row["text"] and "Derived temporal annotation" not in row["text"]
        assert row["source_ref"]["text_sha256"] == record["sha256"]
        assert [TEXT[s["start"]:s["end"]] for s in row["source_spans"]] == [s["quote"] for s in row["source_spans"]]


# A date stated once at the top, far from the passage, with and without an
# introduction beyond the shared context allowance.
DISTANT_TEXT = "Recorded 12 April 2022.\n\n" + "".join(
    f"Line {i} describes the shelter routine in plain words.\n" for i in range(60)) + "\nMira adopted Pip last week.\n"
OVERFLOW_TEXT = "Recorded 12 April 2022. " + "H" * 10000 + "\n\nMira adopted Pip last week.\n"


@pytest.mark.parametrize(("source_text", "status"), [(DISTANT_TEXT, "complete"), (OVERFLOW_TEXT, "partial")],
                         ids=["distant", "overflow"])
async def test_default_ingestion_bounds_distant_context_and_never_claims_a_cut_one_complete(journey, source_text, status):
    journey.settings.temporal_occurrence_extraction = False
    ingested = await ingest(journey.world, journey.extractor, source_text=source_text, filename="log.txt",
                            complete=AsyncMock(return_value=SimpleNamespace(text=payload())))
    assert ingested["status"] == "ok", ingested
    result = await journey.server.memory_query(memory_id=MEMORY, query="Mira adopted Pip last week", limit=5)
    row = next(r for r in result["rag_chunks"] if "Mira adopted Pip" in r["chunk_text"])
    assert "Recorded 12 April 2022" not in row["chunk_text"]  # the passage itself does not carry the date
    intro = next(e for e in row["source_context"] if e["role"] == "introduction")
    assert intro["evidence"][0]["quote"].startswith("Recorded 12 April 2022.")
    assert len(intro["evidence"][0]["quote"]) <= 8192
    assert "]: Recorded 12 April 2022." in row["text"]
    assert (row["annotation_origin"], row["context_status"]) == ("context_only", status)
    warning = {"memory_id": MEMORY, "doc_id": row["doc_id"], "reason": "context_budget_exceeded"}
    assert (warning in result["warnings"], result["partial"]) == ((status == "partial"),) * 2


async def test_mixed_generations_keep_their_origin_through_export_import_and_reindex_after_the_switch_flips(
        journey, monkeypatch, tmp_path):
    """Old (no marker), extracted and context-only generations in one memory (#999)."""
    from mcp_memory.core.vector_store import VectorStoreService
    _fix_operation_id(monkeypatch)
    world, origins = journey.world, {}
    for filename, requested in (("old.md", True), ("extracted.md", True), ("context.md", False)):
        journey.settings.temporal_occurrence_extraction = requested
        ingested = await ingest(world, journey.extractor, filename=filename)
        assert ingested["status"] == "ok", ingested
        origins[ingested["document_id"]] = "extracted" if requested else "context_only"
    old = next(d for d, f in world.documents.items() if f["filename"] == "old.md")
    # A generation retained before the switch existed: its record has no marker.
    world.documents[old]["extracted_text"] = {k: v for k, v in world.documents[old]["extracted_text"].items()
                                              if k != "occurrences"}
    assert sorted(f["extracted_text"].get("occurrences", "-") for f in world.documents.values()) == [
        "-", "disabled", "extracted"]

    def by_document(result):
        rows = sorted(result["rag_chunks"], key=lambda r: (r["doc_id"], r["chunk_index"]))
        assert {r["doc_id"]: r["annotation_origin"] for r in rows} == origins
        assert all(bool(r["temporal_annotations"]) == (origins[r["doc_id"]] == "extracted") for r in rows)
        return [{k: v for k, v in row.items() if k != "score"} for row in rows]

    before = by_document(await query(journey))
    assert len(before) == 6

    # Export, then import into a fresh index of the same embedding identity.
    bundle = await journey.store.export_collection(MEMORY)
    target = QdrantClient(path=str(tmp_path / "imported"))
    try:
        imported = VectorStoreService(client=target, profile=journey.profile, legacy_prefix="memory_")
        assert await imported.import_collection(MEMORY, bundle["points"], identity=bundle["identity"]) == 6
        monkeypatch.setattr(journey.server, "get_vector_store", lambda: imported)
        assert by_document(await query(journey)) == before
    finally:
        target.close()

    # The setting flips before the reindex: every generation keeps its own origin.
    journey.settings.temporal_occurrence_extraction = True
    run = await rebuild(journey, sorted(origins))
    try:
        assert run.result["status"] == "ok" and run.result["activated"] is True, run.result
        assert run.extracted == []  # every generation is rebuilt from its retained text
        # Records are read for every generation: one marked disabled must own none.
        assert sorted(run.graph.reads) == sorted(origins)
        monkeypatch.setattr(journey.server, "get_vector_store", lambda: run.store)
        assert by_document(await query(journey)) == before
    finally:
        run.other.close()


# --- document and archive namespaces through the façade -----------------------------

ARCHIVE_TEXT = TEXT.replace("12 April 2022", "14 August 2022").replace("12 January 2024", "3 March 2024")


async def routed(case, journey):
    """The façade's graph client now reaches the real ``memory_query`` of each namespace."""
    previous = case.client.call_tool.side_effect

    async def call(name, args):
        if name == "memory_query" and not (case.error and args["memory_id"] == case.archive_id):
            return await journey.server.memory_query(
                memory_id=args["memory_id"], query=args["query"], limit=args["limit"])
        return await previous(name, args)

    case.client.call_tool.side_effect = call


TEMPORAL_KEYS = ["source_ref", "source_spans", "source_context", "temporal_annotations", "annotation_origin",
                 "context_status", "occurrences_partial", "temporal_warnings", "temporal_schema_version"]


def make_legacy(journey, memory_id):
    """A generation written before the extension: same chunks, no stored annotation."""
    name = journey.store._resolve_collection(memory_id).name
    for point in journey.raw.scroll(collection_name=name, limit=100, with_payload=True)[0]:
        journey.raw.delete_payload(collection_name=name, keys=TEMPORAL_KEYS, points=[point.id])


async def two_namespaces(retrieval_case, journey, *, archive_annotated=True):
    c = retrieval_case
    await ingest(journey.world, journey.extractor, memory_id="documentary")
    await ingest(journey.world, journey.extractor, source_text=ARCHIVE_TEXT, memory_id=c.archive_id)
    if not archive_annotated:
        make_legacy(journey, c.archive_id)
    await routed(c, journey)
    return c


def doc_of(journey, memory_id):
    return next(d for d, f in journey.world.documents.items() if f["memory_id"] == memory_id)


def by_namespace(result):
    grouped = {}
    for row in result["rag_chunks"]:
        grouped.setdefault(row["memory_id"], []).append(row)
    return grouped


async def test_same_file_name_in_both_namespaces_never_crosses_anchors_or_identity(retrieval_case, journey):
    c = await two_namespaces(retrieval_case, journey)
    result = await c.engine.query("space-a", "Mira adopted Pip", limit=5)
    assert result["status"] == "ok" and set(result["memory_ids"]) == {"documentary", c.archive_id}
    grouped = by_namespace(result)
    assert set(grouped) == {"documentary", c.archive_id}
    expected = {"documentary": {"12 April 2022", "12 January 2024"}, c.archive_id: {"14 August 2022", "3 March 2024"}}
    for namespace, rows in grouped.items():
        assert {r["filename"] for r in rows} == {FILENAME}
        anchors = {a["event_time"]["anchor"]["expression"] for r in rows for a in r["temporal_annotations"]}
        assert anchors == expected[namespace]
        for row in rows:
            assert row["source_ref"]["memory_id"] == namespace == row["memory_id"]
            assert f"[Source: {namespace}/{row['doc_id']};" in row["text"]
            assert {r["memory_id"] for r in row["temporal_annotations"][0:0]} == set()  # records carry their own ref
            assert all(a["source_ref"]["memory_id"] == namespace for a in row["temporal_annotations"])
            for foreign in set().union(*(v for k, v in expected.items() if k != namespace)):
                assert foreign not in row["text"]
    assert (result["partial"], result["warnings"]) == (False, [])


async def test_retained_capture_read_gap_closes_only_after_exact_document_ack(retrieval_case, journey, monkeypatch):
    """Real Qdrant fact retrieval and projector ACK, controlled Graph/S3 transport."""
    from live_mem.core.engines import EngineRegistry
    from live_mem.core.locks import LockManager
    from live_mem.core.mid_archive import source_path
    from live_mem.core.mid_archive_projection import MidArchiveProjector
    from mcp_memory.core import ingest_pipeline
    from mcp_memory.core.temporal import ExtractionSource
    from tests.test_mid_archive_projection import LongDouble
    from tests.test_mid_archive_retrieval import PENDING_WARNING, retain_capture
    from dataclasses import replace

    c = await two_namespaces(retrieval_case, journey)
    async def query_vector(_query):
        # Test preservation, not model similarity. An orthogonal deterministic
        # vector avoids local float32 cosine rounding just above 1 for the
        # fixture's deliberately colliding checksum vectors.
        return replace(_embedding_result(['query']), vectors=((0.0, 0.0, 1.0),))
    monkeypatch.setattr(journey.embedder, 'embed_query_result', query_vector)
    text = ARCHIVE_TEXT.replace('14 August 2022', '22 December 2022')
    await c.storage.put('space-a/bank/progress.md', text)
    key, retained = await retain_capture(c, text)
    record = await c.storage.get_json(key)
    path = source_path(record, record['documents'][0])
    # Model the compactor's replacement after its real durable capture writer.
    await c.storage.put('space-a/bank/progress.md', '# Current focus\n')
    before = await c.engine.query('space-a', 'Mira adopted Pip', limit=5)
    assert before['partial'] is True and before['warnings'] == [PENDING_WARNING]
    assert not any('22 December 2022' in row['text'] for row in before['rag_chunks'])

    metadata = dict(provenance='mid_archive', preimage_id=record['preimage_id'],
                    captured_at=record['created_at'], bank_path='progress.md')
    journey.extractor._complete = AsyncMock(return_value=SimpleNamespace(
        text=json.dumps(sessions_response(ExtractionSource(text, markdown=True)))))
    ingested = await ingest_pipeline.run_ingest_pipeline(
        memory_id=c.archive_id, content=text.encode(), filename='progress.md',
        doc_hash=hashlib.sha256(text.encode()).hexdigest(), ontology=YAML,
        source_path=path, metadata=metadata)
    assert ingested['status'] == 'ok'
    doc_id = ingested['document_id']
    actual = journey.world.documents[doc_id]
    old_meta = journey.world.get_documents_meta
    async def source_meta(memory_id, doc_ids):
        rows = await old_meta(memory_id, doc_ids)
        if doc_id in rows:
            rows[doc_id].update(sha256=actual['doc_hash'], **actual['metadata'])
        return rows
    monkeypatch.setattr(journey.world, 'get_documents_meta', source_meta)
    previous = c.client.call_tool.side_effect
    wrong_sha = True
    async def read(name, args):
        if name == 'document_get' and args.get('memory_id') == c.archive_id and args.get('source_path') == path:
            return {'status': 'ok', 'document': {
                'id': doc_id, 'source_path': actual['source_path'],
                'sha256': 'c' * 64 if wrong_sha else actual['doc_hash'],
                'ingestion_status': actual['ingestion_status']}}
        return await previous(name, args)
    c.client.call_tool.side_effect = read
    async def delete(key):
        c.storage.objects.pop(key, None)
    monkeypatch.setattr(c.storage, 'delete', delete, raising=False)
    long = LongDouble()
    long.get_archive_document = c.engine.get_archive_document
    clock = [2_000_000_000.0]
    worker_args = dict(storage=c.storage, long_engine=long,
        registry=EngineRegistry(storage=c.storage), locks=LockManager(), clock=lambda: clock[0])
    await MidArchiveProjector(**worker_args).run_space('space-a')
    assert (await c.storage.get_json(key))['error'] == 'document_unverified'
    assert (await c.engine.query('space-a', 'Mira adopted Pip'))['partial'] is True
    # Restart after backoff: no extraction replay, only exact stored-document proof.
    wrong_sha = False
    clock[0] += 4000
    await MidArchiveProjector(**worker_args).run_space('space-a')
    assert await c.storage.get_json(key) is None and long.submissions == []
    assert await c.storage.get(retained) == text
    final = await c.engine.query('space-a', 'Mira adopted Pip', limit=5)
    assert (final['partial'], final['warnings']) == (False, [])
    rows = [r for r in final['rag_chunks'] if r['doc_id'] == doc_id]
    assert any('22 December 2022' in r['text'] for r in rows)
    assert all(r['source_path'] == path and r['sha256'] == actual['doc_hash']
               and r['preimage_id'] == record['preimage_id'] for r in rows)


async def test_annotated_and_legacy_passages_coexist_across_namespaces_without_mislabelling(retrieval_case, journey):
    c = await two_namespaces(retrieval_case, journey, archive_annotated=False)
    result = await c.engine.query("space-a", "Mira adopted Pip", limit=5)
    grouped = by_namespace(result)
    assert {r["annotation_origin"] for r in grouped["documentary"]} == {"extracted"}
    assert {r["annotation_origin"] for r in grouped[c.archive_id]} == {"legacy_unannotated"}
    # The documentary passages keep their stored anchors; the archive ones get only
    # structural context from their verified original, never an invented annotation.
    assert all(r["temporal_annotations"] for r in grouped["documentary"])
    assert all(r["temporal_annotations"] == [] and r["context_status"] == "complete" for r in grouped[c.archive_id])
    assert all("Derived temporal annotation" in r["text"] for r in grouped["documentary"])
    assert all("Derived temporal annotation" not in r["text"] for r in grouped[c.archive_id])
    assert result["partial"] is False  # complete context on both sides
    assert result["warnings"] == [
        {"memory_id": c.archive_id, "doc_id": doc_of(journey, c.archive_id), "reason": "legacy_unannotated"}]


async def test_archive_outage_keeps_the_documentary_side_warnings(retrieval_case, journey):
    c = await two_namespaces(retrieval_case, journey)
    make_legacy(journey, "documentary")  # the documentary side now carries its own warning
    c.error = ConnectionError("unreachable")
    result = await c.engine.query("space-a", "Mira adopted Pip", limit=5)
    assert result["status"] == "ok" and result["partial"] is True
    assert result["warnings"] == [
        {"memory_id": "documentary", "doc_id": doc_of(journey, "documentary"), "reason": "legacy_unannotated"},
        {"scope": "mid_archive", "reason": "archive_unavailable",
         "message": "Archive evidence is unavailable; documentary results only."},
    ]


async def test_the_response_wide_bounds_apply_again_after_interleaving(retrieval_case, journey, monkeypatch):
    from live_mem.core import chunk_render
    c = await two_namespaces(retrieval_case, journey)
    unbounded = await c.engine.query("space-a", "Mira adopted Pip", limit=5)
    assert len(unbounded["rag_chunks"]) == 4 and unbounded["partial"] is False
    sizes = [len(chunk_render.canonical(r["temporal_annotations"][0]).encode()) for r in unbounded["rag_chunks"]]
    # Each namespace fits its own budget; together they exceed this one by the last record.
    monkeypatch.setattr(chunk_render, "BYTES_PER_RESPONSE", sum(sizes[:3]))
    result = await c.engine.query("space-a", "Mira adopted Pip", limit=5)
    rows = result["rag_chunks"]
    assert [bool(r["temporal_annotations"]) for r in rows] == [True, True, True, False]
    row = rows[3]
    assert row["occurrences_partial"] is True and row["context_status"] == "partial"
    assert "Derived temporal annotation" not in row["text"] and "Context status: partial" in row["text"]
    assert result["partial"] is True
    assert result["warnings"] == [{"memory_id": row["memory_id"], "reason": "occurrence_budget_exceeded"}]
    # The untouched rows still state exactly what their text shows, in the same ranked order.
    assert [r["doc_id"] for r in rows] == [r["doc_id"] for r in unbounded["rag_chunks"]]
    for kept in rows[:3]:
        assert kept["occurrences_partial"] is False
        assert all(a["occurrence_id"] in kept["text"] for a in kept["temporal_annotations"])


class Answerer:
    """Captures the prompt a QA call builds; no model is involved."""

    def __init__(self):
        self.prompts = []

    async def generate_answer(self, prompt, *args, **kwargs):
        self.prompts.append(prompt)
        return "answer"

    async def _complete(self, messages, *args, **kwargs):
        self.prompts.append(str(messages))
        return SimpleNamespace(text="answer")

    def __getattr__(self, name):
        async def call(prompt=None, *args, **kwargs):
            self.prompts.append(str(prompt))
            return "answer"
        return call


async def test_question_answer_gives_an_annotated_passage_its_own_anchor_not_a_legacy_label(journey, monkeypatch):
    answerer = Answerer()
    monkeypatch.setattr(journey.server, "get_extractor", lambda: answerer)
    await ingest(journey.world, journey.extractor)
    result = await journey.server.question_answer(memory_id=MEMORY, question="What happened with Pip?")
    assert result["status"] == "ok", result
    prompt = "\n".join(answerer.prompts)
    assert "Selected anchor: 12 April 2022" in prompt and "Selected anchor: 12 January 2024" in prompt
    assert "Legacy context" not in prompt and "legacy_unannotated" not in prompt
    assert result.get("legacy_context_cost", {}).get("source_reads", 0) == 0  # no original was read


async def test_partial_batch_failure_rolls_back_candidate_vectors_and_preserves_active_document(journey):
    """#1090: a real first batch exists even though store_chunks never returns."""
    from qdrant_client.http import models as qmodels
    from qdrant_client.http.api.points_api import jsonable_encoder
    from mcp_memory.core import ingest_pipeline
    import mcp_memory.core.vector_store as vector_module

    before = await ingest(journey.world, journey.extractor)
    assert before['status'] == 'ok'
    old_doc = before['document_id']
    old_bundle = await journey.store.export_collection(MEMORY)
    assert len(old_bundle['points']) == 2
    ceiling = max(len(jsonable_encoder(qmodels.PointsList(points=[qmodels.PointStruct(**point)])).encode())
                  for point in old_bundle['points'])
    journey.monkeypatch.setattr(vector_module, 'MAX_QDRANT_UPSERT_BYTES', ceiling)
    real_upsert = journey.raw.upsert
    writes, cleanups = [], []

    def fail_second(**kwargs):
        writes.append(kwargs)
        if len(writes) == 2:
            raise TimeoutError('ambiguous candidate batch')
        return real_upsert(**kwargs)

    async def cleanup(memory_id, doc_id, **kwargs):
        cleanups.append((memory_id, doc_id, kwargs['delete_vectors']))
        deleted = await journey.store.delete_document_chunks(memory_id, doc_id) if kwargs['delete_vectors'] else 0
        journey.world.documents.pop(doc_id, None)
        return {'neo4j_deleted': True, 'qdrant_chunks_deleted': deleted, 's3_deleted': True, 'errors': []}

    journey.monkeypatch.setattr(journey.raw, 'upsert', fail_second)
    journey.monkeypatch.setattr(ingest_pipeline, 'delete_document_everywhere', cleanup)
    failed = await ingest(journey.world, journey.extractor)
    assert failed['status'] == 'error'
    assert 'transport_ambiguous' in failed['message']
    assert len(writes) == 2
    assert len(writes[0]['points']) == 1
    candidate = writes[0]['points'][0].payload['doc_id']
    assert candidate != old_doc
    assert cleanups == [(MEMORY, candidate, True)]
    assert await journey.world.get_active_doc_ids(MEMORY) == [old_doc]
    after = await journey.store.export_collection(MEMORY)
    assert after['points'] == old_bundle['points']


async def test_new_document_observations_default_and_invalid_reply_keeps_original(journey, monkeypatch):
    import base64
    from contextlib import asynccontextmanager
    from mcp_memory.config import Settings
    from mcp_memory.core import inference_runtime, storage
    from mcp_memory.core.documentary_notes import SCHEMA
    from mcp_memory.core.graph import GraphService
    from live_mem.core.graph_answer import _sources

    monkeypatch.delenv("DOCUMENTARY_OBSERVATIONS", raising=False)
    settings = Settings(_env_file=None)
    journey.settings.extraction_max_text_length = settings.extraction_max_text_length
    journey.settings.documentary_observations = settings.documentary_observations
    assert settings.documentary_observations is True
    with monkeypatch.context() as override:
        override.setenv("DOCUMENTARY_OBSERVATIONS", "false")
        assert Settings(_env_file=None).documentary_observations is False
    journey.settings.temporal_occurrence_extraction = False
    monkeypatch.setattr(journey.server, "settings", settings)
    monkeypatch.setattr(journey.server, "check_write_permission", lambda: None)
    world = journey.world
    monkeypatch.setattr(world, "get_document_by_hash", AsyncMock(return_value=None), raising=False)
    monkeypatch.setattr(world, "get_memory", AsyncMock(return_value=SimpleNamespace(ontology=YAML)))
    async def bounded_read(memory, doc_id, record, max_bytes, deadline):
        content = (await world.read_extracted_text(memory, doc_id, record)).encode()
        if len(content) > max_bytes:
            from mcp_memory.core.temporal import LegacySourceError
            raise LegacySourceError("read_limit", bytes_read=max_bytes)
        return content
    monkeypatch.setattr(world, "read_context_text", bounded_read, raising=False)
    monkeypatch.setattr(storage, "get_storage_service", lambda: world)
    journey.extractor._complete = AsyncMock(return_value=SimpleNamespace(text=payload()))

    quotes = ["Ada: I chose Excel.", "Lee: I suggest YNAB.", "Ada: I now choose Mint."]
    dates = ["May 2", "May 3", "May 4"]
    rows = [dict(note=q, quote=q, attribution=q.split(":")[0], date=d) for q, d in zip(quotes, dates)]
    documents = [[0, 1], [1], [0, 2], []]
    provider = SimpleNamespace(profile=SimpleNamespace(configured_model="test", max_output_tokens=4096),
                               complete=AsyncMock(side_effect=[
                                   SimpleNamespace(text=json.dumps({"observations": [rows[i] for i in ids]})
                                                   if ids else "invalid", finish_reason="stop")
                                   for ids in documents]))
    monkeypatch.setattr(inference_runtime, "get_inference_runtime", lambda: SimpleNamespace(chat_provider=lambda: provider))

    # Substitute only Neo4j/S3 transports. Run the product graph reader, vector
    # search, strict extraction and answer source assembly over the imported bytes.
    graph = object.__new__(GraphService)

    @asynccontextmanager
    async def session(*, source_effect):
        assert not source_effect
        def respond(cypher, args):
            assert "memory_id:$memory" in cypher and "ingestion_status:'succeeded'" in cypher
            return [dict(doc_id=k, filename=d["filename"], source_path=d["source_path"], sha256=d["doc_hash"],
                         notes=json.dumps(d.get("documentary_notes")), source_record=json.dumps(d["extracted_text"]))
                    for k, d in world.documents.items() if k in args["ids"] and d["memory_id"] == args["memory"]]
        async def run(cypher, **params):
            result = AsyncMock()
            result.__aiter__.return_value = respond(cypher, params)
            return result
        yield SimpleNamespace(run=run)

    graph.session = session
    monkeypatch.setattr(world, "documentary_observations", graph.documentary_observations, raising=False)
    orig_meta = world.get_documents_meta

    async def meta(memory_id, ids):
        return {k: {**v, "sha256": world.documents[k]["doc_hash"]}
                for k, v in (await orig_meta(memory_id, ids)).items()}
    monkeypatch.setattr(world, "get_documents_meta", meta)
    ids = []
    for n, selected in enumerate(documents):
        passage = "\n".join(f"{dates[i]}. {quotes[i]}" for i in selected) or "No decision was recorded."
        result = await journey.server.memory_ingest(memory_id=MEMORY, filename=f"decision-{n}.txt",
                            source_path=f"decision-{n}.txt", content_base64=base64.b64encode(passage.encode()).decode())
        assert result["status"] == "ok", result
        ids.append(result["document_id"])
        doc = world.documents[ids[-1]]
        assert world.texts[ids[-1]] == passage
        record = doc["documentary_notes"]
        assert record["text_sha256"] == hashlib.sha256(passage.encode()).hexdigest()
        assert record["incomplete_sections"] == int(not selected)
        assert [row["quote"] for row in record["notes"]] == [quotes[i] for i in selected]
    complete = await graph.documentary_observations(MEMORY, "Excel", [ids[0]])
    assert not complete["index_partial"] and len(complete["observations"]) == 1
    row = complete["observations"][0]
    assert row["doc_id"] == ids[0] and not ({"source_path", "filename", "sha256", "text_sha256"} & row.keys())
    assert set(complete["sources"]) == {ids[0]}
    assert set(complete["sources"][ids[0]]) == {"sha256", "text_sha256"}
    assert provider.complete.await_count == len(documents)
    assert all(call.args[0].response_schema_json == SCHEMA for call in provider.complete.await_args_list)
    search = await journey.server.memory_query(memory_id=MEMORY, query="Excel Mint YNAB decision", limit=8)
    assert search["status"] == "ok", search
    assert {row["doc_id"] for row in search["rag_chunks"]} == set(ids)
    assert search["documentary_observations"]["index_partial"]
    sources = _sources(search, "document")
    block = search["documentary_observations"]
    for bad in ({}, {ids[0]: {"sha256": "0"*64, "text_sha256": "0"*64}}):
        broken = {**search, "documentary_observations": {**block, "sources": bad}}
        assert not any(s.get("observation") for s in _sources(broken, "document"))
    assert {s["document_id"] for s in sources if not s.get("observation")} == set(ids)
    for doc_id, selected in zip(ids, documents):
        evidence = [s["observation_evidence"] for s in sources if s.get("observation") and s["document_id"] == doc_id]
        assert {e["quote"] for e in evidence} == {quotes[i] for i in selected}
        for e in evidence:
            assert world.texts[doc_id][e["start"]:e["end"]] == e["quote"]
            assert world.texts[doc_id].startswith(e["attribution"], e["attribution_start"])
            assert world.texts[doc_id].startswith(e["date"], e["date_start"])

    # Exercise the public answer path, including the origin of its citation
    # numbers after fitting raw document and archive passages before hints.
    from live_mem.core import graph_answer
    async def scoped(space_id, question, *, limit, scope, **kwargs):
        if scope == "document":
            return {**search, "space_id": space_id, "scope": scope, "memory_id": MEMORY}
        return {"status": "ok", "space_id": space_id, "scope": scope, "memory_id": "archive",
                "rag_chunks": [{"doc_id": "archive", "filename": "old.txt", "text": "Other source."}]}
    engine = SimpleNamespace(query=AsyncMock(side_effect=scoped), answer_graph=AsyncMock(return_value={}))
    async def reply(request):
        wire = json.loads(request.messages[1].content)["excerpts"]
        cited = next(r for r in wire if r.get("source_attribution") == "Ada")
        assert cited["text"] in quotes and cited["source_date"] in dates
        assert cited["search_hint_not_evidence"] in quotes
        return SimpleNamespace(finish_reason="stop", text=json.dumps({"text":"Excel","citations":[cited["number"]]}))
    reader = SimpleNamespace(profile=SimpleNamespace(context_window=64000, max_output_tokens=4096),
                             complete=AsyncMock(side_effect=reply))
    monkeypatch.setattr(graph_answer, "get_inference_runtime", lambda: SimpleNamespace(chat_provider=lambda: reader))
    for scopes in (["document"], ["document", "mid_archive"]):
        answer = await graph_answer.answer_question(engine, "space-a", "Excel", scopes, AsyncMock(return_value=None))
        assert answer["answer"]["status"] == "ok"
        corpus = next(c for c in answer["corpora"] if c["scope"] == "document")
        sent = json.loads(reader.complete.await_args.args[0].messages[1].content)["excerpts"]
        assert corpus["observations_index_partial"] is True
        assert corpus["observations_supplied"] == len([r for r in sent if "search_hint_not_evidence" in r]) > 0
        for row, source in zip(sent, answer["sources"], strict=True):
            assert (row["number"], row["origin"], row["text"]) == (source["number"], source["scope"], source["passage"])
        cited = answer["sources"][answer["answer"]["citations"][0]-1]
        assert cited["observation"] and cited["observation_evidence"]["attribution"] == "Ada"
        if len(scopes) == 2:
            assert any(r["origin"] == "mid_archive" for r in sent)
    # Legacy generation, bad quote, and mismatched hash cannot suppress the original.
    from mcp_memory.core import chunk_render, temporal
    with monkeypatch.context() as limit:
        # Exact wire size: a full row fits, one less byte must exclude it.
        size = len(json.dumps(complete))
        limit.setattr(chunk_render, "BYTES_PER_RESPONSE", size)
        assert await graph.documentary_observations(MEMORY, "Excel", [ids[0]]) == complete
        limit.setattr(chunk_render, "BYTES_PER_RESPONSE", size - 1)
        assert await graph.documentary_observations(MEMORY, "Excel", [ids[0]]) == {"observations": [], "index_partial": True}
    for key in ("LEGACY_SECONDS", "LEGACY_SOURCE_BYTES"):
        with monkeypatch.context() as limit:
            limit.setattr(temporal, key, 0)
            assert await graph.documentary_observations(MEMORY, "Excel", [ids[0]]) == {"observations": [], "index_partial": True}
    # A legacy source_date may actually be an event date. Downgrade the
    # metadata alone and keep the supported facts and the original source.
    legacy = world.documents[ids[0]]["documentary_notes"]["notes"][0]
    legacy.update(date="May 8", date_start=0)
    downgraded = await graph.documentary_observations(MEMORY, "Excel", [ids[0]])
    kept, = downgraded["observations"]
    assert kept["date"] == "" and "date_start" not in kept and kept["quote"] == legacy["quote"]
    del world.documents[ids[0]]["documentary_notes"]
    mixed = await graph.documentary_observations(MEMORY, "Excel Mint YNAB decision", ids)
    assert mixed["index_partial"] and {row["doc_id"] for row in mixed["observations"]} == {ids[1], ids[2]}
    world.documents[ids[1]]["documentary_notes"]["notes"][0]["quote"] = "L" * len(quotes[1])
    world.documents[ids[2]]["documentary_notes"]["text_sha256"] = "0" * 64
    degraded = await journey.server.memory_query(memory_id=MEMORY, query="Excel Mint YNAB", limit=8)
    assert degraded["documentary_observations"] == {"observations": [], "index_partial": True}
    assert {s["document_id"] for s in _sources(degraded, "document")} == set(ids)
    before = provider.complete.await_count
    for provenance in ("mid_archive", "document"):
        journey.settings.documentary_observations = provenance == "mid_archive"
        extra = await journey.server.memory_ingest(memory_id=MEMORY, filename=provenance + ".txt",
                            metadata={"provenance": provenance}, content_base64=base64.b64encode(b"extra").decode())
        assert extra["status"] == "ok" and "documentary_notes" not in world.documents[extra["document_id"]]
    assert provider.complete.await_count == before

    # The optional extractor must propagate cancellation on a later section.
    from mcp_memory.core import documentary_notes, ingest_pipeline
    journey.settings.documentary_observations = True
    cancelling = False
    async def cancel_next_section(text, provider, *, max_chars, on_section):
        nonlocal cancelling
        await on_section(0, len(text))
        cancelling = True
        await on_section(1, len(text))
        pytest.fail("the second section did not observe cancellation")
    monkeypatch.setattr(documentary_notes, "extract_notes", cancel_next_section)
    content = b"Another source document."
    stopped = await ingest_pipeline.run_ingest_pipeline(
        memory_id=MEMORY, content=content, filename="stop.txt",
        doc_hash=hashlib.sha256(content).hexdigest(), ontology=YAML, cancel_check=lambda: cancelling)
    assert stopped["status"] == "cancelled" and "documentary_observations" in stopped["message"]




def test_attribution_needs_exact_evidence_and_unambiguous_quote():
    from mcp_memory.core.documentary_notes import bind_notes
    text = "May 2. Ada: I chose Excel.\nMay 3. Lee: I suggest YNAB."
    rows = [
        {
            "note": "Ada chose Excel",
            "quote": "I chose Excel.",
            "attribution": "Ada:",
            "date": "May 2",
        }
    ]
    bound = bind_notes(text, rows)
    assert len(bound) == 1
    assert text[bound[0]["start"] : bound[0]["end"]] == "I chose Excel."
    assert bound[0]["attribution"] == "Ada:"
    assert not bind_notes(text, [{**rows[0], "quote": "I suggest YNAB."}])
    dated = bind_notes(text, [{**rows[0], "quote": "May 2. Ada: I chose Excel."}])
    assert dated[0]["attribution_start"] == text.index("Ada:")
    assert not bind_notes(text, [{**rows[0], "quote": "invented"}])
    assert not bind_notes(text + text, rows)
    unknown = bind_notes(
        text, [{**rows[0], "attribution": "unknown person", "date": "2027"}]
    )
    assert unknown == []
    event = "May 2. Ada: I will move to Mint on May 4."
    quote = "Ada: I will move to Mint on May 4."
    observed, = bind_notes(event, [dict(note="Planned move", quote=quote, attribution="Ada", date="May 4")])
    assert observed["date"] == "" and "date_start" not in observed
    observed, = bind_notes(event, [dict(note="Planned move", quote=quote, attribution="Ada", date="May 2")])
    assert observed["date"] == "May 2" and observed["date_start"] == 0
    from mcp_memory.core.documentary_notes import verified_note
    for prefix in ("May 2 — ", "May 2 ", "May 2. ", "May 2: "):
        full = prefix + quote
        row, = bind_notes(full, [dict(note="Planned move", quote=full, attribution="Ada", date="May 2")])
        assert row["date"] == "May 2" and verified_note(full, row)
    midline, = bind_notes("On May 4, " + quote, [dict(note="Planned move", quote=quote, attribution="Ada", date="May 4")])
    assert not midline["date"] and verified_note("On May 4, " + quote, midline)
    # A model-supplied prefix in the middle of prose cannot support a source date.
    middle = "Example: May 2. " + quote
    assert bind_notes(middle, [dict(note="Move", quote="May 2. " + quote, attribution="Ada", date="May 2")]) == []



def test_notes_retain_source_and_fit_a_bound():
    from mcp_memory.core.documentary_notes import bind_notes, select_notes
    text = "Ada chose Excel."
    notes = bind_notes(
        text, [dict(note="Excel was selected", quote=text, attribution="", date="")]
    )
    docs = [
        dict(
            doc_id="abc",
            filename="decisions.md",
            source_path="decisions.md",
            sha256="d" * 64,
            text_sha256="b" * 64,
            notes=notes,
        )
    ]
    result = select_notes(docs, "What tool was selected?", max_notes=1)
    assert len(select_notes([{**docs[0], "notes": notes * 120}], "selected")) == 96
    assert len(result) == 1 and result[0]["doc_id"] == "abc"
    assert result[0]["quote"] == text and result[0]["sha256"] == "d" * 64


def test_sender_metadata_only_applies_to_the_adjacent_paragraph():
    from mcp_memory.core.documentary_notes import bind_notes
    body = '{"author":"Mae"}\n\nI choose Mint.\n\n{"author":"Lee"}\n\nI suggest Rose.'
    item = dict(
        note="Product suggestion", quote="I suggest Rose.", attribution="Mae", date=""
    )
    assert bind_notes(body, [item]) == []
    (row,) = bind_notes(body, [{**item, "attribution": "Lee"}])
    assert body[row["attribution_start"] : row["attribution_start"] + 3] == "Lee"
    oversized = json.dumps({"role": "Lee", "extra": "x"*1100}) + "\n\nI suggest Rose."
    assert not bind_notes(oversized, [{**item, "attribution": "Lee"}])



def test_supplements_preserve_raw_budget_and_cannot_relabel_another_generation():
    import json
    from live_mem.core.graph_answer import _fit, _payload, _sources

    chunk = dict(
        doc_id="one", filename="one.txt", text="Raw original.", sha256="d" * 64
    )
    row = dict(
        doc_id="one",
        sha256=chunk["sha256"],
        text_sha256="b" * 64,
        note="source fact",
        quote="hello",
        start=0,
        end=5,
        attribution="",
        date="",
    )
    result = {
        "rag_chunks": [chunk],
        "documentary_observations": {
            "observations": [
                row,
                {**row, "sha256": "a" * 64},
                {**row, "doc_id": "two"},
                {**row, "attribution": "unanchored"},
            ]
        },
    }
    sources = [
        {**s, "number": i} for i, s in enumerate(_sources(result, "document"), 1)
    ]
    assert len(sources) == 2 and sources[1]["passage"] == "hello"
    assert len(_sources(result, "mid_archive")) == 1
    for room in (
        60,
        120,
        len(_payload("which?", sources)) - 1,
        len(_payload("which?", sources)),
    ):
        raw = _fit("which?", sources[:1], room)
        fitted = _fit("which?", sources, room)
        if raw is None:
            assert fitted is None
        else:
            assert fitted[:1] == raw
            assert len(_payload("which?", fitted)) <= room
            assert (len(fitted) == 2) == (room >= len(_payload("which?", sources)))

async def test_observations_respect_the_existing_extraction_text_limit():
    from mcp_memory.core.documentary_notes import extract_notes
    provider = SimpleNamespace(profile=SimpleNamespace(configured_model="test", max_output_tokens=4096),
                               complete=AsyncMock(return_value=SimpleNamespace(
                                   text='{"observations":[]}', finish_reason="stop")))
    result = await extract_notes("first and second", provider, max_chars=5)
    assert provider.complete.await_args.args[0].messages[1].content == "first"
    assert result["incomplete_sections"] == 1

async def test_observation_offsets_survive_section_boundaries_and_date_prefixes():
    from mcp_memory.core.documentary_notes import extract_notes, verified_note
    quote = "Ada: I chose Excel."
    source = "🥝é" * 5000 + "\n\nMay 23. " + quote + " " * 9000
    row = dict(note="Excel", quote=quote, attribution="Ada", date="May 2")
    provider = SimpleNamespace(profile=SimpleNamespace(configured_model="test", max_output_tokens=4096),
                               complete=AsyncMock(side_effect=[
                                    SimpleNamespace(text=json.dumps({"observations": rows}), finish_reason="stop")
                                    for rows in ([], [row])]))
    result = await extract_notes(source, provider, max_chars=len(source))
    note, = result["notes"]
    assert verified_note(source, note) and note["start"] == source.index(quote)
    assert note["date"] == "" and result["incomplete_sections"] == 0
    assert len(source[:note["start"]].encode()) > note["start"]


async def test_observation_sections_share_deadline_stop_on_failure_and_honor_cancellation(journey, monkeypatch):
    import asyncio
    from mcp_memory.core.documentary_notes import extract_notes
    from mcp_memory.core.ingest_pipeline import IngestCancelled
    source = "a" * 48000
    profile = SimpleNamespace(configured_model="test", max_output_tokens=4096)
    ok = SimpleNamespace(text='{"observations":[]}', finish_reason="stop")
    original, deadlines = asyncio.timeout_at, []
    def record(deadline):
        deadlines.append(deadline)
        return original(deadline)
    monkeypatch.setattr(asyncio, "timeout_at", record)
    for failure in (TimeoutError(), SimpleNamespace(text=ok.text, finish_reason="length")):
        provider = SimpleNamespace(profile=profile, complete=AsyncMock(side_effect=[ok, failure]))
        progress = AsyncMock()
        before = asyncio.get_running_loop().time()
        out = await extract_notes(source, provider, max_chars=len(source), on_section=progress)
        assert out["incomplete_sections"] > 0 and not out["notes"]
        assert provider.complete.await_count == 2 and deadlines[-1] == deadlines[-2]
        assert before + 119 <= deadlines[-1] <= asyncio.get_running_loop().time() + 120
        assert [x.args for x in progress.await_args_list] == [(0, 48000), (16000, 48000)]
    provider = SimpleNamespace(profile=profile, complete=AsyncMock(return_value=ok))
    with pytest.raises(IngestCancelled):
        await extract_notes(source, provider, max_chars=len(source), on_section=AsyncMock(side_effect=[None, IngestCancelled()]))
    assert provider.complete.await_count == 1


async def test_document_restore_preserves_valid_observation_record_only(journey):
    from contextlib import asynccontextmanager
    from mcp_memory.core.graph import GraphService
    graph = object.__new__(GraphService)
    @asynccontextmanager
    async def session():
        yield object()
    graph.session = session
    graph._run_consumed = AsyncMock()
    valid = json.dumps({"notes": [], "incomplete_sections": 0, "text_sha256": "a" * 64})
    docs = [{"id": str(i), "documentary_notes": value} for i, value in enumerate((valid, "bad", None))]
    out = await graph._import_memory_page({"memory": {"id": MEMORY}, "documents": docs})
    calls = [c for c in graph._run_consumed.await_args_list if "CREATE (d:Document" in c.args[1]]
    assert out["documents"] == len(calls) == 3
    assert all("documentary_notes: $documentary_notes" in c.args[1] for c in calls)
    assert [c.kwargs["documentary_notes"] for c in calls] == [valid, None, None]


async def test_retrieval_and_ingestion_logs_carry_no_query_entity_or_passage_content(journey, monkeypatch, capfd):
    """#2530: ordinary Graph logs hold counts and identifiers, never memory-derived content."""
    planted_entity = "Quillon-Ardent-Entity"
    answerer = Answerer()
    monkeypatch.setattr(journey.server, "get_extractor", lambda: answerer)
    context = SimpleNamespace(documents=[], relations=[], related_entities=[])

    async def search_entities(*_args, **_kwargs):
        return [{"name": planted_entity, "type": "Person"}]

    async def get_entity_context(*_args, **_kwargs):
        return context

    monkeypatch.setattr(journey.world, "search_entities", search_entities, raising=False)
    monkeypatch.setattr(journey.world, "get_entity_context", get_entity_context, raising=False)
    # Every retrieved chunk is filtered out as well, so the below-threshold previews run too.
    monkeypatch.setattr(journey.server, "settings", SimpleNamespace(rag_score_threshold=2.0, rag_chunk_limit=8))
    await ingest(journey.world, journey.extractor)
    assert (await journey.server.memory_query(memory_id=MEMORY, query="Mira adopted Pip", limit=5))["status"] == "ok"
    monkeypatch.setattr(journey.server, "settings", SimpleNamespace(rag_score_threshold=None, rag_chunk_limit=8))
    assert (await journey.server.question_answer(memory_id=MEMORY, question="What did Mira adopt?"))["status"] == "ok"
    monkeypatch.setattr(journey.server, "settings", SimpleNamespace(rag_score_threshold=2.0, rag_chunk_limit=8))
    await journey.server.question_answer(memory_id=MEMORY, question="What did Mira adopt?")
    logs = capfd.readouterr().err
    assert MEMORY in logs  # identifiers stay available to operators
    for content in ("Mira", "adopt", planted_entity, "Session A", "Session B", "last week"):
        assert content not in logs, content
