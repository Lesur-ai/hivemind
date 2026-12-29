# -*- coding: utf-8 -*-
"""
Pipeline d'ingestion réutilisable (synchrone et asynchrone).

Ce module factorise le cœur de l'ingestion d'un document afin qu'il soit
appelé à l'identique par :
- l'outil MCP synchrone `memory_ingest` (server.py) ;
- le worker de la file d'ingestion asynchrone (`ingest_queue.py`).

Il fournit aussi :
- `resolve_ingestion()` : la logique d'idempotence par `source_path` + `sha256` ;
- `delete_document_everywhere()` : suppression multi-backend ordonnée et
  compensable (Qdrant → Neo4j → S3 ; S3 en dernier pour ne pas créer d'orphelin
  vu par storage_check), utilisée par le remplacement, l'annulation et l'outil
  `document_delete`.

Conception (cf. DESIGN/INGESTION_ASYNCHRONE.md) :
- l'état d'ingestion durable est porté par le nœud Document (`ingestion_status`),
  marqué `succeeded` UNIQUEMENT après succès de Neo4j ET Qdrant ;
- l'annulation est coopérative : testée aux frontières de phase, jamais au
  milieu d'une transaction d'enrichissement du graphe.
"""

from __future__ import annotations

import asyncio
import gc
import hashlib
import json
import sys
import time as _time
import uuid
from functools import partial, wraps
from typing import Any, Awaitable, Callable, Dict, Optional
from weakref import WeakValueDictionary

from hivemind_inference import EmbeddingResult, InferenceError

from ..config import get_settings
from .ontology import is_automatic_ontology_name


# The supported Graph runtime admits ordinary ingestions concurrently. A stale
# second admission must never roll back the first one's stable candidate.
_active_archive_generations: dict[str, asyncio.Task] = {}


class IngestCancelled(Exception):
    """Levée quand un job est annulé à une frontière de phase sûre."""


# Type des callbacks
ProgressCallback = Callable[[str, int, Dict[str, Any]], Awaitable[None]]
CancelCheck = Callable[[], bool]


def _guard_namespace_mutation(method):
    """Guard a keyword-scoped ingestion mutation before its first effect."""

    @wraps(method)
    async def guarded(*args, **kwargs):
        memory_id = kwargs.get("memory_id")
        if memory_id is None and args:
            memory_id = args[0]
        from .maintenance import get_maintenance_coordinator

        async with get_maintenance_coordinator().ordinary(memory_id):
            return await method(*args, **kwargs)

    return guarded


def _merge_embedding_results(
    results: list[EmbeddingResult],
) -> EmbeddingResult:
    """Merge des batches seulement si leur identité embedding est identique.

    Les quatre champs comparés sont exactement ceux que le résultat normalisé
    apporte au consommateur Qdrant. La comparaison et la reconstruction ont lieu
    avant tout appel au vector store : une dérive provider/model/dimensions
    échoue donc sans création de collection ni écriture partielle.
    """
    if not results:
        raise RuntimeError(
            "embedding provider returned no normalized batch result"
        )

    first = results[0]
    if type(first) is not EmbeddingResult:
        raise RuntimeError(
            "embedding provider returned an invalid normalized batch result"
        )

    identity = (
        first.configured_model,
        first.resolved_model,
        first.model_evidence,
        first.effective_dimensions,
    )
    vectors: list[tuple[float, ...]] = []

    for result in results:
        if type(result) is not EmbeddingResult:
            raise RuntimeError(
                "embedding provider returned an invalid normalized batch result"
            )
        if (
            result.configured_model,
            result.resolved_model,
            result.model_evidence,
            result.effective_dimensions,
        ) != identity:
            # Value-free by design: model identities may be provider-derived and
            # must never be copied into an outward exception.
            raise RuntimeError("embedding identity changed between batches")
        vectors.extend(result.vectors)

    def _complete_usage_sum(field: str) -> int | None:
        values = [getattr(result, field) for result in results]
        if any(value is None for value in values):
            return None
        return sum(values)

    return EmbeddingResult(
        vectors=tuple(vectors),
        configured_model=first.configured_model,
        resolved_model=first.resolved_model,
        model_evidence=first.model_evidence,
        effective_dimensions=first.effective_dimensions,
        input_tokens=_complete_usage_sum("input_tokens"),
        total_tokens=_complete_usage_sum("total_tokens"),
    )


# =============================================================================
# Services (réutilise les singletons lazy-loaded des modules core)
# =============================================================================


def _text_converter_provenance(extension: str) -> dict[str, str]:
    from importlib.metadata import version
    from platform import python_version
    packages = {"pdf": "pypdf", "docx": "python-docx", "html": "beautifulsoup4", "htm": "beautifulsoup4"}
    package = packages.get(extension)
    return {"converter_id": "mcp_memory.server._extract_text:" + extension,
            "converter_version": (version(package) if package else "python-" + python_version()) + ":v1"}


