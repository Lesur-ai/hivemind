"""Portable callback repository: dialects own connections, isolation and durable images."""
from collections.abc import Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime as _datetime, timedelta as _timedelta
from itertools import batched
import json
import logging
import time
from dataclasses import replace
from threading import Lock
from types import MappingProxyType
from uuid import UUID, uuid5

from . import effect_window
from .audit import AuditOperations, EMPTY_ANCHOR, digest, encode, receipt_audit_tail, receipt_audit_count, fence_audit_clock, AUDIT_FENCE
from .audit import check_memory_target_reservation
from .claude import USER_MERGE_ACTION, claude_agent_id, claude_domains, is_claude_agent
from .oauth_dcr import dcr_clients
from .protocol import AUTHORITY_SCHEMA_VERSION, Audit, StoreError, canonical_utc


WORKER_EFFECT_TIMEOUT_SECONDS = 40


OPERATIONAL_TABLES = frozenset(('jobs', 'worker_lease'))


def operational_audit(store, audit):
    """Only admission and terminal failure belong in the durable audit trail."""
    if any(table not in OPERATIONAL_TABLES for table, _ in store._pending):
        raise StoreError('constraint')
    dead = [store._row(table, key) for table, key in store._pending if table == 'jobs']
    dead = [row for row in dead if row is not None and row['state'] == 'dead_letter']
    if dead:
        if len(dead) != 1:
            raise StoreError('constraint')
        return replace(audit, action='job.dead_letter', target_id=dead[0]['job_id'])
    return audit if audit.action == 'job.enqueue' and store._pending else None


def validate_worker_space(row):
    if row is None or 'mesh_bound' not in row.keys() or 'mesh_transition_id' not in row.keys():
        raise StoreError('constraint')
    if type(row['mesh_bound']) is not int or row['mesh_bound'] not in (0, 1):
        raise StoreError('constraint')
    if row['mesh_bound'] or row['mesh_transition_id'] is not None:
        raise StoreError('space_mesh_bound')


def validate_memory_fence(db, audit, fence):
    """Check the current lease in the same writer transaction as an append."""
    if (type(fence) is not tuple or len(fence) not in (2, 4) or type(fence[0]) is not str
            or not fence[0] or type(fence[1]) is not int or fence[1] < 1
            or audit.action not in ('mid.write', 'short.write') or not canonical_utc(audit.at_utc)
            or audit.at_utc is None):
        raise StoreError('input')
    try:
        detail = json.loads(audit.detail)
        space_id = detail['space_id']
        if type(space_id) is not str or not space_id:
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise StoreError('input') from None
    if audit.outcome == 'attempted':
        validate_worker_space(db.execute('SELECT mesh_bound,mesh_transition_id FROM spaces WHERE space_id=?', (space_id,)).fetchone())
    row = db.execute('SELECT space_id,state,lease_owner,lease_until,lease_term,payload FROM jobs WHERE job_id=?',
                     (fence[0],)).fetchone()
    if (row is None or row['space_id'] != space_id or row['state'] != 'running'
            or not row['lease_owner'] or row['lease_term'] != fence[1]
            or row['lease_until'] is None or row['lease_until'] <= fence_audit_clock(db, audit.at_utc)):
        raise StoreError('lease_lost')
    if len(fence) == 4:
        if any(detail.get(k) != v for k, v in zip(('job_id', 'job_term', 'worker_id', 'worker_term'), fence)):
            raise StoreError('input')
        if type(fence[2]) is not str or not fence[2] or type(fence[3]) is not int or fence[3] < 1:
            raise StoreError('input')
        worker = db.execute('SELECT worker_id,term,lease_until,not_before FROM worker_lease WHERE singleton=1').fetchone()
        now = fence_audit_clock(db, audit.at_utc)
        if (worker is None or row['lease_owner'] != fence[2] or worker['worker_id'] != fence[2]
                or worker['term'] != fence[3] or worker['lease_until'] <= now or worker['not_before'] > now):
            raise StoreError('lease_lost')
    if audit.outcome == 'attempted':
        check_memory_target_reservation(db, audit, space_id)


def validate_takeover_fence(db, audit, owner, term):
    if (type(owner) is not str or not owner or type(term) is not int or term < 1
            or audit.action not in ('short.write', 'mid.write') or audit.outcome not in ('committed', 'refused')
            or not canonical_utc(audit.at_utc) or audit.at_utc is None):
        raise StoreError('input')
    now = fence_audit_clock(db, audit.at_utc)
    worker = db.execute('SELECT worker_id,term,lease_until,not_before FROM worker_lease WHERE singleton=1').fetchone()
    if (worker is None or worker['worker_id'] != owner or worker['term'] != term
            or worker['lease_until'] <= now or worker['not_before'] > now):
        raise StoreError('lease_lost')
    try:
        detail = json.loads(audit.detail)
        target = audit.event_id if audit.outcome == 'committed' else detail['settles_event_id']
        expected_id = target if audit.outcome == 'committed' else str(uuid5(UUID(target), 'takeover'))
        attempted_id = str(uuid5(UUID(target), 'attempted'))
        attempt = db.execute('SELECT * FROM audit_events WHERE event_id=?', (attempted_id,)).fetchone()
        old_detail = json.loads(attempt['detail'])
        expected_detail = ({k: v for k, v in old_detail.items() if k != 'settles_event_id'}
                           if audit.outcome == 'committed' else old_detail | {'reason': 'takeover'})
        fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action', 'target_kind', 'target_id')
        if (old_detail.get('effect', 'put') == 'delete'
                or audit.event_id != expected_id or attempt['outcome'] != 'attempted' or detail != expected_detail
                or old_detail['settles_event_id'] != target or type(old_detail['worker_term']) is not int
                or old_detail['worker_term'] > term or not old_detail['worker_id'] or not old_detail['job_id']
                or any(attempt[k] != getattr(audit, k) for k in fields)):
            raise ValueError
        own = old_detail['worker_term'] == term
        if own and (old_detail['worker_id'] != owner or type(old_detail['job_term']) is not int):
            raise ValueError
    except (ValueError, KeyError, TypeError, AttributeError):
        raise StoreError('input') from None
    if own:
        # #3133: the live worker settles an attempt of its own term only once no
        # request of that job can still land. Every worker submission checks a
        # live job lease immediately before it starts and is bounded by the
        # 35 s physical deadline, so WORKER_EFFECT_TIMEOUT_SECONDS after the
        # job lease ended plays the role the deployment quarantine plays for an
        # earlier term.
        job = db.execute('SELECT state,lease_owner,lease_term,lease_until FROM jobs WHERE job_id=?',
                         (old_detail['job_id'],)).fetchone()
        if (job is None or job['state'] != 'running' or job['lease_owner'] != owner
                or job['lease_term'] != old_detail['job_term'] or not canonical_utc(job['lease_until'])
                or job['lease_until'] is None):
            raise StoreError('job_lease_lost')
        settled_after = (_datetime.fromisoformat(job['lease_until'])
                         + _timedelta(seconds=WORKER_EFFECT_TIMEOUT_SECONDS)).isoformat(
                             timespec='microseconds').replace('+00:00', 'Z')
        if now < settled_after:
            raise StoreError('worker_quarantined')
    if (db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (target,)).fetchone()
            or db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (str(uuid5(UUID(target), 'takeover')),)).fetchone()
            or db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (str(uuid5(UUID(target), 'refused')),)).fetchone()
               and not db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (str(uuid5(UUID(target), 'uncertain')),)).fetchone()):
        raise StoreError('conflict')


def _claimable_jobs(view, now, kinds, consolidation_cutoff, *, columns, extra='', params=()):
    if view.scope is None or not view.active[0]:
        raise StoreError('scope')
    kind_filter = '' if kinds is None else ' AND j.kind IN (' + ','.join('?' for _ in kinds) + ')'
    # A future audit timestamp can advance logical time but cannot expire a
    # consolidation's physical lease or delay an eligible sibling space.
    sql = (f"SELECT {columns} FROM jobs j WHERE j.tenant_id=? "
           "AND EXISTS (SELECT 1 FROM tenants t WHERE t.tenant_id=j.tenant_id AND t.status='active') AND "
           "((j.state='running' AND j.lease_until<=? AND (j.kind<>'consolidation' OR j.lease_until<=?)) OR (j.state='queued' "
           "AND NOT EXISTS (SELECT 1 FROM jobs r WHERE r.tenant_id=j.tenant_id AND r.space_id=j.space_id AND r.state='running') "
           "AND NOT EXISTS (SELECT 1 FROM jobs p WHERE p.tenant_id=j.tenant_id AND p.space_id=j.space_id "
           "AND p.state='queued' AND p.enqueue_seq<j.enqueue_seq)))"
           " AND NOT EXISTS (SELECT 1 FROM tenant_maintenance t WHERE t.tenant_id=j.tenant_id)"
           " AND NOT EXISTS (SELECT 1 FROM space_maintenance s WHERE s.tenant_id=j.tenant_id AND s.space_id=j.space_id)"
           + kind_filter + extra)
    return view.store._db.execute(sql, (view.scope, now, consolidation_cutoff, *(kinds or ()), *params))


def dispatch_page(view, now, kinds, after, through, limit, *, consolidation_cutoff):
    """Read bounded hints. The claim transaction still validates each candidate."""
    rows = _claimable_jobs(view, now, kinds, consolidation_cutoff, columns='j.enqueue_seq,j.job_id,j.space_id',
        extra=' AND j.enqueue_seq>? AND j.enqueue_seq<=? ORDER BY j.enqueue_seq LIMIT ?',
        params=(after, through, limit))
    return tuple((row['enqueue_seq'], row['job_id'], row['space_id']) for row in rows)


def next_job(view, now, kinds, *, consolidation_cutoff, candidate=None):
    extra = ' AND j.job_id=? AND j.space_id=?' if candidate is not None else ''
    rows = _claimable_jobs(view, now, kinds, consolidation_cutoff, columns='j.*',
                           extra=extra + ' ORDER BY j.enqueue_seq', params=candidate or ())
    for row in rows:
        try:
            validate_worker_space(view.get('spaces', (row['space_id'],)))
        except StoreError as error:
            if str(error) == 'space_mesh_bound':
                continue
            raise
        if not receipt_audit_count(view.store._db, None, row['space_id'], '1970-01-01T00:00:00.000000Z',
                                   outcomes=('attempted', 'uncertain'), unsettled_only=True)[0]:
            return MappingProxyType(dict(row))
    return None


def default_tenant_id(view):
    if view.scope is not None or not view.active[0]:
        raise StoreError('scope')
    return view.store._db.execute('SELECT default_tenant_id FROM deployment WHERE singleton=1').fetchone()[0]


def deployment(view):
    if view.scope is not None or not view.active[0]:
        raise StoreError('scope')
    row = view.store._db.execute('SELECT * FROM deployment WHERE singleton=1').fetchone()
    if row is None:
        raise StoreError('audit')
    return MappingProxyType({key: row[key] for key in row.keys()
                             if key != 'singleton' and not key.startswith('audit_anchor_')})


def has_membership_history(view, user_id):
    """Instance-only first-activation check, including retained revoked anchors."""
    if view.scope is not None or not view.active[0]:
        raise StoreError('scope')
    if type(user_id) is not str:
        raise StoreError('input')
    return view.store._db.execute('SELECT 1 FROM tenant_members WHERE user_id=? LIMIT 1', (user_id,)).fetchone() is not None


def claude_trust_candidates(view, issuer, tenant_hint):
    if view.scope is not None or not view.active[0]:
        raise StoreError('scope')
    if type(issuer) is not str or tenant_hint is not None and type(tenant_hint) is not str:
        raise StoreError('input')
    sql = ('SELECT c.* FROM claude_tenant_trust c JOIN tenants t ON t.tenant_id=c.tenant_id '
           "WHERE c.issuer=? AND t.status='active'")
    if tenant_hint is not None:
        return tuple(MappingProxyType(dict(row)) for row in
                     view.store._db.execute(sql + ' AND c.tenant_id=?', (issuer, tenant_hint)))
    return tuple(MappingProxyType(dict(row)) for row in view.store._db.execute(sql + ' LIMIT 2', (issuer,)))


def expired_claude_rows(view, at, *, after=('', '')):
    """One page of expired replays and of expired access rows past ``after`` = (expires_at, credential_id).

    The access page is ordered by its cursor so that a caller keeping some rows
    (#2925: those a live job names) can move past them instead of reading them again.
    """
    if (view.scope is not None or not view.active[0] or at is None or not canonical_utc(at)
            or type(after) is not tuple or len(after) != 2 or any(type(value) is not str for value in after)):
        raise StoreError('scope')
    replays = view.store._db.execute('SELECT replay_digest FROM claude_replays WHERE expires_at<=? '
                                     'ORDER BY expires_at,replay_digest LIMIT 512', (at,))
    access = view.store._db.execute('SELECT tenant_id,credential_id,expires_at FROM claude_access WHERE expires_at<=? '
                                    'AND (expires_at>? OR expires_at=? AND credential_id>?) '
                                    'ORDER BY expires_at,credential_id LIMIT 512', (at, after[0], after[0], after[1]))
    return tuple(row[0] for row in replays), tuple((row[0], row[1], row[2]) for row in access)


