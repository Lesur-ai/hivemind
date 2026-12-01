"""Local Mesh binding and audit; signed MembershipView remains protocol truth."""
from hivemind_authority.loader import offload_read
from dataclasses import dataclass, replace
from contextvars import ContextVar
from contextlib import asynccontextmanager
from hashlib import sha256
import hmac
import json
from uuid import uuid4

from hivemind_authority.protocol import Audit, StoreError
from ..auth.context import get_effective_token_info, is_browser, is_managed
from ..core.auth_policy import RuntimeRefusal, store_browser_identity, store_browser_operator, store_user_actions
from .membership_sync import candidate_view_digest
from .pairing_service import MeshPairingServiceError


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def runtime_store():
    from ..core.auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    return runtime if runtime is not None and getattr(runtime, 'authority', None) is not None else None


def refused():
    return MeshPairingServiceError('access_denied', 'Current Mesh authority is required')


@dataclass(frozen=True)
class Admission:
    tenant_id: str
    space_id: str
    incarnation: str
    event_id: str
    action: str
    actor_id: str
    session_id: str
    actor_kind: str = 'user'
    credential_kind: str = 'session'
    binding: bool = True


PENDING = ContextVar('native_mesh_admission', default=None)
_LIFECYCLE_OWNER = ContextVar('native_mesh_lifecycle_owner', default=None)


@asynccontextmanager
async def lifecycle_lock(service, space_id):
    """Keep local requests and housekeeping together through SQL completion.

    Physical protocol locks remain separate. This is not a cross-process fence;
    durable authority still comes from SQL and the signed physical owners.
    Context copied into a child task must never inherit reentrant ownership.
    """
    import asyncio
    lock = service.store.space_lock('authority:' + space_id)
    owner = (lock, asyncio.current_task())
    if _LIFECYCLE_OWNER.get() == owner:
        yield
        return
    async with lock:
        token = _LIFECYCLE_OWNER.set(owner)
        try:
            yield
        finally:
            _LIFECYCLE_OWNER.reset(token)


@dataclass
class Lifecycle:
    service: object
    scope: dict
    action: str
    identifiers: dict
    body: bytes
    admission: Admission | None = None
    owner: dict | None = None
    started: bool = False

    def begin(self, owner=None):
        if not self.started:
            self.owner = owner
            self.admission = admit(self.scope, self.action, self.identifiers, self.body, owner=owner)
            self.started = True


def before_effect(service, owner):
    """Bind after semantic preflight, before the owner's first durable effect.

    In-process paired tests can nest another service's ASGI call in this task;
    that peer must never inherit the initiating browser's SQL admission.
    """
    pending = PENDING.get()
    if pending is not None and pending.service is service:
        pending.begin(owner)


def classify_terminal_target(service):
    """Record a validated, already-terminal target before lifecycle admission."""
    pending = PENDING.get()
    if pending is not None and pending.service is service:
        if pending.started or pending.action != 'accept':
            raise MeshPairingServiceError('mesh_authority_changed', 'Local Mesh lifecycle requires recovery')
        pending.identifiers['terminal_target'] = True