def _graph():
    from .graph import get_graph_service
    return get_graph_service()


def _storage():
    from .storage import get_storage_service
    return get_storage_service()


def _extractor():
    from .extractor import get_extractor_service
    return get_extractor_service()


def _embedder():
    from .embedder import get_embedding_service
    return get_embedding_service()


def _chunker():
    from .chunker import get_chunker
    return get_chunker()


def _vector_store():
    from .vector_store import get_vector_store
    return get_vector_store()


# =============================================================================
# Suppression multi-backend ordonnée (Qdrant → Neo4j → S3)
# =============================================================================

_document_cleanup_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


def _serialize_document_cleanup(method):
    @wraps(method)
    async def guarded(memory_id, *args, **kwargs):
        # Historical documents can refer to one original. Decide last ownership
        # and delete together, so parallel deletes do not both retain the object.
        async with _document_cleanup_locks.setdefault(memory_id, asyncio.Lock()):
            return await method(memory_id, *args, **kwargs)

    return guarded


@_guard_namespace_mutation
@_serialize_document_cleanup
async def delete_document_everywhere(
    memory_id: str,
    doc_id: str,
    uri: Optional[str] = None,
    *,
    delete_vectors: bool = True,
) -> Dict[str, Any]:
    """
    Supprime un document de TOUS les backends, dans un ordre sûr.

    Ordre : Qdrant (chunks) → Neo4j (graphe + entités orphelines) → S3 (objet).
    L'objet S3 est retiré EN DERNIER : tant que le nœud Neo4j existe encore et
    pointe dessus, storage_check ne le considère pas comme orphelin.
    Une référence incertaine bloque la suppression avant toute mutation.
    Une erreur Neo4j préserve les objets. Les échecs partiels sont renvoyés dans
    `errors` pour permettre leur traitement.

    Args:
        memory_id: ID de la mémoire
        doc_id: UUID du document à supprimer
        uri: URI S3 (optionnel — récupéré depuis le graphe si absent)
        delete_vectors: False seulement si aucune écriture Qdrant n'a encore
                        été tentée pour ce document
    """
    result: Dict[str, Any] = {
        "neo4j_deleted": False,
        "entities_deleted": 0,
        "relations_deleted": 0,
        "qdrant_chunks_deleted": 0,
        "s3_deleted": False,
        "errors": [],
    }

    publisher = _active_archive_generations.get(doc_id)
    if publisher is not None and publisher is not asyncio.current_task():
        result["errors"].append("archive generation still in progress")
        return result

    # Resolve and check ownership before deleting any backend state. A failed
    # lookup leaves the document and its reference available for a retry.
    remove_original = False
    try:
        if uri is None:
            info = await _graph().get_document(memory_id, doc_id)
            if info:
                uri = info.get("uri")
        if uri:
            storage = _storage()
            aliases = storage.references.aliases(memory_id, uri)
            remove_original = not await _graph().has_other_original_reference(
                memory_id, doc_id, aliases,
            )
    except Exception:
        result["errors"].append("s3: original ownership could not be verified")
        return result

    # 1. Qdrant (chunks vectoriels)
    if delete_vectors:
        try:
            result["qdrant_chunks_deleted"] = await _vector_store().delete_document_chunks(memory_id, doc_id)
        except Exception as e:
            from .vector_store import EmbeddingCollectionError

            if isinstance(e, EmbeddingCollectionError):
                # Identity/unavailability means Qdrant ownership was not
                # decided. Deleting Neo4j/S3 anyway would orphan vectors whose
                # safe target is precisely what the resolver refused to guess.
                raise
            result["errors"].append(f"qdrant: {e}")
            print(f"⚠️ [delete_everywhere] Qdrant: {e}", file=sys.stderr)

    # 2. Neo4j (document + entités orphelines)
    graph_failed = False
    try:
        graph_res = await _graph().delete_document(memory_id, doc_id)
        result["neo4j_deleted"] = bool(graph_res.get("deleted"))
        result["entities_deleted"] = graph_res.get("entities_deleted", 0)
        result["relations_deleted"] = graph_res.get("relations_deleted", 0)
    except Exception as e:
        graph_failed = True
        result["errors"].append(f"neo4j: {e}")
        print(f"⚠️ [delete_everywhere] Neo4j: {e}", file=sys.stderr)

    # 2b. Texte extrait retenu de CETTE génération (T04b) : clé dérivée du
    #     doc_id, après Neo4j et seulement si le graphe ne le référence plus.
    if not graph_failed:
        try:
            if not await _storage().delete_extracted_text(memory_id, doc_id):
                result["errors"].append("s3: retained text deletion not confirmed")
        except Exception as e:
            result["errors"].append(f"s3: {e}")
            print(f"⚠️ [delete_everywhere] S3 retained text: {e}", file=sys.stderr)

    # 3. Remove the original only after graph deletion is confirmed.
    if remove_original and not graph_failed:
        try:
            result["s3_deleted"] = await storage.delete_document(memory_id, uri)
            if not result["s3_deleted"]:
                result["errors"].append("s3: original deletion not confirmed")
        except Exception as e:
            result["errors"].append(f"s3: {e}")
            print(f"⚠️ [delete_everywhere] S3: {e}", file=sys.stderr)

    return result


