# -*- coding: utf-8 -*-
"""#604 Join flow server support: invitation preview and approval observation.

Both admin endpoints are read-only. These tests pin the response contract and
prove, on two real in-process instances, that neither one writes storage, that
the preview never contacts the source, and that an observed approval is the
same verified approval enrollment then imports.
"""

from __future__ import annotations

import base64
import json

import pytest

from live_mem.mesh.mesh_admin import MeshAdminMiddleware
from live_mem.mesh.pairing_service import MeshPairingService, MeshPairingServiceError
from live_mem.mesh.router import MeshNamespaceRouter
from live_mem.mesh.transport import MeshTransportUnavailable
from tests.test_hivemind_state import FakeStorage
from tests.test_mesh_admin import _fallback as _admin_fallback
from tests.test_mesh_admin import _invoke as _admin_invoke
from tests.test_mesh_pairing_e2e import (
    A_URL,
    B_URL,
    NOW_MS,
    SPACE,
    AsgiPeerSender,
    _config,
    _fallback,
    _seed_blank_target,
    _seed_source,
)
from tests.test_mesh_router import FakeProcessLock, FakeReplayLedger

PREFIX = "ed25519-private:v1:"


def _priv(seed: int) -> str:
    return PREFIX + base64.urlsafe_b64encode(bytes([seed]) * 32).decode().rstrip("=")


class _CountingSender:
    def __init__(self, inner) -> None:
        self.inner = inner
        self.calls = 0

    async def send(self, method, path, *, headers, body):
        self.calls += 1
        return await self.inner.send(method, path, headers=headers, body=body)


class _Pair:
    """Source A (prepared space) and target B wired through their routers."""

    def __init__(self, *, seed_target: bool, clock=None) -> None:
        self.now = [NOW_MS]
        clock = clock or (lambda: self.now[0])
        self.a_config = _config(_priv(41), A_URL)
        self.b_config = _config(_priv(42), B_URL)
        self.a_storage, self.b_storage = FakeStorage(), FakeStorage()
        self.seed_target = seed_target
        self.peers: dict = {}
        self.b_sender = _CountingSender(AsgiPeerSender(self.peers, "A"))
        self.b_sender_override = None
        self.a_service = MeshPairingService(
            self.a_config, self.a_storage, clock_ms=clock,
            sender_factory=lambda _e: AsgiPeerSender(self.peers, "B"),
        )
        self.b_service = MeshPairingService(
            self.b_config, self.b_storage, clock_ms=clock,
            sender_factory=lambda _e: self.b_sender_override or self.b_sender,
        )
        for key, config, storage, service in (
            ("A", self.a_config, self.a_storage, self.a_service),
            ("B", self.b_config, self.b_storage, self.b_service),
        ):
            self.peers[key] = MeshNamespaceRouter(
                _fallback(), config=config, process_lock=FakeProcessLock(),
                storage_factory=lambda s=storage: s, replay_ledger=FakeReplayLedger(),
                clock_ms=clock, pairing_service=service,
            )
        self.b_admin = MeshAdminMiddleware(_admin_fallback, self.b_service)

    async def setup(self) -> "_Pair":
        await _seed_source(self.a_storage, self.a_config)
        if self.seed_target:
            await _seed_blank_target(self.b_storage)
        self.invite = await self.a_service.create_invitation(
            SPACE, requested_scopes=("read", "commit")
        )
        self.pair_id = self.invite["pair_id"]
        self.code = base64.urlsafe_b64encode(self.invite["invitation_bytes"]).decode("ascii")
        return self

    async def accept(self) -> dict:
        return await self.b_service.accept_invitation(
            self.invite["invitation_bytes"], SPACE, secret=self.invite["secret"],
            source_endpoint=A_URL, requested_scopes=("read", "commit"), quiesced=True,
        )

    async def preview(self, body=None, **kwargs):
        if body is None:
            body = {"invitation": self.code, "source_endpoint": A_URL}
        return await _admin_invoke(
            self.b_admin, "POST", "/api/admin/mesh/invitation-preview",
            body=json.dumps(body).encode(), origin=b"https://b.mesh.test", host=b"b.mesh.test",
            **kwargs,
        )

    async def observe(self, pair_id=None):
        return await _admin_invoke(
            self.b_admin, "GET", f"/api/admin/mesh/approval/{pair_id or self.pair_id}",
            origin=None, host=b"b.mesh.test",
        )


