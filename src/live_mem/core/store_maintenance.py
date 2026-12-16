"""Audited store-backed maintenance of one memory space."""
from hashlib import sha256
import json
from hivemind_authority.protocol import Audit, StoreError, canonical_utc
from .auth_policy import RuntimeRefusal, store_internal_operator


async def pause_and_drain(runtime, secret, tenant_id, scopes, *, operation_id, mode, reason='online maintenance'):
    """Close admission and record the current Core's observed producer drain."""
    import asyncio
    from uuid import uuid4
    from hivemind_authority.loader import offload_read
    from hivemind_authority.snapshot_remote import _settle

    async def run(call, *args, **kwargs):
        return await _settle(asyncio.create_task(offload_read(runtime.authority, call, *args, **kwargs)))

    await run(pause_scopes, runtime.authority, secret, tenant_id, scopes, at=runtime.clock(),
              event_id=str(uuid4()), operation_id=operation_id, mode=mode, reason=reason,
              core_fence=runtime_core_fence(runtime))
    if mode in ('all', 'cutover'):
        tasks = set(runtime.short.tasks) | set(runtime.mid.tasks)
        if tasks:
            _, pending = await asyncio.wait(tasks, timeout=40)
        else:
            pending = set()
        if not pending:
            await run(record_core_drain, runtime.authority, secret, tenant_id, operation_id,
                      at=runtime.clock(), event_id=str(uuid4()), core_fence=runtime_core_fence(runtime))
    return await run(maintenance_status, runtime.authority, secret, tenant_id,
                     at=runtime.clock(), operation_id=operation_id)


def pause_space(store, secret, tenant_id, space_id, reason, *, at, event_id, operation_id, mode='all'):
    return pause_scopes(store, secret, tenant_id, [space_id], at=at, event_id=event_id,
                        operation_id=operation_id, mode=mode, reason=reason)
def resume_space(store, secret, tenant_id, space_id, *, at, event_id, operation_id):
    return resume_scopes(store, secret, tenant_id, [space_id], at=at, event_id=event_id,
                         operation_id=operation_id)
def _batch_input(secret, scopes, at, event_id, operation_id):
    import re
    from uuid import UUID
    from hivemind_identity.values import canonical_uuid
    try:
        if type(event_id) is not str or str(UUID(event_id)) != event_id:
            raise ValueError
        canonical_uuid(operation_id)
        if (type(secret) is not str or not secret or not canonical_utc(at) or type(scopes) is not list
                or not 1 <= len(scopes) <= 128 or len(set(scopes)) != len(scopes)
                or any(type(s) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}|\*', s) for s in scopes)
                or '*' in scopes and scopes != ['*']):
            raise ValueError
        return 'sha256:' + sha256(secret.encode()).hexdigest()
    except (ValueError, TypeError, UnicodeError):
        raise RuntimeRefusal('maintenance_input') from None
def admit_memory_effect(q, tenant_id, space_id, *, background):
    """Refuse a new write or background job while its scope is paused."""
    if type(space_id) is not str or not space_id or type(background) is not bool:
        raise RuntimeRefusal('maintenance_input')
    tenant = q.scoped(tenant_id)
    rows = (tenant.get('tenant_maintenance', (tenant_id,)),
            tenant.get('space_maintenance', (tenant_id, space_id)))
    if any(row is not None and (background or row['mode'] in ('all', 'cutover')) for row in rows):
        raise RuntimeRefusal('maintenance_paused')
def _check_clock(q, at):
    tail = q.audit_tail()
    if tail is not None and at < tail['at_utc']:
        raise RuntimeRefusal('maintenance_conflict')
def _batch_rows(q, tenant_id, scopes):
    tenant = q.scoped(tenant_id)
    table = 'tenant_maintenance' if scopes == ['*'] else 'space_maintenance'
    if table == 'space_maintenance':
        for space in scopes:
            row = tenant.get('spaces', (space,))
            if row is None or row['status'] != 'active':
                raise RuntimeRefusal('maintenance_input')
    keys = [(tenant_id,)] if table == 'tenant_maintenance' else [(tenant_id, space) for space in scopes]
    return tenant, table, keys, [tenant.get(table, key) for key in keys]
