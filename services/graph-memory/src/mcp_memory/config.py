# -*- coding: utf-8 -*-
"""
Configuration centralisée du service MCP Memory.

Utilise pydantic-settings pour charger et valider la configuration
depuis les variables d'environnement ou un fichier .env.
"""

import re
from functools import lru_cache
from typing import Optional
from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _redact_userinfo_everywhere(text: str) -> str:
    """P12-3 R2/R3 (Hivemind #268) : retire userinfo, query et fragment des
    URL contenues dans un texte d'erreur.

    Les messages de ``ValidationError`` pydantic répètent la valeur d'entrée
    brute (``input_value='...'``) — TRONQUÉE par pydantic avec une ellipse,
    donc impossible à redacter morceau par morceau de façon fiable : l'écho
    ``input_value`` est caviardé en entier (il peut aussi porter d'autres
    secrets de configuration). Une PROXY_URL invalide porteuse de credentials
    (userinfo OU query ``access_token=...``) ne doit jamais fuiter dans
    l'erreur de démarrage du service.
    """
    text = re.sub(
        r"input_value=(?:'(?:[^'\\]|\\.)*'|\"(?:[^\"\\]|\\.)*\"|[^,\]]*)",
        "input_value=[redacted]",
        text,
    )
    # R5 : greedy jusqu'au DERNIER '@' de l'authority (mots de passe avec
    # '@' bruts), borné par '/', espace ou quote.
    text = re.sub(r"([a-zA-Z][a-zA-Z0-9+.-]*://)[^/\s']+@", r"\1", text)
    text = re.sub(r"(?<=')[^/'\s]+@", "", text)
    # Query/fragment d'un jeton URL avec schéma…
    text = re.sub(
        r"([a-zA-Z][a-zA-Z0-9+.-]*://[^\s'\"]*?)[?#][^\s'\"]*", r"\1", text
    )
    # …et d'une valeur quotée sans schéma (input_value='host:1080?t=x').
    return re.sub(r"(?<=')([^'\s]*?)[?#][^']*(?=')", r"\1", text)