# ─────────────────────────── invitation preview ───────────────────────────


async def test_preview_projects_signed_summary_and_create_path_without_side_effects():
    pair = await _Pair(seed_target=False).setup()
    before_a, before_b = pair.a_storage.snapshot(), pair.b_storage.snapshot()

    status, payload = await pair.preview()

    assert status == 200, payload
    preview = payload["preview"]
    assert preview["pair_id"] == pair.pair_id
    assert preview["space_id"] == SPACE
    assert preview["source_fingerprint"] == pair.a_config.fingerprint
    assert preview["source_endpoint"] == A_URL
    assert preview["expires_at_ms"] > NOW_MS
    assert payload["target"] == {
        "space_id": SPACE, "exists": False, "blank": True, "reserved": False,
        "pairing_state": None, "reason_code": "create_blank_space",
        "can_accept_existing": False, "can_create_and_accept": True,
        "can_retry_accept": False, "requested_scopes": None,
    }
    # No storage write on either side and no peer request: preview is local.
    assert pair.a_storage.snapshot() == before_a
    assert pair.b_storage.snapshot() == before_b
    assert pair.b_sender.calls == 0
    assert "secret" not in json.dumps(payload)


async def test_preview_reuses_existing_blank_space_only():
    pair = await _Pair(seed_target=True).setup()
    status, payload = await pair.preview()
    assert status == 200, payload
    assert payload["target"]["reason_code"] == "use_existing_blank_space"
    assert payload["target"]["exists"] is True
    assert payload["target"]["can_accept_existing"] is True
    assert payload["target"]["can_create_and_accept"] is False


async def test_preview_refuses_populated_target():
    pair = await _Pair(seed_target=True).setup()
    await pair.b_storage.put(f"{SPACE}/bank/activeContext.md", "# local content")
    status, payload = await pair.preview()
    assert status == 200, payload
    target = payload["target"]
    assert target["reason_code"] == "populated_target"
    assert target["blank"] is False
    assert target["can_accept_existing"] is False and target["can_create_and_accept"] is False


async def test_preview_reports_foreign_reservation_and_existing_pairing():
    pair = await _Pair(seed_target=True).setup()
    await pair.b_service.store.reserve(SPACE, "pair_" + "e" * 32, now_ms=NOW_MS)
    status, payload = await pair.preview()
    assert status == 200
    assert payload["target"]["reason_code"] == "space_reserved"
    assert payload["target"]["can_accept_existing"] is False

    other = await _Pair(seed_target=True).setup()
    await other.accept()
    await other.a_service.approve(other.pair_id)
    assert (await other.b_service.run_target_enrollment(other.pair_id))["state"] == "active"
    status, payload = await other.preview()
    assert status == 200
    assert payload["target"]["reason_code"] == "pairing_exists"
    assert payload["target"]["pairing_state"] == "active"
    assert payload["target"]["can_accept_existing"] is False
    assert payload["target"]["can_create_and_accept"] is False
    assert payload["target"]["can_retry_accept"] is False


async def test_preview_storage_failure_is_fail_closed():
    pair = await _Pair(seed_target=True).setup()

    async def broken_exists(_key):
        raise OSError("backend down")

    pair.b_storage.exists = broken_exists
    status, payload = await pair.preview()
    assert status == 200
    assert payload["target"]["reason_code"] == "target_unavailable"
    assert payload["target"]["can_accept_existing"] is False
    assert payload["target"]["can_create_and_accept"] is False


