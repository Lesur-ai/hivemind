# -*- coding: utf-8 -*-
"""
StorageService - Client S3 pour le stockage des documents.

Stores and retrieves original documents through the configured S3 backend.
"""

import asyncio
import os
import hashlib
import sys
from typing import Optional, BinaryIO
from datetime import datetime, timedelta
from urllib.parse import quote as url_quote
from uuid import UUID
import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, NoCredentialsError

from ..config import get_settings
from .egress import (
    botocore_proxies,
    redact_proxy_errors_async,
    redact_proxy_secrets,
)
from .maintenance import (
    MAX_REINDEX_SOURCE_OBJECTS,
    MAX_REINDEX_SOURCE_TOTAL_BYTES,
    ReindexSourceLimitExceeded,
)
from .validators import (
    LOGICAL_DOCUMENT_PREFIX,
    MAX_INGEST_SIZE_BYTES,
    VALID_MEMORY_ID,
    DocumentReferenceResolver,
    document_resolver_from_settings,
    validate_document_key,
)


# P12-3 (Hivemind #268) : frontière de redaction partagée (voir egress.py) —
# les erreurs botocore de connexion proxy embarquent l'URL proxy BRUTE.
_redact_proxy_errors = redact_proxy_errors_async


class StorageBackendUnsupportedError(RuntimeError):
    """An operation that only exists on the S3 backend was requested locally."""


class OriginalChecksumMismatch(ValueError):
    """Retained bytes do not match the checksum recorded for the original."""


