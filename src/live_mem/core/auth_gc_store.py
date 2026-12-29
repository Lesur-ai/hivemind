"""Store-authorized garbage collection with a durable reviewed-set proof."""
from hivemind_authority.loader import offload_read

import asyncio
from contextlib import AsyncExitStack
from datetime import datetime, timedelta
from hashlib import sha256
import json
from uuid import UUID, uuid4, uuid5
from dataclasses import asdict, dataclass

from hivemind_authority.protocol import Audit, StoreError

from .auth_mid import MidStorage
from .auth_policy import (RequestIdentity, store_credential_actions, store_job_admit, store_job_operator,
                          store_managed_identity, store_managed_operator)

LIMIT = 1024 * 1024
# Old notes in one reviewed GC set; the rest follows in the next run (#3722).
GC_WINDOW = 512


class GcError(RuntimeError):
    """Redacted, stable refusal for store-backed GC."""


@dataclass(frozen=True, slots=True)
class _NoteAuthor:
    authorship_version: int
    note_id: str
    agent_id: str
    owner_kind: str
    owner_id: str
    origin_instance_id: str
    association_kind: str
    associated_principal_id: str | None
    association_revision: int
    agent: str


_AUTHOR_FIELDS = frozenset(_NoteAuthor.__dataclass_fields__)
_AUTHOR_MARKERS = _AUTHOR_FIELDS - {'agent'}


def read_author(content):
    from .live_note_format import split_live_note_front_matter
    if type(content) is not str or len(content.encode('utf8')) > LIMIT:
        raise GcError('control_input')
    parsed = split_live_note_front_matter(content)
    if parsed is None:
        return None
    values, seen, invalid = {}, False, False
    for line in parsed[0].split('\n'):
        key, separator, raw = line.partition(':')
        key = key.strip()
        if not separator or key not in _AUTHOR_FIELDS:
            continue
        seen = seen or key in _AUTHOR_MARKERS
        if key in values:
            invalid = True
        try:
            values[key] = json.loads(raw)
        except (ValueError, TypeError):
            invalid = True
    if not seen:
        return None
    if invalid or set(values) != _AUTHOR_FIELDS:
        raise GcError('control_input')
    author = _NoteAuthor(**values)
    from hivemind_identity.values import canonical_uuid
    try:
        for value in (author.note_id, author.agent_id, author.owner_id, author.origin_instance_id):
            canonical_uuid(value)
        if author.associated_principal_id is not None:
            canonical_uuid(author.associated_principal_id)
    except Exception:
        raise GcError('control_input') from None
    if ((author.authorship_version, author.owner_kind) not in ((2, 'agent'), (3, 'operator-internal'))
            or author.owner_id != author.agent_id
            or author.owner_kind == 'operator-internal' and author.association_kind != 'none'
            or author.association_kind not in ('none', 'user', 'service_account')
            or (author.association_kind == 'none') != (author.associated_principal_id is None)
            or type(author.association_revision) is not int or author.association_revision < 0
            or type(author.agent) is not str or not author.agent):
        raise GcError('control_input')
    return author


def source_reference(key, content):
    author = read_author(content)
    common = dict(key=key, content_sha256=sha256(content.encode('utf8')).hexdigest())
    return dict(common, kind='note', author=asdict(author)) if author is not None else dict(
        common, kind='unclaimed', origin_instance_id=None)


def union_sources(*groups):
    merged = {}
    for group in groups:
        for row in group:
            if type(row) is not dict or type(row.get('key')) is not str:
                raise GcError('control_input')
            old = merged.get(row['key'])
            if old is not None and old != row:
                raise GcError('control_conflict')
            merged[row['key']] = row
    return [merged[key] for key in sorted(merged)]


def _confirmation(context):
    value = {k: v for k, v in context.items() if k not in ('eligible_set_token', 'started_at_utc', 'space_id', 'reviewed_digest')}
    return 'gc-set-v2:' + sha256(_json(value).encode()).hexdigest()


