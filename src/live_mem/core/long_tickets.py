"""#1777: Graph's LONG commit tickets served from the authority store.

A ticket is one ``long.commit`` audit attempt. ``register`` appends it after
re-checking the managed caller on the current snapshot, ``check`` re-checks it
immediately before Graph's commit, and ``report`` settles it as ``committed`` or
``refused``. Each transition is one store append; event identities follow the
MID rule, so a replayed append is detected by the store and compared.
"""
from hivemind_authority.loader import offload_read
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from uuid import UUID, uuid4, uuid5

from hivemind_authority.audit import LONG_DEADLINE_SECONDS
from .control_errors import ControlError

ACTION = 'long.commit'

DEADLINE = timedelta(seconds=LONG_DEADLINE_SECONDS)  # the ledger ticket bound
STAMP = '%Y-%m-%dT%H:%M:%S.%fZ'
LEVELS = frozenset(('read', 'write', 'manage'))
ROUTES = ('register', 'check', 'report')


def _encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _event_id(deployment_id, ticket_id):
    return str(uuid5(UUID(deployment_id), _encode([ACTION, ticket_id])))


def _worker_digest(raw, archive_memory_id=None):
    """Only a Graph worker holds a LONG ticket; its canonical reference binds it."""
    from hivemind_identity.worker_values import GraphWorkerValue
    from .control_errors import LocalCommitError
    from .remote_worker import worker_value
    try:
        if type(worker_value(raw)) is not GraphWorkerValue:
            raise ControlError('control_input')
    except LocalCommitError:
        raise ControlError('control_input') from None
    # Keep the persisted ticket shape and legacy digests. Archive tickets bind
    # the worker to the exact target it must carry through promotion and report.
    if archive_memory_id is not None:
        raw = {'worker': raw, 'archive_memory_id': archive_memory_id}
    return sha256(_encode(raw).encode()).hexdigest()


def _ready(runtime, *, report=False):
    from .auth_policy import RuntimeRefusal
    if report and runtime.state == 'draining':
        return
    if runtime.state != 'ready' or not runtime.native_route_ready:
        raise RuntimeRefusal('auth_runtime_state')


def _authority(runtime, snapshot, agent_id, credential_id, revision, space_id, actions):
    """``None`` when the caller still holds ``actions`` on ``space_id``, else a fixed code."""
    from .authority_reads import SnapshotQueries
    from .auth_policy import RuntimeRefusal, store_admit, store_credential_actions
    q = SnapshotQueries(snapshot)
    try:
        row = next((found for tenant in q.scan('tenants') if (found := q.scoped(tenant['tenant_id']).get(
            'credentials', (credential_id,))) is not None), None)
        if row is None:
            return 'control_authority'
        oauth = getattr(getattr(runtime, 'native', None), 'oauth', None)
        policy = None if oauth is None else oauth.policy
        identity = store_admit(q, 'credential', row['secret_hash'], runtime.clock(),
                               issuer=None if policy is None else policy.issuer,
                               audience=None if policy is None else policy.resource)
        if ((identity.principal_id, identity.credential_id, identity.association_revision)
                != (agent_id, credential_id, revision)
                or not actions <= store_credential_actions(q, identity, space_id)):
            return 'control_authority'
    except RuntimeRefusal:
        return 'control_authority'
    guard = runtime.maintenance_guard(snapshot, identity.tenant_id, space_id, 'background')
    return None if guard is None else 'control_state' if guard == 'maintenance_paused' else 'control_authority'


def _session_authority(runtime, snapshot, caller, *, archive_incarnation=None):
    from .authority_reads import SnapshotQueries
    from ..auth.long_session import authorize, info
    from .auth_policy import RuntimeRefusal
    q = SnapshotQueries(snapshot)
    try:
        authorize(runtime, caller, reader=q, archive_incarnation=archive_incarnation)
        identity = info(caller, runtime=runtime, reader=q)
    except ControlError as error:
        return str(error) if str(error) in ('control_input', 'control_state') else 'control_authority'
    except RuntimeRefusal:
        return 'control_authority'
    guard = runtime.maintenance_guard(snapshot, identity['tenant_id'], caller['space_id'], 'background')
    return None if guard is None else 'control_state' if guard == 'maintenance_paused' else 'control_authority'