def admit(scope, action, identifiers, request_body, *, owner=None):
    """Revalidate transport and current rights in the binding transaction.

    No physical effect belongs in the callback: a version conflict can retry
    only this admission. The retained row and signed pairing artifacts survive
    cancellation or a crash before the later binding-completion transaction.
    """
    runtime = runtime_store()
    if runtime is None:
        return None
    from ..auth.browser_transport import cookie, header, origin
    from ..auth.browser import COOKIE
    from ..core.auth_browser import hashed
    origin(scope, required=True)
    info = dict(get_effective_token_info())
    browser = is_browser(info)
    secret = cookie(scope, COOKIE) if browser else None
    csrf = header(scope, b'x-hivemind-csrf', required=True).decode('ascii') if browser else None
    space_id = identifiers['space_id']
    event_id = str(uuid4())
    now = runtime.clock()
    request_digest = sha256(request_body).hexdigest()
    if owner is not None:
        owner = checked_owner(owner, space_id)

    def check(q):
        now = runtime.clock()
        if browser:
            who = store_browser_identity(q, info, now)
            operator = store_browser_operator(q, info, now, runtime)
        elif is_managed(info):
            from ..core.auth_policy import store_managed_identity, store_managed_operator
            who = store_managed_identity(q, info, now)
            operator = store_managed_operator(q, info, now)
            credential = q.scoped(who.tenant_id).get('credentials', (who.credential_id,))
            if credential['kind'] != 'agent':
                raise refused()
        else:
            raise refused()
        if runtime.state != 'ready' or who.tenant_id is None or not operator:
            raise refused()
        scoped = q.scoped(who.tenant_id)
        session = scoped.get('browser_sessions', (who.credential_id,)) if browser else None
        space = scoped.get('spaces', (space_id,))
        from ..core.auth_policy import store_agent_actions
        actions = (store_user_actions(scoped, who.principal_id, space_id) if browser else
                   store_agent_actions(q, who.tenant_id, who.principal_id, space_id))
        if (browser and (not hmac.compare_digest(session['cookie_hash'], hashed(secret))
                or not hmac.compare_digest(session['csrf_hash'], hashed(csrf)))
                or space is None or space['kind'] != 'common' or space['status'] != 'active'
                or not set(identifiers['required_actions']) <= actions):
            raise refused()
        if browser:
            from types import SimpleNamespace
            from ..core.auth_stepup import MESSAGE
            confirmation = dict(session_id=session['session_id'], user_id=session['user_id'], expires_at_utc=session['expires_at'])
            if session['connection_id'] is None:
                confirmation['local_credential_id'] = session['user_id']
            if runtime.step_ups.current(SimpleNamespace(**confirmation), now) is None:
                raise MeshPairingServiceError('step_up_required', MESSAGE)
        return who, dict(space)

    def inspect(q):
        who, space = check(q)
        prior = q.audit_event(space['mesh_transition_id']) if space['mesh_transition_id'] else None
        return who, space, q.store_version, prior

    try:
        for attempt in range(3):
            who, space, version, previous = runtime.authority.read(None, inspect)
            admission = Admission(who.tenant_id, space_id, space['created_at'], event_id, action,
                                  who.principal_id, who.credential_id, 'user' if browser else 'agent',
                                  'session' if browser else 'credential',
                                  not (identifiers.get('terminal_target') and not space['mesh_bound']))
            detail = dict(space_id=space_id, space_incarnation=space['created_at'], request_sha256=request_digest)
            if owner is not None:
                detail['mesh_owner'] = encoded(owner)
            if space['mesh_transition_id'] is not None:
                prior = json.loads(previous['detail'])
                if (prior.get('request_sha256') != request_digest
                        and prior.get('mesh_owner') != detail.get('mesh_owner')):
                    raise MeshPairingServiceError('mesh_recovery_required', 'Finish the retained Mesh transition before starting another')
                detail['supersedes_event_id'] = space['mesh_transition_id']
            audit = Audit(event_id, now, admission.actor_kind, who.principal_id, admission.credential_kind, who.credential_id,
                'mesh.' + action + '.admit', 'space', space_id, 'admitted', encoded(detail))
            def apply(tx):
                current, row = check(tx)
                if current != who or row['created_at'] != admission.incarnation:
                    raise refused()
                if admission.binding:
                    # Serialize with worker attempted/uncertain admission in
                    # this store, including effects missed by S3 preflight.
                    if tx.audit_count(None, space_id, '1970-01-01T00:00:00.000000Z',
                            outcomes=('attempted', 'uncertain'), unsettled_only=True)[0]:
                        raise MeshPairingServiceError('mesh_effect_pending', 'Settle the pending memory effect before starting Mesh')
                    tx.scoped(who.tenant_id).put('spaces', row | {'mesh_bound': 1, 'mesh_transition_id': event_id})
            try:
                runtime.authority.transact(None, version, audit, apply)
                return admission
            except StoreError as error:
                if str(error) != 'conflict':
                    raise
                # A lost COMMIT reply is not a rollback. Continue only after
                # observing this exact admission, never execute another effect
                # or blindly append the same event a second time.
                def observed(q):
                    record = q.audit_event(event_id)
                    row = q.scoped(admission.tenant_id).get('spaces', (space_id,)) if record is not None else None
                    return record, row
                record, current = runtime.authority.read(None, observed)
                if record is not None:
                    if (record['action'] != 'mesh.' + action + '.admit' or record['outcome'] != 'admitted'
                            or record['actor_id'] != admission.actor_id or record['credential_id'] != admission.session_id
                            or json.loads(record['detail']) != detail or current is None
                            or current['created_at'] != admission.incarnation
                            or admission.binding and current['mesh_transition_id'] != event_id):
                        raise MeshPairingServiceError('mesh_authority_changed', 'Local Mesh lifecycle requires recovery')
                    return admission
                if attempt == 2:
                    raise
    except RuntimeRefusal:
        raise refused() from None