def notice_key(context):
    note_id = str(uuid5(UUID(context['deployment_id']), context['eligible_set_token'] + '/' + context['space_id']))
    return context['space_id'] + '/live/gc_' + note_id + '.md'


def notice_content(context):
    maint = context['maintenance']
    key = notice_key(context)
    fields = dict(timestamp=context['started_at_utc'], category='observation', tags=['gc', context['mode']],
        space_id=context['space_id'], authorship_version=3, note_id=key.rsplit('_', 1)[-1][:-3],
        agent_id=maint['agent_id'], owner_kind='operator-internal', owner_id=maint['agent_id'],
        origin_instance_id=maint['origin_instance_id'], association_kind='none', associated_principal_id=None,
        association_revision=maint['association_revision'], agent=maint['agent'], gc_context=context)
    return '---\n' + '\n'.join(k + ': ' + _json(v) for k, v in fields.items()) + \
        '\n---\n\nOperator requested exact GC maintenance. Subject provenance is recorded separately; unknown authors remain unclaimed.\n'


def _notice_matches(content, context):
    """Match this proposal's notice while allowing its original creation time."""
    from .live_note_format import split_live_note_front_matter
    parsed = split_live_note_front_matter(content) if type(content) is str else None
    if parsed is None:
        return False
    values = []
    for line in parsed[0].split('\n'):
        key, separator, raw = line.partition(':')
        if separator and key.strip() == 'gc_context':
            try:
                values.append(json.loads(raw))
            except (TypeError, ValueError):
                return False
    if len(values) != 1 or type(values[0]) is not dict:
        return False
    previous = values[0]
    if (previous.get('eligible_set_token') != context.get('eligible_set_token')
            or previous.get('reviewed_digest') != context.get('reviewed_digest')
            or previous.get('deployment_id') != context.get('deployment_id')
            or previous.get('space_id') != context.get('space_id')
            or type(previous.get('started_at_utc')) is not str):
        return False
    normalized = dict(context, started_at_utc=previous['started_at_utc'])
    return content == notice_content(normalized)


_APPLY_NAMESPACE = UUID('32b2d60e-0df2-58b8-9af8-3c136a440e44')


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _uuid4_from_digest(value):
    """Deterministic UUID with the v4 shape required by the #1728 receipt API."""
    raw = bytearray(sha256(value.encode()).digest()[:16])
    raw[6] = (raw[6] & 0x0f) | 0x40
    raw[8] = (raw[8] & 0x3f) | 0x80
    return str(UUID(bytes=bytes(raw)))


