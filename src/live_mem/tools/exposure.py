# -*- coding: utf-8 -*-
"""Fail-closed MCP exposure registry and request-scoped discovery projection.

The complete compatibility surface remains registered and callable.  This
module only controls which canonical agent-core names are advertised by
``tools/list``; call-time authorization remains in the existing tool handlers.

P10-1 contract: ``DESIGN/hivemind/P10_MCP_DISCOVERY_CONTRACT.md``.
"""

from __future__ import annotations
from live_mem.auth.context import read_authority

import re
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Mapping, Sequence

from mcp.server.mcpserver import MCPServer
from mcp.types import Tool as MCPTool


class ToolAudience(StrEnum):
    """Who should see a tool in regular MCP discovery."""

    AGENT_CORE = "agent_core"
    OPERATOR = "operator"


class ToolPermission(StrEnum):
    """Lowest permission relevant to the registry entry."""

    PUBLIC = "public"
    READ = "read"
    WRITE = "write"
    MANAGE = "manage"
    ADMIN = "admin"


class ToolOperation(StrEnum):
    """Whether the handler is observational or may mutate state."""

    READ = "read"
    MUTATION = "mutation"


@dataclass(frozen=True, slots=True)
class ToolExposure:
    """One canonical tool plus every compatibility name for its handler."""

    canonical_name: str
    aliases: tuple[str, ...]
    audience: ToolAudience
    minimum_permission: ToolPermission
    operation: ToolOperation
    space_scope_argument: str | None = None


def _entry(
    canonical_name: str,
    *,
    aliases: tuple[str, ...] = (),
    audience: ToolAudience,
    permission: ToolPermission,
    operation: ToolOperation,
    space_scope_argument: str | None = None,
) -> ToolExposure:
    return ToolExposure(
        canonical_name=canonical_name,
        aliases=aliases,
        audience=audience,
        minimum_permission=permission,
        operation=operation,
        space_scope_argument=space_scope_argument,
    )


_CORE = ToolAudience.AGENT_CORE
_OPERATOR = ToolAudience.OPERATOR
_PUBLIC = ToolPermission.PUBLIC
_READ = ToolPermission.READ
_WRITE = ToolPermission.WRITE
_MANAGE = ToolPermission.MANAGE
_ADMIN = ToolPermission.ADMIN
_R = ToolOperation.READ
_M = ToolOperation.MUTATION


