# -*- coding: utf-8 -*-
"""
BackupService - Orchestrateur de backup/restore pour les mémoires.

Coordonne l'export/import des 3 couches de données :
- Neo4j (graphe : Memory, Document, Entity, relations)
- Qdrant (vecteurs : embeddings + payloads des chunks)
- S3 (documents originaux : PDF, DOCX, etc.)

Format de backup sur S3 :
    _backups/{memory_id}/{timestamp}/
    ├── manifest.json          # Métadonnées, version, checksums, stats
    ├── graph_data.json        # Export complet Neo4j (nœuds + relations)
    ├── qdrant_vectors.jsonl   # Points Qdrant (embedding + payload), 1 par ligne
    └── document_keys.json     # Références S3 des documents originaux

Politique de rétention : configurable via BACKUP_RETENTION_COUNT (.env)
"""

import gzip
import io
import json
import sys
import tarfile
import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Optional, List, Dict, Any

from ..config import get_settings
from .egress import redact_proxy_errors_async
from .validators import validate_filename, validate_graph_document_references
from .chunk_annotation import ANNOTATION_KEYS, verify_against_texts, verify_origins
from .storage import OriginalChecksumMismatch
from .temporal import TemporalOutputError, annotation_origin_for, import_temporal_state, load_text_record


def _text_records(graph_data: dict, memory_id: str) -> dict:
    """doc_id -> validated retained-text record (T04b); refuses bad records."""
    records = {}
    for doc in graph_data.get("documents", []):
        record = load_text_record(doc.get("extracted_text_json"), memory_id, doc.get("id"))
        if record is not None:
            records[doc["id"]] = record
    return records


def _document_filenames(graph_data: dict) -> dict:
    """doc_id -> file name of its document record: the parse mode reindex uses."""
    return {doc.get("id"): doc.get("filename") for doc in graph_data.get("documents", [])
            if type(doc) is dict}


def _annotated_payloads(points) -> list:
    """Payloads of restored vector points that carry a temporal annotation."""
    return [p["payload"] for p in points if type(p) is dict and type(p.get("payload")) is dict
            and any(key in p["payload"] for key in ANNOTATION_KEYS)]


def _annotated_by_document(points) -> dict:
    """Annotated payloads grouped by document, built once for the whole restore."""
    grouped = {}
    for payload in _annotated_payloads(points):
        grouped.setdefault(payload.get("doc_id"), []).append(payload)
    return grouped


def _verify_origins(points, records: dict) -> None:
    """A restored passage's origin is the one its document's record implies (#999)."""
    try:
        verify_origins(_annotated_payloads(points),
                       {doc_id: annotation_origin_for(record) for doc_id, record in records.items()})
    except TemporalOutputError:
        raise ValueError("Backup passage annotation origin does not match its document") from None


def _verify_annotations(memory_id: str, payloads, texts: dict, filenames: dict) -> None:
    try:
        verify_against_texts(memory_id, payloads, texts, filenames=filenames)
    except TemporalOutputError:
        raise ValueError("Backup passage annotation does not match its retained text") from None


# Version du format de backup (pour compatibilité future)
BACKUP_FORMAT_VERSION = "1.0"
# Occurrence-bearing graph exports (LONG temporal contract v1, T04). Written
# only when the memory holds occurrence records, so other backups stay 1.0;
# 1.6.2 importers refuse it through their exact version check.
TEMPORAL_BACKUP_FORMAT_VERSION = "1.1"


# Archive envelope only. Stored backups and light downloads keep 1.0/1.1.
FULL_ARCHIVE_FORMAT_VERSION = "1.2"


def _check_backup_format(manifest, graph_data=None, *, archive=False) -> None:
    """Refuse an unknown format or an undeclared temporal extension."""
    versions = (BACKUP_FORMAT_VERSION, TEMPORAL_BACKUP_FORMAT_VERSION)
    if archive:
        versions += (FULL_ARCHIVE_FORMAT_VERSION,)
    version = manifest.get("version") if type(manifest) is dict else None
    if version not in versions:
        raise ValueError(f"Incompatible backup version: {version} (expected: {' or '.join(versions)})")
    declared = manifest.get("temporal_schema_version")
    temporal_declared = type(declared) is int and declared == 1
    temporal = version == TEMPORAL_BACKUP_FORMAT_VERSION or (
        version == FULL_ARCHIVE_FORMAT_VERSION and temporal_declared
    )
    if temporal != temporal_declared or (
        not temporal and "temporal_schema_version" in manifest
    ):
        raise ValueError("Backup temporal schema declaration is invalid")
    if graph_data is None:
        return
    graph_version = graph_data.get("temporal_schema_version") if type(graph_data) is dict else None
    if temporal:
        if (type(graph_version) is not int or graph_version != 1
                or type(graph_data.get("occurrences")) is not list):
            raise ValueError("Backup temporal schema declaration is invalid")
    elif "temporal_schema_version" in graph_data or "occurrences" in graph_data or any(
        type(d) is dict and "extracted_text_json" in d for d in graph_data.get("documents") or []
    ):
        raise ValueError("Backup temporal schema declaration is invalid")

# Taille max d'une archive tar.gz en bytes (100 MB)
MAX_ARCHIVE_SIZE_BYTES = 100 * 1024 * 1024
MAX_ARCHIVE_EXPANDED_SIZE_BYTES = 512 * 1024 * 1024
MAX_ARCHIVE_MEMBER_SIZE_BYTES = 128 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 10_000
MAX_ARCHIVE_METADATA_SIZE_BYTES = 1024 * 1024
MAX_ARCHIVE_MANIFEST_SIZE_BYTES = 1024 * 1024
MAX_ARCHIVE_JSON_SIZE_BYTES = 64 * 1024 * 1024


class _BoundedArchiveInfo(tarfile.TarInfo):
    def _proc_member(self, archive):
        # tarfile consumes PAX/GNU extension bodies before returning a member.
        # Check their headers here, then leave format parsing to the stdlib.
        archive._restore_header_count = getattr(archive, "_restore_header_count", 0) + 1
        if archive._restore_header_count > MAX_ARCHIVE_MEMBERS:
            raise ValueError("Archive member count exceeds limit")
        if self.size < 0 or self.size > MAX_ARCHIVE_MEMBER_SIZE_BYTES:
            raise ValueError("Archive member size exceeds limit")
        if self.type in (tarfile.XGLTYPE, tarfile.GNUTYPE_SPARSE):
            # Global PAX dictionaries are copied to every member. Native
            # exports use local PAX headers and never generate sparse files.
            raise ValueError("Unsupported global PAX or sparse member")
        if self.type in (
            tarfile.XHDTYPE, tarfile.SOLARIS_XHDTYPE,
            tarfile.GNUTYPE_LONGNAME, tarfile.GNUTYPE_LONGLINK,
        ) and self.size > MAX_ARCHIVE_METADATA_SIZE_BYTES:
            raise ValueError("Archive metadata size exceeds limit")
        return super()._proc_member(archive)

    def _proc_gnusparse_00(self, *args):
        # Sparse maps can allocate outside the ordinary header processing.
        raise ValueError("Unsupported sparse member")

    _proc_gnusparse_01 = _proc_gnusparse_00
    _proc_gnusparse_10 = _proc_gnusparse_00


