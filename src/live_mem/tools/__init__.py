# -*- coding: utf-8 -*-
"""
Package tools — Enregistrement des outils MCP par catégorie.

Chaque module (system, space, live, bank, graph, backup, admin, access) expose
une fonction `register(mcp)` qui déclare ses outils via @mcp.tool().

Cette architecture maintient chaque fichier sous 500 lignes
tout en gardant une organisation claire par domaine fonctionnel.

Usage dans server.py :
    from .tools import register_all_tools
    register_all_tools(mcp)
"""

import json as _json
import logging
import re

from mcp.server.mcpserver import MCPServer

_log = logging.getLogger("live_mem.tool_proxy")

# Reference to the MCPServer instance, set during register_all_tools()
_mcp_ref: MCPServer | None = None


def register_all_tools(mcp: MCPServer) -> int:
    """
    Enregistre tous les outils MCP depuis les modules de catégorie.

    Args:
        mcp: Instance MCPServer sur laquelle enregistrer les outils

    Returns:
        Nombre total d'outils enregistrés
    """
    global _mcp_ref

    # Importer et enregistrer chaque catégorie
    from .system import register as register_system
    from .space import register as register_space
    from .live import register as register_live
    from .bank import register as register_bank
    from .graph import register as register_graph
    from .backup import register as register_backup
    from .admin import register as register_admin
    from .access import register as register_access
    from .publication_flow import register as register_publication
    from .journal import register as register_journal
    from .trash import register as register_trash

    count = 0
    count += register_system(mcp)
    count += register_space(mcp)
    count += register_live(mcp)
    count += register_bank(mcp)
    count += register_graph(mcp)
    count += register_backup(mcp)
    count += register_admin(mcp)
    count += register_access(mcp)
    count += register_publication(mcp)
    count += register_journal(mcp)
    count += register_trash(mcp)
    # #2500: short_note_once and short_note_receipt are not registered on the
    # 1.7 line; startup validation refuses to serve if either reappears.

    # Tier-canonical aliases (P1, #22): short_*/mid_*/long_* re-registrations of
    # the identical handlers. MUST run AFTER every tier register() so the
    # historical sources exist. Owns and returns its own alias count; tier
    # register() return literals are left untouched.
    from .aliases import register_tier_aliases

    count += register_tier_aliases(mcp)

    # P10-1: the exposure metadata is a total, fail-closed startup contract.
    # Validate only after every canonical and historical name is registered so
    # missing entries, overwrites, collisions, and alias drift cannot serve.
    from .exposure import validate_tool_exposure_registry

    validate_tool_exposure_registry(
        mcp,
        declared_registration_count=count,
    )
    # #598: the read-only Portal allowlist may only name registered read/read
    # tools; a relabelled or missing entry must not serve.
    from ..auth.portal_access import validate_portal_read_only_allowlist

    validate_portal_read_only_allowlist()
    # #1257: managed AUTH17 callers reach only explicitly classified handlers.
    # Installed last, after every name and alias exists and is validated.
    from .exposure import install_managed_gate

    install_managed_gate(mcp)

    # Store reference for the /api/tool proxy
    _mcp_ref = mcp

    return count


INVALID_ARGUMENTS = "invalid_arguments"
_ARGUMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")


def _invalid_arguments(names) -> dict:
    """The fixed answer to arguments the tool's model refuses (#3122).

    It names the offending arguments, when they are plain identifiers, and
    never carries the validator's text or the internal model's name.
    """
    named = sorted({key for key in names if type(key) is str and _ARGUMENT_NAME.fullmatch(key)})
    answer = {"status": "error", "code": INVALID_ARGUMENTS, "message": "Invalid tool arguments"}
    if named:
        answer["arguments"] = named[:8]
    return answer


