# -*- coding: utf-8 -*-
"""Route-level allowlist for read-only Portal sessions (#598).

``POST /api/tool`` keeps the historical ADM-06 write floor for every token
holding ``write``, ``manage`` or ``admin``. A read-tier session may call only
the exact registered names below. The set is a frozen literal, not a registry
projection: registering another read tool never widens the session. Startup
validates each name against ``TOOL_EXPOSURES`` (``read`` minimum, ``read``
operation), and every handler still enforces its own guard.

Contract: ``DESIGN/hivemind/ADMIN_CONSOLE_DESIGN.md`` §7.1.4 and §17.8.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence

# Historical names, exactly as the Portal calls them; canonical twins are not
# added. Adding a name is a deliberate contract change (§7.1.4, §17.8 and
# tests/test_portal_read_only_access.py).
PORTAL_READ_ONLY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "system_whoami",
        "space_list",
        "bank_consolidation_queues",
        "space_info",
        "space_summary",  # #1514: only the synthesis_only:true projection below
        "live_read",
        "bank_list",
        "bank_read",
        "journal_query",
        "space_rules",
        "graph_status",
        "long_query",  # #1937: explicit graph selection; handler rechecks read authority.
        "ontology_list",
        "ontology_get",
        "long_document_list",
        "long_document_get",
        "long_ingest_list",
        "long_pending_list",
        "long_ingest_status",
        # #697: the statistical Dashboard reads (ADR-0032, contract §12).
        "space_activity_summary",
        "space_activity_operations",
        # #1457: Home latest activity; every source is re-authorized.
        "space_hourly_summaries",
        "space_hourly_sources",
    }
)


def portal_read_only_tool_allowed(
    token_info: Mapping[str, Any] | None, tool_name: object, arguments: object = None
) -> bool:
    """Return whether a read-tier token may call ``tool_name`` via /api/tool.

    Fails closed on a missing token, a malformed permission list, a token
    without ``read`` and any name outside the exact allowlist (no trimming or
    case folding).
    """

    if not isinstance(tool_name, str):
        return False
    from .context import is_browser, is_managed

    if tool_name == 'system_about' and is_managed(token_info):
        from ..core.auth_runtime import get_auth_runtime
        from ..tools.exposure import managed_discovery_names
        runtime = get_auth_runtime()
        if runtime is not None:
            return tool_name in managed_discovery_names(token_info)

    if is_browser(token_info):
        from .backup_authority import TOOLS
        if tool_name in TOOLS:
            return True  # Dispatch only; backup handlers re-prove current authority.

    if is_browser(token_info) and tool_name not in PORTAL_READ_ONLY_TOOL_NAMES:
        from .long_session import LEVELS
        if tool_name in LEVELS or tool_name == 'graph_push':
            return True  # Handler and the operation-bound Graph adapter decide current rights.
        # #1592: the browser session is a native identity, so its read tier is
        # the native read classification; each handler decides the current
        # per-space right. Summary generation keeps the frozen argument rule.
        from ..core.auth_maintenance import TOOLS
        if tool_name in TOOLS:
            return True  # Handler gate re-reads exact space manage; never a tier projection.
        from ..tools.exposure import ManagedAccess, browser_operator_tool, managed_access_for
        access = managed_access_for(tool_name)
        # #1612: the MID commit tools are admitted to the route; their gate and
        # handler decide the current per-space right and ticket every effect.
        # #1618: plus the closed deployment-operator tools, which reach the tool
        # gate and are there decided on the session's live operator capability.
        return ((tool_name != "space_summary" and access in (ManagedAccess.READ, ManagedAccess.COMMIT))
                or browser_operator_tool(tool_name))
    if tool_name not in PORTAL_READ_ONLY_TOOL_NAMES:
        return False
    if tool_name == "space_summary" and (
        not isinstance(arguments, Mapping) or arguments.get("synthesis_only") is not True
    ):
        return False
    if not isinstance(token_info, Mapping):
        return False
    if is_managed(token_info):
        # #1257: same frozen names; the managed gate and each handler then
        # decide on the current resource right.
        return True
    permissions = token_info.get("permissions")
    return isinstance(permissions, (list, tuple)) and "read" in permissions


def validate_portal_read_only_allowlist(registry: Sequence[Any] | None = None) -> None:
    """Fail startup unless every allowlisted name is a registered read/read tool."""

    from ..tools.exposure import (
        TOOL_EXPOSURES,
        ToolOperation,
        ToolPermission,
        exposure_by_registered_name,
    )

    by_name = exposure_by_registered_name(TOOL_EXPOSURES if registry is None else registry)
    for name in sorted(PORTAL_READ_ONLY_TOOL_NAMES):
        entry = by_name.get(name)
        if (
            entry is None
            or entry.minimum_permission is not ToolPermission.READ
            or entry.operation is not ToolOperation.READ
        ):
            raise RuntimeError(
                f"read-only Portal allowlist entry {name!r} is not a registered "
                "tool with read minimum permission and read operation"
            )