class Settings(BaseSettings):
    """
    Configuration du service MCP Memory.
    
    Toutes les variables peuvent être définies via:
    - Variables d'environnement
    - Fichier .env à la racine du projet
    """
    
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore"
    )
    
    # =========================================================================
    # Document object backend (LS2, #1432)
    # =========================================================================
    # Graph owns a document database SEPARATE from Core's. The shared Compose
    # `.env` feeds both services, so these names are deliberately distinct from
    # Core's STORAGE_BACKEND/SQLITE_*: reusing them would silently point Graph at
    # Core's file and UUID. Selection is captured once by get_storage_service().
    graph_storage_backend: str = "s3"
    graph_sqlite_path: str = ""
    graph_sqlite_deployment_id: str = ""
    graph_sqlite_create: bool = False
    graph_sqlite_busy_timeout_ms: int = 2000
    # Reference-mapping seam consumed by the migration (LS5): legacy s3:// bucket
    # names a local backend may resolve to the same document key. Empty (default)
    # refuses every s3:// reference. It maps names only; it never fetches anything.
    graph_legacy_s3_buckets: str = ""

    # =========================================================================
    # S3 storage (required only by the s3 backend; see _validate_backend)
    # =========================================================================
    s3_endpoint_url: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_bucket_name: str = ""
    # Keep the same default as Core when the shared S3 region is omitted.
    s3_region_name: str = "fr1"

    # P7-4 (Hivemind, ADR-0019 — see THIRD_PARTY_NOTICES.md): unified token
    # authority (Model B). The embedded GM validates the SAME tokens as Hivemind
    # by reading Hivemind's token store from the shared S3 bucket. The S3
    # signature mode for that read mirrors Hivemind's own `S3_SIGNATURE_MODE`
    # env (single source of truth, read directly by the validator) — there is no
    # separate GM-only knob that could diverge and brick auth on MinIO/AWS.
    hivemind_tokens_s3_key: str = "_system/tokens.json"
    hivemind_auth_core_url: Optional[str] = None
    hivemind_auth_deployment_id: Optional[str] = None
    hivemind_auth_transport_token: Optional[str] = Field(default=None, repr=False)
    # #1796: the installer's binding, mounted read-only from the Core volume.
    hivemind_auth_env_file: Optional[str] = None
    # #2776: the authentication mode is declared, never inferred from a missing
    # binding. ``native`` (default) requires the Core binding above and refuses
    # to serve without it. ``legacy`` is the explicit, unsupported opt-in to the
    # retained 1.6 authentication (shared token file, bootstrap key, no per-space
    # scoping); it refuses a configured binding. Checked when the server starts.
    graph_auth_mode: str = "native"

    # LS3 (Hivemind #1433): Core's own STORAGE_BACKEND, read only to locate
    # Core authority (never a path or UUID). With ``sqlite`` Core's registry and
    # mode record are local to Core, so Graph observes them over Core's
    # unpublished machine listener instead of reading any bucket. Graph's
    # documents follow GRAPH_STORAGE_BACKEND (LS2). Auth mode selects neither.
    storage_backend: str = "s3"
    hivemind_core_internal_url: Optional[str] = None

    # =========================================================================
    # Inférence (P13-1C, ADR-0027 — MODIFICATION LOCALE, voir
    # THIRD_PARTY_NOTICES.md)
    # =========================================================================
    # Les profils chat/embedding sont désormais résolus par le package partagé
    # ``hivemind_inference`` : MÊMES familles INFERENCE_* / chemin legacy
    # LLMAAS_* strict que le cœur Hivemind, donc plus de vue Graph Memory qui
    # dérive (ce bloc portait ses propres défauts : autre modèle, 60000 tokens
    # de sortie, température 1.0). Les champs legacy ci-dessous restent
    # déclarés UNIQUEMENT pour que pydantic n'EXIGE plus LLMAAS_API_KEY au
    # démarrage — un déploiement configuré en INFERENCE_* n'en définit aucun —
    # et pour que les valeurs héritées d'un `.env` legacy restent parsables.
    # AUCUN client provider, aucune surface de santé et aucun dimensionnement
    # de collection ne les lit : le profil résolu est la seule autorité.
    llmaas_api_url: str = ""
    llmaas_api_key: str = ""
    llmaas_model: str = ""
    llmaas_max_tokens: int = 0
    llmaas_temperature: float = 0.0
    extraction_max_text_length: int = 950000  # Max chars du texte envoyé au LLM (défaut ~950K)
    extraction_chunk_size: int = 25000  # Max chars par chunk d'extraction graph (~6K tokens, laisse marge pour prompt+réponse)
    # Expérimental en 1.6.3 (#999) : demander au modèle d'extraction les
    # occurrences temporelles ancrées (contrat LONG temporel v1). Désactivé par
    # défaut : prompt identique à la 1.6.2 ; le texte extrait et le contexte
    # source des chunks restent conservés (origine `context_only`).
    temporal_occurrence_extraction: bool = False
    # Derived evidence for new documentary imports; no backfill on upgrade.
    documentary_observations: bool = True

    # =========================================================================
    # Embedding (compatibilité `.env` legacy uniquement — la taille de vecteur
    # effective vient du profil résolu, cf. core/inference_runtime.py)
    # =========================================================================
    llmaas_embedding_model: str = ""
    llmaas_embedding_dimensions: int = 1024

    # =========================================================================
    # Qdrant (base vectorielle)
    # =========================================================================
    qdrant_url: str = "http://qdrant:6333"
    qdrant_collection_prefix: str = "memory_"  # Préfixe pour les collections Qdrant
    
    # =========================================================================
    # Chunking sémantique
    # =========================================================================
    chunk_size: int = 500  # Taille cible en tokens par chunk
    chunk_overlap: int = 50  # Tokens de chevauchement entre chunks adjacents
    
    # =========================================================================
    # RAG — Recherche vectorielle
    # =========================================================================
    # Scores depend on the embedding model: no universal relevance cutoff.
    # An explicitly configured threshold keeps the existing opt-in behavior.
    rag_score_threshold: Optional[float] = Field(default=None, ge=-1, le=1, allow_inf_nan=False)
    rag_chunk_limit: int = 8  # Nombre max de chunks retournés par Qdrant
    
    # =========================================================================
    # Neo4j
    # =========================================================================
    neo4j_uri: str = "bolt://neo4j:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str
    neo4j_database: str = "neo4j"  # Base par défaut
    
    # =========================================================================
    # MCP Server
    # =========================================================================
    mcp_server_port: int = 8002
    mcp_server_host: str = "0.0.0.0"
    mcp_server_debug: bool = False
    mcp_server_name: str = "mcp-memory"
    mcp_request_max_bytes: int = Field(default=75 * 1024 * 1024, ge=1)
    
    # =========================================================================
    # Admin / Auth
    # =========================================================================
    admin_bootstrap_key: Optional[str] = None  # Pour créer le premier token

    # =========================================================================
    # Proxy HTTP sortant (P12-3, Hivemind #268)
    # =========================================================================
    # Vue Graph Memory de la variable Hivemind PROXY_URL (variable maison, pas
    # HTTP_PROXY/HTTPS_PROXY, pour ne jamais rerouter les bibliothèques non
    # classifiées : Qdrant, driver Neo4j, healthchecks urllib). Le .env racine
    # partagé du Compose reste l'autorité de configuration. Quand elle est
    # définie, TOUT l'egress externe du service (extraction/embeddings LLM,
    # sondes provider-health, S3 documents SigV2/SigV4, lecture du token-store
    # partagé) passe par ce proxy ; un échec proxy échoue fermé, jamais de
    # repli direct. Normalisation et schémas acceptés identiques au cœur
    # Hivemind (live_mem.config.Settings.proxy_url) : une valeur invalide
    # refuse le démarrage du service (Settings() au niveau module).
    proxy_url: Optional[str] = None

    @field_validator("proxy_url", mode="before")
    @classmethod
    def _normalize_and_validate_proxy_url(cls, v):
        """Miroir exact du contrat cœur : strip, vide → None, schéma http(s).

        L'écho de la valeur invalide retire userinfo, query et fragment
        (R2/R3 : une valeur porteuse de credentials ne doit jamais fuiter
        dans le message d'erreur de démarrage — même règle que le cœur).

        R4 : l'échec lève une RuntimeError — PAS un ValueError, que pydantic
        convertirait en ValidationError dont le rendu (``input_value=...``)
        et la charge structurée (``errors()[0]["input"]``) répètent la
        valeur BRUTE. Une RuntimeError se propage sans wrapping sur TOUTES
        les routes de construction (get_settings, ``Settings()`` direct) et
        le démarrage reste fail-closed.
        """
        if v is None:
            return None
        stripped = str(v).strip()
        if not stripped:
            return None
        if not stripped.startswith(("http://", "https://")):
            # R5 : strip jusqu'au DERNIER '@' de l'authority (un mot de passe
            # peut contenir des '@' bruts) — greedy avant tout '/'. La
            # query/fragment est coupée AVANT pour qu'un '@' dans la query ne
            # dérègle pas le greedy.
            shown = re.split(r"[?#]", stripped, maxsplit=1)[0]
            shown = re.sub(
                r"^([a-zA-Z][a-zA-Z0-9+.-]*://)?[^/\s]+@",
                lambda m: m.group(1) or "",
                shown,
            )
            raise RuntimeError(
                f"PROXY_URL must start with http:// or https://, "
                f"got '{shown[:50]}'"
            )
        return stripped
    
    # =========================================================================
    # Backup / Restore
    # =========================================================================
    s3_backup_prefix: str = "_backups"  # Préfixe S3 pour les backups
    backup_retention_count: int = 5     # Nombre max de backups conservés par mémoire (0 = illimité)
    
    # =========================================================================
    # Limites et timeouts
    # =========================================================================
    max_document_size_mb: int = 50
    extraction_timeout_seconds: int = 1800  # 30 min par appel LLM; surcharge .env conservée
    s3_upload_timeout_seconds: int = 60
    neo4j_query_timeout_seconds: int = 30

    @model_validator(mode="after")
    def _validate_backend(self):
        """Fail closed on an ambiguous document backend (no silent S3 fallback)."""
        if self.graph_storage_backend not in {"s3", "sqlite"}:
            raise ValueError("GRAPH_STORAGE_BACKEND must be exactly s3 or sqlite")
        from .core.validators import parse_legacy_s3_buckets
        legacy = parse_legacy_s3_buckets(self.graph_legacy_s3_buckets)
        if self.graph_storage_backend == "s3":
            if legacy:
                raise ValueError("GRAPH_LEGACY_S3_BUCKETS requires the sqlite backend")
            # #823 (Hivemind): no S3 server is bundled, so an empty S3 setting means
            # the shared .env was never pointed at external storage. Refuse startup
            # with the fix instead of crash-looping on an opaque storage refusal.
            # RuntimeError, like PROXY_URL above, so pydantic never echoes input.
            names = (("s3_endpoint_url", "S3_ENDPOINT_URL"), ("s3_access_key_id", "S3_ACCESS_KEY_ID"),
                     ("s3_secret_access_key", "S3_SECRET_ACCESS_KEY"), ("s3_bucket_name", "S3_BUCKET_NAME"))
            missing = [env for attr, env in names if not str(getattr(self, attr) or "").strip()]
            if missing:
                raise RuntimeError(
                    f"S3 storage is not configured: set {', '.join(missing)} to an external S3 "
                    "service that supports conditional writes (If-None-Match / If-Match). "
                    "Hivemind bundles no S3 server; see docs/DEPLOYMENT.md."
                )
            return self
        from pathlib import Path
        from uuid import UUID
        if not self.graph_sqlite_path or not Path(self.graph_sqlite_path).is_absolute():
            raise ValueError("GRAPH_SQLITE_PATH must be an absolute persistent file path")
        try:
            if str(UUID(self.graph_sqlite_deployment_id)) != self.graph_sqlite_deployment_id:
                raise ValueError
        except ValueError:
            raise ValueError("GRAPH_SQLITE_DEPLOYMENT_ID must be a canonical UUID") from None
        if not 1 <= self.graph_sqlite_busy_timeout_ms <= 10000:
            raise ValueError("GRAPH_SQLITE_BUSY_TIMEOUT_MS must be between 1 and 10000")
        if self.s3_endpoint_url or self.s3_access_key_id or self.s3_secret_access_key:
            raise ValueError("SQLite requires S3 endpoint and credentials to be unset; migration is explicit")
        return self

    @field_validator("neo4j_query_timeout_seconds")
    @classmethod
    def _validate_neo4j_query_timeout(cls, value: int) -> int:
        if value <= 0:
            raise ValueError("NEO4J_QUERY_TIMEOUT_SECONDS must be positive")
        return value

    # =========================================================================
    # Ingestion asynchrone (file de jobs in-memory best-effort)
    # =========================================================================
    ingest_max_history: int = 500          # Nombre max de jobs conservés en mémoire (trim des terminés)
    ingest_max_queued_per_memory: int = 200  # Jobs en attente max par mémoire (anti-saturation)
    ingest_max_queued_bytes: int = 300 * 1024 * 1024  # Octets décodés en file (global) avant rejet queue_full
    
    @model_validator(mode="after")
    def _validate_authority_source(self):
        """#1433: Core's STORAGE_BACKEND locates Core authority; documents use GRAPH_*.

        HIVEMIND_CORE_INTERNAL_URL is validated by the native reader's startup
        hook, before serving, so this shared-.env value never selects a store.
        """
        if self.storage_backend not in ("s3", "sqlite"):
            raise ValueError("STORAGE_BACKEND must be exactly s3 or sqlite")
        if self.graph_auth_mode not in ("native", "legacy"):
            raise ValueError("GRAPH_AUTH_MODE must be exactly native or legacy")
        return self

    @model_validator(mode="after")
    def _load_auth_env_file(self):
        """#1796: take Graph's Core binding from the installer's private file.

        The file is authoritative for the deployment and the credential: an
        environment value must be absent or identical. Only the Core URL may
        be overridden, for a Core service not named ``hivemind``.
        """
        if not self.hivemind_auth_env_file:
            return self
        values = _read_auth_env_file(self.hivemind_auth_env_file)
        for key in ("hivemind_auth_deployment_id", "hivemind_auth_transport_token"):
            current = getattr(self, key)
            if current is not None and current != values[key]:
                # RuntimeError: pydantic must not echo either value.
                raise RuntimeError(f"{key.upper()} conflicts with HIVEMIND_AUTH_ENV_FILE")
            setattr(self, key, values[key])
        if self.hivemind_auth_core_url is None:
            self.hivemind_auth_core_url = values["hivemind_auth_core_url"]
        return self

    @property
    def llmaas_base_url(self) -> str:
        """Base URL of the configured OpenAI-compatible service."""
        return self.llmaas_api_url
    
    @property
    def max_document_size_bytes(self) -> int:
        """Taille max en bytes."""
        return self.max_document_size_mb * 1024 * 1024


