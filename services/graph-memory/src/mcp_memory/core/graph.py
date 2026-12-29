# -*- coding: utf-8 -*-
"""
GraphService - Client Neo4j pour le Knowledge Graph.

Gère toutes les opérations sur le graphe de connaissances :
- CRUD pour les mémoires, documents, entités, relations
- Requêtes de recherche et de contexte
- Statistiques
"""

import asyncio
import hashlib
import json
import re
import sys
from typing import Optional, List, Dict, Any
from datetime import datetime
from contextlib import asynccontextmanager
from functools import wraps

from neo4j import AsyncGraphDatabase, AsyncDriver, AsyncSession, Query
from neo4j.exceptions import ServiceUnavailable, AuthError

from ..config import get_settings
from .ontology import is_automatic_ontology_name
from .models import (
    Memory, MemoryStats, Document, DocumentMetadata,
    ExtractedEntity, ExtractedRelation, ExtractionResult,
    SearchResult, GraphContext, SearchMode
)
from .maintenance import (
    MAX_REINDEX_SOURCE_DOCUMENTS,
    ReindexSourceLimitExceeded,
)
from .temporal import (
    OCCURRENCES_PER_RELATION, OccurrenceBudget, TemporalOccurrenceConflict,
    TemporalOutputError, check_text_record, import_temporal_state, legacy_document_lifecycle, load_record,
    load_text_record, persisted_rows,
)


REINDEX_OCCURRENCE_PAGE = 256
MAX_REINDEX_OCCURRENCES_PER_DOCUMENT = 100_000

_DOCUMENT_SOURCE_NORMALIZATION_BATCH_SIZE = 1_000
_DOCUMENT_SCHEMA_MIGRATION_ID = "document-source-path-empty-to-null-v1"
_DOCUMENT_SCHEMA_MIGRATION_VERSION = 1


class UnresolvedRelationEndpoints(ValueError):
    """Exact endpoints absent after merged extraction and same-memory lookup."""

    def __init__(self):
        # Preserve the guard's sanitized message; type identifies its origin.
        super().__init__("graph_relation_endpoint_missing")


class DocumentSchemaUnavailable(RuntimeError):
    """Fixed refusal while the global Document schema is unverified."""

    def __init__(self) -> None:
        super().__init__("document schema initialization is unavailable")


def _iso(v):
    """Convertit une valeur date Neo4j/Python en string ISO 8601, de façon robuste.

    - neo4j.time.DateTime  → .to_native().isoformat()
    - datetime natif       → .isoformat()
    - string (ex: source_modified_at stocké en str) ou autre → str(v)
    - None                 → None
    """
    if v is None:
        return None
    if hasattr(v, "to_native"):  # neo4j.time.DateTime
        return v.to_native().isoformat()
    if hasattr(v, "isoformat"):  # datetime natif
        return v.isoformat()
    return str(v)


def _archive_source_fields(raw) -> dict:
    """Project the existing capture metadata, never arbitrary ingestion metadata."""
    try:
        metadata = json.loads(raw or "{}")
    except (ValueError, TypeError):
        return {}
    if not isinstance(metadata, dict) or metadata.get("provenance") != "mid_archive":
        return {}
    return {key: metadata[key] for key in ("provenance", "captured_at", "preimage_id", "bank_path")
            if isinstance(metadata.get(key), str) and metadata[key]}


def _capture_instant(stamp) -> Optional[datetime]:
    """Parse a capture stamp into an aware instant, or None when it cannot order captures.

    Stamps are compared as instants, never as text: ``isoformat()`` drops zero
    microseconds and writers differ on "Z" versus "+00:00", so text order can
    rank an older capture first. A stamp without a timezone is ambiguous and is
    refused rather than guessed.
    """
    try:
        instant = datetime.fromisoformat(stamp)
    except (ValueError, TypeError, OverflowError):
        return None
    return instant if instant.tzinfo is not None else None


def _archive_capture_field(raw) -> dict:
    stamp = _archive_source_fields(raw).get("captured_at")
    if stamp:
        return {"captured_at": stamp}
    return {}


def _automatic_ontology_state(node: dict) -> Optional[dict]:
    """Validate derived calibration state without exposing any source content."""
    raw = node.get("automatic_ontology_json")
    name = node.get("ontology", "")
    if raw is None:
        if is_automatic_ontology_name(name):
            raise ValueError("automatic ontology state is unavailable")
        return None
    try:
        state = json.loads(raw)
        if (type(state) is not dict or set(state) != {
            "version", "created_at", "batch_fingerprint", "checkpoint", "ontology_yaml"
        } or type(state["version"]) is not int or state["version"] != 1
            or type(state["checkpoint"]) is not dict
            or type(state["created_at"]) is not str or not state["created_at"]
            or type(state["batch_fingerprint"]) is not str
            or len(state["batch_fingerprint"]) != 64
            or any(c not in "0123456789abcdef" for c in state["batch_fingerprint"])
            or state["created_at"] != _iso(node.get("created_at"))):
            raise ValueError
        json.dumps(state, allow_nan=False)
        ontology_yaml = state["ontology_yaml"]
        if ontology_yaml is not None:
            from .ontology_validator import _validate_and_parse_ontology
            valid, _ = _validate_and_parse_ontology(ontology_yaml)
            if not valid.get("valid"):
                raise ValueError
            label = "auto_" + hashlib.sha256(ontology_yaml.encode()).hexdigest()[:16]
            if name != label:
                raise ValueError
        elif is_automatic_ontology_name(name):
            raise ValueError
        return state
    except (ValueError, TypeError, KeyError, AttributeError):
        raise ValueError("automatic ontology state is invalid") from None


def _guard_graph_mutation(method):
    """Guard one memory-scoped Neo4j mutation before opening a session."""

    @wraps(method)
    async def guarded(self, memory_id: str, *args, **kwargs):
        from .maintenance import get_maintenance_coordinator

        async with get_maintenance_coordinator().ordinary(memory_id):
            return await method(self, memory_id, *args, **kwargs)

    return guarded


def _guard_graph_import(method):
    """Derive the exact backup namespace before any graph import effect."""

    @wraps(method)
    async def guarded(self, data: Dict[str, Any], *args, **kwargs):
        memory = data.get("memory") if type(data) is dict else None
        memory_id = memory.get("id") if type(memory) is dict else None
        if type(memory_id) is not str or not memory_id:
            raise ValueError("backup memory id is invalid")
        from .ontology_setup import chosen_definition
        chosen_definition(memory)
        for collection_name in (
            "documents",
            "entities",
            "relations",
            "mentions",
        ):
            collection = data.get(collection_name, [])
            if type(collection) is not list or any(
                type(item) is not dict for item in collection
            ):
                raise ValueError("backup graph data is invalid")
        for item in data.get("documents", []) + data.get("entities", []):
            if "memory_id" in item and item["memory_id"] != memory_id:
                raise ValueError("backup graph namespace mismatch")
        from .validators import (
            document_resolver_from_settings,
            validate_graph_document_references,
        )

        validate_graph_document_references(
            data, memory_id, document_resolver_from_settings(get_settings()))
        from .maintenance import get_maintenance_coordinator

        async with get_maintenance_coordinator().ordinary(memory_id):
            return await method(self, data, *args, **kwargs)

    return guarded