# =============================================================================
# Idempotence : résolution par source_path + sha256
# =============================================================================

async def resolve_ingestion(
    memory_id: str,
    source_path: Optional[str],
    doc_hash: str,
    replace_existing: bool,
) -> Dict[str, Any]:
    """
    Décide de l'action à mener pour un (source_path, sha256) donné.

    Retourne un dict :
      {"action": "ingest"|"skip"|"replace"|"conflict",
       "existing": {...} | None,
       "reason": str}

    Règles (cf. DESIGN §5.3) :
      - source_path inconnu                         → ingest
      - connu, même sha, ingestion succeeded        → skip
      - connu, même sha, ingestion NON succeeded    → replace (ingestion partielle)
      - connu, sha différent, replace_existing=True → replace
      - connu, sha différent, replace_existing=False→ conflict (changed_skipped)
      - source_path absent → fallback dédup SHA-256 (hash)
    """
    graph = _graph()
    norm = graph.normalize_source_path(source_path)

    # norm_source_path est remonté pour servir de clé canonique à la file
    # d'ingestion (comparaisons coalescing / in-flight cohérentes avec Neo4j).
    if not norm:
        # Legacy : pas de source_path → dédup historique par hash
        existing = await graph.get_document_by_hash(memory_id, doc_hash)
        if existing and not replace_existing:
            return {"action": "skip", "existing": {"id": existing.id, "filename": existing.filename}, "reason": "hash_match_legacy", "norm_source_path": None}
        if existing and replace_existing:
            return {"action": "replace", "existing": {"id": existing.id, "filename": existing.filename}, "reason": "hash_match_force", "norm_source_path": None}
        return {"action": "ingest", "existing": None, "reason": "new_no_source_path", "norm_source_path": None}

    existing = await graph.get_document_by_source_path(memory_id, norm)
    if not existing:
        return {"action": "ingest", "existing": None, "reason": "new_source_path", "norm_source_path": norm}

    same_hash = (existing.get("hash") == doc_hash)
    succeeded = (existing.get("ingestion_status") == "succeeded")

    if same_hash and succeeded:
        return {"action": "skip", "existing": existing, "reason": "same_checksum_succeeded", "norm_source_path": norm}
    if same_hash and not succeeded:
        # Ingestion précédente incomplète (ex. crash entre Neo4j et Qdrant)
        return {"action": "replace", "existing": existing, "reason": "same_checksum_incomplete", "norm_source_path": norm}
    # Checksum différent
    if replace_existing:
        return {"action": "replace", "existing": existing, "reason": "checksum_changed_replace", "norm_source_path": norm}
    return {"action": "conflict", "existing": existing, "reason": "checksum_changed_no_replace", "norm_source_path": norm}


# =============================================================================
# Pipeline principal
# =============================================================================