def checked_owner(owner, space_id):
    """Closed public evidence only; raw request/transport secrets never enter SQL."""
    import re
    if type(owner) is not dict or len(encoded(owner).encode()) > 1536:
        raise refused()
    if owner.get('kind') == 'prepare' and set(owner) == {'kind', 'intent'}:
        from .pairing_state import SourcePreparationIntent
        from .destination import MeshDestination
        intent = SourcePreparationIntent.from_dict(owner['intent'])
        if intent.space_id != space_id or MeshDestination.parse(intent.public_url).canonical_url != intent.public_url:
            raise refused()
        owner = dict(kind='prepare', intent=replace(intent, state='preparing', completed_at_ms=0).as_dict())
    elif owner.get('kind') in ('pair', 'orphan'):
        expected = {'kind', 'pair_id', 'digest'}
        if owner['kind'] == 'pair':
            expected.add('role')
            if owner.get('role') == 'target':
                expected.add('scopes_digest')
            elif owner.get('role') != 'source':
                raise refused()
        if (set(owner) != expected or type(owner.get('pair_id')) is not str
                or re.fullmatch('pair_[a-f0-9]{32}', owner['pair_id']) is None
                or any(type(owner.get(k)) is not str or re.fullmatch('[a-f0-9]{64}', owner[k]) is None
                       for k in expected & {'digest', 'scopes_digest'})):
            raise refused()
    else:
        raise refused()
    return owner


def retained_prepare(service, space_id):
    """An exact caller retry keeps the original public genesis identity."""
    pending, runtime = PENDING.get(), runtime_store()
    if pending is None or pending.service is not service or runtime is None:
        return None
    row = _space(runtime, space_id)
    if row is None or row['mesh_transition_id'] is None:
        return None
    previous = runtime.authority.read(None, lambda q: q.audit_event(row['mesh_transition_id']))
    detail = json.loads(previous['detail'])
    if previous['action'] != 'mesh.prepare-source.admit' or detail.get('request_sha256') != sha256(pending.body).hexdigest():
        raise MeshPairingServiceError('mesh_recovery_required', 'Retry the exact retained Mesh preparation')
    owner = checked_owner(json.loads(detail['mesh_owner']), space_id)
    from .pairing_state import SourcePreparationIntent
    intent = SourcePreparationIntent.from_dict(owner['intent'])
    if intent.source_fingerprint != service._config.fingerprint:
        raise refused()
    return intent


def _space(runtime, space_id):
    def read(q):
        for tenant in q.scan('tenants'):
            row = q.scoped(tenant['tenant_id']).get('spaces', (space_id,))
            if row is not None:
                return dict(row)
        return None
    return runtime.authority.read(None, read)


