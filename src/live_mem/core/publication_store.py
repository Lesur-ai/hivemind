"""#1732: personal publication on the authority store.

In store mode the PUB-1 workflow (``publication_workflow.PublicationService``)
runs unchanged on three adapters chosen by ``get_publication_service``:

* ``StoreRecords``: the ``publications`` row is the state; one audit row per
  transition (deterministic ``event_id``) binds it to one immutable,
  content-addressed record body, and every revision has one immutable
  ``publication_revisions`` row and a self-verifying snapshot object;
* ``StoreAuthority``: every right is re-derived from the current authority
  snapshot (live tenant members only; the store has no fences, flags or ceilings);
* ``StoreApplier``: one claim transition (``begin_apply``), then the approved
  note through the #1728 SHORT sink, settled by the note's committed audit event.

Nothing is deleted or overwritten. A row, audit row and body that disagree fail
closed as ``publication_recovery_required``.
"""
from __future__ import annotations
from hivemind_authority.loader import offload_read

import asyncio
import json
from contextvars import ContextVar
from hashlib import sha256
from uuid import UUID, uuid5

from hivemind_authority.audit import encode
from hivemind_authority.protocol import Audit, StoreError, canonical_utc, same_instant

from . import publication as pub
from . import publication_values as v
from .auth_policy import (RuntimeRefusal, store_admit, store_credential_actions, store_managed_identity,
                          store_user_actions)
from .publication_values import PublicationRefusal, refuse
from .publication_workflow import EXECUTOR, Source

PREFIX = '_publication-workflow/store/'
NAMESPACE = UUID('3c1f6a52-9e0d-5b7a-8c41-17320a8e5d01')
NOTE_MAX_BYTES = 1024 * 1024
_REFUSED = (RuntimeRefusal, StoreError, KeyError, TypeError)
# (kind, id, credential_kind, credential_id) of the caller the authority proved in this request;
# a transition is recorded under it only when its actor is that principal.
_PROVEN = ContextVar('publication_proven', default=None)


def _deny():
    raise RuntimeRefusal('auth_runtime_authority')


def event_id(publication_id, record_version):
    """Audit identity of the transition that produced ``record_version``."""
    return str(uuid5(NAMESPACE, f'{publication_id}/{record_version}'))


def _tenant_of(q, table, key):
    for tenant in q.scan('tenants'):
        if q.scoped(tenant['tenant_id']).get(table, key) is not None:
            return tenant['tenant_id']
    return None


def _active_destination(q, space):
    tenant = _tenant_of(q, 'spaces', (space,))
    row = None if tenant is None else q.scoped(tenant).get('spaces', (space,))
    if row is None or row['kind'] != 'common' or row['status'] != 'active' or row['retired_at'] is not None:
        return None
    return row


def _target_generation(row):
    return sha256(encode((row['tenant_id'], row['space_id'], row['created_at'], row['status_changed_at']))).hexdigest()


def _target_current(record, row):
    if row is None or record['submission'] is None:
        return False
    generation = _target_generation(row)
    return all(canonical_utc(claim['at']) and claim['at'] >= row['status_changed_at']
               and claim.get('destination_generation', generation) == generation
               for claim in (record['confirmation'], record['submission']))


def _columns(tenant, record, receipt):
    authorization = record['authorization']
    return dict(publication_id=record['publication_id'], tenant_id=tenant,
                source_space_id=record['source']['space_id'], owner_user_id=record['source']['user_id'],
                author_agent_id=record['author']['agent_id'], destination_space_id=record['destination']['space_id'],
                revision=record['revision'], state=record['state'], record_version=record['record_version'],
                confirmed_by=None if record['confirmation'] is None else record['confirmation']['by_user_id'],
                submitted_at=None if record['submission'] is None else record['submission']['at'],
                approved_by=(authorization['by']['id'] if authorization is not None
                             and authorization['by']['kind'] == 'user' else None),
                receipt_event_id=receipt)


class _Stale(Exception):
    pass


class _Absent(Exception):
    pass


# ── records ───────────────────────────────────────────────────────────────────

