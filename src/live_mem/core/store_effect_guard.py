"""Fail-closed maintenance admission seam for store-backed memory effects."""
from hivemind_authority.loader import offload_read

import json
from uuid import UUID, uuid5

from hivemind_authority.audit import append_memory_audit
from hivemind_authority.protocol import StoreError, canonical_utc

from .control_errors import ControlError


class MaintenanceRefusal(ControlError):
    """A closed, non-sensitive refusal from the store maintenance guard."""

    def __init__(self, code):
        RuntimeError.__init__(self, code if code in ('maintenance_paused', 'space_unavailable')
                              else 'maintenance_unavailable')
        self.detail = None


def space_incarnation(runtime, space_id):
    rows = [row for row in runtime.authority_snapshot().tables['spaces'] if row['space_id'] == space_id]
    if len(rows) != 1 or rows[0]['created_at'] is None or not canonical_utc(rows[0]['created_at']):
        raise ControlError('control_authority')
    return rows[0]['created_at']


def admit_memory_effect(runtime, space_id, effect_kind):
    """Judge one new effect against a coherent snapshot; no guard means no admission."""
    try:
        if effect_kind not in ('short', 'mid', 'background'):
            raise ValueError
        guard = runtime.maintenance_guard
        if not callable(guard):
            raise ValueError
        snapshot = runtime.authority_snapshot()
        matches = [row for row in snapshot.tables['spaces'] if row['space_id'] == space_id]
        if len(matches) != 1 or type(matches[0]['tenant_id']) is not str:
            raise ValueError
        refusal = guard(snapshot, matches[0]['tenant_id'], space_id, effect_kind)
        if refusal is None:
            return
        if type(refusal) is str and refusal in ('maintenance_paused', 'space_unavailable'):
            raise MaintenanceRefusal(refusal)
    except MaintenanceRefusal:
        raise
    except Exception:
        pass
    raise MaintenanceRefusal('maintenance_unavailable') from None


def pending_released(runtime, space_id, attempted, uncertain):
    """#1826: whether object evidence may resolve this own pending effect now."""
    from hivemind_authority.core_lease import pending_effect_released
    tenants = [row['tenant_id'] for row in runtime.authority_snapshot().tables['spaces'] if row['space_id'] == space_id]
    if len(tenants) != 1:
        return False
    def check(q):
        scoped = q.scoped(tenants[0])
        pauses = [row for row in (scoped.get('space_maintenance', (tenants[0], space_id)),
                                  scoped.get('tenant_maintenance', (tenants[0],))) if row and row['mode'] in ('all', 'cutover')]
        return pending_effect_released(q.store._db, attempted, uncertain, tenants[0], runtime.clock(), pauses=pauses)
    return runtime.authority.read(None, check)


async def settle_proven_effect(runtime, event, data, operation, revalidate):
    """Settle existing exact evidence during a pause, without submitting an effect."""
    fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action',
              'target_kind', 'target_id', 'detail')
    pending_detail = json.dumps(json.loads(event.detail) | {'settles_event_id': event.event_id},
                                sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    try:
        committed, attempted, uncertain, refused = (await offload_read(runtime.authority, runtime.authority.read, None, lambda q: (
            q.audit_event(event.event_id), q.audit_event(str(uuid5(UUID(event.event_id), 'attempted'))),
            q.audit_event(str(uuid5(UUID(event.event_id), 'uncertain'))),
            q.audit_event(str(uuid5(UUID(event.event_id), 'refused'))))))
        for row, outcome in ((committed, 'committed'), (attempted, 'attempted'), (uncertain, 'uncertain')):
            if row is None:
                continue
            if (event.action == 'short.write' and json.loads(event.detail).get('request_sha256') is not None
                    and json.loads(row['detail']).get('request_sha256') != json.loads(event.detail)['request_sha256']):
                raise ControlError('control_conflict')
            expected = event.detail if outcome == 'committed' else pending_detail
            if outcome == 'attempted' and event.action == 'short.write' and row['detail'] != pending_detail:
                expected = json.dumps(json.loads(pending_detail) | {'effect': 'put'},
                                      sort_keys=True, separators=(',', ':'), ensure_ascii=False)
            actual_detail = json.loads(row['detail'])
            if outcome == 'attempted':
                actual_detail.pop('core_instance_id', None)
                actual_detail.pop('core_term', None)
            if (row['outcome'] != outcome or any(row[field] != getattr(event, field) for field in fields if field != 'detail')
                    or json.dumps(actual_detail, sort_keys=True, separators=(',', ':'), ensure_ascii=False) != expected):
                raise ValueError
        if committed is not None:
            revalidate()
            return True
        if attempted is not None and refused is not None and uncertain is None:
            if (refused['outcome'] != 'refused'
                    or any(refused[field] != getattr(event, field) for field in fields if field != 'detail')
                    or refused['detail'] != pending_detail):
                raise ValueError
            return False
        if ((attempted is None and uncertain is None) or operation != 'put'
                or not pending_released(runtime, json.loads(event.detail)['space_id'], attempted, uncertain)):
            return False
        observed = await runtime.storage.read_exact_bytes(event.target_id, max_bytes=1024 * 1024)
        if observed != data:
            return False
        revalidate()
        try:
            from .job_fence import append_fenced, current_effect_fence
            append_fenced(append_memory_audit, runtime.authority, event, runtime.clock, current_effect_fence())
        except StoreError as error:
            if str(error) != 'conflict':
                raise
            row = (await offload_read(runtime.authority, runtime.authority.read, None, lambda q: q.audit_event(event.event_id)))
            if row is None or row['outcome'] != 'committed' or any(row[field] != getattr(event, field) for field in fields):
                raise ValueError
        return True
    except ControlError:
        raise
    except Exception:
        raise ControlError('control_recovery_required') from None