class NativeGC:
    """GC admission, proposal and effects backed only by the authority store."""

    def __init__(self, runtime, locks=None):
        self.runtime = runtime
        self.locks = locks
        self.lock = asyncio.Lock()

    @staticmethod
    def _require_space(space):
        if type(space) is not str or not space:
            raise GcError('gc_space_required')
        from hivemind_identity.authority_values import space_id
        try:
            space_id(space)
        except Exception:
            raise GcError('control_input') from None

    def _actor(self, identity, *, audit_refusal=False, space=''):
        if getattr(self.runtime, 'authority', None) is None:
            raise GcError('gc_authority_store_required')
        if type(identity) is not RequestIdentity or identity.mode not in ('managed', 'job'):
            raise GcError('gc_managed_operator_required')
        if (not getattr(self.runtime, 'native_route_ready', False)
                or getattr(self.runtime, 'state', None) != 'ready'
                or not getattr(self.runtime.mid, 'ready', False)):
            raise GcError('control_authority')
        try:
            q = self.runtime.authority_reader()
            credential = q.resolve('credential', identity.token_hash)
            if credential is None:
                raise GcError('control_authority')
            if identity.mode == 'job':
                # #2925: a queued GC job keeps its agent past the credential's lifetime.
                admitted = store_job_admit(q, identity, self.runtime.clock())
            else:
                admitted = store_managed_identity(q, {
                    'type': 'auth17', 'mode': 'managed', 'credential_id': identity.credential_id,
                    'token_hash': identity.token_hash, 'agent_id': identity.agent_id,
                    'association_revision': identity.association_revision,
                    'tenant_id': credential['tenant_id'],
                }, self.runtime.clock())
            if (admitted.principal_id, admitted.credential_id, admitted.association_revision) != (
                    identity.agent_id, identity.credential_id, identity.association_revision):
                raise GcError('control_authority')
            info = dict(type='auth17', mode='managed', tenant_id=admitted.tenant_id,
                        credential_id=identity.credential_id, token_hash=identity.token_hash,
                        agent_id=identity.agent_id, association_revision=identity.association_revision)
            if not (store_job_operator(q, admitted) if identity.mode == 'job'
                    else store_managed_operator(q, info, self.runtime.clock())):
                if audit_refusal:
                    self._audit(identity, 'gc.admission', 'refused', space,
                                dict(reason='operator_required', space_id=space), unique=True)
                raise GcError('gc_managed_operator_required')
            if space:
                try:
                    actions = store_credential_actions(q, admitted, space)
                except Exception:
                    raise GcError('control_authority') from None
                if 'manage' not in actions:
                    raise GcError('control_authority')
            credential = q.scoped(admitted.tenant_id).get('credentials', (identity.credential_id,))
            agent = q.scoped(admitted.tenant_id).get('agents', (identity.agent_id,))
            deployment = q.deployment()
            if credential is None or agent is None or deployment is None:
                raise GcError('control_authority')
            return dict(transport_inventory_id=identity.credential_id,
                        credential_id=identity.credential_id,
                        inventory_operation_id=deployment['deployment_id'],
                        agent_id=identity.agent_id,
                        association_revision=identity.association_revision, tenant_id=admitted.tenant_id,
                        credential_kind=credential['kind'], agent=agent['name'],
                        origin_instance_id=deployment['instance_id'])
        except GcError:
            raise
        except Exception as exc:
            if audit_refusal:
                self._audit(identity, 'gc.admission', 'refused', space,
                            dict(reason='operator_required', space_id=space), unique=True)
            raise GcError('gc_managed_operator_required') from exc

    def _audit(self, identity, action, outcome, target, detail, *, event_id=None, unique=False):
        """Append or verify a deterministic store audit event; never persist note text."""
        deployment = self.runtime.authority_snapshot().deployment
        event_id = event_id or (str(uuid4()) if unique else None)
        if event_id is None:
            raise GcError('control_input')
        event = Audit(event_id, self.runtime.clock(), 'agent', identity.agent_id, 'credential',
                      identity.credential_id, action, 'gc', target or 'all', outcome, _json(detail))
        try:
            if action == 'gc.apply' and outcome == 'success':
                proposal_token = json.loads(detail.get('reason', '{}')).get('proposal')
                if type(proposal_token) is not str:
                    raise GcError('control_recovery_required')
                proposal_id = str(uuid5(UUID(deployment['deployment_id']), 'gc.propose:' + proposal_token))
                version = self.runtime.authority.store_version
                def apply(tx):
                    proposal = tx.audit_event(proposal_id)
                    if proposal is None or proposal['action'] != 'gc.propose':
                        raise StoreError('conflict')
                self.runtime.authority.transact(None, version, event, apply)
            else:
                self.runtime.authority.append_audit(event)
        except StoreError as exc:
            if str(exc) != 'conflict':
                raise GcError('control_recovery_required') from None
            try:
                row = self.runtime.authority.read(None, lambda q: q.audit_event(event_id))
                fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action',
                          'target_kind', 'target_id', 'outcome', 'detail')
                if row is None or any(row[k] != getattr(event, k) for k in fields):
                    raise GcError('control_recovery_required')
            except Exception:
                raise GcError('control_recovery_required') from None
        return event_id

    @staticmethod
    def _selection_digest(context):
        selected = dict(
            requested_space_id=context['requested_space_id'],
            max_age_days=context['max_age_days'], mode=context['mode'],
            selected_keys=context['selected_keys'], selected_sources=context['selected_sources'])
        return sha256(_json(selected).encode()).hexdigest()

    def _spaces(self, requested_space, identity, tenant_id):
        self._require_space(requested_space)
        rows = self.runtime.authority_snapshot().tables['spaces']
        matches = [row for row in rows if row['space_id'] == requested_space
                   and row['tenant_id'] == tenant_id and row['status'] == 'active'
                   and row['retired_at'] is None]
        if len(matches) != 1:
            raise GcError('control_authority')
        self._actor(identity, space=requested_space)
        return [requested_space]

    async def _observe(self, key):
        return await self.runtime.storage.read_exact_observation(key, max_bytes=LIMIT)

    async def scan(self, identity, requested_space='', max_age=7, mode='delete_only', selected_keys=None):
        self._require_space(requested_space)
        if type(max_age) is not int or not 0 <= max_age <= 365000:
            raise GcError('control_input')
        if selected_keys is not None and (type(selected_keys) is not list or len(selected_keys) > 512
                or any(type(key) is not str for key in selected_keys)
                or len(set(selected_keys)) != len(selected_keys)):
            raise GcError('control_input')
        if mode not in ('delete_only', 'consolidate'):
            raise GcError('control_input')
        maintenance = self._actor(identity, audit_refusal=True, space=requested_space)
        spaces = self._spaces(requested_space, identity, maintenance['tenant_id'])
        if len(spaces) > 512:
            raise GcError('control_capacity')
        cutoff = datetime.fromisoformat(self.runtime.clock()) - timedelta(days=max_age)
        # #3722: one reviewed set holds at most one window of old notes; a
        # larger backlog is reported and cleaned by the next run, never refused.
        window = GC_WINDOW
        if mode == 'consolidate':
            from .consolidator import get_consolidator
            window = min(window, getattr(get_consolidator(), '_max_notes', 200) - 1)
            if selected_keys is not None and len(selected_keys) > window:
                raise GcError('control_capacity')
        refs, more = [], False
        for sid in spaces:
            prefix = sid + '/live/'
            async for row in self._listed(prefix):
                key = row.key
                if (type(key) is not str or len(key.encode('utf8')) > 1024
                        or any(ord(char) < 32 or ord(char) == 127 for char in key)):
                    raise GcError('control_input')
                relative = key.removeprefix(prefix)
                if '/' in relative or relative.startswith('.') or not relative.endswith('.md'):
                    continue
                if selected_keys is not None and key not in selected_keys:
                    continue
                observation = await self._observe(key)
                if observation is None:
                    raise GcError('gc_reviewed_set_changed')
                try:
                    content = observation.content.decode('utf8')
                except UnicodeError:
                    continue
                author = read_author(content)
                if selected_keys is None and (author is None or author.owner_kind != 'agent'):
                    continue
                from .live_note_format import split_live_note_front_matter
                header = split_live_note_front_matter(content)
                timestamps = [] if header is None else [line.partition(':')[2].strip()
                    for line in header[0].split('\n') if line.partition(':')[0].strip() == 'timestamp']
                try:
                    stamp = datetime.fromisoformat(json.loads(timestamps[0])) if len(timestamps) == 1 else None
                    old = stamp is not None and stamp.tzinfo is not None and stamp <= cutoff
                except (TypeError, ValueError):
                    old = False
                if author is None and selected_keys is not None and not old:
                    from .gc import _parse_live_note_filename
                    parsed = _parse_live_note_filename(relative)
                    old = parsed is not None and parsed[0] <= cutoff.strftime('%Y%m%dT%H%M%S')
                if not old:
                    continue
                facade = _ReadFacade(self.runtime.storage, sid)
                from .publication import deferred_notes
                if await deferred_notes(facade, sid, [dict(key=key, content=content)]):
                    continue
                from .short_receipts import deferred_receipted_notes
                if await deferred_receipted_notes(facade, sid, [dict(key=key, content=content)]):
                    continue
                if len(refs) >= window:
                    more = True
                    break
                refs.append(source_reference(key, content))
        refs = union_sources(refs)
        keys = sorted(row['key'] for row in refs)
        if selected_keys is not None and sorted(selected_keys) != keys:
            raise GcError('control_input')
        context = dict(deployment_id=(await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_snapshot)).deployment['deployment_id'],
            requested_space_id=requested_space, space_id=requested_space, max_age_days=max_age, mode=mode,
            purpose='native_operator_gc_' + mode, selected_sources=refs,
            requester=dict(agent_id=identity.agent_id, credential_id=identity.credential_id,
                           association_revision=identity.association_revision), maintenance=maintenance,
            selected_keys=keys, started_at_utc=self.runtime.clock(), eligible_set_token='')
        context['eligible_set_token'] = _confirmation(context)
        context['reviewed_digest'] = self._selection_digest(context)
        context['more_old_notes'] = more
        return context

    async def _listed(self, prefix):
        """Every object under ``prefix``, one exact page at a time (#3722)."""
        after = ''
        while True:
            rows, more = await self.runtime.storage.list_exact_page(prefix, start_after=after, max_keys=1000)
            for row in rows:
                yield row
            if not more:
                return
            after = rows[-1].key

    def _propose(self, identity, context):
        token = context['eligible_set_token']
        event_id = str(uuid5(UUID(context['deployment_id']), 'gc.propose:' + token))
        details = dict(space_id=context['requested_space_id'], object_digest=context['reviewed_digest'],
                       count=len(context['selected_keys']), reason=_json(dict(
                           requested_space_id=context['requested_space_id'], max_age_days=context['max_age_days'],
                           mode=context['mode'], explicit_selection_digest=sha256(
                               _json(context['selected_keys']).encode()).hexdigest())))
        self._audit(identity, 'gc.propose', 'success', token, details, event_id=event_id)
        return event_id

    def validate_bound(self, request, payload):
        # GC writes on the authority store are mediated by StoreMidPayload. The
        # retained-v3 GcPayload is never admitted after the store cutover.
        raise GcError('control_authority')

    def validate_current(self, request, payload, snapshot=None):
        raise GcError('control_authority')

    async def run(self, identity, space='', max_age=7, confirm=False, delete_only=False, expected='', selected_keys=None,
                  *, resolve_partial=False, expected_resolution=''):
        if type(identity) is not RequestIdentity or identity.mode not in ('managed', 'job'):
            return dict(status='error', reason='gc_managed_operator_required')
        self._require_space(space)
        if resolve_partial or expected_resolution:
            raise GcError('control_input')
        mode = 'delete_only' if delete_only else 'consolidate'
        if confirm and not expected:
            return dict(status='error', reason='eligible_set_confirmation_required')
        async with self.lock:
            context = await self.scan(identity, space, max_age, mode, selected_keys)
            if not confirm:
                proposal_id = self._propose(identity, context)
                return dict(status='ok', mode='dry-run', eligible_set_token=context['eligible_set_token'],
                    proposal_id=proposal_id, reviewed_set_digest=context['reviewed_digest'],
                    selected_keys=context['selected_keys'], selected_sources=context['selected_sources'],
                    requester=context['requester'],
                    maintenance=context['maintenance'], total_old_notes=len(context['selected_sources']),
                    more_old_notes=context['more_old_notes'])
            if expected != context['eligible_set_token']:
                self._audit(identity, 'gc.apply', 'refused', expected or 'unknown',
                    dict(space_id=space, object_digest=context['reviewed_digest'], count=len(context['selected_keys']),
                         reason='gc_reviewed_set_changed'), unique=True)
                return dict(status='conflict', reason='gc_reviewed_set_changed')
            proposal_id = str(uuid5(UUID(context['deployment_id']), 'gc.propose:' + expected))
            proposal = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_event(proposal_id)))
            expected_reason = dict(requested_space_id=context['requested_space_id'],
                max_age_days=context['max_age_days'], mode=context['mode'],
                explicit_selection_digest=sha256(_json(context['selected_keys']).encode()).hexdigest())
            if (proposal is None or proposal['action'] != 'gc.propose'
                    or json.loads(proposal['detail']).get('object_digest') != context['reviewed_digest']
                    or json.loads(proposal['detail']).get('count') != len(context['selected_keys'])
                    or json.loads(proposal['detail']).get('reason') != _json(expected_reason)):
                self._audit(identity, 'gc.apply', 'refused', expected,
                    dict(space_id=space, object_digest=context['reviewed_digest'],
                         count=len(context['selected_keys']), reason='eligible_set_proposal_required'), unique=True)
                return dict(status='error', reason='eligible_set_proposal_required')
            # The existing proposal audit freezes the synthetic notice across retries.
            context['started_at_utc'] = proposal['at_utc']
            spaces = [context['space_id']]
            async with AsyncExitStack() as stack:
                if self.locks is not None:
                    for sid in spaces:
                        await stack.enter_async_context(self.locks.consolidation(sid))
                current = await self.scan(identity, space, max_age, mode, selected_keys)
                if current['reviewed_digest'] != context['reviewed_digest']:
                    self._audit(identity, 'gc.apply', 'refused', expected,
                        dict(space_id=space, object_digest=current['reviewed_digest'],
                             count=len(current['selected_keys']), reason='gc_reviewed_set_changed'), unique=True)
                    return dict(status='conflict', reason='gc_reviewed_set_changed')
                deleted = []
                sinks = {sid: GcStorage(self, identity, sid, dict(context, space_id=sid)) for sid in spaces}
                try:
                    for sid, sink in sinks.items():
                        await sink.verify_reviewed()
                    for sid, sink in sinks.items():
                        remaining = [key for key in context['selected_keys'] if key.startswith(sid + '/')]
                        if not remaining:
                            continue
                        await sink.create_notice()
                        if delete_only:
                            for key in remaining:
                                await sink.delete(key)
                                deleted.append(key)
                        else:
                            from .consolidator import get_consolidator
                            from .analytics.activity import observe_gc_consolidation
                            result = await observe_gc_consolidation(get_consolidator(), sid, agent='',
                                enforce_cooldown=False,
                                note_keys=[notice_key(dict(context, space_id=sid))] + remaining, storage=sink)
                            if result.get('reason') == 'selected_note_quarantined':
                                raise GcError('selected_note_quarantined')
                            if result.get('status') != 'ok' or not set(remaining) <= set(sink.deleted):
                                raise GcError('control_conflict')
                            deleted.extend(key for key in remaining if key not in deleted)
                        await sink.cleanup_notice()
                    return dict(status='ok', mode=mode, deleted_note_keys=sorted(deleted),
                                reviewed_set_digest=context['reviewed_digest'], proposal_id=proposal_id,
                                more_old_notes=current['more_old_notes'])
                except Exception as exc:
                    deleted = sorted(set(deleted).union(*(sink.deleted for sink in sinks.values())))
                    return dict(status='partial', reason=str(exc) if isinstance(exc, GcError) else 'gc_effect_refused',
                                deleted_note_keys=sorted(deleted), proposal_id=proposal_id)


