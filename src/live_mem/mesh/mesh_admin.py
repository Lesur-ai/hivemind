# -*- coding: utf-8 -*-
"""Admin control plane for Project Mesh pairing (P10-3, issue #191).

The operator console consumes ``/api/admin/mesh/*`` — **never** an MCP ``mesh_*``
tool (none is registered). This ASGI middleware sits behind ``AuthMiddleware``
(so it is never public) and enforces, for every request: an authenticated
deployment-operator browser session (or explicit legacy ``admin``), same-origin
(Origin/Referer) proof for mutations, a
purpose-specific ``confirm`` flag, bounded input, and safe errors. Responses and
errors carry only identifiers/digests — never invitation secrets (except the
create response, which returns the one-time secret exactly once), private keys,
snapshots, or note contents.
"""

from __future__ import annotations

import base64
from hashlib import sha256
from contextlib import nullcontext
import json
import re
from typing import Any, Optional

from ..auth.context import safe_error
from .browser_authority import authority, resource_authority, preview_authority
from hivemind_inference.maintenance import MaintenanceError
from ..core.hivemind import hive_status
from .pairing_service import MeshPairingService, MeshPairingServiceError
from .pairing_state import MeshPairingState

_PREFIX = "/api/admin/mesh/"
_MAX_BODY_BYTES = 262_144
_SPACE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}$")
_SOURCE_CURSOR_RE = re.compile(r"([0-9]{1,9})\.([0-9a-f]{16})")
_PAIR_ID_RE = re.compile(r"^pair_[0-9a-f]{32}$")


def _source_cursor(scope) -> Optional[tuple[int, Optional[str]]]:
    """The ``source_cursor`` query value as ``(offset, snapshot)``.

    Absent means the first page ``(0, None)``; a continuation is
    ``<offset>.<snapshot digest>``. ``None`` when malformed.
    """

    from urllib.parse import parse_qs

    raw = parse_qs(scope.get("query_string", b"").decode("ascii", "replace")).get("source_cursor")
    if not raw:
        return 0, None
    if len(raw) != 1:
        return None
    match = _SOURCE_CURSOR_RE.fullmatch(raw[0])
    if match is None:
        return None
    return int(match.group(1)), match.group(2)


