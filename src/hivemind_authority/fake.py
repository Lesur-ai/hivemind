"""Deterministic, disk-free fake; SQLite :memory: supplies the DDL constraint oracle."""
import json
from collections.abc import Mapping
from dataclasses import replace
import sqlite3
from hashlib import sha256
from importlib.resources import files
from types import MappingProxyType
from uuid import UUID

from .audit import AuditOperations, validate_audit, receipt_audit_tail, receipt_audit_count, fence_audit_clock, validate_memory_audit, validate_operator_settlement, validate_core_drain, AUDIT_FENCE
from .repository import validate_put, validate_delete, validate_extensions, validate_memory_fence, validate_takeover_fence, operational_audit, next_job, dispatch_page, default_tenant_id, deployment, has_membership_history, set_default_tenant, consume_totp_step, auth_mode, auth_mode_epoch, set_auth_mode, instance_id, set_instance_id
from .repository import maintenance_activity_jobs, personal_space_for_owner
from .repository import active_claude_access, oauth_live_family_counts, claude_replay_clock, claude_trust_candidates, expired_claude_rows, expired_oauth_credentials, claude_members_by_email, claude_member_has_readable_space, claude_provisioned_subject, claude_merged_account, claude_merged_sources, user_has_sign_in, claude_user_by_email, agent_manage_spaces, agent_manage_projects
from .repository import publication_sort_key, publication_page, publication_open_count
from .repository import operator_space_page, operator_project_page, operator_page_grants
from .repository import claude_credentials_to_revoke
from .protocol import AUTHORITY_SCHEMA_VERSION, Audit, Snapshot, StoreError, canonical_utc


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False).encode()


def digest(value):
    return sha256(encode(value)).hexdigest()


class _Queries:
    operator_project_page = operator_project_page
    operator_space_page = operator_space_page
    operator_page_grants = operator_page_grants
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

    maintenance_activity_jobs = maintenance_activity_jobs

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

    def worker_attempts(self):
        if self.scope is not None or not self.active[0]:
            raise StoreError('scope')
        return tuple(MappingProxyType(dict(row)) for row in self.store._db.execute(
            "SELECT * FROM audit_events WHERE action IN ('short.write','mid.write') AND outcome='attempted' ORDER BY seq"))

    def running_jobs(self):
        if self.scope is not None or not self.active[0]:
            raise StoreError('scope')
        return tuple(MappingProxyType(dict(row)) for row in self.store._db.execute(
            "SELECT * FROM jobs WHERE state='running' ORDER BY enqueue_seq"))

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
        return tuple(MappingProxyType(dict(r)) for r in self.store._db.execute(
            f'SELECT * FROM {table} WHERE {where} ORDER BY {",".join(self.store._keys[table])}', params))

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


