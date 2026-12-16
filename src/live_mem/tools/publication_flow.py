# -*- coding: utf-8 -*-
"""Outils MCP — publication personnelle ciblée (PUB-1, #714).

Un agent lié à un utilisateur prépare un brouillon privé d'une sélection de son
espace personnel, le soumet une fois que le propriétaire humain l'a confirmé
dans sa session navigateur, et suit son état. Un gestionnaire de l'espace cible
approuve ou rejette l'instantané soumis. Aucun outil ne confirme à la place du
propriétaire. Une approbation (ou une soumission en politique directe) est
appliquée aussitôt à la destination ; ``publication_apply`` reprend une
application interrompue (#1531). L'autorité d'écrire est l'approbation,
revérifiée à chaque commit, jamais les droits de l'appelant.

Chaque handler délègue à ``core/publication_workflow.py`` et ne lit aucun droit
dans la requête : l'autorité courante est revalidée sur le registre à chaque
appel (``core/publication_authority.py``). Seuls les appelants gérés (AUTH17)
sont servis ; les identifiants hérités sont refusés sans détail.

Les contenus sources sont des données : ils sont renvoyés dans des champs
``text`` marqués ``content_is_data`` et ne sont jamais interprétés ici.
"""

from typing import Annotated, Any, Literal

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field

_SHA = Annotated[str, Field(description="payload_sha256 of the snapshot you reviewed")]
_REVISION = Annotated[int, Field(description="Revision of the snapshot you reviewed", ge=1)]
_DESTINATION = Annotated[str, Field(description="destination_space_id of the snapshot you reviewed")]


def _caller(info):
    from ..auth.context import is_managed
    from ..core.publication_workflow import Caller

    if not is_managed(info):
        from ..core.publication_values import refuse

        refuse("publication_authority")
    return Caller("agent", info=dict(info))


def _service():
    from ..core.publication_authority import get_publication_service

    return get_publication_service()


async def _run(name, action):
    from ..auth.context import safe_error
    from ..core.publication_values import PublicationRefusal

    try:
        return {"status": "ok", **await action()}
    except PublicationRefusal as refusal:
        return refusal.public
    except Exception as exc:  # noqa: BLE001 - never leaks backend text
        return safe_error(exc, name)


