"""Hourly create-only NDJSON exports. Durable progress is the verified object chain.

Retention deletes only a verified exported prefix after a create-only checkpoint.
Batch reservations preserve exact ranges across unknown/late object PUTs.
"""
from contextvars import ContextVar
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import asyncio
import json
import re
from typing import Protocol
from uuid import UUID, uuid5

from .audit import ANCHOR_COLUMNS, AUDIT_COLUMNS, EMPTY_ANCHOR, checkpoint, encode, validate_audit, valid_receipt_detail, verify_chain
from .protocol import StoreError

def _worker_prune_limit(store, rows, last, anchor_seq):
    """Keep the prefix from any live job's worker attempt until it is terminal.

    A retained prefix is deliberately conservative: a pending job can be idle
    longer than the ordinary audit retention period and still needs its exact
    attempted rows to reconcile after a restart.
    """
    with store._session():
        states = {}
        for row in rows[:last]:
            if row['action'] not in ('short.write', 'mid.write') or row['outcome'] not in ('attempted', 'uncertain'):
                continue
            try:
                detail = json.loads(row['detail'])
                if 'job_id' not in detail:
                    continue
                if not valid_receipt_detail(detail):
                    raise ValueError
                job_id = detail['job_id']
                if job_id not in states:
                    job = store._db.execute('SELECT state FROM jobs WHERE job_id=?', (job_id,)).fetchone()
                    states[job_id] = None if job is None else job['state']
                if states[job_id] not in ('succeeded', 'failed', 'dead_letter'):
                    if row['seq'] <= anchor_seq:
                        raise StoreError('audit')
                    return row['seq'] - 1
            except (ValueError, TypeError, KeyError):
                raise StoreError('audit') from None
    return last


PREFIX = '_system/audit/'
BATCHES = PREFIX+'_batches/'
ANCHORS = PREFIX+'_anchors/'


class AuditSink(Protocol):
    async def keys(self) -> list[str]: ...
    async def get(self, key: str) -> bytes: ...
    async def create(self, key: str, data: bytes) -> bool: ...


class StorageAuditSink:
    """Adapter for the existing object's exact listing and conditional create API."""
    def __init__(self, storage, *, prefix=PREFIX, max_objects=100000, max_bytes=32*1024*1024):
        if (type(prefix) is not str or not re.fullmatch(r'_system/audit(?:-namespaces/[A-Za-z0-9_-]+)?/', prefix)
                or type(max_objects) is not int or max_objects < 1 or type(max_bytes) is not int or max_bytes < 1):
            raise StoreError('input')
        self.storage, self.prefix, self.max_objects, self.max_bytes = storage, prefix, max_objects, max_bytes

    async def keys(self):
        return [row.key for row in await self.storage.list_exact_objects(self.prefix, max_objects=self.max_objects)]

    async def live_notes(self, space_id):
        """Return a complete bounded listing; never trust an out-of-prefix result."""
        if type(space_id) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', space_id):
            raise StoreError('input')
        prefix = space_id + '/live/'
        rows = await self.storage.list_exact_objects(prefix, max_objects=self.max_objects)
        keys = [row.key for row in rows]
        if len(keys) > self.max_objects or any(type(key) is not str or not key.startswith(prefix) for key in keys) or len(keys) != len(set(keys)):
            raise StoreError('audit')
        return frozenset(keys)

    async def get(self, key):
        if type(key) is not str or not key.startswith(self.prefix):
            raise StoreError('input')
        data = await self.storage.read_exact_bytes(key, max_bytes=self.max_bytes)
        if data is None:
            raise StoreError('audit')
        return data

    async def create(self, key, data):
        if type(key) is not str or not key.startswith(self.prefix):
            raise StoreError('input')
        handle = self.storage.begin_conditional_put(key, data, max_bytes=self.max_bytes,
            content_type='application/x-ndjson', if_none_match='*')
        try:
            await handle.wait_local()
        except Exception as exc:
            if str(exc) == 'exact_io_condition_failed':
                return False
            raise
        return True


def _audit_view(store):
    with store._session():
        store._verify_current()
        return ([dict(row) for row in store._db.execute('SELECT * FROM audit_events ORDER BY seq')],
                store._checkpoint_metadata())