class MeshAdminMiddleware:
    """Handle ``/api/admin/mesh/*``; delegate everything else to ``app``."""

    def __init__(
        self, app: Any, pairing_service: MeshPairingService, *, process_lock: Any = None
    ) -> None:
        self._app = app
        self._service = pairing_service
        # The Mesh process-identity lock (the same one the peer router requires):
        # only the single leader process may serve Mesh mutations, so its in-process
        # store locks are the whole serialization. A pre-fork worker that inherited
        # the app but does not hold the lock must refuse — otherwise concurrent admin
        # requests across processes would not be serialized by those locks.
        self._process_lock = process_lock

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope.get("type") != "http" or not str(scope.get("path", "")).startswith(_PREFIX):
            await self._app(scope, receive, send)
            return
        # Recheck process-identity ownership per request (mirrors the peer router):
        # a worker that lost or never held the Mesh leader lock cannot mutate.
        if self._process_lock is not None and getattr(self._process_lock, "acquired", False) is not True:
            await self._json(send, {"status": "error", "message": "mesh not available on this process"}, status=503)
            return
        action = str(scope.get("path", ""))[len(_PREFIX):]
        error, native_operator = authority()
        if error is not None:
            self._audit(action, native_operator, 'refused')
            await self._json(send, error, status=403)
            return
        method = scope.get("method")
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        try:
            if method == "GET" and action == "availability":
                # Deliberately lightweight capability probe for the admin
                # shell.  Process-lock ownership and admin permission were
                # already checked above; unlike /status this performs no
                # storage scan or source-readiness classification.
                await self._json(send, {"status": "ok"})
                return
            if method == "GET" and action == "status":
                cursor = _source_cursor(scope)
                if cursor is None:
                    await self._json(
                        send,
                        {"status": "error", "code": "mesh_status_cursor_invalid",
                         "message": "invalid status cursor"},
                        status=400,
                    )
                    return
                result = await self._status(
                    source_offset=cursor[0], source_snapshot=cursor[1]
                )
                error, _ = authority()
                if error is not None:
                    await self._json(send, error, status=403)
                    return
                result['pairings'] = [row for row in result['pairings']
                    if resource_authority(row['space_id'], ('read',))[0] is None]
                result['source_readiness'] = [row for row in result['source_readiness']
                    if resource_authority(row['space_id'], ('read',))[0] is None]
                result['eligible_spaces'] = [space for space in result['eligible_spaces']
                    if resource_authority(space, ('read','manage'))[0] is None]
                await self._json(send, result)
                return
            if method == "GET" and action.startswith("source-readiness/"):
                space_id = action[len("source-readiness/"):]
                if not _SPACE_ID_RE.fullmatch(space_id):
                    await self._json(
                        send,
                        {"status": "error", "message": "invalid space id"},
                        status=400,
                    )
                    return
                error, _ = resource_authority(space_id, ('read',))
                if error is not None:
                    await self._json(send, error, status=403)
                    return
                source = await self._service.inspect_source_eligibility(space_id)
                await self._json(send, {"status": "ok", "source": source})
                return
            if method == "GET" and action.startswith("approval/"):
                # Read-only approval observation for the Join dialog (#604):
                # the console watches this, never the mutating enroll action.
                pair_id = action[len("approval/"):]
                if not _PAIR_ID_RE.fullmatch(pair_id):
                    await self._json(send, {"status": "error", "message": "invalid pair id"}, status=400)
                    return
                error, _, _ = await self._action_authority('approval', {'pair_id':pair_id})
                if error is not None:
                    await self._json(send, error, status=403)
                    return
                observed = await self._service.observe_target_approval(pair_id)
                await self._json(send, {"status": "ok", **observed})
                return
            if method == "GET" and action.startswith("members/"):
                space_id = action[len("members/"):]
                if not _SPACE_ID_RE.fullmatch(space_id):
                    await self._json(send, {"status": "error", "message": "invalid space id"}, status=400)
                    return
                error, _ = resource_authority(space_id, ('read',))
                if error is not None:
                    await self._json(send, error, status=403)
                    return
                await self._json(send, await self._members(space_id))
                return
            if method != "POST":
                await self._json(send, {"status": "error", "message": "not found"}, status=404)
                return
            if not _same_origin(headers):
                await self._json(send, {"status": "error", "message": "cross-origin refused"}, status=403)
                return
            body = await self._read_body(receive)
            data = json.loads(body.decode("utf-8")) if body else {}
            if not isinstance(data, dict):
                await self._json(send, {"status": "error", "message": "invalid body"}, status=400)
                return
            # The body may have waited across logout, grant reduction or expiry.
            # Recheck immediately before handing work to the durable Mesh owner.
            error, native_operator = authority()
            if error is not None:
                self._audit(action, native_operator, 'refused', data)
                await self._json(send, error, status=403)
                return
            if native_operator is not None and action in {'evict', 'force-evict-member', 'recover-orphaned-reservation'}:
                # Recovery attribution is authenticated, never a browser claim.
                data = {**data, 'operator': native_operator}
            if action == "invitation-preview":
                # Read-only: POST only keeps the invitation out of URLs/logs.
                # Same-origin still applies; there is nothing to confirm.
                invitation, source_endpoint = _preview_fields(data)
                preview = await self._service.preview_invitation(
                    base64.urlsafe_b64decode(invitation.encode("ascii")),
                    source_endpoint=source_endpoint,
                )
                error, native_operator = preview_authority(preview)
                if error is not None:
                    self._audit(action, native_operator, 'refused', data)
                    await self._json(send, error, status=403)
                    return
                await self._json(send, {"status": "ok", **preview})
                return
            if data.get("confirm") is not True:
                await self._json(send, {"status": "error", "message": "explicit confirmation required"}, status=400)
                return
            from ..auth.context import get_effective_token_info, is_browser
            info = get_effective_token_info()
            if is_browser(info):
                # #1665: before any space or pair lookup, for every mutation.
                from ..core.auth_stepup import StepUpRequired, refusal, require_identity
                try:
                    require_identity(info)
                except StepUpRequired:
                    self._audit(action, native_operator, 'refused', data)
                    await self._json(send, refusal(), status=403)
                    return
            from hivemind_inference.selective_maintenance import operation
            async with operation('core', data.get('space_id') or '*', 'mutation'):
                # Maintenance and retained-pair lookup can wait. The action
                # evaluator rechecks current identity/resource after both.
                error, native_operator = authority()
                if error is not None:
                    self._audit(action, native_operator, 'refused', data)
                    await self._json(send, error, status=403)
                    return
                error, native_operator, identifiers = await self._action_authority(action, data)
                if error is not None:
                    self._audit(action, native_operator, 'refused', identifiers)
                    await self._json(send, error, status=403)
                    return
                self._audit(action, native_operator, 'admitted', identifiers)
                try:
                    from .authority_store import Lifecycle, PENDING, reconcile, recover_pending, runtime_store, lifecycle_lock
                    _validate_mutation(action, data)
                    runtime = runtime_store()
                    async with lifecycle_lock(self._service, identifiers['space_id']) if runtime is not None else nullcontext():
                        if runtime is not None:
                            # A refused pair command may retain a binding prefix.
                            # Positive signed-owner proof can settle it now instead
                            # of blocking unrelated pairs until the daily job.
                            await recover_pending(runtime, self._service, space_id=identifiers['space_id'], pair_only=True,
                                keep_owner=identifiers.get('owner'), keep_request=sha256(body).hexdigest())
                        lifecycle = Lifecycle(self._service, scope, action, identifiers, body)
                        token = PENDING.set(lifecycle)
                        try:
                            if (action not in {'prepare-source', 'invitation', 'accept', 'recover-orphaned-reservation'}
                                    and not identifiers.get('terminal_target')):
                                lifecycle.begin(identifiers.get('owner'))
                            result = await self._dispatch(action, data)
                            # Successful idempotent/read-only returns have no new
                            # durable write but still settle their local admission.
                            lifecycle.begin()
                            if lifecycle.admission is not None:
                                await reconcile(self._service, lifecycle.admission.space_id, lifecycle.admission, result)
                        finally:
                            PENDING.reset(token)
                except MeshPairingServiceError:
                    self._audit(action, native_operator, 'refused', identifiers)
                    raise
                except BaseException:
                    self._audit(action, native_operator, 'unconfirmed', identifiers)
                    raise
                self._audit(action, native_operator, 'completed', identifiers)
            await self._json(send, {"status": "ok", **result})
        except MaintenanceError:
            await self._json(send, {"status": "error", "code": "maintenance_paused"}, status=503)
        except MeshPairingServiceError as exc:
            if exc.code in {'access_denied', 'step_up_required'}:
                status = 403
            elif exc.code in {
                'source_state_changed',
                'mesh_effect_pending',
                'mesh_status_inventory_changed',
            }:
                status = 409
            elif exc.code in {
                "mesh_status_inventory_unavailable",
                "mesh_status_inventory_too_large",
            }:
                status = 503
            else:
                status = 400
            await self._json(
                send,
                {"status": "error", "code": exc.code, "message": exc.safe_message},
                status=status,
            )
        except (KeyError, ValueError, TypeError):
            await self._json(send, {"status": "error", "message": "invalid request"}, status=400)
        except Exception as exc:  # pragma: no cover - defensive
            await self._json(send, safe_error(exc, "mesh_admin"), status=500)

    @staticmethod
    def _audit(action: str, operator: Optional[str], outcome: str, identifiers: Optional[dict] = None) -> None:
        if operator is None:
            return  # legacy attribution remains with the existing owners
        import logging
        from ..middleware import current_request_id
        # Closed action vocabulary: never log arbitrary path/body/secret values.
        if action not in {'invitation-preview', 'prepare-source', 'invitation', 'accept', 'approve', 'enroll',
                          'resync', 'recover-orphaned-reservation', 'abandon', 'resume',
                          'cancel', 'evict', 'force-evict-member'}:
            action = 'unknown'
        identifiers = identifiers or {}
        bounded = {key:value for key, regex in (('space_id', _SPACE_ID_RE), ('pair_id', _PAIR_ID_RE))
                   if isinstance(value := identifiers.get(key), str) and regex.fullmatch(value)}
        logging.getLogger('live_mem.audit').info(json.dumps(dict(
            event='mesh_operator_action', action=action, operator=operator,
            request_id=current_request_id.get(), outcome=outcome, **bounded)))

    async def _action_authority(self, action: str, data: dict):
        error, operator = authority()
        if error is not None or operator is None:
            return error, operator, data  # explicit legacy compatibility
        pair_id = data.get('pair_id')
        identifiers = {}
        if action in {'prepare-source', 'invitation'}:
            space_id, required = data.get('space_id'), ('read', 'manage')
        elif action == 'accept':
            space_id, required = data.get('target_space_id'), ('write', 'manage')
        elif action in {'approve','enroll','resume','resync','abandon','cancel','evict',
                        'force-evict-member','recover-orphaned-reservation','approval'}:
            session = await self._service.store.get_session(pair_id) if isinstance(pair_id, str) and _PAIR_ID_RE.fullmatch(pair_id) else None
            space_id = session.space_id if session is not None else (
                data.get('space_id') if action == 'recover-orphaned-reservation' else None)
            identifiers['pair_id'] = pair_id
            if session is not None:
                identifiers['terminal_target'] = session.role == 'target' and session.state in ('cancelled', 'refused', 'expired')
                identifiers['owner'] = dict(kind='pair', role=session.role, pair_id=pair_id, digest=session.invitation_digest)
                if session.role == 'target':
                    identifiers['owner']['scopes_digest'] = self._service._target_requested_scopes_digest(session)
            if action == 'approval':
                required = ('read',)
            elif action in {'cancel','evict','force-evict-member'}:
                required = ('manage',)
            elif action == 'approve' or action == 'resume' and session is not None and session.role == 'source':
                required = ('read','manage')
            else:
                required = ('write','manage')
        else:
            return None, operator, {}  # unknown dispatch still refuses
        identifiers['space_id'] = space_id
        identifiers['required_actions'] = required
        # This synchronous evaluator runs AFTER the awaited lookup. Caller space
        # aliases never select a pair action's authority. No grant/ceiling cache.
        error, operator = resource_authority(space_id, required)
        return error, operator, identifiers

    async def _dispatch(self, action: str, data: dict) -> dict:
        if action == "prepare-source":
            space_id, expected_state_token = _prepare_source_fields(data)
            return await self._service.prepare_source(
                space_id,
                expected_state_token=expected_state_token,
                quiesced=True,
            )
        if action == "invitation":
            out = await self._service.create_invitation(
                _req_str(data, "space_id"), requested_scopes=_scopes(data)
            )
            # The one-time secret + signed invitation are shown to the operator
            # exactly once (base64url); the digest-only session persists.
            return {
                "pair_id": out["pair_id"],
                "secret": out["secret"],
                "invitation": base64.urlsafe_b64encode(out["invitation_bytes"]).decode("ascii"),
                "source_endpoint": out["source_endpoint"],
                "source_fingerprint": out["source_fingerprint"],
            }
        if action == "accept":
            (
                invitation,
                target_space_id,
                secret,
                source_endpoint,
                scopes,
            ) = _accept_fields(data)
            invitation_bytes = base64.urlsafe_b64decode(invitation.encode("ascii"))
            return await self._service.accept_invitation(
                invitation_bytes,
                target_space_id,
                secret=secret,
                source_endpoint=source_endpoint,
                requested_scopes=scopes,
                quiesced=True,
            )
        if action == "approve":
            return await self._service.approve(_req_str(data, "pair_id"))
        if action == "enroll":
            # Action 3 (target side): drive bootstrap import + final ACK + await
            # activation. Serialized and re-entrant inside the service.
            return await self._service.run_target_enrollment(_req_str(data, "pair_id"))
        if action == "resync":
            # Corrupt-import recovery (target side): teardown-to-blank + re-import
            # + re-drive to active, consuming the signed blocked-recovery evidence.
            return await self._service.resync(_req_str(data, "pair_id"))
        if action == "recover-orphaned-reservation":
            # Compatibility recovery for the old reserve-only crash prefix.
            # It is deliberately explicit/operator-gated rather than allowing
            # accept() to infer identity from unbound caller input.
            return await self._service.recover_orphaned_target_reservation(
                _req_str(data, "pair_id"),
                space_id=_req_str(data, "space_id"),
                operator=_req_str(data, "operator"),
            )
        if action == "abandon":
            # Target-side give-up: after the source has evicted/cancelled this
            # pairing, release the target's OWN reservation + teardown + cancel.
            return await self._service.abandon(_req_str(data, "pair_id"))
        if action == "resume":
            return await self._service.resume(_req_str(data, "pair_id"))
        if action == "cancel":
            return await self._service.cancel(_req_str(data, "pair_id"))
        if action == "evict":
            return await self._service.evict(
                _req_str(data, "pair_id"), operator=_req_str(data, "operator"), reason=str(data.get("reason", ""))
            )
        if action == "force-evict-member":
            # Operator-forced removal of a DEAD active target (epoch-advancing
            # member eviction) when resume cannot converge and pairing evict
            # correctly refuses a promoted member. The operator asserts the node is
            # dead (split-brain if it is actually alive).
            return await self._service.force_evict_member(
                _req_str(data, "pair_id"), operator=_req_str(data, "operator"), reason=str(data.get("reason", ""))
            )
        raise MeshPairingServiceError("unknown_action", "unknown admin mesh action")

    async def _status(
        self, source_offset: int = 0, source_snapshot: Optional[str] = None
    ) -> dict:
        sessions, pairings_truncated = (
            await self._service.store.list_sessions_diagnostic(
                max_sessions=self._service.STATUS_MAX_SESSIONS
            )
        )
        source_readiness_unavailable = False
        source_readiness_truncated = False
        source_readiness_unavailable_reason = ""
        source_next_offset = None
        source_snapshot_out = None
        try:
            source_readiness, source_next_offset, source_snapshot_out = (
                await self._service.list_source_eligibility_page(
                    offset=source_offset, snapshot=source_snapshot
                )
            )
        except MeshPairingServiceError as exc:
            if exc.code not in {
                "mesh_status_inventory_unavailable",
                "mesh_status_inventory_too_large",
            }:
                raise
            # Source readiness is an enrichment of the established admin status
            # surface. Inventory failure must not hide pairing lifecycle or
            # recovery controls; return no partial eligibility projection and an
            # explicit non-authoritative diagnostic instead.
            source_readiness = []
            source_readiness_unavailable = True
            source_readiness_truncated = (
                exc.code == "mesh_status_inventory_too_large"
            )
            source_readiness_unavailable_reason = exc.code
        eligible_spaces = [
            source["space_id"]
            for source in source_readiness
            if source.get("can_create_invitation") is True
        ]
        pairings = []
        for s in sessions:
            entry = {
                "pair_id": s.pair_id,
                "role": s.role,
                "state": s.state,
                "space_id": s.space_id,
                "source_fingerprint": s.source_fingerprint,
                "source_endpoint": s.source_endpoint,
                "target_fingerprint": s.target_fingerprint,
                "target_endpoint": s.target_endpoint,
                "granted_scopes": list(s.granted_scopes),
                "created_at_ms": s.created_at_ms,
                "updated_at_ms": s.updated_at_ms,
                "expires_at_ms": s.expires_at_ms,
                "last_error": s.last_error,
                # Progressive-disclosure diagnostics only (design pack §4) —
                # never rendered in the normal three-action flow.
                "base_epoch": s.base_epoch,
                "invitation_digest": s.invitation_digest,
                "claim_digest": s.claim_digest,
                "approval_digest": s.approval_digest,
                "bootstrap_manifest_digest": s.bootstrap_manifest_digest,
                "activation_event_id": s.activation_event_id,
            }
            if s.state == MeshPairingState.BLOCKED_RECOVERY.value:
                next_action, phase = await self._blocked_recovery_hint(s.pair_id)
                if next_action is not None:
                    entry["next_action"] = next_action
                    entry["phase"] = phase
            pairings.append(entry)
        config = self._service._config
        return {
            "status": "ok",
            "enabled": True,
            # Same signal the middleware already 503s mutations on — surfaced
            # for the read-only status display too (design pack §6).
            "healthy": self._process_lock is None or getattr(self._process_lock, "acquired", False) is True,
            "display_name": config.display_name,
            "public_url": config.public_url,
            "fingerprint": config.fingerprint,  # public identifier only
            "pairings": pairings,
            "pairings_truncated": pairings_truncated,
            # One server-owned predicate feeds both fields. ``eligible_spaces``
            # is only an id projection, never an independently drifting check.
            "source_readiness": source_readiness,
            "eligible_spaces": eligible_spaces,
            "source_readiness_unavailable": source_readiness_unavailable,
            "source_readiness_truncated": source_readiness_truncated,
            "source_readiness_unavailable_reason": (
                source_readiness_unavailable_reason
            ),
            # One page of at most STATUS_MAX_SPACES spaces; follow the cursor for
            # the rest. Only a targeted durable reinspection authorises an action.
            "source_readiness_next_cursor": (
                None
                if source_next_offset is None or source_snapshot_out is None
                else f"{source_next_offset}.{source_snapshot_out}"
            ),
        }

    async def _blocked_recovery_hint(self, pair_id: str) -> tuple[Optional[str], Optional[str]]:
        # Best-effort diagnostic only: resume()/evict() re-verify this evidence
        # themselves before acting, so a failure here never masks a real check
        # — it only means the admin console shows a generic recovery choice
        # instead of the recorded one.
        try:
            signed = await self._service.store.get_evidence(pair_id)
            if signed is None:
                return None, None
            signed.verify(self._service._config.public_key)
        except Exception:
            return None, None
        return signed.evidence.next_action, signed.evidence.phase

    async def _members(self, space_id: str) -> dict:
        status = await hive_status(self._service._storage_factory(), space_id)
        sessions, sessions_truncated = (
            await self._service.store.list_sessions_diagnostic(
                max_sessions=self._service.STATUS_MAX_SESSIONS
            )
        )
        peer_info: dict[str, dict[str, Any]] = {}
        for s in sessions:
            for fingerprint, endpoint, scopes in (
                (s.source_fingerprint, s.source_endpoint, None),
                (s.target_fingerprint, s.target_endpoint, s.granted_scopes),
            ):
                if not fingerprint or ":" not in fingerprint:
                    continue
                node_id = fingerprint.split(":", 1)[1]
                peer_info[node_id] = {
                    "fingerprint": fingerprint,
                    "endpoint": endpoint,
                    "scopes": list(scopes) if scopes else None,
                }
        members = []
        for peer in status.get("peers", []):
            if peer.get("status") != "active":
                continue
            extra = peer_info.get(peer.get("node_id", ""), {})
            members.append(
                {
                    "node_id": peer.get("node_id", ""),
                    "display_name": peer.get("display_name") or "",
                    "endpoint": extra.get("endpoint") or peer.get("endpoint") or "",
                    "fingerprint": extra.get("fingerprint") or "",
                    "scopes": extra.get("scopes"),
                }
            )
        return {
            "status": "ok",
            "space_id": space_id,
            "membership_epoch": status.get("membership_epoch"),
            "members": members,
            "pairing_metadata_truncated": sessions_truncated,
        }

    async def _read_body(self, receive: Any) -> bytes:
        chunks = bytearray()
        while True:
            message = await receive()
            if message.get("type") != "http.request":
                break
            chunks.extend(message.get("body", b""))
            if len(chunks) > _MAX_BODY_BYTES:
                raise ValueError("admin body too large")
            if not message.get("more_body", False):
                break
        return bytes(chunks)

    async def _json(self, send: Any, data: dict, status: int = 200) -> None:
        body = json.dumps(data, ensure_ascii=False, default=str).encode("utf-8")
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json; charset=utf-8"),
                    (b"content-length", str(len(body)).encode("ascii")),
                    (b"cache-control", b"no-store"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})