def register(mcp: MCPServer) -> int:
    """Enregistre les dix outils de publication (aucun alias tier)."""

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False))
    async def publication_draft(
        destination: Annotated[str, Field(description="Target space identifier to publish into")],
        selection: Annotated[
            list[dict[str, Any]],
            Field(
                description=(
                    "1-50 items: {kind:'note',filename} | {kind:'passage',file,start_line,end_line} "
                    "| {kind:'document',document_id}, read from the caller's own personal space"
                )
            ),
        ],
    ) -> dict:
        """Prepare a private draft of selected personal content for one destination.

        Nothing is visible to the destination until the human owner confirms the
        exact snapshot in their browser session and it is submitted.
        """

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            return {"publication": await _service().draft(_caller(info), destination=destination, selection=selection)}

        return await _run("publication_draft", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False))
    async def publication_revise(
        publication_id: Annotated[str, Field(description="Publication identifier")],
        expected_revision: _REVISION,
        destination: Annotated[str | None, Field(description="New destination, or omit to keep it")] = None,
        selection: Annotated[list[dict[str, Any]] | None, Field(description="New selection, or omit to keep it")] = None,
    ) -> dict:
        """Edit a publication before it is applied: new revision, every confirmation and approval invalidated."""

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            return {
                "publication": await _service().revise(
                    _caller(info), publication_id, expected_revision=expected_revision,
                    destination=destination, selection=selection,
                )
            }

        return await _run("publication_revise", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False))
    async def publication_submit(
        publication_id: Annotated[str, Field(description="Publication identifier")],
        revision: _REVISION,
        payload_sha256: _SHA,
        destination_space_id: _DESTINATION,
    ) -> dict:
        """Submit a source-confirmed snapshot to its destination's approval policy."""

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            expected = dict(revision=revision, payload_sha256=payload_sha256, destination_space_id=destination_space_id)
            return {"publication": await _service().submit(_caller(info), publication_id, expected)}

        return await _run("publication_submit", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True))
    async def publication_cancel(
        publication_id: Annotated[str, Field(description="Publication identifier")],
    ) -> dict:
        """Withdraw a publication before the destination commit point."""

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            return {"publication": await _service().cancel(_caller(info), publication_id)}

        return await _run("publication_cancel", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
    async def publication_get(
        publication_id: Annotated[str, Field(description="Publication identifier")],
        role: Annotated[
            Literal["source", "target"],
            Field(description="'source' for your own publication, 'target' for a snapshot submitted to a space you manage"),
        ] = "source",
    ) -> dict:
        """Read one publication. The target view carries only the submitted snapshot, never source paths."""

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            service = _service()
            if role == "source":
                return {"publication": await service.get_source(_caller(info), publication_id)}
            return {"publication": await service.get_target(_caller(info), publication_id)}

        return await _run("publication_get", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
    async def publication_list(
        role: Annotated[Literal["source", "target"], Field(description="Whose publications to list")] = "source",
        space_id: Annotated[str, Field(description="Target space (required for role 'target')")] = "",
        cursor: Annotated[str, Field(description="next_cursor of the previous page; empty for the first page")] = "",
    ) -> dict:
        """List your own publications, or the submitted snapshots of a space you manage, newest first, 200 a page."""

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            service = _service()
            if role == "source":
                rows, more = await service.list_source_page(_caller(info), cursor)
            else:
                rows, more = await service.list_target_page(_caller(info), space_id, cursor)
            return {"publications": rows, "has_more": more is not None, "next_cursor": more}

        return await _run("publication_list", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False))
    async def publication_review(
        publication_id: Annotated[str, Field(description="Publication identifier")],
        decision: Annotated[Literal["approve", "reject"], Field(description="Your decision on the reviewed snapshot")],
        revision: _REVISION,
        payload_sha256: _SHA,
        destination_space_id: _DESTINATION,
        reason: Annotated[str, Field(description="Optional rejection reason (500 characters)")] = "",
    ) -> dict:
        """Approve or reject the exact snapshot you reviewed as manager of its destination space."""

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            expected = dict(revision=revision, payload_sha256=payload_sha256, destination_space_id=destination_space_id)
            return {"publication": await _service().review(_caller(info), publication_id, decision, expected, reason)}

        return await _run("publication_review", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=True))
    async def publication_apply(
        publication_id: Annotated[str, Field(description="Publication identifier")],
        revision: _REVISION,
        payload_sha256: _SHA,
        destination_space_id: _DESTINATION,
        recover: Annotated[
            bool, Field(description="Resume after a resumable recovery state (target managers only)")
        ] = False,
    ) -> dict:
        """Continue applying an approved snapshot to its destination; never duplicates.

        For the source owner's publishing agent or a destination manager. The
        result's ``application`` reports completed, applying (documents still
        ingesting), retryable, refused or recovery-required with its reason.
        """

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            expected = dict(revision=revision, payload_sha256=payload_sha256, destination_space_id=destination_space_id)
            return {"publication": await _service().apply(_caller(info), publication_id, expected, recover=recover)}

        return await _run("publication_apply", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True))
    async def publication_policy_get(
        space_id: Annotated[str, Field(description="Target space identifier")],
    ) -> dict:
        """Read a space's publication policy (approval mode and admitted proposers). Needs manage on the space."""

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            return {"policy": await _service().policy_get(_caller(info), space_id)}

        return await _run("publication_policy_get", action)

    @mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False))
    async def publication_policy_set(
        space_id: Annotated[str, Field(description="Target space identifier")],
        mode: Annotated[Literal["approval", "direct"], Field(description="'approval' (default) or 'direct' for target writers")],
        proposers: Annotated[
            list[dict[str, str]],
            Field(description="Admitted proposers: [{kind:'user'|'group', id}] — a distinct, bounded permission"),
        ],
        expected_revision: Annotated[int, Field(description="Policy revision you read (0 when none)", ge=0)],
    ) -> dict:
        """Set who may propose into this space and whether writers publish directly. Needs manage on the space."""

        from ..auth.context import get_effective_token_info

        info = get_effective_token_info()
        if info is None:
            return {"status": "error", "message": "Authentication required"}

        async def action():
            return {
                "policy": await _service().policy_set(
                    _caller(info), space_id, mode=mode, proposers=proposers, expected_revision=expected_revision
                )
            }

        return await _run("publication_policy_set", action)

    return 10