class StoreRecords:
    """The workflow's ``Store`` contract on the authority store; policies stay in ``objects``."""

    def __init__(self, runtime, objects):
        self.runtime, self.storage, self.objects = runtime, runtime.storage, objects

    def lock(self, key):
        return self.objects.lock(key)

    async def _target(self, space):
        return await offload_read(self.runtime.authority, self.runtime.authority.read, None,
                                  lambda q: _active_destination(q, space))

    async def target_generation(self, space):
        row = await self._target(space)
        return None if row is None else _target_generation(row)

    async def target_current(self, record):
        return _target_current(record, await self._target(record['destination']['space_id']))

    async def target_view(self, record):
        row = await self._target(record['destination']['space_id'])
        if not _target_current(record, row):
            refuse('publication_not_found')
        previous = record['previous']
        if previous is not None:
            # Old revisions may appear in the owner history but cannot be
            # compared in a manager's view after the destination changed.
            proof = {entry['action']: entry['at'] for entry in record['history']
                     if entry['revision'] == previous['revision'] and entry['action'] in ('confirm', 'submit')}
            generation = _target_generation(row)
            if (previous.get('destination_generation', generation) != generation
                    or any(proof.get(action, '') < row['status_changed_at'] for action in ('confirm', 'submit'))):
                record = record | {'previous': None}
        return v.target_view(record)

    async def policy(self, space):
        row = await self._target(space)
        if row is None:
            return v.default_policy(space)
        return await self.objects.policy(space, generation=_target_generation(row), active_since=row['status_changed_at'])

    async def set_policy(self, previous, policy):
        """The write runs in an owned task that keeps the policy lock until it settles.

        ``StoreApplier._effect`` trusts the policy read under that lock: a
        cancelled request must never free the lock while its write can still land.
        """
        row = await self._target(policy['space_id'])
        if row is None:
            refuse('publication_destination')
        task = asyncio.ensure_future(self.objects.set_policy(previous, policy,
            generation=_target_generation(row), active_since=row['status_changed_at']))
        _POLICY_WRITES.add(task)
        task.add_done_callback(lambda owned: (_POLICY_WRITES.discard(owned), owned.cancelled() or owned.exception()))
        return await asyncio.shield(task)

    async def put_once(self, key, data):
        """No approved/withdrawn documents: the store row is the claim (``StoreApplier``)."""

    async def page(self, kind, owner, after, limit):
        """At most ``limit`` identifiers, newest first, strictly after the identifier ``after`` (#3868).

        Each tenant answers its own bounded SQL page (owner or destination filter, cursor and limit in the
        query), so no unrelated record is read and no more than ``limit`` rows come back per tenant. The order
        is the last stored change (see ``repository.publication_page``), not the identifier.
        """
        states = tuple(sorted(v.TARGET_VISIBLE)) if kind == 'target' else ()

        def read(q):
            tenants = [row['tenant_id'] for row in q.scan('tenants')]
            seek = None
            if after is not None:
                for tenant in tenants:
                    key = q.scoped(tenant).publication_sort_key(after)
                    if key is not None:
                        seek = (key, after)
                        break
                else:
                    return None  # a cursor that names no record
            found = [pair for tenant in tenants
                     for pair in q.scoped(tenant).publication_page(kind, owner, states, seek, limit)]
            return [pid for _, pid in sorted(((key, pid) for pid, key in found), reverse=True)[:limit]]
        ids = await offload_read(self.runtime.authority, self.runtime.authority.read, None, read)
        if ids is None:
            refuse('publication_input')
        return ids

    async def open_count(self, owner):
        """The owner's records that are not terminal (the abuse bound counts only these, #3746); one count per tenant."""
        terminal = tuple(sorted(v.TERMINAL))
        return await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: sum(
            q.scoped(tenant['tenant_id']).publication_open_count(owner, terminal) for tenant in q.scan('tenants')))

    async def get(self, pid):
        found = await self.load(pid)
        return None if found is None else found[1]

    async def load(self, pid):
        """``(row, record, detail)`` of the current transition, or ``None``; fails closed on any disagreement."""
        def current(q):
            tenant = _tenant_of(q, 'publications', (pid,))
            if tenant is None:
                return None
            scoped = q.scoped(tenant)
            row = scoped.get('publications', (pid,))
            return (tenant, dict(row), scoped.get('publication_revisions', (pid, row['revision'])),
                    q.audit_event(event_id(pid, row['record_version'])))
        found = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, current))
        if found is None:
            return None
        tenant, row, revision, audit = found
        try:
            detail = json.loads(audit['detail'])
            raw = await self.storage.get(f"{PREFIX}{pid}/{detail['object_digest']}.json")
            if (audit['target_kind'], audit['target_id']) != ('publication', pid) or revision is None or raw is None \
                    or sha256(raw.encode('utf-8')).hexdigest() != detail['object_digest']:
                raise ValueError
            record = v.validate_record(json.loads(raw))
        except (ValueError, TypeError, KeyError, PublicationRefusal):
            refuse('publication_recovery_required')
        if (_columns(tenant, record, row['receipt_event_id']) != row
                or revision['payload_sha256'] != record['payload']['payload_sha256']
                or revision['destination_space_id'] != record['destination']['space_id']):
            refuse('publication_recovery_required')
        return row, record, detail

    async def create(self, record):
        v.validate_record(record)
        if record['author']['kind'] != 'agent':
            refuse('publication_authority')  # the store row names its delegate agent
        await self._commit(None, record)

    async def replace(self, previous, record, *, receipt_event_id=None, reason=None):
        v.validate_record(record)
        if record['record_version'] != previous['record_version'] + 1:
            refuse('publication_stale')
        await self._commit(previous, record, receipt_event_id, reason)

    async def _put_once(self, key, data):
        existing = await self.storage.get(key)
        if existing is None:
            await self.storage.put(key, data.decode('utf-8'), 'application/json')
        elif existing.encode('utf-8') != data:
            refuse('publication_recovery_required')

    def _who(self, record):
        actor = record['history'][-1]['actor']
        if actor['kind'] == 'executor':
            deployment = self.runtime.authority_snapshot().deployment['deployment_id']
            return 'system', deployment, 'system', deployment
        proven = _PROVEN.get()
        if proven is None or proven[:2] != (actor['kind'], actor['id']):
            refuse('publication_authority')
        return proven

    async def _commit(self, previous, record, receipt=None, reason=None):
        pid, rev, space = record['publication_id'], record['revision'], record['destination']['space_id']
        if (record['state'] == 'completed') != (receipt is not None):
            refuse('publication_recovery_required')  # only the applier settles, with its receipt
        body = v.canonical(record)
        digest = sha256(body).hexdigest()
        await self._put_once(f'{PREFIX}{pid}/{digest}.json', body)
        snapshot = None
        if previous is None or previous['revision'] != rev:
            snapshot = f"{PREFIX}{pid}/r{rev:06d}-{record['payload']['payload_sha256']}.json"
            await self._put_once(snapshot, v.canonical({'version': v.VERSION, 'items': [
                {k: item[k] for k in v.SAFE_FIELDS} for item in record['payload']['items']]}))
        added = record['history'][len(previous['history']) if previous else 0:]
        detail = {'revision': rev, 'space_id': space, 'object_digest': digest} | ({'reason': reason} if reason else {})
        audit = Audit(event_id(pid, record['record_version']), self.runtime.clock(), *self._who(record),
                      'publication.' + '+'.join(h['action'] for h in added), 'publication', pid, 'success',
                      encode(detail).decode())

        def command(tx):
            tenant = _tenant_of(tx, 'spaces', (record['source']['space_id'],))
            scoped = None if tenant is None else tx.scoped(tenant)
            row = None if scoped is None else scoped.get('publications', (pid,))
            if scoped is None or (row is not None if previous is None else
                                  row is None or (row['record_version'], row['state'])
                                  != (previous['record_version'], previous['state'])):
                raise _Stale()
            destination = scoped.get('spaces', (space,))
            if destination is None:
                raise _Absent()  # the destination exists in the publication's tenant
            if record['submission'] is not None and not _target_current(record, _active_destination(tx, space)):
                raise _Absent()
            if receipt is not None:
                note = tx.audit_event(receipt)
                if (note is None or (note['action'], note['outcome']) != ('short.write', 'committed')
                        or json.loads(note['detail']).get('space_id') != space):
                    raise _Stale()
            scoped.put('publications', _columns(tenant, record, receipt))  # its revision reference is deferred
            if snapshot is not None:
                scoped.put('publication_revisions', dict(
                    publication_id=pid, revision=rev, tenant_id=tenant, payload_sha256=record['payload']['payload_sha256'],
                    snapshot_ref=snapshot, destination_space_id=space, created_at=record['updated_at']))

        store = self.runtime.authority
        for _ in range(3):
            try:
                return store.transact(None, store.store_version, audit, command)
            except _Stale:
                refuse('publication_stale')
            except _Absent:
                refuse('publication_destination')
            except StoreError as error:
                if str(error) != 'conflict':
                    refuse('publication_unavailable')
        refuse('publication_stale')


