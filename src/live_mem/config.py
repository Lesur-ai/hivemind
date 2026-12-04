# -*- coding: utf-8 -*-
"""
Configuration du service MCP Live Memory via pydantic-settings.

Toutes les variables sont chargées depuis :
1. Variables d'environnement (priorité haute)
2. Fichier .env (priorité basse)

Usage :
    from .config import get_settings
    settings = get_settings()
    print(settings.s3_bucket_name)
"""

import json
import logging
import re
from functools import lru_cache
from typing import Annotated

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode

from .core.models import EMBEDDED_TOKEN_SENTINEL

_logger = logging.getLogger("live_mem.config")

# P12-3 (#268) : PROXY_URL est potentiellement porteuse de credentials en
# userinfo — aucune surface (logs, erreurs de démarrage) ne doit jamais
# renvoyer la valeur brute. R5 : le délimiteur d'authority est le DERNIER
# '@' (un mot de passe peut contenir des '@' bruts) — le greedy `[^/\s]+`
# backtracke jusqu'au dernier '@' avant tout segment de chemin.
_PROXY_USERINFO_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*://)?[^/\s]+@")


def display_proxy_url(proxy_url: str) -> str:
    """Rendu log-safe d'une URL proxy : scheme://host[:port] uniquement.

    Le userinfo, le chemin, la query et le fragment ne sont jamais loggés.
    Helper partagé par le consolidateur et le StorageService (P12-3, #268).
    """
    from urllib.parse import urlsplit

    parts = urlsplit(proxy_url)
    host = parts.hostname or ""
    port = f":{parts.port}" if parts.port else ""
    return f"{parts.scheme}://{host}{port}"


# URL http(s) dans un texte libre (bornée par espace/quote) et userinfo
# jusqu'au DERNIER '@' de l'authority (R5) — miroir exact des helpers egress
# du service graph-memory embarqué.
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s\"'<>]+")
_URL_USERINFO_RE = re.compile(r"^(https?://)[^/\s]*@")

# Same grammar as core.space.SPACE_ID_REGEX; duplicated here because the
# settings module must not import the storage/space layer at startup.
_ARCHIVE_SPACE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", re.ASCII)


def _redact_one_url(match: "re.Match") -> str:
    url = match.group(0)
    url = re.split(r"[?#]", url, maxsplit=1)[0]
    return _URL_USERINFO_RE.sub(r"\1", url)


def redact_proxy_secrets(text: str) -> str:
    """Retire credentials (userinfo), query et fragment de chaque URL http(s)
    d'un message avant toute surface sortante (logs, santé, erreurs client).

    Idempotent, no-op sans secret. Miroir du helper egress du service
    graph-memory embarqué (P12-3, #268).
    """
    return _URL_IN_TEXT_RE.sub(_redact_one_url, text)


def _strip_proxy_secrets_for_echo(value: str) -> str:
    """Retire userinfo, query et fragment d'une valeur PROXY_URL invalide
    avant de l'écho dans un message d'erreur de démarrage (R3 : une query
    peut porter un ``access_token`` ; les valeurs invalides ne passent pas
    par ``urlsplit`` de façon fiable). La query/fragment est coupée AVANT le
    strip userinfo pour qu'un '@' dans la query ne dérègle pas le greedy."""
    value = re.split(r"[?#]", value, maxsplit=1)[0]
    return _PROXY_USERINFO_RE.sub(lambda m: m.group(1) or "", value)