class StorageService:
    """
    Service de stockage S3 pour les documents.
    
    Responsabilités:
    - Upload de documents vers S3
    - Download de documents depuis S3
    - Génération d'URLs signées
    - Vérification d'existence
    - Suppression de documents
    """
    
    def __init__(self):
        """Initialise les clients S3 avec signatures adaptées."""
        settings = get_settings()

        # Désactiver le calcul du checksum par le SDK
        os.environ["AWS_REQUEST_CHECKSUM_CALCULATION"] = "when_required"

        # Region for the configured S3-compatible service
        region = settings.s3_region_name if settings.s3_region_name else "fr1"

        # Hivemind patch (P7-9, #135): mirror Hivemind's ``S3_SIGNATURE_MODE``
        # exactly like auth/s3_token_validator.py does for the token-store
        # read. The vendored baseline hardcoded SigV2 for every data operation
        # (Dell ECS default), which breaks providers that reject SigV2 (MinIO,
        # AWS S3) with SignatureDoesNotMatch on the first document upload.
        #   dual  (default) -> SigV2 data client + SigV4 metadata client
        #                      (byte-identical to the vendored baseline).
        #   sigv4           -> the SigV4 client serves EVERY operation.
        self.signature_mode = self._resolve_signature_mode()

        # ── Proxy HTTP sortant (P12-3, Hivemind #268) ─────────
        # Même règle uniforme que le StorageService du cœur Hivemind : quand
        # PROXY_URL est définie, TOUS les clients S3 du service la suivent —
        # classification statique par classe de client, jamais d'heuristique
        # DNS/IP sur l'endpoint. La topologie dev (MinIO même-stack) ne
        # définit pas PROXY_URL et reste donc directe.
        _proxies = botocore_proxies(settings.proxy_url)

        # Client SigV4 — toujours instancié. HEAD/LIST (métadonnées) en mode
        # 'dual' ; TOUTES les opérations en mode 'sigv4'.
        config_v4 = Config(
            region_name=region,
            signature_version='s3v4',
            s3={'addressing_style': 'path', 'payload_signing_enabled': False},
            retries={'max_attempts': 3, 'mode': 'adaptive'},
            **({"proxies": _proxies} if _proxies else {})
        )

        self._client_v4 = boto3.client(
            's3',
            endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            region_name=region,
            config=config_v4
        )

        if self.signature_mode == "dual":
            # Client SigV2 pour PUT/GET/DELETE (opérations sur objets)
            # Validated PUT, GET and DELETE support on Dell ECS
            config_v2 = Config(
                region_name=region,
                signature_version='s3',  # SigV2 legacy
                s3={'addressing_style': 'path'},
                retries={'max_attempts': 3, 'mode': 'adaptive'},
                **({"proxies": _proxies} if _proxies else {})
            )

            self._client_v2 = boto3.client(
                's3',
                endpoint_url=settings.s3_endpoint_url,
                aws_access_key_id=settings.s3_access_key_id,
                aws_secret_access_key=settings.s3_secret_access_key,
                region_name=region,
                config=config_v2
            )
        else:
            # Mode 'sigv4' : les opérations de données réutilisent le client
            # SigV4. L'attribut garde son nom vendored historique pour ne
            # toucher aucun site d'appel.
            self._client_v2 = self._client_v4

        # Client par défaut pour les opérations de données
        self._client = self._client_v2

        # Query compatibility gets one physical attempt with bounded sockets;
        # retain the normal source/maintenance clients' established retry policy.
        legacy_config = (config_v2 if self.signature_mode == 'dual' else config_v4).merge(
            Config(retries={'total_max_attempts': 1, 'mode': 'standard'},
                   connect_timeout=1, read_timeout=1))
        self._legacy_client = boto3.client(
            's3', endpoint_url=settings.s3_endpoint_url,
            aws_access_key_id=settings.s3_access_key_id,
            aws_secret_access_key=settings.s3_secret_access_key,
            region_name=region, config=legacy_config)
        self._guard_legacy_attempts(self._legacy_client)

        self._bucket = settings.s3_bucket_name
        self._endpoint_url = settings.s3_endpoint_url

    def _read_object(self, client, key):
        response = client.get_object(Bucket=self._bucket, Key=key)
        try:
            return response['Body'].read()
        finally:
            response['Body'].close()

    async def _dispatch(self, method, *args, **kwargs):
        from hivemind_inference.owned_calls import OwnedCalls
        if not hasattr(self, '_owned_calls'):
            self._owned_calls = OwnedCalls(role='graph')
        return await self._owned_calls.call(method, *args, **kwargs)

    async def close(self):
        from hivemind_inference.owned_calls import OwnedCalls
        if not hasattr(self, '_owned_calls'):
            self._owned_calls = OwnedCalls(role='graph')
        # The query-compatibility client is owned and closed like the others.
        await self._owned_calls.close((self._client_v2, self._client_v4,
                                       getattr(self, '_legacy_client', None)))

    @staticmethod
    def _guard_legacy_attempts(client):
        # S3 region redirects can bypass total_max_attempts and issue another
        # GET (or HEAD). Stop error responses before any generic S3 redirect or
        # retry handler. This client serves legacy reads only, concurrently.
        def stop_error(response=None, caught_exception=None, operation=None, **kwargs):
            if caught_exception is not None:
                raise caught_exception
            if response is not None and response[0].status_code >= 300:
                raise ClientError(response[1], operation.name)
        client.meta.events.register_first('needs-retry.s3.GetObject', stop_error,
                                           unique_id='hivemind-legacy-one-attempt')

    @staticmethod
    def _resolve_signature_mode() -> str:
        """Mirror Hivemind's ``S3_SIGNATURE_MODE`` exactly (single source of truth).

        Same contract as ``auth.s3_token_validator.S3TokenValidator.
        _default_signature_mode``: the embedded GM shares Hivemind's ``.env``,
        so reading the SAME env var keeps the document-storage clients on the
        mode the operator set for the whole stack. Unknown values fall back to
        ``dual`` (the legacy Dell ECS behavior), matching the validator.
        """
        mode = os.getenv("S3_SIGNATURE_MODE", "dual").strip().lower()
        return mode if mode in ("dual", "sigv4") else "dual"
    
    def _get_key(self, memory_id: str, filename: str, doc_hash: Optional[str] = None) -> str:
        """
        Construit la clé S3 pour un document.
        
        Format: {memory_id}/documents/{hash}_{filename}
        ou si pas de hash: {memory_id}/documents/{filename}
        """
        if doc_hash:
            # Utilise les 8 premiers caractères du hash pour unicité
            return f"{memory_id}/documents/{doc_hash[:8]}_{filename}"
        return f"{memory_id}/documents/{filename}"
    
    @staticmethod
    def compute_hash(content: bytes) -> str:
        """Calcule le hash SHA256 d'un contenu."""
        return hashlib.sha256(content).hexdigest()
    
    def generation_key(self, memory_id: str, document_id: str) -> str:
        if str(UUID(document_id)) != document_id:
            raise ValueError("Invalid document generation ID")
        return self.document_key(memory_id, f"{memory_id}/documents/by-id/{document_id}")

    def _verify_archive_original(self, key, content, content_type, metadata):
        """Read one object version. Only confirmed absence permits a create."""
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except ClientError as error:
            if error.response["Error"]["Code"] in {"404", "NotFound", "NoSuchKey"}:
                return False
            raise
        body = response["Body"]
        try:
            headers = response["Metadata"]
            actual = {k.lower(): v for k, v in headers.items()}
            if len(actual) != len(headers):
                raise ValueError("Ambiguous archive original metadata")
            expected = dict(metadata)
            expected.pop("uploaded-at")
            if (not actual.pop("uploaded-at", None) or actual != expected
                    or response["ContentType"] != content_type
                    or response["ContentLength"] != len(content)
                    or body.read(len(content) + 1) != content):
                raise ValueError("Archive original does not match the capture")
            return True
        finally:
            body.close()

    @_redact_proxy_errors
    async def upload_document(
        self,
        memory_id: str,
        filename: str,
        content: bytes,
        content_type: Optional[str] = None,
        metadata: Optional[dict] = None,
        *,
        document_id: str | None = None,
        archive_token: str | None = None,
    ) -> dict:
        """
        Upload un document vers S3.
        
        Args:
            memory_id: ID de la mémoire
            filename: Nom du fichier
            content: Contenu binaire du document
            content_type: Type MIME (optionnel, détecté sinon)
            metadata: Métadonnées additionnelles
            document_id: UUID de génération pour les originaux ingérés
            
        Returns:
            dict avec uri, hash, size_bytes
        """
        doc_hash = self.compute_hash(content)
        if document_id is None:
            key = self._get_key(memory_id, filename, doc_hash)
        else:
            key = self.generation_key(memory_id, document_id)
        
        # Détection du content-type si non fourni
        if not content_type:
            content_type = self._guess_content_type(filename)
        
        # Métadonnées S3 - doivent être ASCII uniquement
        # On URL-encode les valeurs contenant des caractères non-ASCII
        s3_metadata = {}
        if metadata:
            for k, v in metadata.items():
                # S3 sends these names as HTTP headers. Some compatible
                # endpoints/proxies reject underscores and capitalize reads.
                key_name = k.lower().replace("_", "-")
                # MID provenance stays in the exact source frontmatter and the
                # graph's full metadata_json. Repeating this unbounded list in
                # an HTTP header exceeds compatible S3 metadata limits.
                if key_name == "authorship-sources":
                    continue
                value = self._sanitize_metadata_value(str(v))
                if key_name in s3_metadata and s3_metadata[key_name] != value:
                    raise ValueError("conflicting document metadata")
                s3_metadata[key_name] = value
        # Ownership and retained-source evidence are authoritative outputs of
        # this method, never caller-overridable user metadata.
        s3_metadata.update({
            'memory-id': memory_id,
            'original-filename': self._sanitize_metadata_value(filename),
            'doc-hash': doc_hash,
            'uploaded-at': datetime.utcnow().isoformat()
        })
        
        try:
            if archive_token is not None:
                s3_metadata["archive-generation"] = archive_token
            put = dict(Bucket=self._bucket, Key=key, Body=content,
                       ContentType=content_type, Metadata=s3_metadata)
            if archive_token is None:
                await self._dispatch(self._client.put_object, **put)
            else:
                verify = (self._verify_archive_original, key, content, content_type, s3_metadata)
                if not await self._dispatch(*verify):
                    await self._dispatch(self._client.put_object, **put, IfNoneMatch="*")
            
            uri = self.reference_for(key)
            
            print(f"📤 [S3] Document uploaded: {uri}", file=sys.stderr)
            
            return {
                "uri": uri,
                "key": key,
                "hash": doc_hash,
                "size_bytes": len(content),
                "content_type": content_type
            }
            
        except ClientError as e:
            print(f"❌ [S3] Upload error: {redact_proxy_secrets(str(e))}", file=sys.stderr)
            raise
    
    @_redact_proxy_errors
    async def download_document(
        self, memory_id: str, key_or_uri: str, *, expected_sha256: str | None = None,
    ) -> bytes:
        """
        Télécharge un document depuis S3.
        
        Args:
            memory_id: ID de la mémoire (pour vérification)
            key_or_uri: Clé S3 ou URI complète (s3://bucket/key)
            expected_sha256: Empreinte enregistrée dans le graphe, si disponible
            
        Returns:
            Contenu binaire du document
        """
        key = self.document_key(memory_id, key_or_uri)
        
        try:
            content = await self._dispatch(self._read_object, self._client, key)
            if expected_sha256 and self.compute_hash(content) != expected_sha256:
                raise OriginalChecksumMismatch("Document content does not match its recorded hash")
            
            print(f"📥 [S3] Document downloaded: {key} ({len(content)} bytes)", file=sys.stderr)
            return content
            
        except ClientError as e:
            if e.response['Error']['Code'] == 'NoSuchKey':
                raise FileNotFoundError(f"Document not found: {key}")
            raise
    
    async def read_legacy_document(self, memory_id, reference, expected_hash, max_bytes, deadline):
        key = self.document_key(memory_id, reference)
        return await self._read_context_object(memory_id, key, expected_hash, max_bytes, deadline)

    async def read_context_text(self, memory_id, doc_id, record, max_bytes, deadline):
        """Bounded retained-text read for historical annotation completion."""
        from .temporal import check_text_record
        check_text_record(record, memory_id, doc_id)
        return await self._read_context_object(
            memory_id, record['storage_ref'], record['sha256'], max_bytes, deadline,
            hash_metadata='text-sha256')

    async def _read_context_object(self, memory_id, key, expected_hash, max_bytes, deadline,
                                   *, hash_metadata='doc-hash'):
        """One bounded original GET for query compatibility; no writes/retries.

        Boto I/O runs in an owned worker outside the event loop, so close()
        drains it. A cancelled/timed-out caller never consumes a late result;
        the worker checks its deadline before reading the body and always
        closes it. Ordinary document downloads are unchanged.
        """
        from .temporal import LegacySourceError
        import time

        def read():
            if time.monotonic() >= deadline:
                raise LegacySourceError('context_budget_exceeded')
            response = self._legacy_client.get_object(Bucket=self._bucket, Key=key)
            body = response['Body']
            try:
                if time.monotonic() >= deadline or response.get('ContentLength', 0) > max_bytes:
                    raise LegacySourceError('context_budget_exceeded')
                metadata = response.get('Metadata', {})
                for name, expected in (('memory-id', memory_id), (hash_metadata, expected_hash)):
                    values = [metadata[k] for k in (name, name.replace('-', '_')) if k in metadata]
                    if any(v != expected for v in values):
                        raise LegacySourceError('source_version_mismatch')
                content = body.read(max_bytes + 1)
                if len(content) > max_bytes or time.monotonic() >= deadline:
                    raise LegacySourceError('context_budget_exceeded', len(content))
                if hashlib.sha256(content).hexdigest() != expected_hash:
                    raise LegacySourceError('source_version_mismatch', len(content))
                return content
            finally:
                body.close()

        return await self._dispatch(read)

    @_redact_proxy_errors
    async def delete_document(self, memory_id: str, key_or_uri: str) -> bool:
        """
        Supprime un document de S3.
        
        Args:
            memory_id: ID de la mémoire (pour vérification)
            key_or_uri: Clé S3 ou URI complète
            
        Returns:
            True si supprimé, False si n'existait pas
        """
        key = self.document_key(memory_id, key_or_uri)
        
        try:
            await self._dispatch(self._client.delete_object,Bucket=self._bucket, Key=key)
            print(f"🗑️ [S3] Document deleted: {key}", file=sys.stderr)
            return True
            
        except ClientError as e:
            print(f"❌ [S3] Deletion error: {redact_proxy_secrets(str(e))}", file=sys.stderr)
            return False
    
    # --- Retained exact extracted text (LONG temporal contract §2, T04b) ---
    # One object per document generation, outside documents/ so reindex and
    # the orphan audit never treat it as a source. Keys are derived, never
    # caller-supplied.

    @_redact_proxy_errors
    async def put_extracted_text(self, memory_id: str, doc_id: str, text: str) -> str:
        """Store a generation's exact extracted text; returns its derived key."""
        from .temporal import extracted_text_key

        key = extracted_text_key(memory_id, doc_id)
        if type(text) is not str:
            raise ValueError("extracted text must be a string")
        content = text.encode("utf-8")
        await self._dispatch(
            self._client.put_object,
            Bucket=self._bucket,
            Key=key,
            Body=content,
            ContentType="text/plain; charset=utf-8",
            Metadata={
                "memory-id": memory_id,
                "doc-id": doc_id,
                "text-sha256": hashlib.sha256(content).hexdigest(),
            },
        )
        return key

    @_redact_proxy_errors
    async def read_extracted_text(self, memory_id: str, doc_id: str, record: dict) -> str:
        """Return the retained text only if it matches its validated record."""
        from .temporal import check_text_record

        check_text_record(record, memory_id, doc_id)
        try:
            # GET, body read and body close stay together in the owned worker.
            content = await self._dispatch(self._read_object, self._client, record["storage_ref"])
        except ClientError as e:
            if e.response.get("Error", {}).get("Code") == "NoSuchKey":
                raise FileNotFoundError("retained extracted text not found") from None
            raise
        if hashlib.sha256(content).hexdigest() != record["sha256"]:
            raise ValueError("retained extracted text does not match its record")
        return content.decode("utf-8")

    @_redact_proxy_errors
    async def delete_extracted_text(self, memory_id: str, doc_id: str) -> bool:
        """Delete one generation's derived text key (absent is not an error)."""
        from .temporal import extracted_text_key

        key = extracted_text_key(memory_id, doc_id)
        try:
            await self._dispatch(self._client.delete_object, Bucket=self._bucket, Key=key)
            return True
        except ClientError as e:
            print(f"❌ [S3] Deletion error: {redact_proxy_secrets(str(e))}", file=sys.stderr)
            return False

    async def delete_extracted_text_prefix(self, memory_id: str) -> dict:
        """Memory deletion: remove only keys of the exact retained-text shape.

        The bucket is shared with Hivemind spaces that may reuse this ID. Any
        listed key of another shape refuses the whole batch before deleting.
        """
        from .temporal import extracted_text_key

        if type(memory_id) is not str or not VALID_MEMORY_ID.fullmatch(memory_id):
            raise ValueError("Invalid Graph document prefix")
        prefix = f"{memory_id}/extracted_text/"
        objects = await self.list_all_objects(prefix=prefix)
        keys = []
        for obj in objects:
            key = obj["key"]
            doc_id = key[len(prefix):-len(".txt")] if key.startswith(prefix) and key.endswith(".txt") else ""
            try:
                if extracted_text_key(memory_id, doc_id) != key:
                    raise ValueError
            except ValueError:
                raise ValueError("Unexpected object in the retained text namespace") from None
            keys.append(key)
        deleted_count = error_count = 0
        for key in keys:
            try:
                await self._dispatch(self._client.delete_object, Bucket=self._bucket, Key=key)
                deleted_count += 1
            except ClientError as e:
                error_count += 1
                print(f"❌ [S3] Error deleting {key}: {redact_proxy_secrets(str(e))}", file=sys.stderr)
        return {"deleted_count": deleted_count, "error_count": error_count, "total_found": len(objects)}

    @_redact_proxy_errors
    async def document_exists(self, key_or_uri: str, *, memory_id: str) -> bool:
        """Vérifie si un document existe dans S3."""
        key = self.document_key(memory_id, key_or_uri)
        
        try:
            await self._dispatch(self._client.head_object,Bucket=self._bucket, Key=key)
            return True
        except ClientError:
            return False
    
    @_redact_proxy_errors
    async def get_signed_url(
        self,
        key_or_uri: str,
        expires_in_seconds: int = 3600,
        *,
        memory_id: str,
    ) -> str:
        """
        Génère une URL signée pour accéder au document.
        
        Args:
            key_or_uri: Clé S3 ou URI
            expires_in_seconds: Durée de validité (défaut: 1 heure)
            
        Returns:
            URL signée
        """
        key = self.document_key(memory_id, key_or_uri)
        
        url = self._client.generate_presigned_url(
            'get_object',
            Params={'Bucket': self._bucket, 'Key': key},
            ExpiresIn=expires_in_seconds
        )
        
        return url
    
    @_redact_proxy_errors
    async def list_documents(self, memory_id: str, prefix: str = "") -> list:
        """
        Liste les documents d'une mémoire.
        
        Utilise SigV4 pour LIST (compatible Dell ECS).
        
        Args:
            memory_id: ID de la mémoire
            prefix: Préfixe additionnel (optionnel)
            
        Returns:
            Liste des objets S3
        """
        full_prefix = f"{memory_id}/documents/{prefix}"
        
        try:
            # SigV4 pour LIST (Dell ECS)
            response = await self._dispatch(self._client_v4.list_objects_v2,
                Bucket=self._bucket,
                Prefix=full_prefix
            )
            
            objects = []
            for obj in response.get('Contents', []):
                objects.append({
                    'key': obj['Key'],
                    'size': obj['Size'],
                    'last_modified': obj['LastModified'].isoformat()
                })
            
            return objects
            
        except ClientError as e:
            print(f"❌ [S3] Listing error: {redact_proxy_secrets(str(e))}", file=sys.stderr)
            return []
    
    @_redact_proxy_errors
    async def check_documents(self, references: list[tuple[str, str]]) -> dict:
        """
        Vérifie l'accessibilité de documents S3 à partir d'une liste d'URIs.
        
        Pour chaque URI, tente un HEAD pour vérifier l'existence et récupérer
        la taille. Utilise le client SigV4 pour HEAD (compatible Dell ECS).
        
        Args:
            references: Paires (memory_id, URI) issues du graphe autorisé
            
        Returns:
            dict avec:
              - total: nombre total de documents vérifiés
              - accessible: nombre de documents accessibles
              - missing: nombre de documents manquants
              - errors: nombre d'erreurs
              - total_size_bytes: taille totale des documents accessibles
              - details: liste de {uri, status, size_bytes, error}
        """
        details = []
        accessible = 0
        missing = 0
        errors = 0
        total_size = 0
        
        # Validate the complete inventory before its first HEAD, including old
        # persisted references; one invalid reference cannot hide in a report.
        documents = [
            (uri, self.document_key(memory_id, uri))
            for memory_id, uri in references
        ]
        for uri, key in documents:
            try:
                # HEAD avec SigV4 (plus fiable pour les métadonnées sur Dell ECS)
                response = await self._dispatch(self._client_v4.head_object,Bucket=self._bucket, Key=key)
                size = response.get('ContentLength', 0)
                details.append({
                    "uri": uri,
                    "key": key,
                    "status": "ok",
                    "size_bytes": size,
                    "content_type": response.get('ContentType', ''),
                    "last_modified": response.get('LastModified', '').isoformat() if hasattr(response.get('LastModified', ''), 'isoformat') else str(response.get('LastModified', '')),
                    "error": None
                })
                accessible += 1
                total_size += size
            except ClientError as e:
                error_code = e.response.get('Error', {}).get('Code', 'Unknown')
                if error_code in ('404', 'NoSuchKey', 'Not Found'):
                    details.append({
                        "uri": uri,
                        "key": key,
                        "status": "missing",
                        "size_bytes": 0,
                        "error": "Document not found in S3"
                    })
                    missing += 1
                else:
                    details.append({
                        "uri": uri,
                        "key": key,
                        "status": "error",
                        "size_bytes": 0,
                        # P12-3 R1 : chemin d'erreur RÉCUPÉRÉ (jamais re-levé),
                        # donc hors de portée du décorateur — redaction locale.
                        "error": redact_proxy_secrets(
                            f"S3 error [{error_code}]: "
                            f"{e.response.get('Error', {}).get('Message', str(e))}"
                        )
                    })
                    errors += 1
            except Exception as e:
                details.append({
                    "uri": uri,
                    "key": key,
                    "status": "error",
                    "size_bytes": 0,
                    # P12-3 R1 : une ProxyConnectionError récupérée ici porte
                    # l'URL proxy BRUTE (credentials) — jamais dans le payload.
                    "error": redact_proxy_secrets(str(e))
                })
                errors += 1
        
        return {
            "total": len(documents),
            "accessible": accessible,
            "missing": missing,
            "errors": errors,
            "total_size_bytes": total_size,
            "details": details
        }
    
    @_redact_proxy_errors
    async def list_all_objects(self, prefix: str = "") -> list:
        """
        Liste TOUS les objets du bucket (avec pagination).
        
        Utilise le client SigV4 (compatible Dell ECS pour LIST).
        
        Args:
            prefix: Préfixe pour filtrer (optionnel)
            
        Returns:
            Liste de {key, uri, size, last_modified}
        """
        objects = []
        continuation_token = None
        
        try:
            while True:
                params = {
                    'Bucket': self._bucket,
                    'Prefix': prefix,
                    'MaxKeys': 1000
                }
                if continuation_token:
                    params['ContinuationToken'] = continuation_token
                
                # SigV4 pour LIST (Dell ECS)
                response = await self._dispatch(self._client_v4.list_objects_v2,**params)
                
                for obj in response.get('Contents', []):
                    objects.append({
                        'key': obj['Key'],
                        'uri': self.reference_for(obj['Key']),
                        'size': obj['Size'],
                        'last_modified': obj['LastModified'].isoformat() if hasattr(obj['LastModified'], 'isoformat') else str(obj['LastModified'])
                    })
                
                # Pagination
                if response.get('IsTruncated'):
                    continuation_token = response.get('NextContinuationToken')
                else:
                    break
            
            return objects
            
        except ClientError as e:
            print(f"❌ [S3] Full listing error: {redact_proxy_secrets(str(e))}", file=sys.stderr)
            # Failed inventory is not proof of an empty document namespace.
            raise

    @_redact_proxy_errors
    async def list_reindex_objects(self, memory_id: str) -> list:
        """List and HEAD every retained source object without lossy fallback.

        Unlike the historical operator inventory, any LIST/HEAD ambiguity is
        raised to the maintenance boundary. Returning an empty list on a
        backend error would make an unverifiable namespace look authoritative.
        """
        if type(memory_id) is not str or not VALID_MEMORY_ID.fullmatch(memory_id):
            raise ValueError("memory_id is required")
        prefix = f"{memory_id}/documents/"
        objects = []
        listed_size = 0
        continuation_token = None
        seen_continuation_tokens: set[str] = set()
        seen_keys: set[str] = set()
        page_count = 0
        while True:
            page_count += 1
            if page_count > MAX_REINDEX_SOURCE_OBJECTS + 1:
                raise ReindexSourceLimitExceeded(
                    "source inventory limit exceeded"
                )
            params = {
                "Bucket": self._bucket,
                "Prefix": prefix,
                "MaxKeys": 1000,
            }
            if continuation_token is not None:
                params["ContinuationToken"] = continuation_token
            response = await self._dispatch(
                self._client_v4.list_objects_v2,
                **params,
            )
            contents = response.get("Contents", [])
            if type(contents) is not list or len(contents) > params["MaxKeys"]:
                raise RuntimeError("invalid source inventory")
            is_truncated = response.get("IsTruncated")
            # QNAP emits an empty continuation token on the terminal page.
            if (
                type(is_truncated) is not bool
                or (
                    is_truncated is False
                    and response.get("NextContinuationToken", "") != ""
                )
            ):
                raise RuntimeError("invalid source inventory")
            next_token = None
            if is_truncated is True:
                next_token = response.get("NextContinuationToken")
                if (
                    not contents
                    or type(next_token) is not str
                    or not next_token
                    or next_token in seen_continuation_tokens
                ):
                    raise RuntimeError("invalid source inventory")
            page_objects: list[tuple[str, int]] = []
            page_keys: set[str] = set()
            page_size = 0
            for item in contents:
                if type(item) is not dict:
                    raise RuntimeError("invalid source inventory")
                key = item.get("Key")
                size = item.get("Size")
                if (
                    type(key) is not str
                    or not key.startswith(prefix)
                    or key == prefix
                    or type(size) is not int
                    or size < 0
                    or key in seen_keys
                    or key in page_keys
                ):
                    raise RuntimeError("invalid source inventory")
                if size > MAX_INGEST_SIZE_BYTES:
                    raise ReindexSourceLimitExceeded(
                        "source inventory limit exceeded"
                    )
                self.document_key(memory_id, key)
                page_objects.append((key, size))
                page_keys.add(key)
                page_size += size
            if (
                len(objects) + len(page_objects) > MAX_REINDEX_SOURCE_OBJECTS
                or listed_size + page_size > MAX_REINDEX_SOURCE_TOTAL_BYTES
            ):
                # Refuse an over-limit page before any of its per-object HEADs.
                raise ReindexSourceLimitExceeded(
                    "source inventory limit exceeded"
                )
            listed_size += page_size
            seen_keys.update(page_keys)
            for key, size in page_objects:
                head = await self._dispatch(
                    self._client_v4.head_object,
                    Bucket=self._bucket,
                    Key=key,
                )
                head_size = head.get("ContentLength")
                metadata = head.get("Metadata", {})
                if (
                    type(head_size) is not int
                    or head_size < 0
                    or head_size != size
                    or type(metadata) is not dict
                    or any(
                        type(meta_key) is not str or type(meta_value) is not str
                        for meta_key, meta_value in metadata.items()
                    )
                ):
                    raise RuntimeError("invalid source inventory")
                # Keep the adapter's existing snake_case contract for both
                # legacy objects and portable HTTP metadata. Ambiguous
                # ownership/hash aliases must never be resolved by ordering.
                normalized_metadata = {}
                for meta_key, meta_value in metadata.items():
                    canonical_key = meta_key.lower().replace("-", "_")
                    if (
                        canonical_key in normalized_metadata
                        and normalized_metadata[canonical_key] != meta_value
                    ):
                        raise RuntimeError("conflicting source metadata")
                    normalized_metadata[canonical_key] = meta_value
                objects.append(
                    {
                        "key": key,
                        "uri": self.reference_for(key),
                        "size_bytes": size,
                        "metadata": normalized_metadata,
                    }
                )
            if is_truncated is True:
                continuation_token = next_token
                seen_continuation_tokens.add(continuation_token)
                continue
            break
        return objects

    @_redact_proxy_errors
    async def read_reindex_object(
        self,
        memory_id: str,
        key: str,
        expected_size: int,
    ) -> bytes:
        """Read one exact retained source without emitting its key to logs."""
        try:
            key = self.document_key(memory_id, key)
        except ValueError:
            raise PermissionError("source object is outside the memory namespace") from None
        if (
            type(expected_size) is not int
            or expected_size < 0
            or expected_size > MAX_INGEST_SIZE_BYTES
        ):
            raise ValueError("source object size is invalid")
        def read_and_close() -> bytes:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            body = response.get('Body')
            try:
                content_length = response.get('ContentLength')
                if body is None or type(content_length) is not int or content_length != expected_size:
                    raise RuntimeError('invalid source object response')
                return body.read(expected_size + 1)
            finally:
                if body is not None:
                    body.close()
        content = await self._dispatch(read_and_close)
        if type(content) is not bytes or len(content) != expected_size:
            raise RuntimeError("invalid source object response")
        return content
    
    @_redact_proxy_errors
    async def delete_prefix(self, prefix: str) -> dict:
        """Delete only one Graph document subtree, never a shared space root."""
        if type(prefix) is not str:
            raise ValueError("Invalid Graph document prefix")
        memory_id, separator, suffix = prefix.partition("/")
        if not separator or suffix != "documents/" or not VALID_MEMORY_ID.fullmatch(memory_id):
            raise ValueError("Invalid Graph document prefix")
        objects = await self.list_all_objects(prefix=prefix)
        # Validate the complete inventory against this exact memory before
        # the first DELETE, including unexpected keys returned by a backend.
        keys = [self.document_key(memory_id, obj["key"]) for obj in objects]
        result = await self.delete_objects(keys)
        return {**result, "total_found": len(objects)}
    
    @_redact_proxy_errors
    async def delete_objects(self, keys: list) -> dict:
        """
        Supprime une liste de documents Graph par leurs clés.
        
        Args:
            keys: Liste de clés S3 ou URIs
            
        Returns:
            dict avec deleted_count et errors
        """
        deleted_count = 0
        error_count = 0

        # Global orphan cleanup may span memories, but never owns Hivemind
        # data. Prevalidate the entire batch so a late bad key deletes nothing.
        document_keys = [
            self.document_key(self._parse_key(reference).split("/", 1)[0], reference)
            for reference in keys
        ]
        for key in document_keys:
            try:
                await self._dispatch(self._client.delete_object,Bucket=self._bucket, Key=key)
                deleted_count += 1
                print(f"🗑️ [S3] Deleted: {key}", file=sys.stderr)
            except ClientError as e:
                error_count += 1
                print(f"❌ [S3] Error deleting {key}: {redact_proxy_secrets(str(e))}", file=sys.stderr)
        
        return {
            "deleted_count": deleted_count,
            "error_count": error_count
        }
    
    @_redact_proxy_errors
    async def test_connection(self) -> dict:
        """
        Teste la connexion S3 en utilisant PUT/GET (compatible SigV2).
        
        Returns:
            dict avec status, bucket, message
        """
        test_key = "_health_check/test.txt"
        test_content = b"health check"
        
        try:
            # Test avec PUT/GET qui fonctionnent avec SigV2
            await self._dispatch(self._client_v2.put_object,
                Bucket=self._bucket,
                Key=test_key,
                Body=test_content,
                _memory_effect=False,
            )
            
            # Vérifier qu'on peut lire
            content = await self._dispatch(self._read_object, self._client_v2, test_key)
            
            # Nettoyer
            await self._dispatch(self._client_v2.delete_object, Bucket=self._bucket, Key=test_key,
                                 _memory_effect=False)
            
            if content == test_content:
                return {
                    "status": "ok",
                    "bucket": self._bucket,
                    "endpoint": self._endpoint_url,
                    "message": "S3 connection succeeded (PUT/GET/DELETE validated)"
                }
            else:
                return {
                    "status": "warning",
                    "bucket": self._bucket,
                    "endpoint": self._endpoint_url,
                    "message": "Connection succeeded but content validation failed"
                }
            
        except NoCredentialsError:
            return {
                "status": "error",
                "bucket": self._bucket,
                "endpoint": self._endpoint_url,
                "message": "S3 credentials are invalid or missing"
            }
        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            error_msg = e.response.get('Error', {}).get('Message', str(e))
            return {
                "status": "error",
                "bucket": self._bucket,
                "endpoint": self._endpoint_url,
                # P12-3 R7 : chemin RÉCUPÉRÉ (jamais re-levé) copié tel quel
                # par system_health — hors de portée du décorateur, redaction
                # locale du message serveur avant retour.
                "message": redact_proxy_secrets(
                    f"S3 error [{error_code}]: {error_msg}"
                )
            }
    
    @property
    def references(self) -> DocumentReferenceResolver:
        """The resolver that turns a persisted document reference into a key."""
        return DocumentReferenceResolver(native_bucket=self._bucket)

    def reference_for(self, key: str) -> str:
        """The reference persisted for a stored object (``s3://`` on this backend)."""
        return f"s3://{self._bucket}/{key}"

    def document_key(self, memory_id: str, key_or_uri: str) -> str:
        """Return the exact authorized key before a document GET/HEAD/sign."""
        return validate_document_key(memory_id, key_or_uri, self._bucket)

    def _parse_key(self, key_or_uri: str) -> str:
        """Extrait la clé S3 d'une URI ou retourne la clé directement."""
        if key_or_uri.startswith(LOGICAL_DOCUMENT_PREFIX):
            return key_or_uri[len(LOGICAL_DOCUMENT_PREFIX):]
        if key_or_uri.startswith("s3://"):
            # Format: s3://bucket/key
            parts = key_or_uri[5:].split("/", 1)
            if len(parts) == 2:
                return parts[1]
            raise ValueError(f"Invalid S3 URI: {key_or_uri}")
        return key_or_uri
    
    @staticmethod
    def _sanitize_metadata_value(value: str) -> str:
        """
        Sanitise une valeur pour les métadonnées S3 (ASCII uniquement).
        
        URL-encode les caractères non-ASCII pour compatibilité S3/Dell ECS.
        Ex: "Conditions Générales" → "Conditions%20G%C3%A9n%C3%A9rales"
        """
        try:
            value.encode('ascii')
            return value  # Déjà ASCII, pas besoin d'encoder
        except UnicodeEncodeError:
            return url_quote(value, safe='')
    
    @staticmethod
    def _guess_content_type(filename: str) -> str:
        """Devine le content-type à partir de l'extension."""
        ext = filename.lower().split('.')[-1] if '.' in filename else ''
        
        content_types = {
            'pdf': 'application/pdf',
            'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            'doc': 'application/msword',
            'txt': 'text/plain',
            'md': 'text/markdown',
            'json': 'application/json',
            'xml': 'application/xml',
            'html': 'text/html',
            'csv': 'text/csv',
            'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            'xls': 'application/vnd.ms-excel',
            'png': 'image/png',
            'jpg': 'image/jpeg',
            'jpeg': 'image/jpeg',
        }
        
        return content_types.get(ext, 'application/octet-stream')


