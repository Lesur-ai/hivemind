"""Canonical schema-1 audit encoding, incremental append and full chain verification."""
import json
import re
from dataclasses import fields, replace
from itertools import batched
from contextvars import ContextVar
from hashlib import sha256
from types import MappingProxyType
from uuid import UUID, uuid5

from .claude import valid_merge_detail
from .effect_window import current
from .protocol import Audit, StoreError, canonical_utc

AUDIT_FENCE = ContextVar('authority_audit_fence', default=None)
_AUDIT_FIELDS = tuple(field.name for field in fields(Audit))


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return sha256(encode(value)).hexdigest()


def valid_receipt_detail(detail):
    if 'mesh_owner' in detail:
        value = detail['mesh_owner']
        try:
            if type(value) is not str or len(value.encode()) > 1536 or type(json.loads(value)) is not dict or encode(json.loads(value)).decode() != value:
                return False
        except (ValueError, TypeError):
            return False
    worker_fields = {'job_id', 'job_term', 'worker_id', 'worker_term'}
    if worker_fields & detail.keys():
        if (not worker_fields <= detail.keys()
                or any(type(detail[k]) is not str or not detail[k] or len(detail[k].encode('utf8')) > 128
                       for k in ('job_id', 'worker_id'))
                or any(type(detail[k]) is not int or detail[k] < 1 for k in ('job_term', 'worker_term'))):
            return False
    if 'attempt_id' in detail:
        try:
            if str(UUID(detail['attempt_id'])) != detail['attempt_id'] or UUID(detail['attempt_id']).version != 4:
                return False
        except (ValueError, TypeError, AttributeError):
            return False
    if 'space_incarnation' in detail and (detail['space_incarnation'] is None or not canonical_utc(detail['space_incarnation'])):
        return False
    for link in ('settles_event_id', 'supersedes_event_id'):
        if link not in detail:
            continue
        try:
            if str(UUID(detail[link])) != detail[link]:
                return False
        except (ValueError, TypeError, AttributeError):
            return False
    if 'content_bytes' in detail and (type(detail['content_bytes']) is not int or detail['content_bytes'] < 0):
        return False
    if 'effect' in detail and detail['effect'] not in ('put', 'delete'):
        return False
    for field in ('request_sha256', 'content_sha256'):
        if field in detail and (type(detail[field]) is not str or
                                not re.fullmatch(r'[0-9a-f]{64}', detail[field])):
            return False
    if 'object_key' in detail:
        key = detail['object_key']
        if (type(key) is not str or not key or len(key.encode('utf8')) > 1024
                or any(ord(char) < 32 or ord(char) == 127 for char in key)):
            return False
    if 'expected_prior_version' in detail:
        version = detail['expected_prior_version']
        if version is not None and (type(version) is not str or not version or len(version.encode('utf8')) > 1024
                or any(ord(char) < 32 or ord(char) == 127 for char in version)):
            return False
    return True