async def native_prepare_marker(storage, space_id, objects):
    """Recognize only the local active incarnation's retained creation marker.

    This adds no content allowance: the caller still proves placeholders or
    every byte of the complete standard seed. The marker is never removed.
    """
    from datetime import datetime
    import re
    runtime = runtime_store()
    if runtime is None:
        return None
    row = _space(runtime, space_id)
    if row is None or row['kind'] != 'common' or row['status'] != 'active':
        return None
    key = space_id + '/_prepare/' + row['created_at'] + '.json'
    markers = [item for item in objects if item['Key'].startswith(space_id + '/_prepare/')]
    if len(markers) != 1 or markers[0]['Key'] != key or not 0 < markers[0].get('Size', 0) <= 512:
        return None
    def same_instant(value):
        return type(value) is str and datetime.fromisoformat(value) == datetime.fromisoformat(row['created_at'])
    try:
        content = await storage.get(key)
        if not isinstance(content, str) or len(content.encode()) > 512:
            return None
        marker = json.loads(content)
        if (type(marker) is not dict or set(marker) not in ({'space_id', 'created_at'}, {'space_id', 'created_at', 'request_digest'})
                or marker['space_id'] != space_id or not same_instant(marker['created_at'])
                or 'request_digest' in marker and (type(marker['request_digest']) is not str
                    or re.fullmatch('[a-f0-9]{64}', marker['request_digest']) is None)):
            return None
        if any(item['Key'] == space_id + '/_meta.json' for item in objects):
            meta = await storage.get_json(space_id + '/_meta.json')
            if type(meta) is not dict or meta.get('space_id') != space_id or not same_instant(meta.get('created_at')):
                return None
        return key[len(space_id) + 1:] if _space(runtime, space_id) == row else None
    except (ValueError, TypeError, KeyError):
        return None


async def _released(service, admission, result):
    """Only the existing signed/blank-target owner can prove terminal release."""
    if result is None:
        return False
    pair_id = result.get('pair_id')
    if admission.action == 'recover-orphaned-reservation' and result.get('state') == 'orphaned_reservation_released':
        # This exact return follows the owner's positive, serialized blank-prefix
        # proof. A newly claimed reservation still prevents clearing below.
        await service._bootstrap()._assert_blank_target(admission.space_id)
        return await service.store.get_reservation(admission.space_id) is None
    if result.get('state') != 'cancelled' or admission.action not in ('abandon', 'resume', 'cancel', 'recovery'):
        return False
    session = await service.store.get_session(pair_id)
    signed = await service.store.get_target_pairing_fence(admission.space_id)
    if signed is None or (admission.action != 'recovery' and (session is None or session.role != 'target' or session.space_id != admission.space_id)):
        return False
    signed.verify(service._config.public_key)
    proof = signed.authority
    if (proof.pair_id != pair_id or proof.phase != 'released'
            or proof.target_fingerprint != service._config.fingerprint):
        return False
    await service._bootstrap()._assert_blank_target(admission.space_id)
    return await service.store.get_reservation(admission.space_id) is None


async def reconcile(service, space_id, admission=None, result=None):
    """Settle only this local binding transition after the physical owner.

    The signed view is audit context, never a second membership registry. The
    existing space lock serializes positive target release with a new pairing.
    """
    runtime = runtime_store()
    if runtime is None or admission is None:
        return
    async with lifecycle_lock(service, space_id), service.store.space_lock(space_id):
        return await _reconcile(runtime, service, space_id, admission, result)