class _ReadFacade:
    def __init__(self, storage, space):
        self.storage, self.space = storage, space

    async def get(self, key):
        observation = await self.storage.read_exact_observation(key, max_bytes=LIMIT)
        return None if observation is None else observation.content.decode('utf8')


class GcStorage(MidStorage):
    """Consolidator facade whose final delete boundary cannot escape the proposal."""

    def __init__(self, gc, identity, space, context):
        self.gc, self.identity, self.space, self.context = gc, identity, space, context
        super().__init__(gc.runtime.mid, identity, space, '')
        self._notice_consumed = False
        self.refs = {row['key']: row for row in context['selected_sources'] if row['key'].startswith(space + '/')}
        self.notice = notice_key(context)
        self.deleted = set()

    def _evidence_key(self, key):
        from .consolidation_journal import journal_key
        from .short_trash import trash_key
        return type(key) is str and (journal_key(key, self.space) or trash_key(key, self.space))

    def _notice_text(self):
        observed = self.observations.get(self.notice)
        return observed.content.decode('utf8') if observed is not None else notice_content(self.context)

    def selected_note(self, content):
        # Only exact frozen inputs, never the parent's global native selector.
        if type(content) is not str:
            return False
        digest = sha256(content.encode()).hexdigest()
        return (any(digest == ref['content_sha256'] for ref in self.refs.values()) or
                not self._notice_consumed and content == self._notice_text())

    def key(self, key, *, read=False):
        if (type(key) is not str or len(key.encode('utf8')) > 1024
                or any(ord(char) < 32 or ord(char) == 127 for char in key)):
            raise GcError('gc_never_drop_guard')
        prefix = self.space + '/'
        from .hivemind.layout import node_key, members_key, node_status_key
        technical = (self._evidence_key(key) or key == self.space + '/journal/pending/'
                     or key in (node_key(self.space), members_key(self.space), node_status_key(self.space)))
        # Journal.consumed observes other batches; only reads may cross selection.
        live_read = (read and key.startswith(self.space + '/live/') and key.endswith('.md')
                     and '/' not in key[len(self.space + '/live/'):])
        allowed = (live_read or technical or key in self.refs or key == self.notice or key.startswith(self.space + '/bank/')
                   or key in (self.space + '/_synthesis.md', self.space + '/_meta.json', self.space + '/_rules.md'))
        if not key.startswith(prefix) or '..' in key.split('/') or not allowed:
            raise GcError('gc_never_drop_guard')

    async def guard(self):
        self.gc._actor(self.identity, space=self.space)
        await super().guard()

    async def _commit_effect(self, *args, **kwargs):
        await self.guard()
        return await super()._commit_effect(*args, **kwargs)

    async def get(self, key):
        self.key(key, read=True)
        await self.guard()
        if self._evidence_key(key):
            return await super().get(key)
        if key == self.notice and self._notice_consumed:
            return None
        observation = await self.gc._observe(key)
        if key in self.observations and self.observations[key] != observation:
            raise GcError('gc_reviewed_set_changed')
        self._remember_observation(key, observation, check=False)
        if observation is None and key == self.notice:
            return notice_content(self.context)
        return None if observation is None else observation.content.decode('utf8')

    async def get_json(self, key):
        text = await self.get(key)
        return None if text is None else json.loads(text)

    async def exists(self, key):
        return await self.get(key) is not None

    async def list_objects(self, prefix, max_keys=0):
        if prefix == self.space + '/journal/pending/':
            return await super().list_objects(prefix, max_keys)
        if prefix != self.space + '/live/' and not prefix.startswith(self.space + '/bank/'):
            raise GcError('gc_never_drop_guard')
        result = []
        async for row in self._pages(prefix):
            result.append(dict(Key=row.key, Size=row.size))
            if max_keys and len(result) >= max_keys:
                break
        return result

    async def list_and_get(self, prefix, exclude_keep=True, *, nested=None):
        if prefix == self.space + '/live/':
            keys = [self.notice, *sorted(self.refs)]
        else:
            keys = [row['Key'] for row in await self.list_objects(prefix)]
        result = []
        for key in keys:
            if key == self.notice and self._notice_consumed:
                continue
            if exclude_keep and key.endswith('/.keep'):
                continue
            if nested is not None and '/' in key[len(prefix):]:
                nested.append(key)
                continue
            content = await self.get(key)
            if content is None:
                if key == self.notice:
                    content = notice_content(self.context)
                else:
                    raise GcError('gc_reviewed_set_changed')
            if key in self.refs:
                ref = source_reference(key, content)
                if ref != self.refs[key]:
                    raise GcError('gc_reviewed_set_changed')
                self.note_sources[key] = ref
            result.append(dict(key=key, size=len(content.encode()), content=content))
        return result

    async def verify_reviewed(self):
        await self.guard()
        for key, ref in self.refs.items():
            content = await self.get(key)
            if content is None or source_reference(key, content) != ref:
                raise GcError('gc_reviewed_set_changed')

    def capture_selection(self, keys):
        if any(key not in self.refs and key != self.notice for key in keys):
            raise GcError('gc_never_drop_guard')
        self.note_sources = {key: (self.refs[key] if key in self.refs else
            source_reference(key, self._notice_text())) for key in keys}

    async def create_notice(self):
        # The store MID policy permits cleanup but intentionally rejects live-note
        # creation outside its reviewed GC payload. Supply the deterministic notice
        # as an in-memory consolidation input instead.
        await self.guard()
        observation = await self.gc._observe(self.notice)
        if observation is not None and not _notice_matches(observation.content.decode('utf8'), self.context):
            raise GcError('gc_reviewed_set_changed')

    async def cleanup_notice(self):
        observation = await self.gc._observe(self.notice)
        if observation is not None:
            if not _notice_matches(observation.content.decode('utf8'), self.context):
                raise GcError('gc_reviewed_set_changed')
            await self.delete(self.notice)

    async def put_create_once(self, key, content):
        self.key(key)
        if not self._evidence_key(key):
            raise GcError('gc_never_drop_guard')
        return await super().put_create_once(key, content)

    async def put(self, key, content, content_type='text/plain; charset=utf-8'):
        self.key(key)
        if (key == self.notice or key not in self.refs and not (
                key.startswith(self.space + '/bank/') or key in (self.space + '/_synthesis.md', self.space + '/_meta.json'))):
            raise GcError('gc_never_drop_guard')
        return await super().put(key, content, content_type)

    async def put_json(self, key, value):
        self.key(key)
        await self.put(key, json.dumps(value, ensure_ascii=False, indent=2), 'application/json')

    async def delete(self, key):
        self.key(key)
        from .short_trash import trash_key, validate, identifier_of, is_expired
        if trash_key(key, self.space):
            document = validate(await self.get(key), self.space, identifier_of(key, self.space))
            source = document['source_key']
            expected = (source_reference(source, self._notice_text()) if source == self.notice
                        else self.refs.get(source))
            if not is_expired(document) or source_reference(source, document['content']) != expected:
                raise GcError('gc_never_drop_guard')
            await super().delete(key)
            return
        if key != self.notice and key not in self.refs:
            raise GcError('gc_never_drop_guard')
        await self.guard()
        prior = await self.gc._observe(key)
        if prior is None:
            if key in self.refs:
                raise GcError('gc_reviewed_set_changed')
            self._notice_consumed = True
            return
        if key in self.refs and source_reference(key, prior.content.decode('utf8')) != self.refs[key]:
            raise GcError('gc_reviewed_set_changed')
        try:
            await self.gc.runtime.mid.commit(self.identity, self.space, '', key, 'delete',
                prior.content.decode('utf8'), prior.etag, prior.content.decode('utf8'),
                attempt_id=_uuid4_from_digest(self.context['eligible_set_token'] + ':delete:' + key))
        except Exception:
            current = await self.gc._observe(key)
            if current is not None and current.etag != prior.etag:
                raise GcError('gc_reviewed_set_changed') from None
            raise
        self._remember_observation(key, None, check=False)
        if key == self.notice:
            self._notice_consumed = True
        if key in self.refs:
            self.deleted.add(key)
            digest = self.gc._selection_digest(self.context)
            event_id = str(uuid5(UUID(self.context['deployment_id']),
                                 'gc.apply:' + self.context['eligible_set_token'] + ':' + key))
            self.gc._audit(self.identity, 'gc.apply', 'success', self.context['eligible_set_token'],
                dict(space_id=self.space, object_digest=digest, count=1,
                     reason=_json(dict(proposal=self.context['eligible_set_token'],
                                       key_digest=sha256(key.encode()).hexdigest()))), event_id=event_id)