def _append(runtime, audit, *, admission=None, session_caller=None, capture_record=None, archive_incarnation=None):
    """One store append; a replay of the identical event is accepted, anything else conflicts."""
    from hivemind_authority.audit import append_memory_audit
    from hivemind_authority.protocol import StoreError
    try:
        if admission is None:
            append_memory_audit(runtime.authority, audit, runtime.clock)
        else:
            from .store_maintenance import admit_memory_effect
            from .auth_policy import RuntimeRefusal
            tenant_id, space_id, mode_epoch = admission
            def check(q):
                if session_caller is not None:
                    from ..auth.long_session import authorize
                    authorize(runtime, session_caller, reader=q, archive_incarnation=archive_incarnation)
                if capture_record is not None:
                    from .auth_capture import current
                    current(runtime, capture_record, reader=q)
                space = q.scoped(tenant_id).get('spaces', (space_id,))
                if space is None or space['status'] != 'active' or q.auth_mode_epoch != mode_epoch:
                    raise ControlError('control_authority')
                try:
                    admit_memory_effect(q, space['tenant_id'], space_id, background=True)
                except RuntimeRefusal:
                    raise ControlError('control_state') from None
            runtime.authority.append_audit_checked(replace(audit, at_utc=runtime.clock()), check)
    except StoreError as error:
        if str(error) != 'conflict':
            raise ControlError('control_recovery_required') from None
        row = runtime.authority.read(None, lambda q: q.audit_event(audit.event_id))
        if row is None or any(row[k] != getattr(audit, k) for k in (
                'outcome', 'actor_id', 'credential_id', 'action', 'target_id', 'detail')):
            raise ControlError('control_conflict') from None
    return runtime.authority.read(None, lambda q: q.audit_event(audit.event_id))


def _ticket(runtime, value):
    """The registered attempt bound to this exact worker, with its outcome rows."""
    from hivemind_identity.values import canonical_uuid
    canonical_uuid(value['ticket_id'])
    from ..auth.long_session import ARCHIVE_OPERATIONS
    event = _event_id(runtime.authority.deployment_id, value['ticket_id'])
    ids = (str(uuid5(UUID(event), 'attempted')), event, str(uuid5(UUID(event), 'refused')))
    attempted, committed, refused = runtime.authority.read(None, lambda q: tuple(q.audit_event(i) for i in ids))
    if attempted is None or attempted['action'] != ACTION or attempted['outcome'] != 'attempted':
        raise ControlError('control_ticket')
    detail = json.loads(attempted['detail'])
    archive = detail.get('operation') in ARCHIVE_OPERATIONS
    target = value.get('archive_memory_id')
    if archive != ('archive_memory_id' in value) or (archive and not isinstance(target, str)):
        raise ControlError('control_ticket')
    digest = _worker_digest(value['worker'], target)
    if detail.get('attempt_id') != value['ticket_id'] or detail.get('worker_digest') != digest:
        raise ControlError('control_ticket')
    from hivemind_authority.audit import operator_settlement
    operator = runtime.authority.read(None, lambda q: operator_settlement(q.store._db, attempted, event))
    return attempted, detail, committed, refused or operator


def _outcome(attempted, outcome):
    from hivemind_authority.protocol import Audit
    event = json.loads(attempted['detail'])['settles_event_id']
    fields = {k: attempted[k] for k in ('actor_kind', 'actor_id', 'credential_kind', 'credential_id',
                                         'action', 'target_kind', 'target_id', 'detail')}
    if outcome == 'committed':
        detail = json.loads(attempted['detail'])
        detail.pop('settles_event_id')
        fields['detail'] = _encode(detail)
    return Audit(event if outcome == 'committed' else str(uuid5(UUID(event), outcome)),
                 attempted['at_utc'], outcome=outcome, **fields)


async def register(runtime, value):
    from hivemind_authority.audit import validate_audit
    from hivemind_authority.protocol import Audit
    from hivemind_identity.values import canonical_uuid
    _ready(runtime)
    actions = value.get('actions')
    if ('publication' in value or type(actions) is not list or not actions or len(set(actions)) != len(actions)
            or not set(actions) <= LEVELS or type(value['association_revision']) is not int
            or value['association_revision'] < 0 or type(value['space_id']) is not str or not value['space_id']):
        raise ControlError('control_input')
    for key in ('parent_request_id', 'agent_id', 'credential_id'):
        canonical_uuid(value[key])
    digest = _worker_digest(value['worker'])
    snapshot = (await offload_read(getattr(runtime, 'authority', None), runtime.authority_snapshot))
    code = _authority(runtime, snapshot, value['agent_id'], value['credential_id'],
                      value['association_revision'], value['space_id'], frozenset(actions))
    if code is not None:
        raise ControlError(code)
    ticket_id = str(uuid4())
    event = _event_id(runtime.authority.deployment_id, ticket_id)
    audit = Audit(str(uuid5(UUID(event), 'attempted')), runtime.clock(), 'agent', value['agent_id'],
                  'credential', value['credential_id'], ACTION, 'space', value['space_id'], 'attempted',
                  _encode(dict(space_id=value['space_id'], attempt_id=ticket_id,
                               revision=value['association_revision'], actions=','.join(sorted(actions)),
                               worker_digest=digest, settles_event_id=event)))
    validate_audit(audit)
    spaces = [row for row in snapshot.tables['spaces'] if row['space_id'] == value['space_id']]
    if len(spaces) != 1:
        raise ControlError('control_authority')
    issued = _append(runtime, audit, admission=(spaces[0]['tenant_id'], value['space_id'], snapshot.deployment['auth_mode_epoch']))['at_utc']
    deadline = (datetime.strptime(issued, STAMP).replace(tzinfo=timezone.utc) + DEADLINE).strftime(STAMP)
    return dict(ticket_id=ticket_id, authority_epochs=[], issued_at_utc=issued, deadline_at_utc=deadline)