def _is_archive_document(name: str) -> bool:
    return name.startswith("documents/") or "/documents/" in name


def _archive_member_limit(name: str) -> int:
    if _is_archive_document(name):
        return MAX_ARCHIVE_MEMBER_SIZE_BYTES
    filename = name.rsplit("/", 1)[-1]
    if filename == "manifest.json":
        return min(MAX_ARCHIVE_MEMBER_SIZE_BYTES, MAX_ARCHIVE_MANIFEST_SIZE_BYTES)
    if filename in {"graph_data.json", "document_keys.json", "qdrant_vectors.jsonl"}:
        return min(MAX_ARCHIVE_MEMBER_SIZE_BYTES, MAX_ARCHIVE_JSON_SIZE_BYTES)
    return MAX_ARCHIVE_MEMBER_SIZE_BYTES


def _open_bounded_archive(archive_bytes: bytes) -> tarfile.TarFile:
    """Preflight the entire archive before JSON parsing or backend access."""
    if not isinstance(archive_bytes, bytes):
        raise ValueError("archive_bytes must be bytes")
    if len(archive_bytes) > MAX_ARCHIVE_SIZE_BYTES:
        raise ValueError("Archive is too large")

    expanded = io.BytesIO()
    with gzip.GzipFile(fileobj=io.BytesIO(archive_bytes)) as compressed:
        while True:
            remaining = MAX_ARCHIVE_EXPANDED_SIZE_BYTES - expanded.tell()
            block = compressed.read(min(64 * 1024, remaining + 1))
            if not block:
                break
            if expanded.tell() + len(block) > MAX_ARCHIVE_EXPANDED_SIZE_BYTES:
                raise ValueError("Archive decompressed size exceeds limit")
            expanded.write(block)
    expanded.seek(0)
    archive = tarfile.open(fileobj=expanded, mode="r:", tarinfo=_BoundedArchiveInfo)
    try:
        names = set()
        for member in archive:
            if not (member.isfile() or member.isdir()):
                raise ValueError("Unsupported archive member type")
            if member.name in names:
                raise ValueError("Duplicate archive member name")
            names.add(member.name)
            # PAX can override the header's size before extraction.
            if member.size < 0 or member.size > _archive_member_limit(member.name):
                raise ValueError("Archive member size exceeds limit")
        return archive
    except Exception:
        archive.close()
        raise


def _read_archive_member(archive: tarfile.TarFile, name: str) -> bytes:
    member_file = archive.extractfile(name)
    if member_file is None:
        raise ValueError(f"Unable to read '{name}' from the archive")
    limit = _archive_member_limit(name)
    with member_file:
        content = member_file.read(limit + 1)
    if len(content) > limit:
        raise ValueError("Archive member size exceeds limit")
    return content


@dataclass(frozen=True)
class _ArchiveOriginal:
    filename: str
    digest: str | None
    size: int | None

    def verify(self, content: bytes) -> None:
        if hashlib.sha256(content).hexdigest() != self.digest:
            raise OriginalChecksumMismatch("Archive original does not match its recorded digest")
        if self.size is not None and len(content) != self.size:
            raise ValueError("Archive original does not match its recorded size")


def _archive_filename(filename: str) -> str:
    if type(filename) is not str or validate_filename(filename) != filename:
        raise ValueError("Invalid archive document filename")
    return filename


def _original_member_name(key: str) -> str:
    # Encode the authorized, backend-neutral key into one portable tar component.
    return f"documents/{hashlib.sha256(key.encode('utf-8')).hexdigest()}"


def _read_document_index(manifest: dict, content: bytes | None, *, required=False):
    checksums = manifest.get("checksums", {})
    if type(checksums) is not dict:
        raise ValueError("Invalid backup checksums")
    if required or "document_keys" in checksums:
        if content is None or hashlib.sha256(content).hexdigest() != checksums.get("document_keys"):
            raise ValueError("Invalid document keys checksum")
    if content is None:
        return None
    document_keys = json.loads(content)
    if type(document_keys) is not list:
        raise ValueError("Invalid document_keys.json")
    return document_keys


def _archive_manifest_path(archive: tarfile.TarFile) -> str:
    paths = [
        member.name for member in archive.getmembers()
        if member.isfile() and not _is_archive_document(member.name)
        and member.name.rsplit("/", 1)[-1] == "manifest.json"
    ]
    if not paths:
        raise ValueError("manifest.json not found in the archive")
    if len(paths) != 1:
        raise ValueError("Archive must have exactly one manifest.json")
    return paths[0]


# Regex pour valider les composants d'un backup_id (pas de path traversal)
import re
_SAFE_ID_RE = re.compile(r'^[A-Za-z0-9_-]+$')