def _check_core_fence(q, core_fence, at):
    if core_fence is not None:
        from hivemind_authority.core_lease import check_in_transaction
        check_in_transaction(q.store._db, *core_fence, at)
def pause_scopes(store, secret, tenant_id, scopes, *, at, event_id, operation_id, mode, reason, core_fence=None):
    digest = _batch_input(secret, scopes, at, event_id, operation_id)
    if (mode not in ('background', 'all', 'cutover') or type(reason) is not str or not reason
            or len(reason) > 256 or secret in reason or any(ord(c) < 32 or ord(c) == 127 for c in reason)):
        raise RuntimeRefusal('maintenance_input')
    def observe(q):
        _check_clock(q, at)
        identity = store_internal_operator(q, digest, at)
        if identity.tenant_id != tenant_id:
            raise RuntimeRefusal('maintenance_authority')
        tenant, table, keys, rows = _batch_rows(q, tenant_id, scopes)
        # A wildcard and explicit scopes cannot overlap ambiguously.
        other = 'space_maintenance' if table == 'tenant_maintenance' else 'tenant_maintenance'
        if tenant.scan(other):
            raise RuntimeRefusal('maintenance_conflict')
        if table == 'space_maintenance':
            prior = {row['space_id'] for row in tenant.scan(table) if row['operation_id'] == operation_id}
            if prior and prior != set(scopes):
                raise RuntimeRefusal('maintenance_conflict')
        rank = ('background', 'all', 'cutover')
        for row in rows:
            if row is not None and (row['operation_id'] != operation_id or row['paused_by'] != identity.principal_id
                    or row['reason'] != reason or rank.index(mode) < rank.index(row['mode'])):
                raise RuntimeRefusal('maintenance_conflict')
        return q.store_version, identity, table, keys, rows
    version, identity, table, keys, rows = store.read(None, observe)
    if all(row is not None and row['mode'] == mode for row in rows):
        return False
    detail = json.dumps({'reason': reason, 'operation_id': operation_id, 'mode': mode}, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    audit = Audit(event_id, at, 'agent', identity.principal_id, 'internal', identity.credential_id,
                  'maintenance.pause', 'tenant', tenant_id, 'success', detail)
    def command(tx):
        _check_core_fence(tx, core_fence, at)
        _check_clock(tx, at)
        from hivemind_authority.repository import next_audit_seq
        if store_internal_operator(tx, digest, at) != identity:
            raise RuntimeRefusal('maintenance_authority')
        tenant, _, _, current = _batch_rows(tx, tenant_id, scopes)
        if current != rows:
            raise RuntimeRefusal('maintenance_conflict')
        for key, old in zip(keys, rows):
            if old is not None and old['mode'] == mode:
                continue
            row = dict(old) | {'mode': mode} if old is not None else dict(
                tenant_id=tenant_id, paused_at=at, paused_by=identity.principal_id, reason=reason,
                operation_id=operation_id, mode=mode, paused_seq=next_audit_seq(store))
            if table == 'space_maintenance':
                row['space_id'] = key[1]
            tenant.put(table, row)
    store.transact(None, version, audit, command)
    return True
def resume_scopes(store, secret, tenant_id, scopes, *, at, event_id, operation_id, core_fence=None, clock=None):
    """Lift a pause once its spaces are settled.

    #3187: the settlement computation is linear in the audit trail. It runs
    once, in a read snapshot; the writer transaction then checks only the audit
    rows appended since, so it holds the writer lock for a bounded time and the
    Core lease heartbeat keeps renewing. ``clock``, when given, dates the
    controller re-check and the resume audit after that snapshot, so that rows
    appended meanwhile with a later time do not make ``at`` stale.
    """
    from hivemind_authority.export import (count_unsettled, settled_mark, settled_since, clear_settled_proof,
                                           _pin_state)
    digest = _batch_input(secret, scopes, at, event_id, operation_id)
    def targets_of(tenant, table, keys):
        return (frozenset(row['space_id'] for row in tenant.scan('spaces')) if table == 'tenant_maintenance'
                else frozenset(key[1] for key in keys))
    def observe(q, at):
        _check_clock(q, at)
        identity = store_internal_operator(q, digest, at)
        if identity.tenant_id != tenant_id:
            raise RuntimeRefusal('maintenance_authority')
        tenant, table, keys, rows = _batch_rows(q, tenant_id, scopes)
        if all(row is None for row in rows):
            if any(row['operation_id'] == operation_id for name in ('space_maintenance', 'tenant_maintenance')
                   for row in tenant.scan(name)):
                raise RuntimeRefusal('maintenance_conflict')
            return None
        if any(row is None or row['operation_id'] != operation_id for row in rows):
            raise RuntimeRefusal('maintenance_foreign_operation')
        if table == 'space_maintenance' and {row['space_id'] for row in tenant.scan(table)
                if row['operation_id'] == operation_id} != set(scopes):
            raise RuntimeRefusal('maintenance_conflict')
        if len({row['reason'] for row in rows}) != 1:
            raise RuntimeRefusal('maintenance_conflict')
        return q.store_version, identity, table, keys, rows, targets_of(tenant, table, keys)
    state = store.read(None, lambda q: observe(q, at))
    if state is None:
        return False
    targets = state[5]
    def snapshot(q):
        last = q.store._db.execute('SELECT max(seq) FROM audit_events').fetchone()[0] or 0
        _, _, unresolved = _pin_state(q.store, last)
        return count_unsettled(unresolved, targets), settled_mark(q.store, targets)
    pending, mark = store.read(None, snapshot)
    if pending:
        raise RuntimeRefusal('maintenance_unsettled')
    if clock is not None:
        later = clock()
        if not canonical_utc(later) or later < at:
            raise RuntimeRefusal('maintenance_conflict')
        at = later
    # Re-read the controller after the long snapshot so that the expected
    # store version is fresh; the snapshot itself is re-checked by its mark.
    state = store.read(None, lambda q: observe(q, at))
    if state is None or state[5] != targets:
        raise RuntimeRefusal('maintenance_conflict')
    version, identity, table, keys, rows, _ = state
    detail = json.dumps({'reason': rows[0]['reason'], 'operation_id': operation_id, 'mode': rows[0]['mode']}, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    audit = Audit(event_id, at, 'agent', identity.principal_id, 'internal', identity.credential_id,
                  'maintenance.resume', 'tenant', tenant_id, 'success', detail)
    def command(tx):
        _check_core_fence(tx, core_fence, at)
        _check_clock(tx, at)
        if store_internal_operator(tx, digest, at) != identity:
            raise RuntimeRefusal('maintenance_authority')
        tenant, _, _, current = _batch_rows(tx, tenant_id, scopes)
        if current != rows or targets_of(tenant, table, keys) != targets:
            raise RuntimeRefusal('maintenance_conflict')
        try:
            change = settled_since(tx.store, mark)
        except StoreError as error:
            if str(error) != 'conflict':
                raise
            raise RuntimeRefusal('maintenance_conflict') from None
        if change == 'unsettled':
            raise RuntimeRefusal('maintenance_unsettled')
        if change is not None:
            raise RuntimeRefusal('maintenance_conflict')
        # validate_delete accepts the proof settled_since recorded for this
        # transaction instead of repeating the linear computation.
        for key in keys:
            tenant.delete(table, key)
    try:
        store.transact(None, version, audit, command)
    finally:
        clear_settled_proof()
    return True

def resume_operation(store, secret, tenant_id, *, at, event_id, operation_id, core_fence=None, clock=None):
    digest = _batch_input(secret, ['*'], at, event_id, operation_id)
    def read(q):
        identity = store_internal_operator(q, digest, at)
        if identity.tenant_id != tenant_id:
            raise RuntimeRefusal('maintenance_authority')
        tenant = q.scoped(tenant_id)
        global_row = tenant.get('tenant_maintenance', (tenant_id,))
        rows = tenant.scan('space_maintenance')
        spaces = [r['space_id'] for r in rows if r['operation_id'] == operation_id]
        if global_row and global_row['operation_id'] == operation_id:
            if spaces:
                raise RuntimeRefusal('maintenance_conflict')
            return ['*']
        if not spaces and (global_row or rows):
            raise RuntimeRefusal('maintenance_foreign_operation')
        return spaces
    scopes = store.read(None, read)
    if not scopes:
        return False
    return resume_scopes(store, secret, tenant_id, scopes, at=at, event_id=event_id, operation_id=operation_id,
                         core_fence=core_fence, clock=clock)

def maintenance_status(store, secret, tenant_id, *, at, operation_id=None):
    from hivemind_authority.export import count_unsettled, _pin_state
    if type(secret) is not str or not secret or not canonical_utc(at):
        raise RuntimeRefusal('maintenance_input')
    digest = 'sha256:' + sha256(secret.encode()).hexdigest()
    def read(q):
        identity = store_internal_operator(q, digest, at)
        if identity.tenant_id != tenant_id:
            raise RuntimeRefusal('maintenance_authority')
        tenant = q.scoped(tenant_id)
        memo = []
        def unresolved_rows():
            # #3187: one linear pass per status call, shared by every count below.
            if not memo:
                last = q.store._db.execute('SELECT max(seq) FROM audit_events').fetchone()[0] or 0
                memo.append(_pin_state(q.store, last)[2])
            return memo[0]
        groups = {}
        for table in ('tenant_maintenance', 'space_maintenance'):
            for row in tenant.scan(table):
                groups.setdefault(row['operation_id'], []).append((table, row))
        operations = []
        for op, entries in sorted(groups.items()):
            rows = [r for _, r in entries]
            if len({(r['mode'], r['paused_at'], r['paused_seq']) for r in rows}) != 1:
                raise RuntimeRefusal('maintenance_conflict')
            wildcard = entries[0][0] == 'tenant_maintenance'
            if wildcard and len(entries) != 1 or not wildcard and any(t != 'space_maintenance' for t, _ in entries):
                raise RuntimeRefusal('maintenance_conflict')
            scopes = ['*'] if wildcard else sorted(r['space_id'] for r in rows)
            pending = count_unsettled(unresolved_rows(), {r['space_id'] for r in tenant.scan('spaces')} if wildcard else set(scopes))
            mode = rows[0]['mode']
            phases = {'background': ('background_draining', 'background_paused'),
                      'all': ('all_write_draining', 'read_only'),
                      'cutover': ('cutover_draining', 'exclusive_cutover')}
            state = phases[mode][0 if pending else 1]
            from hivemind_authority.audit import long_settleable_at
            unresolved = unresolved_rows()
            targets = {r['space_id'] for r in tenant.scan('spaces')} if wildcard else set(scopes)
            pending_long = [dict(event_id=json.loads(r['detail'])['settles_event_id'], space_id=r['target_id'],
                                 settleable_at=long_settleable_at(r)) for r in unresolved
                            if r['action'] == 'long.commit' and r['target_id'] in targets]
            pending_restore = [dict(event_id=json.loads(r['detail'])['settles_event_id'],
                space_id=r['target_id'], operation_id=json.loads(r['detail'])['operation_id']) for r in unresolved
                if r['action']=='backup.restore' and r['target_id'] in targets]
            operations.append(dict(operation_id=op, scopes=scopes, mode=mode, pending_long=pending_long, pending_restore=pending_restore,
                paused_at=rows[0]['paused_at'], paused_seq=rows[0]['paused_seq'], unsettled=pending,
                pending=pending, unknown=pending, state=state,
                producer_coverage='declared', capture_ready=state == 'read_only', reads_available=True))
        if operation_id is not None:
            selected = next((row for row in operations if row['operation_id'] == operation_id), None)
            if selected is None:
                raise RuntimeRefusal('maintenance_foreign_operation')
            return dict(status='ok', authority='store', store_version=q.store_version,
                        readable_space_ids=sorted(r['space_id'] for r in tenant.scan('spaces') if r['status'] == 'active'),
                        actions=['pause', 'status', 'resume', 'settle'], **selected)
        result = dict(status='ok', state='paused' if operations else 'normal', authority='store',
                      store_version=q.store_version,
                      readable_space_ids=sorted(r['space_id'] for r in tenant.scan('spaces') if r['status'] == 'active'),
                      actions=['pause', 'status', 'resume', 'settle'],
                      unknown=count_unsettled(unresolved_rows(), {r['space_id'] for r in tenant.scan('spaces')}), producer_coverage='declared', operations=operations)
        if len(operations) == 1:
            result.update(operations[0])
            result['state'] = 'paused'
        return result
    return store.read(None, read)

def append_memory_attempt(store, tenant_id, space_id, audit, *, mode_epoch=None, core_fence=None, worker_fence=None,
                          background=False):
    """Serialize the maintenance barrier check and attempted evidence."""
    from uuid import UUID, uuid5
    from hivemind_authority.audit import check_memory_target_reservation
    try:
        detail = json.loads(audit.detail)
        original = detail['settles_event_id']
        if (audit.action not in ('short.write', 'mid.write') or audit.outcome != 'attempted'
                or detail['space_id'] != space_id or detail['object_key'] != audit.target_id
                or str(UUID(original)) != original
                or audit.event_id != str(uuid5(UUID(original), 'attempted'))):
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise RuntimeRefusal('maintenance_input') from None
    if core_fence is not None:
        from dataclasses import replace
        if type(core_fence) is not tuple or len(core_fence) != 2:
            raise RuntimeRefusal('maintenance_input')
        owner, term = core_fence
        detail.update(core_instance_id=owner, core_term=term)
        audit = replace(audit, detail=json.dumps(detail, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
    def check(q):
        if core_fence is not None:
            from hivemind_authority.core_lease import check_in_transaction
            check_in_transaction(q.store._db, owner, term, audit.at_utc)
        if mode_epoch is not None and q.auth_mode_epoch != mode_epoch:
            raise RuntimeRefusal('space_unavailable')
        space = q.scoped(tenant_id).get('spaces', (space_id,))
        if space is None or space['status'] != 'active':
            raise RuntimeRefusal('space_unavailable')
        # #3759: a system background effect also stops at a background-only pause.
        admit_memory_effect(q, tenant_id, space_id, background=background)
        if worker_fence is None:
            check_memory_target_reservation(q.store._db, audit, space_id)
    if worker_fence is not None:
        # Before the append: a row whose commit reply is lost is still known
        # to the live worker, which reconciles it without a restart (#3133).
        from .job_recovery import note_own_attempt
        note_own_attempt(audit, tenant_id, space_id, worker_fence)
    try:
        if worker_fence is None:
            store.append_audit_checked(audit, check)
        else:
            store.append_audit_checked(audit, check, fence=worker_fence)
    except StoreError as error:
        if str(error) == 'write_pending':
            raise RuntimeRefusal('write_pending') from None
        raise

def require_refusal_fence(q, tenant_id, space_id, original, at):
    """Prove the producer drained before inspecting bytes for a refusal."""
    from hivemind_authority.audit import validated_pending_pair
    from hivemind_authority.core_lease import refusal_fenced
    try:
        attempted, _ = validated_pending_pair(q.store._db, original)
    except (ValueError, TypeError, KeyError):
        raise RuntimeRefusal('maintenance_conflict') from None
    tenant = q.scoped(tenant_id)
    pauses = (tenant.get('space_maintenance', (tenant_id, space_id)),
              tenant.get('tenant_maintenance', (tenant_id,)))
    active = [row for row in pauses if row and row['mode'] in ('all', 'cutover')]
    if attempted is None or not active or not all(refusal_fenced(q.store._db, attempted, tenant_id, row, at)
                                                    for row in active):
        raise RuntimeRefusal('settle_too_early')

def settle_long(store, digest, tenant_id, original, reason, *, at, event_id, core_fence, action='long.commit'):
    from uuid import UUID, uuid5
    from hivemind_authority.audit import pending_long, long_settleable_at, operator_settlement
    def observe(q):
        _check_core_fence(q, core_fence, at)
        _check_clock(q, at)
        identity = store_internal_operator(q, digest, at)
        if identity.tenant_id != tenant_id:
            raise RuntimeRefusal('maintenance_authority')
        try:
            row = pending_long(q.store._db, original, action)
        except (ValueError, TypeError, KeyError):
            raise RuntimeRefusal('maintenance_conflict') from None
        tenant, space = q.scoped(tenant_id), row['target_id']
        pauses = (tenant.get('space_maintenance', (tenant_id, space)), tenant.get('tenant_maintenance', (tenant_id,)))
        if tenant.get('spaces', (space,)) is None or not any(pauses):
            raise RuntimeRefusal('maintenance_conflict')
        if action == 'long.commit' and at < long_settleable_at(row):
            raise RuntimeRefusal('settle_too_early')
        if action == 'backup.restore':
            from hivemind_authority.core_lease import _row, refusal_fenced
            current = _row(q.store._db)
            source = json.loads(row['detail'])
            if (current is None or source.get('core_term', current['term']) >= current['term']
                    or not refusal_fenced(q.store._db, row, tenant_id, None, at)):
                raise RuntimeRefusal('settle_too_early')
        if (q.audit_event(original) is not None or q.audit_event(str(uuid5(UUID(original), 'refused'))) is not None
                or operator_settlement(q.store._db, row, original) is not None):
            raise RuntimeRefusal('maintenance_conflict')
        return identity, space
    identity, space = store.read(None, observe)
    detail = json.dumps({'reason': reason, 'settles_event_id': original}, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    audit = Audit(event_id, at, 'agent', identity.principal_id, 'internal', identity.credential_id,
                  action.split('.')[0]+'.settle_operator', 'space', space, 'refused', detail)
    store.append_audit_checked(audit, lambda q: observe(q))

def settle_attempt(store, secret, tenant_id, original, outcome, reason, *, at, event_id, observed_sha256=None, core_fence=None):
    """Record an inspected operator decision without fabricating producer evidence."""
    from uuid import UUID, uuid5
    from hivemind_authority.audit import operator_settlement, validated_pending_pair
    digest = _batch_input(secret, ['*'], at, event_id, original)
    if (outcome not in ('committed', 'refused') or type(reason) is not str or not reason
            or len(reason) > 256 or secret in reason or any(ord(c) < 32 or ord(c) == 127 for c in reason)):
        raise RuntimeRefusal('maintenance_input')
    from uuid import UUID, uuid5
    original_uuid = UUID(original)
    candidate = store.read(None, lambda q: q.audit_event(str(uuid5(original_uuid, 'attempted'))))
    if candidate is not None and candidate['action'] in ('long.commit', 'backup.restore'):
        if outcome != 'refused':
            raise RuntimeRefusal('maintenance_conflict')
        return settle_long(store, digest, tenant_id, original, reason, at=at, event_id=event_id, core_fence=core_fence, action=candidate['action'])
    def observe(q):
        _check_core_fence(q, core_fence, at)
        _check_clock(q, at)
        identity = store_internal_operator(q, digest, at)
        if identity.tenant_id != tenant_id:
            raise RuntimeRefusal('maintenance_authority')
        try:
            attempted, uncertain = validated_pending_pair(q.store._db, original)
        except (ValueError, TypeError, KeyError):
            raise RuntimeRefusal('maintenance_conflict') from None
        source = uncertain or attempted
        if source is None or source['action'] not in ('mid.write', 'short.write') or source['target_kind'] != 'object':
            raise RuntimeRefusal('maintenance_conflict')
        try:
            detail = json.loads(source['detail'])
            if detail['settles_event_id'] != original:
                raise ValueError
            space = detail['space_id']
            if detail['object_key'] != source['target_id']:
                raise ValueError
        except (TypeError, KeyError, ValueError):
            raise RuntimeRefusal('maintenance_conflict') from None
        if outcome == 'committed' and (detail.get('effect') == 'delete'
                or type(observed_sha256) is not str or observed_sha256 != detail.get('content_sha256')):
            raise RuntimeRefusal('maintenance_conflict')
        if (outcome == 'refused' and detail.get('effect') != 'delete' and observed_sha256 is not None
                and observed_sha256 == detail.get('content_sha256')):
            raise RuntimeRefusal('maintenance_conflict')
        tenant = q.scoped(tenant_id)
        if tenant.get('spaces', (space,)) is None:
            raise RuntimeRefusal('maintenance_conflict')
        pauses = (tenant.get('space_maintenance', (tenant_id, space)),
                  tenant.get('tenant_maintenance', (tenant_id,)))
        if not any(row and row['mode'] in ('all', 'cutover') for row in pauses):
            raise RuntimeRefusal('maintenance_conflict')
        if outcome == 'refused':
            require_refusal_fence(q, tenant_id, space, original, at)
        else:
            from hivemind_authority.core_lease import pending_effect_released
            active = [row for row in pauses if row and row['mode'] in ('all', 'cutover')]
            if not pending_effect_released(q.store._db, attempted, uncertain, tenant_id, at, pauses=active):
                raise RuntimeRefusal('settle_too_early')
        if (q.audit_event(original) is not None or q.audit_event(str(uuid5(UUID(original), 'takeover'))) is not None
                or operator_settlement(q.store._db, source, original) is not None):
            raise RuntimeRefusal('maintenance_conflict')
        if attempted is not None and uncertain is None and q.audit_event(str(uuid5(UUID(original), 'refused'))) is not None:
            raise RuntimeRefusal('maintenance_conflict')
        return identity, source['target_id'], source['action']
    identity, target, action = store.read(None, observe)
    evidence = {'reason': reason, 'settles_event_id': original}
    if outcome == 'committed':
        evidence['evidence_sha256'] = observed_sha256
    detail = json.dumps(evidence, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    audit = Audit(event_id, at, 'agent', identity.principal_id, 'internal', identity.credential_id,
                  action.split('.')[0] + '.settle_operator', 'object', target, outcome, detail)
    def check(q):
        if observe(q) != (identity, target, action):
            raise RuntimeRefusal('maintenance_conflict')
    store.append_audit_checked(audit, check)

def runtime_core_fence(runtime):
    """Serving runtimes must present their owned Core lease on new effects."""
    from .store_effect_guard import MaintenanceRefusal
    lease = getattr(runtime, '_core_lease', None)
    if lease is None:
        if getattr(runtime, '_store_only', False):
            raise MaintenanceRefusal('space_unavailable')
        return None
    if lease.lease.store is not runtime.authority or type(lease.term) is not int:
        raise MaintenanceRefusal('space_unavailable')
    return (lease.owner, lease.term)

def record_core_drain(store, secret, tenant_id, operation_id, *, at, event_id, core_fence):
    """Audit a completed in-process task drain under the live Core term."""
    from hivemind_authority.core_lease import check_in_transaction
    digest = _batch_input(secret, ['*'], at, event_id, operation_id)
    if type(core_fence) is not tuple or len(core_fence) != 2:
        raise RuntimeRefusal('maintenance_input')
    owner, term = core_fence
    def verify(q):
        _check_clock(q, at)
        identity = store_internal_operator(q, digest, at)
        if identity.tenant_id != tenant_id:
            raise RuntimeRefusal('maintenance_authority')
        check_in_transaction(q.store._db, owner, term, at)
        tenant = q.scoped(tenant_id)
        rows = [row for table in ('space_maintenance', 'tenant_maintenance') for row in tenant.scan(table)
                if row['operation_id'] == operation_id]
        if not rows or any(row['mode'] not in ('all', 'cutover') for row in rows):
            raise RuntimeRefusal('maintenance_conflict')
        return identity
    identity = store.read(None, verify)
    detail = json.dumps(dict(operation_id=operation_id, core_instance_id=owner, core_term=term),
                        sort_keys=True, separators=(',', ':'))
    audit = Audit(event_id, at, 'agent', identity.principal_id, 'internal', identity.credential_id,
                  'maintenance.drain', 'tenant', tenant_id, 'success', detail)
    store.append_audit_checked(audit, lambda q: verify(q))
