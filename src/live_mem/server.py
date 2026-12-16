# -*- coding: utf-8 -*-
"""
Serveur MCP Hivemind — Point d'entrée principal.

Ce fichier :
1. Crée l'instance MCPServer
2. Enregistre les outils MCP via tools/ (modulaire, par catégorie)
3. Assemble la chaîne de middlewares ASGI
4. Démarre le serveur Uvicorn

Architecture des outils (enregistrement centralisé par catégorie) :
    tools/system.py → system_health, system_about, system_whoami
    tools/space.py  → space_create, space_update, space_info, ...
    tools/live.py   → live_note, live_read, live_search
    tools/bank.py   → bank_read, bank_consolidate, bank_stale_spaces, ...
    tools/graph.py  → graph_connect, graph_push, long_query, ...
    tools/backup.py → backup_create, backup_restore, ...
    tools/admin.py  → admin_create_token, admin_gc_notes, ...
    tools/access.py → token_create, space_invite_token

Usage :
    python -m live_mem.server
"""

import sys
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

from hivemind_inference.asgi_lifespan import (
    LifespanGuard,
    LifespanHooks,
    LifespanOwnership,
)
from hivemind_inference.process_window import ProcessWindowGate

from .config import get_settings, redact_proxy_secrets
from .tools.exposure import HivemindMCPServer
from .auth.context import bind_mcp_request_identity

# ─────────────────────────────────────────────────────────────
# Configuration du logging (stderr uniquement, JSON structuré)
# ─────────────────────────────────────────────────────────────


class _JsonFormatter(logging.Formatter):
    """Structured JSON log formatter for production log aggregation."""

    def format(self, record: logging.LogRecord) -> str:
        import json as _json

        entry = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        if record.exc_info and record.exc_info[0] is not None:
            entry["exception"] = self.formatException(record.exc_info)
        return _json.dumps(entry, ensure_ascii=False)


_handler = logging.StreamHandler(sys.stderr)
_handler.setFormatter(_JsonFormatter())
logging.root.addHandler(_handler)
logging.root.setLevel(logging.INFO)

# Réduire le bruit des librairies tierces
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logging.getLogger("boto3").setLevel(logging.WARNING)
logging.getLogger("botocore").setLevel(logging.WARNING)
logging.getLogger("urllib3").setLevel(logging.WARNING)
logging.getLogger("openai").setLevel(logging.WARNING)

logger = logging.getLogger("live_mem")


# =============================================================================
# Helpers internes
# =============================================================================


def _read_version() -> str:
    """Lit la version depuis le fichier VERSION à la racine du projet."""
    version_file = Path(__file__).parent.parent.parent / "VERSION"
    if version_file.exists():
        return version_file.read_text().strip()
    return "dev"


# Clés bootstrap par défaut ou triviales, refusées au démarrage.
_WEAK_BOOTSTRAP_KEYS = {"change_me_in_production", "changeme", "admin", "password", ""}


def _reject_weak_bootstrap_key(key: str) -> None:
    """Raise RuntimeError when ``ADMIN_BOOTSTRAP_KEY`` is default or weak.

    HM-01: called from ``create_app()`` (the chokepoint for every service
    entrypoint), not only from ``main()``. Otherwise an ASGI factory launch
    (``uvicorn --factory``) could start with the repository's public key and
    grant full admin access without prior knowledge.
    """
    if key in _WEAK_BOOTSTRAP_KEYS or len(key) < 32:
        raise RuntimeError(
            "ADMIN_BOOTSTRAP_KEY is missing or too weak. Set a random key of "
            "at least 32 characters in .env before starting the "
            "service (see .env.example)."
        )


# =============================================================================
# Instance MCPServer
# =============================================================================

settings = get_settings()


