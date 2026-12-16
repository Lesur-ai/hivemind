"""Disposable acceleration of memory-effect checks. The audit owns all evidence."""

from contextvars import ContextVar
from dataclasses import dataclass, replace
from itertools import batched
import json
from uuid import UUID, uuid5

from .protocol import StoreError


@dataclass(frozen=True)
class Window:
    anchor: str
    seq: int
    digest: str
    pending: tuple[str, ...]
    recheck: tuple[str, ...]
    attempted_jobs: frozenset[str]
    malformed_attempt: bool
    operators: dict
    affected: dict[str, set[str]]


CURRENT = ContextVar('authority_effect_window', default=(None, None))


_PREPARED = ContextVar('authority_prepared_attempt', default=(None, None))


async def admit(store, append, *args):
    # Only the read may outlive cancellation. The producer registers its
    # attempt and executes the serialized admission in the original task.
    from .loader import offload_read
    from .repository import Repository
    if not isinstance(store, Repository):
        return append(*args)
    window = await offload_read(store, store._prepare_effects)
    token = _PREPARED.set((store, window))
    try:
        return append(*args)
    finally:
        _PREPARED.reset(token)


def prepared(store):
    owner, window = _PREPARED.get()
    return window if owner is store else None


def current(db):
    connection, window = CURRENT.get()
    return window if connection is db else None


def matches(db, window):
    anchor = db.execute('SELECT audit_anchor_digest FROM deployment WHERE singleton=1').fetchone()
    if not anchor or anchor[0] != window.anchor:
        return False
    if not window.seq:
        return True
    row = db.execute('SELECT hash FROM audit_events WHERE seq=?', (window.seq,)).fetchone()
    return row is not None and row[0] == window.digest