def _validated_arguments(tool_obj, arguments) -> tuple[dict | None, dict | None]:
    """The keyword arguments of one call, validated by the tool's own model.

    The model is the one /mcp validates with, applied in strict mode, and,
    unlike /mcp (#2793, undecided there), an argument the tool does not
    declare is refused instead of dropped. Returns ``(kwargs, None)``, or
    ``(None, answer)`` with the fixed answer when the call must not run.
    """
    from pydantic import ValidationError

    metadata = getattr(tool_obj, "fn_metadata", None)
    if metadata is None or type(arguments) is not dict:
        return None, _invalid_arguments(())
    fields = metadata.arg_model.model_fields
    declared = {info.alias or field for field, info in fields.items()}
    unexpected = [key for key in arguments if key not in declared]
    if unexpected:
        return None, _invalid_arguments(unexpected)
    try:
        # Strict: the Portal sends JSON types, and a handler's own type guard
        # (``type(confirm) is bool``) must not be defeated by coercion.
        model = metadata.arg_model.model_validate(metadata.pre_parse_json(arguments), strict=True)
        return model.model_dump_one_level(), None
    except ValidationError as error:
        return None, _invalid_arguments(
            str(item["loc"][0]) for item in error.errors() if item.get("loc"))
    except Exception:
        _log.warning("Tool arguments could not be validated", exc_info=True)
        return None, _invalid_arguments(())


async def call_tool_direct(name: str, arguments: dict) -> dict:
    """
    Call an MCP tool directly, bypassing the MCP protocol layer.

    Used by the /api/tool REST endpoint to let the admin web UI
    invoke any MCP tool. Auth context (current_token_info) is
    already set by AuthMiddleware before this is called.

    Args:
        name: Tool name (e.g. "space_list")
        arguments: Tool arguments dict

    Returns:
        Tool result as a dict
    """
    if _mcp_ref is None:
        return {"status": "error", "message": "Server not initialized"}

    tool_mgr = _mcp_ref._tool_manager
    tools_dict = getattr(tool_mgr, "_tools", {})

    if name not in tools_dict:
        return {"status": "error", "message": f"Unknown tool: {name}"}

    tool_obj = tools_dict[name]

    # Find the callable function on the internal tool object
    fn = None
    for attr in ("fn", "func", "handler", "_fn", "run", "callback"):
        fn = getattr(tool_obj, attr, None)
        if fn and callable(fn):
            break

    if fn is None:
        _log.error(
            "Tool %s: no callable found. attrs=%s",
            name,
            [a for a in dir(tool_obj) if not a.startswith("__")],
        )
        return {"status": "error", "message": f"Tool {name}: internal error"}

    # #2476: the proxy calls ``tool.fn`` as the SDK does on /mcp, after the
    # gate's refusal and with the tool's own argument model; nothing the
    # caller sends reaches the gate or the handler unvalidated.
    gate_refusal = getattr(fn, "__gate_refusal__", None)
    if gate_refusal is None:
        _log.error("Tool %s: the managed gate is not installed", name)
        return {"status": "error", "message": f"Tool {name}: internal error"}
    refusal = gate_refusal(arguments if type(arguments) is dict else {})
    if refusal is not None:
        return refusal
    arguments, invalid = _validated_arguments(tool_obj, arguments)
    if invalid is not None:
        return invalid

    # #2171: a call through this proxy is a Portal view, never an agent read.
    from ..core.analytics.activity import portal_call

    portal_token = portal_call.set(True)
    try:
        result = await fn(**arguments)
        return result if isinstance(result, dict) else {"status": "ok", "data": result}
    except Exception as e:
        # HM-09 fix : router via safe_error() au lieu de renvoyer str(e) brut.
        # call_tool_direct RETOURNE un dict (ne re-lève pas), donc le wrapper
        # safe_error du handler /api/tool (middleware.py) n'était jamais atteint
        # et la trace d'exception (potentiellement botocore : endpoint S3, etc.)
        # fuyait au client quel que soit MCP_SERVER_DEBUG. Aligne le chemin proxy
        # sur la posture no-leak ADM-02 / VULN-27 du reste de la surface d'outils.
        _log.exception("Tool %s failed", name)
        from ..auth.context import safe_error

        return safe_error(e, name)
    finally:
        portal_call.reset(portal_token)
