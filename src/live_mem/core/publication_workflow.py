"""PUB-1 (#714): personal-to-target publication workflow (store, service, approved marker).

The service owns the durable publication record (``publication_values``) and
asks an injected authority to prove *current* rights before every transition.
It never reads rights from the record: a stale confirmation, an approval of an
older snapshot, a withdrawn grant or a suspended owner all refuse here.

Nothing in this module writes to a source or target space. The durable state is
the workflow store under ``_publication-workflow/`` plus one create-once
approved-revision document under ``_publications/<id>/r<revision>/approved.json``,
which is the input contract of PUB-2 (#715). Applying an approved snapshot to
the target (SHORT / LONG, receipts, reconciliation) is PUB-2 and may reach this
service only through the guarded ``begin_apply`` / ``complete`` / ``recover`` /
``reconcile`` transitions.

Concurrency model: one asyncio lock per record plus an in-record
``record_version`` check. This is the single-process lock model used by the
other non-auth durable services (consolidation queue, lifecycle locks); it is
not a distributed lock and makes no cross-process claim.
"""
from __future__ import annotations

import asyncio
import json
import weakref
from dataclasses import dataclass
from datetime import datetime, timezone
import base64
import re
from typing import Any, Mapping, Protocol
from uuid import uuid7

from . import publication_values as v
from .publication_values import PublicationRefusal, refuse

PREFIX = '_publication-workflow/'
MAX_LIST = 200  # one page of a listing; the cursor reaches every record (#3746)
# Abuse bound on one owner's simultaneously open (non-terminal) publications. Terminal records are
# history and never count, so a person can keep publishing for as long as they use Hivemind.
MAX_OPEN_PER_OWNER = 500


# ── listing pages ─────────────────────────────────────────────────────────────

def _encode_cursor(publication_id):
    return base64.urlsafe_b64encode(publication_id.encode()).decode().rstrip('=')


def _decode_cursor(cursor):
    """The publication id an opaque cursor names, or ``None`` for the first page."""
    if cursor in (None, ''):
        return None
    if type(cursor) is not str or len(cursor) > 64 or not re.fullmatch(r'[A-Za-z0-9_-]+', cursor):
        refuse('publication_input')
    try:
        return v.uuid(base64.urlsafe_b64decode(cursor + '=' * (-len(cursor) % 4)).decode('ascii'))
    except (ValueError, UnicodeError):
        refuse('publication_input')


async def _listing(page, after, load, accept, summarize):
    """``(rows, next_cursor)``: pages newest first, strictly after ``after``; the rows of one page are
    ordered by last update, newest first.

    ``page(after, limit)`` is the store's bounded id page; only the page's records are loaded, so a page
    reads a bounded number of records whatever the length of the history (#3746). Records filtered out
    after loading do not count: the next bounded id page is read until the page is full or the ids end.
    """
    rows, size = [], MAX_LIST + 1
    while len(rows) <= MAX_LIST:
        ids = await page(after, size)
        for pid in ids:
            try:
                record = await load(pid)
            except PublicationRefusal:
                continue
            if record is not None and await accept(record):
                rows.append((pid, summarize(record)))
                if len(rows) > MAX_LIST:
                    break
        if len(ids) < size:
            break
        after = ids[-1]
    nxt = _encode_cursor(rows[MAX_LIST - 1][0]) if len(rows) > MAX_LIST else None
    page_rows = sorted(rows[:MAX_LIST], key=lambda p: (p[1]['updated_at'], p[0]), reverse=True)
    return [row for _, row in page_rows], nxt


# ── caller and authority contracts ────────────────────────────────────────────

@dataclass(frozen=True)
class Caller:
    """An authenticated-but-unvalidated carrier; the authority proves current rights."""
    kind: str  # 'session' (secret of a #707 browser session) or 'agent' (managed MCP token info)
    secret: str | None = None
    info: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class Source:
    """Current source-owner authority proven by the authority for one request."""
    user_id: str
    space_id: str
    display: str
    actor: dict  # {'kind': 'user'|'agent', 'id': ...}
    human: bool
    agent_id: str | None
    association_revision: int | None
    recipients: frozenset  # {('user', id), ('group', id), ...}