class GraphService:
    """
    Service de gestion du Knowledge Graph (Neo4j).
    
    Utilise des labels préfixés par memory_id pour l'isolation multi-tenant.
    Example: example_legal_Document, example_legal_Entity
    
    Recherche: utilise un index fulltext Lucene avec analyzer 'standard-folding'
    pour la recherche accent-insensitive (é→e, ç→c, etc.).
    """
    
    # Nom de l'index fulltext dans Neo4j
    FULLTEXT_INDEX_NAME = "entity_fulltext"
    _schema_query_timeout_seconds = 30
    _doc_migration_marker_ready = False
    
    def __init__(self):
        """Initialise la connexion Neo4j."""
        settings = get_settings()
        
        self._driver: AsyncDriver = AsyncGraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
            max_connection_lifetime=3600,
            max_connection_pool_size=50,
            connection_acquisition_timeout=60
        )
        self._database = settings.neo4j_database
        self._schema_query_timeout_seconds = settings.neo4j_query_timeout_seconds
        self._fulltext_index_ready = False  # Lazy init de l'index fulltext
        self._doc_constraints_ready = False
        self._doc_source_normalization_done = False
        self._doc_migration_marker_ready = False
        # The composite constraint and its legacy normalization are GLOBAL
        # Neo4j schema lifecycle.  Per-memory mutation gates cannot serialize
        # two namespaces that concurrently discover the schema as absent.
        self._doc_constraints_lock = asyncio.Lock()

    async def close(self):
        """Ferme la connexion Neo4j."""
        await self._driver.close()
    
    @asynccontextmanager
    async def session(self, *, source_effect=True) -> AsyncSession:
        from hivemind_inference.selective_maintenance import CURRENT, operation, _thread
        parent = CURRENT.get()
        kind = 'read' if parent is not None and parent.kind == 'read' else 'mutation'
        async with operation('graph', parent.scope if parent is not None else '*', kind) as ticket:
            pending = set()
            body_error = None
            async def unknown():
                if ticket is not None and source_effect and pending:
                    await _thread(ticket.gate.record_unknown, ticket)
            class ObservedResult:
                def __init__(self, result, marker):
                    self.result, self.marker = result, marker
                def __getattr__(self, name):
                    value = getattr(self.result, name)
                    if name not in {'consume', 'single', 'data', 'values', 'value'}:
                        return value
                    async def terminal(*args, **kwargs):
                        try:
                            result = await value(*args, **kwargs)
                        except BaseException:
                            await unknown()
                            raise
                        pending.discard(self.marker)
                        return result
                    return terminal
                async def __aiter__(self):
                    try:
                        async for record in self.result:
                            yield record
                    except BaseException:
                        await unknown()
                        raise
                    else:
                        pending.discard(self.marker)
            class ObservedSession:
                def __init__(self, raw):
                    self.raw = raw
                def __getattr__(self, name):
                    return getattr(self.raw, name)
                async def run(self, *args, **kwargs):
                    marker = object()
                    if kind == 'mutation':
                        await _thread(ticket.gate.mark_submitted, ticket)
                        pending.add(marker)
                    try:
                        result = await self.raw.run(*args, **kwargs)
                    except BaseException:
                        await unknown()
                        raise
                    return ObservedResult(result, marker)
            try:
                async with self._session() as session:
                    try:
                        yield ObservedSession(session) if ticket is not None else session
                    except BaseException as error:
                        body_error = error
                        raise
            except BaseException as error:
                # A successful close consumed pending results. A waiter/body
                # error alone is not evidence of an unknown Neo4j outcome.
                if error is not body_error or isinstance(error, asyncio.CancelledError):
                    await unknown()
                raise

    @asynccontextmanager
    async def _session(self) -> AsyncSession:
        """Context manager pour obtenir une session Neo4j."""
        session = self._driver.session(database=self._database)
        cancelled = False
        try:
            yield session
        except asyncio.CancelledError:
            # Neo4j's async driver documents cancel() as the cancellation
            # escape hatch. Awaiting close() here can try to consume an
            # unanswered auto-result and defeat the outer startup deadline.
            cancelled = True
            try:
                session.cancel()
            except Exception:
                pass
            raise
        finally:
            if not cancelled:
                try:
                    await session.close()
                except asyncio.CancelledError:
                    try:
                        session.cancel()
                    except Exception:
                        pass
                    raise

    @staticmethod
    async def _run_consumed(session: AsyncSession, query, *, memory_effect=True, **params) -> None:
        """Run one write/DDL and observe its deferred PULL/commit outcome."""

        from hivemind_inference.selective_maintenance import CURRENT, operation, _thread
        parent = CURRENT.get()
        async with operation('graph', parent.scope if parent is not None else '*', 'mutation') as ticket:
            if ticket is not None:
                await _thread(ticket.gate.mark_submitted, ticket)
            try:
                result = await session.run(query, **params)
                await result.consume()
            except BaseException:
                if ticket is not None and memory_effect:
                    await _thread(ticket.gate.record_unknown, ticket)
                raise

    def _document_schema_is_ready(self) -> bool:
        return (
            self._doc_source_normalization_done
            and self._doc_constraints_ready
            and self._doc_migration_marker_ready
        )

    def document_schema_status(self) -> dict[str, object]:
        """Return the process startup invariant without touching Neo4j."""

        ready = self._document_schema_is_ready()
        return {
            "status": "ok" if ready else "error",
            "ready": ready,
        }
    
    def _ns(self, memory_id: str) -> str:
        """Retourne le préfixe namespace pour les labels."""
        # Remplace les caractères non-alphanumériques par _
        safe_id = "".join(c if c.isalnum() else "_" for c in memory_id)
        return safe_id
    
    # =========================================================================
    # Test de connexion
    # =========================================================================
    
    async def test_connection(self) -> dict:
        """Teste la connexion Neo4j."""
        try:
            async with self.session() as session:
                result = await session.run("RETURN 1 AS test")
                record = await result.single()
                
                # Récupérer quelques stats
                stats_result = await session.run(
                    "CALL apoc.meta.stats() YIELD nodeCount, relCount "
                    "RETURN nodeCount, relCount"
                )
                stats = await stats_result.single()
                
                return {
                    "status": "ok",
                    "database": self._database,
                    "node_count": stats["nodeCount"] if stats else 0,
                    "rel_count": stats["relCount"] if stats else 0,
                    "message": "Neo4j connection succeeded"
                }
                
        except AuthError:
            return {
                "status": "error",
                "database": self._database,
                "message": "Neo4j authentication failed"
            }
        except ServiceUnavailable:
            return {
                "status": "error",
                "database": self._database,
                "message": "Neo4j is unavailable"
            }
        except Exception as e:
            return {
                "status": "error",
                "database": self._database,
                "message": f"Neo4j error: {str(e)}"
            }
    
    # =========================================================================
    # Gestion des Mémoires
    # =========================================================================
    
    @_guard_graph_mutation
    async def create_memory(
        self,
        memory_id: str,
        name: str,
        description: Optional[str] = None,
        ontology: str = "default",
        ontology_uri: Optional[str] = None,
        owner_token: Optional[str] = None,
        ontology_setup_mode: Optional[str] = None,
        ontology_setup_id: Optional[str] = None,
        ontology_setup_yaml: Optional[str] = None,
    ) -> Memory:
        """
        Crée une nouvelle mémoire (namespace).
        
        Crée un nœud :Memory pour tracker les métadonnées.
        L'ontologie est stockée sur S3, son URI est sauvegardée.
        """
        ns = self._ns(memory_id)
        
        async with self.session() as session:
            # Vérifier si la mémoire existe déjà
            check = await session.run(
                "MATCH (m:Memory {id: $id}) RETURN m",
                id=memory_id
            )
            existing = await check.single()
            
            if existing:
                raise ValueError(f"Memory '{memory_id}' already exists")
            
            # Créer la mémoire avec l'URI de l'ontologie
            result = await session.run(
                """
                CREATE (m:Memory {
                    id: $id,
                    name: $name,
                    description: $description,
                    ontology: $ontology,
                    ontology_uri: $ontology_uri,
                    ontology_setup_mode: $ontology_setup_mode,
                    ontology_setup_id: $ontology_setup_id,
                    ontology_setup_yaml: $ontology_setup_yaml,
                    namespace: $namespace,
                    owner_token_hash: $owner_token,
                    created_at: datetime()
                })
                RETURN m
                """,
                id=memory_id,
                name=name,
                description=description,
                ontology=ontology,
                ontology_uri=ontology_uri,
                ontology_setup_mode=ontology_setup_mode,
                ontology_setup_id=ontology_setup_id,
                ontology_setup_yaml=ontology_setup_yaml,
                namespace=ns,
                owner_token=owner_token
            )
            
            record = await result.single()
            node = record["m"]
            
            print(f"🧠 [Graph] Memory created: {memory_id} (ns: {ns}, ontology: {ontology}, uri: {ontology_uri})", file=sys.stderr)
            
            return Memory(
                id=memory_id,
                name=name,
                description=description,
                ontology=ontology,
                ontology_uri=ontology_uri,
                ontology_setup_mode=ontology_setup_mode,
                ontology_setup_id=ontology_setup_id,
                ontology_setup_yaml=ontology_setup_yaml,
                created_at=node["created_at"].to_native() if node.get("created_at") else datetime.utcnow(),
                owner_token=owner_token
            )
    
    async def get_memory(self, memory_id: str) -> Optional[Memory]:
        """Récupère une mémoire par son ID."""
        async with self.session() as session:
            result = await session.run(
                "MATCH (m:Memory {id: $id}) RETURN m",
                id=memory_id
            )
            record = await result.single()
            
            if not record:
                return None
            
            node = record["m"]
            return Memory(
                id=node["id"],
                name=node["name"],
                description=node.get("description"),
                ontology=node.get("ontology", "default"),
                ontology_uri=node.get("ontology_uri"),
                ontology_setup_mode=node.get("ontology_setup_mode"),
                ontology_setup_id=node.get("ontology_setup_id"),
                ontology_setup_yaml=node.get("ontology_setup_yaml"),
                created_at=node["created_at"].to_native() if node.get("created_at") else datetime.utcnow()
            )

    async def load_automatic_ontology(self, memory_id: str) -> Optional[dict]:
        """Load resumable crafting state or the frozen default of this memory."""
        async with self.session() as session:
            result = await session.run(
                "MATCH (m:Memory {id: $id}) RETURN m", id=memory_id
            )
            record = await result.single()
            if record is None:
                raise ValueError("automatic ontology memory is unavailable")
            return _automatic_ontology_state(dict(record["m"]))

    @_guard_graph_mutation
    async def save_automatic_ontology(
        self, memory_id: str, *, expected_created_at: str,
        batch_fingerprint: str, checkpoint: dict,
        ontology_yaml: Optional[str] = None,
    ) -> None:
        """Checkpoint a virgin memory; atomically activate only a complete YAML.

        The caller owns the existing exclusive maintenance admission. This
        conditional write also verifies incarnation, previous state and the
        absence of documents. After freeze only an exact replay is admitted.
        """
        async with self.session() as session:
            result = await session.run(
                "MATCH (m:Memory {id: $id}) RETURN m", id=memory_id
            )
            record = await result.single()
            if record is None:
                raise ValueError("automatic ontology memory is unavailable")
            node = dict(record["m"])
            if not expected_created_at or _iso(node.get("created_at")) != expected_created_at:
                raise ValueError("automatic ontology memory incarnation changed")
            previous = _automatic_ontology_state(node)
            if previous and previous["batch_fingerprint"] != batch_fingerprint:
                raise ValueError("automatic ontology initial batch differs")
            candidate = {
                "version": 1, "created_at": expected_created_at,
                "batch_fingerprint": batch_fingerprint,
                "checkpoint": checkpoint, "ontology_yaml": ontology_yaml,
            }
            try:
                state_json = json.dumps(candidate, sort_keys=True, separators=(",", ":"), allow_nan=False)
                label = ("auto_" + hashlib.sha256(ontology_yaml.encode()).hexdigest()[:16]
                         if ontology_yaml is not None else node.get("ontology"))
                _automatic_ontology_state({**node, "ontology": label, "automatic_ontology_json": state_json})
            except (ValueError, TypeError, AttributeError):
                raise ValueError("automatic ontology checkpoint is invalid") from None
            if previous and previous["ontology_yaml"] is not None:
                if previous != candidate:
                    raise ValueError("automatic ontology catalogue is already frozen")
                return
            result = await session.run(
                """
                MATCH (m:Memory {id: $memory_id})
                WHERE m.created_at.epochSeconds = $expected_node_created_at.epochSeconds
                  AND m.created_at.nanosecond = $expected_node_created_at.nanosecond
                  AND coalesce(m.automatic_ontology_json, '') = $previous
                  AND NOT EXISTS { MATCH (:Document {memory_id: $memory_id}) }
                  AND NOT EXISTS { MATCH (:Entity {memory_id: $memory_id}) }
                SET m.automatic_ontology_json = $state_json, m.ontology = $ontology,
                    m.ontology_uri = $ontology_uri
                RETURN m
                """,
                # Compare the exact instant, including nanoseconds: Bolt can
                # round-trip offset UTC as named UTC, which Neo4j zoned equality
                # distinguishes. Native ISO identity above has microsecond precision.
                memory_id=memory_id, expected_node_created_at=node["created_at"],
                previous=node.get("automatic_ontology_json") or "",
                state_json=state_json, ontology=label,
                ontology_uri=None if ontology_yaml is not None else node.get("ontology_uri"),
            )
            if await result.single() is None:
                raise ValueError("automatic ontology assignment refused: memory changed or populated")
    
    async def ontology_selection_snapshot(self, memory_id: str) -> Optional[dict]:
        """Read exact choice and physical emptiness, including non-document records."""
        async with self.session() as session:
            result = await session.run("""
                MATCH (m:Memory {id: $memory_id})
                RETURN m, NOT EXISTS { MATCH (:Document {memory_id: $memory_id}) }
                  AND NOT EXISTS { MATCH (:Entity {memory_id: $memory_id}) }
                  AND NOT EXISTS { MATCH (:TemporalOccurrence {memory_id: $memory_id}) } AS empty
                """, memory_id=memory_id)
            row = await result.single()
            if row is None:
                return None
            snapshot = dict(row['m'])
            _automatic_ontology_state(snapshot)
            return dict(snapshot, empty=row['empty'])

    @_guard_graph_mutation
    async def set_empty_ontology(self, memory_id: str, *, expected: dict,
                                 mode: str, name: str, content: Optional[str]) -> bool:
        """The caller holds exclusive maintenance; CAS remains the last check."""
        from .ontology_selection import CHOICE_FIELDS
        comparisons = ' AND '.join(f"coalesce(m.{key}, '') = $previous_{key}" for key in CHOICE_FIELDS)
        parameters = {f'previous_{key}': expected.get(key) or '' for key in CHOICE_FIELDS}
        setup_id = hashlib.sha256(json.dumps([_iso(expected['created_at']), mode, name, content],
            ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()
        async with self.session() as session:
            result = await session.run("""
                MATCH (m:Memory {id: $memory_id})
                WHERE m.created_at.epochSeconds = $expected_node_created_at.epochSeconds
                  AND m.created_at.nanosecond = $expected_node_created_at.nanosecond
                  AND """ + comparisons + """
                  AND NOT EXISTS { MATCH (n) WHERE n.memory_id = $memory_id }
                  AND NOT EXISTS { MATCH ()-[r]->() WHERE r.memory_id = $memory_id }
                SET m.ontology_setup_mode = $mode, m.ontology_setup_yaml = $content,
                    m.ontology = $name, m.ontology_setup_id = $setup_id
                REMOVE m.automatic_ontology_json, m.ontology_uri
                RETURN m
                """, memory_id=memory_id, expected_node_created_at=expected['created_at'],
                mode=mode, content=content, name=name, setup_id=setup_id, **parameters)
            return await result.single() is not None

    @_guard_graph_mutation
    async def update_memory(
        self,
        memory_id: str,
        name: Optional[str] = None,
        description: Optional[str] = None,
    ) -> Optional[Memory]:
        """
        Met à jour les métadonnées d'une mémoire (name, description).
        
        Seuls les champs fournis (non None) sont modifiés.
        L'ontologie n'est pas modifiable après création.
        
        Returns:
            La mémoire mise à jour, ou None si non trouvée.
        """
        async with self.session() as session:
            # Construire dynamiquement la clause SET
            set_parts = []
            params = {"id": memory_id}
            
            if name is not None:
                set_parts.append("m.name = $name")
                params["name"] = name
            if description is not None:
                set_parts.append("m.description = $description")
                params["description"] = description
            
            if not set_parts:
                return await self.get_memory(memory_id)
            
            set_clause = ", ".join(set_parts)
            query = f"""
                MATCH (m:Memory {{id: $id}})
                SET {set_clause}
                RETURN m
            """
            
            result = await session.run(query, **params)
            record = await result.single()
            
            if not record:
                return None
            
            node = record["m"]
            print(f"✏️ [Graph] Memory updated: {memory_id} ({', '.join(set_parts)})", file=sys.stderr)
            return Memory(
                id=node["id"],
                name=node["name"],
                description=node.get("description"),
                ontology=node.get("ontology", "default"),
                created_at=node["created_at"].to_native() if node.get("created_at") else datetime.utcnow()
            )
    
    @_guard_graph_mutation
    async def delete_memory(self, memory_id: str) -> bool:
        """
        Supprime une mémoire et tous ses nœuds associés.
        
        ATTENTION: Opération destructive !
        """
        ns = self._ns(memory_id)
        
        async with self.session() as session:
            # Supprimer tous les nœuds du namespace
            # Les labels dynamiques ne sont pas supportés directement,
            # donc on utilise apoc ou on supprime par propriété memory_id
            await self._run_consumed(
                session,
                """
                MATCH (n)
                WHERE n.memory_id = $memory_id
                DETACH DELETE n
                """,
                memory_id=memory_id
            )
            
            # Supprimer le nœud Memory
            result = await session.run(
                """
                MATCH (m:Memory {id: $id})
                DELETE m
                RETURN count(m) as deleted
                """,
                id=memory_id
            )
            
            record = await result.single()
            deleted = record["deleted"] > 0 if record else False
            
            if deleted:
                print(f"🗑️ [Graph] Memory deleted: {memory_id}", file=sys.stderr)
            
            return deleted
    
    async def list_memories(self) -> List[Memory]:
        """Liste toutes les mémoires."""
        async with self.session() as session:
            result = await session.run(
                "MATCH (m:Memory) RETURN m ORDER BY m.created_at DESC"
            )
            
            memories = []
            async for record in result:
                node = record["m"]
                memories.append(Memory(
                    id=node["id"],
                    name=node["name"],
                    description=node.get("description"),
                    ontology=node.get("ontology", "default"),
                    ontology_uri=node.get("ontology_uri"),
                    ontology_setup_mode=node.get("ontology_setup_mode"),
                    ontology_setup_id=node.get("ontology_setup_id"),
                    ontology_setup_yaml=node.get("ontology_setup_yaml"),
                    created_at=node["created_at"].to_native() if node.get("created_at") else datetime.utcnow()
                ))
            
            return memories
    
    # =========================================================================
    # Gestion des Documents
    # =========================================================================
    
    @staticmethod
    def normalize_source_path(source_path: Optional[str]) -> Optional[str]:
        """
        Normalise un source_path pour servir de clé métier stable.

        - None / chaîne vide → None (pas de clé source_path)
        - sinon : strip + suppression des slashes de tête redondants
        """
        if not source_path:
            return None
        normalized = source_path.strip().lstrip("/")
        return normalized or None

    @staticmethod
    def derive_repo_path(source_path: Optional[str]) -> Optional[str]:
        """
        Dérive un chemin relatif au dépôt Git quand le source_path commence par 'repo/'.

        Ex: 'repo/MCO/1.Incidents/x/report.md' → 'MCO/1.Incidents/x/report.md'
        Sinon (pas de préfixe 'repo/', ou None) → None.

        S'appuie sur le source_path normalisé (cohérence avec la clé métier).
        """
        norm = GraphService.normalize_source_path(source_path)
        if norm and norm.startswith("repo/"):
            return norm[len("repo/"):] or None
        return None

    async def ensure_document_lookup_index(self) -> None:
        """Attempt the optional lookup index within its own small budget."""

        timeout_seconds = min(
            2.0,
            max(0.1, self._schema_query_timeout_seconds / 10),
        )
        try:
            async with asyncio.timeout(timeout_seconds):
                async with self.session(source_effect=False) as session:
                    result = await session.run(
                        Query(
                            """
                        CREATE INDEX document_memory_id_id IF NOT EXISTS
                        FOR (d:Document) ON (d.memory_id, d.id)
                            """,
                            timeout=timeout_seconds,
                        )
                    )
                    await result.consume()
        except Exception:
            print(
                "⚠️ [Graph] Index (memory_id, id) was not created",
                file=sys.stderr,
            )
        try:
            async with asyncio.timeout(timeout_seconds):
                async with self.session(source_effect=False) as session:
                    result = await session.run(Query(
                        """
                        CREATE INDEX entity_memory_id_name IF NOT EXISTS
                        FOR (e:Entity) ON (e.memory_id, e.name)
                        """, timeout=timeout_seconds))
                    await result.consume()
        except Exception:
            print("⚠️ [Graph] Entity lookup index was not created", file=sys.stderr)
        # Temporal occurrence lookups (T04): performance only, same budget and
        # fail-open policy. Identity is enforced by validated MERGE writes.
        try:
            async with asyncio.timeout(timeout_seconds):
                async with self.session(source_effect=False) as session:
                    # Composite indexes exclude rows missing their secondary
                    # property and cannot serve memory-only existence reads.
                    for statement in (
                        "CREATE INDEX document_memory_id IF NOT EXISTS FOR (d:Document) ON (d.memory_id)",
                        "CREATE INDEX entity_memory_id IF NOT EXISTS FOR (e:Entity) ON (e.memory_id)",
                        "CREATE INDEX temporal_occurrence_memory_id IF NOT EXISTS FOR (o:TemporalOccurrence) ON (o.memory_id)",
                        """
                        CREATE INDEX temporal_occurrence_memory_id_id IF NOT EXISTS
                        FOR (o:TemporalOccurrence) ON (o.memory_id, o.id)
                        """,
                        """
                        CREATE INDEX temporal_occurrence_triple IF NOT EXISTS
                        FOR (o:TemporalOccurrence)
                        ON (o.memory_id, o.from_entity, o.type, o.to_entity)
                        """,
                    ):
                        result = await session.run(Query(statement, timeout=timeout_seconds))
                        await result.consume()
        except Exception:
            print(
                "⚠️ [Graph] Temporal occurrence indexes were not created",
                file=sys.stderr,
            )

    async def _ensure_document_migration_marker_constraint_locked(self) -> None:
        """Require uniqueness for the durable global migration marker."""

        try:
            async with self.session() as session:
                await self._run_consumed(
                    session,
                    Query(
                        """
                    CREATE CONSTRAINT hivemind_schema_migration_id_unique
                    IF NOT EXISTS
                    FOR (m:HivemindSchemaMigration) REQUIRE m.id IS UNIQUE
                        """,
                        timeout=self._schema_query_timeout_seconds,
                    ),
                )
            await self._verify_node_uniqueness_constraint_locked(
                label="HivemindSchemaMigration",
                properties=("id",),
            )
        except Exception:
            print(
                "⚠️ [Graph] Document migration constraint was NOT verified",
                file=sys.stderr,
            )
            raise DocumentSchemaUnavailable() from None

    async def _verify_node_uniqueness_constraint_locked(
        self,
        *,
        label: str,
        properties: tuple[str, ...],
    ) -> None:
        """Verify the consumed DDL left the exact semantic node constraint.

        ``IF NOT EXISTS`` is also a no-op when an unrelated constraint or index
        already owns the requested name, or when an equivalent constraint has a
        legacy name. Consuming the DDL alone therefore cannot publish a schema
        invariant; read the catalog and compare every semantic field. The name
        is deliberately not authoritative when an exact equivalent constraint
        already enforces the invariant.
        """

        try:
            async with self.session() as session:
                result = await session.run(
                    Query(
                        """
                    SHOW CONSTRAINTS
                    YIELD name, type, entityType, labelsOrTypes, properties
                    WHERE entityType = 'NODE'
                      AND type IN ['UNIQUENESS', 'NODE_PROPERTY_UNIQUENESS']
                      AND labelsOrTypes = $labels_or_types
                      AND properties = $constraint_properties
                    RETURN name, type, entityType, labelsOrTypes, properties
                    LIMIT 2
                        """,
                        timeout=self._schema_query_timeout_seconds,
                    ),
                    labels_or_types=[label],
                    constraint_properties=list(properties),
                )
                records = [record async for record in result]
                await result.consume()
        except Exception:
            raise DocumentSchemaUnavailable() from None

        record = records[0] if len(records) == 1 else None
        try:
            actual = {
                "name": record["name"],
                "type": record["type"],
                "entity_type": record["entityType"],
                "labels_or_types": record["labelsOrTypes"],
                "properties": record["properties"],
            }
        except Exception:
            raise DocumentSchemaUnavailable() from None
        if (
            type(actual["name"]) is not str
            or not actual["name"]
            or actual["type"]
            not in {"UNIQUENESS", "NODE_PROPERTY_UNIQUENESS"}
            or actual["entity_type"] != "NODE"
            or type(actual["labels_or_types"]) is not list
            or actual["labels_or_types"] != [label]
            or type(actual["properties"]) is not list
            or actual["properties"] != list(properties)
        ):
            raise DocumentSchemaUnavailable()

    async def _read_document_migration_marker_locked(self) -> bool:
        """Consume and validate the versioned completion marker, if present."""

        try:
            async with self.session() as session:
                result = await session.run(
                    Query(
                        """
                    MATCH (m:HivemindSchemaMigration {id: $migration_id})
                    RETURN properties(m) AS marker
                    LIMIT 2
                        """,
                        timeout=self._schema_query_timeout_seconds,
                    ),
                    migration_id=_DOCUMENT_SCHEMA_MIGRATION_ID,
                )
                records = [record async for record in result]
                await result.consume()
        except Exception:
            print(
                "⚠️ [Graph] Document migration marker was NOT verified",
                file=sys.stderr,
            )
            raise DocumentSchemaUnavailable() from None

        if not records:
            return False
        marker = None
        if len(records) == 1:
            try:
                marker = records[0]["marker"]
            except Exception:
                pass
        if (
            len(records) != 1
            or type(marker) is not dict
            or marker.get("id") != _DOCUMENT_SCHEMA_MIGRATION_ID
            or type(marker.get("version")) is not int
            or marker["version"] != _DOCUMENT_SCHEMA_MIGRATION_VERSION
        ):
            print(
                "⚠️ [Graph] Invalid document migration marker",
                file=sys.stderr,
            )
            raise DocumentSchemaUnavailable()
        return True

    async def _write_document_migration_marker_locked(self) -> None:
        """Publish durable completion only after migration and DDL succeeded."""

        try:
            async with self.session() as session:
                result = await session.run(
                    Query(
                        """
                    MERGE (m:HivemindSchemaMigration {id: $migration_id})
                    ON CREATE SET m.version = $migration_version
                    RETURN m.id AS migration_id, m.version AS version
                        """,
                        timeout=self._schema_query_timeout_seconds,
                    ),
                    migration_id=_DOCUMENT_SCHEMA_MIGRATION_ID,
                    migration_version=_DOCUMENT_SCHEMA_MIGRATION_VERSION,
                )
                record = await result.single()
                await result.consume()
        except Exception:
            print(
                "⚠️ [Graph] Document migration marker was NOT published",
                file=sys.stderr,
            )
            raise DocumentSchemaUnavailable() from None

        marker_id = None
        marker_version = None
        if record is not None:
            try:
                marker_id = record["migration_id"]
                marker_version = record["version"]
            except Exception:
                pass
        if (
            marker_id != _DOCUMENT_SCHEMA_MIGRATION_ID
            or type(marker_version) is not int
            or marker_version != _DOCUMENT_SCHEMA_MIGRATION_VERSION
        ):
            print(
                "⚠️ [Graph] Invalid document migration marker",
                file=sys.stderr,
            )
            raise DocumentSchemaUnavailable()
        self._doc_migration_marker_ready = True

    async def _ensure_document_constraint_locked(self) -> None:
        """Require the global DDL after startup data migration."""

        if self._doc_constraints_ready or not self._doc_source_normalization_done:
            return
        try:
            async with self.session() as session:
                result = await session.run(
                    Query(
                        """
                    CREATE CONSTRAINT document_source_path_unique IF NOT EXISTS
                    FOR (d:Document) REQUIRE (d.memory_id, d.source_path) IS UNIQUE
                        """,
                        timeout=self._schema_query_timeout_seconds,
                    )
                )
                await result.consume()
            await self._verify_node_uniqueness_constraint_locked(
                label="Document",
                properties=("memory_id", "source_path"),
            )
        except Exception:
            print("⚠️ [Graph] source_path constraint was NOT created (legacy duplicates may require repair)", file=sys.stderr)
            print("   ⚠️ The database does NOT guarantee uniqueness until the constraint exists.", file=sys.stderr)
            print("   → Resolve duplicate (memory_id, source_path) pairs, then restart to enable the constraint.", file=sys.stderr)
            raise DocumentSchemaUnavailable() from None
        else:
            # Neo4j may defer data/constraint errors until PULL/commit. Publish
            # readiness only after the result was explicitly consumed; the
            # driver's implicit session close can suppress those failures.
            self._doc_constraints_ready = True
            print("🔒 [Graph] Verified unique (memory_id, source_path) constraint", file=sys.stderr)

    async def initialize_document_schema(self) -> None:
        """Run the one global legacy-data migration during ASGI startup.

        The data query intentionally has no per-memory namespace. It therefore
        belongs to the process startup boundary, before request admission, and
        never to an ordinary ``add_document(memory_id)`` call. Initialization
        fails closed before request admission when normalization or the
        uniqueness constraint cannot be verified. Legacy non-empty duplicates
        remain untouched and require explicit repair.
        """

        async with self._doc_constraints_lock:
            if self._document_schema_is_ready():
                return
            from hivemind_inference.selective_maintenance import serving_gate, operation, _thread
            bound = serving_gate('graph')
            if bound is not None and (await _thread(bound[0].status))['operations']:
                # An unclean restart can keep reads serving during a held
                # pause. Verify existing invariants; never replay schema/data
                # writes or claim readiness when the prior schema is absent.
                async with operation('graph', '*', 'read'):
                    await self._verify_node_uniqueness_constraint_locked(
                        label='HivemindSchemaMigration', properties=('id',))
                    if not await self._read_document_migration_marker_locked():
                        raise DocumentSchemaUnavailable()
                    await self._verify_node_uniqueness_constraint_locked(
                        label='Document', properties=('memory_id', 'source_path'))
                    self._doc_source_normalization_done = True
                    self._doc_migration_marker_ready = True
                    self._doc_constraints_ready = True
                return
            await self._ensure_document_migration_marker_constraint_locked()
            marker_ready = await self._read_document_migration_marker_locked()
            if marker_ready:
                self._doc_source_normalization_done = True
                self._doc_migration_marker_ready = True
            if not self._doc_source_normalization_done:
                try:
                    async with self.session() as session:
                        while True:
                            result = await session.run(
                                Query(
                                    """
                                MATCH (d:Document)
                                WHERE d.source_path = ''
                                WITH d LIMIT $batch_size
                                SET d.source_path = null
                                RETURN count(d) AS normalized
                                    """,
                                    timeout=self._schema_query_timeout_seconds,
                                ),
                                batch_size=_DOCUMENT_SOURCE_NORMALIZATION_BATCH_SIZE,
                            )
                            record = await result.single()
                            await result.consume()
                            normalized = (
                                record["normalized"] if record is not None else None
                            )
                            if (
                                type(normalized) is not int
                                or normalized < 0
                                or normalized
                                > _DOCUMENT_SOURCE_NORMALIZATION_BATCH_SIZE
                            ):
                                raise DocumentSchemaUnavailable()
                            if normalized == 0:
                                break
                except Exception:
                    print(
                        "⚠️ [Graph] source_path normalization was NOT verified",
                        file=sys.stderr,
                    )
                    raise DocumentSchemaUnavailable() from None
                else:
                    # Every bounded write and its terminating empty batch were
                    # explicitly consumed before this process flag is visible.
                    self._doc_source_normalization_done = True
            await self._ensure_document_constraint_locked()
            if not self._doc_migration_marker_ready:
                await self._write_document_migration_marker_locked()

    async def ensure_document_constraints(self) -> None:
        """Retry admission-safe schema DDL, never the global data migration."""

        if self._document_schema_is_ready():
            return
        # Acquire even when normalization is not yet marked done: a request
        # racing startup must wait for the same global owner, then re-check.
        async with self._doc_constraints_lock:
            if self._document_schema_is_ready():
                return
            if (
                not self._doc_source_normalization_done
                or not self._doc_migration_marker_ready
            ):
                raise DocumentSchemaUnavailable()
            await self._ensure_document_constraint_locked()

    @_guard_graph_mutation
    async def add_document(
        self,
        memory_id: str,
        doc_id: str,
        uri: str,
        filename: str,
        doc_hash: str,
        metadata: Optional[Dict[str, Any]] = None,
        source_path: Optional[str] = None,
        source_modified_at: Optional[str] = None,
        size_bytes: int = 0,
        text_length: int = 0,
        content_type: str = "",
        ingestion_status: str = "running",
        last_ingest_job_id: Optional[str] = None,
        chunk_count: int = 0,
        extracted_text: Optional[Dict[str, Any]] = None,
        documentary_notes: Optional[dict] = None,
    ) -> Document:
        """
        Ajoute un document au graphe avec métadonnées enrichies.

        Args:
            memory_id: ID de la mémoire
            doc_id: UUID du document
            uri: URI S3 du document
            filename: Nom du fichier
            doc_hash: SHA-256 du contenu
            metadata: Métadonnées custom (dict libre, sérialisé en JSON)
            source_path: Chemin complet d'origine du fichier (ex: "legal/contracts/CGA.pdf")
            source_modified_at: Date de dernière modification du fichier source (ISO 8601)
            size_bytes: Taille du fichier en bytes
            text_length: Longueur du texte extrait en caractères
            content_type: Extension/type du fichier (ex: "pdf", "docx")
            ingestion_status: État d'ingestion durable ("running" → "succeeded" après Qdrant)
            last_ingest_job_id: ID du job d'ingestion asynchrone (None pour l'ingestion synchrone)
            chunk_count: Nombre de chunks vectorisés (finalisé après Qdrant)
            extracted_text: Enregistrement du texte extrait retenu (T04b), déjà
                stocké sous sa clé dérivée ; validé avant toute écriture.
        """
        import json

        text_record_json = None
        if extracted_text is not None:
            check_text_record(extracted_text, memory_id, doc_id)
            text_record_json = json.dumps(extracted_text, sort_keys=True, separators=(",", ":"))

        # Retry only admission-safe DDL. The global legacy-data migration is a
        # startup hook and can never be triggered by this per-memory operation.
        if not self._document_schema_is_ready():
            await self.ensure_document_constraints()

        async with self.session() as session:
            # Neo4j n'accepte que les types primitifs, convertir metadata en JSON string
            metadata_json = json.dumps(metadata) if metadata else "{}"
            # source_path normalisé : null si absent (compatibilité contrainte d'unicité)
            norm_source_path = self.normalize_source_path(source_path)

            result = await session.run(
                """
                CREATE (d:Document {
                    id: $doc_id,
                    memory_id: $memory_id,
                    uri: $uri,
                    filename: $filename,
                    hash: $hash,
                    ingested_at: datetime(),
                    metadata_json: $metadata_json,
                    source_modified_at: $source_modified_at,
                    size_bytes: $size_bytes,
                    text_length: $text_length,
                    content_type: $content_type,
                    ingestion_status: $ingestion_status,
                    last_ingest_job_id: $last_ingest_job_id,
                    chunk_count: $chunk_count
                })
                SET d.source_path = $source_path,
                    d.extracted_text_json = $extracted_text_json,
                    d.documentary_notes = $documentary_notes
                RETURN d
                """,
                doc_id=doc_id,
                memory_id=memory_id,
                uri=uri,
                filename=filename,
                hash=doc_hash,
                metadata_json=metadata_json,
                source_path=norm_source_path,
                source_modified_at=source_modified_at or "",
                size_bytes=size_bytes,
                text_length=text_length,
                content_type=content_type,
                ingestion_status=ingestion_status,
                last_ingest_job_id=last_ingest_job_id,
                chunk_count=chunk_count,
                extracted_text_json=text_record_json,
                documentary_notes=json.dumps(documentary_notes, ensure_ascii=False) if documentary_notes else None,
            )

            record = await result.single()
            node = record["d"]

            print(f"📄 [Graph] Document added: {filename} ({doc_id}) [status={ingestion_status}]", file=sys.stderr)

            return Document(
                id=doc_id,
                memory_id=memory_id,
                uri=uri,
                filename=filename,
                hash=doc_hash,
                ingested_at=node["ingested_at"].to_native(),
                metadata=DocumentMetadata(
                    filename=filename,
                    custom=metadata or {}
                )
            )

    @_guard_graph_mutation
    async def update_document_ingestion(
        self,
        memory_id: str,
        doc_id: str,
        ingestion_status: str,
        chunk_count: Optional[int] = None,
        last_ingest_job_id: Optional[str] = None,
    ) -> bool:
        """
        Met à jour l'état d'ingestion durable d'un document.

        Appelé en fin de pipeline pour marquer `ingestion_status = "succeeded"`
        UNIQUEMENT après succès de toutes les étapes (Neo4j + Qdrant). C'est ce
        marqueur durable qui empêche un faux `skipped` sur ingestion partielle.
        """
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {id: $doc_id, memory_id: $memory_id})
                SET d.ingestion_status = $ingestion_status
                SET d.chunk_count = CASE WHEN $chunk_count IS NULL THEN d.chunk_count ELSE $chunk_count END
                SET d.last_ingest_job_id = CASE WHEN $last_ingest_job_id IS NULL THEN d.last_ingest_job_id ELSE $last_ingest_job_id END
                RETURN count(d) as updated
                """,
                doc_id=doc_id,
                memory_id=memory_id,
                ingestion_status=ingestion_status,
                chunk_count=chunk_count,
                last_ingest_job_id=last_ingest_job_id,
            )
            record = await result.single()
            return bool(record and record["updated"] > 0)

    @_guard_graph_mutation
    async def promote_candidate_document(
        self,
        memory_id: str,
        old_doc_id: str,
        new_doc_id: str,
        canonical_source_path: str,
        chunk_count: int,
        last_ingest_job_id: Optional[str] = None,
    ) -> bool:
        """
        Commutation atomique de document (Safe Replace / Double Buffering).

        Dans une seule transaction Cypher :
        1. L'ancien document est marqué 'deprecated' et son source_path est libéré (null),
           évitant toute violation de contrainte d'unicité (memory_id, source_path).
        2. Le nouveau document reçoit le source_path canonique et passe en status 'succeeded'.
        """
        norm_source_path = self.normalize_source_path(canonical_source_path)
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (old:Document {id: $old_doc_id, memory_id: $memory_id})
                MATCH (new:Document {id: $new_doc_id, memory_id: $memory_id})
                SET old.source_path = null, old.ingestion_status = 'deprecated'
                SET new.source_path = $source_path,
                    new.ingestion_status = 'succeeded',
                    new.chunk_count = $chunk_count,
                    new.last_ingest_job_id = $last_ingest_job_id
                RETURN count(new) as updated
                """,
                memory_id=memory_id,
                old_doc_id=old_doc_id,
                new_doc_id=new_doc_id,
                source_path=norm_source_path,
                chunk_count=chunk_count,
                last_ingest_job_id=last_ingest_job_id,
            )
            record = await result.single()
            return bool(record and record["updated"] > 0)

    async def documentary_observations(self, memory_id, question, doc_ids):
        from time import monotonic
        from .temporal import LEGACY_SECONDS, LEGACY_SOURCE_BYTES, LegacySourceError
        from .chunk_render import BYTES_PER_RESPONSE
        from .documentary_notes import readable_notes, select_notes, verified_note
        from .storage import get_storage_service

        if not doc_ids:
            return {"observations": [], "index_partial": False}
        documents = []
        doc_ids = list(dict.fromkeys(doc_ids))
        partial = len(doc_ids) > 24
        async with self.session(source_effect=False) as session:
            result = await session.run(
                """MATCH (d:Document {memory_id:$memory,ingestion_status:'succeeded'})
                WHERE d.id IN $ids
                RETURN d.id AS doc_id,d.filename AS filename,d.source_path AS source_path,
                       d.hash AS sha256,d.documentary_notes AS notes,d.extracted_text_json AS source_record""",
                memory=memory_id, ids=doc_ids[:24])
            records = [dict(row) async for row in result]
        partial |= {row["doc_id"] for row in records} != set(doc_ids[:24])
        refs = {}
        for row in records:
            record = readable_notes(row.pop("notes"))
            if record is None:
                partial = True
                continue
            refs[row["doc_id"]] = row.pop("source_record")
            partial |= bool(record["incomplete_sections"])
            documents.append({**row, "text_sha256": record["text_sha256"], "notes": record["notes"]})

        # Rank before object I/O. Use the same time and byte limits as retained
        # context; even a raw MCP client gets a bounded supplement.
        candidates = select_notes(documents, question)
        allowance = LEGACY_SOURCE_BYTES
        deadline = monotonic() + LEGACY_SECONDS
        verified = []
        source_cache = {}
        sources = {}
        wire_bytes = len(json.dumps({"observations": [], "sources": {}, "index_partial": False}))
        for item in candidates:
            doc_id = item["doc_id"]
            if monotonic() >= deadline:
                partial = True
                break
            if doc_id not in source_cache:
                source_cache[doc_id] = None
                try:
                    record = json.loads(refs[doc_id])
                    if record["sha256"] != item["text_sha256"]:
                        raise ValueError("different source generation")
                    content = await get_storage_service().read_context_text(
                        memory_id, doc_id, record, allowance, deadline)
                    allowance -= len(content)
                    source_cache[doc_id] = content.decode("utf-8")
                except LegacySourceError as exc:
                    allowance -= exc.bytes_read
                    partial = True
                    continue
                except Exception as exc:
                    print(f"[Query] Observation source unavailable ({type(exc).__name__})", file=sys.stderr)
                    partial = True
                    continue
            source = source_cache[doc_id]
            note = {k: item[k] for k in ("note", "quote", "attribution", "date", "start", "end",
                    "attribution_start", "date_start") if k in item}
            valid = source is not None and verified_note(source, note)
            if not valid and source is not None and note.get("date"):
                # Older notes may have treated an event date as the statement date.
                # A verified quote remains usable without that optional metadata.
                note = {**note, "date": ""}
                note.pop("date_start", None)
                valid = verified_note(source, note)
            if not valid:
                partial = True
                continue
            row = {**note, "doc_id": doc_id}
            generation = {"sha256": item["sha256"], "text_sha256": item["text_sha256"]}
            extra = len(json.dumps(row)) + (2 if verified else 0)
            if doc_id not in sources:
                extra += len(json.dumps({doc_id: generation})) - 2 + (2 if sources else 0)
            if wire_bytes + extra > BYTES_PER_RESPONSE:
                partial = True
                break
            wire_bytes += extra
            sources[doc_id] = generation
            verified.append(row)
        return {"observations": verified, **({"sources": sources} if sources else {}), "index_partial": partial}

    async def get_document_by_source_path(self, memory_id: str, source_path: str) -> Optional[Dict[str, Any]]:
        """
        Trouve un document par son source_path (clé métier stable).

        Retourne un dict avec hash, ingestion_status et last_ingest_job_id pour
        permettre la logique d'idempotence (skipped / changed / replace).
        """
        norm = self.normalize_source_path(source_path)
        if not norm:
            return None
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id, source_path: $source_path})
                RETURN d.id as id, d.filename as filename, d.uri as uri,
                       d.hash as hash, d.ingested_at as ingested_at,
                       d.source_path as source_path,
                       d.ingestion_status as ingestion_status,
                       d.last_ingest_job_id as last_ingest_job_id,
                       d.chunk_count as chunk_count
                ORDER BY d.ingested_at DESC
                LIMIT 1
                """,
                memory_id=memory_id,
                source_path=norm,
            )
            record = await result.single()
            if not record:
                return None
            return {
                "id": record["id"],
                "filename": record["filename"],
                "uri": record["uri"],
                "hash": record["hash"],
                "ingested_at": record["ingested_at"].isoformat() if record["ingested_at"] else None,
                "source_path": record["source_path"],
                "ingestion_status": record["ingestion_status"] or "unknown",
                "last_ingest_job_id": record["last_ingest_job_id"],
                "chunk_count": record["chunk_count"] or 0,
            }

    async def get_active_doc_ids(self, memory_id: str) -> list[str]:
        """Retourne la liste des identifiants de documents actifs (ingestion_status == 'succeeded').

        Utilisé pour filtrer strictement les recherches vectorielles Qdrant et empêcher
        l'exposition de documents candidats ou partiellement ingérés.
        """
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id, ingestion_status: 'succeeded'})
                RETURN d.id as id
                """,
                memory_id=memory_id,
            )
            records = await result.data()
            return [r["id"] for r in records if r.get("id")]

    async def get_latest_capture_doc_ids(self, memory_id: str) -> list[str]:
        """Return the newest succeeded MID capture document of each bank file.

        Every consolidation re-captures the bank files as new documents, so an
        unfiltered vector search lets old captures outvote the current one. Only
        documents carrying complete capture metadata take part (a legacy capture
        has none and stays reachable through the unfiltered search). The status
        filter is applied before the reduction so a newer capture that is still
        running, failed or deprecated never hides the latest searchable one.
        ``captured_at`` only ranks captures; it is not a date for their content.
        Ties on the instant go to the greatest document id so the result is stable.
        """
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id, ingestion_status: 'succeeded'})
                WHERE d.metadata_json CONTAINS 'mid_archive'
                RETURN d.id as id, d.metadata_json as metadata_json
                """,
                memory_id=memory_id,
            )
            records = await result.data()

        # The CONTAINS clause only narrows the scan; the parsed provenance decides.
        newest: dict[str, tuple[datetime, str]] = {}
        for record in records:
            fields = _archive_source_fields(record.get("metadata_json"))
            bank_path = fields.get("bank_path")
            instant = _capture_instant(fields.get("captured_at"))
            if not record.get("id") or not bank_path or instant is None:
                continue
            rank = (instant, record["id"])
            if bank_path not in newest or rank > newest[bank_path]:
                newest[bank_path] = rank
        return [newest[bank_path][1] for bank_path in sorted(newest)]

    async def get_document_by_hash(self, memory_id: str, doc_hash: str) -> Optional[Document]:
        """Trouve un document par son hash."""
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id, hash: $hash})
                RETURN d
                """,
                memory_id=memory_id,
                hash=doc_hash
            )
            
            record = await result.single()
            if not record:
                return None
            
            node = record["d"]
            return Document(
                id=node["id"],
                memory_id=node["memory_id"],
                uri=node["uri"],
                filename=node["filename"],
                hash=node["hash"],
                ingested_at=node["ingested_at"].to_native(),
                metadata=DocumentMetadata(
                    filename=node["filename"],
                    custom=node.get("metadata", {})
                )
            )
    
    async def get_document(self, memory_id: str, doc_id: str) -> Optional[Dict[str, Any]]:
        """Récupère les informations complètes d'un document (métadonnées enrichies)."""
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {id: $doc_id, memory_id: $memory_id})
                RETURN d.id as id, d.filename as filename, d.uri as uri,
                       d.hash as hash, d.ingested_at as ingested_at,
                       d.source_path as source_path,
                       d.source_modified_at as source_modified_at,
                       d.size_bytes as size_bytes,
                       d.text_length as text_length,
                       d.content_type as content_type,
                       d.ingestion_status as ingestion_status,
                       d.last_ingest_job_id as last_ingest_job_id,
                       d.chunk_count as chunk_count
                """,
                doc_id=doc_id,
                memory_id=memory_id
            )
            record = await result.single()
            if record:
                # source_path renvoyé NORMALISÉ (contrat canonique inter-outils) + repo_path dérivé
                sp = self.normalize_source_path(record["source_path"])
                return {
                    "id": record["id"],
                    "filename": record["filename"],
                    "uri": record["uri"],
                    "hash": record["hash"],
                    "sha256": record["hash"],  # alias métier
                    "ingested_at": record["ingested_at"],
                    "source_path": sp,
                    "repo_path": self.derive_repo_path(sp),
                    "source_modified_at": record["source_modified_at"] or None,
                    "size_bytes": record["size_bytes"] or 0,
                    "text_length": record["text_length"] or 0,
                    "content_type": record["content_type"] or None,
                    "ingestion_status": record.get("ingestion_status") or "unknown",
                    "last_ingest_job_id": record.get("last_ingest_job_id"),
                    "chunk_count": record.get("chunk_count") or 0,
                }
            return None

    async def get_extracted_text_record(self, memory_id: str, doc_id: str) -> Optional[Dict[str, Any]]:
        """Validated retained-text record of one generation; None for legacy.

        A present but invalid record fails closed instead of reading as legacy.
        """
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {id: $doc_id, memory_id: $memory_id})
                RETURN d.extracted_text_json AS record
                """,
                doc_id=doc_id,
                memory_id=memory_id,
            )
            row = await result.single()
        return load_text_record(row["record"], memory_id, doc_id) if row else None

    async def get_documents_meta(self, memory_id: str, doc_ids: List[str]) -> Dict[str, Dict[str, Any]]:
        """
        Métadonnées de plusieurs documents en une seule requête (clé du dict = doc_id).

        Utilisé par memory_query pour injecter source_path/repo_path/sha256/… dans
        les rag_chunks et source_documents par jointure sur doc_id, sans toucher au
        payload Qdrant (rétroactif sur l'index déjà ingéré).

        Les doc_ids absents sont simplement omis du dict (pas d'erreur).
        S'appuie sur l'index (memory_id, id) créé par ensure_document_constraints.
        """
        if not doc_ids:
            return {}
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})
                WHERE d.id IN $doc_ids
                RETURN d.id as id, d.filename as filename, d.uri as uri,
                       d.hash as hash, d.source_path as source_path,
                       d.source_modified_at as source_modified_at,
                       d.ingested_at as ingested_at,
                       d.ingestion_status as ingestion_status,
                       d.last_ingest_job_id as last_ingest_job_id,
                       d.chunk_count as chunk_count,
                       d.size_bytes as size_bytes,
                       d.text_length as text_length,
                       d.content_type as content_type,
                       d.metadata_json as metadata_json
                """,
                memory_id=memory_id,
                doc_ids=list(doc_ids),
            )
            out: Dict[str, Dict[str, Any]] = {}
            async for r in result:
                sp = self.normalize_source_path(r["source_path"])
                out[r["id"]] = {
                    "id": r["id"],
                    "filename": r["filename"],
                    "uri": r["uri"],
                    "hash": r["hash"],
                    "sha256": r["hash"],  # alias métier
                    "source_path": sp,
                    "repo_path": self.derive_repo_path(sp),
                    "source_modified_at": r["source_modified_at"] or None,  # string → pas de .isoformat()
                    "ingested_at": _iso(r["ingested_at"]),  # DateTime Neo4j
                    "ingestion_status": r["ingestion_status"] or "unknown",
                    "last_ingest_job_id": r["last_ingest_job_id"],
                    "chunk_count": r["chunk_count"] or 0,
                    "size_bytes": r["size_bytes"] or 0,
                    "text_length": r["text_length"] or 0,
                    "content_type": r["content_type"],
                    **_archive_source_fields(r.get("metadata_json")),
                }
            return out

    async def list_documents_catalog(
        self,
        memory_id: str,
        limit: Optional[int] = 50,
        offset: int = 0,
        status: Optional[str] = None,
        query: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Liste les documents d'une mémoire avec pagination et filtres."""
        where_clauses = ["d.memory_id = $memory_id"]
        params: Dict[str, Any] = {"memory_id": memory_id}

        if limit is not None:
            limit = max(1, min(100, limit))
            offset = max(0, offset)
            params["limit"] = limit
            params["offset"] = offset
            pagination_clause = "SKIP $offset LIMIT $limit"
        else:
            pagination_clause = ""

        if status:
            where_clauses.append("d.ingestion_status = $status")
            params["status"] = status

        if query:
            where_clauses.append("(toLower(d.filename) CONTAINS toLower($query) OR toLower(d.source_path) CONTAINS toLower($query))")
            params["query"] = query.strip()

        where_sql = " AND ".join(where_clauses)

        count_cypher = f"""
        MATCH (d:Document)
        WHERE {where_sql}
        RETURN count(d) as total_count
        """

        docs_cypher = f"""
        MATCH (d:Document)
        WHERE {where_sql}
        RETURN d.id as id, d.filename as filename, d.uri as uri,
               d.hash as hash, d.source_path as source_path,
               d.source_modified_at as source_modified_at,
               d.ingested_at as ingested_at,
               d.ingestion_status as ingestion_status,
               d.last_ingest_job_id as last_ingest_job_id,
               d.chunk_count as chunk_count,
               d.size_bytes as size_bytes,
               d.text_length as text_length,
               d.content_type as content_type, d.metadata_json as metadata_json
        ORDER BY d.ingested_at DESC, d.id ASC
        {pagination_clause}
        """

        async with self.session() as session:
            count_res = await session.run(count_cypher, params)
            count_rec = await count_res.single()
            total_count = count_rec["total_count"] if count_rec else 0

            docs_res = await session.run(docs_cypher, params)
            docs = []
            async for r in docs_res:
                sp = self.normalize_source_path(r["source_path"])
                docs.append({
                    "id": r["id"],
                    "document_id": r["id"],
                    "filename": r["filename"],
                    "uri": r["uri"],
                    "hash": r["hash"],
                    "sha256": r["hash"],
                    "source_path": sp,
                    "repo_path": self.derive_repo_path(sp),
                    "source_modified_at": r["source_modified_at"] or None,
                    "ingested_at": _iso(r["ingested_at"]),
                    "ingestion_status": r["ingestion_status"] or "unknown",
                    "status": r["ingestion_status"] or "unknown",
                    "last_ingest_job_id": r["last_ingest_job_id"],
                    "chunk_count": r["chunk_count"] or 0,
                    "size_bytes": r["size_bytes"] or 0,
                    "text_length": r["text_length"] or 0,
                    "content_type": r["content_type"],
                    **_archive_capture_field(r.get("metadata_json")),
                })

            return {
                "total_count": total_count,
                "limit": limit,
                "offset": offset if limit is not None else 0,
                "documents": docs,
            }

    async def get_document_details(
        self,
        memory_id: str,
        doc_id: Optional[str] = None,
        source_path: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Récupère les métadonnées détaillées d'un document par doc_id ou source_path."""
        if not doc_id and not source_path:
            return None

        where_clauses = ["d.memory_id = $memory_id"]
        params: Dict[str, Any] = {"memory_id": memory_id}

        if doc_id:
            where_clauses.append("d.id = $doc_id")
            params["doc_id"] = doc_id
        if source_path:
            norm_sp = self.normalize_source_path(source_path)
            where_clauses.append("d.source_path = $source_path")
            params["source_path"] = norm_sp

        where_sql = " AND ".join(where_clauses)

        cypher = f"""
        MATCH (d:Document)
        WHERE {where_sql}
        RETURN d.id as id, d.filename as filename, d.uri as uri,
               d.hash as hash, d.source_path as source_path,
               d.source_modified_at as source_modified_at,
               d.ingested_at as ingested_at,
               d.ingestion_status as ingestion_status,
               d.last_ingest_job_id as last_ingest_job_id,
               d.chunk_count as chunk_count,
               d.size_bytes as size_bytes,
               d.text_length as text_length,
               d.content_type as content_type, d.metadata_json as metadata_json
        ORDER BY d.ingested_at DESC
        LIMIT 1
        """
        async with self.session() as session:
            res = await session.run(cypher, **params)
            r = await res.single()
            if not r:
                return None
            sp = self.normalize_source_path(r["source_path"])
            return {
                "id": r["id"],
                "document_id": r["id"],
                "filename": r["filename"],
                "uri": r["uri"],
                "hash": r["hash"],
                "sha256": r["hash"],
                "source_path": sp,
                "repo_path": self.derive_repo_path(sp),
                "source_modified_at": r["source_modified_at"] or None,
                "ingested_at": _iso(r["ingested_at"]),
                "ingestion_status": r["ingestion_status"] or "unknown",
                "status": r["ingestion_status"] or "unknown",
                "last_ingest_job_id": r["last_ingest_job_id"],
                "chunk_count": r["chunk_count"] or 0,
                "size_bytes": r["size_bytes"] or 0,
                "text_length": r["text_length"] or 0,
                "content_type": r["content_type"],
                **_archive_capture_field(r.get("metadata_json")),
            }

    async def archive_health(self, memory_id):
        """Content-free inventory for the operator, including the remote incarnation."""
        async with self.session() as session:
            result = await session.run("""
                MATCH (m:Memory {id: $memory_id})
                OPTIONAL MATCH (d:Document {memory_id: $memory_id})
                RETURN m.created_at AS created_at, m.ontology AS ontology,
                    m.ontology_setup_mode AS ontology_setup_mode,
                    count(d) AS documents,
                    CASE WHEN count(d) = count(d.size_bytes) THEN sum(d.size_bytes) END AS archive_bytes,
                    m.last_rebuild_at AS last_at, m.last_rebuild_reason AS last_reason,
                    m.last_rebuild_status AS last_status
            """, memory_id=memory_id)
            row = await result.single()
            if row is None or row['created_at'] is None:
                return None
            return {**dict(row), 'created_at': row['created_at'].to_native().isoformat()}

    async def observe_rebuild_result(self, memory_id, started_at, finished_at, status, reason):
        """Derived observation only. A late reporter cannot replace a newer attempt."""
        async with self.session() as session:
            await (await session.run("""
                MATCH (m:Memory {id: $memory_id})
                WHERE m.created_at <= datetime($started_at)
                    AND (m.last_rebuild_at IS NULL OR
                        coalesce(m.last_rebuild_started_at, datetime(m.last_rebuild_at)) <= datetime($started_at))
                SET m.last_rebuild_started_at=datetime($started_at),
                    m.last_rebuild_at=$finished_at, m.last_rebuild_status=$status,
                    m.last_rebuild_reason=$reason
            """, memory_id=memory_id, started_at=started_at, finished_at=finished_at,
                status=status, reason=reason)).consume()

    async def list_reindex_documents(self, memory_id: str) -> List[Dict[str, Any]]:
        """Return the exact retained-source fields used by maintenance reindex.

        Values are intentionally not coerced or defaulted here. The reindex
        boundary validates native types and fails closed on legacy/partial rows.
        """
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})
                RETURN d.memory_id as memory_id,
                       d.id as document_id,
                       d.filename as filename,
                       d.uri as uri,
                       d.hash as sha256,
                       d.size_bytes as size_bytes,
                       d.ingestion_status as status,
                       d.chunk_count as chunk_count
                LIMIT $limit
                """,
                memory_id=memory_id,
                limit=MAX_REINDEX_SOURCE_DOCUMENTS + 1,
            )
            documents: List[Dict[str, Any]] = []
            async for record in result:
                # The query asks for MAX+1 rows precisely so the first excess
                # row is observable. Refuse it before appending: checking for
                # MAX+1 here would require the driver to violate its own LIMIT
                # and return MAX+2 rows before this local guard fired.
                if len(documents) >= MAX_REINDEX_SOURCE_DOCUMENTS:
                    raise ReindexSourceLimitExceeded(
                        "source inventory limit exceeded"
                    )
                documents.append(
                    {
                        "memory_id": record["memory_id"],
                        "document_id": record["document_id"],
                        "filename": record["filename"],
                        "uri": record["uri"],
                        "sha256": record["sha256"],
                        "size_bytes": record["size_bytes"],
                        "status": record["status"],
                        "chunk_count": record["chunk_count"],
                    }
                )
            return documents

    async def list_reindex_text_records(self, memory_id: str) -> Dict[str, str]:
        """Raw retained-text records (contract section 2) by document ID.

        Documents ingested before retention carry none and are absent here:
        the reindex boundary treats them as legacy, never as annotated.
        """
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})
                WHERE d.extracted_text_json IS NOT NULL
                RETURN d.id as document_id, d.extracted_text_json as record
                LIMIT $limit
                """,
                memory_id=memory_id,
                limit=MAX_REINDEX_SOURCE_DOCUMENTS + 1,
            )
            records: Dict[str, str] = {}
            async for row in result:
                if len(records) >= MAX_REINDEX_SOURCE_DOCUMENTS:
                    raise ReindexSourceLimitExceeded("source inventory limit exceeded")
                records[row["document_id"]] = row["record"]
            return records

    async def list_reindex_occurrences(self, memory_id: str, doc_id: str) -> List[Any]:
        """Every occurrence of one published document, strictly validated.

        Ascending IDs in bounded pages. Candidates, deprecated and
        cleanup-pending generations are never read; a document above the
        per-document cap fails closed instead of being silently truncated.
        """
        occurrences: List[Any] = []
        after = ""
        async with self.session() as session:
            while True:
                result = await session.run(
                    """
                    MATCH (d:Document {memory_id: $memory_id, id: $doc_id, ingestion_status: 'succeeded'})
                          -[:HAS_TEMPORAL_OCCURRENCE]->
                          (o:TemporalOccurrence {memory_id: $memory_id})
                    WHERE o.doc_id = d.id AND o.id > $after
                    RETURN o.id AS id, o.record_json AS record_json
                    ORDER BY o.id
                    LIMIT $limit
                    """,
                    memory_id=memory_id,
                    doc_id=doc_id,
                    after=after,
                    limit=REINDEX_OCCURRENCE_PAGE,
                )
                page = [(r["id"], r["record_json"]) async for r in result]
                for occurrence_id, record_json in page:
                    # Bound to the requested namespace and generation, not to a node property.
                    occurrences.append(load_record(record_json, memory_id, doc_id, occurrence_id))
                if len(occurrences) > MAX_REINDEX_OCCURRENCES_PER_DOCUMENT:
                    raise ReindexSourceLimitExceeded("occurrence inventory limit exceeded")
                if len(page) < REINDEX_OCCURRENCE_PAGE:
                    return occurrences
                after = page[-1][0]

    async def get_reindex_ontology_uri(self, memory_id: str) -> Optional[str]:
        """Return the exact configured ontology object URI without coercion."""
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (m:Memory {id: $memory_id})
                RETURN m.ontology_uri as ontology_uri
                """,
                memory_id=memory_id,
            )
            record = await result.single()
            if record is None:
                return None
            return record["ontology_uri"]

    async def has_other_original_reference(
        self, memory_id: str, doc_id: str, aliases: list[str],
    ) -> bool:
        """Check every lifecycle state for references that still own the original."""
        async with self.session() as session:
            result = await session.run(
                """
                RETURN EXISTS {
                    MATCH (d:Document {memory_id: $memory_id})
                    WHERE d.uri IN $aliases AND (d.id IS NULL OR d.id <> $doc_id)
                } OR EXISTS {
                    MATCH (m:Memory {id: $memory_id})
                    WHERE m.ontology_uri IN $aliases
                } AS referenced
                """,
                memory_id=memory_id,
                doc_id=doc_id,
                aliases=aliases,
            )
            row = await result.single(strict=True)
            if type(row["referenced"]) is not bool:
                raise RuntimeError("Original document references could not be verified")
            return row["referenced"]

    async def list_original_references(self, memory_id: str) -> set[str]:
        """Read all retained original references in a held maintenance namespace."""
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})
                WHERE d.uri IS NOT NULL
                RETURN d.uri AS reference
                UNION
                MATCH (m:Memory {id: $memory_id})
                WHERE m.ontology_uri IS NOT NULL
                RETURN m.ontology_uri AS reference
                """,
                memory_id=memory_id,
            )
            references = set()
            async for row in result:
                reference = row["reference"]
                if type(reference) is not str:
                    raise RuntimeError("Original document references could not be verified")
                references.add(reference)
            return references

    @_guard_graph_mutation
    async def delete_document(self, memory_id: str, doc_id: str) -> Dict[str, Any]:
        """
        Supprime un document et nettoie le graphe.
        
        Supprime :
        1. Le document lui-même
        2. Les relations MENTIONS du document
        3. Les entités orphelines (non mentionnées par d'autres documents)
        4. Les relations RELATED_TO impliquant des entités orphelines

        Les entités et relations conservées ne citent plus ce document (#4251).
        """
        async with self.session() as session:
            # D'abord, récupérer les entités mentionnées UNIQUEMENT par ce document
            # (celles qui deviendront orphelines après suppression)
            orphan_result = await session.run(
                """
                MATCH (d:Document {id: $doc_id, memory_id: $memory_id})-[:MENTIONS]->(e:Entity)
                WHERE NOT exists {
                    MATCH (other:Document)-[:MENTIONS]->(e)
                    WHERE other.id <> $doc_id
                }
                RETURN collect(e.name) as orphan_names
                """,
                doc_id=doc_id,
                memory_id=memory_id
            )
            orphan_record = await orphan_result.single()
            orphan_names = orphan_record["orphan_names"] if orphan_record else []
            
            # Compter les relations MENTIONS qui vont être supprimées
            count_result = await session.run(
                """
                MATCH (d:Document {id: $doc_id, memory_id: $memory_id})-[r:MENTIONS]->()
                RETURN count(r) as relations
                """,
                doc_id=doc_id,
                memory_id=memory_id
            )
            count_record = await count_result.single()
            mentions_count = count_record["relations"] if count_record else 0
            
            # Supprimer les entités orphelines et leurs relations RELATED_TO
            entities_deleted = 0
            if orphan_names:
                delete_orphans = await session.run(
                    """
                    MATCH (e:Entity {memory_id: $memory_id})
                    WHERE e.name IN $orphan_names
                    DETACH DELETE e
                    RETURN count(e) as deleted
                    """,
                    memory_id=memory_id,
                    orphan_names=orphan_names
                )
                orphan_deleted = await delete_orphans.single()
                entities_deleted = orphan_deleted["deleted"] if orphan_deleted else 0
            
            # #4251: what is kept stops citing this document, before it is gone:
            # an interruption in between never leaves an id without a document.
            for query in (
                """
                MATCH (e:Entity {memory_id: $memory_id}) WHERE $doc_id IN e.source_docs
                SET e.source_docs = [id IN e.source_docs WHERE id <> $doc_id]
                """,
                """
                MATCH (:Entity {memory_id: $memory_id})-[r:RELATED_TO {source_doc: $doc_id}]->()
                REMOVE r.source_doc
                """,
            ):
                await (await session.run(query, doc_id=doc_id, memory_id=memory_id)).consume()

            # Puis supprimer le document lui-même, avec dans la MÊME instruction
            # les seules occurrences temporelles de cette génération (T04) :
            # jamais celles d'une autre source partageant le triplet.
            result = await session.run(
                """
                MATCH (d:Document {id: $doc_id, memory_id: $memory_id})
                OPTIONAL MATCH (d)-[:HAS_TEMPORAL_OCCURRENCE]->(o:TemporalOccurrence {memory_id: $memory_id})
                WHERE o.doc_id = d.id
                WITH d, collect(o) AS occurrences
                FOREACH (o IN occurrences | DETACH DELETE o)
                DETACH DELETE d
                RETURN count(d) as deleted, size(occurrences) as occurrences_deleted
                """,
                doc_id=doc_id,
                memory_id=memory_id
            )

            record = await result.single()
            deleted = record["deleted"] > 0 if record else False
            occurrences_deleted = record["occurrences_deleted"] if deleted else 0

            if deleted:
                print(f"🗑️ [Graph] Document deleted: {doc_id}", file=sys.stderr)
                print(f"   Orphaned entities deleted: {entities_deleted}", file=sys.stderr)
                print(f"   MENTIONS relations deleted: {mentions_count}", file=sys.stderr)

            return {
                "deleted": deleted,
                "relations_deleted": mentions_count if deleted else 0,
                "entities_deleted": entities_deleted if deleted else 0,
                "occurrences_deleted": occurrences_deleted,
            }
    
    # =========================================================================
    # Gestion des Entités et Relations
    # =========================================================================
    
    @_guard_graph_mutation
    async def add_entities_and_relations(
        self,
        memory_id: str,
        doc_id: str,
        extraction: ExtractionResult
    ) -> Dict[str, int]:
        """
        Ajoute les entités et relations extraites au graphe.
        
        Fusion multi-documents intelligente :
        - MERGE pour éviter les doublons d'entités (clé: name + memory_id)
        - Descriptions ENRICHIES (concaténation au lieu d'écrasement)
        - Source documents trackés sur chaque entité (propriété source_docs)
        - Relations ENRICHIES au MATCH (description + poids cumulatif)
        - Lien MENTIONS entre document et entité avec compteur
        - Occurrences temporelles v1 (T04) : un nœud par occurrence de cette
          génération, jamais fusionné dans la relation agrégée ; validées
          avant la première écriture, sans écrasement d'un enregistrement
          existant.
        """
        entities_created = 0
        entities_merged = 0
        relations_created = 0
        relations_merged = 0
        occurrence_rows = persisted_rows(extraction, memory_id, doc_id)

        async with self.session() as session:
            # Refuse unresolved references before enriching any shared facts.
            # Exact endpoints already in this extraction will be written below.
            unresolved = {name for r in extraction.relations for name in (r.from_entity, r.to_entity)}
            unresolved -= {e.name for e in extraction.entities}
            if unresolved:
                existing = await session.run(
                    "MATCH (e:Entity {memory_id: $memory_id}) WHERE e.name IN $names RETURN e.name AS name",
                    memory_id=memory_id, names=sorted(unresolved))
                if {r['name'] async for r in existing} != unresolved:
                    raise UnresolvedRelationEndpoints()
            if occurrence_rows:
                # Same generation-scoped ID with another annotation (or owner)
                # is a conflict: refuse the candidate before any graph write.
                existing = await session.run(
                    """
                    MATCH (o:TemporalOccurrence {memory_id: $memory_id})
                    WHERE o.id IN $ids
                    RETURN o.id AS id, o.doc_id AS doc_id, o.record_json AS record_json
                    """,
                    memory_id=memory_id,
                    ids=[row["id"] for row in occurrence_rows],
                )
                expected = {row["id"]: row["record_json"] for row in occurrence_rows}
                async for record in existing:
                    if record["doc_id"] != doc_id or record["record_json"] != expected.get(record["id"]):
                        raise TemporalOccurrenceConflict("temporal_occurrence_conflict")

            # =================================================================
            # Phase 1 : Ajouter/Merger les entités
            # =================================================================
            for entity in extraction.entities:
                result = await session.run(
                    """
                    MATCH (d:Document {id: $doc_id, memory_id: $memory_id})
                    MERGE (e:Entity {name: $name, memory_id: $memory_id})
                    ON CREATE SET 
                        e.type = $type,
                        e.description = $description,
                        e.source_docs = [$doc_id],
                        e.created_at = datetime(),
                        e.updated_at = datetime(),
                        e.mention_count = 1
                    ON MATCH SET 
                        e.mention_count = e.mention_count + 1,
                        e.updated_at = datetime(),
                        e.source_docs = CASE 
                            WHEN NOT $doc_id IN coalesce(e.source_docs, []) 
                            THEN coalesce(e.source_docs, []) + $doc_id
                            ELSE e.source_docs 
                        END,
                        e.description = CASE 
                            WHEN $description IS NULL THEN e.description
                            WHEN e.description IS NULL THEN $description
                            WHEN e.description CONTAINS $description THEN e.description
                            ELSE e.description + ' | ' + $description
                        END,
                        e.type = CASE 
                            WHEN e.type = 'Unknown' OR e.type = 'Other' THEN $type
                            ELSE e.type
                        END
                    MERGE (d)-[r:MENTIONS]->(e)
                    ON CREATE SET r.count = 1
                    ON MATCH SET r.count = r.count + 1
                    RETURN 1 AS written
                    """,
                    name=entity.name,
                    memory_id=memory_id,
                    type=entity.type,
                    description=entity.description,
                    doc_id=doc_id
                )
                records = [record async for record in result]
                if not records:
                    raise ValueError("graph_document_unavailable")
                summary = await result.consume()
                created = summary.counters.nodes_created
                entities_created += created
                entities_merged += len(records) - created
            
            # =================================================================
            # Phase 2 : Ajouter/Enrichir les relations entre entités
            # =================================================================
            for relation in extraction.relations:
                result = await session.run(
                    """
                    MATCH (d:Document {id: $doc_id, memory_id: $memory_id})
                    MATCH (from:Entity {name: $from_name, memory_id: $memory_id})
                    MATCH (to:Entity {name: $to_name, memory_id: $memory_id})
                    MERGE (from)-[r:RELATED_TO {type: $rel_type}]->(to)
                    ON CREATE SET 
                        r.description = $description,
                        r.weight = $weight,
                        r.source_doc = $doc_id,
                        r.created_at = datetime()
                    ON MATCH SET
                        r.weight = r.weight + coalesce($weight, 1.0),
                        r.description = CASE 
                            WHEN $description IS NULL THEN r.description
                            WHEN r.description IS NULL THEN $description
                            WHEN r.description CONTAINS $description THEN r.description
                            ELSE r.description + ' | ' + $description
                        END
                    RETURN 1 AS written
                    """,
                    from_name=relation.from_entity,
                    to_name=relation.to_entity,
                    memory_id=memory_id,
                    rel_type=relation.type,
                    description=relation.description,
                    weight=relation.weight,
                    doc_id=doc_id
                )
                records = [record async for record in result]
                if not records:
                    raise ValueError("graph_relation_endpoint_missing")
                summary = await result.consume()
                created = summary.counters.relationships_created
                relations_created += created
                relations_merged += len(records) - created

            # =================================================================
            # Phase 3 : Occurrences temporelles de cette génération (T04)
            # =================================================================
            if occurrence_rows:
                # ON CREATE only: an existing record is never overwritten, and
                # only an identical record of this document is linked to it.
                result = await session.run(
                    """
                    UNWIND $rows AS row
                    MATCH (d:Document {id: $doc_id, memory_id: $memory_id})
                    MERGE (o:TemporalOccurrence {memory_id: $memory_id, id: row.id})
                    ON CREATE SET o.doc_id = $doc_id,
                                  o.from_entity = row.from_entity,
                                  o.type = row.type,
                                  o.to_entity = row.to_entity,
                                  o.temporal_schema_version = 1,
                                  o.record_json = row.record_json
                    WITH d, o, (o.doc_id = $doc_id AND o.record_json = row.record_json) AS same
                    FOREACH (_ IN CASE WHEN same THEN [1] ELSE [] END |
                        MERGE (d)-[:HAS_TEMPORAL_OCCURRENCE]->(o))
                    RETURN count(o) AS written,
                           sum(CASE WHEN same THEN 1 ELSE 0 END) AS linked
                    """,
                    rows=occurrence_rows,
                    doc_id=doc_id,
                    memory_id=memory_id,
                )
                record = await result.single()
                if record is None or record["written"] != len(occurrence_rows):
                    raise TemporalOutputError("temporal_document_unavailable")
                if record["linked"] != len(occurrence_rows):
                    raise TemporalOccurrenceConflict("temporal_occurrence_conflict")

        total_entities = entities_created + entities_merged
        total_relations = relations_created + relations_merged
        print(f"🔗 [Graph] Entities: {entities_created} new + {entities_merged} merged = {total_entities}", file=sys.stderr)
        print(f"🔗 [Graph] Relations: {relations_created} new + {relations_merged} merged = {total_relations}", file=sys.stderr)

        return {
            "entities_created": entities_created,
            "entities_merged": entities_merged,
            "relations_created": relations_created,
            "relations_merged": relations_merged,
            "occurrences_stored": len(occurrence_rows),
        }

    async def get_relation_occurrences(
        self,
        memory_id: str,
        relations: List[tuple],
    ) -> Dict[str, Any]:
        """Bounded occurrence records for aggregate relations (contract §5).

        ``relations`` are ``(from_entity, type, to_entity)`` triples in the
        caller's existing ranked order. Only occurrences of published
        generations are visible; candidates, deprecated and cleanup-pending
        documents never leak. IDs are selected in ascending order, at most
        one row beyond the per-relation bound is fetched, and records that do
        not fit the shared response budget are omitted whole with an explicit
        partial flag and warning. No total is fabricated.
        """
        if type(relations) is not list or any(
            type(r) not in (tuple, list) or len(r) != 3
            or any(type(v) is not str or not v for v in r) for r in relations
        ):
            raise ValueError("relations must be (from_entity, type, to_entity) triples")
        budget = OccurrenceBudget()
        selected = []
        async with self.session() as session:
            for from_entity, rel_type, to_entity in relations:
                result = await session.run(
                    """
                    MATCH (d:Document {memory_id: $memory_id, ingestion_status: 'succeeded'})
                          -[:HAS_TEMPORAL_OCCURRENCE]->
                          (o:TemporalOccurrence {memory_id: $memory_id, from_entity: $from_entity,
                                                 type: $type, to_entity: $to_entity})
                    WHERE o.doc_id = d.id
                    RETURN o.id AS id, o.doc_id AS doc_id, o.record_json AS record_json
                    ORDER BY o.id
                    LIMIT $limit
                    """,
                    memory_id=memory_id,
                    from_entity=from_entity,
                    type=rel_type,
                    to_entity=to_entity,
                    limit=OCCURRENCES_PER_RELATION + 1,
                )
                rows = [(r["id"], r["doc_id"], r["record_json"]) async for r in result]
                records, partial = budget.select(rows, memory_id)
                selected.append({
                    "from_entity": from_entity,
                    "type": rel_type,
                    "to_entity": to_entity,
                    "occurrence_ids": [row.occurrence_id for row in records],
                    "temporal_annotations": [row.model_dump(mode="json") for row in records],
                    "occurrences_partial": partial,
                })
        return {
            "temporal_schema_version": 1,
            "relations": selected,
            "partial": any(r["occurrences_partial"] for r in selected),
            "warnings": sorted(budget.warnings),
        }
    
    # =========================================================================
    # Recherche et Contexte
    # =========================================================================
    
    async def ensure_fulltext_index(self):
        """
        Crée l'index fulltext pour la recherche d'entités (accent-insensitive).
        
        Utilise l'analyzer 'standard-folding' qui fait:
        - Tokenisation standard (découpe en mots)
        - Lowercase (minuscules)
        - ASCII folding (suppression des accents: é→e, ç→c, ü→u, etc.)
        
        Idempotent: ne fait rien si l'index existe déjà.
        L'index couvre name, description et type de toutes les :Entity.
        """
        try:
            async with self.session(source_effect=False) as session:
                await self._run_consumed(
                    session,
                    Query(
                        """
                        CREATE FULLTEXT INDEX entity_fulltext IF NOT EXISTS
                        FOR (n:Entity) ON EACH [n.name, n.description, n.type]
                        OPTIONS {indexConfig: {`fulltext.analyzer`: 'standard-folding'}}
                        """,
                        timeout=self._schema_query_timeout_seconds,
                    ),
                    memory_effect=False,
                )
                self._fulltext_index_ready = True
                print("🔍 [Graph] Verified full-text index 'entity_fulltext' (standard-folding)", file=sys.stderr)
        except Exception:
            print(
                "⚠️ [Graph] Could not create the full-text index",
                file=sys.stderr,
            )
            print("   Search will use degraded CONTAINS mode", file=sys.stderr)
    
    @staticmethod
    def _escape_lucene(text: str) -> str:
        """
        Échappe les caractères spéciaux de la syntaxe Lucene.
        
        Lucene utilise ces caractères comme opérateurs:
        + - && || ! ( ) { } [ ] ^ " ~ * ? : \\ /
        On les préfixe avec \\ pour les traiter comme du texte littéral.
        """
        special_chars = set('+-&|!(){}[]^"~*?:\\/') 
        result = []
        for char in text:
            if char in special_chars:
                result.append('\\')
            result.append(char)
        return ''.join(result)
    
    async def _search_fulltext(
        self,
        memory_id: str,
        tokens: List[str],
        limit: int
    ) -> List[Dict[str, Any]]:
        """
        Recherche via l'index fulltext Neo4j (accent-insensitive, scoring Lucene).
        
        L'analyzer 'standard-folding' normalise automatiquement les accents
        DANS L'INDEX et DANS LA REQUÊTE. Donc:
        - "réversibilité" matche "Réversibilité", "REVERSIBILITE", "reversibilite"
        - "resiliation" matche "Résiliation", "RÉSILIATION", etc.
        
        Retourne les entités triées par score de pertinence Lucene.
        """
        try:
            # Construire la requête Lucene: échapper les tokens et joindre avec OR
            escaped_tokens = [self._escape_lucene(t) for t in tokens]
            lucene_query = " OR ".join(escaped_tokens)
            
            async with self.session() as session:
                result = await session.run(
                    """
                    CALL db.index.fulltext.queryNodes('entity_fulltext', $search_text)
                    YIELD node, score
                    WHERE node.memory_id = $memory_id
                    RETURN node.name as name, node.type as type,
                           node.description as description,
                           node.mention_count as mentions, score
                    ORDER BY score DESC
                    LIMIT $limit
                    """,
                    search_text=lucene_query,
                    memory_id=memory_id,
                    limit=limit
                )
                
                entities = []
                async for record in result:
                    entities.append({
                        "name": record["name"],
                        "type": record["type"],
                        "description": record["description"],
                        "mentions": record["mentions"],
                        "score": round(record["score"], 4)
                    })
                return entities
        except Exception as e:
            print(f"⚠️ [Search] Full-text search error: {e}", file=sys.stderr)
            return []
    
    async def _search_contains(
        self,
        memory_id: str,
        raw_tokens: List[str],
        normalized_tokens: List[str],
        limit: int
    ) -> List[Dict[str, Any]]:
        """
        Recherche via CONTAINS (fallback si fulltext indisponible).
        
        Envoie les deux formes de tokens (avec et sans accents) pour maximiser
        les chances de match avec toLower() de Neo4j (qui conserve les accents).
        
        Stratégie: AND d'abord (tous les concepts), puis OR (au moins un concept).
        """
        # Combiner raw (avec accents) + normalized (sans accents) pour couvrir les 2 cas
        all_tokens = list(set(raw_tokens + normalized_tokens))
        
        async with self.session() as session:
            # Recherche avec ANY (au moins un token matche)
            # On utilise ANY plutôt que ALL car les tokens contiennent les 2 formes
            # de chaque mot (avec/sans accents), ALL serait trop restrictif
            result = await session.run(
                """
                MATCH (e:Entity {memory_id: $memory_id})
                WHERE ANY(token IN $tokens WHERE 
                    toLower(e.name) CONTAINS token 
                    OR toLower(e.description) CONTAINS token
                    OR toLower(e.type) CONTAINS token
                )
                RETURN e.name as name, e.type as type, e.description as description,
                       e.mention_count as mentions
                ORDER BY e.mention_count DESC
                LIMIT $limit
                """,
                memory_id=memory_id,
                tokens=all_tokens,
                limit=limit
            )
            
            entities = []
            async for record in result:
                entities.append({
                    "name": record["name"],
                    "type": record["type"],
                    "description": record["description"],
                    "mentions": record["mentions"]
                })
            
            return entities
    
    async def search_entities(
        self,
        memory_id: str,
        search_query: str,
        limit: int = 10
    ) -> List[Dict[str, Any]]:
        """
        Recherche des entités par nom, description et TYPE.
        
        Stratégie en 2 niveaux:
        1. Index fulltext Lucene (accent-insensitive, scoring par pertinence)
        2. Fallback CONTAINS (tokens raw + normalisés, si fulltext indisponible)
        
        Tokenise la requête, retire les stop words français, et recherche.
        Ex: "réversibilité" → trouve "Réversibilité", "REVERSIBILITE", etc.
        For example, "ExampleCloud" matches "ExampleCloud SAS" and "ExampleCloud contract".
        Ex: "certification" → trouve toutes les entités de type Certification
        """
        import re
        import unicodedata
        
        # Mots vides français à ignorer
        STOP_WORDS = {
            'les', 'des', 'une', 'uns', 'aux', 'par', 'pour', 'dans',
            'sur', 'avec', 'sans', 'sous', 'entre', 'vers', 'chez',
            'que', 'qui', 'quoi', 'dont', 'est', 'sont', 'être',
            'avoir', 'fait', 'faire', 'peut', 'tout', 'tous', 'cette',
            'ces', 'son', 'ses', 'leur', 'nos', 'vos', 'plus', 'moins',
            'aussi', 'très', 'bien', 'mais', 'comme', 'donc', 'car',
            'quel', 'quelle', 'quels', 'quelles', 'contient', 'corpus',
        }
        
        def _normalize(text: str) -> str:
            """Retire accents et ponctuation pour normaliser."""
            text = re.sub(r'[^\w\s]', '', text)
            nfkd = unicodedata.normalize('NFKD', text)
            return ''.join(c for c in nfkd if not unicodedata.combining(c))
        
        # Tokeniser la requête (mots individuels, sans stop words, sans ponctuation)
        raw_tokens_all = re.findall(r'[a-zA-ZÀ-ÿ0-9]+', search_query.lower())
        
        # Preserve numeric references, including short IDs, alongside meaningful words.
        meaningful_raw = [t for t in raw_tokens_all if (len(t) > 2 or t.isdigit()) and t not in STOP_WORDS]
        meaningful_normalized = [_normalize(t) for t in meaningful_raw]
        
        # #2530: token counts only; the query and its tokens are operator content.
        print(f"🔤 [Search] Tokenization: {len(meaningful_raw)} meaningful tokens", file=sys.stderr)
        
        if not meaningful_raw:
            print("⚠️ [Search] No significant token found → empty result", file=sys.stderr)
            return []
        
        # === Stratégie 1: Fulltext index (accent-insensitive, scoring Lucene) ===
        # Lazy init de l'index au premier appel
        if not self._fulltext_index_ready:
            await self.ensure_fulltext_index()
        
        entities = await self._search_fulltext(memory_id, meaningful_raw, limit)
        
        if entities:
            top3 = ", ".join(str(e.get("score", 0)) for e in entities[:3])
            print(f"✅ [Search] Full-text: {len(entities)} results (scores: {top3}...)",
                  file=sys.stderr)
            return entities
        
        # === Stratégie 2: CONTAINS fallback (raw + normalized tokens) ===
        print("🔄 [Search] Full-text: 0 results → CONTAINS fallback", file=sys.stderr)
        entities = await self._search_contains(memory_id, meaningful_raw, meaningful_normalized, limit)
        
        print(f"{'✅' if entities else '❌'} [Search] CONTAINS fallback: {len(entities)} results "
              f"({len(set(meaningful_raw + meaningful_normalized))} tokens)", file=sys.stderr)
        return entities
    
    async def get_entity_context(
        self,
        memory_id: str,
        entity_name: str,
        depth: int = 1
    ) -> GraphContext:
        """
        Récupère le contexte complet d'une entité.
        
        Retourne:
        - L'entité elle-même
        - Les documents qui la mentionnent
        - Les entités reliées (jusqu'à depth niveaux)
        - Les relations
        
        Note: Utilise une recherche tolérante si le nom exact n'est pas trouvé.
        """
        async with self.session() as session:
            # Essayer d'abord avec le nom exact
            result = await session.run(
                """
                MATCH (e:Entity {name: $name, memory_id: $memory_id})
                OPTIONAL MATCH (d:Document)-[:MENTIONS]->(e)
                OPTIONAL MATCH (e)-[r:RELATED_TO]-(other:Entity {memory_id: $memory_id})
                RETURN e, collect(DISTINCT d) as docs,
                       collect(DISTINCT {entity: other, relation: r, source: startNode(r).name, target: endNode(r).name,
                                         direction: CASE WHEN r IS NULL THEN NULL WHEN startNode(r) = endNode(r) THEN 'self' WHEN startNode(r) = e THEN 'outgoing' ELSE 'incoming' END}) as related
                """,
                name=entity_name,
                memory_id=memory_id
            )
            
            record = await result.single()
            
            # Si pas trouvé, essayer une recherche tolérante (CONTAINS)
            if not record or not record["e"]:
                result = await session.run(
                    """
                    MATCH (e:Entity {memory_id: $memory_id})
                    WHERE toLower(e.name) CONTAINS toLower($name)
                    OPTIONAL MATCH (d:Document)-[:MENTIONS]->(e)
                    OPTIONAL MATCH (e)-[r:RELATED_TO]-(other:Entity {memory_id: $memory_id})
                    RETURN e, collect(DISTINCT d) as docs,
                           collect(DISTINCT {entity: other, relation: r, source: startNode(r).name, target: endNode(r).name,
                                             direction: CASE WHEN r IS NULL THEN NULL WHEN startNode(r) = endNode(r) THEN 'self' WHEN startNode(r) = e THEN 'outgoing' ELSE 'incoming' END}) as related
                    LIMIT 1
                    """,
                    name=entity_name,
                    memory_id=memory_id
                )
                record = await result.single()
            
            if not record or not record["e"]:
                return GraphContext(
                    entity_name=entity_name,
                    depth=depth,
                    documents=[],
                    related_entities=[],
                    relations=[]
                )
            
            entity = record["e"]
            documents = []
            for d in record["docs"]:
                if not d:
                    continue
                sp = self.normalize_source_path(d.get("source_path"))
                documents.append({
                    "id": d["id"],
                    "filename": d["filename"],
                    "uri": d["uri"],
                    "source_path": sp,
                    "repo_path": self.derive_repo_path(sp),
                    "hash": d.get("hash"),
                    "sha256": d.get("hash"),  # alias métier
                    "ingestion_status": d.get("ingestion_status") or "unknown",
                    "chunk_count": d.get("chunk_count") or 0,
                    "last_ingest_job_id": d.get("last_ingest_job_id"),
                    "ingested_at": _iso(d.get("ingested_at")),
                    **_archive_source_fields(d.get("metadata_json")),
                })
            
            related_entities = []
            relations = []
            for item in record["related"]:
                if item["entity"]:
                    related_entities.append({
                        "name": item["entity"]["name"],
                        "type": item["entity"]["type"]
                    })
                if item["relation"]:
                    # Extrémités réelles de l'arête stockée (source -> target) et sens relatif à l'entité lue.
                    relations.append({
                        "type": item["relation"]["type"],
                        "description": item["relation"].get("description"),
                        "source": item["source"],
                        "target": item["target"],
                        "direction": item["direction"],
                    })
            
            return GraphContext(
                entity_name=entity_name,
                entity_type=entity.get("type"),
                depth=depth,
                documents=documents,
                related_entities=related_entities,
                relations=relations
            )
    
    # =========================================================================
    # Export du Graphe Complet
    # =========================================================================
    
    async def get_answer_graph(self, memory_id: str, document_ids: list[str], answer: str) -> dict:
        """Project only indexed mentions in the cited captures and their sourced relations."""
        text = answer.lower()
        # A period or hyphen between words belongs to the name (node.js, fw-one).
        interior = {i for word in re.finditer(r"\w+(?:[.-]\w+)*", text)
                    for i in range(word.start() + 1, word.end())}
        starts = [i for i, char in enumerate(text) if i not in interior and not char.isspace()]
        ends = [i for i in range(len(text) + 1) if i not in interior]
        async with self.session() as session:
            result = await session.run("""
                MATCH (d:Document {memory_id: $memory_id})-[:MENTIONS]->(e:Entity {memory_id: $memory_id})
                WHERE d.id IN $ids AND e.name <> '' AND $text CONTAINS toLower(e.name)
                AND any(i IN $starts WHERE i + size(toLower(e.name)) IN $ends
                        AND substring($text, i, size(toLower(e.name))) = toLower(e.name))
                RETURN DISTINCT d.id AS doc, e.name AS name, e.type AS type, e.mention_count AS mentions
                ORDER BY size(name) DESC, name, doc LIMIT 129
                """, memory_id=memory_id, ids=document_ids, text=text, starts=starts, ends=ends)
            mentions = [dict(row) async for row in result]
            truncated = len(mentions) > 128
            entities, edges = {}, []
            for row in mentions[:128]:
                name = row["name"]
                entities[name] = {"id": "entity:" + name, "label": name, "type": row["type"],
                                  "mentions": row["mentions"], "node_type": "entity"}
                edges.append({"from": "doc:" + row["doc"], "to": "entity:" + name, "type": "MENTIONS"})
            if entities:
                result = await session.run("""
                    MATCH (a:Entity {memory_id: $memory_id})-[r:RELATED_TO]->(b:Entity {memory_id: $memory_id})
                    WHERE a.name IN $names AND b.name IN $names AND (r.source_doc IN $ids OR EXISTS {
                        MATCH (d:Document {memory_id: $memory_id, ingestion_status: 'succeeded'})
                            -[:HAS_TEMPORAL_OCCURRENCE]->(o:TemporalOccurrence {memory_id: $memory_id})
                        WHERE d.id IN $ids AND o.doc_id = d.id AND o.from_entity = a.name
                            AND o.to_entity = b.name AND o.type = r.type })
                    RETURN DISTINCT a.name AS source, b.name AS target, r.type AS type
                    ORDER BY source, target, type LIMIT 129
                    """, memory_id=memory_id, ids=document_ids, names=list(entities))
                relations = [dict(row) async for row in result]
                truncated |= len(relations) > 128
                edges.extend({"from": "entity:" + row["source"], "to": "entity:" + row["target"], "type": row["type"]}
                             for row in relations[:128])
        return {"nodes": list(entities.values()), "edges": edges, "truncated": truncated}

    async def get_graph_preview(self, memory_id: str) -> Dict[str, Any]:
        """Read only the Portal's 160-node / 320-edge selection, not an export.

        Equal mentions use name order; equal document dates use id order.
        Relations precede mentions, with deterministic endpoint/type/weight order.
        Counts are scalar aggregates; no source metadata crosses this read.
        """
        max_nodes, max_edges, document_budget = 160, 320, 24
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (e:Entity {memory_id: $memory_id})
                RETURN e.name AS id, e.name AS label, e.type AS type,
                       e.description AS description, e.mention_count AS mentions
                ORDER BY CASE WHEN coalesce(e.mention_count, 0) = 0 THEN 1 ELSE e.mention_count END DESC, e.name
                LIMIT $limit
                """, memory_id=memory_id, limit=max_nodes)
            entities = [{"id": r["id"], "label": r["label"], "type": r["type"] or "Unknown",
                         "description": str(r["description"] or "").replace("\x00", "")[:500], "mentions": r["mentions"] or 1,
                         "node_type": "entity"} async for r in result]
            result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})
                RETURN d.id AS id, d.filename AS filename
                ORDER BY d.ingested_at DESC, d.id
                LIMIT $limit
                """, memory_id=memory_id, limit=max(document_budget, max_nodes - len(entities)))
            documents = [{"id": "doc:" + r["id"], "label": f"📄 {r['filename']}",
                          "type": "Document", "description": "", "mentions": 0,
                          "node_type": "document", "filename": r["filename"]} async for r in result]
            nodes = entities[:max_nodes - document_budget] + documents[:document_budget]
            nodes += (entities[max_nodes - document_budget:] + documents[document_budget:])[:max_nodes - len(nodes)]
            names = [n["id"] for n in nodes if n["node_type"] == "entity"]
            doc_ids = [n["id"][4:] for n in nodes if n["node_type"] == "document"]
            result = await session.run(
                """
                MATCH (a:Entity {memory_id: $memory_id})-[r:RELATED_TO]->(b:Entity {memory_id: $memory_id})
                WHERE a.name IN $names AND b.name IN $names
                RETURN a.name AS source, b.name AS target, r.type AS type, r.weight AS weight
                ORDER BY source, target, type, weight
                LIMIT $limit
                """, memory_id=memory_id, names=names, limit=max_edges)
            edges = [{"from": r["source"], "to": r["target"],
                      "type": r["type"] or "RELATED_TO", "weight": r["weight"] or 1.0} async for r in result]
            if len(edges) < max_edges:
                result = await session.run(
                    """
                    MATCH (d:Document {memory_id: $memory_id})-[r:MENTIONS]->(e:Entity {memory_id: $memory_id})
                    WHERE d.id IN $doc_ids AND e.name IN $names
                    RETURN d.id AS doc_id, e.name AS entity_name, r.count AS count
                    ORDER BY doc_id, entity_name, count
                    LIMIT $limit
                    """, memory_id=memory_id, names=names, doc_ids=doc_ids, limit=max_edges - len(edges))
                edges += [{"from": "doc:" + r["doc_id"], "to": r["entity_name"],
                           "type": "MENTIONS", "weight": r["count"] or 1} async for r in result]
            result = await session.run(
                """
                RETURN COUNT { MATCH (:Entity {memory_id: $memory_id}) }
                     + COUNT { MATCH (:Document {memory_id: $memory_id}) } AS total_node_count,
                       COUNT { MATCH (:Entity {memory_id: $memory_id})-[:RELATED_TO]->(:Entity {memory_id: $memory_id}) }
                     + COUNT { MATCH (:Document {memory_id: $memory_id})-[:MENTIONS]->(:Entity {memory_id: $memory_id}) } AS total_edge_count
                """, memory_id=memory_id)
            totals = await result.single()
            return {"nodes": nodes, "edges": edges,
                    "total_node_count": totals["total_node_count"],
                    "total_edge_count": totals["total_edge_count"]}

    async def get_full_graph(self, memory_id: str) -> Dict[str, Any]:
        """
        Récupère le graphe complet d'une mémoire (entités + relations + documents).
        
        Retourne un format adapté à la visualisation :
        - nodes: Liste des entités avec id, name, type, description
        - edges: Liste des relations avec source, target, type, label
        - documents: Liste des documents avec id, filename, uri S3
        
        Compatible avec les libraries de visualisation (vis.js, D3.js, etc.)
        """
        async with self.session() as session:
            # Récupérer toutes les entités
            nodes_result = await session.run(
                """
                MATCH (e:Entity {memory_id: $memory_id})
                RETURN e.name as id, e.name as label, e.type as type, 
                       e.description as description, e.mention_count as mentions,
                       coalesce(e.source_docs, []) as source_docs
                ORDER BY e.mention_count DESC
                """,
                memory_id=memory_id
            )
            
            nodes = []
            node_ids = set()
            async for record in nodes_result:
                node_id = record["id"]
                nodes.append({
                    "id": node_id,
                    "label": record["label"],
                    "type": record["type"] or "Unknown",
                    "description": record["description"] or "",
                    "mentions": record["mentions"] or 1,
                    "source_docs": list(record["source_docs"]),
                    "node_type": "entity"
                })
                node_ids.add(node_id)
            
            # Récupérer tous les documents avec leur URI S3 et métadonnées enrichies
            docs_result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})
                RETURN d.id as id, d.filename as filename, d.uri as uri,
                       d.hash as hash, d.ingested_at as ingested_at,
                       d.source_path as source_path,
                       d.source_modified_at as source_modified_at,
                       d.size_bytes as size_bytes,
                       d.text_length as text_length,
                       d.content_type as content_type,
                       d.ingestion_status as ingestion_status,
                       d.last_ingest_job_id as last_ingest_job_id,
                       d.chunk_count as chunk_count
                ORDER BY d.ingested_at DESC
                """,
                memory_id=memory_id
            )

            documents = []
            doc_ids = set()
            async for record in docs_result:
                doc_id = f"doc:{record['id']}"
                doc_entry = {
                    "id": record["id"],
                    "filename": record["filename"],
                    "uri": record["uri"],  # URI S3 pour récupérer le fichier
                    "hash": record["hash"],
                    "sha256": record["hash"],  # alias explicite (checksum métier)
                    "ingested_at": record["ingested_at"].isoformat() if record["ingested_at"] else None,
                    "ingestion_status": record.get("ingestion_status") or "unknown",
                    "last_ingest_job_id": record.get("last_ingest_job_id"),
                    "chunk_count": record.get("chunk_count") or 0,
                }
                # source_path NORMALISÉ (contrat canonique) + repo_path dérivé.
                # Clés TOUJOURS exposées (None si absent) pour un contrat homogène
                # avec document_get et memory_query.
                source_path = self.normalize_source_path(record.get("source_path"))
                doc_entry["source_path"] = source_path
                doc_entry["repo_path"] = self.derive_repo_path(source_path)
                source_modified = record.get("source_modified_at")
                if source_modified:
                    doc_entry["source_modified_at"] = source_modified
                size_bytes = record.get("size_bytes")
                if size_bytes:
                    doc_entry["size_bytes"] = size_bytes
                text_length = record.get("text_length")
                if text_length:
                    doc_entry["text_length"] = text_length
                content_type = record.get("content_type")
                if content_type:
                    doc_entry["content_type"] = content_type
                
                documents.append(doc_entry)
                # Ajouter les documents comme nœuds aussi (pour visualisation)
                nodes.append({
                    "id": doc_id,
                    "label": f"📄 {record['filename']}",
                    "type": "Document",
                    "description": f"URI: {record['uri']}",
                    "mentions": 0,
                    "node_type": "document",
                    "uri": record["uri"],
                    "filename": record["filename"]
                })
                node_ids.add(doc_id)
                doc_ids.add(record["id"])
            
            # Récupérer les relations entité-entité
            edges_result = await session.run(
                """
                MATCH (from:Entity {memory_id: $memory_id})-[r:RELATED_TO]->(to:Entity {memory_id: $memory_id})
                RETURN from.name as source, to.name as target, 
                       r.type as type, r.description as description, r.weight as weight
                """,
                memory_id=memory_id
            )
            
            edges = []
            async for record in edges_result:
                source = record["source"]
                target = record["target"]
                if source in node_ids and target in node_ids:
                    edges.append({
                        "from": source,
                        "to": target,
                        "type": record["type"] or "RELATED_TO",
                        "label": record["type"] or "",
                        "description": record["description"] or "",
                        "weight": record["weight"] or 1.0
                    })
            
            # Récupérer les relations document-entité (MENTIONS)
            mentions_result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})-[r:MENTIONS]->(e:Entity {memory_id: $memory_id})
                RETURN d.id as doc_id, e.name as entity_name, r.count as count
                """,
                memory_id=memory_id
            )
            
            async for record in mentions_result:
                doc_id = f"doc:{record['doc_id']}"
                entity_name = record["entity_name"]
                if doc_id in node_ids and entity_name in node_ids:
                    edges.append({
                        "from": doc_id,
                        "to": entity_name,
                        "type": "MENTIONS",
                        "label": "mentions",
                        "description": f"Mentioned {record['count']} times",
                        "weight": record["count"] or 1
                    })
            
            return {
                "nodes": nodes,
                "edges": edges,
                "documents": documents  # Liste séparée avec URIs S3
            }
    
    # =========================================================================
    # Export / Import (Backup)
    # =========================================================================
    
    async def export_memory_data(self, memory_id: str, *, max_records=None, max_bytes=None) -> Dict[str, Any]:
        """Compatibility collector over the same concrete streaming queries."""
        bounded = max_records is not None or max_bytes is not None
        if bounded and (type(max_records) is not int or not 1 <= max_records <= 100_000
                        or type(max_bytes) is not int or not 1 <= max_bytes <= 64 * 1024 * 1024):
            raise ValueError('backup_export_capacity')
        exported = dict(documents=[], entities=[], relations=[], mentions=[])
        occurrences, count, size = [], 0, 0
        async for kind, value in self.export_memory_records(memory_id):
            count += 1
            if bounded:
                size += len(json.dumps(value, ensure_ascii=True, allow_nan=False).encode())
                if count > max_records or size > max_bytes:
                    raise ValueError('backup_export_capacity')
            if kind == 'memory': exported['memory'] = value
            elif kind == 'occurrences': occurrences.append(value)
            else: exported[kind].append(value)
        if occurrences or any('extracted_text_json' in d for d in exported['documents']):
            exported.update(temporal_schema_version=1, occurrences=occurrences)
        return {'memory':exported['memory'], **{key:value for key,value in exported.items() if key != 'memory'}}

    async def export_memory_records(self, memory_id):
        """One record at a time; Neo4j driver fetches its ordinary bounded pages."""
        async with self.session() as session:
            # 1. Exporter le nœud Memory
            mem_result = await session.run(
                "MATCH (m:Memory {id: $id}) RETURN m",
                id=memory_id
            )
            mem_record = await mem_result.single()
            if not mem_record:
                raise ValueError(f"Memory '{memory_id}' not found")
            
            memory_props = dict(mem_record["m"])
            # Convertir les types Neo4j en types sérialisables
            for k, v in memory_props.items():
                if hasattr(v, 'to_native'):
                    memory_props[k] = v.to_native().isoformat()
            
            yield "memory", memory_props

            # 2. Exporter les Documents
            docs_result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})
                RETURN d
                ORDER BY d.ingested_at
                """,
                memory_id=memory_id
            )
            async for record in docs_result:
                props = dict(record["d"])
                for k, v in props.items():
                    if hasattr(v, 'to_native'):
                        props[k] = v.to_native().isoformat()
                if "extracted_text_json" in props:
                    try:
                        load_text_record(props["extracted_text_json"], memory_id, props.get("id"))
                    except TemporalOutputError:
                        raise ValueError("retained extracted text record is invalid") from None
                yield "documents", props
            
            # 3. Exporter les Entities
            # #4251: deletions once left their document's id on what they kept.
            # The archive validation refuses such an id, so it is not exported.
            # Neo4j names the absent documents of each record: remembering every
            # exported id here would make memory grow with the space.
            ents_result = await session.run(
                """
                MATCH (e:Entity {memory_id: $memory_id})
                RETURN e, [doc_id IN e.source_docs WHERE NOT EXISTS {
                    MATCH (:Document {memory_id: $memory_id, id: doc_id})
                }] AS absent_docs
                ORDER BY e.name
                """,
                memory_id=memory_id
            )
            async for record in ents_result:
                props = dict(record["e"])
                for k, v in props.items():
                    if hasattr(v, 'to_native'):
                        props[k] = v.to_native().isoformat()
                    elif isinstance(v, list):
                        props[k] = list(v)  # Convertir les listes Neo4j
                if props.get("source_docs"):
                    absent = set(record["absent_docs"])
                    props["source_docs"] = [doc for doc in props["source_docs"] if doc not in absent]
                yield "entities", props
            
            # 4. Exporter les relations RELATED_TO
            rels_result = await session.run(
                """
                MATCH (from:Entity {memory_id: $memory_id})-[r:RELATED_TO]->(to:Entity {memory_id: $memory_id})
                RETURN from.name as from_name, to.name as to_name,
                       r.type as rel_type, r.description as description,
                       r.weight as weight, r.source_doc as source_doc,
                       EXISTS {
                           MATCH (:Document {memory_id: $memory_id, id: r.source_doc})
                       } as source_doc_exists,
                       r.created_at as created_at
                """,
                memory_id=memory_id
            )
            async for record in rels_result:
                rel = {
                    "from_name": record["from_name"],
                    "to_name": record["to_name"],
                    "type": record["rel_type"],
                    "description": record["description"],
                    "weight": record["weight"],
                    "source_doc": record["source_doc"] if record["source_doc_exists"] else None,
                }
                if record["created_at"] and hasattr(record["created_at"], 'to_native'):
                    rel["created_at"] = record["created_at"].to_native().isoformat()
                yield "relations", rel
            
            # 5. Exporter les relations MENTIONS
            ments_result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})-[r:MENTIONS]->(e:Entity {memory_id: $memory_id})
                RETURN d.id as doc_id, e.name as entity_name, r.count as count
                """,
                memory_id=memory_id
            )
            async for record in ments_result:
                yield "mentions", {
                    "doc_id": record["doc_id"],
                    "entity_name": record["entity_name"],
                    "count": record["count"]
                }

            # 6. Occurrences temporelles v1 (T04), liées à leur document.
            # Un enregistrement invalide refuse l'export : jamais de backup
            # présenté comme complet après une perte silencieuse.
            occ_result = await session.run(
                """
                MATCH (d:Document {memory_id: $memory_id})-[:HAS_TEMPORAL_OCCURRENCE]->(o:TemporalOccurrence {memory_id: $memory_id})
                WHERE o.doc_id = d.id
                RETURN o.id as id, o.doc_id as doc_id, o.record_json as record_json
                ORDER BY o.doc_id, o.id
                """,
                memory_id=memory_id
            )
            async for record in occ_result:
                try:
                    row = load_record(record["record_json"], memory_id, record["doc_id"], record["id"])
                except TemporalOutputError:
                    raise ValueError("temporal occurrence record is invalid") from None
                yield "occurrences", row.model_dump(mode="json")


    @_guard_graph_import
    async def import_memory_data(self, data: Dict[str, Any]) -> Dict[str, int]:
        """
        Importe les données d'une mémoire depuis un backup.
        
        Recrée tous les nœuds et relations tels qu'ils étaient.
        La mémoire NE DOIT PAS exister (erreur sinon).
        
        Args:
            data: Dictionnaire issu de export_memory_data()
            
        Returns:
            Compteurs : memory, documents, entities, relations, mentions créés
        """
        memory_props = data["memory"]
        memory_id = memory_props["id"]
        # Export preserves all Memory properties. Validate and explicitly
        # restore the automatic default too, before any import mutation.
        _automatic_ontology_state(memory_props)
        temporal = import_temporal_state(data, memory_id)
        lifecycle = legacy_document_lifecycle(data) if temporal is None else None

        # Vérifier que la mémoire n'existe pas
        existing = await self.get_memory(memory_id)
        if existing:
            raise ValueError(
                f"Memory '{memory_id}' already exists. "
                "Delete it before restoring."
            )
        
        return await self._import_memory_page(data, temporal=temporal, lifecycle=lifecycle, create=True)

    @_guard_graph_import
    async def _import_memory_page(self, data, *, temporal=None, lifecycle=None, create=False):
        """Already validated stream page; only the held backup root calls this.

        Legacy restore above shares these exact mutation queries. The stream
        consumer prevalidates the entire archive before invoking any page.
        """
        memory_props = data['memory']
        memory_id = memory_props['id']
        counters = {
            "memory": 0,
            "documents": 0,
            "entities": 0,
            "relations": 0,
            "mentions": 0
        }
        
        async with self.session() as session:
            if create:
                # 1. Recréer le nœud Memory
                await self._run_consumed(
                    session,
                    """
                    CREATE (m:Memory {
                        id: $id,
                        name: $name,
                        description: $description,
                        ontology: $ontology,
                        ontology_uri: $ontology_uri,
                        ontology_setup_mode: $ontology_setup_mode,
                        ontology_setup_id: $ontology_setup_id,
                        ontology_setup_yaml: $ontology_setup_yaml,
                        automatic_ontology_json: $automatic_ontology_json,
                        namespace: $namespace,
                        owner_token_hash: $owner_token_hash,
                        created_at: datetime($created_at)
                    })
                    """,
                    id=memory_props["id"],
                    name=memory_props.get("name", ""),
                    description=memory_props.get("description"),
                    ontology=memory_props.get("ontology", "default"),
                    ontology_uri=memory_props.get("ontology_uri"),
                    ontology_setup_mode=memory_props.get("ontology_setup_mode"),
                    ontology_setup_id=memory_props.get("ontology_setup_id"),
                    ontology_setup_yaml=memory_props.get("ontology_setup_yaml"),
                    automatic_ontology_json=memory_props.get("automatic_ontology_json"),
                    namespace=memory_props.get("namespace", self._ns(memory_id)),
                    owner_token_hash=memory_props.get("owner_token_hash"),
                    created_at=memory_props.get("created_at", datetime.utcnow().isoformat())
                )
                counters["memory"] = 1
            
            # 2. Recréer les Documents
            from .documentary_notes import readable_notes
            for doc in data.get("documents", []):
                notes = doc.get("documentary_notes")
                if notes is not None and readable_notes(notes) is None:
                    notes = None  # Optional derived data; every read rechecks the retained original.
                await self._run_consumed(
                    session,
                    """
                    CREATE (d:Document {
                        id: $id,
                        memory_id: $memory_id,
                        uri: $uri,
                        filename: $filename,
                        hash: $hash,
                        ingested_at: datetime($ingested_at),
                        metadata_json: $metadata_json,
                        source_path: $source_path,
                        source_modified_at: $source_modified_at,
                        size_bytes: $size_bytes,
                        text_length: $text_length,
                        content_type: $content_type,
                        documentary_notes: $documentary_notes
                    })
                    """,
                    documentary_notes=notes,
                    id=doc["id"],
                    memory_id=memory_id,
                    uri=doc.get("uri", ""),
                    filename=doc.get("filename", ""),
                    hash=doc.get("hash", ""),
                    ingested_at=doc.get("ingested_at", datetime.utcnow().isoformat()),
                    metadata_json=doc.get("metadata_json", "{}"),
                    source_path=self.normalize_source_path(doc.get("source_path")),
                    source_modified_at=doc.get("source_modified_at", ""),
                    size_bytes=doc.get("size_bytes", 0),
                    text_length=doc.get("text_length", 0),
                    content_type=doc.get("content_type", "")
                )
                counters["documents"] += 1
            
            # 3. Recréer les Entities
            for entity in data.get("entities", []):
                await self._run_consumed(
                    session,
                    """
                    CREATE (e:Entity {
                        name: $name,
                        memory_id: $memory_id,
                        type: $type,
                        description: $description,
                        source_docs: $source_docs,
                        mention_count: $mention_count,
                        created_at: datetime($created_at),
                        updated_at: datetime($updated_at)
                    })
                    """,
                    name=entity["name"],
                    memory_id=memory_id,
                    type=entity.get("type", "Other"),
                    description=entity.get("description"),
                    source_docs=entity.get("source_docs", []),
                    mention_count=entity.get("mention_count", 1),
                    created_at=entity.get("created_at", datetime.utcnow().isoformat()),
                    updated_at=entity.get("updated_at", datetime.utcnow().isoformat())
                )
                counters["entities"] += 1
            
            # 4. Recréer les relations RELATED_TO
            for rel in data.get("relations", []):
                await self._run_consumed(
                    session,
                    """
                    MATCH (from:Entity {name: $from_name, memory_id: $memory_id})
                    MATCH (to:Entity {name: $to_name, memory_id: $memory_id})
                    CREATE (from)-[r:RELATED_TO {
                        type: $rel_type,
                        description: $description,
                        weight: $weight,
                        source_doc: $source_doc,
                        created_at: CASE WHEN $created_at IS NULL THEN null ELSE datetime($created_at) END
                    }]->(to)
                    """,
                    from_name=rel["from_name"],
                    to_name=rel["to_name"],
                    memory_id=memory_id,
                    rel_type=rel.get("type", "RELATED_TO"),
                    description=rel.get("description"),
                    weight=rel.get("weight", 1.0),
                    source_doc=rel.get("source_doc"),
                    created_at=rel.get("created_at"),
                )
                counters["relations"] += 1
            
            # 5. Recréer les relations MENTIONS
            for mention in data.get("mentions", []):
                await self._run_consumed(
                    session,
                    """
                    MATCH (d:Document {id: $doc_id, memory_id: $memory_id})
                    MATCH (e:Entity {name: $entity_name, memory_id: $memory_id})
                    CREATE (d)-[r:MENTIONS {count: $count}]->(e)
                    """,
                    doc_id=mention["doc_id"],
                    entity_name=mention["entity_name"],
                    memory_id=memory_id,
                    count=mention.get("count", 1)
                )
                counters["mentions"] += 1

            # 6a. Legacy format (backup 1.0) still carries each Document's
            # lifecycle; restore it too, without retained text or occurrences.
            if lifecycle:
                await self._run_consumed(
                    session,
                    """
                    UNWIND $lifecycle AS state
                    MATCH (d:Document {id: state.id, memory_id: $memory_id})
                    SET d.ingestion_status = state.ingestion_status,
                        d.chunk_count = state.chunk_count,
                        d.last_ingest_job_id = state.last_ingest_job_id
                    """,
                    lifecycle=lifecycle,
                    memory_id=memory_id,
                )

            # 6. Format temporel (backup 1.1) : état de publication des
            # documents, qui borne la visibilité, puis occurrences liées.
            if temporal is not None:
                occurrence_rows, document_states = temporal
                await self._run_consumed(
                    session,
                    """
                    UNWIND $states AS state
                    MATCH (d:Document {id: state.id, memory_id: $memory_id})
                    SET d.ingestion_status = state.ingestion_status,
                        d.chunk_count = state.chunk_count,
                        d.last_ingest_job_id = state.last_ingest_job_id,
                        d.extracted_text_json = state.extracted_text_json
                    """,
                    states=document_states,
                    memory_id=memory_id,
                )
                result = await session.run(
                    """
                    UNWIND $rows AS row
                    MATCH (d:Document {id: row.doc_id, memory_id: $memory_id})
                    CREATE (o:TemporalOccurrence {
                        memory_id: $memory_id,
                        id: row.id,
                        doc_id: row.doc_id,
                        from_entity: row.from_entity,
                        type: row.type,
                        to_entity: row.to_entity,
                        temporal_schema_version: 1,
                        record_json: row.record_json
                    })
                    CREATE (d)-[:HAS_TEMPORAL_OCCURRENCE]->(o)
                    RETURN count(o) AS created
                    """,
                    rows=occurrence_rows,
                    memory_id=memory_id,
                )
                record = await result.single()
                if record is None or record["created"] != len(occurrence_rows):
                    raise RuntimeError("temporal occurrence import is incomplete")
                counters["occurrences"] = len(occurrence_rows)

        print(f"📥 [Graph Import] {memory_id}: {counters}", file=sys.stderr)
        return counters
    
    # =========================================================================
    # Statistiques
    # =========================================================================
    
    async def count_archived_captures(self, memory_id: str) -> Optional[int]:
        """Count compaction groups represented by successfully indexed archive entries.

        Return unknown if any successful entry cannot be assigned to a canonical
        capture. Do not mix legacy ungroupable entries with a verified count.
        """
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (m:Memory {id: $memory_id})
                OPTIONAL MATCH (d:Document {memory_id: $memory_id, ingestion_status: 'succeeded'})
                WITH m, d, CASE WHEN d.source_path =~ $archive_path
                    THEN split(d.source_path, '/')[2..4] END AS capture
                RETURN CASE WHEN count(d) = count(capture)
                    THEN count(DISTINCT capture) END AS capture_count
                """,
                memory_id=memory_id,
                archive_path=r"^\.hivemind/mid-archive/[^/]+/[^/]+/bank/.+$",
            )
            row = await result.single()
            return row['capture_count'] if row is not None else None

    async def get_memory_stats(self, memory_id: str) -> MemoryStats:
        """Récupère les statistiques d'une mémoire."""
        async with self.session() as session:
            result = await session.run(
                """
                MATCH (m:Memory {id: $memory_id})
                OPTIONAL MATCH (d:Document {memory_id: $memory_id})
                WITH m, count(DISTINCT d) as doc_count
                OPTIONAL MATCH (e:Entity {memory_id: $memory_id})
                WITH m, doc_count, count(DISTINCT e) as entity_count
                OPTIONAL MATCH (:Entity {memory_id: $memory_id})-[r:RELATED_TO]-()
                RETURN doc_count, entity_count, count(DISTINCT r) as rel_count
                """,
                memory_id=memory_id
            )
            
            record = await result.single()
            
            if not record:
                return MemoryStats(memory_id=memory_id)
            
            # Top entités
            top_result = await session.run(
                """
                MATCH (e:Entity {memory_id: $memory_id})
                RETURN e.name as name, e.type as type, e.mention_count as mentions
                ORDER BY e.mention_count DESC
                LIMIT 10
                """,
                memory_id=memory_id
            )
            
            top_entities = []
            async for r in top_result:
                top_entities.append({
                    "name": r["name"],
                    "type": r["type"],
                    "mentions": r["mentions"]
                })

            # Distribution complète de tous les types d'entités (sans limite)
            types_result = await session.run(
                """
                MATCH (e:Entity {memory_id: $memory_id})
                RETURN coalesce(e.type, 'Other') as type, count(e) as count
                """,
                memory_id=memory_id
            )
            entity_types: Dict[str, int] = {}
            async for r in types_result:
                t_name = str(r["type"] or "Other")
                entity_types[t_name] = entity_types.get(t_name, 0) + int(r["count"])
            
            return MemoryStats(
                memory_id=memory_id,
                document_count=record["doc_count"],
                entity_count=record["entity_count"],
                relation_count=record["rel_count"],
                entity_types=entity_types,
                top_entities=top_entities
            )


# Singleton pour usage global
_graph_service: Optional[GraphService] = None


def get_graph_service() -> GraphService:
    """Retourne l'instance singleton du GraphService."""
    global _graph_service
    if _graph_service is None:
        _graph_service = GraphService()
    return _graph_service