# ── authority ─────────────────────────────────────────────────────────────────

class StoreAuthority:
    """The workflow's ``Authority`` contract from the current authority snapshot."""

    def __init__(self, runtime):
        self.runtime = runtime

    def _q(self):
        rt = self.runtime
        if rt is None or getattr(rt, 'authority', None) is None or rt.state != 'ready' or not rt.native_route_ready:
            refuse('publication_unavailable')
        return rt.authority_reader()

    def _bearer_policy(self):
        policy = getattr(getattr(self.runtime.native, 'oauth', None), 'policy', None)
        return dict(issuer=getattr(policy, 'issuer', None), audience=getattr(policy, 'resource', None))

    def _caller(self, q, caller):
        """The caller's current identity; its credential is what the next transition is recorded under."""
        now = self.runtime.clock()
        if caller.kind == 'session' and type(caller.secret) is str:
            from .auth_browser import hashed
            identity = store_admit(q, 'session', hashed(caller.secret), now)
            proven = ('user', identity.principal_id, 'session', identity.credential_id)
        elif caller.kind == 'agent':
            identity = store_managed_identity(q, caller.info, now, **self._bearer_policy())
            proven = ('agent', identity.principal_id, 'credential', identity.credential_id)
        else:
            _deny()
        if identity.tenant_id is None:
            _deny()
        _PROVEN.set(proven)
        return identity

    @staticmethod
    def _tenant(q, space):
        tenant = _tenant_of(q, 'spaces', (space,))
        row = None if tenant is None else q.get('tenants', (tenant,))
        if row is None or row['status'] != 'active':
            _deny()
        return tenant

    @staticmethod
    def _member(q, tenant, user_id):
        """A live member of an active tenant (a removed member's history grants nothing)."""
        scoped = q.scoped(tenant)
        user = scoped.get('users', (user_id,))
        if user is None or user['status'] != 'active' or scoped.get('tenant_members', (tenant, user_id)) is None:
            _deny()
        return scoped, user

    @staticmethod
    def _personal(scoped, user_id):
        rows = [r for r in scoped.scan('spaces') if r['kind'] == 'personal' and r['owner_user_id'] == user_id]
        if len(rows) != 1 or 'read' not in store_user_actions(scoped, user_id, rows[0]['space_id']):
            _deny()
        return rows[0]['space_id']

    def _live(self, q, tenant, agent_id):
        """The agent's admissible credentials, by id (a rotation keeps the delegation)."""
        out = []
        for row in q.scoped(tenant).scan('credentials'):
            if row['principal_kind'] == 'agent' and row['principal_id'] == agent_id:
                try:
                    out.append(store_admit(q, 'credential', row['secret_hash'], self.runtime.clock(),
                                           **self._bearer_policy()))
                except RuntimeRefusal:
                    continue
        return sorted(out, key=lambda identity: identity.credential_id)

    def _agent_actions(self, q, tenant, agent_id, space):
        actions = set()
        for identity in self._live(q, tenant, agent_id):
            actions |= store_credential_actions(q, identity, space)
        return frozenset(actions)

    def _delegate(self, q, tenant, agent_id, user_id, personal):
        """The owner's active owned agent, still reading the personal space through a live credential."""
        agent = q.scoped(tenant).get('agents', (agent_id,))
        if (agent is None or agent['status'] != 'active' or agent['kind'] != 'owned'
                or agent['owner_user_id'] != user_id or 'read' not in self._agent_actions(q, tenant, agent_id, personal)):
            _deny()
        return agent

    def _source_current(self, q, source, author, submitter=None):
        tenant = self._tenant(q, source['space_id'])
        scoped, _ = self._member(q, tenant, source['user_id'])
        if self._personal(scoped, source['user_id']) != source['space_id']:
            _deny()
        for principal in (author, submitter):
            if principal is not None and principal['kind'] == 'agent':
                self._delegate(q, tenant, principal.get('agent_id', principal.get('id')), source['user_id'],
                               source['space_id'])
        return tenant

    def _destination(self, q, space):
        row = _active_destination(q, space)
        if row is None:
            refuse('publication_destination')
        return row['tenant_id']

    def _actions(self, q, principal, space):
        tenant = self._tenant(q, space)
        if principal['kind'] == 'user':
            scoped, _ = self._member(q, tenant, principal['id'])
            return store_user_actions(scoped, principal['id'], space)
        if principal['kind'] == 'agent':
            return self._agent_actions(q, tenant, principal['id'], space)
        return frozenset()

    def authorized(self, record, policy=None):
        """Synchronous re-derivation of an approved revision at the sink.

        A direct publication also needs ``policy`` (read while policy updates
        are held, see ``StoreApplier._effect``) to still be direct and to admit
        the owner now (group memberships are read from the current snapshot).
        """
        q, space = self._q(), record['destination']['space_id']
        submission, authorization = record['submission'], record['authorization']
        self._source_current(q, record['source'], record['author'], submission['by'])
        if not _target_current(record, _active_destination(q, space)):
            refuse('publication_destination')
        needed = 'manage' if authorization['kind'] == 'manager_approval' else 'write'
        if needed not in self._actions(q, authorization['by'], space):
            _deny()
        if needed == 'write' and (policy is None or policy['mode'] != 'direct' or not self._recipients(
                q, record['source']['user_id']) & {(p['kind'], p['id']) for p in policy['proposers']}):
            _deny()

    def anchor(self, record):
        """The authoring agent and its first live credential reading the personal space: the note's writer."""
        q, source = self._q(), record['source']
        tenant = self._source_current(q, source, record['author'])
        agent = self._delegate(q, tenant, record['author']['agent_id'], source['user_id'], source['space_id'])
        live = [i for i in self._live(q, tenant, agent['agent_id'])
                if 'read' in store_credential_actions(q, i, source['space_id'])]
        if not live:
            _deny()
        return agent, live[0]

    # -- workflow contract -----------------------------------------------------

    async def source(self, caller, *, human_only=False, write=False):
        """The caller's personal-space source; ``write`` for the mutating source tools (#2782)."""
        needed = 'write' if write else 'read'
        try:
            q = self._q()
            identity = self._caller(q, caller)
            agent = None
            if identity.kind == 'agent':
                agent = q.scoped(identity.tenant_id).get('agents', (identity.principal_id,))
                if human_only or agent is None or agent['kind'] != 'owned':
                    _deny()
            user_id = identity.principal_id if agent is None else agent['owner_user_id']
            scoped, user = self._member(q, identity.tenant_id, user_id)
            personal = self._personal(scoped, user_id)
            if agent is not None:
                self._delegate(q, identity.tenant_id, agent['agent_id'], user_id, personal)
                if needed not in store_credential_actions(q, identity, personal):
                    _deny()
            elif needed not in store_user_actions(scoped, user_id, personal):
                _deny()
            return Source(user_id=user_id, space_id=personal, display=user['email'] or '',
                          actor={'kind': 'user', 'id': user_id} if agent is None else {'kind': 'agent', 'id': agent['agent_id']},
                          human=agent is None, agent_id=None if agent is None else agent['agent_id'],
                          association_revision=None if agent is None else agent['revision'],
                          recipients=self._recipients(q, user_id))
        except _REFUSED:
            refuse('publication_authority')

    async def source_current(self, source, author, submitter=None):
        try:
            self._source_current(self._q(), source, author, submitter)
        except _REFUSED:
            refuse('publication_authority')

    async def destination(self, space):
        self._destination(self._q(), space)

    def _recipients(self, q, user_id):
        out = {('user', user_id)}
        for tenant in q.scan('tenants'):
            scoped = q.scoped(tenant['tenant_id'])
            if scoped.get('tenant_members', (tenant['tenant_id'], user_id)) is not None:
                out |= {('group', g) for g in scoped.active_groups_for_user(user_id)}
        return frozenset(out)

    async def recipients(self, user_id):
        try:
            return self._recipients(self._q(), user_id)
        except _REFUSED:
            refuse('publication_authority')

    async def principal_actions(self, principal, space):
        try:
            return self._actions(self._q(), principal, space)
        except _REFUSED:
            return frozenset()

    async def direct_write(self, caller, source, space):
        try:
            q = self._q()
            if caller.kind == 'session':
                return 'write' in self._actions(q, {'kind': 'user', 'id': source.user_id}, space)
            return 'write' in store_credential_actions(q, self._caller(q, caller), space)
        except _REFUSED:
            return False

    async def reviewer(self, caller, space):
        try:
            q = self._q()
            tenant = self._destination(q, space)
            identity = self._caller(q, caller)
            actions = (self._actions(q, {'kind': 'user', 'id': identity.principal_id}, space)
                       if identity.kind == 'user' else store_credential_actions(q, identity, space))
            if identity.tenant_id != tenant or 'manage' not in actions:
                _deny()
            return {'kind': identity.kind, 'id': identity.principal_id}
        except (*_REFUSED, PublicationRefusal):
            refuse('publication_authority')

    async def reviewer_current(self, principal, space):
        return 'manage' in await self.principal_actions(principal, space)