def _events(store):
    return _audit_view(store)[0]


def _ndjson(rows):
    # Canonical object keys on disk; chain hashing always uses DDL column order.
    return b''.join(encode(row)+b'\n' for row in rows)


def _export_batch(data, match):
    """Parse one exported batch and check it byte for byte; linear in its size."""
    rows = [json.loads(line) for line in data.splitlines()]
    first, last = int(match[2]), int(match[3])
    if (not rows or first > last or [r['seq'] for r in rows] != list(range(first,last+1))
            or any(set(r) != set(AUDIT_COLUMNS) for r in rows) or _ndjson(rows) != data
            or rows[0]['at_utc'][:10] != match[1]
            or any(r['at_utc'][:13] != rows[0]['at_utc'][:13] for r in rows)):
        raise StoreError('audit')
    return [{k: row[k] for k in AUDIT_COLUMNS} for row in rows]


async def _exports(sink):
    events = {}
    prefix = getattr(sink, 'prefix', PREFIX)
    keys = await sink.keys()
    if type(keys) is not list or len(set(keys)) != len(keys):
        raise StoreError('audit')
    for key in keys:
        if key.startswith((prefix+'_batches/',prefix+'_anchors/')):
            continue
        match = re.fullmatch(re.escape(prefix)+r'(\d{4}-\d{2}-\d{2})/([1-9]\d*)-([1-9]\d*)\.ndjson', key)
        if not match:
            raise StoreError('audit')
        try:
            data = await sink.get(key)
            # #3104: a batch holds up to max_bytes of rows and Core reads every one
            # under its lease; parse it off the loop that renews the lease.
            for event in await asyncio.to_thread(_export_batch, data, match):
                # #1827: rows are immutable and hash-chained, so a late claim or data PUT can
                # only duplicate them; a duplicate is accepted only when it is identical.
                if events.get(event['seq'], event) != event:
                    raise StoreError('audit')
                events[event['seq']] = event
        except (ValueError, TypeError, KeyError, AttributeError):
            raise StoreError('audit') from None
    return events


def _verify_assembled(deployment_id, exported, local, anchor):
    """Merge exports with the live tail and verify the whole history.

    The cost is linear in the chain, so callers run it off the event loop
    (#3104): Core exports and prunes while it holds its lease, whose heartbeat
    shares that loop.
    """
    tip = local[-1]['seq'] if local else anchor['audit_anchor_seq']
    if any(seq > tip for seq in exported):
        raise StoreError('audit')
    combined = dict(exported)
    for row in local:
        old = combined.get(row['seq'])
        if old is not None and old != row:
            raise StoreError('audit')
        combined[row['seq']] = row
    rows = [combined[k] for k in sorted(combined)]
    verify_chain(deployment_id,rows)
    if sorted(exported) != list(range(1,len(exported)+1)):
        raise StoreError('audit')
    if anchor != EMPTY_ANCHOR:
        seq = anchor['audit_anchor_seq']
        if seq > len(exported) or checkpoint(deployment_id,verify_chain(deployment_id,rows[:seq]),
                [(n,rows[n-1]['hash']) for n,h in json.loads(anchor['audit_anchor_pins'])], at_utc=rows[seq-1]['at_utc']) != anchor:
            raise StoreError('audit')
    return rows


async def _assemble(store, sink):
    exported = await _exports(sink)
    local,anchor = await asyncio.to_thread(_audit_view,store)
    rows = await asyncio.to_thread(_verify_assembled,store._deployment_id,exported,local,anchor)
    if anchor != EMPTY_ANCHOR:
        seq = anchor['audit_anchor_seq']
        key = getattr(sink, 'prefix', PREFIX)+'_anchors/'+str(seq)+'-'+anchor['audit_anchor_digest']+'.json'
        if await sink.get(key) != encode(dict(deployment_id=store._deployment_id,schema_version=1,**anchor)):
            raise StoreError('audit')
    return rows,exported,anchor


async def verify_store_and_exports(store, sink):
    with store._export_lock():
        rows,exported,anchor = await _assemble(store,sink)
        await _claims(store,sink,rows,len(exported))
        return verify_chain(store._deployment_id,rows)[0]