def receipt_audit_tail(db):
    row = db.execute('SELECT seq,event_id,at_utc FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
    deployment = db.execute('SELECT * FROM deployment WHERE singleton=1').fetchone()
    if deployment is None:
        raise StoreError('audit')
    anchor = deployment['audit_anchor_at_utc'] if 'audit_anchor_at_utc' in deployment.keys() else ''
    if type(anchor) is not str or anchor and not canonical_utc(anchor):
        raise StoreError('audit')
    if row is not None and (not canonical_utc(row['at_utc'])):
        raise StoreError('audit')
    if anchor and (row is None or anchor > row['at_utc']):
        return MappingProxyType({'seq': deployment['audit_anchor_seq'], 'event_id': None, 'at_utc': anchor})
    return MappingProxyType(dict(row)) if row is not None else None


def fence_audit_clock(db, at_utc):
    tail = receipt_audit_tail(db)
    return max(at_utc, tail['at_utc']) if tail is not None else at_utc


def append_memory_audit(store, audit, clock, *, fence=None):
    event = replace(audit, at_utc=clock())
    if fence is None:
        store.append_audit(event)
    else:
        store.append_audit(event, fence=fence)


RECEIPT_EVENT_HEADROOM = 512


def validated_pending_pair(db, original):
    """Require exact attempt/uncertain evidence before operator resolution."""
    if type(original) is not str or str(UUID(original)) != original:
        raise ValueError
    rows = [db.execute('SELECT * FROM audit_events WHERE event_id=?',
                       (str(uuid5(UUID(original), outcome)),)).fetchone()
            for outcome in ('attempted', 'uncertain')]
    details = []
    for row, outcome in zip(rows, ('attempted', 'uncertain')):
        if row is None:
            details.append(None)
            continue
        detail = json.loads(row['detail'])
        if (row['outcome'] != outcome or row['action'] not in ('short.write', 'mid.write')
                or row['target_kind'] != 'object' or type(detail) is not dict
                or detail.get('settles_event_id') != original or detail.get('object_key') != row['target_id']):
            raise ValueError
        if outcome == 'attempted':
            detail = {key: value for key, value in detail.items() if key not in ('core_instance_id', 'core_term')
                      and not (row['action'] == 'short.write' and detail.get('effect') == 'put' and key == 'effect')}
        details.append(detail)
    attempted, uncertain = rows
    if attempted is None and uncertain is None:
        raise ValueError
    if attempted is not None and uncertain is not None:
        fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action', 'target_kind', 'target_id')
        if (attempted['seq'] >= uncertain['seq'] or details[0] != details[1]
                or any(attempted[key] != uncertain[key] for key in fields)):
            raise ValueError
    return attempted, uncertain



LONG_DEADLINE_SECONDS = 30


def long_settleable_at(row):
    from datetime import datetime, timedelta
    return (datetime.fromisoformat(row['at_utc']) + timedelta(seconds=LONG_DEADLINE_SECONDS)).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def pending_long(db, original, action='long.commit'):
    if type(original) is not str or str(UUID(original)) != original:
        raise ValueError
    row = db.execute('SELECT * FROM audit_events WHERE event_id=?', (str(uuid5(UUID(original), 'attempted')),)).fetchone()
    if (action not in ('long.commit', 'backup.restore') or row is None or row['action'] != action
            or row['outcome'] != 'attempted' or row['target_kind'] != 'space'):
        raise ValueError
    detail = json.loads(row['detail'])
    if detail.get('settles_event_id') != original or detail.get('space_id') != row['target_id']:
        raise ValueError
    return row

def operator_settlement(db, pending, original):
    """Find a unique, later operator decision bound to an exact MID target."""
    if pending['action'] not in ('mid.write', 'short.write', 'long.commit', 'backup.restore'):
        return None
    matches = []
    key = (pending['action'].split('.')[0] + '.settle_operator', pending['target_kind'], pending['target_id'])
    window = current(db)
    rows = (window.operators.get((*key, original), ()) if window and (*key, None) not in window.operators
            and pending['action'] in ('short.write', 'mid.write')
            else db.execute("SELECT * FROM audit_events WHERE action=? AND target_kind=? AND target_id=?", key))
    for row in rows:
        try:
            detail = json.loads(row['detail'])
            if detail.get('settles_event_id') != original:
                continue
            if (set(detail) != ({'settles_event_id', 'reason', 'evidence_sha256'} if row['outcome'] == 'committed' else {'settles_event_id', 'reason'})
                    or (row['outcome'] == 'committed' and detail['evidence_sha256'] != json.loads(pending['detail']).get('content_sha256'))
                    or type(detail['reason']) is not str
                    or not detail['reason'] or row['outcome'] not in ('committed', 'refused')
                    or row['actor_kind'] != 'agent' or row['credential_kind'] != 'internal'
                    or pending['action'] in ('long.commit', 'backup.restore') and row['outcome'] != 'refused'
                    or row['seq'] <= pending['seq']):
                raise ValueError
            matches.append(row)
        except (TypeError, KeyError, AttributeError):
            raise ValueError from None
    if len(matches) > 1:
        raise ValueError
    if matches and pending['action'] in ('long.commit', 'backup.restore'):
        if pending_long(db, original, pending['action'])['event_id'] != pending['event_id']:
            raise ValueError
    elif matches:
        attempted, uncertain = validated_pending_pair(db, original)
        if pending['event_id'] not in {row['event_id'] for row in (attempted, uncertain) if row is not None}:
            raise ValueError
    return matches[0] if matches else None


def matches_commit(row, detail, settled):
    short_put = row['action'] == 'short.write' and row['outcome'] == 'attempted' and detail.get('effect') == 'put'
    return (settled['outcome'] == 'committed'
            and all(settled[field] == row[field] for field in ('actor_kind', 'actor_id', 'credential_kind',
                    'credential_id', 'action', 'target_kind', 'target_id'))
            and json.loads(settled['detail']) == {k: v for k, v in detail.items()
                if k not in ('core_instance_id', 'core_term', 'settles_event_id') and not (short_put and k == 'effect')})


def receipt_audit_count(db, actor_id, space_id, since, *, outcomes=None, incarnation=None, unsettled_only=False, target_id=None, indexed_target=False, job_id=None):
    window = current(db) if unsettled_only else None
    groups = batched(window.pending, 400) if window and window.pending else [()]
    entries = {}
    for group in groups:
        cursor = (window.seq, group) if window else None
        entries.update(_memory_audit_entries(db, actor_id, space_id, since, outcomes=outcomes,
                       incarnation=incarnation, unsettled_only=unsettled_only, target_id=target_id,
                       indexed_target=indexed_target, job_id=job_id, cursor=cursor))
    return len(entries), sum(entries.values())


def _memory_audit_entries(db, actor_id, space_id, since, *, outcomes, unsettled_only,
                          incarnation=None, target_id=None, indexed_target=False, job_id=None,
                          cursor=None):
    if (actor_id is not None and (type(actor_id) is not str or not actor_id)
            or space_id is not None and (type(space_id) is not str or not space_id)
            or actor_id is None and space_id is None or not canonical_utc(since)
            or outcomes is not None and (type(outcomes) is not tuple or not outcomes
                or any(x not in ('committed', 'attempted', 'uncertain') for x in outcomes))
            or incarnation is not None and not canonical_utc(incarnation)
            or target_id is not None and (type(target_id) is not str or not target_id or not unsettled_only)
            or type(indexed_target) is not bool or indexed_target and target_id is None
            or job_id is not None and (type(job_id) is not str or not job_id or not unsettled_only)
            or type(unsettled_only) is not bool
            or unsettled_only and (incarnation is not None or outcomes is None
                                   or any(x not in ('attempted', 'uncertain') for x in outcomes))):
        raise StoreError('input')
    selected = outcomes if outcomes is not None else ('committed', 'attempted', 'uncertain')
    time_filter = "(at_utc>=? OR outcome IN ('attempted','uncertain'))" if outcomes is None else 'at_utc>=?'
    source, prefix, prefix_args = 'audit_events', '', []
    if cursor is not None:
        after, pending = cursor
        # The tail advances past settled history. Revisit older unresolved rows
        # by primary key, never by scanning the past history of their targets.
        prefix = 'WITH live_candidates AS MATERIALIZED (SELECT * FROM audit_events WHERE seq>?'
        prefix_args = [after]
        if pending:
            prefix += ' UNION ALL SELECT * FROM audit_events WHERE event_id IN (' + ','.join('?' for _ in pending) + ') AND seq<=?'
            prefix_args.extend((*pending, after))
        prefix += ') '
        source = 'live_candidates'
    sql = (prefix + 'SELECT seq,event_id,actor_kind,actor_id,credential_kind,credential_id,action,target_kind,target_id,outcome,detail FROM '
           + source + ' WHERE ' + time_filter + ' AND '
           + ("action IN ('short.write','mid.write')" if unsettled_only else "action='short.write'")
           + ' AND outcome IN (' + ','.join('?' for _ in selected) + ')')
    args = [*prefix_args, since, *selected]
    if indexed_target:
        sql += " AND target_kind='object' AND target_id=?"
        args.append(target_id)
    elif space_id is not None:
        if unsettled_only:
            sql += " AND target_kind='object' AND ((target_id>=? AND target_id<?) OR (target_id>=? AND target_id<?))"
            args.extend((space_id + '/', space_id + '0', '_backups/' + space_id + '/', '_backups/' + space_id + '0'))
        else:
            sql += " AND target_kind='object' AND target_id>=? AND target_id<?"
            args.extend((space_id + '/', space_id + '0'))
    if actor_id is not None:
        sql += ' AND actor_id=?'
        args.append(actor_id)
    events = {}
    try:
        for row in db.execute(sql, tuple(args)):
            detail = json.loads(row['detail'])
            if type(detail) is not dict or type(detail.get('space_id')) is not str:
                raise ValueError
            if space_id is not None and detail['space_id'] != space_id:
                raise ValueError
            if job_id is not None and detail.get('job_id') != job_id:
                continue
            pending_receipt = outcomes is None and row['outcome'] in ('attempted', 'uncertain')
            short_registered = False
            if pending_receipt and 'request_sha256' not in detail:
                continue
            if unsettled_only or pending_receipt:
                if target_id is not None:
                    if detail.get('object_key') != row['target_id']:
                        raise ValueError
                    if row['target_id'] != target_id:
                        continue
                target = detail.get('settles_event_id')
                if (not valid_receipt_detail({'settles_event_id': target})
                        or row['event_id'] != str(uuid5(UUID(target), row['outcome']))):
                    raise ValueError
                operator = operator_settlement(db, row, target)
                if operator is not None:
                    if db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (target,)).fetchone() is not None:
                        raise ValueError
                    continue
                short_registered = row['action'] == 'short.write' and row['outcome'] == 'attempted' and detail.get('effect') == 'put'
                comparable_detail = {k: v for k, v in detail.items() if k not in ('core_instance_id', 'core_term')
                                     and not (short_registered and k == 'effect')}
                settled = db.execute('SELECT actor_kind,actor_id,credential_kind,credential_id,action,target_kind,target_id,outcome,detail FROM audit_events WHERE event_id=?', (target,)).fetchone()
                if settled is not None:
                    if not matches_commit(row, detail, settled):
                        raise ValueError
                    continue
                takeover_id = str(uuid5(UUID(target), 'takeover'))
                takeover = db.execute('SELECT actor_kind,actor_id,credential_kind,credential_id,action,target_kind,target_id,outcome,detail FROM audit_events WHERE event_id=?', (takeover_id,)).fetchone()
                if takeover is not None:
                    if (not {'job_id', 'job_term', 'worker_id', 'worker_term'} <= detail.keys()
                            or takeover['outcome'] != 'refused'
                            or any(takeover[field] != row[field] for field in ('actor_kind', 'actor_id', 'credential_kind',
                                                                               'credential_id', 'action', 'target_kind', 'target_id'))
                            or json.loads(takeover['detail']) != detail | {'reason': 'takeover'}):
                        raise ValueError
                    continue
                if row['outcome'] == 'attempted':
                    uncertain_id = str(uuid5(UUID(target), 'uncertain'))
                    uncertain = db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (uncertain_id,)).fetchone()
                    refused_id = str(uuid5(UUID(target), 'refused'))
                    refused = db.execute('SELECT actor_kind,actor_id,credential_kind,credential_id,action,target_kind,target_id,outcome,detail FROM audit_events WHERE event_id=?', (refused_id,)).fetchone()
                    if refused is None and row['action'] == 'short.write':
                        deadline_id = str(uuid5(UUID(target), 'deadline'))
                        refused = db.execute('SELECT actor_kind,actor_id,credential_kind,credential_id,action,target_kind,target_id,outcome,detail FROM audit_events WHERE event_id=?', (deadline_id,)).fetchone()
                    if refused is not None and uncertain is None and (row['action'] != 'short.write' or short_registered):
                        refusal_detail = json.loads(refused['detail'])
                        if row['action'] == 'short.write' and refusal_detail.get('reason') in ('not_admitted', 'deadline'):
                            refusal_detail.pop('reason')
                        if (refused['outcome'] != 'refused'
                                or any(refused[field] != row[field] for field in ('actor_kind', 'actor_id', 'credential_kind',
                                                                                 'credential_id', 'action', 'target_kind', 'target_id'))
                                or refusal_detail != comparable_detail):
                            raise ValueError
                        continue
                if unsettled_only:
                    events[(row['actor_id'], detail['space_id'], target)] = 0
                    continue
            if 'request_sha256' not in detail:
                continue  # Ordinary SHORT notes are not receipt reservations.
            if incarnation is not None:
                if not valid_receipt_detail({'space_incarnation': detail.get('space_incarnation')}):
                    raise ValueError
                if detail['space_incarnation'] != incarnation:
                    continue
            if (type(detail.get('space_id')) is not str or type(detail.get('content_bytes')) is not int
                    or detail['content_bytes'] < 0 or not re.fullmatch('[0-9a-f]{64}', detail['request_sha256'])):
                raise ValueError
            key = (row['actor_id'], detail['space_id'], target if pending_receipt else row['event_id'])
            base_detail = {k: v for k, v in detail.items() if k not in ('settles_event_id', 'core_instance_id', 'core_term') and not (short_registered and k == 'effect')}
            size = len(encode(base_detail)) + RECEIPT_EVENT_HEADROOM
            events[key] = max(events.get(key, 0), size)
    except (ValueError, TypeError, KeyError, AttributeError):
        raise StoreError('audit') from None
    return events