def expired_oauth_credentials(view, at, *, after=('', '')):
    """One page of expired generic OAuth access credentials past ``after`` = (not_after, credential_id) (#3290).

    A Claude access row belongs to ``expired_claude_rows``. The page is ordered
    by its cursor so that a caller keeping some rows can move past them.
    """
    if (view.scope is not None or not view.active[0] or at is None or not canonical_utc(at)
            or type(after) is not tuple or len(after) != 2 or any(type(value) is not str for value in after)):
        raise StoreError('scope')
    rows = view.store._db.execute(
        "SELECT c.tenant_id,c.credential_id,c.not_after FROM credentials c WHERE c.kind='oauth' "
        'AND c.not_after IS NOT NULL AND c.not_after<=? AND (c.not_after>? OR c.not_after=? AND c.credential_id>?) '
        'AND NOT EXISTS (SELECT 1 FROM claude_access a WHERE a.credential_id=c.credential_id) '
        'ORDER BY c.not_after,c.credential_id LIMIT 512', (at, after[0], after[0], after[1]))
    return tuple((row[0], row[1], row[2]) for row in rows)


def claude_replay_clock(view):
    if view.scope is not None or not view.active[0]:
        raise StoreError('scope')
    tail = receipt_audit_tail(view.store._db)
    return tail['at_utc'] if tail is not None else ''


def operator_space_page(view, after, limit):
    """Read one bounded page of live space incarnations in the selected tenant."""
    if view.scope is None or not view.active[0] or type(after) is not str or not 1 <= limit <= 101:
        raise StoreError('scope')
    rows = view.store._db.execute(
        'SELECT * FROM spaces WHERE tenant_id=? AND retired_at IS NULL AND space_id>? ORDER BY space_id LIMIT ?',
        (view.scope, after, limit))
    return [dict(row) for row in rows]


def operator_project_page(view, after, limit):
    if view.scope is None or not view.active[0] or type(after) is not str or not 1 <= limit <= 101:
        raise StoreError('scope')
    rows = view.store._db.execute(
        'SELECT project_id, name FROM projects WHERE tenant_id=? AND project_id>? ORDER BY project_id LIMIT ?',
        (view.scope, after, limit))
    return [dict(row) for row in rows]


def operator_page_grants(view, space_ids, project_ids):
    """Read live grants on this inventory page."""
    if view.scope is None or not view.active[0] or max(len(space_ids), len(project_ids)) > 100:
        raise StoreError('scope')
    filters, args = [], [view.scope]
    for kind, ids in (('space', space_ids), ('project', project_ids)):
        if ids:
            slots = ','.join('?' for _ in ids)
            filters.append(f"(scope_kind=? AND scope_id IN ({slots}))")
            args.extend((kind, *ids))
    if not filters:
        return []
    rows = view.store._db.execute(
        "SELECT * FROM grants g WHERE tenant_id=? AND revoked_at IS NULL AND (" + ' OR '.join(filters) +
        ") AND (subject_kind<>'group' OR EXISTS (SELECT 1 FROM groups x WHERE x.group_id=g.subject_id "
        "AND x.tenant_id=g.tenant_id AND x.status='active'))", tuple(args))
    return [dict(row) for row in rows]


def personal_space_for_owner(view, user_id):
    if view.scope is None or not view.active[0] or type(user_id) is not str:
        raise StoreError('scope')
    row = view.store._db.execute(
        "SELECT * FROM spaces WHERE tenant_id=? AND owner_user_id=? AND kind='personal'",
        (view.scope, user_id)).fetchone()
    return MappingProxyType(dict(row)) if row else None


def claude_user_by_email(view, normalized):
    if view.scope is not None or not view.active[0] or type(normalized) is not str:
        raise StoreError('scope')
    row = view.store._db.execute('SELECT * FROM users WHERE LOWER(email_normalized)=? LIMIT 1', (normalized.lower(),)).fetchone()
    return MappingProxyType(dict(row)) if row else None


def claude_members_by_email(view, email):
    if view.scope is None or not view.active[0] or type(email) is not str:
        raise StoreError('scope')
    rows = view.store._db.execute(
        'SELECT u.* FROM users u JOIN tenant_members m ON m.user_id=u.user_id '
        # ADR-0038: a deleted case twin keeps its membership row but never makes
        # the surviving account ambiguous (claude_user_by_email still reserves it).
        "WHERE m.tenant_id=? AND m.revoked_at IS NULL AND u.status<>'deleted' AND LOWER(u.email_normalized)=? LIMIT 2",
        (view.scope, email))
    return tuple(MappingProxyType(dict(row)) for row in rows)


def claude_member_has_readable_space(view, user_id):
    """Check eligibility without resolving every space's grants in Python.

    Both supported Claude OAuth scopes include read. The caller already proved
    active tenant membership and current verified-email identity in this view.
    """
    if view.scope is None or not view.active[0] or type(user_id) is not str:
        raise StoreError('scope')
    return bool(view.store._db.execute(
        "WITH subjects(kind, id) AS (SELECT 'user', ? UNION ALL"
        " SELECT 'group', m.group_id FROM group_members m JOIN groups g"
        " ON g.group_id=m.group_id AND g.tenant_id=m.tenant_id"
        " WHERE m.tenant_id=? AND m.member_kind='user' AND m.member_id=? AND g.status='active'),"
        " resources(kind, id) AS (SELECT DISTINCT r.scope_kind, r.scope_id FROM subjects a"
        " JOIN grants r ON r.tenant_id=? AND r.subject_kind=a.kind AND r.subject_id=a.id"
        " WHERE r.revoked_at IS NULL AND r.level IN ('read', 'write', 'manage'))"
        " SELECT EXISTS(SELECT 1 FROM resources r JOIN spaces s ON r.kind='space' AND s.space_id=r.id"
        " WHERE s.tenant_id=? AND s.status='active' AND s.retired_at IS NULL"
        " AND (s.kind<>'personal' OR s.owner_user_id=?)"
        " UNION ALL SELECT 1 FROM resources r JOIN space_bindings b ON r.kind='project' AND b.project_id=r.id"
        " JOIN projects p ON p.project_id=b.project_id AND p.tenant_id=b.tenant_id"
        " JOIN spaces s ON s.space_id=b.space_id AND s.tenant_id=b.tenant_id"
        " WHERE b.tenant_id=? AND s.status='active' AND s.retired_at IS NULL"
        " AND (s.kind<>'personal' OR s.owner_user_id=?))",
        (user_id, view.scope, user_id, view.scope, view.scope, user_id, view.scope, user_id)).fetchone()[0])


def agent_manage_projects(view, agent_id):
    if view.scope is None or not view.active[0] or type(agent_id) is not str:
        raise StoreError('scope')
    rows = view.store._db.execute(
        "SELECT scope_id FROM grants WHERE tenant_id=? AND subject_kind='agent' AND subject_id=?"
        " AND revoked_at IS NULL AND level='manage' AND scope_kind='project'", (view.scope, agent_id))
    return tuple(row[0] for row in rows)


def agent_manage_spaces(view, agent_id):
    if view.scope is None or not view.active[0] or type(agent_id) is not str:
        raise StoreError('scope')
    rows = view.store._db.execute(
        "SELECT scope_id FROM grants WHERE tenant_id=? AND subject_kind='agent' AND subject_id=?"
        " AND revoked_at IS NULL AND level='manage' AND scope_kind='space'", (view.scope, agent_id))
    return tuple(row[0] for row in rows)


def claude_merged_account(view, email):
    """#2747: the retired account holding this address and the owner it was merged into, or ``None``.

    The retired account's own ``claude_agent_bindings`` row names its successor's dedicated agent. Its address
    stays reserved by its immutable row, so no other account can hold it.
    """
    if view.scope is None or not view.active[0] or type(email) is not str:
        raise StoreError('scope')
    rows = view.store._db.execute(
        'SELECT u.user_id AS source_user_id, a.owner_user_id AS user_id FROM users u '
        'JOIN claude_agent_bindings b ON b.user_id=u.user_id '
        'JOIN agents a ON a.tenant_id=b.tenant_id AND a.agent_id=b.agent_id '
        'JOIN tenant_members m ON m.tenant_id=b.tenant_id AND m.user_id=u.user_id AND m.revoked_at IS NULL '
        "WHERE b.tenant_id=? AND u.status='deleted' AND a.owner_user_id<>u.user_id AND LOWER(u.email_normalized)=? LIMIT 2",
        (view.scope, email)).fetchall()
    return MappingProxyType(dict(rows[0])) if len(rows) == 1 else None


def claude_merged_sources(view, agent_id):
    """#2747: the retired accounts merged into the owner of this dedicated agent."""
    if view.scope is None or not view.active[0] or type(agent_id) is not str:
        raise StoreError('scope')
    rows = view.store._db.execute(
        'SELECT u.* FROM claude_agent_bindings b JOIN agents a ON a.tenant_id=b.tenant_id AND a.agent_id=b.agent_id '
        'JOIN users u ON u.user_id=b.user_id '
        'JOIN tenant_members m ON m.tenant_id=b.tenant_id AND m.user_id=u.user_id AND m.revoked_at IS NULL '
        "WHERE b.tenant_id=? AND b.agent_id=? AND u.status='deleted' AND a.owner_user_id<>u.user_id ORDER BY u.user_id",
        (view.scope, agent_id))
    return tuple(MappingProxyType(dict(row)) for row in rows)


def user_has_sign_in(view, user_id):
    """Whether the account holds a local credential or an active binding on an active connection."""
    if view.scope is not None or not view.active[0] or type(user_id) is not str:
        raise StoreError('scope')
    return bool(view.store._db.execute(
        'SELECT EXISTS(SELECT 1 FROM local_credentials WHERE user_id=? UNION ALL '
        'SELECT 1 FROM oidc_bindings b JOIN oidc_connections c ON c.connection_id=b.connection_id '
        "WHERE b.user_id=? AND b.status='active' AND c.status='active')", (user_id, user_id)).fetchone()[0])


def claude_provisioned_subject(view, issuer, subject):
    if view.scope is not None or not view.active[0] or type(issuer) is not str or type(subject) is not str:
        raise StoreError('scope')
    return bool(view.store._db.execute(
        'SELECT 1 FROM claude_provisioned_users WHERE issuer=? AND subject=?', (issuer, subject)).fetchone())


def claude_credentials_to_revoke(view, user_id, at):
    if view.scope is not None or not view.active[0] or type(user_id) is not str or at is None or not canonical_utc(at):
        raise StoreError('scope')
    rows = view.store._db.execute(
        'SELECT c.* FROM claude_access a JOIN credentials c ON c.credential_id=a.credential_id '
        'WHERE a.expires_at>? AND a.user_id=? AND c.revoked_at IS NULL '
        'ORDER BY c.credential_id', (at, user_id))
    return tuple(MappingProxyType(dict(row)) for row in rows)


def active_claude_access(view, agent_id, at):
    if view.scope is None or not view.active[0] or type(agent_id) is not str or at is None or not canonical_utc(at):
        raise StoreError('scope')
    return view.store._db.execute(
        'SELECT COUNT(*) FROM claude_access a JOIN credentials c ON c.credential_id=a.credential_id '
        'WHERE a.tenant_id=? AND a.agent_id=? AND a.expires_at>? AND c.revoked_at IS NULL',
        (view.scope, agent_id, at)).fetchone()[0]


def oauth_live_family_counts(view, agent_id, at):
    """Live OAuth families of the scoped tenant at ``at``: (tenant total, of which ``agent_id``).

    #3055: counted in the store instead of scanning every grant row in Python; consumed codes and
    rotated refresh rows stay in ``oauth_grants`` and would otherwise make each code exchange pay for them.
    """
    if view.scope is None or not view.active[0] or type(agent_id) is not str or at is None or not canonical_utc(at):
        raise StoreError('scope')
    total, own = view.store._db.execute(
        'SELECT COUNT(*), COALESCE(SUM(CASE WHEN agent_id=? THEN 1 ELSE 0 END), 0) FROM oauth_grants '
        "WHERE tenant_id=? AND kind='family' AND revoked_at IS NULL AND expires_at>?",
        (agent_id, view.scope, at)).fetchone()
    return int(total), int(own)