class FakeAuthority:
    schema_version = AUTHORITY_SCHEMA_VERSION

    def __init__(self, deployment_id):
        if str(UUID(deployment_id)) != deployment_id:
            raise StoreError('input')
        self._db = sqlite3.connect(':memory:', isolation_level=None)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(files('hivemind_authority').joinpath('ddl/sqlite.sql').read_text())
        self._db.execute('INSERT INTO deployment (singleton,deployment_id,schema_version,store_version) VALUES (1,?,?,0)', (deployment_id, self.schema_version))
        self._deployment_id, self._columns, self._keys = deployment_id, {}, {}
        for (table,) in self._db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT IN ('deployment','audit_events')"):
            fields = self._db.execute(f'PRAGMA table_info({table})').fetchall()
            self._columns[table] = {r['name']: int if r['type'] == 'INTEGER' else str for r in fields}
            self._keys[table] = tuple(r['name'] for r in sorted(fields, key=lambda r: r['pk']) if r['pk'])
        self._schema = self._schema_digest()
        self._verified_changes, self._pending = self._db.total_changes, {}

    @property
    def deployment_id(self):
        return self._deployment_id

    @property
    def store_version(self):
        return self._db.execute('SELECT store_version FROM deployment').fetchone()[0]

    def _schema_digest(self):
        return sha256(encode([tuple(r) for r in self._db.execute('SELECT name,sql FROM sqlite_master ORDER BY name')])).hexdigest()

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

    def _ensure_audit(self):
        if self._db.total_changes != self._verified_changes:
            self.verify_audit()

    def _run(self, scope, callback, write=False, expected=None, audit=None, operational=False):
        if scope is not None and type(scope) is not str:
            raise StoreError('input')
        if write and type(audit) is not Audit:
            raise StoreError('input')
        if self._db.in_transaction:
            raise StoreError('conflict')
        self._ensure_audit()
        self._pending = {}
        self._deleted_records = set()
        active = [True]
        self._db.execute('BEGIN')
        try:
            if write and not operational and (type(expected) is not int or expected != self.store_version):
                raise StoreError('conflict')
            before = self.store_version
            head = self._db.execute('SELECT seq,hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
            if operational:
                audit = replace(audit, at_utc=fence_audit_clock(self._db, audit.at_utc))
            self._transaction_at = audit.at_utc if audit is not None else None
            self._transaction_audit = audit
            result = callback((_Commands if write else _Queries)(self, scope, active))
            if operational:
                audit = replace(audit, at_utc=self._transaction_at)
            if write:
                self._validate_links()
                if operational:
                    audit = operational_audit(self, audit)
                else:
                    self._db.execute('UPDATE deployment SET store_version=store_version+1')
            if audit is not None:
                self._append(audit, before, self.store_version)
                tail = self._db.execute('SELECT seq,event_id,prev_hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
                if (tail is None or tail['seq'] != (head['seq'] if head else 0) + 1
                        or tail['event_id'] != audit.event_id or tail['prev_hash'] != (head['hash'] if head else self._deployment_id)
                        or self.store_version != before + int(write and not operational)):
                    raise StoreError('audit')
            self._db.execute('COMMIT')
            self._verified_changes = self._db.total_changes
            return result
        except sqlite3.Error as exc:
            self._db.execute('ROLLBACK')
            self._verified_changes = self._db.total_changes
            raise StoreError('constraint') from exc
        except BaseException:
            self._db.execute('ROLLBACK')
            self._verified_changes = self._db.total_changes
            raise
        finally:
            active[0] = False
            self._transaction_at = None
            self._transaction_audit = None

    def read(self, scope, query):
        return self._run(scope, query)

    def transact(self, scope, expected_version, audit, command):
        return self._run(scope, command, True, expected_version, audit)

    def _set_operational_time(self, at_utc):
        self._transaction_at = at_utc

    def operational_transact(self, audit, command):
        return self._run(None, command, True, audit=audit, operational=True)

    def _validate_links(self, full=False):
        def rows(table):
            if full or table == 'grants' and any(self._row(t, k) is None for t, k in self._pending):
                return [dict(r) for r in self._db.execute(f'SELECT * FROM {table}')]
            result = [r for t, k in self._pending if t == table and (r := self._row(t, k)) is not None]
            if table == 'browser_sessions':
                for t, k in self._pending:
                    if t == 'oidc_bindings':
                        result += [dict(r) for r in self._db.execute('SELECT * FROM browser_sessions WHERE connection_id=? AND subject=?', k)]
                    if t == 'browser_sessions':
                        result += [dict(r) for r in self._db.execute('SELECT * FROM browser_sessions WHERE parent_session_id=?', k)]
            return result
        def require(table, key, value, tenant):
            if not self._db.execute(f'SELECT 1 FROM {table} WHERE {key}=? AND tenant_id IS ?', (value, tenant)).fetchone():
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
        previous = self._db.execute('SELECT seq,hash FROM audit_events ORDER BY seq DESC LIMIT 1').fetchone()
        values = [previous['seq'] + 1 if previous else 1, *row.values(), encode(changes).decode(), before, after,
                  previous['hash'] if previous else self._deployment_id]
        self._db.execute('INSERT INTO audit_events VALUES (' + ','.join('?' for _ in range(17)) + ')',
                         (*values, sha256(encode(values)).hexdigest()))

    def _core_lease_transaction(self, action, owner, term, now, lease_seconds, quarantine_seconds):
        from .core_lease import mutate_core_lease
        if self._db.in_transaction:
            raise StoreError('input')
        self._ensure_audit()
        self._db.execute('BEGIN IMMEDIATE')
        try:
            result = mutate_core_lease(self._db, action, owner, term, now, lease_seconds, quarantine_seconds)
            self._db.execute('COMMIT')
            self._verified_changes = self._db.total_changes
            return result
        except BaseException:
            self._db.execute('ROLLBACK')
            self._verified_changes = self._db.total_changes
            raise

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

    def append_audit(self, audit, *, fence=None):
        if type(audit) is not Audit:
            raise StoreError('input')
        token = AUDIT_FENCE.set(fence)
        try:
            self._run(None, lambda q: validate_memory_fence(q.store._db, audit, fence)
                      if fence is not None else None, audit=audit)
        finally:
            AUDIT_FENCE.reset(token)

    def uncommitted_worker_attempts(self):
        def committed(q, row):
            settled = q.audit_event(json.loads(row['detail']).get('settles_event_id'))
            return settled is not None and settled['outcome'] == 'committed'
        return self.read(None, lambda q: tuple(row for row in q.worker_attempts() if not committed(q, row)))

    def append_takeover_audit(self, audit, *, owner, term):
        if type(audit) is not Audit:
            raise StoreError('input')
        token = AUDIT_FENCE.set(('takeover', owner, term))
        try:
            self._run(None, lambda q: validate_takeover_fence(q.store._db, audit, owner, term), audit=audit)
        finally:
            AUDIT_FENCE.reset(token)

    _checkpoint_metadata = AuditOperations._checkpoint_metadata
    _anchor = AuditOperations._anchor
    _projection = AuditOperations._projection
    _verify_state = AuditOperations._verify_state
    _checkpoint_path = None  # the fake never shortens verification (#3433)

    def verify_audit(self, *, full=False):
        result = AuditOperations._verify_current(self, full=full)
        self._verified_changes = self._db.total_changes
        return result

    def snapshot(self):
        if self._db.in_transaction:
            raise StoreError('conflict')
        self.verify_audit()
        return Snapshot(self._deployment_id, self.schema_version, self.store_version, 'sqlite', self._db.serialize())

    def restore(self, snapshot):
        if self._db.in_transaction or self.store_version or any(self._db.execute(f'SELECT 1 FROM {t} LIMIT 1').fetchone() for t in (*self._columns, 'audit_events')):
            raise StoreError('snapshot')
        candidate = FakeAuthority(self._deployment_id)
        try:
            candidate._db.deserialize(snapshot.data)
            if (snapshot.deployment_id != self._deployment_id or snapshot.schema_version != self.schema_version or snapshot.format != 'sqlite'
                    or candidate._schema_digest() != self._schema or candidate.store_version != snapshot.store_version
                    or tuple(candidate._db.execute('SELECT deployment_id,schema_version FROM deployment').fetchone()) != (self._deployment_id, self.schema_version)
                    or candidate._db.execute('PRAGMA integrity_check').fetchone()[0] != 'ok' or candidate._db.execute('PRAGMA foreign_key_check').fetchone()):
                raise StoreError('snapshot')
            candidate._validate_links(full=True)
            candidate.verify_audit()
        except (sqlite3.Error, StoreError) as exc:
            candidate._db.close()
            raise StoreError('snapshot') from exc
        self._db.close()
        self._db = candidate._db
        self._verified_changes = candidate._verified_changes