async def session_register(runtime, value):
    """The same audit/ticket lifecycle, owned by a person and their current session."""
    from ..auth.long_session import ARCHIVE_OPERATIONS, FIELDS, ACTIONS, info, prove_archive_target
    from .authority_reads import SnapshotQueries
    from hivemind_identity.values import canonical_uuid
    from hivemind_authority.protocol import Audit
    _ready(runtime)
    caller = {key: value[key] for key in FIELDS}
    if caller['level'] not in ACTIONS:
        raise ControlError('control_authority')
    canonical_uuid(value['parent_request_id'])
    snapshot = (await offload_read(getattr(runtime, 'authority', None), runtime.authority_snapshot))
    q = SnapshotQueries(snapshot)
    archive = caller['operation'] in ARCHIVE_OPERATIONS
    incarnation = await prove_archive_target(runtime, caller, reader=q) if archive else None
    digest = _worker_digest(value['worker'], caller['memory_id'] if archive else None)
    code = _session_authority(runtime, snapshot, caller, archive_incarnation=incarnation)
    if code is not None:
        raise ControlError(code)
    identity = info(caller, runtime=runtime, reader=q)
    ticket_id = str(uuid4())
    event = _event_id(runtime.authority.deployment_id, ticket_id)
    audit = Audit(str(uuid5(UUID(event), 'attempted')), runtime.clock(), 'user', caller['user_id'],
        'session', caller['session_id'], ACTION, 'space', caller['space_id'], 'attempted',
        _encode(dict(space_id=caller['space_id'], attempt_id=ticket_id, operation=caller['operation'],
                     binding_id=caller['binding_id'] or '', actions=','.join(sorted(ACTIONS[caller['level']])),
                     worker_digest=digest, settles_event_id=event)))
    issued = _append(runtime, audit, admission=(identity['tenant_id'], caller['space_id'],
        snapshot.deployment['auth_mode_epoch']), session_caller=caller, archive_incarnation=incarnation)['at_utc']
    deadline = (datetime.strptime(issued, STAMP).replace(tzinfo=timezone.utc) + DEADLINE).strftime(STAMP)
    return dict(ticket_id=ticket_id, authority_epochs=[], issued_at_utc=issued, deadline_at_utc=deadline)


async def capture_register(runtime, value):
    """One verified capture uses the same worker-bound store ticket lifecycle."""
    from .auth_capture import resolve, current, FIELDS
    from hivemind_identity.values import canonical_uuid
    from hivemind_authority.protocol import Audit
    _ready(runtime)
    canonical_uuid(value['parent_request_id'])
    record, _, _ = await resolve(runtime, {key: value[key] for key in FIELDS})
    space, epoch = current(runtime, record)
    ticket_id = str(uuid4())
    event = _event_id(runtime.authority.deployment_id, ticket_id)
    deployment = runtime.authority.deployment_id
    audit = Audit(str(uuid5(UUID(event), 'attempted')), runtime.clock(), 'system', deployment,
        'system', deployment, ACTION, 'space', value['space_id'], 'attempted',
        _encode(dict(space_id=value['space_id'], attempt_id=ticket_id, actions='read,write',
                     preimage_id=value['preimage_id'], capture_sha256=value['capture_sha256'],
                     worker_digest=_worker_digest(value['worker']), settles_event_id=event)))
    issued = _append(runtime, audit, admission=(space['tenant_id'], value['space_id'], epoch),
                     capture_record=record)['at_utc']
    deadline = (datetime.strptime(issued, STAMP).replace(tzinfo=timezone.utc) + DEADLINE).strftime(STAMP)
    return dict(ticket_id=ticket_id, authority_epochs=[], issued_at_utc=issued, deadline_at_utc=deadline)