@_guard_namespace_mutation
async def run_ingest_pipeline(
    *,
    memory_id: str,
    content: bytes,
    filename: str,
    doc_hash: str,
    metadata: Optional[Dict[str, Any]] = None,
    source_path: Optional[str] = None,
    source_modified_at: Optional[str] = None,
    last_ingest_job_id: Optional[str] = None,
    replace_doc_id: Optional[str] = None,
    ontology: Optional[str] = None,
    progress_cb: Optional[ProgressCallback] = None,
    cancel_check: Optional[CancelCheck] = None,
    commit_ticket: Any = None,
) -> Dict[str, Any]:
    """
    Exécute le pipeline d'ingestion complet pour un document déjà décodé.

    Pré-requis assurés par l'appelant : validation memory_id/filename, contrôle
    d'accès/écriture, décodage base64, contrôle de taille, résolution
    d'idempotence (skip/conflict gérés en amont).

    Étapes : S3 candidate → texte → LLM → chunking → embeddings →
    Neo4j candidate doc(running) → entités/relations → Qdrant vectors →
    [commutation atomique si remplacement : promote_candidate_document + purge post-activation] →
    finalize(succeeded).

    Args:
        replace_doc_id: si fourni, l'ingestion s'exécute en double-buffering : la version
                        candidate est préparée et vectorisée sans toucher à l'ancien document.
                        La commutation atomique s'effectue en fin de pipeline et l'ancien
                        document est purgé en post-activation traçable.
        ontology: nom d'ontologie ou YAML optionnel pour surcharger l'ontologie par défaut de la mémoire.
        progress_cb: async (current_step, progress_percent, extra) — observabilité.
        cancel_check: callable() -> bool — testé aux frontières de phase.

    Returns:
        dict de stats (même forme que l'ancien memory_ingest).
    """
    settings = get_settings()
    _t0 = _time.monotonic()
    _steps_log = []

    async def _report(step: str, percent: int, msg: str, **extra):
        _steps_log.append({"t": round(_time.monotonic() - _t0, 1), "msg": msg})
        print(f"📋 [Ingest] {msg}", file=sys.stderr)
        sys.stderr.flush()
        if progress_cb:
            try:
                await progress_cb(step, percent, {"message": msg, **extra})
            except Exception:
                pass

    def _check_cancel(where: str):
        if cancel_check and cancel_check():
            raise IngestCancelled(where)

    content_size = len(content)
    file_ext = filename.lower().rsplit('.', 1)[-1] if '.' in filename else ''
    s3_uploaded_uri: Optional[str] = None
    doc_id: Optional[str] = None
    vector_write_attempted = False
    is_promoted = False
    archive_generation = None
    endpoint_correction = None  # #2743 counts, set once extraction completes
    ticket_state = "none"  # #1281: none | open | reported

    try:
        # Vérifier la mémoire + ontologie (nécessaire pour l'extraction)
        memory = await _graph().get_memory(memory_id)
        if not memory:
            return {"status": "error", "message": f"Memory '{memory_id}' not found"}
        from .ontology_setup import chosen_definition
        chosen = chosen_definition(memory)
        mode = getattr(memory, "ontology_setup_mode", None)
        if mode == "named" and ontology is not None and ontology != chosen:
            raise ValueError("ontology is fixed at creation")
        if mode == "automatic" and not is_automatic_ontology_name(memory.ontology):
            raise ValueError("automatic ontology requires the complete initial batch")
        ontology_to_use = chosen or ontology or memory.ontology
        if (ontology is None or mode == "automatic") and is_automatic_ontology_name(memory.ontology):
            automatic = await _graph().load_automatic_ontology(memory_id)
            if not automatic or not automatic.get("ontology_yaml"):
                raise ValueError("automatic ontology default is unavailable")
            if mode == "automatic" and ontology is not None and ontology != automatic["ontology_yaml"]:
                raise ValueError("ontology is fixed at creation")
            ontology_to_use = automatic["ontology_yaml"]
        if not ontology_to_use:
            return {
                "status": "error",
                "message": f"Memory '{memory_id}' has no ontology.",
            }

        # Remplacement transactionnel (Double-Buffering / Safe-Replace) :
        # L'ancien document n'est PAS supprimé avant l'ingestion de la nouvelle version.
        # Il reste actif jusqu'à la commutation finale réussie, évitant toute perte de données en cas d'erreur.
        if replace_doc_id:
            _check_cancel("before_replace")
            await _report("replace", 8, f"🔄 Safe replace: preparing candidate version to replace {replace_doc_id}")

        # --- S3 ---
        _check_cancel("before_s3")
        await _report("s3_upload", 10, f"📤 Upload S3 ({content_size} bytes)...")
        storage = _storage()
        upload_options = {}
        if source_path and metadata and metadata.get("provenance") == "mid_archive":
            identity = json.dumps(
                [memory_id, _graph().normalize_source_path(source_path), doc_hash, replace_doc_id],
                ensure_ascii=True, separators=(",", ":"),
            )
            token = hashlib.sha256(identity.encode("ascii")).hexdigest()
            generation_id = str(uuid.uuid5(uuid.NAMESPACE_URL, "hivemind:mid-archive:" + token))
            if generation_id in _active_archive_generations:
                raise RuntimeError("Archive generation already in progress")
            _active_archive_generations[generation_id] = asyncio.current_task()
            archive_generation = generation_id
            key = storage.generation_key(memory_id, generation_id)
            aliases = storage.references.aliases(memory_id, key)
            # Drain a deletion that may already have removed the catalogue row
            # but still owns the final object DELETE. Later deletes see our task.
            async with _document_cleanup_locks.setdefault(memory_id, asyncio.Lock()):
                if (await _graph().get_document(memory_id, generation_id) is not None
                        or await _graph().has_other_original_reference(memory_id, generation_id, aliases)):
                    raise RuntimeError("Archive generation already has a catalogue owner")
            upload_options["archive_token"] = token
        else:
            generation_id = str(uuid.uuid4())
        s3_result = await storage.upload_document(
            memory_id=memory_id, filename=filename, content=content, metadata=metadata,
            document_id=generation_id, **upload_options,
        )
        s3_uploaded_uri = s3_result["uri"]
        await _report("s3_upload", 12, "✅ S3 upload complete")

        # --- Extraction texte ---
        _check_cancel("before_text")
        await _report("text_extract", 15, f"📄 Extracting text ({file_ext})...")
        from ..server import _extract_text  # réutilise l'extracteur de formats existant
        text = _extract_text(content, filename)
        if not text:
            # Rien d'exploitable : on nettoie l'objet S3 pour ne pas créer d'orphelin
            cleanup = await _rollback(memory_id, None, s3_uploaded_uri)
            result = {"status": "warning", "message": "Document uploaded, but text extraction failed"}
            if cleanup["errors"]:
                result["cleanup"] = cleanup
            return result

        await _report("text_extract", 15, f"📄 Extracted {len(text)} characters")
        # #2533 (AUDIT-11-R1): the size ceiling applies before any index of the text.
        from .extractor import check_extraction_text_length
        check_extraction_text_length(text)
        del content
        gc.collect()

        # --- Extraction LLM (entités/relations) ---
        _check_cancel("before_llm")

        async def _extraction_progress(event: str, data: dict):
            if event == "extraction_start":
                total = data.get("chunks_total", 1)
                await _report("llm_extract", 15, f"🔍 LLM extraction: {total} chunk(s)", chunks_total=total)
            elif event == "extraction_chunk_done":
                chunk = data.get("chunk", 0)
                total = max(1, data.get("chunks_total", 1))
                pct = 15 + int(45 * chunk / total)  # 15 → 60
                # #2743: extra provider calls stay visible per chunk (counts only).
                corrections = data.get("endpoint_corrections", 0)
                correction = (f" (endpoint corrections: {corrections}, relations withdrawn: "
                              f"{data.get('relations_withdrawn', 0)})" if corrections else "")
                await _report(
                    "llm_extract", pct,
                    f"🔍 Chunk {chunk}/{total} : +{data.get('entities_new', 0)}E +{data.get('relations_new', 0)}R"
                    + correction,
                    chunk=chunk, chunks_total=total,
                )

        from .ontology import get_ontology_manager
        ontology_label = get_ontology_manager().get_ontology_label(ontology_to_use)
        await _report("llm_extract", 15, f"🔍 Starting LLM extraction (ontology: {ontology_label})...")
        from .temporal import ExtractionSource, bind_context_only, bind_source
        # The source index is linear in the text but still large: off the loop.
        source_context = await asyncio.to_thread(ExtractionSource, text, markdown=file_ext == "md")
        # Occurrence extraction is experimental and off unless explicitly True
        # (#999): off, the provider receives exactly the 1.6.2 extraction
        # request and spontaneous temporal output is discarded unvalidated.
        occurrences_requested = getattr(settings, "temporal_occurrence_extraction", False) is True
        if occurrences_requested:
            extraction = await _extractor().extract_with_ontology_chunked(
                text, ontology_to_use, progress_callback=_extraction_progress,
                source_context=source_context,
            )
        else:
            extraction = await _extractor().extract_with_ontology_chunked(
                text, ontology_to_use, progress_callback=_extraction_progress,
                discard_temporal_output=True,
            )
        endpoint_correction = {"calls": extraction.endpoint_corrections,
                               "relations_withdrawn": extraction.relations_withdrawn}
        await _report(
            "llm_extract", 60,
            f"✅ Extraction: {len(extraction.entities)} entities, {len(extraction.relations)} relations",
        )

        # --- RAG : chunking + embeddings en mémoire (avant toute mutation graphe/vecteur) ---
        doc_id = generation_id
        if occurrences_requested:
            extraction = bind_source(
                extraction, source_context, memory_id, doc_id, doc_hash,
                _text_converter_provenance(file_ext),
            )
        else:
            extraction = bind_context_only(extraction, source_context, _text_converter_provenance(file_ext))
        # Retain the exact coordinate text with the candidate (T04b). A text
        # that cannot be retained fails the candidate; rollback deletes it.
        text_record = None
        if extraction.source_text is not None:
            from .temporal import extracted_text_record
            await _storage().put_extracted_text(memory_id, doc_id, extraction.source_text)
            text_record = extracted_text_record(extraction.text_provenance, memory_id, doc_id)
        note_record = None
        if (getattr(settings, "documentary_observations", False) is True and text_record is not None
                and (metadata or {}).get("provenance") != "mid_archive"):
            try:
                from .documentary_notes import extract_notes
                from .inference_runtime import get_inference_runtime
                async def note_progress(position, limit):
                    _check_cancel("documentary_observations")
                    await _report("llm_extract", 60, f"Documentary observations: {position}/{limit} characters")

                note_record = await extract_notes(
                    text, get_inference_runtime().chat_provider(), max_chars=settings.extraction_max_text_length,
                    on_section=note_progress,
                )
                note_record["text_sha256"] = source_context.text_sha256
            except IngestCancelled:
                raise
            except Exception as exc:
                print(f"[Ingest] Optional observations unavailable ({type(exc).__name__})", file=sys.stderr)
                # This secondary extraction must preserve the indexed source.
                note_record = None
        chunks_stored = 0
        EMBED_BATCH_SIZE = 5
        chunks = []
        embedding_result = None

        try:
            await _report("chunking", 65, "🧩 Semantic chunking...")
            loop = asyncio.get_event_loop()
            chunks = await loop.run_in_executor(None, _chunker().chunk_document, text, filename)
            await _report("chunking", 70, f"🧩 Created {len(chunks)} chunks")

            if chunks:
                for chunk in chunks:
                    chunk.doc_id = doc_id
                    chunk.memory_id = memory_id

                if text_record is not None:
                    # Offsets of each passage plus its context and the occurrence
                    # records whose fact evidence overlaps it (T05). The embedded
                    # string (chunk.text) is not touched. The origin comes from
                    # this generation's record, as reindex derives it (#999).
                    from .chunk_annotation import annotate_chunks
                    from .temporal import SourceRef, annotation_origin_for
                    await loop.run_in_executor(
                        None, partial(
                            annotate_chunks, chunks, source_context, extraction.occurrences,
                            SourceRef(memory_id=memory_id, doc_id=doc_id, sha256=doc_hash,
                                      text_sha256=source_context.text_sha256),
                            origin=annotation_origin_for(text_record)),
                    )

                chunk_texts = [c.text for c in chunks]
                total_chunks = len(chunk_texts)
                batch_results: list[EmbeddingResult] = []
                total_batches = (total_chunks + EMBED_BATCH_SIZE - 1) // EMBED_BATCH_SIZE

                for batch_start in range(0, total_chunks, EMBED_BATCH_SIZE):
                    _check_cancel("during_embedding")
                    batch_end = min(batch_start + EMBED_BATCH_SIZE, total_chunks)
                    batch_num = batch_start // EMBED_BATCH_SIZE + 1
                    batch_texts = chunk_texts[batch_start:batch_end]
                    pct = 70 + int(20 * batch_num / max(1, total_batches))  # 70 → 90
                    await _report("embedding", pct, f"🔢 Embedding batch {batch_num}/{total_batches}")
                    batch_result = await _embedder().embed_texts_result(batch_texts)
                    if len(batch_result.vectors) != len(batch_texts):
                        raise RuntimeError(
                            "embedding provider returned an invalid batch cardinality"
                        )
                    batch_results.append(batch_result)

                embedding_result = _merge_embedding_results(batch_results)
        except (IngestCancelled, InferenceError):
            raise
        except Exception as e:
            print(f"❌ [Ingest] Embedding preparation error: {e}", file=sys.stderr)
            raise RuntimeError(f"Embedding preparation failed: {e}")

        # Dernière frontière avant la mutation atomique du graphe et des vecteurs
        _check_cancel("before_graph")

        # --- Neo4j : création du document candidat et enrichissement des entités/relations ---
        # Si un remplacement est demandé, le candidat est créé sans réclamer immédiatement le source_path canonique
        # pour respecter la contrainte d'unicité (memory_id, source_path) et garder l'ancienne version active.
        candidate_source_path = None if replace_doc_id else source_path
        await _report("graph_write", 90, "📊 Storing candidate data in the Neo4j graph...")
        await _graph().add_document(
            memory_id=memory_id,
            doc_id=doc_id,
            uri=s3_result["uri"],
            filename=filename,
            doc_hash=doc_hash,
            metadata=metadata,
            source_path=candidate_source_path,
            source_modified_at=source_modified_at,
            size_bytes=content_size,
            text_length=len(text),
            content_type=file_ext,
            ingestion_status="running",
            last_ingest_job_id=last_ingest_job_id,
            **({"extracted_text": text_record} if text_record is not None else {}),
            **({"documentary_notes": note_record} if note_record is not None else {}),
        )
        graph_result = await _graph().add_entities_and_relations(
            memory_id=memory_id, doc_id=doc_id, extraction=extraction
        )

        # --- Qdrant : stockage des vecteurs précalculés de la version candidate ---
        if chunks and embedding_result:
            await _report("vector_store", 94, f"📦 Storing {len(embedding_result.vectors)} vectors in Qdrant...")
            vector_store = _vector_store()
            vector_write_attempted = True
            chunks_stored = await vector_store.store_chunks(
                memory_id=memory_id, doc_id=doc_id, filename=filename,
                chunks=chunks, embedding_result=embedding_result,
            )

        # --- Commutation / Activation atomique ---
        purge_errors = []
        purge_status = None
        if commit_ticket is not None:
            # #1281: a bridged managed caller's flip runs only under an allowed
            # Core ticket; a denial raises before the flip and rolls back below.
            _check_cancel("before_promote")
            await commit_ticket.open()
            ticket_state = "open"
        if replace_doc_id:
            _check_cancel("before_promote")
            await _report("promote", 97, f"🔄 Atomic activation: promoting candidate version to replace {replace_doc_id}")
            promoted = await _graph().promote_candidate_document(
                memory_id=memory_id,
                old_doc_id=replace_doc_id,
                new_doc_id=doc_id,
                canonical_source_path=source_path,
                chunk_count=chunks_stored,
                last_ingest_job_id=last_ingest_job_id,
            )
            if not promoted:
                # Fenced only by the error path, after a confirmed clean rollback of
                # the candidate: an ambiguous cleanup leaves the ticket pending.
                raise RuntimeError(f"Atomic document promotion failed for candidate {doc_id}")
            is_promoted = True

            # Post-activation purge (best-effort) : le nouveau document est déjà actif et garanti
            await _report("purge_old", 98, f"🗑️ Purging previous document version {replace_doc_id}")
            try:
                del_res = await delete_document_everywhere(memory_id, replace_doc_id)
                if del_res.get("errors"):
                    purge_errors = del_res["errors"]
                    purge_status = "cleanup_pending"
                    print(f"⚠️ [Ingest] Purge warnings for {replace_doc_id}: {purge_errors}", file=sys.stderr)
                else:
                    purge_status = "purged"
            except Exception as e:
                purge_errors.append(str(e))
                purge_status = "cleanup_pending"
                print(f"⚠️ [Ingest] Purge error for {replace_doc_id}: {e}", file=sys.stderr)
            # The superseded version's purge belongs to this ticketed replace: settled
            # only once it is confirmed; an ambiguous purge leaves the ticket pending.
            if ticket_state == "open" and not purge_errors:
                ticket_state = "reported"
                await commit_ticket.settled(_commit_outcome(memory_id, doc_id, replace_doc_id))
        else:
            # Nouveau document ordinaire : finalisation directe
            await _graph().update_document_ingestion(
                memory_id=memory_id, doc_id=doc_id,
                ingestion_status="succeeded", chunk_count=chunks_stored,
                last_ingest_job_id=last_ingest_job_id,
            )
            is_promoted = True
            if ticket_state == "open":
                ticket_state = "reported"
                await commit_ticket.settled(_commit_outcome(memory_id, doc_id, None))

        from collections import Counter
        relation_types = Counter(r.type for r in extraction.relations)
        entity_types = Counter(e.type for e in extraction.entities)
        _elapsed = round(_time.monotonic() - _t0, 1)
        await _report("done", 100, f"🏁 Ingestion completed in {_elapsed}s")

        res_payload = {
            "status": "ok",
            "document_id": doc_id,
            "filename": filename,
            "s3_uri": s3_result["uri"],
            "size_bytes": s3_result["size_bytes"],
            "sha256": doc_hash,
            "entities_extracted": len(extraction.entities),
            "relations_extracted": len(extraction.relations),
            "entities_created": graph_result.get("entities_created", 0),
            "entities_merged": graph_result.get("entities_merged", 0),
            "relations_created": graph_result.get("relations_created", 0),
            "relations_merged": graph_result.get("relations_merged", 0),
            "entity_types": dict(entity_types),
            "relation_types": dict(relation_types),
            "ontology_diagnostics": {
                "entity_other": {
                    "count": entity_types.get("Other", 0),
                    "denominator": len(extraction.entities),
                    "rate": entity_types.get("Other", 0) / len(extraction.entities) if extraction.entities else None,
                },
                "relation_other": {
                    "count": relation_types.get("OTHER", 0),
                    "denominator": len(extraction.relations),
                    "rate": relation_types.get("OTHER", 0) / len(extraction.relations) if extraction.relations else None,
                },
                "relation_related_to": {
                    "count": relation_types.get("RELATED_TO", 0),
                    "denominator": len(extraction.relations),
                    "rate": relation_types.get("RELATED_TO", 0) / len(extraction.relations) if extraction.relations else None,
                },
                "endpoint_correction": endpoint_correction,
            },
            "chunks_stored": chunks_stored,
            "summary": extraction.summary,
            "key_topics": extraction.key_topics,
            "steps": _steps_log,
            "elapsed_seconds": _elapsed,
        }
        if purge_status:
            res_payload["purge_status"] = purge_status
        if purge_errors:
            res_payload["purge_errors"] = purge_errors

        return res_payload

    except IngestCancelled as c:
        if is_promoted:
            # Document déjà promu et actif : ne pas détruire le nouveau document actif
            print(f"⚠️ [Ingest] Cancel requested after promotion for {doc_id} (active document preserved)", file=sys.stderr)
            return {"status": "ok", "document_id": doc_id, "warning": f"Cancelled after promotion ({c})", "steps": _steps_log}
        # Annulation propre avant promotion : nettoyer le candidat
        cleanup = await _rollback(
            memory_id,
            doc_id,
            s3_uploaded_uri,
            delete_vectors=vector_write_attempted,
        )
        if ticket_state == "open" and not cleanup.get("errors"):
            # Cancelled after the ticket opened, before any flip, candidate gone.
            ticket_state = "reported"
            await commit_ticket.fenced()
        out = {"status": "cancelled", "message": f"Cancelled ({c})", "steps": _steps_log}
        if cleanup.get("errors"):
            out["cleanup"] = cleanup
        return out
    except Exception as e:
        if is_promoted:
            # Document déjà promu et actif : ne pas détruire le nouveau document actif
            print(f"⚠️ [Ingest] Post-promotion error for active doc {doc_id}: {e}", file=sys.stderr)
            return {
                "status": "ok",
                "document_id": doc_id,
                "filename": filename,
                "purge_status": "cleanup_pending",
                "purge_errors": [str(e)],
                "steps": _steps_log,
            }

        # Réconciliation en cas d'issue ambiguë lors de la promotion :
        # Vérifier l'état effectif dans Neo4j avant de tenter un rollback destructif
        if source_path:
            try:
                active_doc = await _graph().get_document_by_source_path(memory_id, source_path)
                if active_doc and active_doc.get("id") == doc_id and active_doc.get("ingestion_status") == "succeeded":
                    print(f"⚠️ [Ingest] Ambiguous promotion exception for {doc_id}, but document is active in Neo4j (preserving active doc)", file=sys.stderr)
                    if ticket_state == "open":
                        ticket_state = "reported"
                        await commit_ticket.settled(_commit_outcome(memory_id, doc_id, replace_doc_id))
                    return {
                        "status": "ok",
                        "document_id": doc_id,
                        "filename": filename,
                        "purge_status": "cleanup_pending",
                        "purge_errors": [str(e)],
                        "steps": _steps_log,
                    }
            except Exception as check_err:
                print(f"⚠️ [Ingest] Could not verify active doc after exception: {check_err}", file=sys.stderr)

        cleanup = await _rollback(
            memory_id,
            doc_id,
            s3_uploaded_uri,
            delete_vectors=vector_write_attempted,
        )
        if ticket_state == "open" and not cleanup.get("errors"):
            # The candidate is gone: the flip definitely did not take effect.
            ticket_state = "reported"
            await commit_ticket.fenced()
        print(f"❌ [Ingest] Error: {e}", file=sys.stderr)
        out = {"status": "error", "message": str(e), "steps": _steps_log}
        if isinstance(e, InferenceError):
            out["inference_error"] = e.safe_payload()
        from .extractor import FrozenOntologyOutputError
        from .graph import UnresolvedRelationEndpoints
        from ..auth.native_reader import TicketDenied
        if isinstance(e, TicketDenied):
            out["code"] = str(e)
        elif isinstance(e, UnresolvedRelationEndpoints):
            out["code"] = "unresolved_relation_endpoints"
            if endpoint_correction is not None:
                # Counts only: never the unresolved names or provider output.
                out["ontology_diagnostics"] = {"endpoint_correction": endpoint_correction}
        elif isinstance(e, FrozenOntologyOutputError):
            # Keep validation distinct even when cleanup adds diagnostic text.
            out["code"] = "invalid_output"
            out["ontology_diagnostics"] = {"extraction_failure": e.safe_payload()}
        elif isinstance(e, InferenceError) and e.category in ("timeout", "rate_limited", "unavailable"):
            # Keep normalized transport failures distinct through queue/cleanup.
            out["code"] = "inference_" + e.category
        if cleanup.get("errors"):
            out["cleanup"] = cleanup
            out["message"] += f" | incomplete rollback: {cleanup['errors']}"
        return out
    finally:
        if archive_generation is not None:
            del _active_archive_generations[archive_generation]