# #3868: a publication's place in a listing is the time of its latest successful transition, newest first.
# Every transition commits the row and its audit event in one transaction (``publication_store._commit``), so
# the newest successful event of the target is the current record's. It is read through the indexed target
# lookup (``audit_events_target_at_utc_idx``), one seek per row, and is only a sort key, never a state. A row
# whose event was pruned sorts last (``load`` refuses it anyway); the identifier only breaks a tie. No index
# serves the owner or destination filter, so the database sorts that one filtered set and returns ``limit`` rows.
_PUBLICATION_FIELDS = {'source': 'owner_user_id', 'target': 'destination_space_id'}
_PUBLICATION_ORDER = 'FROM publications p'
_PUBLICATION_KEY = ("COALESCE((SELECT MAX(a.at_utc) FROM audit_events a WHERE a.target_kind='publication' "
                    "AND a.target_id=p.publication_id AND a.outcome='success'), '')")


def publication_sort_key(view, publication_id):
    """The listing position (time part) of one publication in the selected tenant, or ``None``."""
    if view.scope is None or not view.active[0] or type(publication_id) is not str:
        raise StoreError('scope')
    row = view.store._db.execute(
        f'SELECT {_PUBLICATION_KEY} {_PUBLICATION_ORDER} WHERE p.tenant_id=? AND p.publication_id=?',
        (view.scope, publication_id)).fetchone()
    return None if row is None else row[0]


def publication_page(view, kind, owner, states, after, limit):
    """At most ``limit`` ``(publication_id, sort_key)``, newest first, strictly after ``after`` (a pair)."""
    if (view.scope is None or not view.active[0] or kind not in _PUBLICATION_FIELDS or type(owner) is not str
            or type(states) is not tuple or any(type(state) is not str for state in states)
            or not 1 <= limit <= 256
            or (after is not None and (type(after) is not tuple or len(after) != 2
                                       or any(type(value) is not str for value in after)))):
        raise StoreError('scope')
    where, args = f'p.tenant_id=? AND p.{_PUBLICATION_FIELDS[kind]}=?', [view.scope, owner]
    if states:  # the destination's view: submitted records only
        where += f" AND p.submitted_at IS NOT NULL AND p.state IN ({','.join('?' for _ in states)})"
        args.extend(states)
    seek = ''
    if after is not None:
        seek = 'WHERE sort_key<? OR (sort_key=? AND publication_id<?)'
        args.extend((after[0], after[0], after[1]))
    rows = view.store._db.execute(
        f'SELECT publication_id, sort_key FROM (SELECT p.publication_id AS publication_id, {_PUBLICATION_KEY} '
        f'AS sort_key {_PUBLICATION_ORDER} WHERE {where}) page {seek} '
        'ORDER BY sort_key DESC, publication_id DESC LIMIT ?', (*args, limit))
    return [(row[0], row[1]) for row in rows]


def publication_open_count(view, owner, terminal):
    """The owner's publications in the selected tenant whose state is not in ``terminal`` (one row back)."""
    if (view.scope is None or not view.active[0] or type(owner) is not str or type(terminal) is not tuple
            or not terminal or any(type(state) is not str for state in terminal)):
        raise StoreError('scope')
    return int(view.store._db.execute(
        'SELECT COUNT(*) FROM publications WHERE tenant_id=? AND owner_user_id=? '
        f"AND state NOT IN ({','.join('?' for _ in terminal)})", (view.scope, owner, *terminal)).fetchone()[0])


def set_default_tenant(view, tenant_id):
    old = default_tenant_id(view)
    if type(tenant_id) is not str or not tenant_id:
        raise StoreError('input')
    if old is not None and old != tenant_id:
        raise StoreError('constraint')
    key = ('_default_tenant', (1,))
    view.store._pending.setdefault(key, digest(None if old is None else {'default_tenant_id': old}))
    view.store._db.execute('UPDATE deployment SET default_tenant_id=? WHERE singleton=1', (tenant_id,))


def auth_mode(view):
    if view.scope is not None or not view.active[0]:
        raise StoreError('scope')
    return view.store._db.execute('SELECT auth_mode FROM deployment WHERE singleton=1').fetchone()[0]


def auth_mode_epoch(view):
    auth_mode(view)
    return view.store._db.execute('SELECT auth_mode_epoch FROM deployment WHERE singleton=1').fetchone()[0]


def instance_id(view):
    auth_mode(view)
    return view.store._db.execute('SELECT instance_id FROM deployment WHERE singleton=1').fetchone()[0]


def set_instance_id(view, value):
    from hivemind_identity.values import canonical_uuid
    try:
        canonical_uuid(value)
    except ValueError:
        raise StoreError('input') from None
    audit = view.store._transaction_audit
    if (instance_id(view) or value == view.store._deployment_id or view.store.store_version != 0
            or audit is None or audit.action not in ('install', 'import_v2') or audit.actor_kind != 'system'
            or audit.target_kind != 'deployment' or audit.target_id != view.store._deployment_id):
        raise StoreError('constraint')
    view.store._pending[('_instance_id', (1,))] = digest(None)
    view.store._db.execute('UPDATE deployment SET instance_id=? WHERE singleton=1', (value,))


def set_auth_mode(view, mode):
    old = auth_mode(view)
    epoch = auth_mode_epoch(view)
    audit = view.store._transaction_audit
    if (type(mode) is not str or mode not in ('on', 'off') or audit is None
            or audit.actor_kind != 'system' or audit.target_kind != 'deployment'
            or audit.target_id != view.store._deployment_id
            or audit.action not in ('install', 'import_v2', 'authority.auth_mode')):
        raise StoreError('constraint')
    initial = audit.action in ('install', 'import_v2')
    if (initial and view.store.store_version != 0) or (not initial and mode == old):
        raise StoreError('constraint')
    if not initial and mode == 'off':
        tenants = view.scan('tenants')
        if (len(tenants) != 1 or tenants[0]['tenant_id'] != view.default_tenant_id
                or any(space['kind'] == 'personal' or space['mesh_bound'] for space in view.scoped(tenants[0]['tenant_id']).scan('spaces'))):
            raise StoreError('auth_mode_off_unsafe')
    key = ('_auth_mode', (1,))
    view.store._pending.setdefault(key, digest(None if initial else {'auth_mode': old, 'auth_mode_epoch': epoch}))
    view.store._db.execute('UPDATE deployment SET auth_mode=?,auth_mode_epoch=? WHERE singleton=1',
                           (mode, int(mode == 'off') if initial else epoch + 1))


def consume_totp_step(view, user_id, step):
    if type(user_id) is not str or type(step) is not int or step < 0:
        raise StoreError('input')
    old = view.get('local_credentials', (user_id,))
    if old is None or old['last_totp_step'] >= step:
        raise StoreError('conflict')
    key = ('local_credentials', (user_id,))
    view.store._pending.setdefault(key, digest(dict(old)))
    updated = view.store._db.execute('UPDATE local_credentials SET last_totp_step=? WHERE user_id=? AND last_totp_step<? RETURNING user_id',
                                     (step, user_id, step)).fetchone()
    if updated is None:
        raise StoreError('conflict')


def maintenance_activity_jobs(self, scopes, start, cutoff, limit, after=None):
    """Read maintenance milestones for explicitly authorized space incarnations.

    Rows come in ``(space_id, enqueue_seq)`` order; ``after`` is the key of the
    last row of the previous page (#3778). Callers page inside one read, which
    sees one snapshot, so no row is skipped or repeated across pages.
    """
    if self.scope is not None or not self.active[0]:
        raise StoreError('scope')
    if (not 1 <= len(scopes) <= 1000 or not 1 <= limit <= 10001
            or not start or not cutoff or not canonical_utc(start) or not canonical_utc(cutoff) or start >= cutoff):
        raise StoreError('input')
    if after is not None and (type(after) is not tuple or len(after) != 2 or type(after[0]) is not str
                              or not after[0] or type(after[1]) is not int or after[1] < 0):
        raise StoreError('input')
    values = ','.join(['(?,?,?,?)'] * len(scopes))
    params = tuple(value for scope in scopes for value in scope)
    if getattr(self.store, 'dialect', None) == 'postgres':
        body = 'CAST(j.payload AS jsonb)'
        created = f"({body}->>'created_at')"
        finished = f"({body}->>'finished_at')"
        generation = f"({body}->>'analytics_generation')"
        safe = f"CAST({body} #- '{{work,options}}' #- '{{result,deleted_note_keys}}' AS text)"
        deleted = f"jsonb_array_length({body}->'result'->'deleted_note_keys')"
    else:
        created = "json_extract(j.payload,'$.created_at')"
        finished = "json_extract(j.payload,'$.finished_at')"
        generation = "json_extract(j.payload,'$.analytics_generation')"
        safe = "json_remove(j.payload,'$.work.options','$.result.deleted_note_keys')"
        deleted_type = "json_type(j.payload,'$.result.deleted_note_keys')"
        deleted = (f"CASE WHEN {deleted_type} IS NULL THEN NULL "
                   f"WHEN {deleted_type}='array' THEN json_array_length(j.payload,'$.result.deleted_note_keys') "
                   "ELSE -1 END")
    # Stop on a stale catalog/authority binding instead of returning an
    # apparently complete zero. Both reads use this transaction's snapshot.
    cte = f'WITH wanted(space_id,incarnation,generation,gen_start) AS (VALUES {values}) '
    bound = ('FROM wanted w JOIN spaces s ON s.space_id=w.space_id '
             "AND s.created_at=w.incarnation AND s.status='active'")
    if self.store._db.execute(cte + 'SELECT COUNT(*) ' + bound, params).fetchone()[0] != len(scopes):
        raise StoreError('scope')
    cursor, cursor_params = '', ()
    if len(scopes) == 1:
        # One space (how the activity projection pages, #3778): its tenant and id
        # as constants let jobs_space_fifo(tenant_id, space_id, enqueue_seq)
        # return the rows in order and stop at the page, with no sort.
        tenant = self.store._db.execute(cte + 'SELECT s.tenant_id ' + bound, params).fetchone()[0]
        cursor, cursor_params = 'AND j.tenant_id = ? AND j.space_id = ?', (tenant, scopes[0][0])
    if after is not None:
        # A row-value comparison, so the index (tenant_id, space_id, enqueue_seq)
        # can start the scan at the cursor instead of rescanning the space.
        cursor += ' AND (j.space_id, j.enqueue_seq) > (?, ?)'
        cursor_params += (after[0], after[1])
    sql = cte + f"""
        SELECT j.job_id,j.space_id,j.enqueue_seq,j.kind,j.state,j.attempts,{safe} AS payload,
               {deleted} AS deleted_count, {generation} AS analytics_generation
        {bound}
        JOIN jobs j ON j.tenant_id=s.tenant_id AND j.space_id=s.space_id
        WHERE j.kind IN ('consolidation','compaction','gc')
          AND ({generation}=w.generation OR ({generation} IS NULL AND {created} >= w.gen_start))
          AND ({created} IS NULL OR (j.state NOT IN ('queued','running') AND {finished} IS NULL)
               OR ({created} < ?
                   AND (j.state IN ('queued','running') OR {created} >= ? OR {finished} >= ?)))
          {cursor}
        ORDER BY j.space_id, j.enqueue_seq
        LIMIT ?
        """
    return tuple(MappingProxyType(dict(row)) for row in
                 self.store._db.execute(sql, (*params, cutoff, start, start, *cursor_params, limit)))