_AUTH_ENV_NAMES = {
    "HIVEMIND_AUTH_CORE_URL": "hivemind_auth_core_url",
    "HIVEMIND_AUTH_DEPLOYMENT_ID": "hivemind_auth_deployment_id",
    "HIVEMIND_AUTH_TRANSPORT_TOKEN": "hivemind_auth_transport_token",
}


def _read_auth_env_file(path: str) -> dict:
    """Parse exactly what ``write_graph_environment`` writes; refuse anything else.

    The file holds the transport bearer, so it must be a private regular file
    of this process's user. Errors never include its content.
    """
    import json
    import os
    import stat
    refusal = RuntimeError("HIVEMIND_AUTH_ENV_FILE is not a private installer binding")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0))
    except (OSError, ValueError, TypeError):
        raise refusal from None
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > 65536):
            raise refusal
        data = b""
        while len(data) <= 65536:
            chunk = os.read(fd, 65537 - len(data))
            if not chunk:
                break
            data += chunk
    finally:
        os.close(fd)
    values = {}
    try:
        text = data.decode("utf-8")
        if len(data) > 65536 or not text.endswith("\n"):
            raise ValueError
        for line in text[:-1].split("\n"):
            key, separator, raw = line.partition("=")
            if not separator or key not in _AUTH_ENV_NAMES or _AUTH_ENV_NAMES[key] in values:
                raise ValueError
            value = raw
            if key == "HIVEMIND_AUTH_TRANSPORT_TOKEN":
                # Inverse of the writer: JSON string with Compose '$' doubling.
                value = json.loads(raw.replace("$$", "$"))
                if type(value) is not str or json.dumps(value, ensure_ascii=False).replace("$", "$$") != raw:
                    raise ValueError
            if not value:
                raise ValueError
            values[_AUTH_ENV_NAMES[key]] = value
        if len(values) != len(_AUTH_ENV_NAMES):
            raise ValueError
    except ValueError:
        raise refusal from None
    return values


def require_s3_backend(settings) -> None:
    """Refuse an S3-only egress path under the local document backend.

    Core-local authority is observed through Core's machine listener (LS3,
    ``STORAGE_BACKEND=sqlite``); these S3 readers must refuse access in local
    document mode.
    """
    if getattr(settings, "graph_storage_backend", "s3") != "s3":
        raise RuntimeError("storage_backend_unsupported")


@lru_cache()
def get_settings() -> Settings:
    """
    Retourne l'instance de configuration (singleton).

    Utilise lru_cache pour ne charger la config qu'une seule fois.

    Usage:
        from src.mcp_memory.config import get_settings
        settings = get_settings()
        print(settings.neo4j_uri)
    """
    try:
        return Settings()
    except ValidationError as e:
        # P12-3 R2 : le démarrage reste fail-closed (l'exception se propage),
        # mais le message n'écho jamais un userinfo de PROXY_URL brut.
        # ``from None`` évite de réexposer l'erreur originale (input brut).
        raise ValueError(_redact_userinfo_everywhere(str(e))) from None


# Pour usage direct: from config import settings
settings = get_settings()