async def test_preview_rejects_expired_self_tampered_and_bad_endpoint():
    pair = await _Pair(seed_target=False).setup()
    pair.now[0] = pair.invite["expires_at_ms"] if "expires_at_ms" in pair.invite else NOW_MS + 3_600_001
    status, payload = await pair.preview()
    assert status == 400 and payload["code"] == "expired"
    pair.now[0] = NOW_MS

    raw = bytearray(pair.invite["invitation_bytes"])
    raw[raw.index(SPACE.encode())] ^= 0x01
    tampered = base64.urlsafe_b64encode(bytes(raw)).decode("ascii")
    status, payload = await pair.preview({"invitation": tampered, "source_endpoint": A_URL})
    assert status == 400 and payload["code"] == "bad_invitation"

    status, payload = await pair.preview({"invitation": pair.code, "source_endpoint": "http://10.0.0.1"})
    assert status == 400 and payload["code"] == "invalid_source_endpoint"

    a_admin = MeshAdminMiddleware(_admin_fallback, pair.a_service)
    status, payload = await _admin_invoke(
        a_admin, "POST", "/api/admin/mesh/invitation-preview",
        body=json.dumps({"invitation": pair.code, "source_endpoint": A_URL}).encode(),
    )
    assert status == 400 and payload["code"] == "self_pairing"


@pytest.mark.parametrize(
    "extra",
    [
        {"secret": "never-forwarded"},
        {"confirm": True},
        {"target_space_id": SPACE},
    ],
)
async def test_preview_body_is_closed_and_refuses_the_secret(extra):
    pair = await _Pair(seed_target=False).setup()
    body = {"invitation": pair.code, "source_endpoint": A_URL, **extra}
    status, payload = await pair.preview(body)
    assert status == 400
    assert payload["code"] == "invalid_field"
    status, payload = await pair.preview({"invitation": pair.code})
    assert status == 400 and payload["code"] == "invalid_field"


async def test_preview_requires_admin_and_same_origin():
    pair = await _Pair(seed_target=False).setup()
    status, _ = await pair.preview(admin=False)
    assert status == 403
    status, payload = await _admin_invoke(
        pair.b_admin, "POST", "/api/admin/mesh/invitation-preview",
        body=json.dumps({"invitation": pair.code, "source_endpoint": A_URL}).encode(),
        origin=b"https://evil.test", host=b"b.mesh.test",
    )
    assert status == 403 and payload["message"] == "cross-origin refused"


# ─────────────────────────── approval observation ───────────────────────────


async def test_observation_reports_pending_then_approved_without_writes_then_enrolls():
    pair = await _Pair(seed_target=False).setup()
    accepted = await pair.accept()
    assert accepted["state"] == "claimed"

    before_a, before_b = pair.a_storage.snapshot(), pair.b_storage.snapshot()
    status, payload = await pair.observe()
    assert status == 200, payload
    assert payload == {"status": "ok", "pair_id": pair.pair_id, "state": "claimed", "approval": "pending"}
    assert pair.a_storage.snapshot() == before_a
    assert pair.b_storage.snapshot() == before_b

    await pair.a_service.approve(pair.pair_id)
    before_a, before_b = pair.a_storage.snapshot(), pair.b_storage.snapshot()
    status, payload = await pair.observe()
    assert status == 200, payload
    assert payload["approval"] == "approved"
    assert payload["state"] == "claimed"
    # Observation never persists the chain root or moves the session.
    assert pair.b_storage.snapshot() == before_b
    assert pair.a_storage.snapshot() == before_a
    assert await pair.b_service.store.get_blob(pair.pair_id, "validated_approval") is None

    result = await pair.b_service.run_target_enrollment(pair.pair_id)
    assert result["state"] == "active", result

    calls = pair.b_sender.calls
    status, payload = await pair.observe()
    assert status == 200
    assert payload["state"] == "active" and payload["approval"] == "not_applicable"
    assert pair.b_sender.calls == calls  # no peer request outside CLAIMED


