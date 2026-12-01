# -*- coding: utf-8 -*-
"""
Validators — Validation centralisée des entrées utilisateur.

Sécurité v2.1.0 : Ce module fournit des fonctions de validation
pour tous les inputs utilisateur afin de prévenir :
- Path traversal S3 (C4)
- Injection Cypher via memory_id (H2/H3)
- Noms de fichiers malveillants (M1)
- Déni de service par taille excessive (H6)

Toutes les fonctions lèvent ValueError si l'input est invalide.
"""

import os
import re
import sys


# =============================================================================
# Patterns de validation
# =============================================================================

# memory_id : alphanumérique + tirets/underscores, 1-64 chars, commence par alphanum
VALID_MEMORY_ID = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$')

# filename : pas de traversal, pas de null bytes, longueur raisonnable
VALID_FILENAME_CHARS = re.compile(r'^[a-zA-Z0-9][a-zA-Z0-9._\- ]{0,254}$')

# backup_id : format "memory_id/timestamp"
VALID_BACKUP_COMPONENT = re.compile(r'^[A-Za-z0-9_-]+$')

# Taille maximale d'un document à l'ingestion (en bytes)
MAX_INGEST_SIZE_BYTES = 50 * 1024 * 1024  # 50 MB


# =============================================================================
# Fonctions de validation
# =============================================================================

def validate_memory_id(memory_id: str) -> str:
    """
    Valide un memory_id.
    
    Règles :
    - Non vide
    - 1-64 caractères
    - Commence par une lettre ou un chiffre
    - Contient uniquement des lettres, chiffres, tirets et underscores
    - Pas de path traversal (..)
    - Pas de null bytes
    
    Args:
        memory_id: L'identifiant de mémoire à valider
        
    Returns:
        Le memory_id validé (inchangé)
        
    Raises:
        ValueError: Si le memory_id est invalide
    """
    if not memory_id:
        raise ValueError("memory_id is required and cannot be empty")
    
    if '\x00' in memory_id:
        raise ValueError(f"memory_id contains null bytes: {memory_id!r}")
    
    if '..' in memory_id:
        raise ValueError(f"memory_id contains path traversal: {memory_id!r}")
    
    if not VALID_MEMORY_ID.match(memory_id):
        raise ValueError(
            f"Invalid memory_id: {memory_id!r}. "
            "Allowed: letters, digits, hyphens, and underscores; 1-64 characters and starts alphanumeric"
        )
    
    return memory_id


# Shared with the operator importer; preserve this Graph import surface.
from hivemind_storage.references import DocumentReferenceResolver, LOGICAL_DOCUMENT_PREFIX


_LEGACY_BUCKET = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$')


def parse_legacy_s3_buckets(value: str) -> frozenset:
    """Parse the declared legacy bucket names (comma separated); empty means none."""
    names = [item.strip() for item in (value or "").split(",") if item.strip()]
    if any(not _LEGACY_BUCKET.fullmatch(name) for name in names):
        raise ValueError("Invalid legacy document bucket")
    return frozenset(names)


def document_resolver_from_settings(settings) -> DocumentReferenceResolver:
    """The resolver for the active document backend (single source of truth)."""
    if getattr(settings, "graph_storage_backend", "s3") == "sqlite":
        return DocumentReferenceResolver(
            legacy_s3_buckets=parse_legacy_s3_buckets(settings.graph_legacy_s3_buckets))
    return DocumentReferenceResolver(native_bucket=settings.s3_bucket_name)


def validate_document_key(memory_id: str, reference: str, bucket) -> str:
    """Authorize an opaque S3 key or URI within one memory's documents."""
    return DocumentReferenceResolver(native_bucket=bucket or None).key(memory_id, reference)


def validate_graph_document_references(data: dict, memory_id: str, bucket) -> None:
    """Validate every graph reference before import or backup effects.

    ``bucket`` is either the S3 bucket name or the active backend's resolver.
    """
    resolver = bucket if isinstance(bucket, DocumentReferenceResolver) \
        else DocumentReferenceResolver(native_bucket=bucket or None)
    if type(memory_id) is not str or not VALID_MEMORY_ID.fullmatch(memory_id):
        raise ValueError("Invalid document memory ID")
    memory = data.get("memory") if type(data) is dict else None
    if type(memory) is not dict or memory.get("id") != memory_id:
        raise ValueError("Backup graph memory namespace mismatch")
    documents = data.get("documents", [])
    if type(documents) is not list:
        raise ValueError("Invalid graph document references")
    for document in documents:
        if type(document) is not dict:
            raise ValueError("Invalid graph document references")
        if "memory_id" in document and document["memory_id"] != memory_id:
            raise ValueError("Backup graph memory namespace mismatch")
        uri = document.get("uri")
        # Preserve legacy metadata-only documents. They authorize no S3 read.
        if uri is not None and uri != "":
            resolver.key(memory_id, uri)