class SQLiteStorageService(StorageService):
    """The same StorageService contract over Graph's own local SQLite file.

    Every public method is inherited: the S3 client vocabulary is served by
    ``LocalObjects``, so upload, listing, reindex inventory, retained text,
    cleanup and backup run the exact code S3 deployments run. This class only
    replaces what has no local meaning: client construction (none), reference
    format (opaque logical), presigned URLs (refused) and the health probe.
    """

    def __init__(self, settings=None, *, readonly=False):
        from hivemind_storage.sqlite import SQLiteObjectStore
        from .local_objects import LocalObjects

        settings = settings if settings is not None else get_settings()
        if settings.graph_storage_backend != "sqlite":
            raise StorageBackendUnsupportedError("storage_backend_unsupported")
        self._references = document_resolver_from_settings(settings)
        self._store = SQLiteObjectStore(
            settings.graph_sqlite_path,
            deployment_id=settings.graph_sqlite_deployment_id,
            create=settings.graph_sqlite_create,
            busy_timeout_ms=settings.graph_sqlite_busy_timeout_ms,
            readonly=readonly,
        )
        try:
            self._refuse_core_database()
        except BaseException:
            self._store.close()
            raise
        self.signature_mode = "sqlite"
        # Placeholders for the shared call vocabulary only: nothing dials them.
        self._bucket = "local-graph"
        self._endpoint_url = "sqlite"
        self._client = self._client_v2 = self._client_v4 = self._legacy_client = \
            LocalObjects(self._store)

    def _refuse_core_database(self) -> None:
        """Graph never opens Core's authority database.

        Core and Graph read the same ``.env``; pointing both at one file would let
        Graph's cleanup and listing paths touch Core state. Refuse only on positive
        evidence of Core's namespaces (``_system/`` or a space ``_meta.json``).
        """
        from hivemind_storage.sqlite import StoreError

        if self._store.list_page("_system/", limit=1)[0]:
            raise StoreError("store_foreign_namespace")
        cursor = None
        while True:
            groups, cursor = self._store.list_page("", limit=1000, delimiter="/", cursor=cursor)
            for group in groups:
                if group.is_prefix and self._store.head(group.key + "_meta.json") is not None:
                    raise StoreError("store_foreign_namespace")
            if cursor is None:
                return

    @property
    def references(self) -> DocumentReferenceResolver:
        return self._references

    def reference_for(self, key: str) -> str:
        return self._references.reference(key)

    def document_key(self, memory_id: str, key_or_uri: str) -> str:
        return self._references.key(memory_id, key_or_uri)

    async def get_signed_url(self, key_or_uri, expires_in_seconds=3600, *, memory_id):
        # A local object has no endpoint to sign for. Downloads go through the
        # authorized application path (document_get); never fabricate a URL.
        raise StorageBackendUnsupportedError("presigned_url_unsupported")

    async def _read_context_object(self, memory_id, key, expected_hash, max_bytes, deadline,
                                   *, hash_metadata='doc-hash'):
        """One bounded original read for query compatibility; no writes/retries.

        HEAD first, so an over-budget object is never loaded into memory.
        """
        from .temporal import LegacySourceError
        import time

        def read():
            if time.monotonic() >= deadline:
                raise LegacySourceError('context_budget_exceeded')
            head = self._legacy_client.head_object(Bucket=self._bucket, Key=key)
            if head['ContentLength'] > max_bytes:
                raise LegacySourceError('context_budget_exceeded')
            metadata = head.get('Metadata', {})
            for name, expected in (('memory-id', memory_id), (hash_metadata, expected_hash)):
                values = [metadata[k] for k in (name, name.replace('-', '_')) if k in metadata]
                if any(v != expected for v in values):
                    raise LegacySourceError('source_version_mismatch')
            content = self._legacy_client.get_object(Bucket=self._bucket, Key=key)['Body'].read()
            if len(content) > max_bytes or time.monotonic() >= deadline:
                raise LegacySourceError('context_budget_exceeded', len(content))
            if hashlib.sha256(content).hexdigest() != expected_hash:
                raise LegacySourceError('source_version_mismatch', len(content))
            return content

        return await self._dispatch(read)

    async def close(self):
        # Drain every owned call (cancelled callers included) before the store
        # refuses new connections, then close it off the event loop.
        from hivemind_inference.owned_calls import OwnedCalls
        if not hasattr(self, '_owned_calls'):
            self._owned_calls = OwnedCalls(role='graph')
        try:
            await self._owned_calls.close((self._client,))
        finally:
            # Even when an owned call ended unknown (close re-raises), release
            # the store: no connection may outlive its service.
            await asyncio.to_thread(self._store.close)

    async def test_connection(self) -> dict:
        """Round-trip a probe object; reports no path, key or deployment identity."""
        test_key = "_health_check/test.txt"
        test_content = b"health check"
        try:
            await self._dispatch(self._client.put_object, Bucket=self._bucket,
                                 Key=test_key, Body=test_content, _memory_effect=False)
            content = await self._dispatch(self._read_object, self._client, test_key)
            await self._dispatch(self._client.delete_object, Bucket=self._bucket,
                                 Key=test_key, _memory_effect=False)
        except ClientError as e:
            error_code = e.response.get('Error', {}).get('Code', 'Unknown')
            return {"status": "error", "bucket": self._bucket, "endpoint": self._endpoint_url,
                    "message": f"Local object store error [{error_code}]"}
        if content != test_content:
            return {"status": "warning", "bucket": self._bucket, "endpoint": self._endpoint_url,
                    "message": "Local object store readable but content validation failed"}
        return {"status": "ok", "bucket": self._bucket, "endpoint": self._endpoint_url,
                "message": "Local object store validated (PUT/GET/DELETE)"}


# Singleton pour usage global
_storage_service: Optional[StorageService] = None


def get_storage_service() -> StorageService:
    """Retourne l'instance singleton du StorageService (backend capturé une fois)."""
    global _storage_service
    if _storage_service is None:
        settings = get_settings()
        _storage_service = (SQLiteStorageService(settings)
                            if settings.graph_storage_backend == "sqlite" else StorageService())
    return _storage_service