# Order is wire-significant for deterministic tools/list responses. Agent-core
# entries precede the hidden operator/compatibility entries, which stay
# registered and callable by exact name.
TOOL_EXPOSURES: tuple[ToolExposure, ...] = (
    # read discovery
    _entry("system_about", audience=_CORE, permission=_PUBLIC, operation=_R),
    _entry("system_health", audience=_CORE, permission=_PUBLIC, operation=_R),
    _entry("system_whoami", audience=_CORE, permission=_READ, operation=_R),
    _entry("space_list", audience=_CORE, permission=_READ, operation=_R),
    _entry(
        "space_info",
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "space_rules",
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "space_summary",
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "short_read",
        aliases=("live_read",),
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "short_search",
        aliases=("live_search",),
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "mid_list",
        aliases=("bank_list",),
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "mid_read",
        aliases=("bank_read",),
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "mid_read_all",
        aliases=("bank_read_all",),
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry("journal_query", audience=_CORE, permission=_READ, operation=_R, space_scope_argument="space_id"),
    # #1211: explicit recovery of SHORT notes consumed by consolidation.
    _entry("short_trash_list", audience=_CORE, permission=_READ, operation=_R, space_scope_argument="space_id"),
    _entry("short_trash_read", audience=_CORE, permission=_READ, operation=_R, space_scope_argument="space_id"),
    _entry(
        "bank_consolidation_queues",
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_ids",
    ),
    _entry(
        "bank_consolidation_status",
        audience=_CORE,
        permission=_READ,
        operation=_R,
    ),
    _entry(
        "bank_stale_spaces",
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_ids",
    ),
    _entry(
        "long_query",
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_status",
        aliases=("graph_status",),
        audience=_CORE,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    # write discovery additions
    _entry(
        "short_note",
        aliases=("live_note",),
        audience=_CORE,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_push",
        aliases=("graph_push",),
        audience=_CORE,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    # write discovery addition restored by the P10 regression correction:
    # own-note consolidation has always had a write runtime floor.
    _entry(
        "mid_consolidate",
        aliases=("bank_consolidate",),
        audience=_CORE,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry("short_trash_restore", audience=_CORE, permission=_WRITE, operation=_M, space_scope_argument="space_id"),
    # manage discovery additions; admin deliberately adds none
    _entry(
        "long_ingest",
        audience=_CORE,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "space_create",
        audience=_CORE,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry("token_create", audience=_CORE, permission=_MANAGE, operation=_M),
    _entry(
        "space_invite_token",
        audience=_CORE,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    # Hidden operator / compatibility surface
    # ACCESS-2 is advertised only by current managed user-linked discovery.
    _entry("space_personal", audience=_OPERATOR, permission=_READ, operation=_M),
    # PUB-1 (#714) is advertised only by managed discovery; handlers revalidate current authority.
    _entry("publication_draft", audience=_OPERATOR, permission=_WRITE, operation=_M),
    _entry("publication_revise", audience=_OPERATOR, permission=_WRITE, operation=_M),
    _entry("publication_submit", audience=_OPERATOR, permission=_WRITE, operation=_M),
    _entry("publication_cancel", audience=_OPERATOR, permission=_WRITE, operation=_M),
    _entry("publication_apply", audience=_OPERATOR, permission=_WRITE, operation=_M),
    _entry("publication_get", audience=_OPERATOR, permission=_READ, operation=_R),
    _entry("publication_list", audience=_OPERATOR, permission=_READ, operation=_R),
    _entry("publication_review", audience=_OPERATOR, permission=_MANAGE, operation=_M),
    _entry(
        "publication_policy_get",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "publication_policy_set",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "space_update",
        audience=_OPERATOR,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "space_update_rules",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "space_auto_consolidation",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "space_export",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "space_delete",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "mid_write",
        aliases=("bank_write",),
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "mid_delete",
        aliases=("bank_delete",),
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "bank_repair",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "mid_archive_retry",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "bank_compact",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_connect",
        aliases=("graph_connect",),
        audience=_OPERATOR,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_disconnect",
        aliases=("graph_disconnect",),
        audience=_OPERATOR,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_reindex",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_archive_reindex",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "ontology_list",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_ontology_set", audience=_OPERATOR, permission=_MANAGE,
        operation=_M, space_scope_argument="space_id",
    ),
    _entry(
        "ontology_get",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "ontology_validate",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_ingest_async",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_ingest_status",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_ingest_list",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_pending_list",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_ingest_cancel",
        audience=_OPERATOR,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_document_list",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "long_document_get",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry(
        "inference_self_test",
        audience=_OPERATOR,
        permission=_MANAGE,
        operation=_M,
    ),
    _entry(
        "backup_create",
        audience=_OPERATOR,
        permission=_WRITE,
        operation=_M,
        space_scope_argument="space_id",
    ),
    _entry(
        "backup_list",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
    _entry("backup_restore", audience=_OPERATOR, permission=_MANAGE, operation=_M),
    _entry("backup_download", audience=_OPERATOR, permission=_READ, operation=_R),
    _entry("backup_delete", audience=_OPERATOR, permission=_MANAGE, operation=_M),
    _entry("admin_configuration", audience=_OPERATOR, permission=_ADMIN, operation=_R),
    _entry("admin_audit_recent", audience=_OPERATOR, permission=_ADMIN, operation=_R),
    _entry("admin_create_token", audience=_OPERATOR, permission=_ADMIN, operation=_M),
    _entry("admin_list_tokens", audience=_OPERATOR, permission=_ADMIN, operation=_R),
    _entry("admin_revoke_token", audience=_OPERATOR, permission=_ADMIN, operation=_M),
    _entry("admin_delete_token", audience=_OPERATOR, permission=_ADMIN, operation=_M),
    _entry("admin_purge_tokens", audience=_OPERATOR, permission=_ADMIN, operation=_M),
    _entry("admin_update_token", audience=_OPERATOR, permission=_ADMIN, operation=_M),
    _entry(
        "admin_bulk_update_tokens",
        audience=_OPERATOR,
        permission=_ADMIN,
        operation=_M,
    ),
    _entry(
        "admin_gc_notes",
        audience=_OPERATOR,
        permission=_ADMIN,
        operation=_M,
        space_scope_argument="space_id",
    ),
    # #697 (ADR-0032): permission-scoped analytics reads, callable and not
    # advertised in agent-core discovery.
    _entry(
        "space_activity_summary",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_ids",
    ),
    _entry(
        "space_activity_operations",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_ids",
    ),
    # #1457: authorized newest-ten hourly summaries and their sources,
    # callable and not advertised in agent-core discovery.
    _entry(
        "space_hourly_summaries",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_ids",
    ),
    _entry(
        "space_hourly_sources",
        audience=_OPERATOR,
        permission=_READ,
        operation=_R,
        space_scope_argument="space_id",
    ),
)


DISCOVERY_SCHEMA_BUDGET_BYTES = 64 * 1024

_PERMISSION_RANK: Mapping[ToolPermission, int] = MappingProxyType(
    {
        ToolPermission.PUBLIC: 0,
        ToolPermission.READ: 1,
        ToolPermission.WRITE: 2,
        ToolPermission.MANAGE: 3,
        ToolPermission.ADMIN: 4,
    }
)

# Independent frozen projection: validation compares the mutable registry seam
# against these P10-0 literals so an audience/floor/order edit fails startup.
_FROZEN_READ_NAMES = (
    "system_about",
    "system_health",
    "system_whoami",
    "space_list",
    "space_info",
    "space_rules",
    "space_summary",
    "short_read",
    "short_search",
    "mid_list",
    "mid_read",
    "mid_read_all",
    "journal_query",
    "short_trash_list",
    "short_trash_read",
    "bank_consolidation_queues",
    "bank_consolidation_status",
    "bank_stale_spaces",
    "long_query",
    "long_status",
)
_FROZEN_WRITE_NAMES = _FROZEN_READ_NAMES + (
    "short_note",
    "long_push",
    "mid_consolidate",
    "short_trash_restore",
    "long_ingest",
)
_FROZEN_MANAGE_NAMES = _FROZEN_WRITE_NAMES + (
    "space_create",
    "token_create",
    "space_invite_token",
)
DISCOVERY_NAMES_BY_PERMISSION: Mapping[ToolPermission, tuple[str, ...]] = (
    MappingProxyType(
        {
            ToolPermission.READ: _FROZEN_READ_NAMES,
            ToolPermission.WRITE: _FROZEN_WRITE_NAMES,
            ToolPermission.MANAGE: _FROZEN_MANAGE_NAMES,
            ToolPermission.ADMIN: _FROZEN_MANAGE_NAMES,
        }
    )
)

_FROZEN_CORE_MINIMUMS: Mapping[str, ToolPermission] = MappingProxyType(
    {
        "journal_query": _READ,
        "short_trash_list": _READ,
        "short_trash_read": _READ,
        "short_trash_restore": _WRITE,
        "system_about": _PUBLIC,
        "system_health": _PUBLIC,
        "system_whoami": _READ,
        "space_list": _READ,
        "space_info": _READ,
        "space_rules": _READ,
        "space_summary": _READ,
        "short_read": _READ,
        "short_search": _READ,
        "mid_list": _READ,
        "mid_read": _READ,
        "mid_read_all": _READ,
        "bank_consolidation_queues": _READ,
        "bank_consolidation_status": _READ,
        "bank_stale_spaces": _READ,
        "long_query": _READ,
        "long_status": _READ,
        "short_note": _WRITE,
        "long_push": _WRITE,
        "mid_consolidate": _WRITE,
        "long_ingest": _WRITE,
        "space_create": _MANAGE,
        "token_create": _MANAGE,
        "space_invite_token": _MANAGE,
    }
)

_FROZEN_OPERATOR_MINIMUMS: Mapping[str, ToolPermission] = MappingProxyType(
    {
        "space_personal": _READ,
        "publication_draft": _WRITE,
        "publication_revise": _WRITE,
        "publication_submit": _WRITE,
        "publication_cancel": _WRITE,
        "publication_apply": _WRITE,
        "publication_get": _READ,
        "publication_list": _READ,
        "publication_review": _MANAGE,
        "publication_policy_get": _READ,
        "publication_policy_set": _MANAGE,
        "space_update": _WRITE,
        "space_update_rules": _MANAGE,
        "space_auto_consolidation": _MANAGE,
        "space_export": _READ,
        "space_delete": _MANAGE,
        "mid_write": _MANAGE,
        "mid_delete": _MANAGE,
        "bank_repair": _MANAGE,
        "bank_compact": _MANAGE,
        "mid_archive_retry": _MANAGE,
        "long_connect": _WRITE,
        "long_disconnect": _WRITE,
        "long_reindex": _MANAGE,
        "long_archive_reindex": _MANAGE,
        "long_ontology_set": _MANAGE,
        "ontology_list": _READ,
        "ontology_get": _READ,
        "ontology_validate": _READ,
        "long_ingest_async": _MANAGE,
        "long_ingest_status": _READ,
        "long_ingest_list": _READ,
        "long_pending_list": _READ,
        "long_ingest_cancel": _WRITE,
        "long_document_list": _READ,
        "long_document_get": _READ,
        "inference_self_test": _MANAGE,
        "backup_create": _WRITE,
        "backup_list": _READ,
        "backup_restore": _MANAGE,
        "backup_download": _READ,
        "backup_delete": _MANAGE,
        "admin_configuration": _ADMIN,
        "admin_audit_recent": _ADMIN,
        "admin_create_token": _ADMIN,
        "admin_list_tokens": _ADMIN,
        "admin_revoke_token": _ADMIN,
        "admin_delete_token": _ADMIN,
        "admin_purge_tokens": _ADMIN,
        "admin_update_token": _ADMIN,
        "admin_bulk_update_tokens": _ADMIN,
        "admin_gc_notes": _ADMIN,
        "space_activity_summary": _READ,
        "space_activity_operations": _READ,
        "space_hourly_summaries": _READ,
        "space_hourly_sources": _READ,
    }
)

_FROZEN_READ_OPERATION_NAMES = frozenset(
    {
        *_FROZEN_READ_NAMES,
        "space_export",
        "ontology_list",
        "ontology_get",
        "ontology_validate",
        "long_ingest_status",
        "long_ingest_list",
        "long_pending_list",
        "long_document_list",
        "long_document_get",
        "backup_list",
        "backup_download",
        "admin_configuration",
        "admin_audit_recent",
        "admin_list_tokens",
        "space_activity_summary",
        "space_activity_operations",
        "space_hourly_summaries",
        "space_hourly_sources",
        "publication_get",
        "publication_list",
        "publication_policy_get",
    }
)

_FROZEN_SPACE_SCOPE_ARGUMENTS: Mapping[str, str] = MappingProxyType(
    {
        "journal_query": "space_id",
        "short_trash_list": "space_id",
        "short_trash_read": "space_id",
        "short_trash_restore": "space_id",
        "space_info": "space_id",
        "space_rules": "space_id",
        "space_summary": "space_id",
        "short_read": "space_id",
        "short_search": "space_id",
        "mid_list": "space_id",
        "mid_read": "space_id",
        "mid_read_all": "space_id",
        "bank_consolidation_queues": "space_ids",
        "bank_stale_spaces": "space_ids",
        "long_query": "space_id",
        "long_status": "space_id",
        "short_note": "space_id",
        "long_push": "space_id",
        "mid_consolidate": "space_id",
        "long_ingest": "space_id",
        "space_create": "space_id",
        "space_update": "space_id",
        "space_update_rules": "space_id",
        "space_auto_consolidation": "space_id",
        "space_export": "space_id",
        "space_delete": "space_id",
        "mid_write": "space_id",
        "mid_delete": "space_id",
        "bank_repair": "space_id",
        "bank_compact": "space_id",
        "mid_archive_retry": "space_id",
        "long_connect": "space_id",
        "long_disconnect": "space_id",
        "long_reindex": "space_id",
        "long_archive_reindex": "space_id",
        "long_ontology_set": "space_id",
        "ontology_list": "space_id",
        "ontology_get": "space_id",
        "ontology_validate": "space_id",
        "long_ingest_async": "space_id",
        "long_ingest_status": "space_id",
        "long_ingest_list": "space_id",
        "long_pending_list": "space_id",
        "long_ingest_cancel": "space_id",
        "long_document_list": "space_id",
        "long_document_get": "space_id",
        "backup_create": "space_id",
        "backup_list": "space_id",
        "admin_gc_notes": "space_id",
        "space_invite_token": "space_id",
        "space_activity_summary": "space_ids",
        "space_activity_operations": "space_ids",
        "space_hourly_summaries": "space_ids",
        "space_hourly_sources": "space_id",
        "publication_policy_get": "space_id",
        "publication_policy_set": "space_id",
    }
)

_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


def registered_exposure_names(
    registry: Sequence[ToolExposure] = TOOL_EXPOSURES,
) -> tuple[str, ...]:
    """Return every canonical and compatibility name exactly once in registry order."""

    return tuple(
        name
        for entry in registry
        for name in (entry.canonical_name, *entry.aliases)
    )


def exposure_by_registered_name(
    registry: Sequence[ToolExposure] = TOOL_EXPOSURES,
) -> Mapping[str, ToolExposure]:
    """Build a read-only lookup for canonical names and aliases."""

    return MappingProxyType(
        {
            name: entry
            for entry in registry
            for name in (entry.canonical_name, *entry.aliases)
        }
    )


def effective_permission(
    token_info: Mapping[str, Any] | None,
) -> ToolPermission | None:
    """Collapse a token's permission set to the hierarchical effective level.

    Malformed, duplicate, empty, or unknown permissions fail closed.  A normal
    request has already passed token-store validation; the defensive checks here
    protect discovery from synthetic/corrupt context state.
    """

    if not isinstance(token_info, Mapping):
        return None
    raw = token_info.get("permissions")
    if not isinstance(raw, (list, tuple)) or not raw:
        return None
    if any(not isinstance(item, str) for item in raw) or len(set(raw)) != len(raw):
        return None
    try:
        permissions = [ToolPermission(item) for item in raw]
    except (TypeError, ValueError):
        return None
    return max(permissions, key=_PERMISSION_RANK.__getitem__)


def discovery_names_for_permission(
    permission: ToolPermission | str,
    registry: Sequence[ToolExposure] = TOOL_EXPOSURES,
) -> tuple[str, ...]:
    """Project canonical agent-core names for one hierarchical permission."""

    try:
        effective = ToolPermission(permission)
    except (TypeError, ValueError):
        return ()
    if effective is ToolPermission.PUBLIC:
        # MCP authentication has no public discovery tier.  The two public-call
        # handlers enter discovery at the lowest connectable tier, ``read``.
        return ()
    rank = _PERMISSION_RANK[effective]
    return tuple(
        entry.canonical_name
        for entry in registry
        if entry.audience is ToolAudience.AGENT_CORE
        and rank
        >= max(_PERMISSION_RANK[entry.minimum_permission], _PERMISSION_RANK[_READ])
    )


def discovery_names_for_token(
    token_info: Mapping[str, Any] | None,
    registry: Sequence[ToolExposure] = TOOL_EXPOSURES,
) -> tuple[str, ...]:
    permission = effective_permission(token_info)
    if permission is None:
        return ()
    return discovery_names_for_permission(permission, registry)


def line_unavailable_tool_names() -> tuple[str, ...]:
    """Tool names this release line must never register (#2500).

    The receipted SHORT tools are retired from 1.7.0; the registry validation
    below fails startup if any of them is registered or classified.
    """

    from .short_receipts import TOOL_NAMES

    return TOOL_NAMES


def console_capability_manifest(
    registry: Sequence[ToolExposure] = TOOL_EXPOSURES,
) -> dict[str, dict[str, str | None]]:
    """Return flattened metadata for all console-callable registered names.

    This is a rendering/coverage aid, not authorization. Space allowlists,
    bootstrap restrictions, conditional modes, and every handler guard remain
    authoritative at call time.
    """

    return {
        name: {
            "canonical": entry.canonical_name,
            "audience": entry.audience.value,
            "minimum_permission": entry.minimum_permission.value,
            "operation": entry.operation.value,
            "space_scope_argument": entry.space_scope_argument,
        }
        for entry in registry
        for name in (entry.canonical_name, *entry.aliases)
    }


def exposure_manifest(
    registry: Sequence[ToolExposure] = TOOL_EXPOSURES,
) -> dict[str, Any]:
    """Machine-readable source for checked-in docs and discovery fixtures."""

    return {
        "version": 1,
        "registered_total": len(registered_exposure_names(registry)),
        "registry_entries": len(registry),
        "serialized_schema_budget_bytes": DISCOVERY_SCHEMA_BUDGET_BYTES,
        "discovery": {
            permission.value: list(discovery_names_for_permission(permission, registry))
            for permission in (
                ToolPermission.READ,
                ToolPermission.WRITE,
                ToolPermission.MANAGE,
                ToolPermission.ADMIN,
            )
        },
        # #2500: names this line never registers.
        "line_unavailable": list(line_unavailable_tool_names()),
        # Kept outside ``discovery``, whose keys are the authenticated profiles.
        "local_discovery": list(local_discovery_names(registry)),
        "entries": [
            {
                "canonical_name": entry.canonical_name,
                "aliases": list(entry.aliases),
                "audience": entry.audience.value,
                "minimum_permission": entry.minimum_permission.value,
                "operation": entry.operation.value,
                "space_scope_argument": entry.space_scope_argument,
            }
            for entry in registry
        ],
    }


def validate_tool_exposure_registry(
    mcp: MCPServer,
    *,
    registry: Sequence[ToolExposure] = TOOL_EXPOSURES,
    declared_registration_count: int | None = None,
) -> None:
    """Validate totality, uniqueness, classification, and alias identity.

    Called after all direct and compatibility registrations.  Any ambiguity is
    a startup error: discovery must never silently infer a partial surface.
    """

    # Do not restate global registration counts here. The checks below preserve
    # relative consistency across frozen classification, alias mapping, unique
    # ownership, and live MCPServer names. The canonical test fixture owns the
    # deliberately test-tier-only absolute cardinality pin.
    entries = tuple(registry)
    owners: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, ToolExposure):
            raise RuntimeError("ToolExposure registry contains a non-ToolExposure entry")
        if not isinstance(entry.audience, ToolAudience):
            raise RuntimeError(f"{entry.canonical_name}: invalid ToolExposure audience")
        if not isinstance(entry.minimum_permission, ToolPermission):
            raise RuntimeError(
                f"{entry.canonical_name}: invalid ToolExposure minimum permission"
            )
        if not isinstance(entry.operation, ToolOperation):
            raise RuntimeError(f"{entry.canonical_name}: invalid ToolExposure operation")
        names = (entry.canonical_name, *entry.aliases)
        if any(
            not isinstance(name, str) or not _TOOL_NAME_RE.fullmatch(name)
            for name in names
        ):
            raise RuntimeError(f"{entry.canonical_name!r}: invalid ToolExposure name")
        if entry.canonical_name in entry.aliases:
            raise RuntimeError(
                f"{entry.canonical_name}: canonical name also appears as its alias"
            )
        if len(set(entry.aliases)) != len(entry.aliases):
            raise RuntimeError(f"{entry.canonical_name}: duplicate aliases")
        if entry.space_scope_argument is not None and (
            not isinstance(entry.space_scope_argument, str)
            or not _TOOL_NAME_RE.fullmatch(entry.space_scope_argument)
        ):
            raise RuntimeError(
                f"{entry.canonical_name}: invalid space_scope_argument"
            )
        for name in names:
            previous = owners.get(name)
            if previous is not None:
                raise RuntimeError(
                    f"ToolExposure name collision {name!r}: owned by "
                    f"{previous!r} and {entry.canonical_name!r}"
                )
            owners[name] = entry.canonical_name

    core_entries = [e for e in entries if e.audience is ToolAudience.AGENT_CORE]
    core_names = tuple(entry.canonical_name for entry in core_entries)
    frozen_core_names = DISCOVERY_NAMES_BY_PERMISSION[ToolPermission.ADMIN]
    if core_names != frozen_core_names:
        raise RuntimeError(
            "ToolExposure agent_core classification/order contradicts the "
            "frozen P10 discovery contract"
        )
    frozen_names = set(_FROZEN_CORE_MINIMUMS) | set(_FROZEN_OPERATOR_MINIMUMS)
    if frozen_names != {entry.canonical_name for entry in entries}:
        raise RuntimeError("frozen ToolExposure classification is not total")
    for entry in entries:
        expected_audience = (
            ToolAudience.AGENT_CORE
            if entry.canonical_name in _FROZEN_CORE_MINIMUMS
            else ToolAudience.OPERATOR
        )
        expected_permission = (
            _FROZEN_CORE_MINIMUMS.get(entry.canonical_name)
            or _FROZEN_OPERATOR_MINIMUMS[entry.canonical_name]
        )
        expected_operation = (
            ToolOperation.READ
            if entry.canonical_name in _FROZEN_READ_OPERATION_NAMES
            else ToolOperation.MUTATION
        )
        expected_scope = _FROZEN_SPACE_SCOPE_ARGUMENTS.get(entry.canonical_name)
        if entry.audience is not expected_audience:
            raise RuntimeError(
                f"{entry.canonical_name}: exposure audience misclassified; "
                f"expected {expected_audience}, got {entry.audience}"
            )
        if entry.minimum_permission is not expected_permission:
            raise RuntimeError(
                f"{entry.canonical_name}: exposure permission misclassified; "
                f"expected {expected_permission}, got {entry.minimum_permission}"
            )
        if entry.operation is not expected_operation:
            raise RuntimeError(
                f"{entry.canonical_name}: operation misclassified; "
                f"expected {expected_operation}, got {entry.operation}"
            )
        if entry.space_scope_argument != expected_scope:
            raise RuntimeError(
                f"{entry.canonical_name}: scope argument misclassified; "
                f"expected {expected_scope!r}, got {entry.space_scope_argument!r}"
            )
    for permission, expected in DISCOVERY_NAMES_BY_PERMISSION.items():
        actual = discovery_names_for_permission(permission, entries)
        if actual != expected:
            raise RuntimeError(
                f"ToolExposure {permission.value} projection contradicts frozen "
                f"discovery contract: {actual!r} != {expected!r}"
            )

    from .aliases import ALIAS_MAP

    registry_alias_map = {
        alias: entry.canonical_name for entry in entries for alias in entry.aliases
    }
    if registry_alias_map != ALIAS_MAP:
        raise RuntimeError(
            "ToolExposure canonical/alias mapping contradicts ALIAS_MAP"
        )

    tools = getattr(mcp._tool_manager, "_tools", {})
    registered_names = set(tools)
    exposure_names = set(owners)
    # #2500: the 1.7 line never serves the retired receipted SHORT tools, even
    # if a registration or a registry entry reappears through a later merge.
    retired = set(line_unavailable_tool_names()) & (registered_names | exposure_names)
    if retired:
        raise RuntimeError(
            f"tools retired on this release line are registered: {sorted(retired)}"
        )
    if registered_names != exposure_names:
        missing = sorted(registered_names - exposure_names)
        unregistered = sorted(exposure_names - registered_names)
        raise RuntimeError(
            "ToolExposure registry is not total for the registered surface; "
            f"missing_entries={missing}, registry_only={unregistered}"
        )
    if declared_registration_count is not None and (
        declared_registration_count != len(registered_names)
    ):
        raise RuntimeError(
            "Tool registration count contradicts the tool manager; possible "
            f"duplicate overwrite ({declared_registration_count} declared, "
            f"{len(registered_names)} present)"
        )

    metadata_fields = (
        "description",
        "parameters",
        "output_schema",
        "annotations",
        "title",
        "icons",
        "meta",
    )
    for entry in entries:
        canonical = tools[entry.canonical_name]
        readonly = getattr(canonical.annotations, "read_only_hint", None)
        if entry.operation is ToolOperation.READ and readonly is not True:
            raise RuntimeError(
                f"{entry.canonical_name}: registry says read but handler is not readOnly"
            )
        if entry.operation is ToolOperation.MUTATION and readonly is True:
            raise RuntimeError(
                f"{entry.canonical_name}: registry says mutation but handler is readOnly"
            )
        if entry.space_scope_argument is not None:
            properties = canonical.parameters.get("properties", {})
            if entry.space_scope_argument not in properties:
                raise RuntimeError(
                    f"{entry.canonical_name}: space scope argument "
                    f"{entry.space_scope_argument!r} missing from input schema"
                )
        for alias_name in entry.aliases:
            alias = tools[alias_name]
            if alias.fn is not canonical.fn:
                raise RuntimeError(
                    f"{alias_name}: alias handler differs from {entry.canonical_name}"
                )
            for field in metadata_fields:
                if getattr(alias, field) != getattr(canonical, field):
                    raise RuntimeError(
                        f"{alias_name}: alias {field} differs from "
                        f"{entry.canonical_name}"
                    )


# ─────────────────────────────────────────────────────────────
# #1257 (ACCESS-1a): what a managed AUTH17 credential may call
# ─────────────────────────────────────────────────────────────


class ManagedAccess(StrEnum):
    """Call-time class of a tool for a managed caller (AUTH-0 §5.1).

    ``READ`` and ``NATIVE`` reach the handler, which then checks the current
    resource right. Every other class is refused before the handler runs with
    its value as the stable error code: the route has no qualified managed
    path yet (commit ticket, remote barrier or operator workflow), or it is
    reserved to legacy unbound issuance.
    """

    READ = "read"
    NATIVE = "native"
    COMMIT = "commit"
    GRAPH = "graph"
    COMMIT_UNQUALIFIED = "auth17_commit_unqualified"
    REMOTE_UNQUALIFIED = "auth17_remote_unqualified"
    OPERATOR_UNQUALIFIED = "auth17_operator_unqualified"
    LEGACY_ONLY = "auth17_legacy_only"


_MREAD, _MNATIVE, _MTICKET = ManagedAccess.READ, ManagedAccess.NATIVE, ManagedAccess.COMMIT
_MCOMMIT, _MREMOTE = ManagedAccess.COMMIT_UNQUALIFIED, ManagedAccess.REMOTE_UNQUALIFIED
_MOPERATOR, _MLEGACY = ManagedAccess.OPERATOR_UNQUALIFIED, ManagedAccess.LEGACY_ONLY
_MGRAPH = ManagedAccess.GRAPH

# #1281: Graph mutations a managed caller may run through Core's bridge to the
# embedded native Graph, with the level each needs on its space argument
# (AUTH-0 §5.1). Graph commits each durable effect under a Core ticket for
# that caller. Volatile ingestion needs manage; ordinary async Ingest uses
# write and carries an operation-bound marker, never a credential flag.
MANAGED_GRAPH_LEVELS: Mapping[str, str] = MappingProxyType({
    "long_push": "write",
    "long_ingest_async": "write",
    "long_ingest_cancel": "write",
    "long_reindex": "manage",
    "long_archive_reindex": "manage",
    "long_ontology_set": "manage",
})

# Keyed by canonical name; aliases share their canonical's class. A total
# literal, validated against the registry at startup, so a new tool cannot be
# served to a managed caller before it is classified here.
MANAGED_ACCESS: Mapping[str, ManagedAccess] = MappingProxyType(
    {
        "system_about": _MREAD,
        "system_health": _MREAD,
        "system_whoami": _MREAD,
        "space_list": _MREAD,
        "space_personal": _MNATIVE,
        "publication_draft": _MNATIVE,
        "publication_revise": _MNATIVE,
        "publication_submit": _MNATIVE,
        "publication_cancel": _MNATIVE,
        "publication_apply": _MNATIVE,
        "publication_get": _MNATIVE,
        "publication_list": _MNATIVE,
        "publication_review": _MNATIVE,
        "publication_policy_get": _MNATIVE,
        "publication_policy_set": _MNATIVE,
        "space_info": _MREAD,
        "space_rules": _MREAD,
        "space_summary": _MREAD,
        "short_read": _MREAD,
        "short_search": _MREAD,
        "journal_query": _MREAD,
        "short_trash_list": _MREAD,
        "short_trash_read": _MREAD,
        # No qualified ticketed path re-creates a live note under AUTH17 (#1211).
        "short_trash_restore": _MCOMMIT,
        "mid_list": _MREAD,
        "mid_read": _MREAD,
        "mid_read_all": _MREAD,
        "bank_consolidation_queues": _MREAD,
        "bank_consolidation_status": _MREAD,
        "bank_stale_spaces": _MREAD,
        "long_query": _MREAD,
        "long_status": _MREAD,
        "short_note": _MNATIVE,
        "long_push": _MGRAPH,
        "mid_consolidate": _MNATIVE,
        "long_ingest": _MREMOTE,
        "space_create": _MOPERATOR,
        "token_create": _MLEGACY,
        "space_invite_token": _MLEGACY,
        "space_update": _MTICKET,
        "space_update_rules": _MTICKET,
        "space_auto_consolidation": _MTICKET,
        "space_export": _MREAD,
        "space_delete": _MCOMMIT,
        "mid_write": _MTICKET,
        "mid_delete": _MTICKET,
        "bank_repair": _MCOMMIT,
        "mid_archive_retry": _MCOMMIT,
        "bank_compact": _MCOMMIT,
        "long_connect": _MOPERATOR,
        "long_disconnect": _MOPERATOR,
        "long_reindex": _MGRAPH,
        "long_archive_reindex": _MGRAPH,
        "long_ontology_set": _MGRAPH,
        "ontology_list": _MREAD,
        "ontology_get": _MREAD,
        "ontology_validate": _MREAD,
        "long_ingest_async": _MGRAPH,
        "long_ingest_status": _MREAD,
        "long_ingest_list": _MREAD,
        "long_pending_list": _MREAD,
        "long_ingest_cancel": _MGRAPH,
        "long_document_list": _MREAD,
        "long_document_get": _MREAD,
        "inference_self_test": _MOPERATOR,
        "backup_create": _MCOMMIT,
        "backup_list": _MREAD,
        "backup_restore": _MCOMMIT,
        "backup_download": _MREAD,
        "backup_delete": _MCOMMIT,
        "admin_configuration": _MOPERATOR,
        "admin_audit_recent": _MOPERATOR,
        "admin_create_token": _MLEGACY,
        "admin_list_tokens": _MLEGACY,
        "admin_revoke_token": _MLEGACY,
        "admin_delete_token": _MLEGACY,
        "admin_purge_tokens": _MLEGACY,
        "admin_update_token": _MLEGACY,
        "admin_bulk_update_tokens": _MLEGACY,
        "admin_gc_notes": _MNATIVE,
        "space_activity_summary": _MREAD,
        "space_activity_operations": _MREAD,
        "space_hourly_summaries": _MREAD,
        "space_hourly_sources": _MREAD,
    }
)

# #1618: the deployment-operator tools a signed-in browser session may run. A
# closed literal checked against the registry class at startup, so a tool is
# never opened to sessions by drift. Each one persists nothing and mints no
# credential: it reports settings (a draft is inert), the in-process audit ring
# or the bounded inference readiness. Every call re-reads the session's operator
# capability from the current Root (``AuthRuntime.browser_operator``); managed
# (agent) callers keep their ``auth17_operator_unqualified`` refusal. The other
# operator and legacy tools (token administration, LONG binding, automatic
# consolidation) have no native session path and stay refused (PLAN-1618).
BROWSER_OPERATOR_TOOLS: frozenset = frozenset({"admin_configuration", "admin_audit_recent", "inference_self_test"})


def browser_operator_tool(name: object) -> bool:
    """Whether ``name`` (canonical or alias) is a tool a browser operator may run."""

    entry = exposure_by_registered_name().get(name) if isinstance(name, str) else None
    return entry is not None and entry.canonical_name in BROWSER_OPERATOR_TOOLS


# #1259: resource level a COMMIT tool needs on its space argument. Each durable
# effect then runs through one MID commit ticket (``MidWriteSink``); MID's
# manager selection itself requires manage, read and write on the space.
MANAGED_COMMIT_LEVELS: Mapping[str, str] = MappingProxyType(
    {
        "space_update": "write",
        "space_update_rules": "manage",
        "space_auto_consolidation": "manage",
        "mid_write": "manage",
        "mid_delete": "manage",
    }
)
_LEVEL_ACTIONS = MappingProxyType({"write": frozenset({"read", "write"}),
                                   "manage": frozenset({"manage", "read", "write"})})

_MANAGED_REFUSAL_MESSAGES: Mapping[ManagedAccess, str] = MappingProxyType(
    {
        _MCOMMIT: "is not yet available to a managed AUTH17 credential (no qualified commit ticket)",
        _MREMOTE: "is not yet available to a managed AUTH17 credential (no qualified Graph/Mesh commit barrier)",
        _MOPERATOR: "is a deployment operator action with no qualified managed operator path",
        _MLEGACY: "is reserved to legacy unbound credentials",
    }
)


def managed_access_for(
    name: object, registry: Sequence[ToolExposure] = TOOL_EXPOSURES
) -> ManagedAccess | None:
    """Class of a registered name (canonical or alias); ``None`` when unknown."""

    entry = exposure_by_registered_name(registry).get(name) if isinstance(name, str) else None
    if entry is not None and entry.canonical_name == 'long_ingest':
        from ..core.auth_runtime import get_auth_runtime
        runtime = get_auth_runtime()
        return _MGRAPH if getattr(runtime, 'authority', None) is not None else _MREMOTE
    return None if entry is None else MANAGED_ACCESS.get(entry.canonical_name)


# #2962: mutating tools outside the local maintenance barrier of the tool
# gate: the backup tools own the pause (creating, importing, deleting an
# artifact), and space_create targets a space that does not exist yet.
_LOCAL_UNPAUSED = frozenset({'backup_create', 'backup_restore', 'backup_delete', 'space_create'})


def local_refusal(name: object) -> dict | None:
    """LOCAL-2 (§5): refusal of a canonical tool for the current ``off`` request.

    ``None`` in an ``on`` process and for profile-L tools. In an ``off`` process
    a call without the ingress caller is refused: no handler runs anonymously.
    """
    from ..core.local_mode import local_mode_active, local_tool_refusal

    if not local_mode_active():
        return None
    from ..auth.context import get_local_caller

    if get_local_caller() is None:
        return {"status": "error", "code": "local_caller_required",
                "message": "Local mode requires a request admitted by the local ingress"}
    return local_tool_refusal(name)


def local_discovery_names(registry: Sequence[ToolExposure] = TOOL_EXPOSURES) -> tuple[str, ...]:
    """Every canonical name of profile L, in registry order (discovery grants nothing).

    #2916: unlike authenticated discovery, the audience does not filter: under
    ``off`` there is no operator and the MCP client is often the only interface,
    so the operator-audience tools of profile L (lifecycle, backups, LONG
    maintenance) are advertised. Refused classes and aliases never are.
    """
    from ..core.local_mode import LOCAL_ACCESS, LOCAL_COMMON

    return tuple(entry.canonical_name for entry in registry
                 if LOCAL_ACCESS.get(entry.canonical_name) == LOCAL_COMMON)


def managed_refusal(name: object, *, space_id: object = None) -> dict | None:
    """Refusal of ``name`` for the effective request when it is managed.

    ``None`` for other identities, managed READ/NATIVE tools and an explicitly
    qualified personal backup target. Unknown names retain the strict refusal.
    """

    from ..auth.context import get_effective_token_info, is_browser, is_managed, session_unavailable

    info = get_effective_token_info()
    if is_browser(info):
        from ..auth.backup_authority import TOOLS as BACKUP_TOOLS
        if name in BACKUP_TOOLS:
            return None  # Backup handlers re-prove current resource/operator authority.
        from ..core.auth_maintenance import TOOLS
        from ..auth.long_session import LEVELS
        if name in TOOLS or name in LEVELS or name == 'graph_push':
            return None
        # MID and LONG each enter their operation-specific ticket adapter; lifecycle
        # tools use their B1 owner. Handlers re-prove current native authority at
        # their own boundary.
        if managed_access_for(name) in (_MREAD, _MTICKET) or name in {"space_create", "space_delete"}:
            return None
        if browser_operator_tool(name):
            # #1618: decided by the session's operator capability, read now.
            from ..auth.context import browser_operator_refusal
            return browser_operator_refusal(name)
        return session_unavailable(str(name))
    if not is_managed(info):
        return None
    access = managed_access_for(name)
    if access in (_MREAD, _MNATIVE, _MTICKET, _MGRAPH) or name == 'space_create':
        return None
    code = access.value if access is not None else "auth17_unclassified"
    message = _MANAGED_REFUSAL_MESSAGES.get(access, "is not classified for a managed AUTH17 credential")
    return {"status": "error", "code": code, "message": f"'{name}' {message}"}


def validate_managed_access(registry: Sequence[ToolExposure] = TOOL_EXPOSURES) -> None:
    """Fail startup unless every canonical tool has exactly one managed class."""

    canonical = {entry.canonical_name for entry in registry}
    missing, extra = canonical - set(MANAGED_ACCESS), set(MANAGED_ACCESS) - canonical
    if missing or extra:
        raise RuntimeError(f"managed access classification drift: missing={sorted(missing)} extra={sorted(extra)}")
    stray = sorted(name for name in BROWSER_OPERATOR_TOOLS
                   if name not in canonical or MANAGED_ACCESS[name] is not _MOPERATOR)
    if stray:
        raise RuntimeError(f"browser operator tools must be registered operator-class tools: {stray}")
    for entry in registry:
        access = MANAGED_ACCESS[entry.canonical_name]
        # A managed caller never reaches a mutation through the read class.
        if access is _MREAD and entry.operation is not ToolOperation.READ:
            raise RuntimeError(f"{entry.canonical_name}: mutation classified as managed read")
        if (access is _MTICKET) != (entry.canonical_name in MANAGED_COMMIT_LEVELS) or (
                access is _MTICKET and entry.space_scope_argument is None):
            raise RuntimeError(f"{entry.canonical_name}: managed commit needs one level and a space argument")
        if (access is _MGRAPH) != (entry.canonical_name in MANAGED_GRAPH_LEVELS) or (
                access is _MGRAPH and entry.space_scope_argument is None):
            raise RuntimeError(f"{entry.canonical_name}: managed Graph mutation needs one level and a space argument")


def install_managed_gate(mcp: MCPServer, registry: Sequence[ToolExposure] = TOOL_EXPOSURES) -> None:
    """Refuse non-opened tools to managed callers before their handler runs.

    Wraps each distinct registered handler once and assigns the same wrapper
    to every name sharing it, so aliases keep one handler identity. MCP calls
    and the ``/api/tool`` proxy both invoke ``tool.fn``.
    """

    validate_managed_access(registry)
    from ..core.analytics.activity import READ_TOOLS
    from ..core.local_mode import validate_local_access
    validate_local_access(entry.canonical_name for entry in registry)
    tools = getattr(mcp._tool_manager, "_tools", {})
    wrappers: dict[int, Any] = {}
    for name in registered_exposure_names(registry):
        tool = tools[name]
        handler = tool.fn
        if getattr(handler, "__managed_gate__", False):
            continue
        entry = exposure_by_registered_name(registry)[name]
        canonical = entry.canonical_name
        gated = wrappers.get(id(handler))
        if gated is None:
            gated = _gate(handler, canonical, entry.space_scope_argument, entry.operation)
            if canonical in READ_TOOLS:
                gated = _counting_reads(gated, canonical, entry.space_scope_argument)
            wrappers[id(handler)] = gated
        tool.fn = gated


def _gate(handler, name, space_argument, tool_operation):
    """The managed gate of one handler, its state bound in this closure.

    #2476: the gate's handler, name, scope argument and operation are free
    variables of the returned wrapper, never parameters, so no call-time
    keyword (``/api/tool`` passes caller JSON) can rebind them.
    """

    import functools

    def refusal_for(kwargs):
        # One gate for MCP tools/call, every alias and /api/tool (LOCAL-2 §5).
        refusal = local_refusal(name)
        if refusal is not None:
            return refusal
        return managed_refusal(name, space_id=kwargs.get(space_argument))

    @functools.wraps(handler)
    async def gated(*args, **kwargs):
        refusal = refusal_for(kwargs)
        if refusal is not None:
            return refusal
        from hivemind_inference.selective_maintenance import operation
        from hivemind_inference.maintenance import MaintenanceError
        from ..auth.context import enter_browser_operator, leave_browser_operator
        kind = ('read' if tool_operation is _R else
                'short' if name == 'short_note' else 'mutation')
        # #1618: the handler's operator checks honour exactly this call.
        operator_scope = enter_browser_operator(name)
        try:
            async with operation('core', kwargs.get(space_argument) or '*', kind):
                async def dispatch():
                    from ..auth.context import get_effective_token_info, is_browser
                    from ..core.auth_maintenance import TOOLS, call
                    if is_browser(get_effective_token_info()) and name in TOOLS:
                        return await call(handler, name, kwargs.get(space_argument), args, kwargs)
                    if MANAGED_ACCESS.get(name) is _MTICKET:
                        return await _managed_commit_call(handler, name, kwargs.get(space_argument), args, kwargs)
                    if managed_access_for(name) is _MGRAPH:
                        return await _managed_graph_call(handler, name, kwargs.get(space_argument), args, kwargs)
                    if (MANAGED_ACCESS.get(name) is _MREAD and space_argument
                            and (name.startswith('long_') or
                                 name == 'ontology_get' and kwargs.get('scope') is not None)):
                        return await _managed_personal_long_read(handler, kwargs.get(space_argument), args, kwargs)
                    return await handler(*args, **kwargs)
                if tool_operation is not _R and space_argument and name not in _LOCAL_UNPAUSED:
                    # #2962: under ``off`` a mutating call on a space is, whole,
                    # one effect behind the maintenance pause (no-op otherwise).
                    from ..core.local_mode import local_tool_call
                    return await local_tool_call(kwargs.get(space_argument), dispatch)
                return await dispatch()
        except MaintenanceError as error:
            return {'status': 'error', 'code': str(error),
                    'message': 'Maintenance admission refused; inspect the current operation.'}
        finally:
            leave_browser_operator(operator_scope)

    gated.__managed_gate__ = True
    gated.__gate_refusal__ = refusal_for
    return gated


def _counting_reads(gated, name, space_argument):
    """Count a successful agent read of a memory tier after the gate (#2171).

    The count is in memory and cannot fail or delay the read: ``observe_read``
    never raises and never awaits.
    """
    import functools

    from ..core.analytics.activity import observe_read

    @functools.wraps(gated)
    async def counted(*args, **kwargs):
        result = await gated(*args, **kwargs)
        observe_read(name, kwargs.get(space_argument), result)
        return result

    counted.__managed_gate__ = True
    counted.__counts_reads__ = name
    return counted


async def _managed_commit_call(handler, name, space_id, args, kwargs):
    """Admit one managed mutation call for exactly its space and level (#1259).

    Non-managed identities run the handler untouched. A managed caller needs
    MID commit qualification and the level's current actions on the space
    argument; the handler then writes only through ``MidWriteSink``.
    """
    from ..auth.context import _managed_commit, get_effective_token_info, is_browser, is_managed, managed_actions
    from ..core.auth_runtime import get_auth_runtime

    info = get_effective_token_info()
    if is_browser(info):
        return await _browser_commit_call(handler, name, space_id, args, kwargs)
    if not is_managed(info):
        return await handler(*args, **kwargs)
    if name == 'space_auto_consolidation':
        return {'status': 'error', 'code': 'auth17_user_session_required',
                'message': 'Automatic maintenance authorization requires a current user session.'}
    runtime = get_auth_runtime()
    if runtime is None or not runtime.mid.ready:
        return {"status": "error", "code": ManagedAccess.COMMIT_UNQUALIFIED.value,
                "message": f"'{name}' has no qualified managed commit: " + (getattr(runtime, "storage_delete_reason", None) or "storage_qualification_pending")}
    level = MANAGED_COMMIT_LEVELS[name]
    if name == 'space_update_rules' and 'manage' not in (await read_authority(managed_actions, info, space_id)):
        # #1731: the personal-rules exception was resolved from the retired ledger; manage is required.
        return {"status": "error", "message": f"Access denied to space '{space_id}'"}
    if type(space_id) is not str or not _LEVEL_ACTIONS[level] <= (await read_authority(managed_actions, info, space_id)):
        return {"status": "error", "message": f"Access denied to space '{space_id}'"}
    token = _managed_commit.set((space_id, level))
    try:
        return await handler(*args, **kwargs)
    finally:
        _managed_commit.reset(token)


async def _browser_commit_call(handler, name, space_id, args, kwargs):
    """Admit one signed-in session's mutation call for exactly its space and level (#1612).

    Same contract as an agent's: MID commit qualification and the level's
    current actions on the space argument, here read from the session and the
    user's current grants. The handler then writes only through ``MidWriteSink``
    (one session commit ticket per effect). A missing and a forbidden space get
    the same ``access_denied``. Manage is never reduced to write.
    """
    from ..auth.context import ACCESS_DENIED, _managed_commit, get_effective_token_info, managed_actions
    from ..core.auth_runtime import get_auth_runtime

    info = get_effective_token_info()
    runtime = get_auth_runtime()
    if runtime is None or not runtime.mid.ready:
        return {"status": "error", "code": ManagedAccess.COMMIT_UNQUALIFIED.value,
                "message": f"'{name}' has no qualified commit: " + (getattr(runtime, "storage_delete_reason", None) or "storage_qualification_pending")}
    level = MANAGED_COMMIT_LEVELS[name]
    if type(space_id) is not str or not _LEVEL_ACTIONS[level] <= (await read_authority(managed_actions, info, space_id)):
        return {"status": "error", "code": ACCESS_DENIED, "message": f"Access denied to space '{space_id}'"}
    token = _managed_commit.set((space_id, level))
    try:
        return await handler(*args, **kwargs)
    finally:
        _managed_commit.reset(token)


async def _managed_graph_call(handler, name, space_id, args, kwargs):
    """Admit one managed Graph mutation for exactly its space and level (#1281).

    Non-managed identities run the handler untouched. A managed caller needs
    the level's current actions on the space argument; the bridge forwards
    this exact operation binding, including its ingestion marker, only to the
    embedded native Graph, which tickets each commit.
    """
    from ..auth.context import (_managed_commit, get_effective_token_info, graph_caller_scope,
                                is_managed, managed_actions)
    from ..core.auth_runtime import get_auth_runtime

    info = get_effective_token_info()
    from ..auth.context import is_browser
    if is_browser(info):
        from ..auth.long_session import call
        return await call(handler, name, space_id, args, kwargs)
    if not is_managed(info):
        return await handler(*args, **kwargs)
    runtime = get_auth_runtime()
    if runtime is None or not runtime.native_route_ready:
        return {"status": "error", "code": ManagedAccess.REMOTE_UNQUALIFIED.value,
                "message": f"'{name}' has no qualified managed Graph barrier on this deployment"}
    volatile = name in ("long_push", "long_ingest", "long_ingest_async") and kwargs.get("include_volatile") is True
    if name == "long_ingest":
        from ..core.auth_policy import long_ingest_permission
        level = long_ingest_permission(volatile)
    else:
        level = "manage" if volatile else MANAGED_GRAPH_LEVELS[name]
    if name == "long_ingest_cancel" and type(space_id) is str and _LEVEL_ACTIONS["manage"] <= (await read_authority(managed_actions, info, space_id)):
        # Owner-or-manage cancellation: a current manager may cancel any job.
        level = "manage"
    if type(space_id) is not str or not _LEVEL_ACTIONS[level] <= (await read_authority(managed_actions, info, space_id)):
        return {"status": "error", "message": f"Access denied to space '{space_id}'"}
    ingest = name == "long_ingest_async"
    # #4408 (port of #4404): the bank projection of ``long_push`` deposits the bank's own files through
    # the same asynchronous admission, so it carries the operation marker too: the initial embedded
    # binding and Graph's batch admission both require it.
    caller = dict(agent_id=info["agent_id"], credential_id=info["credential_id"],
                  association_revision=info["association_revision"], space_id=space_id,
                  level=level, ingest=ingest or name == "long_push")
    token = _managed_commit.set((space_id, level))
    try:
        with graph_caller_scope(caller):
            return await handler(*args, **kwargs)
    finally:
        _managed_commit.reset(token)


async def _managed_personal_long_read(handler, space, args, kwargs):
    """Carry the current read-only identity through the embedded Core bridge."""
    from ..auth.context import get_effective_token_info, is_managed
    from ..core.auth_runtime import get_auth_runtime
    info, runtime = get_effective_token_info(), get_auth_runtime()
    from ..auth.context import is_browser
    if runtime is not None and is_browser(info):
        # #1592 (R1-F2): the signed-in person, never an agent or Core itself.
        from ..auth.context import graph_session_caller_scope
        caller = {field: info.get(field) for field in ('session_id', 'user_id', 'binding_id')}
        with graph_session_caller_scope(dict(caller, space_id=space)):
            return await handler(*args, **kwargs)
    if not is_managed(info):
        return await handler(*args, **kwargs)
    if runtime is None or not runtime.native_route_ready:
        return {'status': 'error', 'code': 'auth17_remote_unqualified',
                'message': 'Managed LONG reads require the native Core bridge'}
    from ..auth.context import graph_caller_scope, managed_actions
    if type(space) is not str or 'read' not in await read_authority(managed_actions, info, space):
        return {'status': 'error', 'message': f"Access denied to space '{space}'"}
    caller = {key: info[key] for key in ('agent_id', 'credential_id', 'association_revision')}
    with graph_caller_scope(dict(caller, space_id=space, level='read', ingest=False)):
        return await handler(*args, **kwargs)


def managed_discovery_names(token_info: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Advertised names for a managed request, in registry order.

    The read tier when managed resource access is active, plus the native
    names already qualified on this runtime (MID consolidation only with the
    delete qualification). ``long_push`` shares the read tier's condition: the
    Graph gate admits it at ``write`` whenever the native route is ready
    (#3620). Discovery grants nothing: every handler still evaluates the
    current resource right.
    """

    from ..core.auth_runtime import get_auth_runtime

    runtime = get_auth_runtime()
    if (runtime is None or not runtime.native_route_ready or not isinstance(token_info, Mapping)
            or token_info.get("mode") != "managed"):
        return ()
    names = [name for name in _FROZEN_READ_NAMES if MANAGED_ACCESS[name] is _MREAD] + ["short_note", "long_push"]
    try:
        from ..core.auth_policy import store_managed_identity
        q = runtime.authority_reader()
        oauth = runtime.native.oauth
        policy = None if oauth is None else oauth.policy
        identity = store_managed_identity(q, dict(token_info), runtime.clock(),
            issuer=None if policy is None else policy.issuer, audience=None if policy is None else policy.resource)
        agent_row = q.scoped(identity.tenant_id).get('agents', (identity.principal_id,))
        owned = agent_row is not None and agent_row['kind'] == 'owned'
        from ..core.auth_spaces import agent_can_create_space
        if agent_can_create_space(q, identity):
            names.append('space_create')
        if owned:
            # PUB-1 (#714): advertised with personal first use; every handler proves current rights itself,
            # and a standalone manager agent still reaches the reviewer tools by exact name.
            names += ['space_personal', 'publication_draft', 'publication_revise', 'publication_submit',
                      'publication_cancel', 'publication_apply', 'publication_get', 'publication_list',
                      'publication_review',
                      'publication_policy_get', 'publication_policy_set']
    except Exception:
        return ()
    if runtime.mid.ready:
        names += ["mid_consolidate"]
        try:
            if runtime.managed_operator(dict(token_info)):
                names += ['admin_gc_notes']
        except Exception:
            pass  # Refuse discovery if the retained authority is unavailable.
    order = registered_exposure_names()
    return tuple(sorted(set(names), key=order.index))


class HivemindMCPServer(MCPServer):
    """MCPServer whose low-level list handler is permission-aware by construction.

    ``MCPServer.__init__`` binds ``self.list_tools`` while setting up protocol
    handlers.  Overriding the method on the class (instead of monkey-patching an
    instance later) guarantees the low-level ``tools/list`` handler receives the
    Hivemind projection.
    """

    async def list_tools(self) -> list[MCPTool]:
        from ..auth.context import get_mcp_request_token_info

        complete = await super().list_tools()
        by_name = {tool.name: tool for tool in complete}
        if len(by_name) != len(complete):
            raise RuntimeError("duplicate tool names in MCPServer list_tools result")
        has_mcp_context, token_info = get_mcp_request_token_info()
        from ..auth.context import get_local_caller
        if has_mcp_context and get_local_caller() is not None:
            names = local_discovery_names()
            return [by_name[name] for name in names]
        if not has_mcp_context or token_info is None:
            return []
        if token_info.get('type') == 'auth17':
            names = (await read_authority(managed_discovery_names, token_info))
        else:
            names = discovery_names_for_token(token_info)
        missing = [name for name in names if name not in by_name]
        if missing:
            raise RuntimeError(
                f"ToolExposure discovery references unregistered tools: {missing}"
            )
        return [by_name[name] for name in names]