class BackupService:
    """
    Service de backup et restauration des mémoires.
    
    Utilise les services existants (GraphService, VectorStoreService,
    StorageService) pour exporter et importer les données.
    """
    
    def __init__(self, graph_service, vector_store, storage_service):
        """
        Args:
            graph_service: Instance de GraphService
            vector_store: Instance de VectorStoreService
            storage_service: Instance de StorageService
        """
        self._graph = graph_service
        self._vectors = vector_store
        self._storage = storage_service
        self._settings = get_settings()
        self._prefix = self._settings.s3_backup_prefix
        self._retention = self._settings.backup_retention_count
    
    @staticmethod
    def _validate_backup_id(backup_id: str) -> tuple:
        """
        Valide et décompose un backup_id en (memory_id, timestamp).
        
        Sécurité : empêche l'injection de path traversal (../, /, etc.)
        dans le backup_id qui est utilisé pour construire des clés S3.
        
        Raises:
            ValueError si le format est invalide ou contient des caractères dangereux
        """
        if not backup_id or not isinstance(backup_id, str):
            raise ValueError("backup_id is required")
        
        parts = backup_id.split("/", 1)
        if len(parts) != 2:
            raise ValueError(
                f"Invalid backup_id: '{backup_id}'. "
                "Expected format: 'MEMORY_ID/TIMESTAMP'"
            )
        
        memory_id, timestamp = parts
        
        # Valider chaque composant (alphanumérique + tirets + underscores uniquement)
        if not _SAFE_ID_RE.fullmatch(memory_id):
            raise ValueError(
                f"Invalid memory_id in backup_id: '{memory_id}'. "
                "Allowed characters: A-Z, a-z, 0-9, -, _"
            )
        if not _SAFE_ID_RE.fullmatch(timestamp):
            raise ValueError(
                f"Invalid timestamp in backup_id: '{timestamp}'. "
                "Allowed characters: A-Z, a-z, 0-9, -, _"
            )
        
        return memory_id, timestamp
    
    def _backup_s3_prefix(self, memory_id: str, timestamp: str) -> str:
        """Construit le préfixe S3 pour un backup."""
        return f"{self._prefix}/{memory_id}/{timestamp}"

    def _validate_document_keys(self, memory_id: str, documents: list) -> None:
        """Refuse untrusted and persisted document-key copies before any I/O."""
        if type(documents) is not list:
            raise ValueError("Invalid document_keys.json")
        for document in documents:
            if type(document) is not dict:
                raise ValueError("Invalid document_keys.json")
            try:
                key = self._storage.document_key(memory_id, document.get("key"))
                uri = document.get("uri")
                if uri is not None and uri != "":
                    if self._storage.document_key(memory_id, uri) != key:
                        raise ValueError("Document key and URI disagree")
            except ValueError:
                raise ValueError("Invalid document_keys.json") from None
    
    def _archive_originals(self, memory_id, graph_data, document_keys):
        """Bind each stored original to graph metadata before document I/O."""
        entries = {}
        if document_keys is not None:
            self._validate_document_keys(memory_id, document_keys)
            for entry in document_keys:
                doc_id = entry.get("doc_id")
                if type(doc_id) is not str or not doc_id or doc_id in entries:
                    raise ValueError("Invalid document_keys.json")
                entries[doc_id] = entry

        originals = {}
        doc_ids = set()
        for doc in graph_data.get("documents", []):
            doc_id = doc.get("id")
            if type(doc_id) is not str or not doc_id or doc_id in doc_ids:
                raise ValueError("Invalid archive document identity")
            doc_ids.add(doc_id)
            filename = doc.get("filename")
            if not doc.get("uri"):
                if filename not in (None, ""):
                    _archive_filename(filename)
                continue

            filename = _archive_filename(filename)
            key = self._storage.document_key(memory_id, doc["uri"])
            digest, size = doc.get("hash"), doc.get("size_bytes")
            if size is not None and (type(size) is not int or size < 0):
                raise ValueError("Invalid archive document size")
            if document_keys is not None:
                entry = entries.pop(doc_id, None)
                if entry is None or entry.get("key") != key or entry.get("filename") != filename:
                    raise ValueError("Document keys do not match archive graph references")
                recorded_size = entry.get("size_bytes")
                if (
                    entry.get("hash") != digest
                    or type(recorded_size) is not int
                    or recorded_size != (0 if size is None else size)
                ):
                    raise ValueError("Document keys do not match archive graph integrity metadata")

            original = _ArchiveOriginal(filename, digest, size)
            if key in originals and originals[key] != original:
                raise ValueError("Conflicting metadata for one archive original")
            originals[key] = original
        if entries:
            raise ValueError("Document keys do not match archive graph references")
        return originals

    @staticmethod
    def _preflight_originals(tar, archive_dir, originals, *, full, indexed):
        members = [
            member.name for member in tar.getmembers()
            if member.isfile() and _is_archive_document(member.name)
        ]
        if not full and not members:
            return []
        if not indexed:
            raise ValueError("Original documents require document_keys.json")

        destinations = {}
        for key, original in originals.items():
            relative = _original_member_name(key) if full else f"documents/{original.filename}"
            name = f"{archive_dir}{relative}"
            if name in destinations:
                raise ValueError("Ambiguous archive document member")
            destinations[name] = key

        if full and set(members) != destinations.keys():
            raise ValueError("Full archive does not contain the expected originals")
        uploads = []
        for name in members:
            key = destinations.get(name)
            if key is None:
                raise ValueError("Unexpected archive document member")
            originals[key].verify(_read_archive_member(tar, name))
            uploads.append((name, key))
        return uploads

    # =========================================================================
    # Backup
    # =========================================================================
    
    async def create_backup(
        self,
        memory_id: str,
        description: Optional[str] = None,
        progress_callback=None
    ) -> Dict[str, Any]:
        """
        Crée un backup complet d'une mémoire sur S3.
        
        Exporte :
        1. Données Neo4j (graphe complet) → graph_data.json
        2. Vecteurs Qdrant (embeddings + payloads) → qdrant_vectors.jsonl
        3. Références documents S3 → document_keys.json
        4. Manifest avec checksums et statistiques → manifest.json
        
        Applique ensuite la politique de rétention si configurée.
        
        Args:
            memory_id: ID de la mémoire à sauvegarder
            description: Description optionnelle du backup
            progress_callback: Callback async(msg: str) pour signaler la progression
            
        Returns:
            Dict avec backup_id, stats, manifest
        """
        import time as _time
        _t0 = _time.monotonic()
        
        async def _log(msg):
            print(f"💾 [Backup] {msg}", file=sys.stderr)
            sys.stderr.flush()
            if progress_callback:
                try:
                    await progress_callback(msg)
                except Exception:
                    pass
        
        backup_id, backup_prefix, manifest, files_to_upload = await self.export_backup_files(
            memory_id, description, _log, _t0)
        
        # === 5. Upload sur S3 ===
        await _log("📤 Uploading to S3...")
        
        for filename, content, content_type in files_to_upload:
            key = f"{backup_prefix}/{filename}"
            await self._storage._dispatch(self._storage._client.put_object,
                Bucket=self._storage._bucket,
                Key=key,
                Body=content,
                ContentType=content_type,
                Metadata={
                    "backup-id": backup_id,
                    "memory-id": memory_id,
                }
            )
            await _log(f"  📁 {filename} ({self._human_size(len(content))})")
        
        # === 6. Politique de rétention ===
        deleted_backups = []
        if self._retention > 0:
            deleted_backups = await self._apply_retention(memory_id)
            if deleted_backups:
                await _log(f"🧹 Retention: deleted {len(deleted_backups)} old backup(s)")
        
        total_elapsed = round(_time.monotonic() - _t0, 1)
        await _log(f"🏁 Backup completed in {total_elapsed}s: {backup_id}")
        
        return {
            "status": "ok",
            "backup_id": backup_id,
            "memory_id": memory_id,
            "s3_prefix": backup_prefix,
            "created_at": manifest["created_at"],
            "stats": manifest["stats"],
            "elapsed_seconds": total_elapsed,
            "retention_deleted": len(deleted_backups),
        }
    
    async def export_backup_files(self, memory_id, description=None, _log=None, _t0=None):
        """Read-only export of one memory as the backup format 1.0/1.1 files.

        Shared by ``create_backup`` (which then uploads them) and the upgrade
        exporter (#1422), which streams them without any S3 or database write.
        Returns ``(backup_id, backup_prefix, manifest, files)``.
        """
        import time as _time
        if _t0 is None:
            _t0 = _time.monotonic()
        if _log is None:
            async def _log(msg):
                return None
        # Vérifier que la mémoire existe
        memory = await self._graph.get_memory(memory_id)
        if not memory:
            raise ValueError(f"Memory '{memory_id}' not found")
        
        timestamp = datetime.utcnow().strftime("%Y-%m-%dT%H-%M-%S")
        backup_prefix = self._backup_s3_prefix(memory_id, timestamp)
        backup_id = f"{memory_id}/{timestamp}"
        
        await _log(f"Starting backup: {backup_id}")
        
        # === 1. Export Neo4j ===
        await _log("📊 Exporting Neo4j graph...")
        graph_data = await self._graph.export_memory_data(memory_id)
        validate_graph_document_references(graph_data, memory_id, self._storage.references)
        graph_json = json.dumps(graph_data, ensure_ascii=False, indent=2)
        graph_hash = hashlib.sha256(graph_json.encode()).hexdigest()
        
        graph_stats = {
            "documents": len(graph_data.get("documents", [])),
            "entities": len(graph_data.get("entities", [])),
            "relations": len(graph_data.get("relations", [])),
            "mentions": len(graph_data.get("mentions", []))
        }
        await _log(f"✅ Graph: {graph_stats['entities']} entities, "
                    f"{graph_stats['relations']} relations, "
                    f"{graph_stats['documents']} docs")
        
        # === 2. Export Qdrant ===
        await _log("🔢 Exporting Qdrant vectors...")
        qdrant_export = await self._vectors.export_collection(memory_id)
        if (
            type(qdrant_export) is not dict
            or type(qdrant_export.get("identity")) is not dict
            or type(qdrant_export.get("points")) is not list
        ):
            raise RuntimeError("Invalid Qdrant export")
        qdrant_identity = qdrant_export["identity"]
        qdrant_points = qdrant_export["points"]
        
        # Format JSONL (une ligne JSON par point, économise de la mémoire)
        qdrant_lines = []
        for point in qdrant_points:
            qdrant_lines.append(json.dumps(point, ensure_ascii=False))
        qdrant_jsonl = "\n".join(qdrant_lines)
        qdrant_hash = hashlib.sha256(qdrant_jsonl.encode()).hexdigest()
        
        await _log(f"✅ Qdrant: exported {len(qdrant_points)} vectors")
        
        # === 3. Références documents S3 ===
        await _log("📄 Collecting S3 document references...")
        document_keys = []
        for doc in graph_data.get("documents", []):
            uri = doc.get("uri", "")
            if uri:
                key = self._storage.document_key(memory_id, uri)
                document_keys.append({
                    "doc_id": doc.get("id"),
                    "filename": doc.get("filename"),
                    "uri": uri,
                    "key": key,
                    "hash": doc.get("hash"),
                    "size_bytes": doc.get("size_bytes", 0)
                })
        
        doc_keys_json = json.dumps(document_keys, ensure_ascii=False, indent=2)
        doc_keys_hash = hashlib.sha256(doc_keys_json.encode()).hexdigest()
        
        total_doc_size = sum(d.get("size_bytes", 0) for d in document_keys)
        await _log(f"✅ Documents: {len(document_keys)} references "
                    f"({self._human_size(total_doc_size)})")
        
        # === 4. Construire le manifest ===
        elapsed = round(_time.monotonic() - _t0, 1)
        temporal = "occurrences" in graph_data
        manifest = {
            "version": TEMPORAL_BACKUP_FORMAT_VERSION if temporal else BACKUP_FORMAT_VERSION,
            "backup_id": backup_id,
            "memory_id": memory_id,
            "memory_name": memory.name,
            "memory_ontology": memory.ontology,
            "qdrant_identity": qdrant_identity,
            "description": description,
            "created_at": datetime.utcnow().isoformat() + "Z",
            "elapsed_seconds": elapsed,
            "stats": {
                **graph_stats,
                "qdrant_vectors": len(qdrant_points),
                "document_files": len(document_keys),
                "total_document_size_bytes": total_doc_size,
            },
            "checksums": {
                "graph_data": graph_hash,
                "qdrant_vectors": qdrant_hash,
                "document_keys": doc_keys_hash,
            },
            "files": [
                "manifest.json",
                "graph_data.json",
                "qdrant_vectors.jsonl",
                "document_keys.json",
            ]
        }
        if temporal:
            manifest["temporal_schema_version"] = 1
            manifest["stats"]["occurrences"] = len(graph_data["occurrences"])
        manifest_json = json.dumps(manifest, ensure_ascii=False, indent=2)
        files_to_upload = [
            ("manifest.json", manifest_json.encode("utf-8"), "application/json"),
            ("graph_data.json", graph_json.encode("utf-8"), "application/json"),
            ("qdrant_vectors.jsonl", qdrant_jsonl.encode("utf-8"), "application/x-ndjson"),
            ("document_keys.json", doc_keys_json.encode("utf-8"), "application/json"),
        ]
        return backup_id, backup_prefix, manifest, files_to_upload

    # =========================================================================
    # List backups
    # =========================================================================
    
    async def list_backups(self, memory_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """
        Liste les backups disponibles sur S3.
        
        Args:
            memory_id: Si fourni, liste uniquement les backups de cette mémoire.
                       Sinon, liste tous les backups.
            
        Returns:
            Liste de manifests (triés par date décroissante)
        """
        prefix = f"{self._prefix}/"
        if memory_id:
            prefix = f"{self._prefix}/{memory_id}/"
        
        # Lister tous les objets sous le préfixe
        all_objects = await self._storage.list_all_objects(prefix=prefix)
        
        # Trouver les manifest.json
        manifests = []
        for obj in all_objects:
            if obj["key"].endswith("/manifest.json"):
                try:
                    # Télécharger et parser le manifest
                    content = await self._storage._dispatch(
                        self._storage._read_object, self._storage._client, obj["key"]
                    )
                    manifest = json.loads(content.decode("utf-8"))
                    manifest["s3_key"] = obj["key"]
                    manifest["s3_size"] = obj["size"]
                    manifests.append(manifest)
                except Exception as e:
                    print(f"⚠️ [Backup] Error reading manifest {obj['key']}: {e}",
                          file=sys.stderr)
        
        # Trier par date décroissante
        manifests.sort(key=lambda m: m.get("created_at", ""), reverse=True)
        
        return manifests
    
    # =========================================================================
    # Restore
    # =========================================================================
    
    async def restore_backup(
        self,
        backup_id: str,
        progress_callback=None
    ) -> Dict[str, Any]:
        """Exclude document cleanup while stored references are restored."""
        memory_id, _timestamp = self._validate_backup_id(backup_id)
        from .validators import validate_memory_id

        validate_memory_id(memory_id)

        from .maintenance import get_maintenance_coordinator

        async with get_maintenance_coordinator().maintenance(memory_id, reuse_current=True):
            return await self._restore_backup_unlocked(
                backup_id,
                progress_callback=progress_callback,
            )

    async def _restore_backup_unlocked(
        self,
        backup_id: str,
        progress_callback=None
    ) -> Dict[str, Any]:
        """
        Restaure une mémoire depuis un backup S3.
        
        La mémoire NE DOIT PAS exister (erreur sinon).
        Recrée le graphe Neo4j + les vecteurs Qdrant tels qu'ils étaient.
        Les documents S3 ne sont pas copiés (ils sont déjà en place).
        
        Args:
            backup_id: ID du backup (format: "{memory_id}/{timestamp}")
            progress_callback: Callback async(msg: str) pour signaler la progression
            
        Returns:
            Dict avec compteurs de restauration
        """
        import time as _time
        _t0 = _time.monotonic()
        
        async def _log(msg):
            print(f"📥 [Restore] {msg}", file=sys.stderr)
            sys.stderr.flush()
            if progress_callback:
                try:
                    await progress_callback(msg)
                except Exception:
                    pass
        
        # Valider le backup_id (anti path-traversal)
        memory_id, timestamp = self._validate_backup_id(backup_id)
        
        await _log(f"Starting restore: {backup_id}")
        backup_prefix = self._backup_s3_prefix(memory_id, timestamp)
        
        # === 1. Télécharger et vérifier le manifest ===
        await _log("📋 Reading manifest...")
        manifest = await self._download_json(f"{backup_prefix}/manifest.json")
        
        _check_backup_format(manifest)
        if manifest.get("memory_id") != memory_id:
            raise ValueError("Backup manifest memory namespace mismatch")
        
        await _log(f"✅ Manifest OK: {manifest.get('memory_name', '?')} "
                    f"({manifest['stats']['entities']} entities, "
                    f"{manifest['stats']['qdrant_vectors']} vectors)")
        
        # === 2. Télécharger les données du graphe ===
        await _log("📊 Loading graph data...")
        graph_data = await self._download_json(f"{backup_prefix}/graph_data.json")
        
        # Vérifier le checksum
        graph_json = json.dumps(graph_data, ensure_ascii=False, indent=2)
        actual_hash = hashlib.sha256(graph_json.encode()).hexdigest()
        expected_hash = manifest.get("checksums", {}).get("graph_data")
        if expected_hash and actual_hash != expected_hash:
            raise ValueError(
                f"Invalid graph checksum. Expected: {expected_hash[:16]}..., "
                f"received: {actual_hash[:16]}.... The backup may be corrupt."
            )
        
        await _log("✅ Graph data verified (checksum OK)")

        _check_backup_format(manifest, graph_data)
        import_temporal_state(graph_data, memory_id)
        validate_graph_document_references(graph_data, memory_id, self._storage.references)
        doc_keys = await self._download_json(f"{backup_prefix}/document_keys.json")
        self._validate_document_keys(memory_id, doc_keys)
        
        # === 3. Télécharger les vecteurs Qdrant ===
        await _log("🔢 Loading Qdrant vectors...")
        qdrant_jsonl = await self._download_text(f"{backup_prefix}/qdrant_vectors.jsonl")
        
        qdrant_points = []
        if qdrant_jsonl.strip():
            for line in qdrant_jsonl.strip().split("\n"):
                if line.strip():
                    qdrant_points.append(json.loads(line))
        
        # Vérifier le checksum
        actual_hash = hashlib.sha256(qdrant_jsonl.encode()).hexdigest()
        expected_hash = manifest.get("checksums", {}).get("qdrant_vectors")
        if expected_hash and actual_hash != expected_hash:
            raise ValueError(
                "Invalid vector checksum. The backup may be corrupt."
            )
        
        await _log(f"✅ Loaded {len(qdrant_points)} vectors (checksum OK)")

        qdrant_identity = manifest.get("qdrant_identity")

        # Retained texts (T04b) stay in place. Each is read once, hash-verified,
        # before any effect: restored passages must quote their own document's
        # exact text. A text that cannot be read is reported below, not guessed.
        text_states = {}
        annotated = _annotated_by_document(qdrant_points)
        filenames = _document_filenames(graph_data)
        records = _text_records(graph_data, memory_id)
        _verify_origins(qdrant_points, records)
        for text_doc_id, record in records.items():
            text = None
            try:
                text = await self._storage.read_extracted_text(memory_id, text_doc_id, record)
                state = "ok"
            except FileNotFoundError:
                state = "missing"
            except (ValueError, UnicodeDecodeError):
                state = "corrupt"
            except Exception:
                state = "unavailable"
            text_states[text_doc_id] = state
            if text is not None and text_doc_id in annotated:
                _verify_annotations(memory_id, annotated[text_doc_id], {text_doc_id: text}, filenames)

        # Garde de compatibilité lecture seule #277. Elle précède toute mutation
        # Neo4j/Qdrant ; la restauration multi-backend qui suit n'est pas
        # transactionnelle.
        await _log("📊 Restoring the Neo4j graph...")
        await self._vectors.preflight_import(
            memory_id,
            qdrant_identity,
            qdrant_points,
        )

        # === 4. Restaurer le graphe Neo4j ===
        graph_counters = await self._graph.import_memory_data(graph_data)
        await _log(f"✅ Graph restored: {graph_counters}")
        
        # === 5. Restaurer les vecteurs Qdrant ===
        await _log("🔢 Restoring Qdrant vectors...")
        vectors_imported = await self._vectors.import_collection(
            memory_id,
            qdrant_points,
            identity=qdrant_identity,
        )
        await _log(f"✅ Qdrant: restored {vectors_imported} vectors")
        
        # === 6. Vérifier les documents S3 ===
        await _log("📄 Verifying S3 documents...")
        docs_ok = 0
        docs_missing = 0
        for doc in doc_keys:
            uri = doc.get("uri", "")
            if uri:
                exists = await self._storage.document_exists(uri, memory_id=memory_id)
                if exists:
                    docs_ok += 1
                else:
                    docs_missing += 1
                    print(f"⚠️ [Restore] Missing S3 document: {uri}", file=sys.stderr)
        
        await _log(f"📄 S3 documents: {docs_ok} OK, {docs_missing} missing")
        # Retained texts (T04b) stay in place: count only hash-verified ones.
        text_counts = {"ok": 0, "missing": 0, "corrupt": 0, "unavailable": 0}
        for text_doc_id, state in text_states.items():
            text_counts[state] += 1
            if state != "ok":
                print(f"⚠️ [Restore] Retained text {state} for {text_doc_id}", file=sys.stderr)
        
        total_elapsed = round(_time.monotonic() - _t0, 1)
        await _log(f"🏁 Restore completed in {total_elapsed}s")
        
        return {
            "status": "ok",
            "backup_id": backup_id,
            "memory_id": memory_id,
            "graph": graph_counters,
            "qdrant_vectors_restored": vectors_imported,
            "s3_documents_ok": docs_ok,
            "s3_documents_missing": docs_missing,
            **({f"s3_extracted_texts_{state}": count for state, count in text_counts.items()}
               if manifest.get("version") == TEMPORAL_BACKUP_FORMAT_VERSION else {}),
            "elapsed_seconds": total_elapsed,
        }
    
    # =========================================================================
    # Download (tar.gz local)
    # =========================================================================
    
    async def download_backup(
        self,
        backup_id: str,
        include_documents: bool = False,
        progress_callback=None
    ) -> bytes:
        """
        Télécharge un backup sous forme d'archive tar.gz.
        
        Par défaut (light) : uniquement les fichiers JSON du backup.
        Avec include_documents=True : inclut aussi les fichiers originaux.
        
        Args:
            backup_id: ID du backup
            include_documents: Si True, inclut les documents originaux
            progress_callback: Callback async(msg: str)
            
        Returns:
            Contenu de l'archive tar.gz en bytes
        """
        async def _log(msg):
            print(f"📦 [Download] {msg}", file=sys.stderr)
            if progress_callback:
                try:
                    await progress_callback(msg)
                except Exception:
                    pass
        
        # Valider le backup_id (anti path-traversal)
        memory_id, timestamp = self._validate_backup_id(backup_id)
        backup_prefix = self._backup_s3_prefix(memory_id, timestamp)
        
        await _log(f"Preparing archive: {backup_id}")

        # Bind persisted metadata before any original is read, even for light exports.
        files = {}
        async def read_file(filename):
            return await self._storage._dispatch(
                self._storage._read_object, self._storage._client, f"{backup_prefix}/{filename}"
            )

        for filename in ("manifest.json", "graph_data.json", "document_keys.json"):
            files[filename] = await read_file(filename)
        manifest = json.loads(files["manifest.json"])
        graph_data = json.loads(files["graph_data.json"])
        _check_backup_format(manifest, graph_data)
        if manifest.get("memory_id") != memory_id:
            raise ValueError("Backup manifest memory namespace mismatch")
        validate_graph_document_references(graph_data, memory_id, self._storage.references)
        document_keys = _read_document_index(manifest, files["document_keys.json"], required=include_documents)
        originals = self._archive_originals(memory_id, graph_data, document_keys)

        if include_documents:
            manifest["version"] = FULL_ARCHIVE_FORMAT_VERSION
            files["manifest.json"] = json.dumps(manifest, ensure_ascii=False).encode("utf-8")

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            if include_documents:
                # Keep the archive-specific root and original path below tar's 100-byte limit.
                backup_digest = hashlib.sha256(backup_id.encode("ascii")).hexdigest()
                archive_dir = f"backup-{backup_digest[:16]}"
            else:
                archive_dir = f"backup-{memory_id}-{timestamp}"

            def add_member(relative, content):
                info = tarfile.TarInfo(name=f"{archive_dir}/{relative}")
                info.size = len(content)
                tar.addfile(info, io.BytesIO(content))

            for filename in ("manifest.json", "graph_data.json", "qdrant_vectors.jsonl", "document_keys.json"):
                content = await read_file(filename) if filename == "qdrant_vectors.jsonl" else files.pop(filename)
                add_member(filename, content)
                await _log(f"  📁 {filename} ({self._human_size(len(content))})")
            del content

            if include_documents:
                await _log("📄 Adding original documents...")
                for key, original in originals.items():
                    content = await self._storage.download_document(memory_id, key)
                    try:
                        original.verify(content)
                    except OriginalChecksumMismatch:
                        raise ValueError(
                            "Full archive cannot include an original with a mismatched checksum"
                        ) from None
                    add_member(_original_member_name(key), content)
                    await _log(f"  📄 {original.filename!r} ({self._human_size(len(content))})")

                # Retained exact extracted texts (T04b), hash-verified on read.
                # A full archive never silently omits one: re-converting the
                # original cannot guarantee the same coordinate text.
                for text_doc_id, record in _text_records(graph_data, memory_id).items():
                    try:
                        content = (await self._storage.read_extracted_text(
                            memory_id, text_doc_id, record)).encode("utf-8")
                    except Exception:
                        raise ValueError(
                            "Full archive cannot include a retained extracted text"
                        ) from None
                    add_member(f"extracted_text/{text_doc_id}.txt", content)
        
        archive_bytes = buf.getvalue()
        await _log(f"✅ Archive: {self._human_size(len(archive_bytes))}")
        
        return archive_bytes
    
    # =========================================================================
    # Restore from archive (tar.gz)
    # =========================================================================

    @staticmethod
    def _archive_memory_id(archive_bytes: bytes) -> str:
        """Read and validate the manifest namespace before admission."""
        try:
            with _open_bounded_archive(archive_bytes) as archive:
                manifest_name = _archive_manifest_path(archive)
                manifest = json.loads(
                    _read_archive_member(archive, manifest_name).decode("utf-8")
                )
        except ValueError:
            raise
        except Exception as error:
            raise ValueError(f"Invalid tar.gz archive: {error}") from error

        memory_id = manifest.get("memory_id") if isinstance(manifest, dict) else None
        from .validators import validate_memory_id

        try:
            return validate_memory_id(memory_id)
        except (TypeError, ValueError):
            raise ValueError("Invalid memory_id in the manifest") from None
    
    async def restore_from_archive(
        self,
        archive_bytes: bytes,
        progress_callback=None
    ) -> Dict[str, Any]:
        """Exclude document cleanup while archive originals are restored."""
        memory_id = self._archive_memory_id(archive_bytes)
        from .maintenance import get_maintenance_coordinator

        async with get_maintenance_coordinator().maintenance(memory_id, reuse_current=True):
            return await self._restore_from_archive_unlocked(
                archive_bytes,
                progress_callback=progress_callback,
            )

    async def _restore_from_archive_unlocked(
        self,
        archive_bytes: bytes,
        progress_callback=None
    ) -> Dict[str, Any]:
        """
        Restaure une mémoire depuis une archive tar.gz locale.
        
        L'archive doit contenir :
        - manifest.json (obligatoire)
        - graph_data.json (obligatoire)
        - qdrant_vectors.jsonl (obligatoire)
        - documents/ (optionnel : fichiers originaux à re-uploader sur S3)
        
        La mémoire NE DOIT PAS exister (erreur sinon).
        
        Args:
            archive_bytes: Contenu de l'archive tar.gz
            progress_callback: Callback async(msg: str)
            
        Returns:
            Dict avec compteurs de restauration
        """
        import time as _time
        _t0 = _time.monotonic()
        
        async def _log(msg):
            print(f"📦 [RestoreArchive] {msg}", file=sys.stderr)
            sys.stderr.flush()
            if progress_callback:
                try:
                    await progress_callback(msg)
                except Exception:
                    pass
        
        # === 0. Vérifier la taille de l'archive (anti DoS) ===
        archive_size = len(archive_bytes)
        if archive_size > MAX_ARCHIVE_SIZE_BYTES:
            raise ValueError(
                f"Archive is too large: {self._human_size(archive_size)} "
                f"(max: {self._human_size(MAX_ARCHIVE_SIZE_BYTES)})"
            )
        
        await _log(f"Archive received: {self._human_size(archive_size)}")
        
        # === 1. Extraire l'archive en mémoire ===
        try:
            tar = _open_bounded_archive(archive_bytes)
        except Exception as e:
            raise ValueError(f"Invalid tar.gz archive: {e}")
        
        with tar:
            return await self._restore_archive_members(tar, _log, _t0)

    async def _restore_archive_members(self, tar, _log, _t0):
        import time as _time

        manifest_path = _archive_manifest_path(tar)
        archive_dir = manifest_path.removesuffix("manifest.json")
        files = {member.name for member in tar.getmembers() if member.isfile()}

        def _find_member(filename: str) -> Optional[str]:
            name = f"{archive_dir}{filename}"
            return name if name in files else None

        def _read_member(member_name: str) -> bytes:
            return _read_archive_member(tar, member_name)

        manifest = json.loads(_read_member(manifest_path))
        _check_backup_format(manifest, archive=True)
        full = manifest["version"] == FULL_ARCHIVE_FORMAT_VERSION
        
        memory_id = manifest.get("memory_id")
        if not memory_id:
            raise ValueError("memory_id is missing from the manifest")
        
        await _log(f"✅ Manifest OK: memory '{memory_id}' "
                    f"({manifest['stats']['entities']} entities, "
                    f"{manifest['stats']['qdrant_vectors']} vectors)")
        
        # Vérifier que la mémoire n'existe pas
        existing = await self._graph.get_memory(memory_id)
        if existing:
            raise ValueError(
                f"Memory '{memory_id}' already exists. "
                "Delete it with memory_delete first."
            )
        
        # === 3. Lire les données du graphe ===
        graph_path = _find_member("graph_data.json")
        if not graph_path:
            raise ValueError("graph_data.json not found in the archive")
        
        graph_data = json.loads(_read_member(graph_path).decode("utf-8"))
        validate_graph_document_references(graph_data, memory_id, self._storage.references)
        
        # Vérifier le checksum
        graph_json = json.dumps(graph_data, ensure_ascii=False, indent=2)
        actual_hash = hashlib.sha256(graph_json.encode()).hexdigest()
        expected_hash = manifest.get("checksums", {}).get("graph_data")
        if expected_hash and actual_hash != expected_hash:
            raise ValueError("Invalid graph checksum; the archive may be corrupted")
        # Complete temporal validation before the first document upload.
        _check_backup_format(manifest, graph_data, archive=True)
        import_temporal_state(graph_data, memory_id)
        
        await _log("✅ Graph data verified (checksum OK)")
        
        # === 4. Lire les vecteurs Qdrant ===
        qdrant_path = _find_member("qdrant_vectors.jsonl")
        if not qdrant_path:
            raise ValueError("qdrant_vectors.jsonl not found in the archive")
        
        qdrant_jsonl = _read_member(qdrant_path).decode("utf-8")
        qdrant_points = []
        if qdrant_jsonl.strip():
            for line in qdrant_jsonl.strip().split("\n"):
                if line.strip():
                    qdrant_points.append(json.loads(line))
        
        # Vérifier le checksum
        actual_hash = hashlib.sha256(qdrant_jsonl.encode()).hexdigest()
        expected_hash = manifest.get("checksums", {}).get("qdrant_vectors")
        if expected_hash and actual_hash != expected_hash:
            raise ValueError("Invalid vector checksum; the archive may be corrupted")
        
        await _log(f"✅ Loaded {len(qdrant_points)} vectors (checksum OK)")
        
        # Validate the complete original-to-destination map before any upload.
        doc_keys_path = _find_member("document_keys.json")
        raw_keys = _read_member(doc_keys_path) if doc_keys_path else None
        document_keys = _read_document_index(manifest, raw_keys, required=full)
        originals = self._archive_originals(memory_id, graph_data, document_keys)
        uploads = self._preflight_originals(
            tar, archive_dir, originals, full=full, indexed=document_keys is not None,
        )

        # Retained texts (T04b): every member must match a graph record by
        # hash, checked before the first upload; absent members stay missing.
        text_records = _text_records(graph_data, memory_id)
        text_contents = {}
        for member in sorted(files):
            if _is_archive_document(member):
                continue
            if member.startswith("extracted_text/") or "/extracted_text/" in member:
                name = member.rsplit("/extracted_text/", 1)[-1].removeprefix("extracted_text/")
                text_doc_id = name[:-len(".txt")] if name.endswith(".txt") else None
                record = text_records.get(text_doc_id)
                content = _read_member(member)
                if (record is None or text_doc_id in text_contents
                        or hashlib.sha256(content).hexdigest() != record["sha256"]):
                    raise ValueError("Invalid retained extracted text in the archive")
                try:
                    text_contents[text_doc_id] = content.decode("utf-8")
                except UnicodeDecodeError:
                    raise ValueError("Invalid retained extracted text in the archive") from None
        _verify_origins(qdrant_points, text_records)
        _verify_annotations(memory_id, _annotated_payloads(qdrant_points), text_contents,
                            _document_filenames(graph_data))

        qdrant_identity = manifest.get("qdrant_identity")

        # Dernière garde, en lecture seule, avant le premier upload S3 (ou, pour
        # une archive légère, avant la première mutation Neo4j). Ce placement
        # fail-closed ne rend pas la restauration multi-backend transactionnelle.
        await self._vectors.preflight_import(memory_id, qdrant_identity, qdrant_points)

        docs_uploaded = 0
        for name, key in uploads:
            filename = originals[key].filename
            content = _read_member(name)
            try:
                await self._storage._dispatch(
                    self._storage._client.put_object,
                    Bucket=self._storage._bucket,
                    Key=key,
                    Body=content,
                    ContentType=self._storage._guess_content_type(filename),
                    Metadata={
                        "memory-id": memory_id,
                        "original-filename": self._storage._sanitize_metadata_value(filename),
                        "restored-from": "archive",
                    },
                )
            except Exception as exc:
                if full:
                    raise
                await _log(f"  ⚠️ {filename!r}: {exc}")
                continue
            docs_uploaded += 1
            await _log(f"  📄 {filename!r} ({self._human_size(len(content))})")
        if uploads:
            await _log(f"✅ Uploaded {docs_uploaded} documents to S3")
        else:
            await _log("ℹ️ No original documents in the archive")
        texts_uploaded = 0
        for text_doc_id, content in sorted(text_contents.items()):
            await self._storage.put_extracted_text(memory_id, text_doc_id, content)
            texts_uploaded += 1
        
        # === 6. Restaurer le graphe Neo4j ===
        await _log("📊 Restoring the Neo4j graph...")
        graph_counters = await self._graph.import_memory_data(graph_data)
        await _log(f"✅ Graph restored: {graph_counters}")
        
        # === 7. Restaurer les vecteurs Qdrant ===
        await _log("🔢 Restoring Qdrant vectors...")
        vectors_imported = await self._vectors.import_collection(
            memory_id,
            qdrant_points,
            identity=qdrant_identity,
        )
        await _log(f"✅ Qdrant: restored {vectors_imported} vectors")
        
        total_elapsed = round(_time.monotonic() - _t0, 1)
        await _log(f"🏁 Archive restore completed in {total_elapsed}s")
        
        return {
            "status": "ok",
            "source": "archive",
            "memory_id": memory_id,
            "graph": graph_counters,
            "qdrant_vectors_restored": vectors_imported,
            "s3_documents_uploaded": docs_uploaded,
            "s3_documents_skipped": len(uploads) - docs_uploaded,
            **({"s3_extracted_texts_uploaded": texts_uploaded,
                "s3_extracted_texts_missing": len(text_records) - texts_uploaded}
               if text_records else {}),
            "elapsed_seconds": total_elapsed,
        }
    
    # =========================================================================
    # Delete backup
    # =========================================================================
    
    @redact_proxy_errors_async
    async def delete_backup(self, backup_id: str) -> Dict[str, Any]:
        """
        Supprime un backup de S3.
        
        Args:
            backup_id: ID du backup (format: "memory_id/timestamp")
            
        Returns:
            Dict avec le nombre de fichiers supprimés
        """
        # Valider le backup_id (anti path-traversal)
        memory_id, timestamp = self._validate_backup_id(backup_id)
        prefix = self._backup_s3_prefix(memory_id, timestamp)

        # Hivemind snapshots share this historical prefix. A Graph manifest
        # identifies only our four format artifacts, never the whole prefix.
        # Do not require a live Graph memory: backups intentionally outlive it.
        manifest = await self._download_json(f"{prefix}/manifest.json")
        files = ("graph_data.json", "qdrant_vectors.jsonl", "document_keys.json", "manifest.json")
        if (
            type(manifest) is not dict
            or manifest.get("version") not in (BACKUP_FORMAT_VERSION, TEMPORAL_BACKUP_FORMAT_VERSION)
            or manifest.get("memory_id") != memory_id
            or manifest.get("backup_id") != backup_id
            or type(manifest.get("files")) is not list
            or sorted(manifest["files"], key=str) != sorted(files)
        ):
            raise ValueError("Backup is not an identified Graph backup")

        # Fixed names, not manifest-provided deletion targets. Delete the
        # manifest last so a partial failure can be retried with ownership proof.
        for filename in files:
            await self._storage._dispatch(self._storage._client.delete_object,
                Bucket=self._storage._bucket, Key=f"{prefix}/{filename}"
            )
        result = {"deleted_count": len(files), "error_count": 0}
        
        print(f"🗑️ [Backup] Deleted: {backup_id} "
              f"({result['deleted_count']} files)", file=sys.stderr)
        
        return {
            "status": "ok",
            "backup_id": backup_id,
            "files_deleted": result["deleted_count"],
            "errors": result.get("error_count", 0)
        }
    
    # =========================================================================
    # Rétention
    # =========================================================================
    
    async def _apply_retention(self, memory_id: str) -> List[str]:
        """
        Applique la politique de rétention pour une mémoire.
        
        Garde les N derniers backups (BACKUP_RETENTION_COUNT) et supprime les plus anciens.
        
        Args:
            memory_id: ID de la mémoire
            
        Returns:
            Liste des backup_ids supprimés
        """
        if self._retention <= 0:
            return []
        
        backups = await self.list_backups(memory_id=memory_id)
        
        if len(backups) <= self._retention:
            return []
        
        # Les backups sont triés par date décroissante, supprimer les plus anciens
        to_delete = backups[self._retention:]
        deleted_ids = []
        
        for backup in to_delete:
            bid = backup.get("backup_id", "")
            if bid:
                try:
                    await self.delete_backup(bid)
                    deleted_ids.append(bid)
                except Exception as e:
                    print(f"⚠️ [Retention] Error deleting {bid}: {e}",
                          file=sys.stderr)
        
        return deleted_ids
    
    # =========================================================================
    # Helpers
    # =========================================================================
    
    async def _download_json(self, key: str) -> dict:
        """Télécharge et parse un fichier JSON depuis S3."""
        text = await self._download_text(key)
        return json.loads(text)
    
    async def _download_text(self, key: str) -> str:
        """Télécharge un fichier texte depuis S3."""
        try:
            content = await self._storage._dispatch(
                self._storage._read_object, self._storage._client, key
            )
            return content.decode("utf-8")
        except Exception as e:
            raise FileNotFoundError(f"S3 file not found: {key} ({e})")
    
    @staticmethod
    def _human_size(size_bytes: int) -> str:
        """Convertit des bytes en taille lisible."""
        size = float(size_bytes)
        for unit in ['B', 'KB', 'MB', 'GB']:
            if size < 1024:
                return f"{size:.1f} {unit}"
            size /= 1024
        return f"{size:.1f} TB"


# Singleton
_backup_service: Optional[BackupService] = None


def get_backup_service() -> BackupService:
    """Retourne l'instance singleton du BackupService."""
    global _backup_service
    if _backup_service is None:
        from .graph import get_graph_service
        from .vector_store import get_vector_store
        from .storage import get_storage_service
        
        _backup_service = BackupService(
            graph_service=get_graph_service(),
            vector_store=get_vector_store(),
            storage_service=get_storage_service(),
        )
    return _backup_service