@asynccontextmanager
async def _lifespan(app: HivemindMCPServer) -> AsyncIterator[None]:
    """
    Gère les préflights MCP au démarrage du manager de transport.

    Les transports partagés du processus — consolidateur ET runtime d'inférence
    partagé (PROXY_URL inclus) — ne sont ni validés ni fermés ici : MCPServer
    SDK 2 entre ce contexte une fois au démarrage du manager HTTP. Les
    singletons du processus restent dans le guard ASGI extérieur : auparavant,
    attacher leur fermeture au lifespan par session de SDK 1
    faisait qu'une déconnexion client fermait les transports pour tout le
    monde. Ce cycle de vie appartient au guard ASGI extérieur, une fois au
    démarrage et une fois au shutdown du processus.
    """
    # LM2-11 : migration auth critique one-shot v1 -> v2. Elle vit dans le
    # lifespan (pas dans main()) afin de couvrir uvicorn --factory, gunicorn et
    # tous les autres entrypoints ASGI. Toute erreur bloque le démarrage :
    # servir avec un store v1 réinterprété serait une élévation de privilège.
    from .core.tokens import get_token_service
    from .core.embedded_secret import resolve_embedded_token

    from .core.auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    if runtime is not None and getattr(runtime, '_store_only', False):
        embedded_token = resolve_embedded_token(settings, generate=False)
        if not embedded_token:
            raise RuntimeError('Internal long-runtime token is unavailable')
        await runtime.authenticate(embedded_token, internal=True)
        _consumed_embedded['token'] = embedded_token
        yield
        return
    # A derived catalog must never define the scope of an IAM migration, nor
    # block startup while it rebuilds. The migration reads canonical IDs only
    # when its current registry actually requires the v1 conversion.
    token_service = get_token_service()
    migration = await token_service.migrate_empty_space_ids(None)
    logger.info(
        "Token store migration v1->v2: migrated=%d spaces=%d already=%s",
        migration.get("migrated", 0),
        migration.get("total_spaces", 0),
        migration.get("already_migrated", False),
    )

    # Issue #183 — startup/readiness invariant for the mandatory embedded long
    # runtime. Persist the local plaintext first, then confirm its reserved hash
    # is durably active. Any filesystem, token-store, revocation, or expiry
    # ambiguity blocks serving; a retry reuses the already-published file.
    embedded_token = resolve_embedded_token(settings, generate=True)
    if not embedded_token:
        raise RuntimeError(
            "The local embedded long-runtime secret is unavailable; set "
            "LONG_EMBEDDED_TOKEN or repair /data/secrets according to "
            "docs/DEPLOYMENT.md"
        )
    registration = await token_service.register_internal_long_token(embedded_token)
    if (
        registration.get("status") != "ok"
        or registration.get("current_active") is not True
    ):
        raise RuntimeError("Internal long-runtime token is inactive or unregistered")
    # D2b: the owner capture keeps exactly the bearer this startup registered.
    _consumed_embedded["token"] = embedded_token
    logger.info(
        "Embedded long credential startup preflight: registered=%s rotated_out=%d",
        registration.get("registered", False),
        registration.get("rotated_out", 0),
    )

    yield


async def _assert_local_mode_admissible() -> None:
    """Admit the configured mode against the audited authority store before serving."""
    from .core.local_mode import admit_store_mode
    from hivemind_authority.schema import open_configured
    store = open_configured(settings)
    try:
        admit_store_mode(store, settings.hivemind_auth)
    finally:
        store.close()


async def _after_core_lease(lease, *, operational, storage, mesh_pairing_service) -> None:
    """First object-store effects of Core startup, all under the held Core lease.

    OP7 (#1493): the operational binding gate runs first, so a foreign,
    re-initialized or wrongly bound store is refused before anything writes
    to it. Only then the #417 Mesh migration materializes O(1) target
    provenance (a no-op with Mesh disabled; any ambiguous retained intent
    inventory aborts startup rather than exposing an old #417 target to the
    legacy ordinary-write path), before Mesh recovery and dispatch.
    """
    import asyncio
    from .core.operational_backup import verify_binding

    async def fence():
        await asyncio.to_thread(lease.check)

    await verify_binding(operational, storage, fence=fence)
    if mesh_pairing_service is not None:
        await fence()
        await mesh_pairing_service.migrate_target_pairing_admission_anchors()


async def _close_core_process_resources() -> None:
    """Release Core resources exactly once at process shutdown."""

    from .core.consolidator import close_consolidator_if_initialized
    from .core.graph_bridge import get_graph_bridge

    try:
        await close_consolidator_if_initialized()
    finally:
        await get_graph_bridge().close_http_client()


async def _close_auth_runtime() -> None:
    from .core.auth_runtime import close_auth_runtime

    await close_auth_runtime()


async def _start_auth_runtime(*, reconcile_mesh=None, after_lease=None) -> None:
    from .core.auth_runtime import start_auth_runtime

    options = {} if reconcile_mesh is None else dict(reconcile_mesh=reconcile_mesh)
    if after_lease is not None:
        options['after_lease'] = after_lease
    await start_auth_runtime(**options)


async def _start_mid_archive_projection() -> None:
    from .core.mid_archive_projection import start_mid_archive_projector

    await start_mid_archive_projector()