async def _reconcile(runtime, service, space_id, admission, result):
    before = _space(runtime, space_id)
    if (before is None or before['kind'] != 'common' or before['status'] != 'active'
            or (before['tenant_id'], before['created_at']) != (admission.tenant_id, admission.incarnation)
            or admission.binding and (before['mesh_bound'] != 1 or before['mesh_transition_id'] != admission.event_id)):
        raise MeshPairingServiceError('mesh_authority_changed', 'Local Mesh lifecycle requires recovery')
    membership = await service._hive_store(space_id).get_membership() if admission.binding else None
    released = await _released(service, admission, result) if admission.binding else False
    if released and membership is not None:
        raise MeshPairingServiceError('mesh_authority_changed', 'Released target still has membership')
    detail = dict(space_id=space_id, space_incarnation=before['created_at'], settles_event_id=admission.event_id)
    if membership is not None:
        detail.update(object_digest=candidate_view_digest(membership), revision=membership.epoch)
    audit = Audit(str(uuid4()), runtime.clock(), admission.actor_kind, admission.actor_id,
        admission.credential_kind, admission.session_id, 'mesh.' + admission.action + '.reconcile',
        'space', space_id, 'committed', encoded(detail))
    for attempt in range(3):
        version, row = (await offload_read(runtime.authority, runtime.authority.read, before['tenant_id'], lambda q: (q.store_version, q.get('spaces', (space_id,)))))
        if (row is None or row['created_at'] != admission.incarnation
                or admission.binding and (row['mesh_bound'] != 1 or row['mesh_transition_id'] != admission.event_id)):
            raise MeshPairingServiceError('mesh_authority_changed', 'Local Mesh lifecycle requires recovery')
        def apply(q):
            current = q.get('spaces', (space_id,))
            if current is None or dict(current) != dict(row):
                raise MeshPairingServiceError('mesh_authority_changed', 'Local Mesh lifecycle requires recovery')
            if admission.binding:
                q.put('spaces', dict(current) | {'mesh_bound': 0 if released else 1, 'mesh_transition_id': None})
        try:
            runtime.authority.transact(before['tenant_id'], version, audit, apply)
            return
        except StoreError as error:
            if str(error) != 'conflict':
                raise
            record = (await offload_read(runtime.authority, runtime.authority.read, None, lambda q: q.audit_event(audit.event_id)))
            if record is not None:
                if any(record[key] != getattr(audit, key) for key in
                       ('action', 'outcome', 'actor_id', 'credential_id', 'target_id', 'detail')):
                    raise MeshPairingServiceError('mesh_authority_changed', 'Local Mesh lifecycle requires recovery')
                return
            if attempt == 2:
                raise


async def recover_pending(runtime, service, *, space_id=None, pair_only=False, keep_owner=None, keep_request=None):
    """Startup/daily continuation of admitted public owners, never absence-clear."""
    import logging
    def pending(q):
        return [dict(row) for tenant in q.scan('tenants') for row in q.scoped(tenant['tenant_id']).scan('spaces')
                if row['kind'] == 'common' and row['status'] == 'active' and row['mesh_transition_id'] is not None
                and (space_id is None or row['space_id'] == space_id)]
    recovered = 0
    failed = False
    for row in (await offload_read(runtime.authority, runtime.authority.read, None, pending)):
        try:
            async with lifecycle_lock(service, row['space_id']), service.store.space_lock(row['space_id']):
                if _space(runtime, row['space_id']) != row:
                    continue
                audit = (await offload_read(runtime.authority, runtime.authority.read, None, lambda q: q.audit_event(row['mesh_transition_id'])))
                detail = json.loads(audit['detail'])
                if detail['space_incarnation'] != row['created_at'] or 'mesh_owner' not in detail:
                    continue
                owner = checked_owner(json.loads(detail['mesh_owner']), row['space_id'])
                if pair_only and owner['kind'] != 'pair':
                    continue  # Request-triggered recovery never replays prepare.
                if pair_only and (owner == keep_owner or detail.get('request_sha256') == keep_request):
                    continue  # Exact retries preserve their audited supersession chain.
                if owner['kind'] == 'prepare':
                    result = await _recover_prepare(runtime, service, row, owner)
                else:
                    result = await _recover_pair(service, row['space_id'], owner)
                    if result is not None:
                        _recovery_attempt(runtime, row)
                if result is None:
                    continue
                deployment = (await offload_read(runtime.authority, runtime.authority.read, None, lambda q: q.deployment()['deployment_id']))
                admission = Admission(row['tenant_id'], row['space_id'], row['created_at'],
                    row['mesh_transition_id'], 'recovery', deployment, row['mesh_transition_id'], 'system', 'mesh_recovery')
                await _reconcile(runtime, service, row['space_id'], admission, result)
                recovered += 1
        except Exception:
            # A recovery failure retains the exact sealed pointer. No arbitrary
            # storage paths, owner payloads or backend exception text are logged.
            logging.getLogger(__name__).warning('Mesh admission recovery remains sealed')
            failed = True
    if failed:
        if pair_only:
            raise MeshPairingServiceError('mesh_recovery_required', 'The retained Mesh owner requires recovery')
        raise RuntimeError('mesh_recovery_failed')
    return recovered