def check_memory_target_reservation(db, audit, space_id):
    """Exclude an unsettled effect on this key in the attempted row's transaction."""
    if db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (audit.event_id,)).fetchone() is not None:
        return  # The append reports a duplicate ID; its caller must match the evidence.
    if receipt_audit_count(db, None, space_id, '1970-01-01T00:00:00.000000Z',
                           outcomes=('attempted', 'uncertain'), unsettled_only=True,
                           target_id=audit.target_id, indexed_target=True)[0]:
        raise StoreError('write_pending')


def validate_audit(audit):
    if type(audit) is not Audit:
        raise StoreError('input')
    # Flat string fields: the same mapping as dataclasses.asdict, without its deep copy (#3433).
    row = {field: getattr(audit, field) for field in _AUDIT_FIELDS}
    try:
        detail = json.loads(audit.detail)
        mesh = (audit.action.startswith('mesh.') and audit.target_kind == 'space'
                and type(detail) is dict and detail.get('space_id') == audit.target_id)
        if (any(type(v) is not str for v in row.values()) or str(UUID(audit.event_id)) != audit.event_id
                or not canonical_utc(audit.at_utc)
                or audit.actor_kind not in ('user', 'agent', 'system') or type(detail) is not dict
                or audit.detail != encode(detail).decode() or len(audit.detail.encode()) > 2048
                or any(type(v) not in (str, int, bool) and not (k == 'expected_prior_version' and v is None) for k, v in detail.items())
                or not valid_receipt_detail(detail)
                or not valid_merge_detail(audit, detail)  # #2747
                or set(detail) - {'space_id', 'object_key', 'content_sha256', 'request_sha256', 'content_bytes', 'space_incarnation', 'expected_prior_version', 'effect', 'object_digest', 'image_digest', 'imported_operator', 'dropped_space_references', 'revision', 'reason', 'mode', 'evidence_sha256', 'core_instance_id', 'core_term', 'count', 'settles_event_id', 'supersedes_event_id', 'mesh_owner', 'from_version', 'to_version', 'operation_id', 'ungranted_spaces_count', 'ungranted_spaces_digest', 'attempt_id', 'job_id', 'job_term', 'worker_id', 'worker_term', 'actions', 'worker_digest', 'operation', 'binding_id', 'preimage_id', 'capture_sha256', 'dcr_op', 'client_id', 'into_user_id'}
                or bool(set(detail) & {'actions', 'worker_digest', 'operation', 'binding_id', 'preimage_id', 'capture_sha256'}) and audit.action != 'long.commit'
                or bool(set(detail) & {'object_key', 'content_sha256', 'content_bytes'}) and audit.action not in ('short.write', 'mid.write')
                or bool(set(detail) & {'request_sha256', 'space_incarnation'}) and audit.action not in ('short.write', 'mid.write') and not mesh
                or bool(set(detail) & {'mesh_owner', 'supersedes_event_id'}) and not mesh
                or 'evidence_sha256' in detail and (audit.action not in ('mid.settle_operator', 'short.settle_operator')
                        or audit.outcome != 'committed' or type(detail['evidence_sha256']) is not str
                        or not re.fullmatch('[a-f0-9]{64}', detail['evidence_sha256']))
                or bool(set(detail) & {'core_instance_id', 'core_term'}) and (
                    not (audit.action in ('short.write', 'mid.write', 'backup.restore') and audit.outcome == 'attempted'
                         or audit.action == 'maintenance.drain' and audit.outcome == 'success')
                    or type(detail.get('core_instance_id')) is not str or type(detail.get('core_term')) is not int
                    or detail['core_term'] < 1 or str(UUID(detail['core_instance_id'])) != detail['core_instance_id']
                    or UUID(detail['core_instance_id']).version != 4)
                or 'mode' in detail and (audit.action not in ('maintenance.pause', 'maintenance.resume')
                                         or detail['mode'] not in ('background', 'all', 'cutover'))
                or any(k in detail and (type(detail[k]) is not str or not re.fullmatch('[a-f0-9]{64}', detail[k])) for k in ('content_sha256', 'request_sha256'))
                or 'content_bytes' in detail and (type(detail['content_bytes']) is not int or detail['content_bytes'] < 0)
                or 'space_incarnation' in detail and (type(detail['space_incarnation']) is not str or not canonical_utc(detail['space_incarnation']))
                or 'object_key' in detail and (type(detail['object_key']) is not str or not detail['object_key'] or any(ord(c) < 32 for c in detail['object_key']))
                or 'expected_prior_version' in detail and audit.action != 'mid.write'
                or 'effect' in detail and audit.action != 'mid.write' and not (audit.action == 'short.write' and audit.outcome == 'attempted' and detail['effect'] == 'put')
                or 'effect' in detail and detail['effect'] not in ('put', 'delete')
                or 'expected_prior_version' in detail and detail['expected_prior_version'] is not None and (type(detail['expected_prior_version']) is not str or not detail['expected_prior_version'] or len(detail['expected_prior_version'].encode()) > 1024 or any(ord(c) < 32 for c in detail['expected_prior_version']))
                or 'dropped_space_references' in detail and (audit.action != 'import_v2' or type(detail['dropped_space_references']) is not int or detail['dropped_space_references'] < 0)
                or ('ungranted_spaces_count' in detail or 'ungranted_spaces_digest' in detail) and
                   (audit.action != 'authority.auth_mode' or type(detail.get('ungranted_spaces_count')) is not int
                    or detail['ungranted_spaces_count'] < 0 or type(detail.get('ungranted_spaces_digest')) is not str
                    or not re.fullmatch('[a-f0-9]{64}', detail['ungranted_spaces_digest']))
                # #2655: the hosted DCR profile operation, and the client it names, only on its own audit action.
                or ('dcr_op' in detail or 'client_id' in detail) and (
                    audit.action != 'oauth_dcr_profile_set' or detail.get('dcr_op') not in ('add', 'remove', 'off', 'import')
                    or ('client_id' in detail) != (detail['dcr_op'] in ('add', 'remove'))
                    or 'client_id' in detail and (type(detail['client_id']) is not str
                                                  or str(UUID(detail['client_id'])) != detail['client_id']))):
            raise ValueError
    except (ValueError, TypeError, AttributeError) as exc:
        raise StoreError('input') from exc
    return row