def _req_str(data: dict, key: str) -> str:
    value = data.get(key)
    if type(value) is not str or not value:
        raise MeshPairingServiceError("invalid_field", f"missing or invalid {key!r}")
    return value


def _validate_mutation(action: str, data: dict) -> None:
    """Reject malformed input before retaining a store admission."""
    if action == 'prepare-source':
        _prepare_source_fields(data)
    elif action == 'accept':
        invitation, *_ = _accept_fields(data)
        base64.urlsafe_b64decode(invitation.encode('ascii'))
    elif action == 'invitation':
        _req_str(data, 'space_id')
        _scopes(data)
    elif action in {'approve', 'enroll', 'resync', 'abandon', 'resume', 'cancel',
                    'evict', 'force-evict-member', 'recover-orphaned-reservation'}:
        _req_str(data, 'pair_id')
        if action in {'evict', 'force-evict-member', 'recover-orphaned-reservation'}:
            _req_str(data, 'operator')
        if action == 'recover-orphaned-reservation':
            _req_str(data, 'space_id')
    else:
        raise MeshPairingServiceError('unknown_action', 'unknown admin mesh action')


def _prepare_source_fields(data: dict) -> tuple[str, str]:
    """Validate the closed, purpose-specific prepare-source request shape."""

    expected_fields = {
        "space_id",
        "confirm",
        "quiesced",
        "expected_state_token",
    }
    if set(data) != expected_fields:
        raise MeshPairingServiceError(
            "invalid_field", "invalid source preparation request"
        )
    if data.get("confirm") is not True:
        raise MeshPairingServiceError(
            "confirmation_required", "explicit confirmation required"
        )
    if data.get("quiesced") is not True:
        raise MeshPairingServiceError(
            "quiescence_required", "writers-quiesced confirmation is required"
        )
    return _req_str(data, "space_id"), _req_str(data, "expected_state_token")