# ── applier ───────────────────────────────────────────────────────────────────

class _Outcome(Exception):
    def __init__(self, status, reason=None):
        super().__init__(status)
        self.status, self.reason = status, reason


# Note key -> the owned SHORT task that may still write it, process-wide: a request cancelled while
# its effect drains frees its lock, never the effect; nothing is decided about a key until it settles.
_EFFECTS = {}
_POLICY_WRITES = set()  # policy writes outliving a cancelled request, kept referenced until they settle


async def _quiesce(key):
    task = _EFFECTS.get(key)
    if task is not None and not task.done():
        await asyncio.wait({task})


def settled(runtime, space_id, key, content, marker):
    """Consolidation may consume a store publication note only once it is that publication's receipt."""
    from .short_event import store_audit_event_id
    pid, rev = marker['id'], marker['revision']
    receipt = store_audit_event_id(runtime.authority_snapshot().deployment['deployment_id'], space_id, key,
                                   sha256(content.encode('utf-8')).hexdigest(), 'short')

    def read(q):
        destination = _active_destination(q, space_id)
        audit = q.audit_event(receipt)
        if destination is None or audit is None:
            return False
        scoped = q.scoped(destination['tenant_id'])
        row = scoped.get('publications', (pid,))
        revision = scoped.get('publication_revisions', (pid, rev))
        detail = json.loads(audit['detail'])
        return (row is not None and revision is not None
                and (row['state'], row['revision'], row['destination_space_id'], row['receipt_event_id'])
                == ('completed', rev, space_id, receipt)
                and revision['payload_sha256'] == marker['payload_sha256']
                and same_instant(detail.get('space_incarnation'), destination['created_at'])
                and audit['at_utc'] >= destination['status_changed_at'])
    return runtime.authority.read(None, read)