def memory_target_space(target):
    if type(target) is not str or '/' not in target:
        return None
    if target.startswith('_backups/'):
        parts = target.split('/')
        return parts[1] if len(parts) >= 4 and all(part not in ('', '.', '..') for part in parts) else None
    return target.partition('/')[0]


LONG_COMMIT_DETAIL = {'space_id', 'attempt_id', 'revision', 'actions', 'worker_digest'}
LONG_SESSION_DETAIL = (LONG_COMMIT_DETAIL - {'revision'}) | {'operation', 'binding_id'}
LONG_CAPTURE_DETAIL = (LONG_COMMIT_DETAIL - {'revision'}) | {'preimage_id', 'capture_sha256'}


def validate_long_commit(db, audit):
    """#1777: a Graph commit ticket names one space, its attempt, the agent's credential and worker."""
    detail = json.loads(audit.detail)
    if audit.outcome in ('committed', 'refused'):
        original = audit.event_id if audit.outcome == 'committed' else detail.get('settles_event_id')
        try:
            pending = pending_long(db, original)
        except (ValueError, TypeError, KeyError):
            pending = None
        if pending is not None and operator_settlement(db, pending, original) is not None:
            raise StoreError('constraint')
    keys = set(detail) - {'settles_event_id'}
    actions = detail.get('actions')
    session = (audit.actor_kind, audit.credential_kind) == ('user', 'session')
    capture = (audit.actor_kind, audit.credential_kind) == ('system', 'system')
    if (keys != (LONG_CAPTURE_DETAIL if capture else LONG_SESSION_DETAIL if session else LONG_COMMIT_DETAIL) or (audit.outcome == 'committed') == ('settles_event_id' in detail)
            or audit.outcome not in ('attempted', 'committed', 'refused')
            or audit.target_kind != 'space'
            or not (session or capture) and (audit.actor_kind, audit.credential_kind) != ('agent', 'credential')
            or audit.target_id != detail['space_id'] or not detail['space_id'] or 'attempt_id' not in detail
            or not (session or capture) and (type(detail['revision']) is not int or detail['revision'] < 0)
            or type(actions) is not str or actions.split(',') != sorted(set(actions.split(',')))
            or not set(actions.split(',')) <= {'read', 'write', 'manage'}
            or type(detail['worker_digest']) is not str or not re.fullmatch('[0-9a-f]{64}', detail['worker_digest'])):
        raise StoreError('input')
    if capture:
        deployment = db.execute('SELECT deployment_id FROM deployment WHERE singleton=1').fetchone()
        space = db.execute('SELECT space_id FROM spaces WHERE space_id=?', (audit.target_id,)).fetchone()
        if (deployment is None or space is None or audit.actor_id != deployment['deployment_id']
                or audit.credential_id != deployment['deployment_id'] or actions != 'read,write'
                or type(detail['preimage_id']) is not str
                or not re.fullmatch(re.escape(audit.target_id) + r'/\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-[a-f0-9]{32}', detail['preimage_id'])
                or type(detail['capture_sha256']) is not str or not re.fullmatch('[a-f0-9]{64}', detail['capture_sha256'])):
            raise StoreError('input')
    elif session:
        # The closed operation binding remains readable for settlement after logout.
        operations = {'long_push': 'write', 'long_ingest_async': 'write',
                      'long_ingest_cancel': 'write', 'long_reindex': 'manage',
                      'operator_archive_rebuild': 'manage', 'long_archive_reindex': 'manage', 'long_ontology_set': 'manage',
                      'long_archive_ontology_set': 'manage'}
        row = db.execute('SELECT user_id,tenant_id,connection_id FROM browser_sessions WHERE session_id=?',
                         (audit.credential_id,)).fetchone()
        space = db.execute('SELECT tenant_id FROM spaces WHERE space_id=?', (audit.target_id,)).fetchone()
        if (row is None or space is None or row['user_id'] != audit.actor_id
                or row['tenant_id'] != space['tenant_id'] or detail['binding_id'] != (row['connection_id'] or '')
                or detail['operation'] not in operations
                or actions not in ('read,write', 'manage,read,write')
                or operations[detail['operation']] == 'manage' and actions != 'manage,read,write'):
            raise StoreError('input')
    else:
        credential = db.execute('SELECT principal_id FROM credentials WHERE credential_id=?', (audit.credential_id,)).fetchone()
        if credential is None or credential['principal_id'] != audit.actor_id:
            raise StoreError('input')