async def _stop_mid_archive_projection() -> None:
    from .core.mid_archive_projection import stop_mid_archive_projector

    await stop_mid_archive_projector()


async def _start_auto_consolidation() -> None:
    from .core.mid_automation import start_auto_consolidation
    await start_auto_consolidation()


async def _stop_auto_consolidation() -> None:
    from .core.mid_automation import stop_auto_consolidation
    await stop_auto_consolidation()


async def _start_trash_retention() -> None:
    from .core.short_trash_retention import start_trash_retention
    await start_trash_retention()


async def _stop_trash_retention() -> None:
    from .core.short_trash_retention import stop_trash_retention
    await stop_trash_retention()


async def _start_service_health() -> None:
    from .core.service_health import start_service_health

    await start_service_health()


async def _stop_service_health() -> None:
    from .core.service_health import stop_service_health

    await stop_service_health()


async def _start_analytics() -> None:
    from .core.analytics import start_analytics

    await start_analytics()


async def _stop_analytics() -> None:
    from .core.analytics import stop_analytics

    await stop_analytics()


def _validate_inference_startup() -> None:
    """Resolve the shared inference configuration fail-closed, once per window.

    Registered as an ``on_startup`` hook and NOT as ``on_validate``: despite the
    name, :meth:`hivemind_inference.holder.InferenceRuntimeHolder.validate_startup`
    is not a pure check. It lowers the holder's terminal shutdown flag — it is
    the only thing that reopens the seam after a shutdown — and publishes a
    resolved runtime. `on_validate` is documented for checks that acquire
    nothing, and its failure path rolls back with ``cleanup_required=False``;
    `on_startup` is the kind the guard designates for work that takes state,
    and its failure rolls back THROUGH ``on_shutdown``.

    Declaring a startup hook also makes the ASGI lifespan mandatory
    (``lifecycle_required``), so `uvicorn --lifespan off` is refused before
    application dispatch rather than serving on an unvalidated configuration.
    """

    from .core.inference_runtime import validate_inference_startup

    validate_inference_startup()


async def _close_inference_runtime() -> None:
    """Release the shared inference runtime's owned provider transports.

    A SIBLING of ``_close_core_process_resources`` rather than a step inside
    it: the guard runs every ``on_shutdown`` entry through ``run_finalizers``,
    so neither closer can be skipped by the other's failure or cancellation.
    Exhaustive finalisation is the guard's responsibility — re-implementing it
    per service is what produced two divergent copies in the first place.
    """

    from .core.inference_runtime import close_inference_runtime_if_initialized

    await close_inference_runtime_if_initialized()


def _report_lifespan(line: str) -> None:
    logger.warning("%s", line)


# Every resource the shutdown hooks below release is process-global — the
# consolidator singleton and the shared inference runtime holder — while each
# `create_app()` builds its OWN guard with its own startup gate. This gate is
# what makes those two scopes agree.
_process_window = ProcessWindowGate(service="Hivemind")


mcp = HivemindMCPServer(
    name=settings.mcp_server_name,
    version=_read_version(),
    lifespan=_lifespan,
    middleware=[bind_mcp_request_identity],
)

# =============================================================================
# Enregistrement des outils — délégué aux modules tools/
# =============================================================================
# Chaque module tools/xxx.py expose une fonction register(mcp) -> int
# qui déclare ses outils via @mcp.tool() et retourne le nombre d'outils.

from .tools import register_all_tools  # noqa: E402

tools_count = register_all_tools(mcp)


# =============================================================================
# Assemblage ASGI — Chaîne de middlewares
# =============================================================================


_consumed_embedded = {}


def _bind_bearer_latch(latch):
    """Route startup registration to the latch of the window that now owns the process."""
    global _consumed_embedded
    _consumed_embedded = latch


def _maintenance_private(settings, latch=None):
    """File-backed Core configuration for the encrypted D2b owner capture.

    The embedded bearer is the one startup registered; the file must still
    resolve to it (resolved without generation), otherwise the capture refuses.
    A configured rules file is captured by content: Settings holds its path.
    """
    from hivemind_inference.maintenance import MaintenanceError
    from .core.embedded_secret import resolve_embedded_token
    registered = (_consumed_embedded if latch is None else latch).get("token")
    current = resolve_embedded_token(settings, generate=False)
    if registered is not None and current != registered:
        raise MaintenanceError("maintenance_configuration_changed")
    # Before this window registered anything (claim, or a startup rollback), the
    # existing credential is captured as resolved, never minted and never omitted.
    consumed = registered if registered is not None else current
    rules = None
    if settings.default_rules_file:
        with open(settings.default_rules_file, 'rb') as stream:
            data = stream.read(1024 * 1024 + 1)
        if len(data) > 1024 * 1024:
            raise ValueError('default rules file too large for capture')
        rules = data.decode('utf-8')
    return dict(long_embedded_token=consumed, default_rules=rules)


