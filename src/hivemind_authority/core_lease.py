"""Deployment-wide operational Core lease; policy snapshots never depend on it."""
from datetime import datetime, timedelta
from uuid import UUID

from .audit import fence_audit_clock
from .protocol import StoreError, canonical_utc

MIN_QUARANTINE_SECONDS = 40
CORE_LEASE_SECONDS = 15
RELEASED = '1970-01-01T00:00:00.000000Z'

def _plus(value, seconds):
    return (datetime.fromisoformat(value) + timedelta(seconds=seconds)).isoformat(timespec='microseconds').replace('+00:00', 'Z')

def _input(owner, now, seconds=None):
    try:
        if (type(owner) is not str or str(UUID(owner)) != owner or UUID(owner).version != 4
                or type(now) is not str or not canonical_utc(now)
                or seconds is not None and (type(seconds) is not int or not 3 <= seconds <= 3600)):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise StoreError('input') from None

def _row(db):
    row = db.execute('SELECT * FROM core_lease WHERE singleton=1').fetchone()
    if row is None:
        return None
    row = dict(row)
    try:
        _input(row['instance_id'], row['lease_until'])
        if (type(row['term']) is not int or row['term'] < 1 or row['singleton'] != 1
                or type(row['not_before']) is not str or not canonical_utc(row['not_before'])):
            raise ValueError
    except (StoreError, ValueError, TypeError, KeyError):
        raise StoreError('audit') from None
    return row

def check_in_transaction(db, owner, term, now):
    _input(owner, now)
    if type(term) is not int or term < 1:
        raise StoreError('input')
    row = _row(db)
    effective = fence_audit_clock(db, now)
    if row is None or row['instance_id'] != owner or row['term'] != term or row['lease_until'] <= effective:
        raise StoreError('lease_lost')
    if row['not_before'] > effective:
        raise StoreError('core_quarantined')
    return row

def mutate_core_lease(db, action, owner, term, now, lease_seconds, quarantine_seconds):
    """The only operational write surface, restricted to the lease row."""
    _input(owner, now, lease_seconds)
    effective = fence_audit_clock(db, now)
    old = _row(db)
    if action == 'acquire':
        if type(quarantine_seconds) is not int or not MIN_QUARANTINE_SECONDS <= quarantine_seconds <= 3600:
            raise StoreError('input')
        if old is not None and old['lease_until'] > effective:
            raise StoreError('core_already_active')
        ready = (effective if old is None or old['lease_until'] == RELEASED else
                 max(old['not_before'], _plus(old['lease_until'], quarantine_seconds)))
        term = 1 if old is None else old['term'] + 1
        until = _plus(effective, lease_seconds)
        db.execute('INSERT INTO core_lease(singleton,instance_id,term,lease_until,not_before) VALUES(1,?,?,?,?) '
                   'ON CONFLICT(singleton) DO UPDATE SET instance_id=excluded.instance_id,term=excluded.term, '
                   'lease_until=excluded.lease_until,not_before=excluded.not_before', (owner, term, until, ready))
        return dict(singleton=1, instance_id=owner, term=term, lease_until=until, not_before=ready)
    if action == 'release':
        check_in_transaction(db, owner, term, now)
        db.execute('UPDATE core_lease SET lease_until=?,not_before=? WHERE singleton=1', (RELEASED, RELEASED))
        return None
    if action != 'heartbeat' or type(term) is not int or term < 1:
        raise StoreError('input')
    if old is None or old['instance_id'] != owner or old['term'] != term or old['lease_until'] <= effective:
        raise StoreError('lease_lost')
    until = max(old['lease_until'], _plus(effective, lease_seconds))
    db.execute('UPDATE core_lease SET lease_until=? WHERE singleton=1', (until,))
    return dict(old) | {'lease_until': until}

class CoreLease:
    def __init__(self, store):
        self.store = store

    def acquire(self, owner, now, *, lease_seconds=CORE_LEASE_SECONDS, quarantine_seconds=40):
        return self.store._core_lease_transaction('acquire', owner, None, now, lease_seconds, quarantine_seconds)

    def heartbeat(self, owner, term, now, *, lease_seconds=CORE_LEASE_SECONDS):
        return self.store._core_lease_transaction('heartbeat', owner, term, now, lease_seconds, None)

    def release(self, owner, term, now):
        return self.store._core_lease_transaction('release', owner, term, now, None, None)

    def break_stopped(self, now, event_id):
        from .protocol import Audit
        audit = Audit(event_id, now, 'system', self.store.deployment_id, 'system', self.store.deployment_id,
                      'core_lease.break', 'deployment', self.store.deployment_id, 'success',
                      '{"reason":"core_stopped"}')
        def stop(q):
            _row(q.store._db)  # Refuse corrupt operational state.
            q.store._db.execute('UPDATE core_lease SET lease_until=?,not_before=? WHERE singleton=1',
                                (RELEASED, RELEASED))
        self.store.append_audit_checked(audit, stop)

    def check(self, owner, term, now):
        return self.store.read(None, lambda q: check_in_transaction(q.store._db, owner, term, now))

def refusal_fenced(db, attempted, tenant_id, pause, now):
    """Check a live Core drain or a later quarantined Core incarnation."""
    import json
    try:
        detail = json.loads(attempted['detail'])
        if 'worker_id' in detail:
            worker = db.execute('SELECT * FROM worker_lease WHERE singleton=1').fetchone()
            owner, term = detail['worker_id'], detail['worker_term']
            if worker is None or type(owner) is not str or not owner or type(term) is not int or term < 1:
                return False
            if term == worker['term'] and owner == worker['worker_id']:
                return now >= _plus(worker['lease_until'], MIN_QUARANTINE_SECONDS)
            return term < worker['term'] and owner != worker['worker_id'] and now >= worker['not_before']
        owner, term = detail['core_instance_id'], detail['core_term']
        _input(owner, now)
        if type(term) is not int or term < 1:
            raise ValueError
        current = _row(db)
        if current is None:
            raise ValueError
        check_in_transaction(db, current['instance_id'], current['term'], now)
        if term < current['term']:
            return owner != current['instance_id'] and now >= current['not_before']
        if term != current['term'] or owner != current['instance_id'] or pause is None:
            return False
        for row in db.execute("SELECT * FROM audit_events WHERE action='maintenance.drain' AND target_kind='tenant' AND target_id=? AND seq>? ORDER BY seq DESC",
                              (tenant_id, max(attempted['seq'], pause['paused_seq']))):
            body = json.loads(row['detail'])
            if (row['outcome'] == 'success' and row['actor_kind'] == 'agent' and row['credential_kind'] == 'internal'
                    and body == {'operation_id': pause['operation_id'], 'core_instance_id': owner, 'core_term': term}):
                return True
    except (ValueError, TypeError, KeyError, AttributeError, StoreError):
        return False
    return False

def pending_effect_released(db, attempted, uncertain, tenant_id, now, *, pauses=()):
    """Whether object evidence may now resolve a pending memory effect (#1826).

    Either the existing positive producer fence holds (later quarantined Core
    incarnation, expired worker lease, or audited drain under pause), or the
    producer recorded ``uncertain`` after its request returned and the quarantine
    has elapsed since. Neither object bytes nor elapsed time alone release it.
    """
    if attempted is not None and all(refusal_fenced(db, attempted, tenant_id, pause, now)
                                     for pause in (pauses or (None,))):
        return True
    return uncertain is not None and now >= _plus(uncertain['at_utc'], MIN_QUARANTINE_SECONDS)