def _claim(store, data, rows):
    try:
        claim = json.loads(data)
        if (set(claim) != {'deployment_id','first','last','hour','sha256'} or encode(claim) != data
                or claim['deployment_id'] != store._deployment_id
                or type(claim['first']) is not int or type(claim['last']) is not int
                or not 1 <= claim['first'] <= claim['last'] <= len(rows)):
            raise StoreError('audit')
        group = rows[claim['first']-1:claim['last']]
        if (any(r['at_utc'][:13] != claim['hour'] for r in group)
                or sha256(_ndjson(group)).hexdigest() != claim['sha256']):
            raise StoreError('audit')
        return claim, group
    except (ValueError, TypeError, KeyError, AttributeError):
        raise StoreError('audit') from None


async def _claims(store, sink, rows, exported):
    result = {}
    batches = getattr(sink, 'prefix', PREFIX)+'_batches/'
    for key in await sink.keys():
        if not key.startswith(batches):
            continue
        match = re.fullmatch(re.escape(batches)+r'([1-9]\d*)\.json',key)
        if not match:
            raise StoreError('audit')
        # #3104: hashing the claimed rows is linear in the batch; keep it off the loop.
        claim, group = await asyncio.to_thread(_claim,store,await sink.get(key),rows)
        if claim['first'] != int(match[1]) or claim['first'] > exported+1:
            raise StoreError('audit')
        # #1827: a claim starting inside the exported prefix is consumed. Without provider
        # conditions a late claim can replace it with other valid boundaries; it never
        # drives a new batch, and the data it may still produce only duplicates rows.
        if claim['first'] > exported and any(
                not (claim['last'] < old['first'] or claim['first'] > old['last'])
                for old in result.values() if old['first'] > exported):
            raise StoreError('audit')
        result[claim['first']] = claim
    return result


class PruneResult(int):
    """Deleted row count with explicit checkpoint and retained-receipt diagnostics."""
    def __new__(cls, deleted, checkpoint_seq, retained_receipts):
        result = super().__new__(cls,deleted)
        result.checkpoint_seq, result.retained_receipts = checkpoint_seq, tuple(retained_receipts)
        return result


def _short_receipt(row):
    """Return a verified receipt's space/key; ambiguous receipt evidence is pinned."""
    try:
        detail = json.loads(row['detail'])
        if type(detail) is not dict:
            return False
        if 'request_sha256' not in detail:
            return None
        space, key = detail['space_id'], detail['object_key']
        if (type(space) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', space)
                or type(key) is not str or not key.startswith(space + '/live/')
                or not key[len(space + '/live/'):]
                or type(detail.get('content_sha256')) is not str or not re.fullmatch('[a-f0-9]{64}', detail['content_sha256'])
                or type(detail.get('request_sha256')) is not str or not re.fullmatch('[a-f0-9]{64}', detail['request_sha256'])
                or type(detail.get('content_bytes')) is not int or detail['content_bytes'] < 0
                or not isinstance(detail.get('space_incarnation'), str)):
            return False
        from .protocol import canonical_utc
        if not canonical_utc(detail['space_incarnation']):
            return False
        return space, key
    except (ValueError, TypeError, KeyError):
        return False