_SYSTEM_SPACE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}')
_SYSTEM_PREIMAGE = r'\d{4}-\d{2}-\d{2}T\d{2}-\d{2}-\d{2}-[a-f0-9]{32}'


def system_memory_target(space, target):
    """The closed target families of a `system` MID write, by producer.

    The compaction policy (#2287): a Markdown bank file, a copy into its
    retained preimage `_backups/<space>/<stamp>-<32 hex>/…` and one pending
    archive capture. The LONG capture metadata of `put_metadata` (#2337): the
    graph pin `<space>/_meta.json` and the archive binding
    `<space>/_mid_archive_bindings/mid_<40 hex>.json`. The store cannot tell
    the two producers apart; the application confines the policy to its own
    three families (`auth_maintenance.maintenance_scope`, purpose `compact`).
    """
    if type(space) is not str or not _SYSTEM_SPACE.fullmatch(space) or type(target) is not str:
        return False
    if target.startswith('_backups/'):
        match = re.fullmatch('_backups/' + space + '/' + _SYSTEM_PREIMAGE + '/(.+)', target)
        return match is not None and all(part not in ('', '.', '..') for part in match[1].split('/'))
    if not target.startswith(space + '/'):
        return False
    relative = target[len(space) + 1:]
    return (relative == '_meta.json'
            or re.fullmatch(r'_mid_archive_bindings/mid_[0-9a-f]{40}\.json', relative) is not None
            or re.fullmatch('_mid_archive_pending/' + _SYSTEM_PREIMAGE + r'\.json', relative) is not None
            or relative.startswith('bank/') and relative.endswith('.md')
            and all(part and not part.startswith('.') for part in relative.split('/')))


_SYSTEM_JOURNAL = re.compile(r'journal/(?:[a-f0-9]{64}\.(?:prepare|result|partial)\.json|pending/[a-f0-9]{64}\.json'
                             r'|recent/[0-9]{20}-[a-f0-9]{64}\.json)')
_SYSTEM_TRASH = re.compile(r'trash/[0-9]{8}T[0-9]{6}-[a-f0-9]{64}\.json')
_SYSTEM_NOTE = re.compile(r'live/[^/.][^/]*\.md')


def system_consolidation_target(space, target, effect):
    """The closed key families of the instance policy's automatic consolidation (#3721).

    The same keys `auth_maintenance.maintenance_scope` admits for purpose `consolidate`: a bank
    Markdown file (written or cleaned up), the synthesis, the space metadata, the automatic control
    object, the consolidation journal (created once; only a pending marker retires), a trash entry,
    and the deletion of a consumed SHORT note.
    """
    if type(space) is not str or not _SYSTEM_SPACE.fullmatch(space) or type(target) is not str:
        return False
    if not target.startswith(space + '/') or effect not in ('put', 'delete'):
        return False
    relative = target[len(space) + 1:]
    if relative.startswith('bank/') and relative.endswith('.md'):
        return all(part and not part.startswith('.') for part in relative.split('/'))
    if relative in ('_synthesis.md', '_meta.json', '_auto_consolidation.json'):
        return effect == 'put'
    if _SYSTEM_JOURNAL.fullmatch(relative):
        return effect == 'put' or relative.startswith('journal/pending/')
    if _SYSTEM_TRASH.fullmatch(relative):
        return True
    return _SYSTEM_NOTE.fullmatch(relative) is not None and effect == 'delete'


def system_trash_target(space, target):
    """The only `system` MID delete: one SHORT trash entry, by the retention pass (#3759).

    ``<space>/trash/<YYYYMMDDTHHMMSS>-<64 hex>.json``; the application also
    confines it (`auth_maintenance.maintenance_scope`, purpose `trash-retention`).
    """
    return (type(space) is str and _SYSTEM_SPACE.fullmatch(space) is not None and type(target) is str
            and re.fullmatch(re.escape(space) + r'/trash/[0-9]{8}T[0-9]{6}-[a-f0-9]{64}\.json', target) is not None)


def validate_memory_audit(db, audit):
    if audit.action == 'backup.restore':
        detail = json.loads(audit.detail)
        if audit.outcome == 'refused' and set(detail) == {'reason'}:
            return  # An unadmitted browser/lifecycle refusal settles no effect.
        if audit.outcome == 'attempted':
            from .core_lease import check_in_transaction
            check_in_transaction(db, detail['core_instance_id'], detail['core_term'], audit.at_utc)
        else:
            original = audit.event_id if audit.outcome == 'committed' else detail['settles_event_id']
            pending = pending_long(db, original, 'backup.restore')
            if operator_settlement(db, pending, original) is not None:
                raise StoreError('constraint')
        return
    if audit.action == 'long.commit':
        return validate_long_commit(db, audit)
    if audit.action not in ('short.write', 'mid.write'):
        return
    detail = json.loads(audit.detail)
    if 'core_instance_id' in detail:
        from .core_lease import check_in_transaction
        check_in_transaction(db, detail['core_instance_id'], detail['core_term'], audit.at_utc)
    if audit.action in ('mid.write', 'short.write'):
        original = detail.get('settles_event_id', audit.event_id)
        try:
            attempt = db.execute('SELECT * FROM audit_events WHERE event_id=?',
                                 (str(uuid5(UUID(original), 'attempted')),)).fetchone()
            if attempt is not None and operator_settlement(db, attempt, original) is not None:
                raise StoreError('constraint')
        except (ValueError, TypeError, AttributeError):
            raise StoreError('input') from None
    worker_fields = ('job_id', 'job_term', 'worker_id', 'worker_term')
    fence = AUDIT_FENCE.get()
    if any(k in detail for k in worker_fields):
        if not (type(fence) is tuple and (len(fence) == 4 and
                tuple(detail.get(k) for k in worker_fields) == fence or
                len(fence) == 3 and fence[0] == 'takeover')):
            raise StoreError('input')
    elif detail.get('reason') == 'takeover':
        raise StoreError('input')
    if detail.get('reason') == 'takeover' and not (type(fence) is tuple and len(fence) == 3 and fence[0] == 'takeover'):
        raise StoreError('input')
    if (audit.target_kind != 'object' or not detail.get('space_id') or detail.get('object_key') != audit.target_id
            or detail.get('space_id') != memory_target_space(audit.target_id)
            or audit.target_id.startswith('_backups/') and audit.action != 'mid.write'):
        raise StoreError('input')
    if audit.action == 'short.write' and (audit.actor_kind, audit.credential_kind) != ('agent', 'credential'):
        raise StoreError('input')
    if audit.actor_kind == 'system':
        # #2287, #2337: only the deployment writes as `system`: puts to the closed target families
        # of system_memory_target, and (#3721) the instance policy's automatic consolidation keys.
        # A consolidation deletion is admitted only inside a store-fenced job (the append's fence
        # names a running, leased job; the deployment worker adds its own term, whose four fields
        # the check above binds to the effect), or its takeover settlement. #3759: the retention
        # pass deletes one SHORT trash entry.
        deployment = db.execute('SELECT deployment_id FROM deployment WHERE singleton=1').fetchone()
        effect = detail.get('effect')
        if (audit.credential_kind != 'system' or deployment is None
                or audit.actor_id != deployment['deployment_id'] or audit.credential_id != audit.actor_id
                or not (effect == 'put' and system_memory_target(detail['space_id'], audit.target_id)
                        or effect == 'delete' and system_trash_target(detail['space_id'], audit.target_id)
                        or system_consolidation_target(detail['space_id'], audit.target_id, effect)
                        and (effect == 'put' or type(fence) is tuple))):
            raise StoreError('input')
    if audit.actor_kind == 'agent':
        if audit.credential_kind != 'credential':
            raise StoreError('input')
        credential = db.execute('SELECT principal_id FROM credentials WHERE credential_id=?', (audit.credential_id,)).fetchone()
        if credential is None or credential['principal_id'] != audit.actor_id:
            raise StoreError('input')