def _preview_fields(data: dict) -> tuple[str, str]:
    """Closed preview shape: the one-time secret is refused, never forwarded."""

    if set(data) != {"invitation", "source_endpoint"}:
        raise MeshPairingServiceError(
            "invalid_field", "invalid invitation preview request"
        )
    return _req_str(data, "invitation"), _req_str(data, "source_endpoint")


def _accept_fields(data: dict) -> tuple[str, str, str, str, tuple[str, ...]]:
    """Validate the closed, purpose-specific target-acceptance request shape."""

    expected_fields = {
        "confirm",
        "invitation",
        "quiesced",
        "scopes",
        "secret",
        "source_endpoint",
        "target_space_id",
    }
    if set(data) != expected_fields:
        raise MeshPairingServiceError(
            "invalid_field", "invalid target acceptance request"
        )
    if data.get("confirm") is not True:
        raise MeshPairingServiceError(
            "confirmation_required", "explicit confirmation required"
        )
    if data.get("quiesced") is not True:
        raise MeshPairingServiceError(
            "quiescence_required", "writers-quiesced confirmation is required"
        )
    return (
        _req_str(data, "invitation"),
        _req_str(data, "target_space_id"),
        _req_str(data, "secret"),
        _req_str(data, "source_endpoint"),
        _scopes(data),
    )


def _scopes(data: dict) -> tuple[str, ...]:
    scopes = data.get("scopes", ["read"])
    if type(scopes) is not list or any(type(s) is not str for s in scopes):
        raise MeshPairingServiceError("invalid_scopes", "invalid scopes")
    return tuple(scopes)


def _same_origin(headers: dict) -> bool:
    # Defense-in-depth beyond the SameSite=Strict auth cookie: a mutating request
    # must carry an Origin (or Referer) whose host matches the request Host.
    host = headers.get(b"host")
    if host is None:
        return False
    origin = headers.get(b"origin")
    if origin is not None:
        return origin.split(b"//", 1)[-1].split(b"/", 1)[0] == host
    referer = headers.get(b"referer")
    if referer is not None:
        return referer.split(b"//", 1)[-1].split(b"/", 1)[0] == host
    return False  # no Origin/Referer on a state-changing request -> refuse


__all__ = ["MeshAdminMiddleware"]