async def test_observation_reports_signed_source_cancellation():
    pair = await _Pair(seed_target=False).setup()
    await pair.accept()
    await pair.a_service.cancel(pair.pair_id)
    status, payload = await pair.observe()
    assert status == 200, payload
    assert payload["approval"] == "cancelled"
    assert payload["state"] == "claimed"


async def test_observation_reports_unreachable_source():
    pair = await _Pair(seed_target=False).setup()
    await pair.accept()

    class _Down:
        async def send(self, *_a, **_k):
            raise MeshTransportUnavailable("mesh_transport_timeout")

    pair.b_sender_override = _Down()
    status, payload = await pair.observe()
    assert status == 200
    assert payload["approval"] == "unreachable"


async def test_observation_refuses_unverifiable_or_unbound_approval():
    pair = await _Pair(seed_target=False).setup()
    await pair.accept()
    await pair.a_service.approve(pair.pair_id)

    class _Tamper:
        def __init__(self, inner):
            self.inner = inner

        async def send(self, method, path, *, headers, body):
            resp = await self.inner.send(method, path, headers=headers, body=body)
            return type(resp)(resp.status_code, resp.headers, resp.body + b" ")

    pair.b_sender_override = _Tamper(pair.b_sender)
    status, payload = await pair.observe()
    assert status == 400 and payload["code"] == "bad_response"

    pair.b_sender_override = None

    async def unbound(_session, _status):
        raise MeshPairingServiceError("bad_binding", "approval is not bound to this target")

    pair.b_service._verified_approval_from_status = unbound
    status, payload = await pair.observe()
    assert status == 400 and payload["code"] == "bad_binding"


async def test_observation_rejects_unknown_source_role_and_malformed_ids():
    pair = await _Pair(seed_target=False).setup()
    status, payload = await pair.observe("pair_" + "0" * 32)
    assert status == 400 and payload["code"] == "unknown_pair"
    status, payload = await pair.observe("../status")
    assert status == 400 and payload["message"] == "invalid pair id"

    a_admin = MeshAdminMiddleware(_admin_fallback, pair.a_service)
    status, payload = await _admin_invoke(
        a_admin, "GET", f"/api/admin/mesh/approval/{pair.pair_id}", origin=None,
    )
    assert status == 400 and payload["code"] == "unknown_pair"

    status, _ = await _admin_invoke(
        pair.b_admin, "GET", f"/api/admin/mesh/approval/{pair.pair_id}", admin=False,
    )
    assert status == 403


async def test_enrollment_still_persists_the_verified_chain_root():
    # The shared verifier refactor must keep enrollment's own persistence.
    pair = await _Pair(seed_target=False).setup()
    await pair.accept()
    await pair.a_service.approve(pair.pair_id)
    session = await pair.b_service.store.get_session(pair.pair_id)
    await pair.b_service._fetch_and_verify_approval(session)
    assert await pair.b_service.store.get_blob(pair.pair_id, "validated_approval") is not None


async def test_observation_refuses_a_disposition_not_bound_to_this_target():
    pair = await _Pair(seed_target=False).setup()
    await pair.accept()
    await pair.a_service.cancel(pair.pair_id)

    async def mismatched(_disposition, _session):
        return False

    pair.b_service._target_terminal_disposition_matches_session = mismatched
    status, payload = await pair.observe()
    assert status == 400 and payload["code"] == "source_unverified"


# ─────────────── round-1 F1: interrupted Accept must stay retryable ───────────────


class _ClaimDown:
    async def send(self, method, path, *, headers, body):
        raise MeshTransportUnavailable("mesh_transport_unavailable")