def settlement_after_quarantine(at, paused_at):
    """A lower bound only; elapsed time is not proof that an effect failed."""
    from datetime import datetime, timedelta
    try:
        return datetime.fromisoformat(at) >= datetime.fromisoformat(paused_at) + timedelta(seconds=40)
    except (ValueError, TypeError):
        return False


def validate_operator_settlement(db, audit):
    if audit.action not in ('mid.settle_operator', 'short.settle_operator', 'long.settle_operator', 'backup.settle_operator'):
        return
    try:
        detail = json.loads(audit.detail)
        original = detail['settles_event_id']
        if (set(detail) != ({'settles_event_id', 'reason', 'evidence_sha256'} if audit.outcome == 'committed' else {'settles_event_id', 'reason'})
                or str(UUID(original)) != original
                or type(detail['reason']) is not str or not detail['reason'] or len(detail['reason']) > 256
                or any(ord(c) < 32 or ord(c) == 127 for c in detail['reason'])
                or audit.outcome not in ('committed', 'refused') or audit.actor_kind != 'agent'
                or audit.credential_kind != 'internal' or audit.target_kind != ('space' if audit.action in ('long.settle_operator', 'backup.settle_operator') else 'object')):
            raise ValueError
        credential = db.execute("SELECT c.tenant_id FROM credentials c JOIN agents a ON a.agent_id=c.principal_id "
            "JOIN tenants t ON t.tenant_id=c.tenant_id JOIN agent_operator_grants g ON g.agent_id=a.agent_id "
            "WHERE c.credential_id=? AND c.principal_id=? AND c.kind='internal' AND c.revoked_at IS NULL "
            "AND (c.not_after IS NULL OR c.not_after>?) AND a.kind='system' AND a.status='active' "
            "AND t.status='active' AND g.origin IN ('install','import_1_6') AND g.revoked_at IS NULL",
            (audit.credential_id, audit.actor_id, audit.at_utc)).fetchone()
        if credential is None:
            raise ValueError
        if audit.action in ('long.settle_operator', 'backup.settle_operator'):
            pending = pending_long(db, original, 'backup.restore' if audit.action == 'backup.settle_operator' else 'long.commit')
            space = pending['target_id']
            if (audit.outcome != 'refused' or audit.target_id != space
                    or audit.action == 'long.settle_operator' and audit.at_utc < long_settleable_at(pending)
                    or not db.execute('SELECT 1 FROM spaces WHERE tenant_id=? AND space_id=?', (credential['tenant_id'], space)).fetchone()
                    or not db.execute("SELECT 1 FROM space_maintenance WHERE tenant_id=? AND space_id=? UNION ALL SELECT 1 FROM tenant_maintenance WHERE tenant_id=?", (credential['tenant_id'], space, credential['tenant_id'])).fetchone()
                    or db.execute('SELECT 1 FROM audit_events WHERE event_id IN (?,?)', (original, str(uuid5(UUID(original), 'refused')))).fetchone()
                    or operator_settlement(db, pending, original) is not None):
                raise ValueError
            if audit.action == 'backup.settle_operator':
                from .core_lease import refusal_fenced, _row
                lease = _row(db)
                source = json.loads(pending['detail'])
                if (lease is None or source.get('core_term', lease['term']) >= lease['term']
                        or not refusal_fenced(db, pending, credential['tenant_id'], None, audit.at_utc)):
                    raise ValueError
            return
        attempted, uncertain = validated_pending_pair(db, original)
        pending = uncertain or attempted
        if pending is None or pending['action'] != audit.action.split('.')[0] + '.write' or pending['target_id'] != audit.target_id:
            raise ValueError
        source = json.loads(pending['detail'])
        if (source.get('settles_event_id') != original or source.get('object_key') != audit.target_id
                or audit.outcome == 'committed' and (source.get('effect') == 'delete'
                    or source.get('content_sha256') != detail.get('evidence_sha256'))):
            raise ValueError
        space = source['space_id']
        exists = db.execute("SELECT 1 FROM spaces WHERE tenant_id=? AND space_id=?", (credential['tenant_id'], space)).fetchone()
        pause = db.execute("SELECT paused_at FROM space_maintenance WHERE tenant_id=? AND space_id=? AND mode IN ('all','cutover') "
                           "UNION ALL SELECT paused_at FROM tenant_maintenance WHERE tenant_id=? AND mode IN ('all','cutover')",
                           (credential['tenant_id'], space, credential['tenant_id'])).fetchone()
        if (not exists or not pause or db.execute('SELECT 1 FROM audit_events WHERE event_id IN (?,?)',
                (original, str(uuid5(UUID(original), 'takeover')))).fetchone() or operator_settlement(db, pending, original) is not None):
            raise ValueError
        from .core_lease import pending_effect_released, refusal_fenced
        active = db.execute("SELECT operation_id,paused_seq FROM space_maintenance WHERE tenant_id=? AND space_id=? AND mode IN ('all','cutover') "
                            "UNION ALL SELECT operation_id,paused_seq FROM tenant_maintenance WHERE tenant_id=? AND mode IN ('all','cutover')",
                            (credential['tenant_id'], space, credential['tenant_id'])).fetchall()
        if audit.outcome == 'refused':
            if attempted is None or not active or not all(refusal_fenced(db, attempted, credential['tenant_id'], row, audit.at_utc) for row in active):
                raise ValueError
        elif not pending_effect_released(db, attempted, uncertain, credential['tenant_id'], audit.at_utc, pauses=active):
            raise ValueError  # #1826: equal bytes alone never release a pending effect.
        if uncertain is None and db.execute('SELECT 1 FROM audit_events WHERE event_id=?',
                (str(uuid5(UUID(original), 'refused')),)).fetchone():
            raise ValueError
    except (ValueError, TypeError, KeyError, AttributeError):
        raise StoreError('constraint') from None