def _maintenance_consumed(mesh_config):
    """The Mesh identity this factory consumed; refuse if configuration now differs."""
    from hivemind_inference.maintenance import MaintenanceError
    if mesh_config is None:
        return dict(mesh_fingerprint=None)
    from .mesh.config import load_mesh_config, load_mesh_environment
    try:
        current = load_mesh_config(load_mesh_environment())
    except Exception:
        current = None
    if current is None or current.fingerprint != mesh_config.fingerprint:
        raise MaintenanceError("maintenance_configuration_changed")
    return dict(mesh_fingerprint=mesh_config.fingerprint)


def create_app():
    """
    Crée l'application ASGI complète avec les middlewares.

    Pile d'exécution (premier exécuté → dernier) :
        RequestId → [LocalIngress, si HIVEMIND_AUTH=off] → Auth → Metrics → Audit
        → Logging → MCPRequestLimit → ResponseLimit
        → [Mesh namespace, si activé] → StaticFiles → MCP Streamable HTTP

    Le RequestIdMiddleware génère un ID unique par requête (contextvars).
    Le MetricsMiddleware expose /metrics et collecte les compteurs.
    L'AuthMiddleware extrait le Bearer token et l'injecte dans les contextvars.
    L'AuditMiddleware émet des entrées d'audit JSON structurées.
    Le LoggingMiddleware trace les requêtes HTTP en JSON sur stderr.
    Le ResponseLimitMiddleware tronque les réponses > 512 KB (MCP exclu).
    Le MCPRequestLimitMiddleware borne le body avant le buffering du SDK.
    Le StaticFilesMiddleware sert /live, /static/*, /api/* (interface web).
    """
    # HM-01 fix : rejeter une ADMIN_BOOTSTRAP_KEY par défaut/faible ICI, dans la
    # factory ASGI — le SEUL point traversé par TOUS les entrypoints (main(),
    # `uvicorn --factory live_mem.server:create_app`, gunicorn UvicornWorker).
    # Avant, le rejet n'existait QUE dans main() ; un lancement par factory (le
    # pattern ASGI idiomatique) le contournait et démarrait avec la clé publique
    # `change_me_in_production` → compromission admin totale zéro-connaissance.
    _reject_weak_bootstrap_key(settings.admin_bootstrap_key)

    # La validation d'inférence n'est PAS répétée ici. Elle était
    # appelée à la factory parce que la faire
    # uniquement dans le handshake lifespan la rendait tributaire de
    # l'existence de ce handshake — `uvicorn --factory ... --lifespan off` ne
    # dispatche aucun scope lifespan. Le guard partagé règle ce cas
    # sans acquérir quoi que ce soit : déclarer un hook de cycle de vie rend
    # le protocole lifespan OBLIGATOIRE, et une requête arrivant sans lui est
    # refusée avant tout dispatch applicatif. Valider à la factory publierait
    # au contraire un runtime résolu hors de toute fenêtre capable de le
    # libérer. Un seul propriétaire : `LifespanHooks.on_startup`, plus bas.

    from .auth.middleware import (
        AuthMiddleware,
        LoggingMiddleware,
        StaticFilesMiddleware,
    )
    from .middleware import (
        RequestIdMiddleware,
        MetricsMiddleware,
        MCPRequestLimitMiddleware,
        ResponseLimitMiddleware,
        AuditMiddleware,
    )

    # P10-2: inspect only the strict feature flag before assembling the stack.
    # In disabled mode no Mesh module is imported and the middleware objects
    # below are constructed in the exact historical order.  Enabled-mode
    # configuration is loaded lazily and fails closed before the app is served.
    mesh_flag = settings.hivemind_mesh_enabled
    if mesh_flag not in {"true", "false"}:
        raise RuntimeError(
            "HIVEMIND_MESH_ENABLED must be exactly 'true' or 'false'"
        )
    mesh_enabled = mesh_flag == "true"
    mesh_config = None
    mesh_namespace = None
    mesh_process_lock = None
    mesh_pairing_service = None
    # The fingerprint-neutral preparation record is irreversible provenance,
    # even when Mesh is disabled after a restart. Register a core-only durable
    # GET checker before the optional Mesh imports. It resolves storage lazily,
    # performs no write/state creation, and never negative-caches across
    # processes. Enabled mode replaces it below with the strict parsed store.
    from .core.reservation_guard import (
        assert_no_active_source_preparation,
        assert_no_source_preparation_provenance,
        register_direct_local_checker,
        register_reservation_checker,
    )

    async def _core_direct_local_checker(space_id: str) -> None:
        from .core.storage import get_storage

        await assert_no_source_preparation_provenance(get_storage(), space_id)

    register_direct_local_checker(_core_direct_local_checker)

    async def _core_preparation_reservation_checker(space_id: str) -> None:
        from .core.storage import get_storage

        await assert_no_active_source_preparation(get_storage(), space_id)

    register_reservation_checker(_core_preparation_reservation_checker)

    if mesh_enabled:
        import time
        from pathlib import Path

        from .core.reservation_guard import (
            NotMembershipLeaderError,
            register_membership_recovery_leader_checker,
            register_pairing_activation_checker,
        )
        from .core.storage import get_storage
        from .mesh.config import load_mesh_config, load_mesh_environment
        from .mesh.destination import MeshDestination
        from .mesh.pairing_client import HttpPeerSender
        from .mesh.pairing_service import MeshPairingService
        from .mesh.replay import MeshProcessIdentityLock
        from .mesh.router import MeshNamespaceRouter
        from .mesh.transport import HttpPeerTransport

        mesh_config = load_mesh_config(load_mesh_environment())
        if mesh_config is None:  # Defensive: the strict flag above is true.
            raise RuntimeError("Mesh enabled configuration is unavailable")
        mesh_process_lock = MeshProcessIdentityLock(
            Path(settings.long_embedded_token_file).parent
            / "mesh-process-locks",
            mesh_config.fingerprint,
        )
        mesh_process_lock.acquire()
        mesh_namespace = MeshNamespaceRouter.is_mesh_namespace

        def _mesh_sender_factory(endpoint: str):
            # Each outbound peer call gets a fresh HTTPS transport with the full
            # P10-2 SSRF/DNS-rebinding/redirect/bounded-body defences.
            return HttpPeerSender(HttpPeerTransport(MeshDestination.parse(endpoint)))

        from .core.consolidation_queue import DeferredConsolidationQueue
        mesh_pairing_service = MeshPairingService(
            mesh_config,
            consolidation_queue=DeferredConsolidationQueue(),
            clock_ms=lambda: int(time.time() * 1000),
            sender_factory=_mesh_sender_factory,
            storage_factory=get_storage,
        )
        # Enabled mode upgrades the core-only PREPARING guard to the pairing
        # store so it also covers blank-target reservations. The wrapper defers
        # ``.store`` (and thus storage resolution) to call time.
        async def _mesh_reservation_checker(space_id: str) -> None:
            await mesh_pairing_service.assert_space_not_reserved(space_id)

        register_reservation_checker(_mesh_reservation_checker)

        # A completed preparation is not a STAGED-write reservation, but it is
        # permanent provenance: even if its Hivemind prefix is later lost, this
        # durable checker prevents the route from authorizing DIRECT_LOCAL.
        async def _mesh_direct_local_checker(space_id: str) -> None:
            await mesh_pairing_service.store.assert_direct_local_allowed(
                space_id
            )

        register_direct_local_checker(_mesh_direct_local_checker)

        # The pairing-activation fence blocks an operator epoch-advancing
        # membership mutation (re-scope / add_member) while a SOURCE pairing for
        # the space is mid-activation (promotion -> confirmed), so it cannot split
        # the source/target MembershipViews. Zero-cost no-op when Mesh is disabled.
        async def _mesh_activation_checker(
            space_id: str, ignore_pair_id: str | None
        ) -> None:
            await mesh_pairing_service.assert_no_pairing_activation(
                space_id, ignore_pair_id=ignore_pair_id
            )

        register_pairing_activation_checker(_mesh_activation_checker)

        # Mesh membership is a single-writer authority (the flock-elected leader).
        # Out-of-band membership recovery (unsafe backup_restore) must run only on
        # the leader so its roster write is serialized against pairing promotions by
        # the leader's in-process lock — a non-leader worker refuses (fail-closed),
        # closing the cross-process same-epoch-overwrite race the in-process lock
        # alone cannot. Reads the flock state held for this process's lifetime.
        # Host-scoped, exactly like the mesh router/admin 503 gate it mirrors: the
        # flock elects one leader per host; multi-HOST instances over shared storage
        # are unsupported in V1 (docs/DEPLOYMENT.md) and out of this gate's reach.
        async def _mesh_recovery_leader_checker(space_id: str) -> None:
            if getattr(mesh_process_lock, "acquired", False) is not True:
                raise NotMembershipLeaderError(space_id)

        register_membership_recovery_leader_checker(_mesh_recovery_leader_checker)

    # L'app de base est le Streamable HTTP handler du SDK MCP
    # Endpoint unique : POST/GET /mcp (remplace /sse + /messages)
    app = mcp.streamable_http_app(
        host=settings.mcp_server_host,
        max_request_body_size=settings.mcp_request_max_bytes,
    )

    # Empiler les middlewares (dernier ajouté = premier exécuté)
    # Ordre : RequestId → Auth → Metrics → Audit → Logging → MCPRequestLimit → ResponseLimit → Static → MCP
    # HM-02 fix : MetricsMiddleware est désormais APRÈS AuthMiddleware. Une requête
    # non authentifiée sur une route non-publique est court-circuitée en 401 par
    # Auth et n'atteint plus Metrics → plus de cardinalité de métriques pilotable
    # sans token (le vecteur de DoS mémoire). /metrics reste public (Auth le laisse
    # passer via PUBLIC_PATHS).
    # Audit APRÈS Auth pour que current_token_info soit encore set dans le finally d'Audit.
    # Les 401 (rejets auth) sont audités directement par AuthMiddleware.
    static_files = StaticFilesMiddleware(app)
    app = static_files
    if mesh_config is not None:
        # The peer router sits inside the existing observability/response guards
        # but ahead of Static/MCP dispatch, so malformed reserved paths cannot
        # fall through into either legacy surface.
        if mesh_process_lock is None:  # Defensive fail-closed type narrowing.
            raise RuntimeError("Mesh process lock is unavailable")
        app = MeshNamespaceRouter(
            app,
            config=mesh_config,
            process_lock=mesh_process_lock,
            pairing_service=mesh_pairing_service,
        )
        # The admin control plane (/api/admin/mesh/*) sits behind AuthMiddleware
        # (added below, so it runs first) and delegates all other paths onward.
        from .mesh.mesh_admin import MeshAdminMiddleware

        app = MeshAdminMiddleware(app, mesh_pairing_service, process_lock=mesh_process_lock)
    from .auth.graph_read import GraphReadRouter, PATH as graph_read_path, MAX_RESPONSE
    app = GraphReadRouter(app)
    from .auth.human import HumanRouter, protect_access_queries
    protect_access_queries()
    app = HumanRouter(app)
    from .auth.browser import BrowserRouter
    app = BrowserRouter(app)
    from .auth.cli_login import CliLoginRouter
    app = CliLoginRouter(app)
    from .auth.native import NativeRouter
    app = NativeRouter(app)
    from .auth.oauth import OAuthRouter
    app = OAuthRouter(app)
    from .auth.publication_page import PublicationRouter
    app = PublicationRouter(app)
    app = ResponseLimitMiddleware(app, max_bytes=settings.response_max_bytes,
                                  path_limits={graph_read_path:MAX_RESPONSE, **StaticFilesMiddleware.PORTAL_RESPONSE_LIMITS})
    app = MCPRequestLimitMiddleware(app, max_bytes=settings.mcp_request_max_bytes)
    app = LoggingMiddleware(app)
    app = AuditMiddleware(app)
    app = MetricsMiddleware(app)
    app = AuthMiddleware(app, peer_namespace=mesh_namespace)
    if settings.hivemind_auth != "off":
        from .auth.store_maintenance import MaintenanceRouter
        app = MaintenanceRouter(app)
    if settings.hivemind_auth == "off":
        # LOCAL-1 (#755): the ingress boundary runs before Auth and every
        # route; Settings already refused incompatible configurations. Under
        # ``on`` nothing below is constructed.
        from .auth.local_ingress import (
            LocalIngressMiddleware,
            assert_container_profile_marker,
        )

        if mesh_config is not None:  # Defensive: Settings refuses this pair.
            raise RuntimeError("HIVEMIND_AUTH=off cannot mount Project Mesh")
        assert_container_profile_marker(settings.hivemind_local_ingress)
        app = LocalIngressMiddleware(
            app,
            profile=settings.hivemind_local_ingress,
            port=int(settings.hivemind_local_port),
        )

    from .auth.mode_context import ModeContextMiddleware
    app = ModeContextMiddleware(app)
    app = RequestIdMiddleware(app)
    if settings.storage_backend == "sqlite":
        # LS3 (#1433): Graph's authority observations, only on the unpublished
        # machine socket bound by main(); the public stack never serves them.
        from .auth.machine_observation import InternalListenerRouter, MachineObservationApp
        app = InternalListenerRouter(app, MachineObservationApp(), settings.hivemind_internal_port)


    # Outermost process owner. The consolidator transport and the shared
    # inference runtime are both lazy and process-scoped, so the guard also
    # refuses `--lifespan off` before request code can acquire either.
    #
    # The process window uses the guard's dedicated synchronous ownership
    # phase: pure validation remains pure, and a refused overlapping factory
    # runs no shutdown hook. Every process-global hook is owner-guarded.
    # Release is deliberately NOT a finalizer; the guard emits it only after a
    # fully cleaned startup rollback or a completely clean shutdown. Any close
    # failure, cancellation, inner death, or quarantine retains the slot and
    # requires process recycle.
    window = _process_window.new_window()
    from .core import storage as storage_module, consolidation_queue
    async def start_owned_auth():
        async def reconcile_mesh():
            from .core.auth_runtime import get_auth_runtime
            from .mesh.authority_store import recover_pending
            runtime = get_auth_runtime()
            if runtime is not None and getattr(runtime, 'authority', None) is not None:
                await recover_pending(runtime, mesh_pairing_service)
        options = {} if mesh_pairing_service is None else dict(reconcile_mesh=reconcile_mesh)
        # OP7 (#1493): the binding gate runs once the Core lease is held and
        # before authority recovery, reconciliation, snapshots or exports start.
        options['after_lease'] = after_core_lease
        await _start_auth_runtime(**options)
    async def bind_operator_configuration():
        from .core.configuration import bind_mesh_config, bind_portal_config
        bind_mesh_config(mesh_config)
        bind_portal_config(static_files._portal_probe_enabled)
    from .core.operational import OperationalRuntime
    operational = OperationalRuntime(settings)
    async def after_core_lease(lease):
        # OP7 (#1493): the mesh process identity lock is already held above.
        await _after_core_lease(lease, operational=operational, storage=storage_module.get_storage(),
                                mesh_pairing_service=mesh_pairing_service)
    from .core.core_catalog import CoreCatalog
    catalog = None
    # OP3: the LONG/lane producers ride the catalog's lifecycle (same store, one
    # hook list): started after it so they can register with it, stopped before
    # it closes so queue-drain notices still land.
    from .core.operational_observers import OperationalObservers
    observers = None
    async def start_catalog():
        nonlocal catalog, observers
        catalog = CoreCatalog(operational, storage_module.get_storage())
        await catalog.start()
        observers = OperationalObservers(operational)
        await observers.start()
    async def stop_catalog():
        try:
            if observers is not None:
                await observers.close()
        finally:
            if catalog is not None:
                await catalog.close()
    # Available to future OP consumers without a lazy second owner or IAM cache.
    async def close_jobs():
        if consolidation_queue._queue_service is not None:
            await consolidation_queue._queue_service.close()
            consolidation_queue._queue_service = None
    async def close_storage():
        if storage_module._storage is not None:
            try:
                await storage_module._storage.close_exact_io()
            finally:
                await storage_module._storage.close_legacy_io()
            storage_module._storage = None
    app = LifespanGuard(
        app,
        name="hivemind-core",
        hooks=LifespanHooks(
            ownership=LifespanOwnership(
                reserve=window.claim,
                release_reusable=window.release,
            ),
            on_startup=(
                window.guard(_assert_local_mode_admissible),
                window.guard(_validate_inference_startup),
                window.guard(bind_operator_configuration),
                window.guard(operational.start),
                window.guard(start_owned_auth),
                window.guard(start_catalog),
                window.guard(_start_service_health),
                window.guard(_start_mid_archive_projection),
                window.guard(_start_analytics),
                window.guard(_start_auto_consolidation),
                window.guard(_start_trash_retention),
            ),
            on_shutdown=(window.guard(_stop_trash_retention),
                window.guard(_stop_auto_consolidation),
                window.guard(_stop_service_health),
                window.guard(close_jobs),
                window.guard(_stop_mid_archive_projection),
                window.guard(_stop_analytics),
                window.guard(stop_catalog),
                window.guard(operational.close),
                window.guard(_close_auth_runtime),
                window.guard(_close_core_process_resources),
                window.guard(_close_inference_runtime),
                window.guard(close_storage),
            ),
        ),
        redact=redact_proxy_secrets,
        report=_report_lifespan,
    )

    return app


