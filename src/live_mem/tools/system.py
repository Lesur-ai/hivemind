# -*- coding: utf-8 -*-
"""
Outils MCP — Catégorie System (4 outils).

Outils MCP de base (transport /mcp authentifié, sans permission handler en plus) :
    - system_health : vérifie S3, LLMaaS, compte les espaces
    - system_about  : version, outils disponibles, infos système

Outil avec identité authentifiée explicite :
    - system_whoami : identité du token courant (nom, permissions, espaces)

Outil opérateur caché avec permission explicite :
    - inference_self_test : readiness profonde bornée (manage uniquement)
"""
from live_mem.auth.context import read_authority

import time

from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations


def register(mcp: MCPServer) -> int:
    """
    Enregistre les outils system sur l'instance MCP.

    Args:
        mcp: Instance MCPServer

    Returns:
        Nombre d'outils enregistrés (4)
    """

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def system_health() -> dict:
        """
        Check the health of the Hivemind service.

        Reads the latest shared dependency heartbeat without starting probes. The MCP transport requires valid authentication; this
        handler adds no permission check beyond that transport boundary.
        ``GET /health`` remains the public HTTP health probe.

        Returns:
            Overall health and per-dependency details.
        """
        from ..config import get_settings

        settings = get_settings()
        from ..core.service_health import overall_status, service_health_snapshot

        snapshot = service_health_snapshot(authenticated=True)
        all_ok = overall_status(snapshot) == "healthy"
        return {
            "status": "healthy" if all_ok else "degraded",
            "service_name": settings.mcp_server_name,
            "version": _read_version(),
            "uptime_seconds": round(time.monotonic() - _start_time, 1),
            **snapshot,
            **_local_mode_fields(),
        }

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def system_about() -> dict:
        """
        Describe the Hivemind MCP service.

        Returns the service version and the tools visible to the authenticated
        caller. The MCP transport requires valid authentication; this handler
        adds no permission check beyond that transport boundary.

        Returns:
            Service metadata and the caller's discoverable tool list.
        """
        from ..config import get_settings

        settings = get_settings()

        # Use the same permission projection as ``tools/list`` without losing
        # the authenticated ``/api/tool`` proxy path, which intentionally calls
        # handlers outside the MCP SDK request context. A lightweight plain
        # MCPServer test instance still lists its local registrations.
        from .exposure import (
            HivemindMCPServer,
            discovery_names_for_token,
            managed_discovery_names,
        )

        registered = {
            tool.name: tool for tool in mcp._tool_manager.list_tools()
        }
        if isinstance(mcp, HivemindMCPServer):
            from ..auth.context import get_effective_token_info, get_local_caller, is_managed
            from .exposure import local_discovery_names

            token_info = get_effective_token_info()
            # #1257: a managed caller sees exactly its tools/list projection;
            # LOCAL-2: a local caller sees exactly profile L.
            exposed_names = (
                local_discovery_names()
                if get_local_caller() is not None
                else (await read_authority(managed_discovery_names, token_info))
                if is_managed(token_info)
                else discovery_names_for_token(token_info)
            )
            exposed_tools = [registered[name] for name in exposed_names]
        else:
            exposed_tools = list(registered.values())
        tools = []
        for tool in exposed_tools:
            tools.append(
                {
                    "name": tool.name,
                    "description": (tool.description or "")[:100],
                }
            )

        from .short_receipts import capability
        from ..auth.context import get_effective_token_info
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()

        return {
            "status": "ok",
            "name": settings.mcp_server_name,
            "version": _read_version(),
            "description": "Shared memory layer for collaborative AI agents",
            "author": "Lesur AI",
            "documentation": "https://github.com/Lesur-ai/hivemind",
            # HM-19 fix : plateforme/kernel/version Python retirés de la réponse.
            # platform.platform() (ex "Linux-5.15.0-...-x86_64-glibc2.31") est du
            # fingerprinting d'hôte offert à tout token authentifié (read inclus),
            # utile à un attaquant pour cartographier les CVE kernel/glibc.
            "tools_count": len(tools),
            "tools": tools,
            "capabilities": {"short_write_receipts": (await read_authority(capability, get_effective_token_info()))},
            "authority_source": "store" if getattr(runtime, 'authority', None) is not None else "none",
            **_local_mode_fields(),
        }

    @mcp.tool()
    async def inference_self_test() -> dict:
        """Run the bounded deep inference readiness check.

        Requires manage permission. The check uses fixed synthetic inputs and
        the process-frozen configured roles; it accepts no caller-selected
        provider, endpoint, model, credential, prompt, or embedding content.

        Returns:
            Cached or freshly collected secret-free role readiness evidence.
        """
        # Authorization MUST precede runtime resolution or adapter access: a
        # denied caller cannot trigger provider construction or paid egress.
        from ..auth.context import check_manage_permission

        manage_err = check_manage_permission()
        if manage_err:
            return manage_err

        try:
            from ..core.inference_runtime import run_inference_self_test

            return await run_inference_self_test()
        except Exception as exc:  # noqa: BLE001 - fixed outward envelope
            _logger.warning(
                "inference_self_test failed: %s",
                type(exc).__name__,
            )
            return {
                "status": "error",
                "readiness": "not_ready",
                "evidence": "none",
                "cached": False,
                "message": "Inference self-test unavailable",
            }

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True))
    async def system_whoami() -> dict:
        """
        Describe the credential used for the current request.

        Returns the agent name, authentication type, permissions, accessible
        spaces, and available token metadata such as email and timestamps.

        Requires valid authentication with at least read permission.

        Returns:
            The current caller identity and authorization scope.
        """
        from ..auth.context import get_effective_token_info, get_local_caller

        caller = get_local_caller()
        if caller is not None:
            # LOCAL-2 (§5): honest local descriptor, never a token hash,
            # permission level, admin, bootstrap or "authenticated" state.
            return caller.descriptor()

        token_info = get_effective_token_info()
        if token_info is None:
            return {"status": "error", "message": "Authentication required"}

        result = {
            "status": "ok",
            "client_name": token_info.get("client_name", "anonymous"),
            "auth_type": token_info.get("type", "unknown"),
            "permissions": token_info.get("permissions", []),
            "allowed_spaces": token_info.get("allowed_resources", []),
        }
        result.update(_local_mode_fields())
        result['authenticated'] = True
        from ..auth.context import is_browser, is_native, listable_space_ids

        if is_native(token_info):
            # #1257: the caller's own current readable spaces, nothing about
            # other principals; rights are per space, not a v2 permission list.
            result["allowed_spaces"] = (await read_authority(listable_space_ids, token_info))
        if is_browser(token_info):
            # #1592: the signed-in person, never a credential or session secret.
            result["auth_mode"] = "browser"
            result["user_id"] = token_info.get("user_id")

        # Le hash du token authentifié est une identité de session STABLE et
        # unique (les noms de client, eux, ne le sont pas). On l'expose donc dès
        # qu'il est disponible, INDÉPENDAMMENT de l'enrichissement best-effort du
        # store ci-dessous : sinon un échec d'enrichissement (store indisponible,
        # token absent du store) priverait l'appelant du seul identifiant unique,
        # ce qui casse la frontière de confidentialité côté console
        # (cache stale-banks lié à la session — PR #159, cf. #164).
        token_hash = token_info.get("token_hash")
        if token_hash and token_info.get("type") == "token":
            result["token_hash"] = token_hash
            # Enrichissement best-effort avec les métadonnées du store S3.
            try:
                from ..core.tokens import get_token_service

                store_data = await get_token_service().list_tokens()
                for t in store_data.get("tokens", []):
                    if t.get("hash") == token_hash:
                        result["email"] = t.get("email", "")
                        result["created_at"] = t.get("created_at", "")
                        result["expires_at"] = t.get("expires_at")
                        result["last_used_at"] = t.get("last_used_at", "")
                        result["space_ids"] = t.get("space_ids", [])
                        break
            except Exception:
                pass  # Enrichissement best-effort

        # Pour le bootstrap key, indiquer clairement
        if token_info.get("type") == "bootstrap":
            result["note"] = "Bootstrap key: full admin access without an S3 token"

        return result

    return 4  # Nombre d'outils enregistrés


# ─────────────────────────────────────────────────────────────
# Helpers internes au module
# ─────────────────────────────────────────────────────────────

# Temps de démarrage pour le calcul d'uptime
_start_time = time.monotonic()


def _local_mode_fields() -> dict:
    """Mode/epoch in both directions, including the implicit on/zero state."""
    from ..core.local_mode import mode_fields
    return mode_fields()


def _read_version() -> str:
    """Lit la version depuis le fichier VERSION à la racine du projet."""
    version_file = Path(__file__).parent.parent.parent.parent / "VERSION"
    if version_file.exists():
        return version_file.read_text().strip()
    return "dev"