def validate_core_drain(db, audit):
    if audit.action != 'maintenance.drain':
        return
    try:
        from .core_lease import check_in_transaction
        detail = json.loads(audit.detail)
        if (set(detail) != {'operation_id', 'core_instance_id', 'core_term'}
                or audit.actor_kind != 'agent' or audit.credential_kind != 'internal'
                or audit.target_kind != 'tenant' or audit.outcome != 'success'):
            raise ValueError
        credential = db.execute("SELECT 1 FROM credentials c JOIN agents a ON a.agent_id=c.principal_id "
            "JOIN tenants t ON t.tenant_id=c.tenant_id JOIN agent_operator_grants g ON g.agent_id=a.agent_id "
            "WHERE c.credential_id=? AND c.principal_id=? AND c.tenant_id=? AND c.kind='internal' "
            "AND c.revoked_at IS NULL AND (c.not_after IS NULL OR c.not_after>?) "
            "AND a.kind='system' AND a.status='active' AND t.status='active' "
            "AND g.origin IN ('install','import_1_6') AND g.revoked_at IS NULL",
            (audit.credential_id, audit.actor_id, audit.target_id, audit.at_utc)).fetchone()
        pauses = db.execute("SELECT mode FROM space_maintenance WHERE tenant_id=? AND operation_id=? "
            "UNION ALL SELECT mode FROM tenant_maintenance WHERE tenant_id=? AND operation_id=?",
            (audit.target_id, detail['operation_id'], audit.target_id, detail['operation_id'])).fetchall()
        if not credential or not pauses or any(row['mode'] not in ('all', 'cutover') for row in pauses):
            raise ValueError
        check_in_transaction(db, detail['core_instance_id'], detail['core_term'], audit.at_utc)
    except (ValueError, TypeError, KeyError, AttributeError, StoreError):
        raise StoreError('constraint') from None