class Authority(Protocol):
    async def source(self, caller: Caller, *, human_only: bool = False, write: bool = False) -> Source: ...
    async def source_current(self, source: dict, author: dict, submitter: dict | None = None) -> None: ...
    async def destination(self, space: str) -> None: ...
    async def recipients(self, user_id: str) -> frozenset: ...
    async def principal_actions(self, principal: dict, space: str) -> frozenset: ...
    async def direct_write(self, caller: Caller, source: Source, space: str) -> bool: ...
    async def reviewer(self, caller: Caller, space: str) -> dict: ...
    async def reviewer_current(self, principal: dict, space: str) -> bool: ...


class Applier(Protocol):
    """#1531: PUB-2 as seen by the workflow (``publication_authority.RuntimeApplier``)."""
    async def apply(self, caller: Caller, record: dict, *, recover: bool = False, gate=None) -> dict: ...
    async def facts(self, publication_id: str, revision: int) -> dict: ...


class Reader(Protocol):
    async def note(self, space: str, filename: str) -> dict | None: ...
    async def passage(self, space: str, file: str, start: int, end: int) -> str | None: ...
    async def document(self, space: str, document_id: str) -> dict | None: ...


# ── store ─────────────────────────────────────────────────────────────────────

class Store:
    """Durable records. Keys: records/<id>, index/source/<user>/<id>, index/target/<space>/<id>, policy/<space>.

    Index objects are advisory pointers, never authority: every listed record
    is reloaded and re-checked, and an index entry is never deleted. Source pointers
    exist from creation; a target pointer is written only when a snapshot is
    submitted to that destination.
    """

    def __init__(self, storage):
        self.storage = storage
        self._locks = weakref.WeakValueDictionary()

    def lock(self, key):
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    @staticmethod
    def _record_key(pid):
        return f'{PREFIX}records/{v.uuid(pid)}.json'

    async def _read(self, key):
        raw = await self.storage.get(key)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            refuse('publication_recovery_required')

    async def get(self, pid):
        raw = await self._read(self._record_key(pid))
        if raw is None:
            return None
        v.validate_record(raw)
        if raw['publication_id'] != pid:
            refuse('publication_recovery_required')
        return raw

    async def _write(self, key, value):
        await self.storage.put(key, json.dumps(value, sort_keys=True, ensure_ascii=False), 'application/json')

    async def _mark(self, kind, owner, pid):
        await self.storage.put(f'{PREFIX}index/{kind}/{owner}/{pid}', '{}', 'application/json')

    async def create(self, record):
        v.validate_record(record)
        async with self.lock(record['publication_id']):
            if await self.storage.get(self._record_key(record['publication_id'])) is not None:
                refuse('publication_state')
            # Pointers first: a crash leaves an index entry without a record, which
            # listing skips, and never a record that no list can reach. A drafted or
            # unsubmitted record is never announced to its destination (F5).
            await self._mark('source', record['source']['user_id'], record['publication_id'])
            await self._write(self._record_key(record['publication_id']), record)

    async def replace(self, previous, record):
        """Replace the record the caller loaded; the loaded ``record_version`` must still be current."""
        v.validate_record(record)
        pid = record['publication_id']
        current = await self.get(pid)
        if (current is None or current['record_version'] != previous['record_version']
                or record['record_version'] != previous['record_version'] + 1):
            refuse('publication_stale')
        if previous['submission'] is None and record['submission'] is not None:
            await self._mark('target', record['destination']['space_id'], pid)  # submitted to this destination
        await self._write(self._record_key(pid), record)

    async def put_once(self, key, data: bytes):
        """Create the approved-revision document; identical bytes are a no-op, different bytes never overwrite."""
        existing = await self.storage.get(key)
        if existing is None:
            await self.storage.put(key, data.decode('utf-8'), 'application/json')
        elif existing.encode('utf-8') != data:
            refuse('publication_recovery_required')

    async def page(self, kind, owner, after, limit):
        """At most ``limit`` identifiers, newest first, strictly after ``after``; the object index orders by identifier."""
        return [pid for pid in reversed(await self.ids(kind, owner)) if after is None or pid < after][:limit]

    async def ids(self, kind, owner):
        prefix = f'{PREFIX}index/{kind}/{owner}/'
        rows = await self.storage.list_objects(prefix)
        # Complete listing: callers filter first and only then bound what they return (F5).
        return sorted({r['Key'][len(prefix):] for r in rows if r['Key'].startswith(prefix)})

    async def open_count(self, owner):
        """The owner's records that are not terminal (the abuse bound counts only these, #3746)."""
        count = 0
        for pid in await self.ids('source', owner):
            record = await self.get(pid)
            if record is not None and record['source']['user_id'] == owner and record['state'] not in v.TERMINAL:
                count += 1
        return count

    @staticmethod
    def _policy_key(space, generation):
        root = f'{PREFIX}policy/{v.space_id(space)}'
        return root + (f'/{v.sha(generation)}.json' if generation is not None else '.json')

    async def policy(self, space, *, generation=None, active_since=None):
        raw = await self._read(self._policy_key(space, generation))
        if raw is None and generation is not None:
            from hivemind_authority.protocol import canonical_utc
            try:
                legacy = await self._read(self._policy_key(space, None))
            except PublicationRefusal:
                legacy = None
            if legacy is not None:
                try:
                    legacy = v.validate_policy(legacy)
                except PublicationRefusal:
                    legacy = None
                if (legacy is not None and legacy['revision'] > 0 and legacy['space_id'] == space and legacy['updated_by'] is not None
                        and canonical_utc(legacy['updated_at']) and legacy['updated_at'] >= active_since):
                    raw = legacy
        if raw is None:
            return v.default_policy(space)
        if v.validate_policy(raw)['space_id'] != space:
            refuse('publication_recovery_required')
        return raw

    async def set_policy(self, previous, policy, *, generation=None, active_since=None):
        v.validate_policy(policy)
        space = policy['space_id']
        async with self.lock(f'policy/{space}'):
            current = await self.policy(space, generation=generation, active_since=active_since)
            if current != previous or policy['revision'] != previous['revision'] + 1:
                refuse('publication_stale')
            await self._write(self._policy_key(space, generation), policy)

    async def target_generation(self, space):
        return None

    async def target_current(self, record):
        return True

    async def target_view(self, record):
        return v.target_view(record)


