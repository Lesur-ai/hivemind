"""SHORT's real LiveService boundary: one store-audited, process-owned note commit."""
from hivemind_authority.loader import offload_read
from hivemind_authority import effect_window
from hivemind_inference.selective_maintenance import spawn_owned
from hivemind_authority.audit import append_memory_audit
import asyncio
from contextlib import contextmanager
from dataclasses import replace
from hashlib import sha256
import json
from uuid import UUID, uuid5

from .auth_policy import RequestIdentity, RuntimeRefusal
from .control_errors import ControlError
from .short_capacity import LiveNoteCapacity


MAX_SHORT_PATHS = 2000


def store_short_audit_details(space_id, key, data, marker, association_revision, incarnation):
    digest = sha256(data).hexdigest()
    details = {'space_id': space_id, 'object_key': key, 'content_sha256': digest,
               'content_bytes': len(data), 'space_incarnation': incarnation}
    if marker is not None and marker['v'] == 2:
        details.update(request_sha256=marker['request_sha256'])
        if association_revision is not None:
            if type(association_revision) is not int or association_revision < 0:
                raise ControlError('control_input')
            details['revision'] = association_revision
    from .job_fence import bind_worker_details
    return bind_worker_details(details)


class ReceiptDeadlineExpired(ControlError):
    def __init__(self):
        super().__init__('control_input')


class ReceiptClockRegressed(ControlError):
    def __init__(self):
        super().__init__('control_authority')