class _Queries:
    operator_project_page = operator_project_page
    operator_space_page = operator_space_page
    operator_page_grants = operator_page_grants
    def __init__(self, store, scope, active):
        self.store, self.scope, self.active = store, scope, active

    @property
    def store_version(self):
        if not self.active[0]:
            raise StoreError('input')
        return self.store.store_version

    @property
    def default_tenant_id(self):
        return default_tenant_id(self)

    def deployment(self):
        return deployment(self)
    def audit_event(self, event_id):
        if not self.active[0]:
            raise StoreError('input')
        if self.scope is not None:
            raise StoreError('scope')
        try:
            if type(event_id) is not str or str(UUID(event_id)) != event_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise StoreError('input') from None
        row = self.store._db.execute('SELECT * FROM audit_events WHERE event_id=?', (event_id,)).fetchone()
        return MappingProxyType(dict(row)) if row else None

    def last_job_sequence(self):
        if self.scope is not None or not self.active[0]:
            raise StoreError('scope')
        return self.store._db.execute('SELECT COALESCE(MAX(enqueue_seq),0) FROM jobs').fetchone()[0]

    def dispatch_page(self, now, kinds, after, through, limit, *, consolidation_cutoff):
        return dispatch_page(self, now, kinds, after, through, limit, consolidation_cutoff=consolidation_cutoff)

    def next_job(self, now, kinds, *, consolidation_cutoff, candidate=None):
        return next_job(self, now, kinds, consolidation_cutoff=consolidation_cutoff, candidate=candidate)

    def jobs_for_space(self, space_id):
        if self.scope is None or not self.active[0] or type(space_id) is not str or not space_id:
            raise StoreError('scope')
        rows = self.store._db.execute('SELECT * FROM jobs WHERE tenant_id=? AND space_id=? ORDER BY enqueue_seq',
                                      (self.scope, space_id))
        return tuple(MappingProxyType(dict(row)) for row in rows)

    def active_jobs_for_space(self, space_id):
        if self.scope is None or not self.active[0] or type(space_id) is not str or not space_id:
            raise StoreError('scope')
        rows = self.store._db.execute("SELECT * FROM jobs WHERE tenant_id=? AND space_id=? AND state IN ('queued','running')",
                                      (self.scope, space_id))
        return tuple(MappingProxyType(dict(row)) for row in rows)

    def recent_jobs_for_space(self, space_id, limit):
        if (self.scope is None or not self.active[0] or type(space_id) is not str or not space_id
                or type(limit) is not int or not 1 <= limit <= 100):
            raise StoreError('scope')
        rows = self.store._db.execute('SELECT * FROM jobs WHERE tenant_id=? AND space_id=? ORDER BY enqueue_seq DESC LIMIT ?',
                                      (self.scope, space_id, limit))
        return tuple(MappingProxyType(dict(row)) for row in rows)

    def worker_job(self, job_id):
        if self.scope is not None or not self.active[0] or type(job_id) is not str:
            raise StoreError('scope')
        row = self.store._db.execute('SELECT * FROM jobs WHERE job_id=?', (job_id,)).fetchone()
        return MappingProxyType(dict(row)) if row else None

    maintenance_activity_jobs = maintenance_activity_jobs

    def worker_attempts(self):
        if self.scope is not None or not self.active[0]:
            raise StoreError('scope')
        return self.store._immutable_rows("SELECT * FROM audit_events WHERE action IN ('short.write','mid.write') AND outcome='attempted' ORDER BY seq", ())

    def running_jobs(self):
        """Every running job of the deployment, through the one-running-per-space index."""
        if self.scope is not None or not self.active[0]:
            raise StoreError('scope')
        rows = self.store._db.execute("SELECT * FROM jobs WHERE state='running' ORDER BY enqueue_seq")
        return tuple(MappingProxyType(dict(row)) for row in rows)

    def audit_tail(self):
        if not self.active[0]: raise StoreError('input')
        if self.scope is not None: raise StoreError('scope')
        return receipt_audit_tail(self.store._db)

    def audit_count(self, actor_id, space_id, since, *, outcomes=None, incarnation=None, unsettled_only=False, target_id=None, indexed_target=False, job_id=None):
        if not self.active[0]: raise StoreError('input')
        if self.scope is not None: raise StoreError('scope')
        return receipt_audit_count(self.store._db, actor_id, space_id, since, outcomes=outcomes,
                                   incarnation=incarnation, unsettled_only=unsettled_only, target_id=target_id, indexed_target=indexed_target, job_id=job_id)

    @property
    def auth_mode(self):
        return auth_mode(self)

    @property
    def auth_mode_epoch(self):
        return auth_mode_epoch(self)

    @property
    def instance_id(self):
        return instance_id(self)

    def resolve(self, kind, digest):
        if type(digest) is not str:
            raise StoreError('input')
        if self.scope is not None or not self.active[0] or kind not in ('credential', 'session', 'oauth_grant', 'oidc_challenge'):
            raise StoreError('scope')
        table, column = {'credential': ('credentials', 'secret_hash'), 'session': ('browser_sessions', 'cookie_hash'),
                         'oidc_challenge': ('oidc_challenges', 'state_hash'), 'oauth_grant': ('oauth_grants', 'secret_hash')}[kind]
        row = self.store._db.execute(f'SELECT * FROM {table} WHERE {column}=?', (digest,)).fetchone()
        return MappingProxyType(dict(row)) if row else None

    def scoped(self, tenant_id):
        if type(tenant_id) is not str:
            raise StoreError('input')
        if self.scope is not None or not self.active[0]:
            raise StoreError('scope')
        if not self.store._db.execute('SELECT 1 FROM tenants WHERE tenant_id=?', (tenant_id,)).fetchone():
            raise StoreError('scope')
        return type(self)(self.store, tenant_id, self.active)

    def has_membership_history(self, user_id):
        return has_membership_history(self, user_id)

    claude_trust_candidates = claude_trust_candidates
    expired_claude_rows = expired_claude_rows
    expired_oauth_credentials = expired_oauth_credentials
    claude_replay_clock = claude_replay_clock
    claude_members_by_email = claude_members_by_email
    claude_user_by_email = claude_user_by_email
    personal_space_for_owner = personal_space_for_owner
    active_claude_access = active_claude_access
    oauth_live_family_counts = oauth_live_family_counts
    publication_sort_key = publication_sort_key
    publication_page = publication_page
    publication_open_count = publication_open_count
    claude_credentials_to_revoke = claude_credentials_to_revoke
    claude_provisioned_subject = claude_provisioned_subject
    claude_merged_account = claude_merged_account
    claude_merged_sources = claude_merged_sources
    user_has_sign_in = user_has_sign_in
    agent_manage_spaces = agent_manage_spaces
    agent_manage_projects = agent_manage_projects
    claude_member_has_readable_space = claude_member_has_readable_space

    def receipt_in_use(self, parent_request_id):
        if self.scope is None or not self.active[0]:
            raise StoreError('scope')
        if type(parent_request_id) is not str:
            raise StoreError('input')
        return self.store._db.execute('SELECT 1 FROM command_receipts WHERE parent_request_id=?',
                                      (parent_request_id,)).fetchone() is not None

    def _where(self, table):
        if not self.active[0] or type(table) is not str or table not in self.store._columns:
            raise StoreError('input')
        if 'tenant_id' in self.store._columns[table] and table != 'tenants':
            if self.scope is None:
                if table in ('browser_sessions', 'command_receipts'):
                    return 'tenant_id IS NULL', ()
                raise StoreError('scope')
            return ('tenant_id=? AND revoked_at IS NULL' if table == 'tenant_members' else 'tenant_id=?'), (self.scope,)
        if self.scope is not None:
            if table != 'users':
                raise StoreError('scope')
            return 'user_id IN (SELECT user_id FROM tenant_members WHERE tenant_id=? AND revoked_at IS NULL)', (self.scope,)
        return '1=1', ()

    def scan(self, table):
        where, params = self._where(table)
        return self.store._immutable_rows(
            f'SELECT * FROM {table} WHERE {where} ORDER BY {",".join(self.store._keys[table])}', params)

    def space_setup_recipients(self, creator_id, query):
        """Return a bounded directory projection, without scanning grant details."""
        user_scope, user_args = self._where('users')
        group_scope, group_args = self._where('groups')
        if self.scope is None or type(query) is not str or not 2 <= len(query) <= 100:
            raise StoreError('input')
        pattern = '%' + query.replace('!', '!!').replace('%', '!%').replace('_', '!_') + '%'
        return self.store._immutable_rows(
            "SELECT kind,id,name FROM ("
            " SELECT 'user' AS kind,user_id AS id,COALESCE(NULLIF(display_name,''),email) AS name"
            f" FROM users WHERE {user_scope} AND status='active' AND user_id<>?"
            " AND (LOWER(COALESCE(display_name,'')) LIKE LOWER(?) ESCAPE '!' OR LOWER(email) LIKE LOWER(?) ESCAPE '!')"
            " UNION ALL SELECT 'group',group_id,name"
            f" FROM groups WHERE {group_scope} AND status='active' AND LOWER(name) LIKE LOWER(?) ESCAPE '!'"
            ") AS recipients ORDER BY LOWER(name),kind,id LIMIT 21",
            (*user_args, creator_id, pattern, pattern, *group_args, pattern))

    def space_setup_group_memberships(self, user_ids):
        if not user_ids:
            return ()
        if self.scope is None or not self.active[0] or len(user_ids) > 20:
            raise StoreError('input')
        placeholders = ','.join('?' for _ in user_ids)
        return self.store._immutable_rows(
            "SELECT m.member_id,m.group_id FROM group_members m JOIN groups g"
            " ON g.group_id=m.group_id AND g.tenant_id=m.tenant_id"
            f" WHERE m.tenant_id=? AND m.member_kind='user' AND g.status='active' AND m.member_id IN ({placeholders})"
            " ORDER BY m.member_id,m.group_id", (self.scope, *user_ids))

    def _key(self, table, key):
        if (type(key) is not tuple or len(key) != len(self.store._keys[table])
                or any(type(v) is not self.store._columns[table][k] for k, v in zip(self.store._keys[table], key))):
            raise StoreError('input')

    def get(self, table, key):
        where, params = self._where(table)
        self._key(table, key)
        row = self.store._db.execute(f'SELECT * FROM {table} WHERE {where} AND ' +
                                     ' AND '.join(f'{k}=?' for k in self.store._keys[table]), (*params, *key)).fetchone()
        return MappingProxyType(dict(row)) if row else None


class _Commands(_Queries):
    def set_instance_id(self, value):
        set_instance_id(self, value)

    def set_auth_mode(self, mode):
        set_auth_mode(self, mode)

    def set_default_tenant(self, tenant_id):
        set_default_tenant(self, tenant_id)

    def consume_totp_step(self, user_id, step):
        consume_totp_step(self, user_id, step)

    def put(self, table, row, *, expected_authorization_id=None):
        if table == 'core_lease':
            raise StoreError('constraint')
        self._where(table)
        if table == 'tenant_members' and isinstance(row, Mapping) and 'revoked_at' not in row:
            row = dict(row, revoked_at=None)
        if table == 'browser_sessions' and isinstance(row, Mapping) and 'operator_sign_in_required' not in row:
            row = dict(row, operator_sign_in_required=0)
        columns, keys = self.store._columns[table], self.store._keys[table]
        if table == 'users' and isinstance(row, Mapping) and 'display_name' not in row:
            prior = self.get('users', (row.get('user_id'),))
            row = dict(row, display_name=None if prior is None else prior['display_name'])
        if table == 'credentials' and isinstance(row, Mapping) and 'description' not in row:
            prior = self.get('credentials', (row.get('credential_id'),))
            row = dict(row, description=None if prior is None else prior['description'])
        if table == 'spaces' and isinstance(row, Mapping):
            prior = self.get('spaces', (row.get('space_id'),))
            same_space = prior is not None and row.get('created_at') == prior['created_at']
            row = {'mesh_bound': 0 if prior is None else prior['mesh_bound'],
                   'mesh_transition_id': None if prior is None else prior['mesh_transition_id'],
                   'mid_file_threshold_bytes': prior['mid_file_threshold_bytes'] if same_space else None,
                   'mid_archive_enabled': prior['mid_archive_enabled'] if same_space else None} | dict(row)
        if not isinstance(row, Mapping) or set(row) != set(columns) or any(v is not None and type(v) is not columns[k] for k, v in row.items()):
            raise StoreError('input')
        if any(not canonical_utc(v) for k, v in row.items() if k.endswith(('_at', '_until')) or k in ('not_after', 'original_not_after')):
            raise StoreError('input')
        if table != 'tenants' and 'tenant_id' in row and row['tenant_id'] != self.scope or self.scope is not None and table == 'users':
            raise StoreError('scope')
        existing = self.store._db.execute(f'SELECT * FROM {table} WHERE ' + ' AND '.join(f'{k}=?' for k in keys),
                                          tuple(row[k] for k in keys)).fetchone()
        if existing and table != 'tenants' and 'tenant_id' in row and existing['tenant_id'] != self.scope:
            raise StoreError('scope')
        validate_put(self.store, table, row, existing, expected_authorization_id)
        if existing and table == 'publication_revisions' and dict(existing) != dict(row):
            raise StoreError('constraint')
        self.store._pending.setdefault((table, tuple(row[k] for k in keys)), digest(dict(existing) if existing else None))
        updates = ','.join(f'{k}=excluded.{k}' for k in columns if k not in keys)
        self.store._db.execute(f'INSERT INTO {table} ({",".join(columns)}) VALUES ({",".join("?" for _ in columns)}) '
                              f'ON CONFLICT ({",".join(keys)}) DO UPDATE SET {updates}', tuple(row[k] for k in columns))

    def delete(self, table, key):
        if table == 'core_lease':
            raise StoreError('constraint')
        self._where(table)
        self._key(table, key)
        if self.scope is not None and table == 'users':
            raise StoreError('scope')
        if table in ('publication_revisions', 'legacy_imports'):
            raise StoreError('constraint')
        existing = self.get(table, key)
        if existing is not None:
            validate_delete(self.store, table, existing)
            key = tuple(existing[k] for k in self.store._keys[table])
            self.store._pending.setdefault((table, key), digest(dict(existing)))
            self.store._db.execute(f'DELETE FROM {table} WHERE ' + ' AND '.join(f'{k}=?' for k in self.store._keys[table]), key)