# ── service ───────────────────────────────────────────────────────────────────

def _now():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def _claim(expected):
    v.closed(expected, ('revision', 'payload_sha256', 'destination_space_id'))
    return {'revision': v.integer(expected['revision'], 1), 'payload_sha256': v.sha(expected['payload_sha256']),
            'destination_space_id': v.space_id(expected['destination_space_id'])}


EXECUTOR = {'kind': 'executor', 'id': 'publication-applier'}
# States with an approved revision PUB-2 applies, advances or reports (a repeat of a completed one is a no-op).
APPLICABLE = ('approved', 'applying', 'recovery_required', 'completed')


def _sync_steps(state, facts):
    """PUB-1 transitions that record PUB-2's durable truth (``PublicationService._sync``).

    The record stays ``approved`` — withdrawable — until PUB-2 reports the
    target commit point as passed; an unknowable answer changes nothing.
    """
    if facts.get('committed') is not True:
        return ()
    status = facts.get('status')
    if status == 'completed':
        return {'approved': ('begin_apply', 'complete'), 'applying': ('complete',),
                'recovery_required': ('reconcile',)}.get(state, ())
    if status == 'recovery-required':
        return {'approved': ('begin_apply', 'recover'), 'applying': ('recover',)}.get(state, ())
    if status == 'applying':
        return {'approved': ('begin_apply',), 'recovery_required': ('begin_apply',)}.get(state, ())
    return ()


