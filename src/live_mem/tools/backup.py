# -*- coding: utf-8 -*-
"""
Outils MCP — Catégorie Backup (5 outils).

Sauvegarde et restauration d'espaces mémoire.

Permissions :
    - backup_create   ✏️ (write)   — Crée un snapshot d'espace
    - backup_list     🔑 (read)    — Liste les backups disponibles
    - backup_restore  🔧 (manage)  — Restaure un espace depuis un backup
    - backup_download 🔑 (read)    — Télécharge un backup (tar.gz base64)
    - backup_delete   🔧 (manage)  — Supprime un backup

Les backups sont des snapshots complets stockés dans _backups/ sur S3.
Voir S3_DATA_MODEL.md pour l'arborescence.
"""
from live_mem.auth.context import read_authority

from typing import Annotated
from hivemind_inference.space_archive import ArchiveError

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import Field


# LM2-09 fix : validation stricte du format backup_id avant tout accès S3.
# Le space_id doit matcher SPACE_ID_REGEX (déjà validé par check_access),
# et le timestamp doit matcher le format ISO produit par BackupService.create.
from ..core.backup_ids import parse_backup_id as _parse_backup_id


def register(mcp: MCPServer) -> int:
    """
    Enregistre les 5 outils backup sur l'instance MCP.

    Args:
        mcp: Instance MCPServer

    Returns:
        Nombre d'outils enregistrés (5)
    """

    @mcp.tool(
        description="Create an S3 backup of one space or all spaces.",
        annotations=ToolAnnotations(readOnlyHint=False, idempotentHint=False),
    )
    async def backup_create(
        space_id: Annotated[
            str,
            Field(
                description="Space to back up (empty means all spaces and requires admin)"
            ),
        ],
        description: Annotated[
            str,
            Field(
                default="",
                description="Optional backup description (for example, 'before migration')",
            ),
        ] = "",
        complete: Annotated[bool, Field(description="Complete consistent SHORT/MID/LONG archive (installed operator profile)")] = False,
    ) -> dict:
        """
        Crée un snapshot complet d'un espace sur S3.

        Copie tous les fichiers (meta, rules, notes, bank, synthesis)
        dans _backups/{space_id}/{timestamp}/.

        Si space_id est vide, crée un backup de TOUS les espaces
        (permission admin requise). Les erreurs sur un espace
        n'empêchent pas le backup des suivants.

        Args:
            space_id: Espace à sauvegarder (vide = tous, admin requis)
            description: Description du backup (optionnel)

        Returns:
            backup_id, nombre de fichiers, taille totale
        """
        from ..auth.context import (
            check_access,
            check_write_permission,
            check_admin_permission,
        )
        from ..core.backup import get_backup_service

        try:
            from ..auth.context import get_effective_token_info, is_managed
            info = get_effective_token_info()
            if type(complete) is not bool:
                return dict(status='error', code='invalid_request', message='complete must be a boolean')
            from ..auth.context import is_browser
            from ..auth.backup_authority import refusal, storage_for
            if is_browser(info):
                from ..core.auth_runtime import get_auth_runtime
                runtime = get_auth_runtime()
                store_mode = getattr(runtime, 'authority', None) is not None
                denied = refusal(space_id, 'write', operator=complete, _identity=info,
                                 store_mode=store_mode)
                if denied:
                    return denied
                if complete and store_mode:
                    from ..core.store_space_backup import create
                    return await create(runtime, info, space_id, description)
                if not complete:
                    from ..core.auth_personal_backup import browser_personal_space, create_personal_backup
                    owner = await read_authority(browser_personal_space, runtime, info, space_id, action='write')
                    if owner is not None:
                        return await create_personal_backup(runtime, info, space_id, description, owner=owner)
                    return await get_backup_service().create(space_id, description,
                        storage=storage_for(space_id, 'write', store_mode=store_mode))
            if complete:
                from ..core.store_space_backup import local_backup_runtime
                if (local := local_backup_runtime()) is not None:
                    # #2914: profile L on one active common space of a store-bound
                    # ``off`` deployment, audited as the local actor; never admin.
                    if not space_id:
                        return dict(status='error', code='backup_profile_unavailable',
                                    message='A complete archive covers exactly one common space.')
                    access_err = await read_authority(check_access, space_id)
                    if access_err:
                        return access_err
                    # Same level as a single-space backup: creating one writes.
                    write_err = check_write_permission()
                    if write_err:
                        return write_err
                    from ..core.store_space_backup import create, local_actor
                    return await create(local, await read_authority(local_actor, local), space_id, description)
                if is_managed(info) or not space_id:
                    return dict(status='error', code='backup_profile_unavailable', message='Complete archives require a qualified operator space.')
                from ..core.complete_backup import create
                return await create(space_id, description)
            if is_managed(info):
                from ..core.auth_runtime import get_auth_runtime
                from ..core.auth_personal_backup import create_personal_backup
                runtime = get_auth_runtime()
                if getattr(runtime, 'authority', None) is None:
                    from .exposure import ManagedAccess
                    return dict(status='error', code=ManagedAccess.COMMIT_UNQUALIFIED.value,
                        message="'backup_create' has no qualified managed commit on this deployment")
                return await create_personal_backup(runtime, info, space_id, description)
            if not space_id:
                # Backup ALL spaces — admin only
                admin_err = check_admin_permission()
                if admin_err:
                    return admin_err
                return await get_backup_service().create_all(description)
            else:
                # Backup single space — write permission
                access_err = (await read_authority(check_access, space_id))
                if access_err:
                    return access_err

                write_err = check_write_permission()
                if write_err:
                    return write_err

                return await get_backup_service().create(space_id, description)
        except ArchiveError as e:
            return dict(status='error', code=str(e), message='Backup operation refused: '+str(e))
        except Exception as e:
            from ..auth.context import safe_error

            return safe_error(e, "backup")

    @mcp.tool(
        description="List backups visible to the caller.",
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def backup_list(
        space_id: Annotated[
            str,
            Field(
                default="",
                description="Filter by space (empty = all accessible spaces)",
            ),
        ] = "",
    ) -> dict:
        """
        Liste les backups disponibles.

        Si space_id est fourni, ne liste que les backups de cet espace.
        Sinon, liste tous les backups de tous les espaces accessibles.

        Args:
            space_id: Filtrer par espace (vide = tous)

        Returns:
            Liste des backups avec backup_id et timestamp
        """
        # HM-04 fix : lire le store FRAIS (_get_effective_token_info) et non le
        # contextvar figé. Dans une session MCP Streamable-HTTP, current_token_info
        # est la copie gelée à l'init de session — un token rétrogradé/rescopé
        # en cours de session continuait à filtrer sur ses anciennes permissions
        # (persistance de privilège). Aligne backup_list sur ses sœurs
        # (space_list, bank_stale_spaces, bank_consolidation_queues).
        from ..auth.context import _get_effective_token_info, check_access
        from ..core.backup import get_backup_service

        try:
            token_info = _get_effective_token_info()
            if token_info is None:
                return {"status": "error", "message": "Authentication required"}

            # Native import status is also readable by the operator/creator
            # while its reserved target is deliberately still preparing.
            from ..auth.context import is_browser, is_native
            from ..core.store_space_backup import local_backup_runtime, local_spaces, visible_incarnation
            local_runtime = local_backup_runtime()
            local_scope = (await read_authority(local_spaces, local_runtime, space_id, restoring=True)
                           if local_runtime is not None else None)
            # #2950 round 1 F2: a local import's reserved target is not an active
            # space yet; its attempt stays listable. ``local_spaces`` admits only a
            # common, non-Mesh ``preparing`` row bound to an audited local restore
            # preparation, so sealed and every other non-active space stay refused.
            restoring = (local_scope is not None and space_id in local_scope
                         and local_scope[space_id]['status'] == 'preparing')
            if space_id and not is_native(token_info) and not restoring:
                access_err = (await read_authority(check_access, space_id))
                if access_err:
                    return access_err

            native_runtime = None
            if is_native(token_info):
                from ..core.auth_runtime import get_auth_runtime
                from ..core.store_space_backup import common_space
                native_runtime = get_auth_runtime()
                if not space_id:
                    from ..core.store_space_backup import list_visible
                    return await list_visible(native_runtime, token_info)
                if is_browser(token_info):
                    from ..core.auth_personal_backup import browser_personal_space, list_personal_backups
                    owner = await read_authority(browser_personal_space, native_runtime, token_info, space_id)
                    if owner is not None:
                        return await list_personal_backups(native_runtime, token_info, owner)
                space = await read_authority(common_space, native_runtime, token_info, space_id)
            result = await get_backup_service().list_backups(space_id)

            if result.get('status') == 'ok':
                from ..core.complete_backup import enrich
                result['backups'] = await enrich(result['backups'])
                result['total'] = len(result['backups'])

            if local_scope is not None:
                if result.get('status') == 'ok':
                    rows = await visible_incarnation(local_runtime, result['backups'], local_scope)
                    current = await read_authority(local_spaces, local_runtime, space_id, restoring=True)
                    current_ids = {sid for sid, row in current.items() if row == local_scope.get(sid)}
                    rows = [row for row in rows if row['backup_id'].split('/', 1)[0] in current_ids]
                    result.update(backups=rows, total=len(rows))
                return result

            # Filtrage par space_ids du token (alignement Graph Memory v0.7.0)
            # Un client ne doit voir que les backups des spaces autorisés.
            # Admin bypass. Non-admin + allowed=[] → aucun backup (v1.5.0).
            from ..auth.context import listable_space_ids

            allowed = (await read_authority(listable_space_ids, token_info))
            from ..core.local_mode import space_visible
            if result.get("status") == "ok" and not all(
                    space_visible(b.get("space_id", b.get("backup_id", "").split("/")[0]))
                    for b in result.get("backups", [])):
                # LOCAL-2 (§5): backups of a sealed space are never listed.
                visible = [b for b in result.get("backups", [])
                           if space_visible(b.get("space_id", b.get("backup_id", "").split("/")[0]))]
                result.update(backups=visible, total=len(visible))
            if allowed is not None and result.get("status") == "ok" and not space_id:
                filtered = [
                    b
                    for b in result.get("backups", [])
                    if b.get("space_id", b.get("backup_id", "").split("/")[0])
                    in allowed
                ]
                result["backups"] = filtered
                result["total"] = len(filtered)
                result["filtered_by_token"] = True

            if native_runtime is not None:
                from ..core.store_space_backup import prove_incarnation
                if result.get('status') == 'ok':
                    visible = await visible_incarnation(native_runtime, result['backups'], {space_id: space})
                    result.update(backups=visible, total=len(visible))
                await read_authority(prove_incarnation, native_runtime, token_info, space)
                if is_browser(token_info) and result.get('status') == 'ok':
                    from ..core.store_space_backup import annotate_scoped
                    await read_authority(annotate_scoped, native_runtime, token_info, space_id, result)
            return result
        except ArchiveError as e:
            return dict(status='error', code=str(e), message='Backup operation refused: '+str(e))
        except Exception as e:
            from ..auth.context import safe_error

            return safe_error(e, "backup")

    @mcp.tool(
        annotations=ToolAnnotations(
            readOnlyHint=False, destructiveHint=True, idempotentHint=False
        )
    )
    async def backup_restore(
        backup_id: Annotated[
            str,
            Field(description="Backup identifier in 'space_id/timestamp' format"),
        ],
        confirm: Annotated[
            bool,
            Field(
                default=False,
                description="Must be true to confirm the restore operation",
            ),
        ] = False,
        unsafe_recovery: Annotated[
            bool,
            Field(
                default=False,
                description=(
                    "Explicitly allow a forward-only restore over an existing "
                    "shared space in an unsafe recovery state. The operation "
                    "records an audit event, requires peer resynchronization, "
                    "and never bypasses corruption checks."
                ),
            ),
        ] = False,
        archive_base64: Annotated[str, Field(description="Complete archive imported on an empty recovery instance")] = "",
    ) -> dict:
        """
        Restore a space from a backup.

        By default, the target space must not already exist. An explicit
        ``confirm=True`` acknowledgement is always required.

        Restoring over an existing shared or unsafe Hivemind space is refused
        unless ``unsafe_recovery=True`` is supplied explicitly. Corrupted state
        always fails closed, regardless of that flag.

        Unsafe recovery advances coordination state rather than rolling it
        backward, preserves deletion knowledge, clears incompatible queued
        work, records the recovery, and places the node in a state that requires
        peer resynchronization. If the safety preconditions cannot be proven,
        the restore is refused without mutation.

        Args:
            backup_id: Identifier in ``space_id/timestamp`` format.
            confirm: Must be true to acknowledge the destructive restore.
            unsafe_recovery: Explicitly authorize forward-only recovery over an
                existing shared space in an unsafe state.

        Returns:
            Restored file count and recovery status.
        """
        from ..auth.context import check_access, check_manage_permission
        from ..core.backup import get_backup_service

        try:
            # LM2-09 fix : valider le format backup_id AVANT tout accès S3
            space_id, _ts, parse_err = _parse_backup_id(backup_id)
            if parse_err:
                return parse_err

            from ..auth.context import get_effective_token_info, is_browser
            from ..core.complete_backup import TRANSFER
            transfer = TRANSFER.get()
            importing = bool(archive_base64) or transfer is not None and (
                transfer.get('upload') is not None or transfer.get('upload_16') is not None)
            from ..core.store_space_backup import local_backup_runtime
            if importing and local_backup_runtime() is not None:
                # #2914: the import target does not exist yet. Admission proves the
                # local window, a never-used identifier and an empty destination.
                authority_err = None
            elif is_browser(get_effective_token_info()) and importing:
                from ..auth.backup_authority import restore_refusal
                authority_err = await read_authority(restore_refusal, space_id)
            else:
                from ..auth.backup_authority import refusal
                authority_err = (await read_authority(check_access, space_id)) or (
                    refusal(space_id, 'manage', operator=True) if is_browser(get_effective_token_info())
                    else check_manage_permission())
            if authority_err:
                return authority_err
            if confirm is not True:
                return {
                    "status": "error",
                    "message": "Restore refused: confirm=True is required.",
                }

            if is_browser(get_effective_token_info()) and unsafe_recovery:
                return dict(status='error', code='backup_profile_unavailable',
                            message='Shared-space recovery requires the existing dedicated operator recovery procedure.')
            from ..core.complete_backup import TRANSFER, import_archive
            transfer = TRANSFER.get()
            if transfer is not None and transfer.get('upload') is not None:
                from hivemind_inference.space_archive import require
                require(not unsafe_recovery, 'backup_authority_refused')
                return await import_archive(transfer['upload'], space_id)
            if transfer is not None and transfer.get('upload_16') is not None:
                # 1.6 archive import was browser-only and the store refuses every
                # browser archive restore (restore_refusal); its adapter is retired (#1731).
                return dict(status='error', code='backup_authority_refused',
                            message='Backup operation refused: backup_authority_refused')
            if archive_base64:
                import base64
                from hivemind_inference.space_archive import require, MAX_ARCHIVE
                from ..core.complete_backup import import_archive
                require(not unsafe_recovery and len(archive_base64) <= 4*((MAX_ARCHIVE+2)//3), 'backup_archive_capacity')
                blob = base64.b64decode(archive_base64, validate=True)
                return await import_archive(blob, space_id)
            if _ts.startswith('full-'):
                return dict(status='error', code='backup_import_required', message='Download this archive and import it into an eligible empty recovery destination.')

            from ..auth.backup_authority import storage_for
            from ..core.store_space_backup import local_backup_runtime, local_spaces, prove_incarnation
            if (runtime := local_backup_runtime()) is not None:
                from hivemind_inference.space_archive import require
                space = (await read_authority(local_spaces, runtime, space_id)).get(space_id)
                require(space is not None, 'backup_authority_refused')
                info = get_effective_token_info()
                def prove():
                    prove_incarnation(runtime, info, space, action='manage')
                return await get_backup_service().restore(backup_id, unsafe_recovery=unsafe_recovery,
                    storage=storage_for(space_id, 'manage', prove=prove), space=space)
            return await get_backup_service().restore(
                backup_id, unsafe_recovery=unsafe_recovery,
                **({'storage': storage_for(space_id, 'manage', operator=True)}
                   if is_browser(get_effective_token_info()) else {})
            )
        except ArchiveError as e:
            return dict(status='error', code=str(e), message='Backup operation refused: '+str(e))
        except Exception as e:
            from ..auth.context import safe_error

            return safe_error(e, "backup")

    @mcp.tool(
        description="Download a backup as a base64-encoded tar archive.",
        annotations=ToolAnnotations(readOnlyHint=True),
    )
    async def backup_download(
        backup_id: Annotated[
            str,
            Field(description="Backup identifier in 'space_id/timestamp' format"),
        ],
    ) -> dict:
        """
        Télécharge un backup en archive tar.gz (base64).

        Args:
            backup_id: Format "space_id/timestamp"

        Returns:
            Archive base64, taille, nombre de fichiers
        """
        # HM-04 fix : cohérence — store frais plutôt que contextvar figé.
        from ..auth.context import _get_effective_token_info, check_access
        from ..core.backup import get_backup_service

        try:
            token_info = _get_effective_token_info()
            if token_info is None:
                return {"status": "error", "message": "Authentication required"}

            # LM2-09 fix : valider strictement le backup_id avant accès S3
            space_id, _ts, parse_err = _parse_backup_id(backup_id)
            if parse_err:
                return parse_err

            access_err = (await read_authority(check_access, space_id))
            if access_err:
                return access_err

            from ..auth.context import is_browser, is_native
            from ..core.store_space_backup import common_space, local_backup_runtime, local_spaces, prove_incarnation
            runtime = local_backup_runtime()
            space = None
            if is_native(token_info):
                from ..core.auth_runtime import get_auth_runtime
                runtime = get_auth_runtime()
                if is_browser(token_info):
                    from ..core.auth_personal_backup import browser_personal_space, download_personal_backup
                    owner = await read_authority(browser_personal_space, runtime, token_info, space_id)
                    if owner is not None:
                        return await download_personal_backup(runtime, token_info, owner, backup_id)
                space = await read_authority(common_space, runtime, token_info, space_id)
            elif runtime is not None:
                from hivemind_inference.space_archive import require
                space = (await read_authority(local_spaces, runtime, space_id)).get(space_id)
                require(space is not None, 'backup_authority_refused')
            if _ts.startswith('full-'):
                from ..core.complete_backup import download
                result = await download(backup_id, **({'space': space} if space is not None else {}))
            else:
                from ..auth.backup_authority import storage_for
                result = await get_backup_service().download(backup_id,
                    storage=storage_for(space_id, 'read', store_mode=is_native(token_info)),
                    **({'space': space} if space is not None else {}))
            from ..auth.backup_authority import refusal
            if space is not None:
                from ..core.complete_backup import TRANSFER
                def prove():
                    prove_incarnation(runtime, token_info, space)
                await read_authority(prove)
                if (transfer := TRANSFER.get()) is not None:
                    transfer['prove'] = prove
            return refusal(space_id, store_mode=is_native(token_info)) or result
        except ArchiveError as e:
            return dict(status='error', code=str(e), message='Backup operation refused: '+str(e))
        except Exception as e:
            from ..auth.context import safe_error

            return safe_error(e, "backup")

    @mcp.tool(
        description="Permanently delete a backup.",
        annotations=ToolAnnotations(destructiveHint=True, idempotentHint=True),
    )
    async def backup_delete(
        backup_id: Annotated[
            str,
            Field(description="Backup identifier in 'space_id/timestamp' format"),
        ],
        confirm: Annotated[
            bool,
            Field(
                default=False,
                description="Must be true to confirm permanent deletion",
            ),
        ] = False,
    ) -> dict:
        """
        Supprime un backup (irréversible).

        Args:
            backup_id: Format "space_id/timestamp"
            confirm: Doit être True pour confirmer (sécurité)

        Returns:
            Nombre de fichiers supprimés
        """
        from ..auth.context import check_access, check_manage_permission
        from ..core.backup import get_backup_service

        try:
            # LM2-09 fix : valider le format backup_id AVANT tout accès S3
            space_id, _ts, parse_err = _parse_backup_id(backup_id)
            if parse_err:
                return parse_err

            # LM2-29 fix : check_access en plus de check_manage_permission
            # (cf. backup_restore — même rationale anti cross-tenant).
            access_err = (await read_authority(check_access, space_id))
            if access_err:
                return access_err

            from ..auth.context import get_effective_token_info, is_browser
            from ..auth.backup_authority import refusal
            info = get_effective_token_info()
            browser = is_browser(info)
            from ..core.store_space_backup import local_backup_runtime, local_spaces, prove_incarnation
            runtime = local_backup_runtime()
            space = None
            if browser:
                # D1 (#1994): current source manage on an active common,
                # non-Mesh space, through the store; operator status is
                # neither required nor sufficient.
                from ..core.auth_runtime import get_auth_runtime
                from ..core.store_space_backup import common_space
                runtime = get_auth_runtime()
                store_mode = getattr(runtime, 'authority', None) is not None
                manage_err = refusal(space_id, 'manage', _identity=info, store_mode=store_mode)
                if manage_err:
                    return manage_err
                space = await read_authority(common_space, runtime, info, space_id, action='manage')
            else:
                manage_err = check_manage_permission()
                if manage_err:
                    return manage_err
                if runtime is not None:
                    from hivemind_inference.space_archive import require
                    space = (await read_authority(local_spaces, runtime, space_id)).get(space_id)
                    require(space is not None, 'backup_authority_refused')

            def prove():
                prove_incarnation(runtime, info, space, action='manage')

            if confirm is not True:
                return {
                    "status": "error",
                    "message": "Deletion refused: confirm=True is required.",
                }

            if _ts.startswith('full-'):
                from ..core.complete_backup import delete
                if space is not None:
                    return await delete(backup_id, runtime=runtime, prove=prove, space=space)
                return await delete(backup_id)
            from ..auth.backup_authority import storage_for
            if space is not None:
                return await get_backup_service().delete(backup_id,
                    storage=storage_for(space_id, 'manage', store_mode=browser, prove=prove), space=space)
            return await get_backup_service().delete(backup_id, storage=storage_for(space_id, 'manage'))
        except ArchiveError as e:
            return dict(status='error', code=str(e), message='Backup operation refused: '+str(e))
        except Exception as e:
            from ..auth.context import safe_error

            return safe_error(e, "backup")

    return 5  # Nombre d'outils enregistrés