def _recovery_attempt(runtime, row):
    deployment = runtime.authority.read(None, lambda q: q.deployment()['deployment_id'])
    runtime.authority.append_audit(Audit(str(uuid4()), runtime.clock(), 'system', deployment,
        'mesh_recovery', row['mesh_transition_id'], 'mesh.recovery.attempt', 'space', row['space_id'], 'attempted',
        encoded(dict(space_id=row['space_id'], space_incarnation=row['created_at'], settles_event_id=row['mesh_transition_id']))))


async def _recover_prepare(runtime, service, row, owner):
    from .pairing_state import SourcePreparationIntent
    from ..core.locks import get_lock_manager
    intent = SourcePreparationIntent.from_dict(owner['intent'])
    if intent.source_fingerprint != service._config.fingerprint:
        return None
    space_id, locks = row['space_id'], get_lock_manager()
    async with locks.space_lifecycle(space_id):
        consolidation = locks.consolidation(space_id)
        if consolidation.locked():
            return None
        async with consolidation, service._membership(space_id).space_lock():
            existing = await service.store.get_source_preparation(space_id)
            if existing is None:
                objects = await service._storage_factory().list_objects(space_id + '/', max_keys=32)
                if await native_prepare_marker(service._storage_factory(), space_id, objects) is None:
                    return None
                from ..core.hivemind import BootstrapError
                try:
                    await service._bootstrap()._assert_blank_target(space_id)
                except BootstrapError:
                    return None  # Populated SQL-only sources need the exact caller retry.
            elif checked_owner(dict(kind='prepare', intent=existing.as_dict()), space_id) != owner:
                return None
            _recovery_attempt(runtime, row)
            if existing is None:
                await service.store.put_source_preparation(intent)
            current = await service.inspect_source_eligibility(space_id)
            if current['state'] == 'unavailable':
                raise RuntimeError('mesh_owner_unavailable')
            if current['state'] not in ('ready', 'preparing'):
                return None
            return await service._prepare_source_locked(space_id, expected_state_token=current['state_token'])


async def _recover_pair(service, space_id, owner):
    from .artifacts import SignedMeshArtifact, MeshInvitation
    if owner['kind'] != 'pair':
        return None  # Pre-signature legacy orphan tails require the operator.
    if owner['role'] == 'source':
        raw = await service.store.get_blob(owner['pair_id'], 'invitation')
        if raw is None:
            return None
        signed = SignedMeshArtifact.from_bytes(raw)
        signed.verify()
        artifact = signed.artifact
        if (type(artifact) is not MeshInvitation or artifact.pair_id != owner['pair_id'] or artifact.space_id != space_id
                or signed.digest() != owner['digest'] or artifact.source_public_key != service._config.public_key):
            return None
        current = await service.inspect_source_eligibility(space_id)
        if current['state'] == 'unavailable':
            raise RuntimeError('mesh_owner_unavailable')
        return dict(state='owned') if current.get('source_ready') is True else None
    signed = await service.store.get_target_pairing_fence(space_id)
    if signed is None:
        return None
    signed.verify(service._config.public_key)
    fence = signed.authority
    if (fence.space_id != space_id or fence.pair_id != owner['pair_id']
            or fence.target_fingerprint != service._config.fingerprint or fence.invitation_digest != owner['digest']
            or fence.requested_scopes_digest != owner['scopes_digest']):
        return None
    return dict(state='cancelled' if fence.phase == 'released' else 'owned', pair_id=owner['pair_id'])