def refresh(store):
    """Advance only on a committed read snapshot, never on a writer connection.

    Rebuild after pruning. Keep refusals, ambiguous and malformed pairs for the
    original validator: a later uncertain event can invalidate a refusal.
    """
    from .audit import memory_target_space, matches_commit
    db = store._db
    old = store._effect_window
    # A decision can contradict an earlier commit in legacy/corrupt data.
    # Rebuild on these rare transitions, retaining the original key scope.
    if (old is None or not matches(db, old) or db.execute(
            "SELECT seq FROM audit_events WHERE seq>? AND action IN "
            "('short.settle_operator','mid.settle_operator') ORDER BY seq LIMIT 1", (old.seq,)).fetchone()):
        anchor = db.execute('SELECT audit_anchor_digest FROM deployment WHERE singleton=1').fetchone()[0]
        old = Window(anchor, 0, '', (), (), frozenset(), False, {}, {})
    tail = db.execute('SELECT seq, hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
    if not tail or tail[0] == old.seq:
        return old
    jobs, operators = set(), old.operators
    for row in db.execute("SELECT * FROM audit_events WHERE seq>? AND action IN "
                          "('short.settle_operator','mid.settle_operator')", (old.seq,)):
        if operators is old.operators:
            operators = operators.copy()
        try:
            original = json.loads(row['detail'])['settles_event_id']
            if not isinstance(original, str):
                raise ValueError
        except (TypeError, KeyError, ValueError):
            original = None  # Defer malformed evidence to the affected target.
        key = (row['action'], row['target_kind'], row['target_id'], original)
        operators[key] = (*operators.get(key, ()), dict(row))
    malformed = old.malformed_attempt
    pending = []
    exceptional = {}

    def candidates():
        for group in batched(old.recheck, 400):
            yield from db.execute('SELECT * FROM audit_events WHERE event_id IN (' +
                                  ','.join('?' for _ in group) + ')', group)
        after = old.seq
        while after < tail[0]:
            rows = db.execute("SELECT * FROM audit_events WHERE seq>? "
                              "AND action IN ('short.write','mid.write') "
                              "AND outcome IN ('attempted','uncertain') ORDER BY seq LIMIT 400", (after,)).fetchall()
            if not rows:
                break
            yield from rows
            after = rows[-1]['seq']

    for batch in batched(candidates(), 400):
        details, targets = [], []
        for row in batch:
            try:
                detail = json.loads(row['detail'])
                if not isinstance(detail, dict):
                    raise ValueError
            except (TypeError, ValueError):
                malformed |= row['outcome'] == 'attempted'
                detail = {}
            details.append(detail)
            target = detail.get('settles_event_id')
            targets.append(target if isinstance(target, str) else None)
        commits = {r['event_id']: r for r in db.execute(
            "SELECT * FROM audit_events WHERE event_id IN (" + ','.join('?' for _ in targets) + ')', tuple(targets))}
        for row, detail, target in zip(batch, details, targets):
            if row['outcome'] == 'attempted' and isinstance(detail.get('job_id'), str):
                jobs.add(detail['job_id'])
            commit = commits.get(target)
            try:
                key = (row['action'].split('.')[0] + '.settle_operator', row['target_kind'], row['target_id'])
                if (commit is not None and commit['seq'] > row['seq']
                        and str(UUID(target)) == target
                        and isinstance(detail.get('space_id'), str)
                        and detail['space_id'] == memory_target_space(row['target_id'])
                        and detail.get('object_key') == row['target_id']
                        and row['event_id'] == str(uuid5(UUID(target), row['outcome']))
                        and (*key, target) not in operators and (*key, None) not in operators
                        and matches_commit(row, detail, commit)):
                    continue
            except (TypeError, ValueError):
                pass  # The scoped validator handles malformed evidence.
            space = memory_target_space(row['target_id'])
            if space and space == detail.get('space_id') and detail.get('object_key') == row['target_id']:
                exceptional.setdefault(space, {})[row['event_id']] = target
            else:
                pending.append(row['event_id'])
    recheck = tuple(pending) + tuple(eid for ids in exceptional.values() for eid in ids)
    window = Window(old.anchor, tail[0], tail[1], (), recheck,
                    old.attempted_jobs | jobs if jobs else old.attempted_jobs, malformed, operators, {})
    # Exceptional outcomes are reversible. Prove them only for this exact
    # snapshot, and retain every source id for the next refresh.
    from .audit import _memory_audit_entries
    token = CURRENT.set((db, window))
    try:
        for space, ids in exceptional.items():
            for group in batched(ids, 400):
                try:
                    unresolved = _memory_audit_entries(db, None, space, '0001-01-01T00:00:00.000000Z',
                        outcomes=('attempted', 'uncertain'), unsettled_only=True, cursor=(window.seq, group))
                except StoreError as exc:
                    if str(exc) != 'audit':
                        raise
                    pending.extend(group)  # Fail in the original scope, not across tenants.
                else:
                    if unresolved:
                        pending.extend(group)
                        continue
                    # A new row can change an earlier settlement even when its
                    # payload is invalid. Track the validator's lookup keys.
                    for eid in group:
                        target = UUID(ids[eid])
                        window.affected.setdefault(ids[eid], set()).add(eid)
                        for suffix in ('attempted', 'uncertain', 'takeover', 'refused', 'deadline'):
                            window.affected.setdefault(str(uuid5(target, suffix)), set()).add(eid)
    finally:
        CURRENT.reset(token)
    window = replace(window, pending=tuple(pending))
    store._effect_window = window
    return window


def reconcile(db, window):
    if not matches(db, window):
        return None
    delta = db.execute('SELECT event_id, action FROM audit_events WHERE seq>? ORDER BY seq LIMIT 33',
                       (window.seq,)).fetchall()
    if len(delta) > 32:
        return None
    revisit = set()
    for row in delta:
        if row['action'] in ('mid.settle_operator', 'short.settle_operator'):
            return None
        revisit.update(window.affected.get(row['event_id'], ()))
    return replace(window, pending=window.pending + tuple(revisit)) if revisit else window


def has_attempt(tx, job_id):
    """Compaction must also remember successful effects."""
    window = current(tx.store._db)
    if window is not None:
        if window.malformed_attempt:
            raise StoreError('audit')
        if job_id in window.attempted_jobs:
            return True
        rows = tx.store._db.execute("SELECT detail FROM audit_events WHERE seq>? "
                                    "AND action IN ('short.write','mid.write') AND outcome='attempted'", (window.seq,))
        return any(json.loads(row['detail']).get('job_id') == job_id for row in rows)
    return any(json.loads(row['detail']).get('job_id') == job_id for row in tx.worker_attempts())