def _commit_outcome(memory_id, doc_id, replaced):
    """The settled report's digest input: what this flip made current."""
    return {"memory_id": memory_id, "document_id": doc_id, "replaced_document_id": replaced}


async def _rollback(
    memory_id: str,
    doc_id: Optional[str],
    s3_uri: Optional[str],
    *,
    delete_vectors: bool = True,
) -> Dict[str, Any]:
    """
    Nettoie les écritures partielles pour ne laisser aucun orphelin.

    En cas de rollback INCOMPLET (erreurs) et si le nœud Document Neo4j a
    survécu, on le marque durablement `ingestion_status = "cleanup_pending"`
    pour qu'il soit visible (storage_check.partial_ingestions) et re-traité.
    """
    result: Dict[str, Any] = {"errors": []}
    try:
        if doc_id:
            # Le document a été créé → suppression complète (Qdrant + Neo4j + S3)
            result = await delete_document_everywhere(
                memory_id,
                doc_id,
                uri=s3_uri,
                delete_vectors=delete_vectors,
            )
            if result.get("errors") and not result.get("neo4j_deleted"):
                # Le nœud subsiste : marqueur durable pour ne pas le voir 'succeeded'
                try:
                    await _graph().update_document_ingestion(
                        memory_id=memory_id, doc_id=doc_id, ingestion_status="cleanup_pending"
                    )
                except Exception as e:
                    result["errors"].append(f"mark_cleanup_pending: {e}")
        elif s3_uri:
            # The original belongs to this fresh generation and has no graph row.
            if not await _storage().delete_document(memory_id, s3_uri):
                result["errors"].append("s3: original deletion not confirmed")
    except Exception as e:  # pragma: no cover - défensif
        print(f"⚠️ [Ingest] Partial rollback: {e}", file=sys.stderr)
        result.setdefault("errors", []).append(str(e))
    return result