async def check(runtime, value):
    _ready(runtime)
    if 'publication' in value:
        raise ControlError('control_input')
    attempted, detail, committed, refused = _ticket(runtime, value)
    if committed is not None or refused is not None:
        raise ControlError('control_ticket')  # replayed after its outcome
    issued = datetime.strptime(attempted['at_utc'], STAMP).replace(tzinfo=timezone.utc)
    now = datetime.strptime(runtime.clock(), STAMP).replace(tzinfo=timezone.utc)
    snapshot = (await offload_read(getattr(runtime, 'authority', None), runtime.authority_snapshot))
    # The decision names its window, so Graph refuses a commit outside the one it pinned.
    window = dict(auth_mode=snapshot.deployment['auth_mode'], auth_mode_epoch=snapshot.deployment['auth_mode_epoch'])
    # The stored instant may be fenced past this clock by the audit tail; only staleness refuses.
    if now >= issued + DEADLINE:
        code = 'control_ticket'
    elif attempted['actor_kind'] == 'system':
        from .auth_capture import authorize
        from .memory_id import derive_memory_id
        caller = dict(kind='mid_capture', space_id=detail['space_id'], preimage_id=detail['preimage_id'],
                      capture_sha256=detail['capture_sha256'], memory_id=derive_memory_id(detail['space_id']))
        try:
            await authorize(runtime, caller)
            code = None
        except ControlError as error:
            code = str(error)
    elif attempted['actor_kind'] == 'user':
        from ..auth.long_session import ARCHIVE_OPERATIONS, prove_archive_target
        from .authority_reads import SnapshotQueries
        from .memory_id import derive_memory_id
        archive = detail['operation'] in ARCHIVE_OPERATIONS
        target = value['archive_memory_id'] if archive else derive_memory_id(detail['space_id'])
        caller = dict(session_id=attempted['credential_id'], user_id=attempted['actor_id'],
            binding_id=detail['binding_id'] or None, space_id=detail['space_id'],
            memory_id=target, operation=detail['operation'],
            level='manage' if 'manage' in detail['actions'].split(',') else 'write')
        try:
            incarnation = None
            if archive:
                incarnation = await prove_archive_target(runtime, caller, reader=SnapshotQueries(snapshot))
                # A pin read can overlap revocation, expiry, or a mode change.
                # Resolve current grants against the proved incarnation after I/O.
                snapshot = await offload_read(runtime.authority, runtime.authority_snapshot)
                window = dict(auth_mode=snapshot.deployment['auth_mode'], auth_mode_epoch=snapshot.deployment['auth_mode_epoch'])
            code = _session_authority(runtime, snapshot, caller, archive_incarnation=incarnation)
            if archive and datetime.strptime(runtime.clock(), STAMP).replace(tzinfo=timezone.utc) >= issued + DEADLINE:
                code = 'control_ticket'
        except ControlError as error:
            code = str(error)
    else:
        code = _authority(runtime, snapshot, attempted['actor_id'], attempted['credential_id'],
                          detail['revision'], detail['space_id'], frozenset(detail['actions'].split(',')))
    if code is None:
        return dict(decision='allowed', reason=None, **window)
    _append(runtime, _outcome(attempted, 'refused'))  # a denied ticket can never commit
    return dict(decision='denied', reason=code, **window)


async def report(runtime, value):
    from hivemind_identity.resource_values import digest
    from hivemind_identity._directory_validation import utc
    _ready(runtime, report=True)
    if value['disposition'] not in ('settled', 'fenced'):
        raise ControlError('control_input')
    digest(value['report_sha256'])
    utc(value['finished_at_utc'])
    attempted, _, committed, refused = _ticket(runtime, value)
    outcome = 'committed' if value['disposition'] == 'settled' else 'refused'
    existing = committed if committed is not None else refused
    if existing is not None:
        return dict(status='settled' if existing['action'] != 'long.settle_operator' and existing['outcome'] == outcome else 'conflict')
    try:
        _append(runtime, _outcome(attempted, outcome))
    except ControlError:
        from hivemind_authority.audit import operator_settlement
        original = json.loads(attempted['detail'])['settles_event_id']
        if (await offload_read(runtime.authority, runtime.authority.read, None, lambda q: operator_settlement(q.store._db, attempted, original))) is not None:
            return dict(status='conflict')
        raise
    return dict(status='settled')


async def call(runtime, route, value):
    """Serve one ticket route from the store; inputs are already shape-checked by the router."""
    from hivemind_authority.protocol import StoreError
    from hivemind_identity.values import IdentityValidationError
    handler = {'register': register, 'session-register': session_register,
               'capture-register': capture_register, 'check': check, 'report': report}[route]
    try:
        return await runtime.remote._owned(handler(runtime, value))
    except StoreError as error:
        raise ControlError('control_input' if str(error) == 'input' else 'control_recovery_required') from None
    except (KeyError, TypeError, ValueError, IdentityValidationError):
        raise ControlError('control_input') from None