# =============================================================================
# Point d'entrée
# =============================================================================


def main():
    """Démarre le serveur MCP Hivemind."""
    import uvicorn

    version = _read_version()

    # Apply the same fail-closed gate as the ASGI factory so every supported
    # entrypoint enforces the documented minimum before binding a socket.
    try:
        _reject_weak_bootstrap_key(settings.admin_bootstrap_key)
    except RuntimeError as exc:
        logger.critical(
            "⛔ %s",
            exc,
        )
        sys.exit(1)

    # Lister les outils disponibles et les grouper par catégorie
    tools = mcp._tool_manager.list_tools()
    tool_names = [t.name for t in tools]

    # Tier-canonical aliases (short_/mid_/long_) are bucketed next to their
    # historical engine so the enumerated listing sums to the header count (#22).
    categories = {
        "System": [n for n in tool_names if n.startswith("system_")],
        "Space": [n for n in tool_names if n.startswith("space_")],
        "Live": [n for n in tool_names if n.startswith("live_")],
        "Short": [n for n in tool_names if n.startswith("short_")],
        "Bank": [n for n in tool_names if n.startswith("bank_")],
        "Mid": [n for n in tool_names if n.startswith("mid_")],
        "Graph": [n for n in tool_names if n.startswith("graph_")],
        "Long": [n for n in tool_names if n.startswith("long_")],
        "Backup": [n for n in tool_names if n.startswith("backup_")],
        "Admin": [n for n in tool_names if n.startswith("admin_")],
        "Token": [n for n in tool_names if n.startswith("token_")],
    }

    # Construire les lignes de contenu de la bannière
    content_lines = []
    content_lines.append(f"  Hivemind MCP Server v{version}")
    content_lines.append("")
    content_lines.append(f"  🔧 {len(tool_names)} MCP tools:")
    for cat, names in categories.items():
        if names:
            content_lines.append(f"     {cat:7s}: {', '.join(names)}")
    content_lines.append("")
    host = settings.mcp_server_host
    port = settings.mcp_server_port
    content_lines.append(f"  🌐 http://{host}:{port}")
    content_lines.append(f"  📡 http://{host}:{port}/mcp")
    content_lines.append(f"  🖥️  http://{host}:{port}/live")

    # Calculer la largeur du cadre (largeur max + marges)
    # Note : les emoji comptent pour 2 colonnes en affichage terminal
    def _display_len(s: str) -> int:
        """Longueur d'affichage (emoji/wide chars = 2 colonnes)."""
        import unicodedata

        length = 0
        for ch in s:
            eaw = unicodedata.east_asian_width(ch)
            if eaw in ("W", "F"):
                length += 2
            elif unicodedata.category(ch).startswith("So"):
                # Symboles (emoji non-CJK comme 🔧🌐📡)
                length += 2
            else:
                length += 1
        return length

    inner_width = max(_display_len(line) for line in content_lines) + 2
    inner_width = max(inner_width, 50)  # Minimum 50 colonnes

    # Construire la bannière avec cadre
    sep = "═" * inner_width
    banner = f"\n╔{sep}╗\n"
    for i, line in enumerate(content_lines):
        pad = inner_width - _display_len(line)
        banner += f"║{line}{' ' * pad}║\n"
        # Séparateur après le titre
        if i == 0:
            banner += f"╠{sep}╣\n"
    banner += f"╚{sep}╝\n"

    print(banner, file=sys.stderr)

    # Créer l'app ASGI avec middlewares et démarrer Uvicorn
    app = create_app()

    options = dict(
        host=settings.mcp_server_host,
        port=settings.mcp_server_port,
        log_level="warning",  # Uvicorn en mode silencieux (on log via middleware)
        # Keep the socket peer and transport intact for the explicit browser
        # proxy boundary and LOCAL-0 checks. Application code owns that trust.
        proxy_headers=False,
    )
    if settings.storage_backend != "sqlite":
        uvicorn.run(app, **options)
        return
    # LS3 (#1433): one server, one lifespan, two sockets. The WAF and Compose
    # publish only the first; the router keys on the accepting socket.
    config = uvicorn.Config(app, **options)
    internal = uvicorn.Config(app, **dict(options, port=settings.hivemind_internal_port))
    server = uvicorn.Server(config)
    try:
        server.run(sockets=[config.bind_socket(), internal.bind_socket()])
    except KeyboardInterrupt:
        pass
    # Same startup-failure exit as uvicorn.run for the single-process server.
    if not server.started:
        from uvicorn.main import STARTUP_FAILURE
        sys.exit(STARTUP_FAILURE)


if __name__ == "__main__":
    main()