async def test_claim_delivery_failure_is_retryable_with_frozen_scopes_then_enrolls():
    pair = await _Pair(seed_target=False).setup()
    pair.b_sender_override = _ClaimDown()
    with pytest.raises(MeshTransportUnavailable):
        await pair.accept()
    pair.b_sender_override = None
    assert (await pair.a_service.store.get_session(pair.pair_id)).state == "issued"

    before = pair.b_storage.snapshot()
    status, payload = await pair.preview()
    assert status == 200, payload
    target = payload["target"]
    assert target["reason_code"] == "retry_claimed_accept"
    assert target["can_retry_accept"] is True
    assert target["can_accept_existing"] is False and target["can_create_and_accept"] is False
    assert target["requested_scopes"] == ["commit", "read"]
    assert target["pairing_state"] == "claimed"
    assert pair.b_storage.snapshot() == before

    # The exact retry the console sends: same invitation, frozen scopes.
    status, accepted = await _admin_invoke(
        pair.b_admin, "POST", "/api/admin/mesh/accept",
        body=json.dumps({
            "confirm": True, "invitation": pair.code, "secret": pair.invite["secret"],
            "source_endpoint": A_URL, "target_space_id": SPACE,
            "scopes": target["requested_scopes"], "quiesced": True,
        }).encode(),
        origin=b"https://b.mesh.test", host=b"b.mesh.test",
    )
    assert status == 200, accepted
    assert accepted["state"] == "claimed"
    assert (await pair.a_service.store.get_session(pair.pair_id)).state == "claimed"
    await pair.a_service.approve(pair.pair_id)
    status, observed = await pair.observe()
    assert observed["approval"] == "approved"
    assert (await pair.b_service.run_target_enrollment(pair.pair_id))["state"] == "active"


async def test_crash_prefix_without_session_is_retryable():
    pair = await _Pair(seed_target=False).setup()
    original = pair.b_service.store.put_session

    async def crash(_session):
        raise RuntimeError("crash before the local session")

    pair.b_service.store.put_session = crash
    with pytest.raises(RuntimeError):
        await pair.accept()
    pair.b_service.store.put_session = original
    assert await pair.b_service.store.get_session(pair.pair_id) is None

    status, payload = await pair.preview()
    assert status == 200
    assert payload["target"]["reason_code"] == "retry_claimed_accept"
    assert payload["target"]["pairing_state"] is None
    assert (await pair.accept())["state"] == "claimed"


async def test_retry_is_refused_when_the_frozen_intent_differs():
    pair = await _Pair(seed_target=False).setup()
    pair.b_sender_override = _ClaimDown()
    with pytest.raises(MeshTransportUnavailable):
        await pair.accept()
    pair.b_sender_override = None
    real = pair.b_service.store.get_target_acceptance_intent

    async def other_invitation(pair_id):
        intent = await real(pair_id)
        return {**intent, "invitation_digest": "0" * 64}

    pair.b_service.store.get_target_acceptance_intent = other_invitation
    status, payload = await pair.preview()
    assert status == 200
    assert payload["target"]["reason_code"] == "pairing_exists"
    assert payload["target"]["can_retry_accept"] is False


@pytest.mark.parametrize("progressed", ["transferring", "awaiting_acks", "blocked_recovery"])
async def test_retry_is_refused_once_the_target_session_progressed(progressed):
    import dataclasses

    pair = await _Pair(seed_target=False).setup()
    await pair.accept()
    real = pair.b_service.store.get_session

    async def moved(pair_id):
        session = await real(pair_id)
        return dataclasses.replace(session, state=progressed)

    pair.b_service.store.get_session = moved
    status, payload = await pair.preview()
    assert status == 200
    assert payload["target"]["reason_code"] == "pairing_exists"
    assert payload["target"]["pairing_state"] == progressed
    assert payload["target"]["can_retry_accept"] is False


@pytest.mark.parametrize("holder", [None, "pair_" + "d" * 32])
async def test_retry_requires_this_pairing_to_hold_the_reservation(holder):
    pair = await _Pair(seed_target=False).setup()
    pair.b_sender_override = _ClaimDown()
    with pytest.raises(MeshTransportUnavailable):
        await pair.accept()
    pair.b_sender_override = None

    async def reservation(_space_id):
        return holder

    pair.b_service.store.get_reservation_direct = reservation
    status, payload = await pair.preview()
    assert status == 200
    assert payload["target"]["can_retry_accept"] is False
    assert payload["target"]["reason_code"] == "pairing_exists"