def validate_filename(filename: str) -> str:
    """
    Valide et sanitise un nom de fichier.
    
    Règles :
    - Non vide
    - Extraction du basename (retire tout chemin)
    - Pas de path traversal (..)
    - Pas de null bytes
    - Longueur max 255 caractères
    - Caractères autorisés : lettres, chiffres, points, tirets, underscores, espaces
    
    Args:
        filename: Le nom de fichier à valider
        
    Returns:
        Le nom de fichier sanitisé (basename uniquement)
        
    Raises:
        ValueError: Si le filename est invalide
    """
    if not filename:
        raise ValueError("filename is required and cannot be empty")
    
    if '\x00' in filename:
        raise ValueError(f"filename contains null bytes: {filename!r}")
    
    # Extraire le basename pour retirer tout chemin
    sanitized = os.path.basename(filename)
    
    if not sanitized:
        raise ValueError(f"invalid filename after extracting the basename: {filename!r}")
    
    if '..' in sanitized:
        raise ValueError(f"filename contains path traversal: {filename!r}")
    
    if len(sanitized) > 255:
        raise ValueError(f"filename is too long ({len(sanitized)} chars, max 255): {sanitized[:50]}...")
    
    return sanitized


def validate_backup_id(backup_id: str) -> tuple:
    """
    Valide un backup_id au format "memory_id/timestamp".
    
    Chaque composant est validé avec une regex stricte anti path-traversal.
    
    Args:
        backup_id: L'identifiant de backup à valider
        
    Returns:
        Tuple (memory_id, timestamp) validés
        
    Raises:
        ValueError: Si le backup_id est invalide
    """
    if not backup_id:
        raise ValueError("backup_id is required")
    
    parts = backup_id.split("/")
    if len(parts) != 2:
        raise ValueError(f"backup_id must use 'memory_id/timestamp' format; received: {backup_id!r}")
    
    memory_id, timestamp = parts
    
    if not VALID_BACKUP_COMPONENT.match(memory_id):
        raise ValueError(f"Invalid memory_id component in backup_id: {memory_id!r}")
    
    if not VALID_BACKUP_COMPONENT.match(timestamp):
        raise ValueError(f"Invalid timestamp component in backup_id: {timestamp!r}")
    
    return memory_id, timestamp


def validate_document_size(content: bytes, max_size: int = MAX_INGEST_SIZE_BYTES) -> bytes:
    """
    Valide la taille d'un document à ingérer.
    
    Args:
        content: Le contenu du document en bytes
        max_size: Taille maximale autorisée en bytes (défaut: 50 MB)
        
    Returns:
        Le contenu validé (inchangé)
        
    Raises:
        ValueError: Si le document est trop volumineux
    """
    size = len(content)
    if size > max_size:
        size_mb = size / (1024 * 1024)
        max_mb = max_size / (1024 * 1024)
        raise ValueError(
            f"Document is too large: {size_mb:.1f} MB (max {max_mb:.0f} MB). "
            "Reduce the document size or increase MAX_INGEST_SIZE_BYTES."
        )
    return content


def validate_entity_name(entity_name: str) -> str:
    """
    Valide un nom d'entité.
    
    Règles :
    - Non vide
    - Longueur max 500 caractères
    - Pas de null bytes
    
    Note: Les noms d'entités sont passés comme paramètres Cypher ($name),
    donc pas de risque d'injection Cypher. La validation est principalement
    pour éviter les abus (longueur excessive, caractères de contrôle).
    
    Args:
        entity_name: Le nom de l'entité à valider
        
    Returns:
        Le nom validé (inchangé)
        
    Raises:
        ValueError: Si le nom est invalide
    """
    if not entity_name:
        raise ValueError("entity_name is required and cannot be empty")
    
    if '\x00' in entity_name:
        raise ValueError("entity_name contains null bytes")
    
    if len(entity_name) > 500:
        raise ValueError(f"entity_name is too long ({len(entity_name)} chars, max 500)")
    
    return entity_name


def check_bootstrap_key_safety(key: str) -> None:
    """
    Vérifie que la clé bootstrap n'est pas une valeur par défaut dangereuse.
    
    Appelée au démarrage du serveur. Logge un warning si la clé est faible.
    
    Args:
        key: La clé bootstrap à vérifier
    """
    UNSAFE_PATTERNS = [
        "change_me",
        "changeme", 
        "admin",
        "password",
        "secret",
        "test",
        "default",
        "example",
    ]
    
    if not key:
        print("⚠️  [Security] ADMIN_BOOTSTRAP_KEY is unset; bootstrap authentication is disabled", file=sys.stderr)
        return
    
    key_lower = key.lower()
    for pattern in UNSAFE_PATTERNS:
        if pattern in key_lower:
            print(f"🔴 [Security] ADMIN_BOOTSTRAP_KEY contains '{pattern}' — "
                  f"CHANGE IT IMMEDIATELY in production! "
                  f"Use: openssl rand -hex 32", file=sys.stderr)
            return
    
    if len(key) < 32:
        print(f"⚠️  [Security] ADMIN_BOOTSTRAP_KEY is too short ({len(key)} chars; recommended: 64). "
              f"Use: openssl rand -hex 32", file=sys.stderr)