class Settings(BaseSettings):
    """
    Configuration chargée depuis les variables d'env / .env.

    Includes startup validation that fails fast on misconfiguration.
    """

    # ─── Serveur MCP ───────────────────────────────────────────
    mcp_server_name: str = "Hivemind"
    mcp_server_host: str = "0.0.0.0"
    mcp_server_port: int = 8002
    mcp_server_debug: bool = False

    # ─── Project Mesh feature gate (public, no key material) ───
    # Only the non-secret gate enters Pydantic Settings so `.env` and process
    # environment precedence remain identical to the rest of the service.  The
    # seven enabled-mode values, especially the private key, are loaded lazily
    # into the opaque Mesh config and never become Settings fields.
    # Mesh is enabled unless the operator explicitly opts out with ``false``.
    # The remaining identity settings stay lazy and fail closed at app startup.
    hivemind_mesh_enabled: str = "true"

    @field_validator("hivemind_mesh_enabled", mode="before")
    @classmethod
    def _validate_mesh_feature_gate(cls, value: object) -> str:
        if type(value) is not str or value not in {"true", "false"}:
            raise ValueError(
                "HIVEMIND_MESH_ENABLED must be exactly 'true' or 'false'"
            )
        return value

    # ─── Local mode without auth (LOCAL-0 §2 / LOCAL-1 #755) ───
    # ``on`` (default) keeps every credential check. ``off`` is admitted only
    # with a qualified loopback ingress profile; see local_ingress.py. The two
    # local settings are kept as raw strings so that their grammar is checked
    # exactly instead of being coerced by Pydantic.
    hivemind_auth: str = "on"
    hivemind_local_ingress: str = ""
    hivemind_local_port: str = ""

    @field_validator("hivemind_auth", mode="before")
    @classmethod
    def _validate_auth_mode(cls, value: object) -> str:
        if type(value) is not str or value not in {"on", "off"}:
            raise ValueError("HIVEMIND_AUTH must be exactly 'on' or 'off'")
        return value

    # ─── Auth ──────────────────────────────────────────────────
    # Clé bootstrap pour le premier accès admin.
    # ⚠️ Changer impérativement en production !
    admin_bootstrap_key: str = "change_me_in_production"
    authority_backend: str = "sqlite"
    authority_store_path: str = "/data/core/authority.sqlite"
    authority_postgres_dsn_file: str | None = Field(default=None, repr=False, exclude=True)
    authority_postgres_schema: str = "hivemind_authority"
    authority_image_digest: str = ""
    authority_audit_prefix: str = "_system/audit/"
    auth_runtime_install_file: str | None = None
    auth_runtime_oidc_install_file: str | None = None
    # AUTH-5a OAuth authorization-server policy (closed JSON); unset keeps OAuth off.
    auth_runtime_oauth_policy_file: str | None = None
    # #1760 store-mode OIDC connection configuration (TOML path); secrets are
    # referenced (env:/sealed:), never inlined. Unset: no configured connection.
    auth_oidc_connections_file: str | None = None
    auth_browser_session_seconds: int = Field(default=2592000, ge=300, le=31536000)
    auth_browser_session_absolute_seconds: int = Field(default=7776000, ge=300, le=31536000)
    auth_browser_trusted_proxies: list[str] = Field(default_factory=list)
    auth_browser_sessions_per_user: int = Field(default=8, ge=2, le=128)
    auth_browser_sessions_total: int = Field(default=256, ge=2, le=1000)
    # #1665: how long one fresh authentication confirmation lets a browser
    # session run destructive and deployment-operator actions.
    auth_browser_step_up_seconds: int = Field(default=900, ge=60, le=3600)
    # #1571: OIDC connections explicitly using standard SSO; every other
    # connection keeps strict recent-IdP-authentication.
    auth_oidc_standard_sso_connections: list[str] = Field(default_factory=list, max_length=32)

    @field_validator("auth_oidc_standard_sso_connections")
    @classmethod
    def standard_sso_connections(cls, value):
        from hivemind_identity.values import canonical_uuid
        for connection_id in value:
            canonical_uuid(connection_id)
        if len(set(value)) != len(value):
            raise ValueError("AUTH_OIDC_STANDARD_SSO_CONNECTIONS must not repeat a connection")
        return value

    @model_validator(mode="after")
    def browser_session_capacity(self):
        if self.auth_browser_session_seconds > self.auth_browser_session_absolute_seconds:
            raise ValueError("AUTH_BROWSER_SESSION_SECONDS must not exceed AUTH_BROWSER_SESSION_ABSOLUTE_SECONDS")
        if self.auth_browser_sessions_per_user >= self.auth_browser_sessions_total:
            raise ValueError("AUTH_BROWSER_SESSIONS_TOTAL must exceed AUTH_BROWSER_SESSIONS_PER_USER")
        return self

    @field_validator("auth_browser_trusted_proxies")
    @classmethod
    def browser_proxy_networks(cls, value):
        import ipaddress
        for network in value:
            ipaddress.ip_network(network, strict=False)
        return value

    # Selection is captured by get_storage; authentication never selects storage.
    storage_backend: str = "s3"
    sqlite_path: str = ""
    sqlite_deployment_id: str = ""
    sqlite_create: bool = False
    sqlite_busy_timeout_ms: int = 2000
    # LS3: machine-only listener serving Core authority observations to Graph.
    # Opened only with SQLite; never published by the WAF or Compose.
    hivemind_internal_port: int = 8003

    # ─── S3 — Stockage objets ─────────────────────────────────
    # Live Memory supporte deux modes de signature S3 :
    #   - "dual" (défaut) : SigV2 pour PUT/GET/DELETE/COPY, SigV4 pour
    #     HEAD/LIST. Requis pour Dell ECS Cloud Temple — voir
    #     CLOUD_TEMPLE_SERVICES.md.
    #   - "sigv4" : SigV4 pour toutes les opérations. Recommandé pour
    #     MinIO, AWS S3, et tout provider S3-compatible moderne (SigV2
    #     est déprécié AWS depuis 2018 et non supporté par MinIO).
    s3_endpoint_url: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_bucket_name: str = "live-mem"
    s3_region_name: str = "fr1"
    s3_signature_mode: str = "dual"

    # ─── LLMaaS Cloud Temple ──────────────────────────────────
    # API OpenAI-compatible. L'URL INCLUT déjà /v1 — ne pas l'ajouter.
    llmaas_api_url: str = ""
    llmaas_api_key: str = ""
    llmaas_model: str = "qwen3.5:27b"
    llmaas_context_window: int = (
        131072  # Taille totale du context window du modèle (input + output)
    )
    llmaas_max_tokens: int = 16384  # Max tokens de SORTIE demandés à l'API
    llmaas_temperature: float = 0.3
    llm_model_effort: str = "low"

    # ─── Long embarqué (Graph Memory) — P7-3 / ADR-0019 ───────
    # URL INTERNE du runtime long embarqué : le hostname du service compose,
    # PAS localhost ni une IP littérale (une IP tripperait la garde SSRF).
    # Consommé par l'auto-bind interne (graph_bridge._resolve_or_embedded).
    long_embedded_url: str = "http://graph-memory:8002"
    # Secret LOCAL-ONLY présenté au runtime long embarqué. Vide par défaut :
    # résolu et persisté avant readiness (env → fichier local durable → création
    # atomique, cf. core/embedded_secret.py). JAMAIS écrit dans les métadonnées
    # partagées, commits, ou backups partagés (ADR-0010 / ADR-0012). Ne doit
    # JAMAIS valoir le sentinel (sinon le sentinel deviendrait un bearer vivant).
    long_embedded_token: str = ""
    # Fichier local durable où le token embarqué CRÉÉ au démarrage est persisté
    # en 0600 pour survivre aux redémarrages. Local-only, hors de tout espace S3.
    long_embedded_token_file: str = "/data/secrets/long_embedded_token"

    # ─── Proxy HTTP sortant ───────────────────────────────────
    # Variable custom (pas HTTP_PROXY/HTTPS_PROXY) pour ne pas affecter
    # toutes les libs Python qui lisent automatiquement les vars d'env OS.
    # Injecté manuellement dans boto3 (S3) et httpx (LLM). Le service
    # graph-memory embarqué lit la MÊME variable pour son propre egress
    # Internet (P12-3, #268). Le pont interne Hivemind→graph-memory
    # (streamable_http_client du SDK MCP 2, sur un client HTTPX2 dédié)
    # reste toujours direct.
    proxy_url: str | None = None

    @field_validator("proxy_url", mode="before")
    @classmethod
    def _normalize_proxy_url(cls, v: str | None) -> str | None:
        """Normalise proxy_url : strip whitespace, retourne None si vide.

        R4 (P12-3, #268) : le schéma est validé ICI et l'échec lève une
        RuntimeError — PAS un ValueError, que pydantic convertirait en
        ValidationError dont le rendu (``input_value=...``) et la charge
        structurée (``errors()[0]["input"]``) répètent la valeur BRUTE,
        credentials userinfo/query/fragment compris. Une RuntimeError se
        propage sans wrapping : seul notre message sanitisé existe, et le
        démarrage reste fail-closed sur toutes les routes de construction
        (get_settings, model_validate direct, env).
        """
        if v is None:
            return None
        stripped = str(v).strip()
        if not stripped:
            return None
        if not stripped.startswith(("http://", "https://")):
            raise RuntimeError(
                f"PROXY_URL must start with http:// or https://, "
                f"got '{_strip_proxy_secrets_for_echo(stripped)[:50]}'"
            )
        return stripped

    # ─── Rules par défaut ─────────────────────────────────────
    # Optional override for the default rules file. Empty uses the shipped
    # RULES/live-mem.standard.memory.bank.md in a clone or Docker /app.
    # Ex: RULES/live-mem.standard.memory.bank.md (relatif au CWD)
    # ou /app/RULES/live-mem.standard.memory.bank.md (absolu dans Docker)
    default_rules_file: str = ""
    # Personal provisioning has its own default; project rules must not leak
    # into the owner's cross-activity memory.
    personal_rules_file: str = ""

    # ─── Consolidation ────────────────────────────────────────
    # Per-call LLM timeout in seconds. The 1800 s (30 min) default allows
    # slower models to process a large bank while bounding a stalled call.
    # Bounded transient retries are configured separately below.
    consolidation_timeout: int = 1800
    # Retries after the initial call, with delays of 60/120/300 seconds.
    consolidation_transient_retries: int = 3
    # Exact GC allowlists retain the historical processing ceiling. Ordinary
    # runs consume all eligible notes in small batches; per-note size, context
    # and backend safety bounds still apply.
    consolidation_max_notes: int = 200  # Exact GC selection ceiling; ordinary runs use all eligible notes.
    # Notes per LLM batch. The internal default is 3; the deployment example
    # selects 2 explicitly through CONSOLIDATION_BATCH_SIZE, and
    # configure_dev_env.py --local writes 5 for the local profile (#2917).
    consolidation_batch_size: int = 3
    # LM2-18 fix : cooldown entre deux consolidations du même space.
    # Empêche un agent write de boucler sur bank_consolidate et de
    # saturer le budget LLM ou de monopoliser le lock du space.
    # 60s = ~1 consolidation/min/space max, largement suffisant pour
    # un flux de travail humain. Mettre à 0 pour désactiver (déconseillé).
    consolidation_cooldown_seconds: int = 60
    # Automatic admission threshold, not a processing cap. 0 disables the
    # instance default; a space can override it or inherit this value.
    auto_consolidation_threshold: int = 50

    # Issue #17 — Post-consolidation validation pass (opt-in).
    # When enabled, after each consolidated batch the server counts the
    # "claims" (numeric facts, metrics, dates, refs) in the modified bank
    # that do NOT appear in any note of the batch. The counter
    # `unattributed_claims_count` is surfaced in the bank_consolidate
    # response for observability.
    # Code-only approach (regex + pattern matching): no LLM tokens spent,
    # deterministic, easy to reason about. Some false positives are
    # possible on structurally unchanged content — see
    # _validate_unattributed_claims() for the heuristic details.
    # Disabled by default to keep existing consolidations unaffected;
    # enable for observability/CI deployments.
    consolidation_validation_enabled: bool = False
    # Cap on reported claims (only the first few are returned, to bound
    # the payload size sent back to the MCP caller).
    consolidation_validation_max_examples: int = 20



    # ─── Automatic MID maintenance (1.6.0) ────────────────────
    # Independent operator opt-outs; raw preimages remain retained either way.
    mid_auto_compact: bool = True
    mid_auto_archive: bool = True
    # #1993: exact space IDs admitted to the automatic MID-to-LONG transfer.
    # Unset (None) keeps every eligible space; an explicit [] admits none.
    # MID_AUTO_ARCHIVE=false still pauses every space. NoDecode keeps the raw
    # environment text so `null`, an empty value or malformed JSON is refused
    # instead of silently becoming the unrestricted default.
    mid_auto_archive_spaces: Annotated[list[str] | None, NoDecode] = None
    # One budget for all the LONG calls a capture makes in one projector pass.
    # It bounds those calls, not the pass: the pass holds the space's lifecycle
    # lock from its first read to its last write. The default stays at the
    # historical 60 seconds. A deployment whose LONG calls are slow raises it:
    # a capture that cannot finish its calls within the budget fails every
    # pass and never projects. A manual retry keeps its own fixed 60 seconds.
    mid_archive_projection_timeout_seconds: int = 60

    @classmethod
    def settings_customise_sources(cls, settings_cls, init_settings, env_settings,
                                   dotenv_settings, file_secret_settings):
        # python-dotenv reads a bare `MID_AUTO_ARCHIVE_SPACES` line (no `=`) as
        # None, which the source then drops as unset. For this allowlist, unset
        # means every space, so a present-but-valueless key must stop startup
        # here, before field validation can no longer tell it apart (#1993).
        loaded = getattr(dotenv_settings, "env_vars", None) or {}
        if "mid_auto_archive_spaces" in loaded and loaded["mid_auto_archive_spaces"] is None:
            raise ValueError("MID_AUTO_ARCHIVE_SPACES must be a JSON list of space IDs")
        return init_settings, env_settings, dotenv_settings, file_secret_settings

    @field_validator("mid_auto_archive_spaces", mode="before")
    @classmethod
    def _archive_spaces_text(cls, value):
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except ValueError:
                raise ValueError("MID_AUTO_ARCHIVE_SPACES must be a JSON list of space IDs") from None
            # A decoded `null` or scalar is not an absent setting.
            if not isinstance(value, list):
                raise ValueError("MID_AUTO_ARCHIVE_SPACES must be a JSON list of space IDs")
        return value

    @field_validator("mid_auto_archive_spaces")
    @classmethod
    def _archive_spaces(cls, value):
        if value is None:
            return None
        for space_id in value:
            if not _ARCHIVE_SPACE_ID_RE.fullmatch(space_id):
                raise ValueError("MID_AUTO_ARCHIVE_SPACES contains an invalid space ID")
        if len(set(value)) != len(value):
            raise ValueError("MID_AUTO_ARCHIVE_SPACES must not repeat a space ID")
        return value

    # Private instance volume; mandatory on both object backends.
    operational_directory: str = "/data/operational"

    # ─── Portal analytics history (1.7.0, ADR-0032) ───────────
    # Derived instance-local records under _system/analytics/v1/. When false
    # nothing is collected; re-enabling starts a new history for every space.
    analytics_enabled: bool = True
    # Days of analytics kept before deletion by age (31-400; 62 covers two
    # consecutive 30-day windows).
    analytics_retention_days: int = 62
    # Hourly space summaries (1.7.0, #1456): opt-in background inference over
    # completed UTC hours, stored as derived objects under _system/hourly/v1/.
    # Requires analytics; never runs with HIVEMIND_AUTH=off.
    hourly_summaries_enabled: bool = False
    # Days a derived summary may be served (1-62); sources are rechecked on read.
    hourly_summaries_retention_days: int = 30
    # Concurrent provider requests of the worker (1-4).
    hourly_summaries_concurrency: int = 1

    # Independent HTTP archive download/import capacities, per Core process.
    # Frozen at startup; creation and detached restore work retain their own guards.
    backup_transfer_concurrency: int = Field(default=1, ge=1)

    # ─── SHORT trash (1.7.0, #1211) ───────────────────────────
    # Whole days a SHORT note consumed by consolidation stays restorable,
    # counted from its entry into the trash. One value for every space.
    short_trash_retention_days: int = 30
    # Existing UTF-8 threshold is also used after successful consolidation.
    # It is not a hard size cap. COMPACT_THRESHOLD remains a removed legacy key.
    bank_file_max_size: int = (
        35000  # Universal per-file persisted UTF-8-byte advisory / compaction target
    )

    # ─── Graph Push — Volatile-file guardrail (P4-8) ──────────
    # Fichiers bank "volatils" que `graph_push` SAUTE par défaut : ce sont des
    # snapshots transitoires (focus de session, journal récent borné) que le
    # consolidateur réécrit en continu et que la compaction peut réécrire.
    # Les indexer dans Graph
    # Memory enseigne au graphe du contenu déjà périmé, et une compaction
    # ultérieure les laisse orphelins (voir
    # DESIGN/live-mem/EVOLUTION_LIVE_GRAPH_INTEGRATION.md, Vague B).
    #
    # Le filtre s'applique sur le BASENAME du relpath normalisé (après
    # bank_relpath), donc "1.MEMORY_BANK/activeContext.md" est filtré aussi.
    # Le forçage (include_volatile=True) requiert la permission 'manage' et émet
    # un audit structuré 'graph_push_volatile_optin' (tool layer). Déconseillé.
    # Clé d'env : GRAPH_PUSH_VOLATILE_FILES.
    graph_push_volatile_files: tuple[str, ...] = ("activeContext.md", "progress.md")

    # ─── S3 chiffrement at-rest (LM2-15 fix) ─────────────────
    # Si configuré, applique le header `ServerSideEncryption` sur
    # tous les `put_object`. Valeurs typiques :
    #   - "" / None : aucune (compatible Dell ECS sans SSE)
    #   - "AES256"  : SSE-S3 (chiffrement géré par S3)
    #   - "aws:kms" : SSE-KMS (clé KMS, nécessite S3_SSE_KMS_KEY_ID)
    # Sur Dell ECS Cloud Temple, le chiffrement at-rest est déjà géré
    # au niveau cluster. Cette option ajoute une couche applicative
    # explicite pour les déploiements multi-cibles (S3 AWS, MinIO).
    s3_sse: str | None = None
    s3_sse_kms_key_id: str | None = None  # Optionnel, requis si s3_sse=aws:kms

    # ─── Response limits ──────────────────────────────────────
    response_max_bytes: int = 512 * 1024  # Max response body size (512 KB)

    # Raw JSON envelope: accommodates a 50 MiB LONG document encoded in base64.
    # Keep the same default in the Caddyfile and both Compose services.
    mcp_request_max_bytes: int = 75 * 1024 * 1024

    # ─── Admin console /api/tool (ADM-05 fix) ─────────────
    api_tool_max_body_bytes: int = 1_048_576  # Max request body for /api/tool (1 MB)

    # ─── Admin console audit ring (P8-6, G1) ──────────────
    admin_audit_ring_size: int = 500  # Per-instance entries (validated 1..500)

    # extra="ignore" permet d'avoir des variables dans .env (SITE_ADDRESS, WAF_PORT)
    # qui ne sont pas déclarées dans Settings (utilisées par Docker/Caddy uniquement)
    model_config = {"env_file": ".env", "env_file_encoding": "utf-8", "extra": "ignore"}

    @model_validator(mode="after")
    def _validate_config(self) -> "Settings":
        """Semantic validation — fail fast at startup on misconfiguration."""
        errors: list[str] = []

        if self.mcp_request_max_bytes < 1:
            errors.append("MCP_REQUEST_MAX_BYTES must be a positive byte count")

        # Port range
        if not (1 <= self.mcp_server_port <= 65535):
            errors.append(
                f"MCP_SERVER_PORT={self.mcp_server_port} out of range [1, 65535]"
            )

        if self.storage_backend not in {"s3", "sqlite"}:
            errors.append("STORAGE_BACKEND must be exactly s3 or sqlite")
        if self.storage_backend == "sqlite":
            from pathlib import Path
            from uuid import UUID
            if not self.sqlite_path or not Path(self.sqlite_path).is_absolute():
                errors.append("SQLITE_PATH must be an absolute persistent file path")
            try:
                if str(UUID(self.sqlite_deployment_id)) != self.sqlite_deployment_id:
                    raise ValueError
            except ValueError:
                errors.append("SQLITE_DEPLOYMENT_ID must be a canonical UUID")
            if not 1 <= self.sqlite_busy_timeout_ms <= 10000:
                errors.append("SQLITE_BUSY_TIMEOUT_MS must be between 1 and 10000")
            if any((self.s3_endpoint_url, self.s3_access_key_id, self.s3_secret_access_key,
                    self.s3_sse, self.s3_sse_kms_key_id)):
                errors.append("SQLite requires S3 endpoint, credentials and SSE settings to be unset; migration is explicit")
            if self.hivemind_mesh_enabled != "false":
                errors.append("SQLite requires HIVEMIND_MESH_ENABLED=false")
            if (not 1 <= self.hivemind_internal_port <= 65535
                    or self.hivemind_internal_port == self.mcp_server_port):
                errors.append("HIVEMIND_INTERNAL_PORT must be a port distinct from MCP_SERVER_PORT")
        else:
            # S3: all-or-nothing (all three must be set, or none)
            s3_fields = [
                self.s3_endpoint_url,
                self.s3_access_key_id,
                self.s3_secret_access_key,
            ]
            s3_set = [bool(f) for f in s3_fields]
            if any(s3_set) and not all(s3_set):
                errors.append(
                    "S3 partially configured — set all of S3_ENDPOINT_URL, "
                    "S3_ACCESS_KEY_ID, S3_SECRET_ACCESS_KEY or none"
                )

            # S3 endpoint URL format
            if self.s3_endpoint_url and not self.s3_endpoint_url.startswith(
                ("http://", "https://")
            ):
                errors.append(
                    f"S3_ENDPOINT_URL must start with http:// or https://, "
                    f"got '{self.s3_endpoint_url[:50]}'"
                )

            # Bucket name: S3 naming rules (3-63 chars, lowercase, no underscore)
            if self.s3_bucket_name:
                import re

                if not re.match(r"^[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]$", self.s3_bucket_name):
                    _logger.warning(
                        "S3_BUCKET_NAME='%s' may not be a valid S3 bucket name",
                        self.s3_bucket_name,
                    )

            # S3 signature mode
            if self.s3_signature_mode not in ("dual", "sigv4"):
                errors.append(
                    f"S3_SIGNATURE_MODE='{self.s3_signature_mode}' invalid — "
                    "must be 'dual' (Dell ECS Cloud Temple) or 'sigv4' "
                    "(MinIO / AWS S3 / other S3-compatible providers)"
                )

        # LLM: API key without URL or vice versa
        if bool(self.llmaas_api_url) != bool(self.llmaas_api_key):
            errors.append(
                "LLMaaS partially configured — set both LLMAAS_API_URL "
                "and LLMAAS_API_KEY or neither"
            )

        # Long embarqué (P7-3) : URL http(s):// si renseignée.
        if self.long_embedded_url and not self.long_embedded_url.startswith(
            ("http://", "https://")
        ):
            errors.append(
                f"LONG_EMBEDDED_URL must start with http:// or https://, "
                f"got '{self.long_embedded_url[:50]}'"
            )
        # Fail-closed : le token embarqué ne doit JAMAIS valoir le sentinel,
        # sinon le sentinel persisté deviendrait un bearer vivant (P7-3 R3).
        if self.long_embedded_token == EMBEDDED_TOKEN_SENTINEL:
            errors.append(
                "LONG_EMBEDDED_TOKEN must not equal the reserved embedded "
                f"sentinel '{EMBEDDED_TOKEN_SENTINEL}'"
            )

        # Consolidation ranges
        if not 0 <= self.consolidation_transient_retries <= 3:
            errors.append("CONSOLIDATION_TRANSIENT_RETRIES must be between 0 and 3")
        if self.consolidation_timeout < 10:
            errors.append(
                f"CONSOLIDATION_TIMEOUT={self.consolidation_timeout} too low (min 10s)"
            )
        if self.auto_consolidation_threshold < 0:
            errors.append("AUTO_CONSOLIDATION_THRESHOLD must be >=0")
        if self.consolidation_max_notes < 1:
            errors.append(
                f"CONSOLIDATION_MAX_NOTES={self.consolidation_max_notes} must be ≥1"
            )
        if self.consolidation_batch_size < 1:
            errors.append(
                f"CONSOLIDATION_BATCH_SIZE={self.consolidation_batch_size} must be ≥1"
            )

        # Bank size advisory / compaction target (persisted UTF-8 bytes).
        if self.bank_file_max_size < 1:
            errors.append(
                "BANK_FILE_MAX_SIZE="
                f"{self.bank_file_max_size} must be ≥1 UTF-8 byte"
            )

        # Temperature range
        if not (0.0 <= self.llmaas_temperature <= 2.0):
            errors.append(
                f"LLMAAS_TEMPERATURE={self.llmaas_temperature} out of range [0.0, 2.0]"
            )

        # LLM budget coherence (P12-1) : le budget de SORTIE demandé doit
        # laisser de la place à l'input dans la fenêtre de contexte, sinon
        # chaque consolidation échoue au runtime côté provider. Fail-fast au
        # démarrage avec les deux variables et leurs valeurs effectives.
        # (La politique de positivité reste inchangée : seule la cohérence
        # output < fenêtre totale est garantie ici.)
        if self.llmaas_max_tokens >= self.llmaas_context_window:
            errors.append(
                f"LLMAAS_MAX_TOKENS={self.llmaas_max_tokens} must be strictly "
                f"less than LLMAAS_CONTEXT_WINDOW={self.llmaas_context_window} "
                "(output budget must leave room for input in the total "
                "context window)"
            )

        # Proxy URL : schéma validé au niveau CHAMP (_normalize_proxy_url,
        # RuntimeError sans écho pydantic de la valeur brute — R4). Aucune
        # valeur invalide ne peut donc atteindre ce point.

        # Response limit
        if self.response_max_bytes < 1024:
            errors.append(
                f"RESPONSE_MAX_BYTES={self.response_max_bytes} too low (min 1024)"
            )

        if not 60 <= self.mid_archive_projection_timeout_seconds <= 3600:
            errors.append(
                "MID_ARCHIVE_PROJECTION_TIMEOUT_SECONDS="
                f"{self.mid_archive_projection_timeout_seconds} out of range [60, 3600]"
            )

        if not 1 <= self.short_trash_retention_days <= 3650:
            errors.append(
                "SHORT_TRASH_RETENTION_DAYS="
                f"{self.short_trash_retention_days} out of range [1, 3650]"
            )

        if not 31 <= self.analytics_retention_days <= 400:
            errors.append(
                "ANALYTICS_RETENTION_DAYS="
                f"{self.analytics_retention_days} out of range [31, 400]"
            )

        if not 1 <= self.hourly_summaries_retention_days <= 62:
            errors.append(
                "HOURLY_SUMMARIES_RETENTION_DAYS="
                f"{self.hourly_summaries_retention_days} out of range [1, 62]"
            )

        if not 1 <= self.hourly_summaries_concurrency <= 4:
            errors.append(
                "HOURLY_SUMMARIES_CONCURRENCY="
                f"{self.hourly_summaries_concurrency} out of range [1, 4]"
            )

        # The 500-entry ceiling pairs with the ring's 900-byte hard entry
        # budget, keeping a full snapshot below the default 512 KiB response.
        if not (1 <= self.admin_audit_ring_size <= 500):
            errors.append(
                "ADMIN_AUDIT_RING_SIZE="
                f"{self.admin_audit_ring_size} out of range [1, 500]"
            )

        errors.extend(self._local_mode_errors())

        if errors:
            msg = "Configuration errors at startup:\n  - " + "\n  - ".join(errors)
            raise ValueError(msg)

        return self

    def _local_mode_errors(self) -> list[str]:
        """LOCAL-0 §2 configuration refusals; there is no warning-only path."""
        if self.hivemind_auth == "on":
            if self.hivemind_local_ingress or self.hivemind_local_port:
                return [
                    "HIVEMIND_LOCAL_INGRESS and HIVEMIND_LOCAL_PORT apply only "
                    "with HIVEMIND_AUTH=off; unset them or select off explicitly"
                ]
            return []
        errors = []
        if self.auth_browser_trusted_proxies:
            errors.append("HIVEMIND_AUTH=off accepts no forwarded proxy trust")
        if self.auth_runtime_oidc_install_file:
            errors.append(
                "HIVEMIND_AUTH=off requires no identity provider; "
                "unset AUTH_RUNTIME_OIDC_INSTALL_FILE"
            )
        if self.auth_oidc_connections_file:
            errors.append(
                "HIVEMIND_AUTH=off requires no identity provider; "
                "unset AUTH_OIDC_CONNECTIONS_FILE"
            )
        if self.auth_oidc_standard_sso_connections:
            errors.append(
                "HIVEMIND_AUTH=off requires no identity provider; "
                "unset AUTH_OIDC_STANDARD_SSO_CONNECTIONS"
            )
        if self.auth_runtime_oauth_policy_file:
            errors.append(
                "HIVEMIND_AUTH=off exposes no OAuth authorization server; "
                "unset AUTH_RUNTIME_OAUTH_POLICY_FILE"
            )
        if self.hivemind_local_ingress not in LOCAL_INGRESS_PROFILES:
            errors.append(
                "HIVEMIND_AUTH=off requires HIVEMIND_LOCAL_INGRESS to be exactly "
                "'loopback-bind' or 'container-loopback-publish'"
            )
        port = self.hivemind_local_port
        if not re.fullmatch(r"[1-9][0-9]{0,4}", port) or int(port) > 65535:
            errors.append(
                "HIVEMIND_AUTH=off requires HIVEMIND_LOCAL_PORT to be the "
                "client-facing TCP port (1-65535)"
            )
        elif port == "80":
            errors.append(
                "HIVEMIND_LOCAL_PORT=80 is not supported: local Host and Origin "
                "validation requires an explicit non-default port"
            )
        if self.hivemind_local_ingress == "loopback-bind":
            # IPv6 loopback is not qualified by LOCAL-1; names such as
            # ``localhost`` may resolve to several or non-loopback addresses.
            if self.mcp_server_host != "127.0.0.1":
                errors.append(
                    "HIVEMIND_LOCAL_INGRESS=loopback-bind requires "
                    "MCP_SERVER_HOST to be exactly 127.0.0.1"
                )
            if port != str(self.mcp_server_port):
                errors.append(
                    "HIVEMIND_LOCAL_INGRESS=loopback-bind requires "
                    "HIVEMIND_LOCAL_PORT to equal MCP_SERVER_PORT"
                )
        if self.hivemind_mesh_enabled != "false":
            errors.append(
                "HIVEMIND_AUTH=off requires Project Mesh to be disabled "
                "explicitly with HIVEMIND_MESH_ENABLED=false"
            )
        return errors


LOCAL_INGRESS_PROFILES = frozenset({"loopback-bind", "container-loopback-publish"})


@lru_cache()
def get_settings() -> Settings:
    """Singleton Settings (cached)."""
    return Settings()