class PublicationService:
    def __init__(self, store: Store, authority: Authority, reader: Reader, *, clock=_now,
                 new_id=lambda: str(uuid7()), applier: Applier | None = None):
        self.store, self.auth, self.reader, self.clock, self.new_id = store, authority, reader, clock, new_id
        self.applier = applier

    # -- helpers ---------------------------------------------------------------

    async def _load(self, pid):
        record = await self.store.get(v.uuid(pid))
        if record is None:
            refuse('publication_not_found')
        return record

    @staticmethod
    def _owned(record, source: Source):
        # Not-owner and not-found look alike: no probing of other users' publications.
        if record['source']['user_id'] != source.user_id or record['source']['space_id'] != source.space_id:
            refuse('publication_not_found')

    async def _capture(self, source: Source, selection):
        if type(selection) is not list or not 1 <= len(selection) <= v.MAX_ITEMS:
            refuse('publication_input')
        items, seen = [], set()
        for raw in selection:
            if type(raw) is not dict or raw.get('kind') not in v.ITEM_KINDS:
                refuse('publication_input')
            kind = raw['kind']
            if kind == 'note':
                v.closed(raw, ('kind', 'filename'))
                name = v.filename(raw['filename'])
                note = await self.reader.note(source.space_id, name)
                if note is None:
                    refuse('publication_input')
                item = dict(kind='note', label=note['label'], text=note['text'], locator={'filename': name},
                            origin=note['origin'])
                key = ('note', name)
            elif kind == 'passage':
                v.closed(raw, ('kind', 'file', 'start_line', 'end_line'))
                name, start, end = v.filename(raw['file']), raw['start_line'], raw['end_line']
                body = await self.reader.passage(source.space_id, name, v.integer(start, 1, 1_000_000),
                                                 v.integer(end, 1, 1_000_000))
                if body is None:
                    refuse('publication_input')
                item = dict(kind='passage', label=f'MID passage ({end - start + 1} lines)', text=body,
                            locator={'file': name, 'start_line': start, 'end_line': end}, origin={})
                key = ('passage', name, start, end)
            else:
                v.closed(raw, ('kind', 'document_id'))
                doc_id = v.label(raw['document_id'], 128)
                document = await self.reader.document(source.space_id, doc_id)
                if document is None:
                    refuse('publication_input')
                item = dict(kind='document', label=document['label'], text=document['text'],
                            locator={'document_id': doc_id}, origin=document.get('origin', {}))
                key = ('document', doc_id)
            if key in seen:
                refuse('publication_input')
            seen.add(key)
            items.append(item)
        return v.build_payload(items)

    @staticmethod
    def _author(source: Source):
        return {'kind': 'user' if source.human else 'agent', 'user_id': source.user_id,
                'agent_id': source.agent_id, 'association_revision': source.association_revision,
                'display': source.display}

    async def _publish_approved(self, record):
        """PUB-2's input: written only after the record says approved; deterministic, create-once."""
        _, data = v.approved_document(record)
        await self.store.put_once(v.approved_key(record), data)

    async def _repair(self, record):
        """Reads complete a crash-interrupted approval document; an I/O failure is retried by the next read."""
        if record['state'] not in ('approved', 'applying', 'completed', 'recovery_required'):
            return
        try:
            await self._publish_approved(record)
        except PublicationRefusal:
            raise  # different bytes already present: never hidden
        except Exception:  # noqa: BLE001 - storage availability only
            return

    async def ensure_approved_marker(self, publication_id):
        """Repair a crash between the approval record and its document; never invents an approval."""
        async with self.store.lock(publication_id):
            record = await self._load(publication_id)
            if record['state'] in ('approved', 'applying', 'completed', 'recovery_required'):
                await self._publish_approved(record)
            return record['state']

    async def _withdraw(self, record):
        """Withdraw an approved revision from PUB-2 before changing the record.

        PUB-2 writes its first object under the revision prefix before any target
        effect and reads ``withdrawn.json`` as its last I/O before the target
        commit. The marker is written first and the prefix listed afterwards, so
        with read-after-write consistency at least one side sees the other:

        * ``completed.json`` present: the target commit is certain; refused, no marker;
        * no other PUB-2 object after the marker: the withdrawal is effective;
        * a PUB-2 object after the marker: the applier may already have claimed
          the revision. The marker stays (never undone), the record is left
          ``approved`` and the caller gets ``publication_withdrawal_pending``;
          the applier's own status then says whether it was withdrawn or too late.
        """
        if record['state'] != 'approved':
            return
        prefix = v.revision_prefix(record)
        own = {v.approved_key(record), v.withdrawn_key(record)}

        async def others():
            return {r['Key'] for r in await self.store.storage.list_objects(prefix)} - own
        if prefix + 'completed.json' in await others():
            refuse('publication_state')
        await self.store.put_once(v.withdrawn_key(record), v.withdrawn_document(record))
        if await others():
            # #1531: PUB-2's own durable truth may already say the withdrawal took
            # effect (nothing committed, no attempt that can still commit).
            if self.applier is not None:
                facts = await self.applier.facts(record['publication_id'], record['revision'])
                if facts.get('status') == 'withdrawn' and facts.get('committed') is False:
                    return
            refuse('publication_withdrawal_pending')

    # -- application (#1531) ---------------------------------------------------

    async def _application(self, record):
        """Read-only PUB-2 truth for a view; ``None`` when nothing can be applied."""
        if self.applier is None or record['state'] not in APPLICABLE:
            return None
        facts = await self.applier.facts(record['publication_id'], record['revision'])
        return {'status': facts.get('status'), 'reason': facts.get('reason')}

    async def _sync(self, publication_id, revision, actor=EXECUTOR):
        """Record PUB-2's durable truth; facts need no current authority (as PUB-2's receipts)."""
        facts = await self.applier.facts(publication_id, revision)
        async with self.store.lock(publication_id):
            record = await self._load(publication_id)
            if record['revision'] != revision:
                return record
            for n, action in enumerate(_sync_steps(record['state'], facts)):
                claim = {'revision': record['revision'], 'payload_sha256': record['payload']['payload_sha256'],
                         'destination_space_id': record['destination']['space_id']}
                # The first step a recovery causes is attributed to the manager who asked for it.
                new = v.apply_action(record, action, actor if n == 0 else EXECUTOR, self.clock(), expected=claim)
                await self.store.replace(record, new)
                record = new
            return record

    async def _run_apply(self, caller, record, *, recover=False, actor=EXECUTOR):
        """Apply one approved revision as ``caller`` asked, then record what PUB-2 reports.

        Never under the record lock: a withdrawal stays possible while PUB-2
        works, and PUB-2's own markers settle the race. PUB-1's own rules are
        re-proved immediately before the target commit (``gate``).
        """
        if self.applier is None:
            return record, None
        result = await self.applier.apply(caller, record, recover=recover, gate=lambda: self._revalidate(record))
        record = await self._sync(record['publication_id'], record['revision'], actor)
        return record, {'status': result.get('status'), 'reason': result.get('reason')}

    async def apply(self, caller, publication_id, expected, *, recover=False):
        """#1531: continue (or, for a target manager, recover) the application of the reviewed revision.

        The source owner (or their publishing agent) or a current target
        manager may ask; recovery needs target ``manage``. Asking supplies no
        authority to write: the approval does, re-derived by PUB-2.
        """
        if type(recover) is not bool:
            refuse('publication_input')
        record = await self._load(publication_id)
        expected = _claim(expected)
        manager = None
        try:
            if not await self.store.target_current(record):
                refuse('publication_authority')
            manager = await self.auth.reviewer(caller, record['destination']['space_id'])
        except PublicationRefusal:
            try:
                source = await self.auth.source(caller)
            except PublicationRefusal as refusal:
                # Neither owner nor reviewer: indistinguishable from an unknown identifier.
                refuse('publication_not_found' if refusal.code == 'publication_authority' else refusal.code)
            self._owned(record, source)
        if recover and manager is None:
            refuse('publication_authority')
        if record['state'] not in APPLICABLE:
            refuse('publication_state')
        if not v.bound(record, expected):
            refuse('publication_stale')
        record, application = await self._run_apply(caller, record, recover=recover,
                                                    actor=manager if recover else EXECUTOR)
        view = await self.store.target_view(record) if manager is not None else v.source_view(record)
        return self._with(view, application)

    def _with(self, view, application):
        return view if application is None else dict(view, application=application)

    @staticmethod
    def _summary(record):
        return {'publication_id': record['publication_id'], 'revision': record['revision'], 'state': record['state'],
                'destination_space_id': record['destination']['space_id'],
                'payload_sha256': record['payload']['payload_sha256'], 'item_count': len(record['payload']['items']),
                'total_bytes': record['payload']['total_bytes'], 'updated_at': record['updated_at']}

    # -- source side -----------------------------------------------------------

    async def draft(self, caller, *, destination, selection):
        source = await self.auth.source(caller, write=True)
        v.space_id(destination)
        if destination == source.space_id:
            refuse('publication_input')
        payload = await self._capture(source, selection)
        if await self.store.open_count(source.user_id) >= MAX_OPEN_PER_OWNER:
            refuse('publication_capacity')
        record = v.new_record(publication_id=self.new_id(),
                              source={'user_id': source.user_id, 'space_id': source.space_id},
                              author=self._author(source), destination=destination, payload=payload,
                              at=self.clock())
        await self.store.create(record)
        return v.source_view(record)

    async def revise(self, caller, publication_id, *, expected_revision, destination=None, selection=None):
        source = await self.auth.source(caller, write=True)
        async with self.store.lock(publication_id):
            record = await self._load(publication_id)
            self._owned(record, source)
            if v.integer(expected_revision, 1) != record['revision']:
                refuse('publication_stale')
            if destination is not None and (v.space_id(destination) == source.space_id):
                refuse('publication_input')
            payload = None if selection is None else await self._capture(source, selection)
            new = v.apply_action(record, 'revise', source.actor, self.clock(), destination=destination,
                                 payload=payload)
            await self._withdraw(record)
            await self.store.replace(record, new)
            return v.source_view(new)

    async def confirm(self, caller, publication_id, expected):
        """The human source owner confirms the exact snapshot and destination they were shown."""
        source = await self.auth.source(caller, human_only=True)
        async with self.store.lock(publication_id):
            record = await self._load(publication_id)
            self._owned(record, source)
            new = v.apply_action(record, 'confirm', source.actor, self.clock(), expected=_claim(expected))
            generation = await self.store.target_generation(record['destination']['space_id'])
            if generation is not None:
                new['confirmation']['destination_generation'] = generation
            await self.store.replace(record, new)
            return v.source_view(new)

    async def submit(self, caller, publication_id, expected):
        source = await self.auth.source(caller, write=True)
        async with self.store.lock(publication_id):
            record = await self._load(publication_id)
            self._owned(record, source)
            expected = _claim(expected)
            if record['state'] != 'source_confirmed':
                refuse('publication_state')
            destination = record['destination']['space_id']
            policy = await self.store.policy(destination)
            # One refusal for absent, personal, unadmitted or unavailable destinations.
            try:
                await self.auth.destination(destination)
            except PublicationRefusal as refusal:
                refuse(refusal.code if refusal.code == 'publication_unavailable' else 'publication_destination')
            if not source.recipients & {(p['kind'], p['id']) for p in policy['proposers']}:
                refuse('publication_destination')
            direct = policy['mode'] == 'direct' and await self.auth.direct_write(caller, source, destination)
            generation = await self.store.target_generation(destination)
            at = self.clock()
            new = v.apply_action(record, 'submit', source.actor, at, expected=expected,
                                 mode='direct' if direct else 'approval')
            if generation is not None:
                new['submission']['destination_generation'] = generation
            if direct:
                new = v.apply_action(new, 'authorize_direct', source.actor, at, expected=expected,
                                     policy_revision=policy['revision'])
                new['record_version'] = record['record_version'] + 1  # one durable write, two history entries
            await self.store.replace(record, new)
            if new['state'] == 'approved':
                await self._publish_approved(new)
        if new['state'] != 'approved':
            return v.source_view(new)
        # #1531: a direct-policy approval is applied at once, by the same boundary as a manager's.
        new, application = await self._run_apply(caller, new)
        return self._with(v.source_view(new), application)

    async def cancel(self, caller, publication_id):
        source = await self.auth.source(caller, write=True)
        async with self.store.lock(publication_id):
            record = await self._load(publication_id)
            self._owned(record, source)
            new = v.apply_action(record, 'cancel', source.actor, self.clock())
            await self._withdraw(record)
            await self.store.replace(record, new)
            return v.source_view(new)

    async def get_source(self, caller, publication_id):
        source = await self.auth.source(caller)
        record = await self._load(publication_id)
        self._owned(record, source)
        await self._repair(record)
        return self._with(v.source_view(record), await self._application(record))

    async def list_source(self, caller):
        """The newest page of the caller's publications (see ``list_source_page``)."""
        return (await self.list_source_page(caller))[0]

    async def list_source_page(self, caller, cursor=None):
        """``(rows, next_cursor)``: newest first, at most MAX_LIST rows; ``next_cursor`` is ``None`` at the end."""
        source = await self.auth.source(caller)
        after = _decode_cursor(cursor)

        async def accept(record):
            return record['source']['user_id'] == source.user_id
        return await _listing(lambda cursor, limit: self.store.page('source', source.user_id, cursor, limit), after,
                              self.store.get, accept, self._summary)

    # -- target side -----------------------------------------------------------

    async def policy_get(self, caller, space):
        await self.auth.reviewer(caller, space)
        return await self.store.policy(space)

    async def policy_set(self, caller, space, *, mode, proposers, expected_revision):
        principal = await self.auth.reviewer(caller, space)
        if mode not in v.MODES or type(proposers) is not list:
            refuse('publication_input')
        current = await self.store.policy(space)
        if v.integer(expected_revision, 0) != current['revision']:
            refuse('publication_stale')
        rows = sorted({(p['kind'], p['id']): p for p in (v.principal(p) for p in proposers)}.values(),
                      key=lambda p: (p['kind'], p['id']))
        if any(p['kind'] == 'agent' for p in rows):
            refuse('publication_input')
        new = {'version': v.VERSION, 'space_id': space, 'revision': current['revision'] + 1, 'mode': mode,
               'proposers': rows, 'updated_by': principal, 'updated_at': self.clock()}
        await self.store.set_policy(current, new)
        return new

    async def list_target(self, caller, space):
        """The newest page of the snapshots submitted to ``space`` (see ``list_target_page``)."""
        return (await self.list_target_page(caller, space))[0]

    async def list_target_page(self, caller, space, cursor=None):
        await self.auth.reviewer(caller, space)
        after = _decode_cursor(cursor)
        space = v.space_id(space)

        async def accept(record):
            return (record['destination']['space_id'] == space and record['state'] in v.TARGET_VISIBLE
                    and record['submission'] is not None and await self.store.target_current(record))
        return await _listing(lambda cursor, limit: self.store.page('target', space, cursor, limit), after,
                              self.store.get, accept, self._summary)

    async def _load_visible(self, publication_id):
        record = await self._load(publication_id)
        if (record['state'] not in v.TARGET_VISIBLE or record['submission'] is None
                or not await self.store.target_current(record)):
            refuse('publication_not_found')
        return record

    async def get_target(self, caller, publication_id):
        record = await self._load_visible(publication_id)
        try:
            await self.auth.reviewer(caller, record['destination']['space_id'])
        except PublicationRefusal as refusal:
            # A read must not tell a non-reviewer that this identifier exists.
            refuse('publication_not_found' if refusal.code == 'publication_authority' else refusal.code)
        await self._repair(record)
        application = await self._application(record)
        return self._with(await self.store.target_view(record), application)

    async def review(self, caller, publication_id, decision, expected, reason=''):
        if decision not in ('approve', 'reject'):
            refuse('publication_input')
        async with self.store.lock(publication_id):
            record = await self._load_visible(publication_id)
            space = record['destination']['space_id']
            principal = await self.auth.reviewer(caller, space)
            expected = _claim(expected)
            # The approver may not be the agent that authored or submitted the snapshot.
            if principal['kind'] == 'agent' and principal['id'] in (
                    record['author']['agent_id'], record['submission']['by']['id']):
                refuse('publication_authority')
            if decision == 'approve':
                await self.auth.source_current(record['source'], record['author'], record['submission']['by'])
                try:
                    await self.auth.destination(space)
                except PublicationRefusal as refusal:
                    refuse(refusal.code if refusal.code == 'publication_unavailable' else 'publication_destination')
                policy = await self.store.policy(space)
                new = v.apply_action(record, 'approve', principal, self.clock(), expected=expected,
                                     policy_revision=policy['revision'])
            else:
                new = v.apply_action(record, 'reject', principal, self.clock(), expected=expected, reason=reason)
                await self._withdraw(record)
            await self.store.replace(record, new)
            if new['state'] == 'approved':
                await self._publish_approved(new)
        if new['state'] != 'approved':
            return await self.store.target_view(new)
        # #1531: the approval is applied at once; the approver is the trigger, not the authority.
        new, application = await self._run_apply(caller, new)
        return self._with(await self.store.target_view(new), application)

    # -- PUB-2 executor primitives (server-side only; no tool or route) --------

    async def _revalidate(self, record):
        """Everything that must still hold at the commit boundary of an approved snapshot."""
        await self.auth.source_current(record['source'], record['author'], record['submission']['by'])
        space = record['destination']['space_id']
        await self.auth.destination(space)
        authorization = record['authorization']
        if authorization['kind'] == 'manager_approval':
            if not await self.auth.reviewer_current(authorization['by'], space):
                refuse('publication_authority')
            return
        policy = await self.store.policy(space)
        user_id = record['source']['user_id']
        if (policy['mode'] != 'direct'
                or not await self.auth.recipients(user_id) & {(p['kind'], p['id']) for p in policy['proposers']}
                or 'write' not in await self.auth.principal_actions(record['submission']['by'], space)):
            refuse('publication_authority')

    async def begin_apply(self, publication_id, expected, *, executor):
        """The only way into ``applying``: revalidates current authority, then binds the snapshot."""
        actor = {'kind': 'executor', 'id': v.label(executor, 64)}
        async with self.store.lock(publication_id):
            record = await self._load(publication_id)
            if record['state'] not in ('approved', 'recovery_required'):
                refuse('publication_state')
            await self._revalidate(record)
            await self._publish_approved(record)
            new = v.apply_action(record, 'begin_apply', actor, self.clock(), expected=_claim(expected))
            await self.store.replace(record, new)
            return v.source_view(new)

    async def _executor_step(self, publication_id, action, expected, executor):
        actor = {'kind': 'executor', 'id': v.label(executor, 64)}
        async with self.store.lock(publication_id):
            record = await self._load(publication_id)
            new = v.apply_action(record, action, actor, self.clock(), expected=_claim(expected))
            await self.store.replace(record, new)
            return v.source_view(new)

    async def complete(self, publication_id, expected, *, executor):
        return await self._executor_step(publication_id, 'complete', expected, executor)

    async def recover(self, publication_id, expected, *, executor):
        return await self._executor_step(publication_id, 'recover', expected, executor)

    async def reconcile(self, publication_id, expected, *, executor):
        return await self._executor_step(publication_id, 'reconcile', expected, executor)