def _pin_state(store, last, live_notes=None, cutoff=None):
    """Keep publications and unresolved attempts until their exact settlement."""
    from uuid import UUID, uuid5
    rows = [dict(r) for r in store._db.execute('SELECT * FROM audit_events ORDER BY seq')]
    committed = {r['event_id']: r for r in rows if r['outcome'] == 'committed'}
    refused, uncertain = {}, set()
    uncertain_ids = {r['event_id'] for r in rows if r['outcome'] == 'uncertain'}
    for candidate in rows:
        if candidate['outcome'] not in ('refused', 'uncertain'):
            continue
        try:
            target_id = json.loads(candidate['detail']).get('settles_event_id')
            if type(target_id) is str:
                (refused.setdefault(target_id, []).append(candidate) if candidate['outcome'] == 'refused'
                 else uncertain.add(target_id))
        except (ValueError, TypeError, AttributeError):
            pass
    pinned = {r[0]: r[1] for r in store._db.execute('SELECT a.seq,a.hash FROM audit_events a '
        'WHERE a.seq<=? AND EXISTS (SELECT 1 FROM publications p WHERE p.receipt_event_id=a.event_id)', (last,))}
    pinned.update({r[0]: r[1] for r in store._db.execute('SELECT a.seq,a.hash FROM spaces s '
        'JOIN audit_events a ON a.event_id=s.mesh_transition_id WHERE a.seq<=?', (last,))})
    # Retain the audit provenance of every active maintenance controller.
    active_operations = {(row['tenant_id'], row['operation_id']) for table in
                         ('space_maintenance', 'tenant_maintenance')
                         for row in store._db.execute('SELECT tenant_id,operation_id FROM ' + table)}
    for row in rows:
        if row['seq'] > last or row['action'] not in ('maintenance.pause', 'maintenance.drain'):
            continue
        try:
            operation = json.loads(row['detail'])['operation_id']
            if (row['target_id'], operation) in active_operations:
                pinned[row['seq']] = row['hash']
        except (ValueError, TypeError, KeyError):
            # Unparseable critical evidence is never silently pruned.
            pinned[row['seq']] = row['hash']
    if cutoff is not None:
        pinned.update({r['seq']: r['hash'] for r in rows if r['seq'] <= last and r['at_utc'] >= cutoff})
    for row in store._db.execute('SELECT a.seq,a.hash,a.actor_kind,a.credential_kind,a.detail FROM audit_events a '
        "WHERE a.seq<=? AND a.action='space_prepare' AND a.target_kind='space' "
        "AND EXISTS (SELECT 1 FROM spaces s WHERE s.space_id=a.target_id AND s.status='preparing')", (last,)):
        reason = json.loads(row['detail']).get('reason')
        if (row['credential_kind'] == 'local_declared'
                or row['actor_kind'] == 'agent' and row['credential_kind'] == 'credential'
                or isinstance(reason, str) and reason.startswith('backup.restore:')):
            pinned[row['seq']] = row['hash']
    pinned.update({r[0]: r[1] for r in store._db.execute('SELECT seq,hash FROM audit_events WHERE seq<=? AND '
        "seq=(SELECT max(seq) FROM audit_events WHERE action='authority.auth_mode')", (last,))})
    for row in rows:
        if row['seq'] > last or row['action'] != 'short.write' or row['outcome'] != 'committed':
            continue
        receipt = _short_receipt(row)
        if receipt is False or receipt is not None and (live_notes is None or receipt[0] not in live_notes
                                                          or receipt[1] in live_notes[receipt[0]]):
            pinned[row['seq']] = row['hash']
    settled, unsettled = [], []
    for row in rows:
        if row['seq'] > last or row['outcome'] not in ('uncertain', 'attempted'):
            continue
        if row['action'] == 'mesh.recovery.attempt':
            detail = json.loads(row['detail'])
            link = detail.get('settles_event_id')
            closed = False
            for candidate in rows:
                if candidate['seq'] <= row['seq'] or candidate['target_id'] != row['target_id']:
                    continue
                other = json.loads(candidate['detail'])
                if other.get('space_incarnation') != detail.get('space_incarnation'):
                    continue
                closed |= (candidate['action'] == 'mesh.recovery.reconcile' and candidate['outcome'] == 'committed'
                           and other.get('settles_event_id') == link)
                closed |= (candidate['action'].startswith('mesh.') and candidate['action'].endswith('.admit')
                           and candidate['outcome'] == 'admitted' and other.get('supersedes_event_id') == link)
            if closed:
                if row['seq'] not in pinned:
                    settled.append(row['seq'])
            else:
                pinned[row['seq']] = row['hash']
                unsettled.append(row)
            continue
        try:
            detail = json.loads(row['detail'])
            event_id = detail.pop('settles_event_id', None)
            if row['outcome'] == 'attempted':
                detail.pop('core_instance_id', None)
                detail.pop('core_term', None)
            short_registered = (row['action'] == 'short.write' and row['outcome'] == 'attempted'
                                and detail.get('effect') == 'put')
            if short_registered:
                detail.pop('effect')
            if event_id is None and row['outcome'] == 'attempted':
                matches = [event for event in committed if str(uuid5(UUID(event), 'attempted')) == row['event_id']]
                if len(matches) != 1:
                    raise ValueError
                event_id = matches[0]
            from .audit import operator_settlement
            operator = operator_settlement(store._db, row, event_id)
            if operator is not None:
                if event_id in committed:
                    raise ValueError
                if row['seq'] not in pinned:
                    settled.append(row['seq'])
                continue
            target = committed.get(event_id)
            takeover = store._db.execute('SELECT * FROM audit_events WHERE event_id=?', (str(uuid5(UUID(event_id), 'takeover')),)).fetchone()
            if target is None and takeover is not None and {'job_id', 'job_term', 'worker_id', 'worker_term'} <= detail.keys():
                body = json.loads(takeover['detail'])
                if (takeover['outcome'] != 'refused' or body != detail | {'settles_event_id': event_id, 'reason': 'takeover'}
                        or takeover['seq'] <= row['seq'] or any(row[k] != takeover[k] for k in ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action', 'target_kind', 'target_id'))):
                    raise ValueError
                if row['seq'] not in pinned:
                    settled.append(row['seq'])
                continue
            if target is None and row['outcome'] == 'attempted' and (row['action'] in ('mid.write', 'long.commit', 'backup.restore') or short_registered):
                candidates = refused.get(event_id, [])
                uncertain_id = str(uuid5(UUID(event_id), 'uncertain'))
                if len(candidates) != 1 or event_id in uncertain or uncertain_id in uncertain_ids:
                    raise ValueError
                target = candidates[0]
            if target is None:
                raise ValueError
            target_detail = json.loads(target['detail'])
            if target['outcome'] == 'refused':
                if target_detail.pop('settles_event_id', None) != event_id:
                    raise ValueError
                if target['action'] == 'short.write' and target_detail.get('reason') in ('not_admitted', 'deadline'):
                    target_detail.pop('reason')
            if (str(UUID(event_id)) != event_id or str(uuid5(UUID(event_id), row['outcome'])) != row['event_id']
                    or target['seq'] <= row['seq'] or target_detail != detail
                    or any(row[k] != target[k] for k in ('actor_kind', 'actor_id', 'credential_kind',
                                                           'credential_id', 'action', 'target_kind', 'target_id'))):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            pinned[row['seq']] = row['hash']
            unsettled.append(row)
        else:
            if row['seq'] not in pinned:
                settled.append(row['seq'])
    return [[seq, pinned[seq]] for seq in sorted(pinned)], settled, unsettled


def _retained_pins(store, last, live_notes=None, cutoff=None):
    pins, settled, _ = _pin_state(store, last, live_notes, cutoff)
    return pins, settled


def count_unsettled(rows, space_ids):
    """Count each unresolved effect of ``_pin_state`` once across the selected spaces."""
    count = 0
    for row in rows:
        try:
            detail = json.loads(row['detail'])
            target = detail.get('space_id') if type(detail) is dict else None
        except (TypeError, ValueError):
            target = None
        if space_ids is None or target is None or target in space_ids:
            count += 1
    return count


def unsettled_scopes(store, space_ids):
    """Count each unresolved effect once across the selected spaces.

    Linear in the audit trail: never call it under the writer lock on a path
    that must stay bounded; use ``settled_mark`` and ``settled_since`` (#3187).
    """
    row = store._db.execute('SELECT max(seq) FROM audit_events').fetchone()
    last = row[0] or 0
    _, _, rows = _pin_state(store, last)
    return count_unsettled(rows, space_ids)


# #3187: the settlement state of a pending effect is a function of the audit
# rows alone, and later rows reach a pending row only through these event ids.
_LINK_SUFFIXES = ('attempted', 'uncertain', 'takeover')
_SETTLED_PROOF = ContextVar('hivemind_settled_proof', default=None)


class SettledMark(tuple):
    """Audit state one settlement computation was read from.

    ``links`` holds every event id through which a later row could change the
    settlement of a pending row at or below ``pending_upto`` in ``space_ids``.
    """
    __slots__ = ()
    def __new__(cls, seq, hash_, anchor, pending_upto, space_ids, links):
        return super().__new__(cls, (seq, hash_, anchor, pending_upto, space_ids, links))
    seq = property(lambda self: self[0])
    hash = property(lambda self: self[1])
    anchor = property(lambda self: self[2])
    pending_upto = property(lambda self: self[3])
    space_ids = property(lambda self: self[4])
    links = property(lambda self: self[5])


def _detail(row):
    try:
        detail = json.loads(row['detail'])
    except (TypeError, ValueError):
        return {}
    return detail if type(detail) is dict else {}


def _in_scope(detail, space_ids):
    # Wider than count_unsettled on purpose: any space that is not a selected
    # string id counts as in scope.
    target = detail.get('space_id')
    return space_ids is None or type(target) is not str or target in space_ids


def _variants(event_id):
    try:
        base = UUID(event_id)
    except (TypeError, ValueError, AttributeError):
        return ()
    return tuple(str(uuid5(base, suffix)) for suffix in _LINK_SUFFIXES)


def _references(row, detail):
    ids = {row['event_id']}
    for key in ('settles_event_id', 'supersedes_event_id'):
        if type(detail.get(key)) is str:
            ids.add(detail[key])
    return ids | {variant for value in tuple(ids) for variant in _variants(value)}


def settled_mark(store, space_ids, *, pending_upto=None):
    """Mark the current audit state for a later ``settled_since`` check.

    ``space_ids=None`` covers every space. Pending rows above ``pending_upto``
    (default: the tail) are not covered. Run it in the same read session as
    the settlement computation it guards; it is linear in the pending rows.
    """
    tail = store._db.execute('SELECT seq,hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
    seq, hash_ = (tail['seq'], tail['hash']) if tail is not None else (0, None)
    upto = seq if pending_upto is None else pending_upto
    scope = None if space_ids is None else frozenset(space_ids)
    links, implicit = set(), []
    for row in store._db.execute("SELECT event_id,outcome,detail FROM audit_events "
                                 "WHERE seq<=? AND outcome IN ('attempted','uncertain')", (upto,)):
        detail = _detail(row)
        if not _in_scope(detail, scope):
            continue
        links.update(_references(row, detail))
        if type(detail.get('settles_event_id')) is not str:
            implicit.append(row['event_id'])
    if implicit:
        # An attempt without an explicit link names its original only through
        # uuid5(original, 'attempted'); recover the original from the commits.
        originals = {}
        for row in store._db.execute("SELECT event_id FROM audit_events WHERE outcome='committed'"):
            for variant in _variants(row['event_id']):
                originals[variant] = row['event_id']
        for event_id in implicit:
            if event_id in originals:
                links.add(originals[event_id])
                links.update(_variants(originals[event_id]))
    return SettledMark(seq, hash_, store._checkpoint_metadata(), upto, scope, frozenset(links))


def settled_since(store, mark, *, pending=True):
    """Classify the audit rows appended since ``mark``; bounded by their count.

    Returns ``None`` when no settlement computed at ``mark`` can have changed,
    ``'unsettled'`` when ``pending`` and a new attempted or uncertain row is in
    the mark's scope, and ``'changed'`` when a new row names a covered pending
    effect. Raises ``StoreError('conflict')`` when the history the mark read
    was pruned or rewritten. Call it inside the transaction it guards: a
    ``None`` result there records a proof for ``settled_proven``.
    """
    if store._checkpoint_metadata() != mark.anchor:
        raise StoreError('conflict')
    if mark.seq:
        row = store._db.execute('SELECT hash FROM audit_events WHERE seq=?', (mark.seq,)).fetchone()
        if row is None or row['hash'] != mark.hash:
            raise StoreError('conflict')
    seq = mark.seq
    for row in store._db.execute('SELECT seq,event_id,outcome,detail FROM audit_events WHERE seq>? ORDER BY seq',
                                 (mark.seq,)):
        detail, seq = _detail(row), row['seq']
        if pending and row['outcome'] in ('attempted', 'uncertain') and _in_scope(detail, mark.space_ids):
            return 'unsettled'
        if _references(row, detail) & mark.links:
            return 'changed'
    if pending:
        audit = getattr(store, '_transaction_audit', None)
        _SETTLED_PROOF.set((store._db, None if audit is None else audit.event_id, seq,
                            mark.space_ids, mark.pending_upto == mark.seq))
    return None


def settled_proven(store, space_ids):
    """True when this transaction already proved the spaces settled at its tail."""
    proof = _SETTLED_PROOF.get()
    if proof is None:
        return False
    db, event_id, seq, scope, complete = proof
    audit = getattr(store, '_transaction_audit', None)
    tail = store._db.execute('SELECT max(seq) FROM audit_events').fetchone()[0] or 0
    return (db is store._db and audit is not None and event_id == audit.event_id and tail == seq
            and complete and (scope is None or set(space_ids) <= scope))


def clear_settled_proof():
    _SETTLED_PROOF.set(None)


def unsettled_space(store, space_id):
    return unsettled_scopes(store, None if space_id is None else {space_id})


class AuditExporter:
    def __init__(self, store, sink, *, max_bytes=32*1024*1024):
        if type(max_bytes) is not int or max_bytes < 1:
            raise StoreError('input')
        self.store, self.sink, self.max_bytes = store, sink, max_bytes

    async def verified_events(self):
        """Read the complete history, including a locally pruned prefix."""
        with self.store._export_lock():
            local, anchor = await asyncio.to_thread(_audit_view, self.store)
            if anchor == EMPTY_ANCHOR:
                return local
            rows, exported, _ = await _assemble(self.store, self.sink)
            await _claims(self.store, self.sink, rows, len(exported))
            return rows

    async def export(self, *, now=None, shutdown=False):
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise StoreError('input')
        hour = now.astimezone(timezone.utc).strftime('%Y-%m-%dT%H')
        with self.store._export_lock():
            rows,exported,anchor = await _assemble(self.store,self.sink)
            claims = await _claims(self.store,self.sink,rows,len(exported))
            first, written = len(exported)+1, []
            while first <= len(rows):
                if first in claims:
                    claim = claims[first]
                else:
                    bucket, size, last = rows[first-1]['at_utc'][:13], 0, first-1
                    if not shutdown and bucket >= hour:
                        break
                    for row in rows[first-1:]:
                        length = len(encode(row))+1
                        if row['at_utc'][:13] != bucket or size+length > self.max_bytes:
                            break
                        size, last = size+length, row['seq']
                    if last < first:
                        raise StoreError('audit')
                    group = rows[first-1:last]
                    candidate = dict(deployment_id=self.store._deployment_id,first=first,last=last,hour=bucket,
                                     sha256=sha256(_ndjson(group)).hexdigest())
                    key = getattr(self.sink, 'prefix', PREFIX)+'_batches/'+str(first)+'.json'
                    data = encode(candidate)
                    # Reserve boundaries before issuing the data PUT. A claim is owned only
                    # when its exact bytes read back; a provider ignoring If-None-Match may
                    # let a late claim replace it, which readers tolerate (#1827).
                    created = await self.sink.create(key,data)
                    if created and await self.sink.get(key) == data:
                        claim = candidate
                    else:
                        claim, group = _claim(self.store,await self.sink.get(key),rows)
                        if claim['first'] != first:
                            raise StoreError('audit')
                group = rows[first-1:claim['last']]
                key = f"{getattr(self.sink, 'prefix', PREFIX)}{group[0]['at_utc'][:10]}/{first}-{claim['last']}.ndjson"
                data = _ndjson(group)
                if not await self.sink.create(key, data) and await self.sink.get(key) != data:
                    raise StoreError('audit')
                written.append(key)
                first = claim['last']+1
            return tuple(written)

    async def prune(self, audit, *, now=None, retention_days=90):
        """Checkpoint and prune one exported prefix, with one atomic audited command."""
        validate_audit(audit)
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None or type(retention_days) is not int or retention_days < 1:
            raise StoreError('input')
        cutoff = (now.astimezone(timezone.utc)-timedelta(days=retention_days)).isoformat(timespec='microseconds').replace('+00:00','Z')
        with self.store._export_lock():
            rows,exported,old_anchor = await _assemble(self.store,self.sink)
            await _claims(self.store,self.sink,rows,len(exported))
            last = old_anchor['audit_anchor_seq']
            for row in rows[last:]:
                if row['seq'] > len(exported) or row['at_utc'] >= cutoff:
                    break
                last = row['seq']
            last = await asyncio.to_thread(_worker_prune_limit, self.store, rows, last, old_anchor['audit_anchor_seq'])
            # Only old, exported receipt rows are candidates. Their PUT preceded
            # their audit row; one complete per-space LIST happens before any
            # deletion. Later creates have fresh rows and consumed notes seen
            # here stay pinned until the next pass.
            def candidate_spaces():
                with self.store._session():
                    candidates = [dict(row) for row in self.store._db.execute(
                        "SELECT * FROM audit_events WHERE seq<=? AND at_utc<? AND action='short.write' AND outcome='committed'", (last, cutoff))]
                return {receipt[0] for row in candidates if isinstance(receipt := _short_receipt(row), tuple)}
            spaces = await asyncio.to_thread(candidate_spaces)
            live_notes = None
            if callable(getattr(self.sink, 'live_notes', None)):
                live_notes = {space: await self.sink.live_notes(space) for space in sorted(spaces)}
            def pins():
                # #3187: the linear pin pass runs here, in one read snapshot, never
                # under the writer lock; adopt() re-checks only the rows added since.
                with self.store._session():
                    retained, settled = _retained_pins(self.store, last, live_notes, cutoff)
                    return retained, settled, settled_mark(self.store, None, pending_upto=last)
            retained_pins, settled, mark = await asyncio.to_thread(pins)
            if last == old_anchor['audit_anchor_seq'] and retained_pins == json.loads(old_anchor['audit_anchor_pins']):
                return PruneResult(0,last,(n for n,h in retained_pins))
            # #3104: both verifications below are linear in the chain and run under
            # the Core lease; keep them off the loop that renews it.
            verified = await asyncio.to_thread(verify_chain,self.store._deployment_id,rows[:last])
            state = checkpoint(self.store._deployment_id,verified,retained_pins,at_utc=rows[last-1]['at_utc'])
            key = getattr(self.sink, 'prefix', PREFIX)+'_anchors/'+str(last)+'-'+state['audit_anchor_digest']+'.json'
            data = encode(dict(deployment_id=self.store._deployment_id,schema_version=1,**state))
            if not await self.sink.create(key,data) and await self.sink.get(key) != data:
                raise StoreError('audit')
            def adopt(tx):
                if self.store._checkpoint_metadata() != old_anchor or mark.anchor != old_anchor:
                    raise StoreError('conflict')
                # The expected store version already refuses any table change the
                # pins read; a row appended since that names a pending effect
                # could change its settlement, so the snapshot is then stale.
                if settled_since(self.store, mark, pending=False) is not None:
                    raise StoreError('conflict')
                self.store._db.execute('UPDATE deployment SET '+','.join(f'{k}=?' for k in ANCHOR_COLUMNS)+' WHERE singleton=1',
                                       tuple(state[k] for k in ANCHOR_COLUMNS))
                pinned = {seq for seq, _ in retained_pins}
                deletable = [r[0] for r in self.store._db.execute(
                    "SELECT seq FROM audit_events WHERE seq<=? AND outcome NOT IN ('uncertain','attempted')", (last,))
                    if r[0] not in pinned] + settled
                for offset in range(0, len(deletable), 500):
                    chunk = deletable[offset:offset + 500]
                    self.store._db.execute('DELETE FROM audit_events WHERE seq IN (' + ','.join('?' for _ in chunk) + ')', chunk)
            expected = (await asyncio.to_thread(verify_chain,self.store._deployment_id,rows))[1]
            await self.store.atransact(None,expected,audit,adopt)
            old_pins = len(json.loads(old_anchor['audit_anchor_pins']))
            retained = json.loads(state['audit_anchor_pins'])
            return PruneResult(last-old_anchor['audit_anchor_seq']+old_pins-len(retained),last,(n for n,h in retained))