class AuditOperations:
    def _append(self, audit, before_version, after_version):
        row = validate_audit(audit)
        validate_memory_audit(self._db, audit)
        validate_operator_settlement(self._db, audit)
        validate_core_drain(self._db, audit)
        row['at_utc'] = fence_audit_clock(self._db, audit.at_utc)
        if self._db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (audit.event_id,)).fetchone():
            raise StoreError('conflict')
        rows = [[t, list(k), old, digest(self._row(t, k))] for (t, k), old in sorted(self._pending.items(), key=lambda item: encode(item[0])) if t not in ('jobs', 'worker_lease')]
        changes = dict(before_version=before_version, after_version=after_version, rows=rows)
        before = digest([before_version, [[t, k, old] for t, k, old, new in rows]])
        after = digest([after_version, [[t, k, new] for t, k, old, new in rows]])
        previous = self._head()
        values = [previous['seq'] + 1 if previous else 1, *row.values(), encode(changes).decode(), before, after,
                  previous['hash'] if previous else self._deployment_id]
        self._db.execute('INSERT INTO audit_events VALUES (' + ','.join('?' for _ in range(17)) + ')',
                         (*values, sha256(encode(values)).hexdigest()))

    def _head(self):
        head = self._db.execute('SELECT seq,hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
        row = self._db.execute('SELECT audit_anchor_seq,audit_anchor_hash FROM deployment WHERE singleton=1').fetchone()
        if (row is None or type(row[0]) is not int or row[0] < 0
                or (row[0] == 0 and row[1] != '') or (row[0] and not re.fullmatch('[a-f0-9]{64}',row[1]))
                or head is not None and head['seq'] == row[0] and head['hash'] != row[1]):
            raise StoreError('audit')
        return {'seq':row[0],'hash':row[1]} if row[0] and (head is None or head['seq'] < row[0]) else head

    def _audit_tip(self):
        """Under the caller's transaction, bind the deployment and schema to the last event or prune anchor."""
        head = self._head()
        return self.store_version, head['hash'] if head else self._deployment_id

    def _checkpoint_metadata(self):
        row = self._db.execute('SELECT '+','.join(ANCHOR_COLUMNS)+' FROM deployment WHERE singleton=1').fetchone()
        if row is None:
            raise StoreError('audit')
        return dict(row)

    def _anchor(self):
        record = self._checkpoint_metadata()
        if record == EMPTY_ANCHOR:
            return self._deployment_id,0,0,{}
        try:
            seq, version = record['audit_anchor_seq'],record['audit_anchor_version']
            rows = json.loads(record['audit_anchor_rows'])
            pins = json.loads(record['audit_anchor_pins'])
            if (type(seq) is not int or seq < 1 or type(version) is not int or version < 0
                    or type(rows) is not list or encode(rows).decode() != record['audit_anchor_rows']
                    or rows != sorted(rows,key=lambda r:encode(r[:2]))
                    or len({(t,tuple(k)) for t,k,h in rows}) != len(rows)
                    or not re.fullmatch('[a-f0-9]{64}',record['audit_anchor_hash'])
                    or not canonical_utc(record['audit_anchor_at_utc']) or not record['audit_anchor_at_utc']
                    or type(pins) is not list or encode(pins).decode() != record['audit_anchor_pins']
                    or pins != sorted(pins) or len({p[0] for p in pins}) != len(pins)
                    or any(type(n) is not int or not 1 <= n <= seq or not re.fullmatch('[a-f0-9]{64}',h) for n,h in pins)
                    or digest([self._deployment_id,1,seq,record['audit_anchor_hash'],version,rows,pins,record['audit_anchor_at_utc']]) != record['audit_anchor_digest']):
                raise ValueError
            return record['audit_anchor_hash'],version,seq,self._projection(rows)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise StoreError('audit') from None

    def _projection(self, rows):
        """Validate an encoded row-hash projection; raise ValueError on any defect."""
        try:
            if (type(rows) is not list or rows != sorted(rows, key=lambda r: encode(r[:2]))
                    or len({(t, tuple(k)) for t, k, h in rows}) != len(rows)):
                raise ValueError
            expected = {}
            for t,k,h in rows:
                if (type(t) is not str or type(k) is not list or type(h) is not str
                        or (t in ('_default_tenant', '_auth_mode', '_instance_id') and k != [1]) or (t not in ('_default_tenant', '_auth_mode', '_instance_id') and
                        (t not in self._columns or len(k) != len(self._keys[t])
                         or any(type(v) is not self._columns[t][f] for f,v in zip(self._keys[t],k))))
                        or not re.fullmatch('[a-f0-9]{64}',h)):
                    raise ValueError
                expected[t,tuple(k)] = h
            return expected
        except (TypeError, KeyError, IndexError, AttributeError):
            raise ValueError from None

    def _verify_current(self, *, full=False):
        return self._verify_state(full=full)[0]

    def _verify_state(self, *, full=False):
        """Verify the store; return the chain state at its tail.

        The replay starts at the prune anchor, or at a usable verification
        checkpoint unless ``full`` (#3433). Every other check is unchanged:
        anchor, retained pins, every live row against the projection, header
        and links. A replay from the anchor records a fresh checkpoint.
        """
        from . import checkpoint
        from .core_lease import _row as validate_core_lease
        started = checkpoint.now(self) if checkpoint.path(self) is not None else None
        validate_core_lease(self._db)
        anchor = self._anchor()
        retained = [dict(r) for r in self._db.execute('SELECT * FROM audit_events WHERE seq<=? ORDER BY seq',(anchor[2],))]
        if ([[r['seq'],r['hash']] for r in retained] != json.loads(self._checkpoint_metadata()['audit_anchor_pins'])
                or any(digest(list(r.values())[:-1]) != r['hash'] for r in retained)):
            raise StoreError('audit')
        start = None
        if not full and started is not None:
            start = checkpoint.chain_state(self, checkpoint.load(self), anchor[2],
                                           self._checkpoint_metadata()['audit_anchor_hash'], current=started)
        state = anchor if start is None else start
        previous, version, seq, expected = verify_chain(self._deployment_id,
            audit_rows_after(self._db, state[2]), state=state)
        actual = {}
        for t in self._columns:
            if t == 'core_lease':
                continue
            for r in self._db.execute(f'SELECT * FROM {t}'):
                row = dict(r)
                if any(not canonical_utc(v) for k,v in row.items()
                       if k.endswith(('_at','_until')) or k in ('not_after','original_not_after')):
                    raise StoreError('audit')
                if t == 'jobs':
                    running = row['state'] == 'running'
                    if (not all(type(row[k]) is str and row[k] for k in ('job_id', 'tenant_id', 'space_id', 'kind', 'payload'))
                            or running and (not row['lease_owner'] or row['lease_until'] is None or row['lease_term'] < 1)
                            or not running and (row['lease_owner'] is not None or row['lease_until'] is not None)):
                        raise StoreError('audit')
                    if row['kind'] in ('consolidation', 'compaction', 'gc'):
                        from .jobs import JobRepository
                        try:
                            JobRepository.project(row)
                        except StoreError:
                            raise StoreError('audit') from None
                elif t == 'worker_lease':
                    if (not row['worker_id'] or row['lease_until'] is None or row['not_before'] is None
                            or row['term'] < 1):
                        raise StoreError('audit')
                else:
                    actual[t, tuple(r[k] for k in self._keys[t])] = digest(row)
        default = self._row('_default_tenant', (1,))
        if default is not None:
            actual['_default_tenant', (1,)] = digest(default)
        instance = self._row('_instance_id', (1,))
        if instance is not None:
            actual['_instance_id', (1,)] = digest(instance)
        mode = self._row('_auth_mode', (1,))
        if ('_auth_mode', (1,)) in expected or mode != {'auth_mode': 'on', 'auth_mode_epoch': 0}:
            actual['_auth_mode', (1,)] = digest(mode)
        header = self._db.execute('SELECT deployment_id,schema_version,store_version FROM deployment WHERE singleton=1').fetchone()
        if actual != expected or header is None or tuple(header) != (self._deployment_id, self.schema_version, version):
            raise StoreError('audit')
        self._validate_links(full=True)
        if start is None and started is not None:
            checkpoint.record_chain(self, (previous, version, seq, expected), anchor[2], started)
        return previous, version, seq, expected


AUDIT_PAGE = 512


def audit_rows_after(db, after):
    """Keyset pages in the caller's snapshot. PostgreSQL buffers each result."""
    while True:
        count = 0
        for record in db.execute('SELECT * FROM audit_events WHERE seq>? ORDER BY seq LIMIT ?', (after, AUDIT_PAGE)):
            row = dict(record)
            after = row['seq']
            yield row
            count += 1
        if count < AUDIT_PAGE:
            return


def verify_chain(deployment_id, events, *, state=None):
    """Verify an ordered stream (exports followed by live tail); return head hash/version.

    Database verification additionally compares the resulting write set to live rows.
    """
    if state is None:
        previous,version,seq,expected = deployment_id,0,0,{}
    else:
        previous,version,seq,expected = state
        expected = dict(expected)
    for row in events:
        seq += 1
        if tuple(row) != AUDIT_COLUMNS or type(row['seq']) is not int or row['seq'] != seq or row['prev_hash'] != previous or digest(list(row.values())[:-1]) != row['hash']:
            raise StoreError('audit')
        try:
            validate_audit(Audit(**{k:row[k] for k in AUDIT_COLUMNS[1:12]}))
            change = json.loads(row['row_changes'])
            rows, after = change['rows'], change['after_version']
            if (set(change) != {'before_version', 'after_version', 'rows'}
                    or type(change['before_version']) is not int or change['before_version'] != version
                    or type(after) is not int or after not in (version, version+1)
                    or (rows and after != version+1) or type(rows) is not list
                    or rows != sorted(rows, key=lambda r: encode(r[:2]))
                    or len({(t, tuple(k)) for t, k, old, new in rows}) != len(rows)
                    or encode(change).decode() != row['row_changes']
                    or digest([version, [[t,k,old] for t,k,old,new in rows]]) != row['before_digest']
                    or digest([after, [[t,k,new] for t,k,old,new in rows]]) != row['after_digest']):
                raise ValueError
            for t,k,old,new in rows:
                key = t, tuple(k)
                if expected.get(key, digest(None)) != old:
                    raise ValueError
                if new == digest(None):
                    expected.pop(key, None)
                else:
                    expected[key] = new
        except (ValueError, TypeError, KeyError, IndexError, AttributeError):
            raise StoreError('audit') from None
        previous, version = row['hash'], after
    return previous, version, seq, expected


AUDIT_COLUMNS = ('seq','event_id','at_utc','actor_kind','actor_id','credential_kind','credential_id',
                 'action','target_kind','target_id','outcome','detail','row_changes','before_digest',
                 'after_digest','prev_hash','hash')


ANCHOR_COLUMNS = ('audit_anchor_seq','audit_anchor_hash','audit_anchor_version','audit_anchor_rows','audit_anchor_pins','audit_anchor_at_utc','audit_anchor_digest')
EMPTY_ANCHOR = dict(zip(ANCHOR_COLUMNS,(0,'',0,'[]','[]','','')))


def checkpoint(deployment_id, state, pins=(), *, at_utc):
    head,version,seq,expected = state
    rows = [[t,list(k),h] for (t,k),h in sorted(expected.items(),key=lambda item:encode(item[0]))]
    pins = [list(p) for p in pins]
    if type(at_utc) is not str or not canonical_utc(at_utc):
        raise StoreError('audit')
    return dict(zip(ANCHOR_COLUMNS,(seq,head,version,encode(rows).decode(),encode(pins).decode(),at_utc,
                                    digest([deployment_id,1,seq,head,version,rows,pins,at_utc]))))