class ShortCommitAdapter:
    def __init__(self, runtime):
        self.runtime = runtime
        self.live_capacity = LiveNoteCapacity(runtime)
        self.paths = {}
        self._path_users = {}
        self.tasks = set()

    def label(self, identity, key, content):
        from .auth_authorship import NoteAuthor, label_note
        space = key.split('/', 1)[0]
        actual = self.runtime.short_receipts.authorize_effect(identity, space)
        agent = self.runtime.authority_reader().scoped(actual.tenant_id).get('agents', (identity.agent_id,))
        if agent is None or agent['status'] != 'active' or agent['revision'] != identity.association_revision:
            raise ControlError('control_authority')
        note_id = key.rsplit('_', 1)[-1].removesuffix('.md')
        owner = agent['owner_user_id'] if agent['kind'] == 'owned' else None
        author = NoteAuthor(2, note_id, identity.agent_id, 'agent', identity.agent_id,
                            self.runtime.authority_snapshot().deployment['instance_id'], 'user' if owner else 'none', owner,
                            identity.association_revision, agent['name'])
        return label_note(content, author)

    def identity(self, info):
        if not self.runtime.native_route_ready or type(info) is not dict or info.get('type') != 'auth17':
            raise RuntimeRefusal('auth_runtime_authority')
        identity = RequestIdentity(*(info.get(k) for k in RequestIdentity.__dataclass_fields__))
        if identity.mode != 'managed':
            raise RuntimeRefusal('auth_runtime_authority')
        return identity

    def authorize(self, identity, space_id):
        """Refuse unless the credential may write SHORT notes to ``space_id`` now."""
        if self.runtime.state != 'ready' or not self.runtime.native_route_ready:
            raise RuntimeRefusal('auth_runtime_state')
        self.runtime.short_receipts.authorize_effect(identity, space_id)

    async def _store_effect(self, space_id, key, content, audit, *, client_event_id=None,
                            association_revision=None, mode_epoch=None, revalidate=None, revalidate_recovery=None):
        """Apply an already-authorized note and append its sole audit event."""
        from .job_fence import append_fenced, current_effect_fence
        fence = current_effect_fence()
        from hivemind_authority.audit import validate_audit
        from hivemind_authority.protocol import Audit, StoreError
        from .exact_io import ExactStorageIOError
        from . import short_event as ev
        from .write_sink import DirectLocalWriteFenced, DirectLocalWriteSink

        prefix = space_id + '/live/'
        if (type(audit) is not Audit or type(key) is not str or not key.startswith(prefix)
                or '/' in key[len(prefix):] or not key.endswith('.md') or type(content) is not str
                or audit.action != 'short.write' or audit.target_kind != 'object' or audit.target_id != key):
            raise ControlError('control_input')
        data = content.encode('utf8')
        digest = sha256(data).hexdigest()
        marker = ev.note_marker(content)
        if marker is ev.INVALID:
            raise ControlError('control_input')
        if client_event_id is not None:
            try:
                from .live import VALID_CATEGORIES
                parsed_event = ev.parse_event_id(client_event_id)
                if (marker is None or marker['v'] != 2 or marker['agent_id'] != audit.actor_id
                        or marker['event_sha256'] != parsed_event.digest):
                    raise ControlError('control_input')
                candidate_keys = {ev.receipt_note_key(space_id, audit.actor_id, category, client_event_id)
                                  for category in VALID_CATEGORIES}
                if key not in candidate_keys:
                    raise ControlError('control_input')
                expected_id = ev.short_receipt_audit_id((await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_snapshot)).deployment['deployment_id'],
                    space_id, audit.actor_id, marker['incarnation_sha256'], client_event_id)
            except ev.ReceiptError:
                raise ControlError('control_input') from None
        else:
            if marker is not None and marker['v'] == 2:
                raise ControlError('control_input')
            expected_id = ev.store_audit_event_id((await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_snapshot)).deployment['deployment_id'],
                                                  space_id, key, digest, 'short')
        if audit.event_id != expected_id:
            raise ControlError('control_input')
        from .store_effect_guard import space_incarnation
        details = store_short_audit_details(space_id, key, data, marker, association_revision,
                                           (await offload_read(getattr(self.runtime, 'authority', None), space_incarnation, self.runtime, space_id)))
        detail = json.dumps(details, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        event = replace(audit, detail=detail, outcome='committed')
        uncertain_detail = json.dumps(details | {'settles_event_id': event.event_id}, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        validate_audit(event)
        sink = DirectLocalWriteSink(storage=self.runtime.storage, space_id=space_id)
        def current_authority():
            if mode_epoch is not None and self.runtime.authority_snapshot().deployment.get('auth_mode_epoch', 0) != mode_epoch:
                raise ControlError('control_authority')
            tail = self.runtime.authority.read(None, lambda q: q.audit_tail())
            if tail is not None and self.runtime.clock() < tail['at_utc']:
                if client_event_id is not None:
                    raise ReceiptClockRegressed()
                raise ControlError('control_authority')
            if revalidate is not None:
                try:
                    revalidate()
                except Exception as error:
                    if isinstance(error, (ReceiptDeadlineExpired, ReceiptClockRegressed)):
                        raise
                    raise ControlError('control_authority') from None
        # Receipt event IDs serialize competing retries. The space lock is
        # also used by native MID trash restore, which can recreate a live note.
        with self.path('receipt:' + audit.event_id if client_event_id is not None else key) as lock, self.path(space_id) as space_lock:
            async with lock, space_lock:
                from .store_effect_guard import MaintenanceRefusal, admit_memory_effect, settle_proven_effect
                def recovery_authority():
                    if mode_epoch is not None and self.runtime.authority_snapshot().deployment.get('auth_mode_epoch', 0) != mode_epoch:
                        raise ControlError('control_authority')
                    check = revalidate_recovery or revalidate
                    if check is not None:
                        check()
                try:
                    try:
                        (await offload_read(getattr(self.runtime, 'authority', None), admit_memory_effect, self.runtime, space_id, 'short'))
                    except MaintenanceRefusal as denied:
                        if str(denied) != 'maintenance_paused':
                            raise
                        if await settle_proven_effect(self.runtime, event, data, 'put', recovery_authority):
                            return
                        raise
                    if await settle_proven_effect(self.runtime, event, data, 'put', recovery_authority):
                        return
                    (await offload_read(getattr(self.runtime, 'authority', None), current_authority))
                except Exception as error:
                    if isinstance(error, ControlError) and str(error) in ('control_recovery_required', 'control_conflict'):
                        raise
                    refusal = details | {'settles_event_id': event.event_id}
                    if client_event_id is not None:
                        refusal['reason'] = 'deadline' if isinstance(error, ReceiptDeadlineExpired) else 'not_admitted'
                    refused_detail = json.dumps(refusal, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
                    refused = replace(event, event_id=str(uuid5(UUID(event.event_id),
                                      'deadline' if isinstance(error, ReceiptDeadlineExpired) else 'refused')),
                                      outcome='refused', detail=refused_detail)
                    try:
                        # #1826: refusing a retry never settles its own pending attempt.
                        if not any((await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: (
                                q.audit_event(str(uuid5(UUID(event.event_id), 'attempted'))),
                                q.audit_event(str(uuid5(UUID(event.event_id), 'uncertain'))))))):
                            append_fenced(append_memory_audit, self.runtime.authority, refused, self.runtime.clock, fence)
                    except StoreError as exc:
                        if str(exc) != 'conflict':
                            raise ControlError('control_recovery_required') from None
                        row = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_event(refused.event_id)))
                        fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action', 'target_kind',
                                  'target_id', 'outcome', 'detail')
                        if row is None or any(row[field] != getattr(refused, field) for field in fields):
                            raise ControlError('control_recovery_required') from None
                    except Exception:
                        raise ControlError('control_recovery_required') from None
                    if isinstance(error, (ReceiptDeadlineExpired, ReceiptClockRegressed, MaintenanceRefusal)):
                        raise error
                    raise ControlError('control_authority')
                if client_event_id is not None:
                    try:
                        uncertain_id = str(uuid5(UUID(event.event_id), 'uncertain'))
                        rows = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: (q.audit_event(event.event_id),
                                                                            q.audit_event(uncertain_id))))
                        for row in rows:
                            if row is None:
                                continue
                            if (row['actor_kind'], row['actor_id'], row['credential_kind'], row['credential_id']) != (
                                    event.actor_kind, event.actor_id, event.credential_kind, event.credential_id):
                                raise ControlError('control_recovery_required')
                            if json.loads(row['detail']).get('request_sha256') != marker['request_sha256']:
                                raise ControlError('control_conflict')
                            if row['action'] != event.action or row['target_kind'] != event.target_kind:
                                raise ControlError('control_recovery_required')
                        if rows[0] is not None:
                            if rows[0]['outcome'] != 'committed':
                                raise ControlError('control_recovery_required')
                            return
                        if rows[1] is not None and (rows[1]['outcome'] != 'uncertain' or rows[1]['detail'] != uncertain_detail):
                            raise ControlError('control_recovery_required')
                        if rows[0] is None and rows[1] is None:
                            prefix = ev.receipt_note_prefix(space_id, audit.actor_id, client_event_id)
                            entries = await self.runtime.storage.list_exact_objects(
                                prefix, max_objects=2 * ev.MAX_EVENTS_PER_SPACE + 8)
                            matching = [entry.key for entry in entries if entry.key in candidate_keys]
                            if len(matching) > 1:
                                raise ControlError('control_recovery_required')
                            if matching:
                                if matching[0] != key or await self.runtime.storage.read_exact_bytes(
                                        key, max_bytes=1024 * 1024) != data:
                                    raise ControlError('control_conflict')
                                # #1826: equal bytes resolve an own bare attempt only behind its producer fence.
                                from .auth_mid import WritePending
                                from .store_effect_guard import pending_released
                                attempted = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_event(
                                    str(uuid5(UUID(event.event_id), 'attempted')))))
                                if attempted is not None and not (await offload_read(getattr(self.runtime, 'authority', None), pending_released, self.runtime, space_id, attempted, None)):
                                    raise WritePending()
                                (await offload_read(getattr(self.runtime, 'authority', None), current_authority))
                                append_fenced(append_memory_audit, self.runtime.authority, event, self.runtime.clock, fence)
                                return
                    except ControlError:
                        raise
                    except Exception:
                        raise ControlError('control_recovery_required') from None
                await self.live_capacity.check(space_id, key, len(data))
                error = None
                try:
                    (await offload_read(getattr(self.runtime, 'authority', None), current_authority))
                    def admit_then_submit():
                        current_authority()
                        from .store_maintenance import append_memory_attempt, runtime_core_fence
                        from .auth_policy import RuntimeRefusal
                        spaces = [row for row in self.runtime.authority_snapshot().tables['spaces'] if row['space_id'] == space_id]
                        if len(spaces) != 1:
                            raise MaintenanceRefusal('space_unavailable')
                        attempted_detail = json.dumps(details | {'settles_event_id': event.event_id} | ({} if fence else {'effect': 'put'}),
                                                      sort_keys=True, separators=(',', ':'), ensure_ascii=False)
                        attempt = replace(event, event_id=str(uuid5(UUID(event.event_id), 'attempted')),
                                          outcome='attempted', detail=attempted_detail, at_utc=self.runtime.clock())
                        try:
                            append_memory_attempt(self.runtime.authority, spaces[0]['tenant_id'], space_id, attempt,
                                                  mode_epoch=mode_epoch, core_fence=None if fence else runtime_core_fence(self.runtime), worker_fence=fence)
                        except RuntimeRefusal as exc:
                            if str(exc) == 'write_pending':
                                from .auth_mid import WritePending
                                raise WritePending() from None
                            raise MaintenanceRefusal(str(exc)) from None
                        except StoreError as exc:
                            if str(exc) == 'lease_lost' and getattr(self.runtime, '_core_lease', None) is not None:
                                self.runtime._core_lease.fail_stop()
                            from .effect_settlement import report_attempt_failed
                            report_attempt_failed(attempt, exc, space=space_id, effect='put')
                            raise ControlError('control_recovery_required') from None
                    try:
                        from .job_fence import effect_attempt
                        from .auth_mid import PostimageUnverified
                        # #1826: route, then reserve the key, then require it absent, then verify the exact note.
                        await sink._assert_mutation_allowed([key])
                        await effect_window.admit(self.runtime.authority, admit_then_submit)
                        if await self.runtime.storage.read_exact_bytes(key, max_bytes=1024 * 1024) is not None:
                            raise ExactStorageIOError('exact_io_condition_failed')
                        with effect_attempt(event.event_id):
                            await sink.put_conditional(key, data, max_bytes=1024 * 1024,
                                                       content_type='text/plain; charset=utf-8', if_none_match='*',
                                                       pre_submit=current_authority)
                        if await self.runtime.storage.read_exact_bytes(key, max_bytes=1024 * 1024) != data:
                            raise PostimageUnverified()
                    except ExactStorageIOError as exc:
                        if (str(exc) != 'exact_io_condition_failed' or
                                await self.runtime.storage.read_exact_bytes(key, max_bytes=1024 * 1024) != data):
                            raise
                        try:
                            uncertain_id = str(uuid5(UUID(event.event_id), 'uncertain'))
                            row = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_event(uncertain_id)))
                            fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id',
                                      'action', 'target_kind', 'target_id', 'detail')
                            expected = replace(event, detail=uncertain_detail)
                            if row is not None and (row['outcome'] != 'uncertain' or
                                    any(row[field] != getattr(expected, field) for field in fields)):
                                raise ControlError('control_recovery_required')
                        except Exception:
                            raise ControlError('control_recovery_required') from None
                except (Exception, asyncio.CancelledError) as exc:
                    if isinstance(exc, ControlError) and str(exc) == 'control_recovery_required':
                        raise
                    error = exc
                    refused = (isinstance(exc, (ControlError, DirectLocalWriteFenced)) or
                               isinstance(exc, ExactStorageIOError) and str(exc) == 'exact_io_condition_failed')
                    outcome_detail = json.loads(uncertain_detail)
                    if refused and client_event_id is not None:
                        outcome_detail['reason'] = 'deadline' if isinstance(exc, ReceiptDeadlineExpired) else 'not_admitted'
                    event = replace(event, outcome='refused' if refused else 'uncertain',
                                    event_id=str(uuid5(UUID(event.event_id), 'deadline' if isinstance(exc, ReceiptDeadlineExpired)
                                                       else 'refused' if refused else 'uncertain')),
                                    detail=json.dumps(outcome_detail, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
                    from .effect_settlement import report_interrupted
                    report_interrupted(event, exc, space=space_id, effect='put')
                from .effect_settlement import settle_effect
                fields = ('event_id', 'actor_kind', 'actor_id', 'credential_kind', 'credential_id',
                          'action', 'target_kind', 'target_id', 'outcome', 'detail')
                # #3163: the producer settles what this frame proved, again while the store was only busy.
                await settle_effect(self.runtime.authority,
                                    lambda item: append_fenced(append_memory_audit, self.runtime.authority, item,
                                                               self.runtime.clock, fence),
                                    event, lambda row: all(row[field] == getattr(event, field) for field in fields),
                                    space=space_id, effect='put')
                if error is not None:
                    raise error

    async def commit(self, identity, space_id, key, content):
        return await self._store_commit(identity, space_id, key, content)

    async def _store_commit(self, identity, space_id, key, content):
        from hivemind_authority.protocol import Audit, StoreError
        from . import short_event as ev
        if type(identity) is not RequestIdentity or identity.mode != 'managed' or type(content) is not str:
            raise ControlError('control_input')
        prefix = space_id + '/live/'
        if type(key) is not str or not key.startswith(prefix) or '/' in key[len(prefix):] or not key.endswith('.md'):
            raise ControlError('control_input')
        digest = sha256(content.encode('utf8')).hexdigest()
        deployment = (await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_snapshot)).deployment
        mode_epoch = deployment.get('auth_mode_epoch', 0)
        if type(mode_epoch) is not int or mode_epoch < 0:
            raise ControlError('control_authority')
        event_id = ev.store_audit_event_id(deployment['deployment_id'], space_id, key, digest, 'short')
        audit = Audit(event_id, self.runtime.clock(), 'agent', identity.agent_id, 'credential', identity.credential_id,
                      'short.write', 'object', key, 'committed')
        async def write():
            try:
                (await offload_read(getattr(self.runtime, 'authority', None), self.runtime.short_receipts._authorize, identity, space_id))
            except Exception:
                from .store_effect_guard import space_incarnation
                detail = json.dumps(store_short_audit_details(space_id, key, content.encode('utf8'), None, None,
                                     (await offload_read(getattr(self.runtime, 'authority', None), space_incarnation, self.runtime, space_id))) | {'settles_event_id': event_id},
                                    sort_keys=True, separators=(',', ':'), ensure_ascii=False)
                refused = replace(audit, event_id=str(uuid5(UUID(event_id), 'refused')), outcome='refused', detail=detail)
                try:
                    from .job_fence import append_fenced, current_effect_fence
                    # #1826: refusing a retry never settles its own pending attempt.
                    if not any((await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: (
                            q.audit_event(str(uuid5(UUID(event_id), 'attempted'))),
                            q.audit_event(str(uuid5(UUID(event_id), 'uncertain'))))))):
                        append_fenced(append_memory_audit, self.runtime.authority, refused, self.runtime.clock, current_effect_fence())
                except StoreError as error:
                    if str(error) != 'conflict':
                        raise ControlError('control_recovery_required') from None
                    row = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_event(refused.event_id)))
                    fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action', 'target_kind',
                              'target_id', 'outcome', 'detail')
                    if row is None or any(row[field] != getattr(refused, field) for field in fields):
                        raise ControlError('control_recovery_required') from None
                except Exception:
                    raise ControlError('control_recovery_required') from None
                raise ControlError('control_authority') from None
            return await self._store_effect(space_id, key, content, audit, mode_epoch=mode_epoch,
                                            revalidate=lambda: self.runtime.short_receipts._authorize(identity, space_id))
        task = spawn_owned(write(), scope=space_id, kind='short')
        self.tasks.add(task)
        def finished(owned):
            self.tasks.discard(owned)
            if not owned.cancelled():
                owned.exception()
        task.add_done_callback(finished)
        from .job_fence import await_owned_effect
        return await await_owned_effect(task)

    @contextmanager
    def path(self, key):
        # Reserve before the first await, including callers queued for a ticket.
        lock = self.paths.get(key)
        if lock is None:
            if len(self.paths) >= MAX_SHORT_PATHS:
                raise ControlError('control_capacity')
            lock = self.paths[key] = asyncio.Lock()
        self._path_users[key] = self._path_users.get(key, 0) + 1
        try:
            yield lock
        finally:
            self._path_users[key] -= 1
            if self._path_users[key] == 0:
                self._path_users.pop(key)
                self.paths.pop(key)