class Repository(AuditOperations):
    @property
    def deployment_id(self):
        return self._deployment_id

    def _setup(self, deployment_id, columns, keys, schema_version=AUTHORITY_SCHEMA_VERSION):
        try:
            if str(UUID(deployment_id)) != deployment_id:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise StoreError('input') from None
        self._deployment_id, self._columns, self._keys = deployment_id, columns, keys
        self.schema_version = schema_version
        self._context = ContextVar(f'authority-{id(self)}', default=None)
        self._effect_window = None
        self._refresh_lock = Lock()
        self._checkpoint_path = None  # #3433: only Core's configured stores shorten verification

    @property
    def _db(self):
        context = self._context.get()
        if context is None:
            raise StoreError('conflict')
        return context[0]

    @property
    def _pending(self):
        return self._context.get()[1]

    @contextmanager
    def _session(self, write=False):
        if self._context.get() is not None:
            raise StoreError('conflict')
        with self._connection(write) as db:
            token = self._context.set((db, {}, None, set(), None))
            try:
                yield db
            finally:
                self._context.reset(token)

    @property
    def store_version(self):
        if self._context.get() is not None:
            row = self._db.execute('SELECT deployment_id,schema_version,store_version FROM deployment WHERE singleton=1').fetchone()
            if row is None or tuple(row)[:2] != (self._deployment_id, self.schema_version):
                raise StoreError('audit')
            return row['store_version']
        return self.read(None, lambda q: q.store_version)

    def _immutable_rows(self, sql, params):
        return tuple(MappingProxyType(dict(r)) for r in self._db.execute(sql,params))

    def _row(self, table, key):
        if table == '_instance_id' and key == (1,):
            value = self._db.execute('SELECT instance_id FROM deployment WHERE singleton=1').fetchone()[0]
            return {'instance_id': value} if value else None
        if table == '_auth_mode' and key == (1,):
            row = self._db.execute('SELECT auth_mode,auth_mode_epoch FROM deployment WHERE singleton=1').fetchone()
            return {'auth_mode': row[0], 'auth_mode_epoch': row[1]}
        if table == '_default_tenant' and key == (1,):
            value = self._db.execute('SELECT default_tenant_id FROM deployment WHERE singleton=1').fetchone()[0]
            return None if value is None else {'default_tenant_id': value}
        row = self._db.execute(f'SELECT * FROM {table} WHERE ' + ' AND '.join(f'{k}=?' for k in self._keys[table]), key).fetchone()
        return dict(row) if row else None

    def _prepare_effects(self):
        # Wait before opening the snapshot so simultaneous cold reads share
        # the completed rebuild, including after a retention batch.
        with self._refresh_lock, self._session():
            return effect_window.refresh(self)

    def uncommitted_worker_attempts(self):
        """Attempted memory writes that no committed row settles, oldest first (#4310).

        The effect window, which the first job claim needs anyway, narrows the
        trail in one pass; what it keeps for a doubtful commit is left to that
        claim, which refuses the space.
        """
        window = self._prepare_effects()
        target = ("CAST(a.detail AS json)->>'settles_event_id'" if self.dialect == 'postgres'
                  else "json_extract(a.detail,'$.settles_event_id')")
        def attempts(q):
            rows = []
            for group in batched(window.recheck, 400):
                rows.extend(q.store._immutable_rows(
                    "SELECT * FROM audit_events a WHERE a.outcome='attempted' AND a.event_id IN ("
                    + ','.join('?' for _ in group) + ') AND NOT EXISTS (SELECT 1 FROM audit_events c '
                    f"WHERE c.event_id={target} AND c.outcome='committed')", group))
            return tuple(sorted(rows, key=lambda row: row['seq']))
        return self.read(None, attempts)

    @contextmanager
    def _command_session(self, audit):
        if audit is None:
            with self._session():
                yield
            return
        action = audit.action
        settlement = action in ('mid.write', 'short.write') and audit.outcome != 'attempted'
        guarded = isinstance(action, str) and (
            action.startswith('job.') and action not in ('job.heartbeat', 'job.enqueue')
            or action in ('mid.write', 'short.write', 'mid.settle_operator', 'short.settle_operator')
            or action.startswith('mesh.') and action.endswith('.admit'))
        prepared = effect_window.prepared(self) if action in ('mid.write', 'short.write') else None
        for _ in range(4):
            # Settlement checks the attempt directly. Refreshing here would
            # validate that same attempt twice, before and during the append.
            window = self._effect_window if settlement else None
            if guarded and not settlement:
                window = prepared or self._prepare_effects()
            started = None
            try:
                with self._session(True) as db:
                    started = time.monotonic()
                    if window is not None:
                        # The cursor and compaction check include the tail. Refresh
                        # outside the lock only for a large delta, an operator
                        # decision or a changed prefix. Never replay a callback.
                        window = effect_window.reconcile(db, window)
                        # Never discard evidence of an already performed effect
                        # due to contention. Use the original checks in that case.
                        if window is None and not settlement:
                            if prepared is not None:
                                raise StoreError('write_pending')
                            continue
                    token = effect_window.CURRENT.set((db, window))
                    try:
                        yield
                    finally:
                        effect_window.CURRENT.reset(token)
                    return
            finally:
                if started is not None and (elapsed := time.monotonic() - started) > 1:
                    logging.getLogger(__name__).warning('Slow authority writer action=%.64r seconds=%.3f', action, elapsed)
        raise StoreError('conflict')

    def _run(self, scope, callback, write=False, expected=None, audit=None, operational=False):
        if scope is not None and type(scope) is not str or write and type(audit) is not Audit:
            raise StoreError('input')
        active = [True]
        try:
            with self._command_session(audit):
                before = self.store_version
                if write and not operational and (type(expected) is not int or expected != before):
                    raise StoreError('conflict')
                head = self._head()
                seq = head['seq'] if head else 0
                if operational:
                    audit = replace(audit, at_utc=fence_audit_clock(self._db, audit.at_utc))
                self._context.set((self._db, self._pending, audit.at_utc if audit is not None else None, self._deleted_records, audit))
                result = callback((_Commands if write else _Queries)(self, scope, active))
                if operational:
                    audit = replace(audit, at_utc=self._transaction_at)
                if write:
                    self._validate_links()
                    if operational:
                        audit = operational_audit(self, audit)
                    else:
                        self._db.execute('UPDATE deployment SET store_version=store_version+1 WHERE singleton=1')
                if audit is not None:
                    self._append(audit, before, self.store_version)
                    tail = self._db.execute('SELECT seq,event_id,prev_hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
                    # Refuse a broken/omitted append even if an internal override returned normally.
                    if (tail is None or tail['seq'] != seq+1 or tail['event_id'] != audit.event_id
                            or tail['prev_hash'] != (head['hash'] if head else self._deployment_id)
                            or self.store_version != before + int(write and not operational)):
                        raise StoreError('audit')
                return result
        finally:
            active[0] = False

    def read(self, scope, query):
        return self._run(scope, query)

    def transact(self, scope, expected_version, audit, command):
        return self._run(scope, command, True, expected_version, audit)

    def _core_lease_transaction(self, action, owner, term, now, lease_seconds, quarantine_seconds):
        from .core_lease import mutate_core_lease
        with self._session(True) as db:
            return mutate_core_lease(db, action, owner, term, now, lease_seconds, quarantine_seconds)

    def append_audit_checked(self, audit, check, *, fence=None):
        if type(audit) is not Audit or not callable(check):
            raise StoreError('input')
        token = AUDIT_FENCE.set(fence)
        try:
            def guarded(q):
                if fence is not None:
                    validate_memory_fence(q.store._db, audit, fence)
                return check(q)
            self._run(None, guarded, audit=audit)
        finally:
            AUDIT_FENCE.reset(token)

    def operational_transact(self, audit, command):
        return self._run(None, command, True, audit=audit, operational=True)

    def append_audit(self, audit, *, fence=None):
        if type(audit) is not Audit:
            raise StoreError('input')
        token = AUDIT_FENCE.set(fence)
        try:
            self._run(None, lambda q: validate_memory_fence(q.store._db, audit, fence)
                      if fence is not None else None, audit=audit)
        finally:
            AUDIT_FENCE.reset(token)

    def append_takeover_audit(self, audit, *, owner, term):
        if type(audit) is not Audit:
            raise StoreError('input')
        token = AUDIT_FENCE.set(('takeover', owner, term))
        try:
            self._run(None, lambda q: validate_takeover_fence(q.store._db, audit, owner, term), audit=audit)
        finally:
            AUDIT_FENCE.reset(token)

    def verify_audit(self, *, full=False):
        """Verify the store; ``full`` ignores the verification checkpoint (#3433)."""
        with self._session():
            return self._verify_current(full=full)

    def _set_operational_time(self, at_utc):
        db, pending, _, deleted, audit = self._context.get()
        self._context.set((db, pending, at_utc, deleted, audit))

    @property
    def _transaction_at(self):
        return self._context.get()[2]

    @property
    def _transaction_audit(self):
        return self._context.get()[4]

    @property
    def _deleted_records(self):
        return self._context.get()[3]

    def _empty(self):
        if self.store_version or self._checkpoint_metadata() != EMPTY_ANCHOR or any(self._db.execute(f'SELECT 1 FROM {t} LIMIT 1').fetchone()
                                     for t in (*self._columns, 'audit_events')):
            raise StoreError('snapshot')

    def _validate_links(self, full=False):
        def rows(table):
            if full:
                return [dict(r) for r in self._db.execute(f'SELECT * FROM {table}')]
            result = [r for t, k in self._pending if t == table and (r := self._row(t, k)) is not None]
            if table == 'grants':
                subjects = {'tenant_members':'user','agents':'agent','groups':'group'}
                scopes = {'spaces':'space','projects':'project','groups':'group'}
                for t,k in self._pending:
                    if t in subjects:
                        result += [dict(r) for r in self._db.execute(
                            'SELECT * FROM grants WHERE subject_kind=? AND subject_id=?', (subjects[t],k[-1]))]
                    if t in scopes:
                        result += [dict(r) for r in self._db.execute(
                            'SELECT * FROM grants WHERE scope_kind=? AND scope_id=?', (scopes[t],k[0]))]
            if table == 'oauth_grants':
                references = {'browser_sessions':('session_id',), 'credentials':('resulting_credential_id',),
                              'oauth_grants':('family_id','parent_id','replacement_id')}
                for t,k in self._pending:
                    for field in references.get(t, ()):
                        result += [dict(r) for r in self._db.execute(f'SELECT * FROM oauth_grants WHERE {field}=?', k)]
            if table == 'browser_sessions':
                for t, k in self._pending:
                    if t == 'oidc_bindings':
                        result += [dict(r) for r in self._db.execute('SELECT * FROM browser_sessions WHERE connection_id=? AND subject=?', k)]
                    if t == 'browser_sessions':
                        result += [dict(r) for r in self._db.execute('SELECT * FROM browser_sessions WHERE parent_session_id=?', k)]
            return result
        def require(table, key, value, tenant):
            if not self._db.execute(f'SELECT 1 FROM {table} WHERE {key}=? AND tenant_id IS NOT DISTINCT FROM ?', (value, tenant)).fetchone():
                raise StoreError('constraint')
        validate_extensions(self, full)
        for r in rows('grants'):
            table, key = {'user': ('tenant_members', 'user_id'), 'agent': ('agents', 'agent_id'), 'group': ('groups', 'group_id')}[r['subject_kind']]
            require(table, key, r['subject_id'], r['tenant_id'])
            if (not full and ('grants', (r['grant_id'],)) in self._pending
                    and r['subject_kind'] == 'user' and r['revoked_at'] is None and not self._db.execute(
                    'SELECT 1 FROM tenant_members WHERE tenant_id=? AND user_id=? AND revoked_at IS NULL',
                    (r['tenant_id'], r['subject_id'])).fetchone()):
                raise StoreError('constraint')
            table, key = {'space': ('spaces', 'space_id'), 'project': ('projects', 'project_id'), 'group': ('groups', 'group_id')}[r['scope_kind']]
            require(table, key, r['scope_id'], r['tenant_id'])
        for r in rows('oauth_grants'):
            for field, table, key in [('session_id', 'browser_sessions', 'session_id'), ('family_id', 'oauth_grants', 'grant_id'),
                                      ('parent_id', 'oauth_grants', 'grant_id'), ('replacement_id', 'oauth_grants', 'grant_id'),
                                      ('resulting_credential_id', 'credentials', 'credential_id')]:
                if r[field] is not None:
                    require(table, key, r[field], r['tenant_id'])
        for r in rows('browser_sessions'):
            if r['parent_session_id'] is not None:
                parent = self._db.execute('SELECT user_id,original_not_after,auth_profile FROM browser_sessions WHERE session_id=?',
                                          (r['parent_session_id'],)).fetchone()
                if (not parent or parent['user_id'] != r['user_id'] or parent['auth_profile'] != r['auth_profile']
                        or r['original_not_after'] > parent['original_not_after']):
                    raise StoreError('constraint')
            if r['connection_id'] is not None and not self._db.execute(
                    'SELECT 1 FROM oidc_bindings WHERE connection_id=? AND subject=? AND user_id=?',
                    (r['connection_id'], r['subject'], r['user_id'])).fetchone():
                raise StoreError('constraint')


    def snapshot(self):
        from .snapshot import capture
        return capture(self)

    def restore(self, snapshot):
        from .snapshot import restore
        return restore(self, snapshot)

    async def aread(self, scope, query):
        import asyncio
        return await asyncio.to_thread(self.read, scope, query)

    async def atransact(self, scope, expected_version, audit, command):
        """Cancellation waits for the thread's definite commit/rollback outcome."""
        import asyncio
        task = asyncio.create_task(asyncio.to_thread(self.transact, scope, expected_version, audit, command))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            await task
            raise


def _maintenance_credential(store, audit, tenant_id):
    return bool(audit is not None and audit.actor_kind == 'agent' and audit.credential_kind == 'internal'
        and store._db.execute("SELECT 1 FROM credentials c JOIN agent_operator_grants g ON g.agent_id=c.principal_id "
            "JOIN agents a ON a.agent_id=c.principal_id JOIN tenants t ON t.tenant_id=c.tenant_id "
            "WHERE c.credential_id=? AND c.tenant_id=? AND c.principal_id=? AND c.kind='internal' "
            "AND c.revoked_at IS NULL AND (c.not_after IS NULL OR c.not_after>?) "
            "AND g.origin IN ('install','import_1_6') AND g.revoked_at IS NULL AND a.kind='system' AND a.status='active' AND t.status='active'",
            (audit.credential_id, tenant_id, audit.actor_id, audit.at_utc)).fetchone())


def next_audit_seq(store):
    tail = store._db.execute('SELECT max(seq) FROM audit_events').fetchone()[0] or 0
    anchor = store._db.execute('SELECT audit_anchor_seq FROM deployment WHERE singleton=1').fetchone()[0]
    return max(tail, anchor) + 1


def agent_prepare_event(q, space_id, incarnation):
    """Return the actor of an exact agent preparation, if its audit is retained."""
    if not q.active[0] or q.scope is not None:
        raise StoreError('scope')
    return q.store._db.execute(
        "SELECT actor_id,credential_id FROM audit_events WHERE action='space_prepare' "
        "AND target_kind='space' AND target_id=? AND at_utc=? AND actor_kind='agent' "
        "AND credential_kind='credential' AND outcome='success' ORDER BY seq DESC LIMIT 1",
        (space_id, incarnation)).fetchone()


def local_prepare_events(q, space_id):
    """Return retained local preparation proofs inside the caller's store view."""
    if not q.active[0] or q.scope is not None:
        raise StoreError('scope')
    return q.store._db.execute("SELECT * FROM audit_events WHERE action='space_prepare' AND target_kind='space' "
        "AND target_id=? AND credential_kind='local_declared' AND outcome='success' ORDER BY seq DESC", (space_id,)).fetchall()


def space_success_events_after(q, space_id, sequence):
    """Read a space's audit suffix in the current authority view."""
    if not q.active[0] or q.scope is not None:
        raise StoreError('scope')
    if q.store._checkpoint_metadata()['audit_anchor_seq'] > sequence:
        raise StoreError('conflict')
    return q.store._immutable_rows(
        "SELECT action,detail,at_utc FROM audit_events WHERE target_kind='space' "
        "AND target_id=? AND seq>? AND outcome='success' ORDER BY seq", (space_id, sequence))


def latest_mode_transition(q):
    if not q.active[0] or q.scope is not None:
        raise StoreError('scope')
    row = q.store._db.execute("SELECT detail FROM audit_events WHERE action='authority.auth_mode' ORDER BY seq DESC LIMIT 1").fetchone()
    return None if row is None else row[0]


def _agent_space_grantee(store, audit, row):
    credential = store._db.execute(
        'SELECT kind,principal_id,revoked_at,not_after FROM credentials WHERE credential_id=? AND tenant_id=?',
        (audit.credential_id, row['tenant_id'])).fetchone()
    if (credential is None or credential['principal_id'] != audit.actor_id or credential['revoked_at'] is not None
            or credential['not_after'] is not None and credential['not_after'] <= audit.at_utc):
        return False
    if credential['kind'] == 'agent' and row['level'] == 'manage':
        if row['subject_kind'] == 'agent':
            return row['subject_id'] == audit.actor_id
        agent = store._db.execute('SELECT owner_user_id FROM agents WHERE agent_id=? AND tenant_id=?',
                                  (audit.actor_id, row['tenant_id'])).fetchone()
        return agent is not None and row['subject_kind'] == 'user' and row['subject_id'] == agent['owner_user_id']
    access = store._db.execute(
        'SELECT user_id FROM claude_access WHERE credential_id=? AND tenant_id=? AND agent_id=?',
        (audit.credential_id, row['tenant_id'], audit.actor_id)).fetchone()
    return (access is not None and row['level'] == 'write'
            and row['subject_kind'] == 'user' and row['subject_id'] == access['user_id'])


AUTO_CONSOLIDATION_MAX_THRESHOLD = 2**53 - 1  # the creation-time bound of the space's MID threshold
AUTO_CONSOLIDATION_WRITERS = ('automatic_policy_configure', 'automatic_policy_stop')


def check_auto_consolidation_put(store, row):
    """#3721: a space's automatic consolidation override, written by its manager or an operator's stop.

    The row names the active incarnation of a space of its own tenant, at the transaction's instant.
    A manager (`automatic_policy_configure`, a user session) sets any threshold; an operator's stop
    (`automatic_policy_stop`) only writes 0. No other command, agent or system writes it.
    """
    audit = store._transaction_audit
    threshold = row['threshold']
    if (type(threshold) is not int or not 0 <= threshold <= AUTO_CONSOLIDATION_MAX_THRESHOLD
            or not canonical_utc(row['space_incarnation']) or row['space_incarnation'] is None):
        raise StoreError('input')
    if (audit is None or audit.actor_kind != 'user' or audit.action not in AUTO_CONSOLIDATION_WRITERS
            or audit.target_kind != 'space' or audit.target_id != row['space_id']
            or audit.action == 'automatic_policy_stop' and threshold != 0
            or row['updated_at'] != store._transaction_at):
        raise StoreError('constraint')
    space = store._db.execute('SELECT created_at,retired_at,status FROM spaces WHERE tenant_id=? AND space_id=?',
                              (row['tenant_id'], row['space_id'])).fetchone()
    if (not space or space['status'] != 'active' or space['retired_at'] is not None
            or space['created_at'] != row['space_incarnation']):
        raise StoreError('constraint')


def _check_merged_binding(store, row, existing):
    """#2747: an operator's merge points the retired account's binding at its successor's dedicated agent.

    The retired account is the audit target. An account merged into it earlier moves with it, so its address
    keeps resolving to the surviving account.
    """
    audit, tenant = store._transaction_audit, row['tenant_id']
    source, successor = audit.target_id, json.loads(audit.detail).get('into_user_id')
    follows = existing is not None and existing['agent_id'] == claude_agent_id(tenant, source)
    retired = store._row('users', (row['user_id'],))
    if ((audit.actor_kind, audit.credential_kind, audit.target_kind, audit.outcome) != ('user', 'session', 'user', 'success')
            or successor in (source, row['user_id']) or row['user_id'] != source and not follows
            or row['agent_id'] != claude_agent_id(tenant, successor) or row['enabled'] != 1
            or retired is None or retired['status'] != 'deleted'
            or row['revision'] != (1 if existing is None else existing['revision'] + 1)):
        raise StoreError('constraint')


def validate_put(store, table, row, existing, expected_authorization_id=None):
    """Wave-1 durable-record guards, shared by fake and SQL backends."""
    if table == 'claude_provisioned_users':
        audit = store._transaction_audit
        if (existing is not None or audit is None or audit.action != 'claude_oauth_issue'
                or audit.outcome != 'success'
                or store._pending.get(('users', (row['user_id'],))) != digest(None)
                or store._pending.get(('tenant_members', (row['tenant_id'], row['user_id']))) != digest(None)):
            raise StoreError('constraint')
    if table == 'claude_tenant_trust':
        audit = store._transaction_audit
        if (audit is None or (audit.action, audit.actor_kind, audit.credential_kind, audit.target_kind, audit.target_id)
                != ('claude_trust_set', 'user', 'session', 'tenant', row['tenant_id'])
                or row['revision'] != (1 if existing is None else existing['revision'] + 1)):
            raise StoreError('constraint')
    if table == 'claude_tenant_domains':
        # #2778: only the offline operator command sets a tenant's Claude domains.
        audit = store._transaction_audit
        try:
            claude_domains(row['allowed_email_domains'])
        except ValueError:
            raise StoreError('constraint') from None
        if (audit is None or (audit.action, audit.actor_kind, audit.credential_kind, audit.target_kind, audit.target_id,
                              audit.outcome)
                != ('claude_domains_set', 'system', 'system', 'tenant', row['tenant_id'], 'success')
                or row['revision'] != (1 if existing is None else existing['revision'] + 1)):
            raise StoreError('constraint')
    if table == 'oauth_dcr_profiles':
        # #2655: only a deployment operator's audited Portal action writes a tenant's hosted DCR profile.
        audit = store._transaction_audit
        try:
            dcr_clients(row['clients'])
        except ValueError:
            raise StoreError('constraint') from None
        if (audit is None or (audit.action, audit.actor_kind, audit.credential_kind, audit.target_kind, audit.target_id,
                              audit.outcome)
                != ('oauth_dcr_profile_set', 'user', 'session', 'tenant', row['tenant_id'], 'success')
                or row['revision'] != (1 if existing is None else existing['revision'] + 1)):
            raise StoreError('constraint')
    merge = table == 'claude_agent_bindings' and store._transaction_audit is not None \
        and store._transaction_audit.action == USER_MERGE_ACTION
    if merge:
        _check_merged_binding(store, row, existing)
    elif table in ('claude_verified_emails', 'claude_agent_bindings', 'claude_replays', 'claude_access'):
        audit = store._transaction_audit
        action = {'claude_verified_emails': 'browser_login', 'claude_agent_bindings': 'claude_oauth_issue',
                  'claude_replays': 'claude_oauth_issue', 'claude_access': 'claude_oauth_issue'}[table]
        if audit is None or audit.action != action or audit.outcome != 'success':
            raise StoreError('constraint')
        if table == 'claude_agent_bindings' and (
                (audit.actor_kind, audit.actor_id, audit.credential_kind, audit.target_kind, audit.target_id)
                != ('agent', row['agent_id'], 'credential', 'credential', audit.credential_id)
                or row['enabled'] != 1 or row['revision'] != (1 if existing is None else existing['revision'] + 1)):
            raise StoreError('constraint')
        if table == 'claude_verified_emails' and audit.target_id != row['user_id']:
            raise StoreError('constraint')
        if table in ('claude_replays', 'claude_access') and existing is not None:
            raise StoreError('conflict')
        if table == 'claude_access' and (audit.target_id != row['credential_id'] or audit.actor_id != row['agent_id']):
            raise StoreError('constraint')
    if table in ('space_maintenance', 'tenant_maintenance'):
        audit = store._transaction_audit
        try:
            from hivemind_identity.values import canonical_uuid
            canonical_uuid(row['operation_id'])
            detail = json.loads(audit.detail) if audit is not None else None
            if type(detail) is not dict or detail.get('operation_id') != row['operation_id'] or detail.get('reason') != row['reason'] or detail.get('mode') != row['mode']:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise StoreError('constraint') from None
        target_kind = 'space' if table == 'space_maintenance' else 'tenant'
        target_id = row['space_id'] if table == 'space_maintenance' else row['tenant_id']
        target_matches = audit is not None and ((audit.target_kind, audit.target_id) == (target_kind, target_id)
                         or (table == 'space_maintenance' and (audit.target_kind, audit.target_id) == ('tenant', row['tenant_id'])))
        if (audit is None or audit.action != 'maintenance.pause' or audit.actor_kind != 'agent'
                or audit.actor_id != row['paused_by'] or not target_matches
                or (not existing and audit.at_utc != row['paused_at'])
                or (not existing and row['paused_seq'] != next_audit_seq(store))
                or row['mode'] not in ('background', 'all', 'cutover') or not row['reason'] or len(row['reason']) > 256
                or not _maintenance_credential(store, audit, row['tenant_id'])):
            raise StoreError('constraint')
        if existing and (any(row[k] != existing[k] for k in row if k != 'mode')
                or audit.at_utc < row['paused_at'] or ('background', 'all', 'cutover').index(row['mode']) <=
                ('background', 'all', 'cutover').index(existing['mode'])):
            raise StoreError('constraint')
    if table == 'spaces':
        audit = store._transaction_audit
        old = None if existing is None else existing['mesh_transition_id']
        new = row['mesh_transition_id']
        if new is not None and new != old:
            if (audit is None or new != audit.event_id or not audit.action.startswith('mesh.')
                    or not audit.action.endswith('.admit') or audit.outcome != 'admitted'
                    or audit.target_kind != 'space' or audit.target_id != row['space_id']):
                raise StoreError('constraint')
            try:
                detail = json.loads(audit.detail)
                if (type(detail) is not dict or detail.get('supersedes_event_id') != old
                        or detail.get('space_id') != row['space_id'] or detail.get('space_incarnation') != row['created_at']):
                    raise ValueError
            except (ValueError, TypeError):
                raise StoreError('constraint') from None
        if row['mesh_bound'] == 1 and (existing is None or existing['mesh_bound'] == 0) and new is None:
            allowed = ('authority.mesh_inventory', 'authority.auth_mode') if existing else ('import_v2',)
            if (audit is None or audit.action not in allowed or audit.actor_kind != 'system'
                    or audit.target_kind != 'deployment' or audit.target_id != store._deployment_id):
                raise StoreError('constraint')
        if old is not None and new is None or existing and existing['mesh_bound'] == 1 and row['mesh_bound'] == 0:
            if (old is None or audit is None or not audit.action.startswith('mesh.')
                    or not audit.action.endswith('.reconcile') or audit.outcome != 'committed'
                    or audit.target_kind != 'space' or audit.target_id != row['space_id']
                    or json.loads(audit.detail).get('settles_event_id') != old):
                raise StoreError('constraint')
    if table == 'agent_operator_grants' and (row['origin'] == 'install' or existing and existing['origin'] == 'install'):
        audit = store._transaction_audit
        if existing:
            if (row['origin'] != 'install' or row['agent_id'] != existing['agent_id']
                    or row['created_by'] != existing['created_by']
                    or existing['revoked_at'] is not None and row['revoked_at'] != existing['revoked_at']):
                raise StoreError('constraint')
        elif (audit is None or audit.action not in ('install', 'import_v2') or audit.actor_kind != 'system'
              or audit.target_kind != 'deployment' or audit.target_id != store._deployment_id
              or row['created_by'] is not None or row['revoked_at'] is not None
              or ('agents', (row['agent_id'],)) not in store._pending
              or not store._db.execute("SELECT 1 FROM credentials WHERE principal_id=? AND kind='internal'",
                                       (row['agent_id'],)).fetchone()):
            raise StoreError('constraint')
    if table == 'audit_bindings':
        from .export import StorageAuditSink
        audit = store._transaction_audit
        try:
            StorageAuditSink(None, prefix=row['prefix'])
            if (row['prefix'] == '_system/audit/' or audit is None or audit.action != 'authority.restore'
                    or audit.actor_kind != 'system' or audit.target_kind != 'deployment'
                    or audit.target_id != store._deployment_id or row['restored_at'] != audit.at_utc):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            raise StoreError('constraint') from None
    if table == 'worker_lease':
        now = store._transaction_at
        if (not row['worker_id'] or not canonical_utc(now) or now is None
                or not canonical_utc(row['not_before']) or row['not_before'] is None
                or not canonical_utc(row['last_clock_at']) or row['last_clock_at'] is None
                or row['lease_until'] is None or row['lease_until'] <= now):
            raise StoreError('constraint')
        if existing:
            if row['term'] == existing['term']:
                if (row['worker_id'] != existing['worker_id'] or existing['lease_until'] <= now
                        or row['lease_until'] < existing['lease_until'] or row['not_before'] != existing['not_before']
                        or row['last_clock_at'] < existing['last_clock_at']):
                    raise StoreError('constraint')
            elif (row['term'] != existing['term'] + 1 or existing['lease_until'] > now
                  or _datetime.fromisoformat(row['not_before']) < max(
                      _datetime.fromisoformat(existing['lease_until']) + _timedelta(seconds=WORKER_EFFECT_TIMEOUT_SECONDS),
                      _datetime.fromisoformat(existing['not_before']))):
                raise StoreError('constraint')
        elif row['term'] != 1 or row['not_before'] < now:
            raise StoreError('constraint')
    if table == 'jobs':
        if existing:
            try:
                before = json.loads(existing['payload'])
            except (ValueError, TypeError):
                before = None  # Historical opaque rows are not interpreted as durable jobs.
            if type(before) is dict and {'created_at', 'work'} <= before.keys():
                try:
                    after = json.loads(row['payload'])
                    if (type(after) is not dict or after.get('created_at') != before['created_at']
                            or after.get('analytics_generation') != before.get('analytics_generation')):
                        raise ValueError
                    if 'inference_budget' in before:
                        from .inference_budget import validate_transition
                        validate_transition(before['inference_budget'], after.get('inference_budget'),
                            before_sources=before.get('inference_sources'), after_sources=after.get('inference_sources'))
                    elif 'inference_budget' in after:
                        from .inference_budget import empty_budget, validate
                        if (existing['kind'] != 'consolidation' or existing['state'] != 'queued'
                                or existing['attempts'] != 0 or row['state'] != 'running'
                                or row['attempts'] != 1 or validate(after['inference_budget']) != empty_budget()
                                or 'inference_sources' in after):
                            raise ValueError
                    if 'continuation' in before:
                        from .consolidation_continuation import validate_transition
                        validate_transition(before['continuation'], after.get('continuation'), row['space_id'])
                    elif 'continuation' in after:
                        from .consolidation_continuation import empty, validate
                        if (existing['kind'] != 'consolidation' or existing['state'] != 'queued'
                                or existing['attempts'] != 0 or row['state'] != 'running' or row['attempts'] != 1
                                or type(before['work'].get('identity')) is not dict
                                or validate(after['continuation'], row['space_id']) != empty()):
                            raise ValueError
                    if (existing['state'] == row['state'] == 'running'
                            and existing['lease_owner'] == row['lease_owner']
                            and existing['lease_term'] == row['lease_term']
                            and (not canonical_utc(after.get('last_clock_at'))
                                 or after['last_clock_at'] < before['last_clock_at'])):
                        raise ValueError
                    if after.get('work') != before['work']:
                        from .jobs import JobRepository
                        result = after.get('result')
                        if (row['state'] != 'succeeded' or existing['state'] != 'running'
                                or result is not None and (type(result) is not dict
                                    or result != JobRepository._safe_result(result, row, before['work']))
                                or after.get('work') != JobRepository._completed_work(before['work'], result)):
                            raise ValueError
                except (ValueError, TypeError):
                    raise StoreError('constraint') from None
        if (existing and existing['state'] in ('queued', 'running')
                and row['state'] in ('succeeded', 'failed', 'dead_letter')
                and receipt_audit_count(store._db, None, row['space_id'], '1970-01-01T00:00:00.000000Z',
                                        outcomes=('attempted', 'uncertain'), unsettled_only=True, job_id=row['job_id'])[0]):
            raise StoreError('constraint')
        if row['state'] == 'running':
            if not row['lease_owner'] or row['lease_until'] is None or row['lease_term'] < 1:
                raise StoreError('constraint')
        elif row['lease_owner'] is not None or row['lease_until'] is not None:
            raise StoreError('constraint')
        if existing and (existing['state'] in ('succeeded', 'failed', 'dead_letter') and dict(row) != dict(existing)
                         or any(row[k] != existing[k] for k in ('tenant_id', 'space_id', 'kind', 'enqueue_seq'))
                         or row['lease_term'] < existing['lease_term']
                         or row['attempts'] < existing['attempts']
                         or row['lease_owner'] is not None and row['lease_owner'] != existing['lease_owner']
                         and row['lease_term'] <= existing['lease_term']):
            raise StoreError('conflict')
    if table == 'oidc_connections':
        import idna
        try:
            raw = row['allowed_email_domains']
            domains = json.loads(raw)
            if (type(domains) is not list or any(type(domain) is not str or not domain for domain in domains)
                    or domains != sorted(set(domains)) or raw != json.dumps(domains, ensure_ascii=True, separators=(',', ':'))
                    or any(idna.encode(domain, uts46=True, transitional=False, std3_rules=True).decode('ascii').lower() != domain
                           or domain.endswith('.') for domain in domains)):
                raise ValueError
        except (ValueError, TypeError, idna.IDNAError):
            raise StoreError('constraint') from None
    if table == 'agents' and existing is not None and is_claude_agent(existing):
        if (row['status'] != 'active' or row['kind'] != existing['kind']
                or row['owner_user_id'] != existing['owner_user_id']):
            raise StoreError('constraint')
    if table == 'agents' and existing and dict(existing) != dict(row) and row['revision'] != existing['revision'] + 1:
        raise StoreError('conflict')
    if table == 'browser_sessions' and existing and row['auth_profile'] != existing['auth_profile']:
        raise StoreError('constraint')
    if (table == 'local_credentials' and existing and row['totp_secret_enc'] == existing['totp_secret_enc']
            and row['last_totp_step'] < existing['last_totp_step']):
        raise StoreError('constraint')
    if table == 'local_challenges':
        import re
        from datetime import datetime, timedelta
        lifetime = timedelta(hours=24) if row['operation'] == 'setup' else timedelta(minutes=5)
        if (not row['sealed_ref'] or not re.fullmatch('[a-f0-9]{64}', row['sealed_sha256'] or '')
                or not re.fullmatch('sha256:[a-f0-9]{64}', row['secret_hash'] or '')
                or row['created_at'] is None or row['expires_at'] is None
                or not canonical_utc(row['created_at']) or not canonical_utc(row['expires_at'])
                or not existing and row['created_at'] != store._transaction_at
                or datetime.fromisoformat(row['expires_at']) > datetime.fromisoformat(row['created_at']) + lifetime
                or row['operation'] == 'setup' and datetime.fromisoformat(row['expires_at']) != datetime.fromisoformat(row['created_at']) + lifetime
                or not existing and (row['failed_attempts'] != 0 or row['revoked_at'] is not None)):
            raise StoreError('constraint')
        if existing and (any(row[k] != existing[k] for k in set(row) - {'consumed_at', 'failed_attempts', 'revoked_at'})
                or row['failed_attempts'] not in (existing['failed_attempts'], existing['failed_attempts'] + 1)
                or (existing['consumed_at'] is not None or existing['revoked_at'] is not None) and dict(row) != dict(existing)):
            raise StoreError('constraint')
        if row['revoked_at'] is not None and (not existing or existing['revoked_at'] is None):
            if (row['operation'] != 'setup' or row['consumed_at'] is not None or existing['consumed_at'] is not None
                    or not canonical_utc(row['revoked_at']) or row['revoked_at'] != store._transaction_at
                    or row['revoked_at'] < row['created_at']):
                raise StoreError('constraint')
        if row['consumed_at'] is not None and (not existing or existing['consumed_at'] is None):
            if (not existing or row['consumed_at'] != store._transaction_at or row['operation'] == 'setup'
                    and store._pending.get(('local_credentials', (row['user_id'],))) != digest(None)):
                raise StoreError('constraint')
        if (table, (row['challenge_id'],)) in store._deleted_records:
            raise StoreError('constraint')
    if table == 'oidc_bindings' and (row['linked_at'] is None or not canonical_utc(row['linked_at'])
            or existing and row['linked_at'] != existing['linked_at']):
        raise StoreError('constraint')
    if table == 'users' and existing and row['origin'] != existing['origin']:
        raise StoreError('constraint')
    if table in ('users', 'agents') and existing and existing['status'] == 'deleted' and dict(existing) != dict(row):
        raise StoreError('constraint')
    if table == 'credentials' and row['revoked_at'] is None:
        principal = store._db.execute('SELECT a.status,u.status AS owner_status FROM agents a LEFT JOIN users u ON u.user_id=a.owner_user_id WHERE a.tenant_id=? AND a.agent_id=?',
                                      (row['tenant_id'], row['principal_id'])).fetchone()
        if principal is None or principal['status'] == 'deleted' or principal['owner_status'] == 'deleted':
            raise StoreError('constraint')
    if table == 'groups' and existing and existing['status'] == 'deleted' and dict(existing) != dict(row):
        raise StoreError('constraint')
    if table == 'group_members':
        group = store._db.execute('SELECT status FROM groups WHERE tenant_id=? AND group_id=?',
                                  (row['tenant_id'], row['group_id'])).fetchone()
        if group is None or group['status'] != 'active':
            raise StoreError('constraint')
        user = store._db.execute('SELECT status FROM users WHERE user_id=?', (row['member_id'],)).fetchone()
        if user is None or user['status'] == 'deleted':
            raise StoreError('constraint')
    if table == 'browser_sessions' and not row['operator_sign_in_required']:
        # Rotation and tenant selection are descendants of the same sign-in.
        if existing and existing['operator_sign_in_required'] or not existing and row['parent_session_id'] is not None and store._db.execute(
                'SELECT 1 FROM browser_sessions WHERE session_id=? AND operator_sign_in_required=1',
                (row['parent_session_id'],)).fetchone():
            raise StoreError('constraint')
    if table == 'browser_sessions' and row['revoked_at'] is None:
        user = store._db.execute('SELECT status FROM users WHERE user_id=?', (row['user_id'],)).fetchone()
        if user is not None and user['status'] == 'deleted':
            raise StoreError('constraint')
    if table in ('operator_grants', 'agent_operator_grants') and row['revoked_at'] is None:
        kind = 'agent' if table == 'agent_operator_grants' else 'user'
        principal = store._db.execute(f'SELECT status FROM {kind}s WHERE {kind}_id=?', (row[f'{kind}_id'],)).fetchone()
        if principal is not None and principal['status'] == 'deleted':
            raise StoreError('constraint')
    if table == 'grants' and row['revoked_at'] is None:
        if row['scope_kind'] == 'space':
            space = store._db.execute('SELECT status FROM spaces WHERE tenant_id=? AND space_id=?',
                                      (row['tenant_id'], row['scope_id'])).fetchone()
            if space is not None and space['status'] != 'active':
                audit = store._transaction_audit
                preparing_creator = (space['status'] == 'preparing' and audit is not None
                    and audit.action == 'space_prepare' and audit.target_id == row['scope_id']
                    and ('spaces', (row['scope_id'],)) in store._pending
                    and ((audit.actor_kind == row['subject_kind'] == 'user'
                          and audit.actor_id == row['subject_id'] and row['level'] == 'manage')
                         or (audit.actor_kind == 'agent' and audit.credential_kind == 'credential'
                             and _agent_space_grantee(store, audit, row))))
                if not preparing_creator:
                    raise StoreError('constraint')
        groups = [row[key] for kind, key in (('subject_kind', 'subject_id'), ('scope_kind', 'scope_id')) if row[kind] == 'group']
        for identifier in groups:
            group = store._db.execute('SELECT status FROM groups WHERE tenant_id=? AND group_id=?',
                                      (row['tenant_id'], identifier)).fetchone()
            if group is None or group['status'] != 'active':
                raise StoreError('constraint')
        for kind, identifier in ((row['subject_kind'], row['subject_id']), (row['scope_kind'], row['scope_id'])):
            if kind in ('user', 'agent'):
                principal = store._db.execute(f'SELECT status FROM {kind}s WHERE {kind}_id=?', (identifier,)).fetchone()
                if principal is not None and principal['status'] == 'deleted':
                    raise StoreError('constraint')
    if table == 'command_receipts':
        import re
        if existing or (table, (row['parent_request_id'],)) in store._deleted_records:
            raise StoreError('conflict')
        audit = store._transaction_audit
        try:
            result = json.loads(row['public_result'])
            allowed = {'status', 'parent_request_id', 'agent_id', 'credential_id', 'grant_id', 'membership_id',
                       'deployment_grant_id', 'group_id', 'project_id', 'space_id', 'target_id', 'target_kind',
                       'recipient_id', 'recipient_kind', 'resource_id', 'resource_kind',
                       'capability', 'expires_at_utc', 'agent_status', 'group', 'project',
                       'membership', 'grant', 'deployment_grant'}
            def public(value):
                if type(value) is dict:
                    return all(type(k) is str and k in allowed and public(v)
                               and (k not in ('status', 'agent_status') or v in ('committed', 'active', 'suspended', 'completed', 'no-child'))
                               for k, v in value.items())
                if type(value) is list:
                    return all(public(v) for v in value)
                return value is None or type(value) in (str, int, bool)
            if (type(result) is not dict or not public(result) or encode(result).decode() != row['public_result']
                    or len(row['public_result'].encode()) > 8192 or not re.fullmatch('[a-f0-9]{64}', row['request_digest'])
                    or audit is None or row['created_at'] != audit.at_utc
                    or any(row[key] != getattr(audit, key) for key in
                           ('event_id', 'actor_kind', 'actor_id', 'credential_id', 'action', 'target_kind', 'target_id', 'outcome'))):
                raise ValueError
        except (ValueError, TypeError, KeyError, AttributeError):
            raise StoreError('input') from None

    if table == 'legacy_imports':
        value = row['source_sha256']
        if type(value) is not str or len(value) != 64 or any(c not in '0123456789abcdef' for c in value):
            raise StoreError('input')
        if existing is None and (row['archived_at'] is not None or row['activated_at'] is not None):
            raise StoreError('constraint')
        if existing is not None and dict(existing) != dict(row):
            archived = existing['archived_at'] is None and row['archived_at'] is not None and row['activated_at'] is None
            activated = (existing['archived_at'] is not None and existing['activated_at'] is None
                         and row['archived_at'] == existing['archived_at'] and row['activated_at'] is not None)
            audit = store._transaction_audit
            if (not (archived or activated)
                    or any(existing[k] != row[k] for k in ('import_id', 'source_sha256', 'imported_at'))
                    or audit is None or audit.actor_kind != 'system' or audit.target_kind != 'deployment'
                    or audit.target_id != store._deployment_id
                    or audit.action != ('import_archive' if archived else 'import_activate')
                    or audit.at_utc != (row['archived_at'] if archived else row['activated_at'])):
                raise StoreError('constraint')
    if expected_authorization_id is not None:
        raise StoreError('input')  # #3721: the consent generation check left with the consents.
    if table == 'consolidation_consents' and 'space_auto_consolidation' in store._columns:
        # #3721: closed; schema step 7 (#3727) moved its rows to space_auto_consolidation. Only a store
        # opened at schema 6 to migrate it (or a test writing its 1.7 shape) still has rows here.
        raise StoreError('constraint')
    if table == 'space_auto_consolidation':
        check_auto_consolidation_put(store, row)
    if table == 'oidc_challenges' and not existing:
        key = (table,tuple(row[k] for k in store._keys[table]))
        if key in store._deleted_records:
            raise StoreError('constraint')
    if table == 'oidc_challenges':
        if not existing and ('oidc-state',row['state_hash']) in store._deleted_records:
            raise StoreError('constraint')
        if existing:
            immutable = set(row)-{'consumed_at','revoked_at','resulting_session_id'}
            if any(row[k] != existing[k] for k in immutable) or existing['consumed_at'] is not None and dict(row) != dict(existing):
                raise StoreError('constraint')
            if existing['revoked_at'] is not None and dict(row) != dict(existing):
                raise StoreError('constraint')
        if row['consumed_at'] is not None and (not existing or existing['consumed_at'] is None):
            # A consumed challenge points to the session created in this very command.
            key = 'browser_sessions', (row['resulting_session_id'],)
            if (not existing or store._pending.get(key) != digest(None)
                    or row['consumed_at'] != store._transaction_at or row['consumed_at'] >= row['expires_at']):
                raise StoreError('constraint')


def validate_delete(store, table, row):
    if table == 'agents' and is_claude_agent(row):
        raise StoreError('constraint')
    if table in ('claude_tenant_trust', 'claude_tenant_domains', 'oauth_dcr_profiles', 'claude_provisioned_users'):
        raise StoreError('constraint')
    if table in ('claude_agent_bindings', 'claude_access', 'claude_replays'):
        audit = store._transaction_audit
        if (table == 'claude_agent_bindings' or audit is None or audit.action != 'claude_oauth_prune'
                or audit.at_utc < row['expires_at']):
            raise StoreError('constraint')
    if table in ('space_maintenance', 'tenant_maintenance'):
        from .export import settled_proven
        audit = store._transaction_audit
        try:
            detail = json.loads(audit.detail) if audit is not None else None
            if type(detail) is not dict or detail.get('operation_id') != row['operation_id'] or detail.get('reason') != row['reason'] or detail.get('mode') != row['mode']:
                raise ValueError
        except (ValueError, TypeError, AttributeError):
            raise StoreError('constraint') from None
        target_kind = 'space' if table == 'space_maintenance' else 'tenant'
        target_id = row['space_id'] if table == 'space_maintenance' else row['tenant_id']
        target_matches = audit is not None and ((audit.target_kind, audit.target_id) == (target_kind, target_id)
                         or (table == 'space_maintenance' and (audit.target_kind, audit.target_id) == ('tenant', row['tenant_id'])))
        if (audit is None or audit.action != 'maintenance.resume' or not target_matches
                or not _maintenance_credential(store, audit, row['tenant_id'])):
            raise StoreError('constraint')
        spaces = ({row['space_id']} if table == 'space_maintenance' else
                  {r['space_id'] for r in store._db.execute('SELECT space_id FROM spaces WHERE tenant_id=?', (row['tenant_id'],))})
        # #3187: resume proves its spaces settled in this transaction in bounded
        # time. A deletion without that proof must not scan under the lock.
        if not settled_proven(store, spaces):
            raise StoreError('constraint')
    if table in ('audit_bindings', 'worker_lease') or table == 'jobs' and row['state'] in ('queued', 'running'):
        raise StoreError('constraint')
    if table in ('users', 'agents') and row['status'] == 'deleted':
        raise StoreError('constraint')
    if table == 'groups' and row['status'] == 'deleted':
        raise StoreError('constraint')
    if table == 'command_receipts':
        from datetime import datetime, timedelta
        at = store._transaction_at
        if (not canonical_utc(at) or at is None or not canonical_utc(row['created_at'])
                or row['created_at'] is None
                or datetime.fromisoformat(row['created_at']) + timedelta(days=7) >= datetime.fromisoformat(at)):
            raise StoreError('constraint')
        store._deleted_records.add((table, (row['parent_request_id'],)))
    if table == 'consolidation_consents' and 'space_auto_consolidation' in store._columns:
        raise StoreError('constraint')  # #3721: closed and empty since schema step 7 (#3727).
    if table == 'space_auto_consolidation':
        audit = store._transaction_audit
        # #3721: only a manager's `default` returns a space to the instance setting.
        if audit is None or audit.action != 'automatic_policy_configure' or audit.actor_kind != 'user':
            raise StoreError('constraint')
    if table in ('oidc_challenges','local_challenges'):
        store._deleted_records.add((table,tuple(row[k] for k in store._keys[table])))
    if table == 'local_challenges':
        at = store._transaction_at
        terminal_at = row['revoked_at'] or row['consumed_at']
        terminal = at is not None and terminal_at is not None and terminal_at <= at
        if at is None or row['expires_at'] > at and not terminal:
            raise StoreError('constraint')
    if table == 'oidc_challenges':
        at = store._transaction_at
        if (at is None or not canonical_utc(at) or row['expires_at'] > at
                or row['consumed_at'] is None and row['revoked_at'] is None):
            raise StoreError('constraint')
        store._deleted_records.add(('oidc-state',row['state_hash']))


def validate_extensions(store, full=False):
    default = store._db.execute('SELECT default_tenant_id FROM deployment WHERE singleton=1').fetchone()[0]
    if default is not None:
        tenant = store._db.execute('SELECT status FROM tenants WHERE tenant_id=?', (default,)).fetchone()
        if tenant is None or tenant['status'] != 'active':
            raise StoreError('constraint')
    def affected(table, related=None, field=None):
        if full:
            return [dict(r) for r in store._db.execute(f'SELECT * FROM {table}')]
        result = [r for t,k in store._pending if t == table and (r := store._row(t,k)) is not None]
        for t,k in store._pending:
            if t == related:
                result += [dict(r) for r in store._db.execute(f'SELECT * FROM {table} WHERE {field}=?', k)]
        return result
    for row in affected('oidc_connections'):
        validate_put(store, 'oidc_connections', row, row)
    for row in affected('agent_operator_grants','agents','agent_id'):
        agent = store._db.execute('SELECT kind FROM agents WHERE agent_id=?',(row['agent_id'],)).fetchone()
        if not agent or row['revoked_at'] is None and agent['kind'] != 'system':
            raise StoreError('constraint')
    for row in affected('oidc_challenges'):
        validate_put(store,'oidc_challenges',row,row)