STATUS = {'approved': 'approved', 'applying': 'applying', 'completed': 'completed',
          'recovery_required': 'recovery-required'}


def _definite(error):
    """The outcome of a refusal the sink proves it made before its PUT, else ``None`` (ambiguous)."""
    from .short_capacity import ShortCapacityRefused
    from .write_sink import DirectLocalWriteFenced
    if isinstance(error, ShortCapacityRefused):
        return 'retryable', None
    if isinstance(error, DirectLocalWriteFenced):
        return 'refused', 'publication_route_unsupported'
    if isinstance(error, PublicationRefusal):  # the workflow gate, before the sink
        return 'refused', error.code
    if isinstance(error, RuntimeRefusal) or str(error) == 'control_authority':
        return 'refused', 'publication_authority'
    if str(error) in ('maintenance_paused', 'space_unavailable'):  # store_effect_guard.MaintenanceRefusal
        return 'retryable', None
    return None


class StoreApplier:
    """PUB-2 on the store: claim, one deterministic note through the SHORT sink, receipt.

    The trigger never authorizes: the approval does, re-derived at the claim and
    again by the sink immediately before the PUT. The claim is a store
    transition, so a withdrawal and an application can never both commit.
    """

    def __init__(self, runtime, records, authority):
        self.runtime, self.records, self.authority = runtime, records, authority

    async def facts(self, publication_id, revision):
        """Read-only view of the store state; ``committed`` stays unknown so the workflow never re-steps."""
        try:
            found = await self.records.load(publication_id)
        except PublicationRefusal:
            return {'status': 'recovery-required', 'reason': 'corrupt', 'committed': None}
        if found is None or found[1]['revision'] != revision:
            return {'status': 'not_found', 'reason': None, 'committed': None}
        _, record, detail = found
        return {'status': STATUS.get(record['state'], record['state']), 'committed': None,
                'reason': detail.get('reason') if record['state'] == 'recovery_required' else None}

    async def apply(self, caller, record, *, recover=False, gate=None):
        pid, revision = record['publication_id'], record['revision']
        async with self.records.lock('apply/' + pid):
            try:
                status, reason = await self._apply(pid, revision, gate)
            except _Outcome as outcome:
                status, reason = outcome.status, outcome.reason
            except PublicationRefusal as refusal:
                status, reason = ('retryable', None) if refusal.code == 'publication_stale' else ('refused', refusal.code)
            except Exception:  # noqa: BLE001 - a report only: the store row keeps the truth, re-read next call
                status, reason = 'retryable', None
        return dict(status=status, reason=reason, publication_id=pid, revision=revision)

    async def _step(self, record, action, *, receipt=None, reason=None):
        claim = {'revision': record['revision'], 'payload_sha256': record['payload']['payload_sha256'],
                 'destination_space_id': record['destination']['space_id']}
        new = v.apply_action(record, action, EXECUTOR, self.runtime.clock(), expected=claim)
        await self.records.replace(record, new, receipt_event_id=receipt, reason=reason)
        return new

    async def _apply(self, pid, revision, gate):
        found = await self.records.load(pid)
        if found is None or found[1]['revision'] != revision:
            return 'refused', 'publication_stale'
        _, record, detail = found
        if record['state'] in ('completed', 'recovery_required'):
            return STATUS[record['state']], detail.get('reason')
        if record['state'] not in ('approved', 'applying'):
            return 'refused', 'publication_state'
        if not await self.records.target_current(record):
            return 'refused', 'publication_destination'
        approved = pub.parse_approved(v.approved_document(record)[1], pid, revision)
        if record['state'] == 'approved':
            if approved.documents:
                return 'refused', 'publication_long_unavailable'  # no store admission of Graph commits (#1732 Q1)
            await self._route(approved.target_space_id)
            if gate is not None:
                await gate()
            policy = await self.records.policy(approved.target_space_id)
            try:
                self.authority.anchor(record)
                self.authority.authorized(record, policy)
                self._label(approved)  # its inputs are read before the claim, never stranded after it
            except _REFUSED:
                return 'refused', 'publication_authority'
            record = await self._step(record, 'begin_apply')
        return await self._commit(record, approved, gate)

    async def _route(self, space_id):
        """Only a DIRECT_LOCAL destination is applied (no Mesh SHORT route, no Mesh LONG)."""
        from .hivemind.lifecycle import WriteRoute, resolve_write_route
        from .reservation_guard import assert_direct_local_allowed, assert_space_not_reserved
        try:
            await assert_space_not_reserved(space_id)
            if await resolve_write_route(self.runtime.storage, space_id) is not WriteRoute.DIRECT_LOCAL:
                raise ValueError
            await assert_direct_local_allowed(space_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            raise _Outcome('refused', 'publication_route_unsupported') from None

    async def _effect(self, record, approved, content, gate=None):
        """One owned SHORT-sink write of ``content`` as the anchor.

        The owned task holds the destination's policy lock (``set_policy``
        takes it) from the workflow gate through the PUT, so no policy change
        lands in between, even if the request goes away; the sink re-checks the
        rights and the proposer admission immediately before the PUT.
        """
        from hivemind_inference.selective_maintenance import spawn_owned
        from .short_event import store_audit_event_id
        rt = self.runtime
        _, identity = self.authority.anchor(record)
        deployment = (await offload_read(getattr(rt, 'authority', None), rt.authority_snapshot)).deployment
        key, target = pub.note_key(approved), approved.target_space_id
        audit = Audit(store_audit_event_id(deployment['deployment_id'], target, key,
                                           sha256(content.encode('utf-8')).hexdigest(), 'short'),
                      rt.clock(), 'agent', identity.principal_id, 'credential', identity.credential_id,
                      'short.write', 'object', key, 'committed')
        async def guarded():
            async with self.records.lock(f'policy/{target}'):
                if gate is not None:
                    await gate()
                policy = await self.records.policy(target)
                await rt.short._store_effect(target, key, content, audit, mode_epoch=deployment.get('auth_mode_epoch', 0),
                                             revalidate=lambda: self.authority.authorized(record, policy))
        task = spawn_owned(guarded(), scope=target, kind='short')
        rt.short.tasks.add(task)
        _EFFECTS[key] = task
        task.add_done_callback(lambda owned: (rt.short.tasks.discard(owned),
                                              _EFFECTS.pop(key) if _EFFECTS.get(key) is owned else None,
                                              owned.cancelled() or owned.exception()))
        await asyncio.shield(task)

    def _label(self, approved):
        from .auth_authorship import NoteAuthor, label_note
        agent_id = approved.author_agent_id
        reader = self.runtime.authority_reader()
        agent = reader.scoped(_tenant_of(reader, 'agents', (agent_id,))).get('agents', (agent_id,))
        key = pub.note_key(approved)
        return label_note(pub.render_note(approved), NoteAuthor(
            2, key.rsplit('_', 1)[-1].removesuffix('.md'), agent_id, 'agent', agent_id,
            self.runtime.authority_snapshot().deployment['instance_id'], 'user', agent['owner_user_id'],
            agent['revision'], agent['name']))

    async def _commit(self, record, approved, gate=None):
        rt, key = self.runtime, pub.note_key(approved)
        await _quiesce(key)  # an earlier attempt's PUT is settled before anything is decided
        note = await rt.storage.read_exact_bytes(key, max_bytes=NOTE_MAX_BYTES)
        if note is None:
            try:
                content = self._label(approved)
            except _REFUSED:  # nothing attempted: the claim is given back
                await self._step(record, 'release')
                return 'refused', 'publication_authority'
            error = None
            try:  # the whole workflow contract (policy, proposers) runs before every new effect, inside it
                await self._effect(record, approved, content, gate)
            except Exception as exc:  # noqa: BLE001 - the outcome is decided by what the target holds
                error = exc
            note = await rt.storage.read_exact_bytes(key, max_bytes=NOTE_MAX_BYTES)
            if note is None:
                outcome = None if error is None else _definite(error)
                if outcome is None:
                    return 'retryable', None  # ambiguous: re-read by the next call, never released
                # Proven non-effect: back to approved, so the person can still withdraw.
                await self._step(record, 'release')
                return outcome
        return await self._settle(record, approved, note)

    async def _settle(self, record, approved, note):
        """Receipt a committed note; its body is fully determined by the approved revision."""
        from .short_event import store_audit_event_id
        rt, key, target = self.runtime, pub.note_key(approved), approved.target_space_id
        if not await self.records.target_current(record):
            return 'refused', 'publication_destination'
        try:
            content = note.decode('utf-8')
        except UnicodeError:
            content = None
        if content is None or pub.body_digest(content) != pub.body_digest(pub.render_note(approved)):
            await self._step(record, 'recover', reason='target_conflict')
            return 'recovery-required', 'target_conflict'
        receipt = store_audit_event_id((await offload_read(getattr(rt, 'authority', None), rt.authority_snapshot)).deployment['deployment_id'], target, key,
                                       sha256(note).hexdigest(), 'short')
        def committed():
            row = rt.authority.read(None, lambda q: q.audit_event(receipt))
            return row is not None and (row['outcome'], row['target_id'], row['actor_id']) == (
                'committed', key, approved.author_agent_id)
        if not committed():
            # The note landed but its audit row did not (crash in between): record the fact.
            try:
                self._receipt(approved, note, receipt)
            except Exception:  # noqa: BLE001 - re-read by the next call
                return 'retryable', None
            if not committed():
                return 'retryable', None
        await self._step(record, 'complete', receipt=receipt)
        return 'completed', None


    def _receipt(self, approved, note, receipt):
        """Evidence-only settlement of an existing note: no PUT, no current right, no live credential.

        The row is the one the sink would have appended: under the credential of
        its recorded ``uncertain`` row if any, else the author's first credential.
        """
        from hivemind_authority.audit import append_memory_audit
        from .auth_short import store_short_audit_details
        from .store_effect_guard import space_incarnation
        rt, key, target, agent = self.runtime, pub.note_key(approved), approved.target_space_id, approved.author_agent_id
        uncertain = rt.authority.read(None, lambda q: q.audit_event(str(uuid5(UUID(receipt), 'uncertain'))))
        if uncertain is not None:
            if (uncertain['actor_id'], uncertain['target_id']) != (agent, key):
                raise ValueError('foreign evidence')
            credential = uncertain['credential_id']
            detail = {k: v for k, v in json.loads(uncertain['detail']).items() if k != 'settles_event_id'}
        else:
            reader = rt.authority_reader()
            credential = min(row['credential_id'] for row in reader.scoped(_tenant_of(reader, 'agents', (agent,)))
                             .scan('credentials') if row['principal_id'] == agent)
            detail = store_short_audit_details(target, key, note, None, None, space_incarnation(rt, target))
        event = Audit(receipt, rt.clock(), 'agent', agent, 'credential', credential, 'short.write', 'object', key,
                      'committed', encode(detail).decode())
        try:
            append_memory_audit(rt.authority, event, rt.clock)
        except StoreError as error:
            if str(error) != 'conflict':
                raise


def store_service(runtime, objects, reader):
    from .publication_workflow import PublicationService
    records, authority = StoreRecords(runtime, objects), StoreAuthority(runtime)
    return PublicationService(records, authority, reader, clock=runtime.clock,
                              applier=StoreApplier(runtime, records, authority))
