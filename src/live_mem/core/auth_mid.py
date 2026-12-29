"""Request-bound MID storage on the authority store; each effect is audited before and after."""
from hivemind_authority.loader import offload_read
from hivemind_authority import effect_window
from .core_catalog import catalog_mutation
from hivemind_inference.selective_maintenance import spawn_owned
from hivemind_authority.audit import append_memory_audit
import asyncio
import base64
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from uuid import UUID, uuid4, uuid5

from hivemind_identity.authority_values import ResourceCeilingValue
from hivemind_identity.worker_values import CoreWorkerValue
from hivemind_identity.strict_json import _decode_registry_document
from .auth_native_values import mid_scope
from .ticket_request import TicketRequest
from .auth_policy import RequestIdentity
from .control_errors import ControlError, LocalCommitError
from .auth_session_ticket import SessionIdentity, SessionTicketRequest
from .auth_compaction_policy import PolicyMaintenanceIdentity, policy_ticket_request, store_admit_policy
from .auth_trash_retention import TrashRetentionIdentity, retention_ticket_request, store_admit_retention
from .exact_io import ExactStorageIOError

LIMIT = 1024 * 1024
# One consolidation run reads a bounded window of selected SHORT notes; the
# rest of the backlog follows in successive runs (#3722). Nothing above these
# numbers is ever refused: they only decide where one run stops.
NOTE_WINDOW = 480
NOTE_WINDOW_BYTES = 16 * 1024 * 1024
# SHORT and auxiliary observations retain their slot guards. Bank preimages
# share the non-SHORT byte envelope, with keys and a minimum entry charge (#3912).
OBSERVATION_COUNT = 512
OBSERVATION_BYTES = 32 * LIMIT
# StorageService._exact_etag admits at most 512 ASCII bytes; reserve them even for absence.
BANK_OBSERVATION_OVERHEAD = 512 + 512  # entry/map overhead + maximum eventual ETag
_PAGE_KEYS = 1000
# #3759: system purposes admitted as background work (a background-only pause stops them).
SYSTEM_BACKGROUND_PURPOSES = ('trash-retention',)


@dataclass(frozen=True, slots=True)
class StoreMidPayload:
    selected_agent: str
    key: str
    operation: str
    content: str
    content_type: str
    attempt_id: str
    if_match: str | None
    preimage: str | None
    maintenance_purpose: str | None = None
    trash_entry: str | None = None


class WritePending(ControlError):
    def __init__(self):
        RuntimeError.__init__(self, 'write_pending')
        self.detail = None


class PostimageUnverified(RuntimeError):
    """The object after an effect is not the attempt's exact result: the outcome stays uncertain."""


class BackupSourceChanged(ControlError):
    """A backup source changed before this attempt reached the audit/effect boundary."""
    def __init__(self):
        RuntimeError.__init__(self, 'control_conflict')


class MidCommitAdapter:
    def __init__(self, runtime):
        self.runtime, self.ready, self.tasks = runtime, False, set()
        # The owner's canonical path map is shared with SHORT, including restart.
        self.paths = runtime.short.paths

    @staticmethod
    def safe_metadata(text, space=None):
        from .models import EMBEDDED_TOKEN_SENTINEL
        try:
            value = _decode_registry_document(text.encode('utf8'))
        except (ValueError, UnicodeError):
            raise ControlError('control_input') from None
        block = value.get('graph_memory') if type(value) is dict else None
        token = block.get('token') if type(block) is dict else None
        if token and token != EMBEDDED_TOKEN_SENTINEL:
            raise ControlError('control_input')
        if type(block) is dict and 'secret_ref' in block:
            from .graph_secret_refs import GraphSecretRefError, validate_graph_reference
            try:
                validate_graph_reference(space, block)
            except GraphSecretRefError:
                raise ControlError('control_input') from None

    @staticmethod
    def content_bytes(payload):
        if getattr(payload, 'content_type', None) == 'application/octet-stream':
            try:
                return base64.b64decode(payload.content, validate=True)
            except (ValueError, TypeError):
                raise ControlError('control_input') from None
        return payload.content.encode()

    def _store_audit_detail(self, space, payload):
        from .store_effect_guard import space_incarnation
        digest = sha256(self.content_bytes(payload)).hexdigest()
        prior = payload.if_match
        from .job_fence import bind_worker_details
        return json.dumps(bind_worker_details({'space_id': space, 'expected_prior_version': prior, 'effect': payload.operation, 'attempt_id': payload.attempt_id,
                           'object_key': payload.key, 'content_sha256': digest,
                           'content_bytes': len(self.content_bytes(payload)),
                           'space_incarnation': space_incarnation(self.runtime, space)}),
                          sort_keys=True, separators=(',', ':'), ensure_ascii=False)

    async def _store_effect(self, space, payload, audit, *, mode_epoch=None, revalidate=None):
        """Apply an authorized MID effect with attempt and outcome audit evidence."""
        from hivemind_authority.audit import validate_audit
        from hivemind_authority.protocol import Audit, StoreError
        from .write_sink import DirectLocalWriteFenced, DirectLocalWriteSink

        backup_space = self.backup_key_space(payload.key)
        if (type(audit) is not Audit or payload.operation not in ('put', 'delete')
                or not (payload.key.startswith(space + '/') or backup_space == space) or audit.target_kind != 'object'
                or audit.target_id != payload.key or audit.action != 'mid.write'):
            raise ControlError('control_input')
        detail = self._store_audit_detail(space, payload)
        event = replace(audit, detail=detail, outcome='committed')
        unsettled_detail = json.dumps(json.loads(detail) | {'settles_event_id': event.event_id},
                                      sort_keys=True, separators=(',', ':'), ensure_ascii=False)
        validate_audit(event)  # Refuse malformed audit metadata before submitting an effect.
        sink = DirectLocalWriteSink(storage=self.runtime.storage, space_id=space)
        fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action',
                  'target_kind', 'target_id', 'detail')
        from .store_effect_guard import MaintenanceRefusal
        from .auth_policy import RuntimeRefusal
        from .store_maintenance import append_memory_attempt, runtime_core_fence
        def matches(row, expected, outcome):
            if row is None or row['outcome'] != outcome:
                return False
            if any(row[field] != getattr(expected, field) for field in fields if field != 'detail'):
                return False
            actual = json.loads(row['detail'])
            if outcome == 'attempted':
                actual.pop('core_instance_id', None)
                actual.pop('core_term', None)
            return actual == json.loads(expected.detail)
        def append_or_match(item):
            try:
                if item.outcome == 'attempted':
                    snapshot = self.runtime.authority_snapshot()
                    spaces = [row for row in snapshot.tables['spaces'] if row['space_id'] == space]
                    if len(spaces) != 1:
                        raise MaintenanceRefusal('space_unavailable')
                    try:
                        from .job_fence import current_effect_fence
                        worker_fence = current_effect_fence()
                        append_memory_attempt(self.runtime.authority, spaces[0]['tenant_id'], space,
                                           replace(item, at_utc=self.runtime.clock()), mode_epoch=mode_epoch,
                                           core_fence=None if worker_fence else runtime_core_fence(self.runtime), worker_fence=worker_fence,
                                           background=payload.maintenance_purpose in SYSTEM_BACKGROUND_PURPOSES)
                    except RuntimeRefusal as exc:
                        if str(exc) == 'write_pending':
                            raise WritePending() from None
                        raise MaintenanceRefusal(str(exc)) from None
                else:
                    raise ControlError('control_input')  # Settlements go through settle_effect (#3163).
            except (MaintenanceRefusal, WritePending):
                raise
            except StoreError as exc:
                if str(exc) == 'lease_lost' and getattr(self.runtime, '_core_lease', None) is not None:
                    self.runtime._core_lease.fail_stop()
                if str(exc) != 'conflict':
                    from .effect_settlement import report_attempt_failed
                    report_attempt_failed(item, exc, space=space, effect=payload.operation)
                    raise ControlError('control_recovery_required') from None
                try:
                    row = self.runtime.authority.read(None, lambda q: q.audit_event(item.event_id))
                    if not matches(row, item, item.outcome):
                        raise ControlError('control_recovery_required')
                except Exception:
                    raise ControlError('control_recovery_required') from None
                if item.outcome == 'attempted':
                    # A matching row inserted after our read belongs to its producer.
                    raise WritePending() from None
            except Exception:
                raise ControlError('control_recovery_required') from None
        ids = {outcome: str(uuid5(UUID(event.event_id), outcome)) for outcome in ('uncertain', 'attempted', 'refused')}
        try:
            rows = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: (q.audit_event(event.event_id), q.audit_event(ids['uncertain']),
                                                                q.audit_event(ids['attempted']), q.audit_event(ids['refused']))))
            for row, outcome in zip(rows, ('committed', 'uncertain', 'attempted', 'refused')):
                expected = event if outcome == 'committed' else replace(event, detail=unsettled_detail)
                if row is not None and not matches(row, expected, outcome):
                    raise ControlError('control_recovery_required')
        except Exception:
            raise ControlError('control_recovery_required') from None
        committed, uncertain, attempted, refused = rows
        if committed is not None:
            return
        # #1826: an own pending attempt is resumed only once its producer can no longer act.
        own_pending = uncertain is not None or (attempted is not None and refused is None)
        if own_pending:
            from .store_effect_guard import pending_released
            if not (await offload_read(getattr(self.runtime, 'authority', None), pending_released, self.runtime, space, attempted, uncertain)):
                raise WritePending()
        elif payload.operation == 'put' and payload.key.startswith(space + '/live/'):
            await self.runtime.short.live_capacity.check(space, payload.key, len(self.content_bytes(payload)))
        error = None
        try:
            if payload.operation == 'delete' and not self.runtime.storage_delete_qualified:
                raise ControlError('control_authority')
            if not own_pending:
                if mode_epoch is not None and (await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_snapshot)).deployment.get('auth_mode_epoch', 0) != mode_epoch:
                    raise ControlError('control_authority')
                # #1826: reserve the target first; the preimage is read only after it.
                await effect_window.admit(self.runtime.authority, append_or_match,
                                          replace(event, event_id=ids['attempted'], outcome='attempted', detail=unsettled_detail))
            fresh = await self.runtime.storage.read_exact_observation(payload.key, max_bytes=LIMIT)
            expected = (None if payload.preimage is None else
                        self.content_bytes(replace(payload, content=payload.preimage)))
            mismatch = (fresh is None) != (expected is None) or (fresh is not None and (
                    fresh.content != expected or fresh.etag != payload.if_match))
            # The attempt's own postimage (its bytes, or absence after a delete) already landed.
            recovered = own_pending and (fresh is None if payload.operation == 'delete' else
                                         fresh is not None and fresh.content == self.content_bytes(payload))
            if own_pending and not recovered:
                # #1826: never resubmit a pending effect: a new request would carry neither a durable
                # end nor its own producer fence. It resolves only from its exact landed result,
                # otherwise by operator settlement.
                raise WritePending()
            if mismatch and not recovered:
                raise LocalCommitError('local_prewrite_refusal')
            def fenced_revalidate():
                lease = getattr(self.runtime, '_core_lease', None)
                if lease is not None:
                    try:
                        lease.check()
                    except Exception:
                        lease.fail_stop()
                        raise ControlError('control_authority') from None
                if revalidate is not None:
                    revalidate()
            if recovered:
                if revalidate is not None:
                    revalidate()
            else:
                from .job_fence import effect_attempt
                with effect_attempt(event.event_id):
                    if payload.operation == 'delete':
                        await sink.delete_conditional(payload.key, if_match=payload.if_match, pre_submit=fenced_revalidate)
                    else:
                        await sink.put_conditional(payload.key, self.content_bytes(payload), max_bytes=LIMIT,
                            content_type=payload.content_type, if_match=payload.if_match,
                            if_none_match=None if payload.if_match else '*', pre_submit=fenced_revalidate)
                # #1826: commit only the exact postimage (or absence), never the provider's word.
                observed = await self.runtime.storage.read_exact_bytes(payload.key, max_bytes=LIMIT)
                if observed != (None if payload.operation == 'delete' else self.content_bytes(payload)):
                    raise PostimageUnverified()
        except (Exception, asyncio.CancelledError) as exc:
            if isinstance(exc, ControlError) and str(exc) == 'control_recovery_required':
                raise
            if isinstance(exc, WritePending):
                raise  # Reservation refused or already held: no outcome for another producer's attempt.
            error = exc
            refused = (isinstance(exc, (ControlError, DirectLocalWriteFenced)) or
                       isinstance(exc, LocalCommitError) and str(exc) == 'local_prewrite_refusal' or
                       isinstance(exc, ExactStorageIOError) and str(exc) == 'exact_io_condition_failed')
            event = replace(event, outcome='refused' if refused else 'uncertain',
                            event_id=str(uuid5(UUID(event.event_id), 'refused' if refused else 'uncertain')),
                            detail=unsettled_detail)
            from .effect_settlement import report_interrupted
            report_interrupted(event, exc, space=space, effect=payload.operation)
        from .effect_settlement import settle_effect
        from .job_fence import append_fenced, current_effect_fence
        def settle_once(item):
            append_fenced(append_memory_audit, self.runtime.authority, item, self.runtime.clock, current_effect_fence())
        def stop_lost_core(code):
            if code == 'lease_lost' and getattr(self.runtime, '_core_lease', None) is not None:
                self.runtime._core_lease.fail_stop()
        # #3163: the producer settles what this frame proved, again while the store was only busy.
        await settle_effect(self.runtime.authority, settle_once, event, lambda row: matches(row, event, event.outcome),
                            space=space, effect=payload.operation, on_refusal=stop_lost_core)
        if error is not None:
            raise error

    @staticmethod
    def backup_key_space(key):
        if type(key) is not str or not key.startswith('_backups/'):
            return None
        parts = key.split('/')
        if len(parts) < 4 or any(part in ('', '.', '..') for part in parts):
            return None
        from .backup_ids import parse_backup_id
        space, _, error = parse_backup_id('/'.join(parts[1:3]))
        return None if error else space

    async def copy_backup(self, identity, space, selected, source_key, target_key,
                          source_content, content, *, attempt_id, copy_proof=None):
        """Copy exact bytes into the closed backup namespace through MID authority."""
        if getattr(self.runtime, 'authority', None) is None:
            raise ControlError('control_authority')
        backup_space = self.backup_key_space(target_key)
        if (backup_space != space or type(source_key) is not str
                or not source_key.startswith(space + '/')
                or type(source_content) is not bytes or type(content) is not bytes
                or len(source_content) > LIMIT or len(content) > LIMIT
                or target_key[len('_backups/' + space + '/'):] == ''):
            raise ControlError('control_input')
        backup_relative = target_key.split('/', 3)[3]
        if source_key != space + '/' + backup_relative:
            raise ControlError('control_input')
        if type(attempt_id) is not str:
            raise ControlError('control_input')
        return await self._store_managed_commit(identity, space, selected, target_key, 'put', content,
            None, None, attempt_id=attempt_id, copy_source=(source_key, source_content), backup_proof=copy_proof)

    async def retire_backup_object(self, identity, space, prefix, key, observed, *, proof, replacement=None):
        """An internal, conditional effect on a personal backup selected for rotation."""
        if type(identity) is not SessionIdentity or type(prefix) is not str or not callable(proof):
            raise ControlError('control_authority')
        operation = 'delete' if replacement is None else 'put'
        content = observed.content if replacement is None else replacement
        return await self._store_managed_commit(identity, space, '', key, operation, content,
            observed.etag, observed.content, retirement_prefix=prefix, backup_proof=proof)

    async def authorize(self, identity, space, selected):
        from .auth_maintenance import MaintenanceIdentity
        if (getattr(self.runtime, 'authority', None) is None
                or type(identity) not in (RequestIdentity, SessionIdentity, MaintenanceIdentity, PolicyMaintenanceIdentity,
                                          TrashRetentionIdentity)
                or self.runtime.state != 'ready' or not self.runtime.native_route_ready):
            raise ControlError('control_authority')
        (await offload_read(getattr(self.runtime, 'authority', None), self._store_authorize, identity, space, selected))
        instance_id = (await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_snapshot)).deployment['instance_id']
        if type(identity) is PolicyMaintenanceIdentity:
            return policy_ticket_request(identity, space, instance_id)
        if type(identity) is TrashRetentionIdentity:
            return retention_ticket_request(identity, space, instance_id)
        if isinstance(identity, SessionIdentity):
            return SessionTicketRequest(identity.user_id, identity.session_id, identity.binding_id,
                (ResourceCeilingValue('space', space, identity.actions),), CoreWorkerValue('core', instance_id))
        actions = ('read', 'write') if selected == identity.agent_id else ('manage', 'read', 'write')
        return TicketRequest(identity.agent_id, identity.credential_id, identity.association_revision,
            (ResourceCeilingValue('space', space, actions),), CoreWorkerValue('core', instance_id))

    def _store_authorize(self, identity, space, selected, *, require_manage=False):
        try:
            if type(identity) is RequestIdentity and identity.mode not in ('managed', 'job'):
                raise ControlError('control_authority')
            if type(identity) is PolicyMaintenanceIdentity:
                store_admit_policy(self.runtime.authority_reader(), identity, space, selected,
                                   require_manage=require_manage)
            elif type(identity) is TrashRetentionIdentity:
                store_admit_retention(self.runtime.authority_reader(), identity, space, selected,
                                      require_manage=require_manage)
            elif isinstance(identity, SessionIdentity):
                from .auth_policy import store_admit, store_user_actions
                reader = self.runtime.authority_reader()
                scopes = [reader.scoped(row['tenant_id']) for row in reader.scan('tenants')]
                matches = [q for q in scopes if q.get('spaces', (space,)) is not None]
                if len(matches) != 1:
                    raise ControlError('control_authority')
                session = matches[0].get('browser_sessions', (identity.session_id,))
                if session is None:
                    raise ControlError('control_authority')
                actual = store_admit(reader, 'session', session['cookie_hash'], self.runtime.clock())
                if ((actual.principal_id, actual.credential_id) != (identity.user_id, identity.session_id)
                        or ('manage' if require_manage else identity.level) not in store_user_actions(matches[0], identity.user_id, space)):
                    raise ControlError('control_authority')
            else:
                self.runtime.short_receipts._authorize(identity, space,
                    'write' if selected == identity.agent_id and not require_manage else 'manage')
        except Exception:
            raise ControlError('control_authority') from None

    def write_sink(self, info, space, level, route_guard):
        """#1259: the MID-ticketed sink of one gated managed mutation call."""
        if info.get('mode') == 'browser':
            # #1612: the signed-in person; no agent selection.
            if level not in ('write', 'manage') or not self.ready:
                raise ControlError('control_authority')
            return MidWriteSink(self, SessionIdentity.of(info, level), space, '', route_guard)
        identity = self.runtime.short.identity(info)
        if level not in ('write', 'manage') or not self.ready:
            raise ControlError('control_authority')
        return MidWriteSink(self, identity, space, identity.agent_id if level != 'manage' else '', route_guard)

    async def facade(self, identity, space, selected):
        await self.authorize(identity, space, selected)
        from .auth_maintenance import MaintenanceIdentity
        if type(identity) in (MaintenanceIdentity, PolicyMaintenanceIdentity):
            from .auth_maintenance_storage import MaintenanceStorage
            return MaintenanceStorage(self, identity, space, selected)
        return (await offload_read(getattr(self.runtime, 'authority', None), MidStorage, self, identity, space, selected))

    def _store_validate_payload(self, request, payload, space, *, copy_source=None, retirement_prefix=None):
        from hivemind_identity.values import canonical_uuid
        from .storage import StorageService
        from .auth_native_values import _session_key, long_metadata_delta
        from .auth_maintenance import PURPOSES, SYSTEM_PURPOSES, maintenance_scope
        try:
            StorageService._exact_inputs(payload.key, LIMIT)
            canonical_uuid(payload.attempt_id)
            if UUID(payload.attempt_id).version != 4:
                raise ValueError
            if payload.selected_agent:
                canonical_uuid(payload.selected_agent)
            elif type(payload.selected_agent) is not str:
                raise ValueError
            if type(payload.content) is not str:
                raise ValueError
            content = self.content_bytes(payload)
            if (payload.operation not in ('put', 'delete')
                    or len(content) > LIMIT
                    or payload.content_type not in ('application/json', 'text/plain; charset=utf-8', 'application/octet-stream')
                    or payload.content_type == 'application/octet-stream' and copy_source is None and retirement_prefix is None):
                raise ValueError
            if retirement_prefix is not None:
                from .backup_ids import parse_backup_id
                sid, stamp, error = parse_backup_id(retirement_prefix.removeprefix('_backups/').removesuffix('/'))
                if (error or sid != space or len(stamp) != 19 or retirement_prefix != f'_backups/{sid}/{stamp}/'
                        or self.backup_key_space(payload.key) != space or not payload.key.startswith(retirement_prefix)
                        or type(request) is not SessionTicketRequest or payload.selected_agent or not payload.if_match
                        or payload.operation == 'put' and payload.key != retirement_prefix + '_meta.json'):
                    raise ValueError
            if copy_source is not None:
                source_key, source_content = copy_source
                backup_space = self.backup_key_space(payload.key)
                if (payload.operation != 'put' or payload.if_match is not None or payload.preimage is not None
                        or backup_space != space or type(source_key) is not str
                        or not source_key.startswith(space + '/') or type(source_content) is not bytes
                        or len(source_content) > LIMIT or payload.content_type != 'application/octet-stream'
                        or payload.key.split('/', 3)[3] != source_key[len(space) + 1:]):
                    raise ValueError
            if payload.if_match is not None:
                StorageService._exact_etag(payload.if_match)
            elif payload.operation == 'delete':
                raise ValueError
            if ((payload.preimage is None) != (payload.if_match is None)
                    or payload.preimage is not None and (type(payload.preimage) is not str
                        or len(self.content_bytes(replace(payload, content=payload.preimage))) > LIMIT)
                    or payload.operation == 'delete' and payload.content != payload.preimage):
                raise ValueError
            if payload.maintenance_purpose is not None:
                if (payload.maintenance_purpose not in PURPOSES + SYSTEM_PURPOSES or payload.trash_entry is not None
                        and (type(payload.trash_entry) is not str or len(payload.trash_entry.encode('utf8')) > LIMIT)):
                    raise ValueError
                maintenance_scope(request, payload)
            elif copy_source is not None or retirement_prefix is not None:
                pass  # The closed backup source/target relation was checked above.
            elif type(request) is SessionTicketRequest:
                if (payload.selected_agent or not _session_key(payload.key, space)
                        or request.resource_scope[0].actions == ('read', 'write')
                        and (payload.key != space + '/_meta.json' or payload.operation != 'put')
                        or payload.key == space + '/_rules.md' and payload.operation != 'put'
                        or payload.key.startswith(space + '/bank/') and
                        (not payload.key.endswith('.md') or payload.key.rsplit('/', 1)[-1].startswith('.'))):
                    raise ValueError
                if '/_mid_archive_bindings/' in payload.key:
                    from .auth_native_values import session_archive_pin
                    if request.resource_scope[0].actions != ('manage', 'read', 'write') or payload.operation != 'put':
                        raise ValueError
                    session_archive_pin(payload.key, space,
                        None if payload.preimage is None else _decode_registry_document(payload.preimage.encode()),
                        _decode_registry_document(payload.content.encode()))
            else:
                mid_scope(request, payload)
            if copy_source is None and retirement_prefix is None and payload.key.endswith('/_meta.json'):
                if payload.preimage is None or payload.operation != 'put':
                    raise ValueError
                before, after = (_decode_registry_document(v.encode()) for v in (payload.preimage, payload.content))
                display = {'description'}  # #2810: `creator` and the legacy `owner` label are never changed
                # #3424: `space_update` sets, changes or clears (removes) the display name.
                mutable = {'last_consolidation', 'consolidation_count', 'total_notes_processed', 'display_name'} | display
                if long_metadata_delta(before, after, space):
                    mutable = {'graph_memory'}
                if (type(before) is not dict or type(after) is not dict
                        or {k: v for k, v in before.items() if k not in mutable} != {k: v for k, v in after.items() if k not in mutable}
                        or any((k in before or k in after) and (type(after.get(k)) is not int or after[k] < before.get(k, 0))
                               for k in ('consolidation_count', 'total_notes_processed'))
                        or any(after.get(k) != before.get(k) and type(after.get(k)) is not str for k in display)):
                    raise ValueError
                if 'display_name' in after and ('display_name' not in before or after['display_name'] != before['display_name']):
                    # A new or changed name must be exactly what the service stores; an
                    # unchanged stored value is not a change.
                    from .space import normalize_display_name
                    name = after['display_name']
                    if type(name) is not str or not name or normalize_display_name(name) != name:
                        raise ValueError
            if retirement_prefix is None and '/live/' in payload.key:
                from .auth_authorship import read_author
                from .consolidator import _parse_live_note_agent
                author = read_author(payload.content)
                if author is not None:
                    if payload.selected_agent and author.agent_id != payload.selected_agent:
                        raise ValueError
                elif payload.selected_agent:
                    author_id = _parse_live_note_agent(payload.content)
                    canonical_uuid(author_id)
                    if author_id != payload.selected_agent:
                        raise ValueError
        except (ValueError, TypeError, UnicodeError):
            raise ControlError('control_input') from None

    async def _store_verify_restore(self, space, payload):
        if payload.maintenance_purpose != 'trash-restore' or payload.trash_entry is None:
            return
        from .short_trash import validate, entry_id, entry_key, is_expired
        document = _decode_registry_document(payload.trash_entry.encode())
        identifier = entry_id(document['source_key'], document['content'])
        validate(payload.trash_entry, space, identifier)
        if is_expired(document):
            raise ControlError('control_authority')
        key = entry_key(space, identifier) if '/live/' in payload.key else document['source_key']
        expected = payload.trash_entry if '/live/' in payload.key else document['content']
        observed = await self.runtime.storage.read_exact_bytes(key, max_bytes=LIMIT)
        if observed != expected.encode():
            raise ControlError('control_conflict')

    async def commit(self, identity, space, selected, key, operation, content, etag, preimage, *, gc_context=None, personal_purpose=None, trash_entry=None, attempt_id=None):
        from .auth_maintenance import MaintenanceIdentity
        # #1759 owns the store GC reviewed-set proof. A GC context or a personal
        # purpose (ledger-only personal LONG) is refused, never re-routed (#1731).
        if (getattr(self.runtime, 'authority', None) is None or gc_context is not None
                or personal_purpose is not None
                or not (type(identity) in (SessionIdentity, MaintenanceIdentity, PolicyMaintenanceIdentity,
                                           TrashRetentionIdentity)
                        or type(identity) is RequestIdentity and identity.mode in ('managed', 'job'))):
            raise ControlError('control_authority')
        return await self._store_managed_commit(identity, space, selected, key, operation, content, etag, preimage,
                                                trash_entry=trash_entry, attempt_id=attempt_id)

    async def _store_managed_commit(self, identity, space, selected, key, operation, content, etag, preimage, *, trash_entry=None, attempt_id=None, copy_source=None, retirement_prefix=None, backup_proof=None):
        from hivemind_authority.protocol import Audit, StoreError
        from .short_event import store_audit_event_id
        from .auth_maintenance import MaintenanceIdentity
        if (getattr(self.runtime, 'authority', None) is None
                or self.runtime.state != 'ready' or not self.runtime.native_route_ready):
            raise ControlError('control_authority')
        deployment = (await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_snapshot)).deployment
        deployment_id = deployment['deployment_id']
        mode_epoch = deployment.get('auth_mode_epoch', 0)
        if type(key) is not str or type(mode_epoch) is not int or mode_epoch < 0:
            raise ControlError('control_authority')
        browser = isinstance(identity, SessionIdentity)
        retention = type(identity) is TrashRetentionIdentity
        policy = type(identity) is PolicyMaintenanceIdentity or retention
        require_manage = key == space + '/_rules.md'
        instance_id = deployment['instance_id']
        if retention:
            request = retention_ticket_request(identity, space, instance_id)
        elif policy:
            request = policy_ticket_request(identity, space, instance_id)
        elif browser:
            request = SessionTicketRequest(identity.user_id, identity.session_id, identity.binding_id,
                (ResourceCeilingValue('space', space, identity.actions),), CoreWorkerValue('core', instance_id))
        else:
            actions = ('read', 'write') if selected == identity.agent_id and not require_manage else ('manage', 'read', 'write')
            request = TicketRequest(identity.agent_id, identity.credential_id, identity.association_revision,
                (ResourceCeilingValue('space', space, actions),), CoreWorkerValue('core', instance_id))
        if copy_source is not None or retirement_prefix is not None:
            if type(content) is not bytes:
                raise ControlError('control_input')
            wire_content = base64.b64encode(content).decode('ascii')
            content_type = 'application/octet-stream'
            if preimage is not None:
                preimage = base64.b64encode(preimage).decode('ascii')
        else:
            wire_content = content
            content_type = 'application/json' if key.endswith('.json') else 'text/plain; charset=utf-8'
        payload_args = (selected, key, operation, wire_content, content_type,
                        str(uuid4()) if attempt_id is None else attempt_id, etag, preimage)
        if copy_source is not None or retirement_prefix is not None:
            payload = StoreMidPayload(*payload_args)
        elif policy or type(identity) is MaintenanceIdentity:
            payload = StoreMidPayload(*payload_args, maintenance_purpose=identity.purpose, trash_entry=trash_entry)
        else:
            if trash_entry is not None:
                raise ControlError('control_input')
            payload = StoreMidPayload(*payload_args)
        self._store_validate_payload(request, payload, space, copy_source=copy_source, retirement_prefix=retirement_prefix)
        if type(identity) is RequestIdentity and selected == identity.agent_id and '/live/' in key:
            from .auth_authorship import read_author
            actual = self.runtime.short_receipts.authorize_effect(identity, space)
            agent = (await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_reader)).scoped(actual.tenant_id).get('agents', (identity.agent_id,))
            owner = agent['owner_user_id'] if agent is not None and agent['kind'] == 'owned' else None
            expected_author = (identity.agent_id, deployment['instance_id'], 'user' if owner else 'none',
                               owner, identity.association_revision)
            author = read_author(content)
            if agent is None or author is None or author.context() != expected_author:
                raise ControlError('control_authority')
        if copy_source is None and retirement_prefix is None and key.endswith('/_meta.json'):
            from .auth_native_values import long_metadata_delta
            before = _decode_registry_document(preimage.encode())
            after = _decode_registry_document(content.encode())
            if long_metadata_delta(before, after, space) and after['graph_memory']['url'] != self.runtime._personal_long_url:
                raise ControlError('control_authority')
            self.safe_metadata(content, space)
            self.safe_metadata(preimage, space)
        def authorize_current():
            try:
                if backup_proof is not None:
                    backup_proof()
                current = self.runtime.authority_snapshot().deployment
                if current['deployment_id'] != deployment_id or current.get('auth_mode_epoch', 0) != mode_epoch:
                    raise ControlError('control_authority')
                tail = self.runtime.authority.read(None, lambda q: q.audit_tail())
                if tail is not None and self.runtime.clock() < tail['at_utc']:
                    raise ControlError('control_authority')
                self._store_authorize(identity, space, selected, require_manage=require_manage)
            except Exception:
                raise ControlError('control_authority') from None
        async def write():
            with self.runtime.short.path(space) as lock:
                async with lock:
                    from .store_effect_guard import MaintenanceRefusal, admit_memory_effect, settle_proven_effect
                    digest = sha256(self.content_bytes(payload)).hexdigest()
                    event_id = store_audit_event_id(deployment_id, space, key, digest, 'mid', etag, operation=operation, attempt_id=payload.attempt_id)
                    if policy:
                        # #2287, #3721: the instance policy, not a caller, owns this effect.
                        actor = ('system', deployment_id, 'system', deployment_id)
                    else:
                        actor = ('user' if browser else 'agent',
                                 identity.user_id if browser else identity.agent_id,
                                 'session' if browser else 'credential',
                                 identity.session_id if browser else identity.credential_id)
                    audit = Audit(event_id, self.runtime.clock(), *actor, 'mid.write', 'object', key, 'committed')
                    try:
                        try:
                            (await offload_read(getattr(self.runtime, 'authority', None), admit_memory_effect, self.runtime, space,
                                                'background' if retention else 'mid'))
                        except MaintenanceRefusal as denied:
                            if str(denied) != 'maintenance_paused':
                                raise
                            (await offload_read(getattr(self.runtime, 'authority', None), authorize_current))
                            settlement = replace(audit, detail=self._store_audit_detail(space, payload))
                            if await settle_proven_effect(self.runtime, settlement, self.content_bytes(payload),
                                                          operation, authorize_current):
                                return
                            raise
                        (await offload_read(getattr(self.runtime, 'authority', None), authorize_current))
                        pending, attempted, uncertain, committed, refused = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: (
                            q.audit_count(None, space, '1970-01-01T00:00:00.000000Z', outcomes=('attempted', 'uncertain'), unsettled_only=True, target_id=key, indexed_target=True)[0],
                            q.audit_event(str(uuid5(UUID(event_id), 'attempted'))), q.audit_event(str(uuid5(UUID(event_id), 'uncertain'))),
                            q.audit_event(event_id), q.audit_event(str(uuid5(UUID(event_id), 'refused'))))))
                        own_pending = committed is None and (uncertain is not None or attempted is not None and refused is None)
                        if pending > int(own_pending):
                            raise WritePending()
                        if committed is not None:
                            expected = replace(audit, detail=self._store_audit_detail(space, payload))
                            fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action', 'target_kind', 'target_id', 'detail')
                            if committed['outcome'] != 'committed' or any(committed[field] != getattr(expected, field) for field in fields):
                                raise ControlError('control_recovery_required')
                            return
                        if refused is not None and uncertain is None and committed is None:
                            raise ControlError('control_authority')
                        if copy_source is not None:
                            target = await self.runtime.storage.read_exact_observation(key, max_bytes=LIMIT)
                            landed_for_attempt = ((attempted is not None or uncertain is not None)
                                and target is not None and target.content == self.content_bytes(payload))
                            if not landed_for_attempt:
                                source_key, source_content = copy_source
                                source = await self.runtime.storage.read_exact_observation(source_key, max_bytes=LIMIT)
                                if source is None or source.content != source_content:
                                    if attempted is None and uncertain is None:
                                        raise BackupSourceChanged()
                                    raise ControlError('control_conflict')
                    except Exception as error:
                        if isinstance(error, StoreError):
                            raise ControlError('control_recovery_required') from None
                        if isinstance(error, ControlError) and str(error) in ('control_recovery_required', 'control_conflict'):
                            raise
                        refused_detail = json.loads(self._store_audit_detail(space, payload)) | {'settles_event_id': event_id}
                        refused = replace(audit, event_id=str(uuid5(UUID(event_id), 'refused')),
                                          outcome='refused', detail=json.dumps(refused_detail, sort_keys=True, separators=(',', ':'), ensure_ascii=False))
                        try:
                            from .job_fence import append_fenced, current_effect_fence
                            # #1826: refusing a retry never settles its own pending attempt.
                            if not any((await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: (
                                    q.audit_event(str(uuid5(UUID(event_id), 'attempted'))),
                                    q.audit_event(str(uuid5(UUID(event_id), 'uncertain'))))))):
                                append_fenced(append_memory_audit, self.runtime.authority, refused, self.runtime.clock, current_effect_fence())
                        except StoreError as exc:
                            if str(exc) != 'conflict':
                                raise ControlError('control_recovery_required') from None
                            try:
                                existing = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_event(refused.event_id)))
                                fields = ('actor_kind', 'actor_id', 'credential_kind', 'credential_id', 'action',
                                          'target_kind', 'target_id', 'outcome', 'detail')
                                if existing is None or any(existing[f] != getattr(refused, f) for f in fields):
                                    raise ControlError('control_recovery_required')
                            except Exception:
                                raise ControlError('control_recovery_required') from None
                        except Exception:
                            raise ControlError('control_recovery_required') from None
                        if isinstance(error, MaintenanceRefusal) or isinstance(error, ControlError) and str(error) == 'write_pending':
                            raise error
                        raise ControlError('control_authority') from None
                    await self._store_verify_restore(space, payload)
                    return await self._store_effect(space, payload, audit, mode_epoch=mode_epoch, revalidate=authorize_current)
        return await self._run_owned(write(), space)

    async def _run_owned(self, operation, space):
        task = spawn_owned(operation, scope=space, kind='mutation')
        self.tasks.add(task)
        def finished(owned):
            self.tasks.discard(owned)
            if not owned.cancelled():
                owned.exception()
        task.add_done_callback(finished)
        from .job_fence import await_owned_effect
        return await await_owned_effect(task)

class MidStorage:
    """Frozen preimages and selection; no ambient job identity or naked mutation."""
    def __init__(self, adapter, identity, space, selected):
        self.adapter, self.identity, self.space, self.selected = adapter, identity, space, selected
        self.observations = {}
        self._observation_counts = [0, 0]
        self._observation_bytes = [0, 0]
        self._write_attempts = {}
        self._backup_attempts = {}
        self.note_sources = {}
        self.synthesis_sources = []
        self.author_context = None
        # #3722: where this run's note window starts, and where the next one
        # starts (None: nothing listed beyond this window).
        self.scan_after = ''
        self.more_after = None
        if isinstance(identity, SessionIdentity) or type(identity) is PolicyMaintenanceIdentity:
            return
        if getattr(adapter.runtime, 'authority', None) is None:
            raise ControlError('control_authority')
        actual = adapter.runtime.short_receipts.authorize_effect(identity, space)
        agent = adapter.runtime.authority_reader().scoped(actual.tenant_id).get('agents', (identity.agent_id,))
        if agent is None or agent['status'] != 'active' or agent['revision'] != identity.association_revision:
            raise ControlError('control_authority')
        owner = agent['owner_user_id'] if agent['kind'] == 'owned' else None
        self.author_context = (identity.agent_id, adapter.runtime.authority_snapshot().deployment['instance_id'],
                               'user' if owner else 'none', owner, identity.association_revision)

    def selected_note(self, content):
        from .auth_authorship import read_author
        try:
            author = read_author(content)
        except ControlError:
            return False
        if type(self.identity) is not PolicyMaintenanceIdentity and not isinstance(self.identity, SessionIdentity) and self.selected == self.identity.agent_id:
            return author is not None and author.context() == self.author_context
        self.adapter._store_authorize(self.identity, self.space, self.selected)
        return not self.selected or author is not None and author.agent_id == self.selected

    async def guard(self):
        await self.adapter.authorize(self.identity, self.space, self.selected)

    def key(self, key):
        if type(key) is not str or not key.startswith(self.space + '/') or '..' in key.split('/'):
            raise ControlError('control_input')

    async def get(self, key):
        self.key(key)
        await self.guard()
        observation = await self.adapter.runtime.storage.read_exact_observation(key, max_bytes=LIMIT)
        if key in self.observations and self.observations[key] != observation:
            raise ControlError('control_conflict')
        self._remember_observation(key, observation)
        return None if observation is None else observation.content.decode('utf8')

    def _observation_cost(self, key, value, *, content_size=None):
        kind = int(key.startswith(self.space + '/live/'))
        bank = key.startswith(self.space + '/bank/')
        size = (len(value.content) if value is not None else 0) if content_size is None else content_size
        if bank:
            # Empty files and absent preimages still retain a key and map/object slots.
            size += BANK_OBSERVATION_OVERHEAD + len(key.encode('utf8'))
        return kind, int(not bank), size

    def _observation_totals(self, key, value, *, check=True, content_size=None):
        counts, sizes = self._observation_counts.copy(), self._observation_bytes.copy()
        if key in self.observations:
            kind, count, size = self._observation_cost(key, self.observations[key])
            counts[kind] -= count
            sizes[kind] -= size
        kind, count, size = self._observation_cost(key, value, content_size=content_size)
        counts[kind] += count
        sizes[kind] += size
        if check and (max(counts) > OBSERVATION_COUNT or max(sizes) > OBSERVATION_BYTES):
            raise ControlError('control_capacity')
        return counts, sizes

    def _remember_observation(self, key, value, *, check=True):
        # Subclass/readback assignments retain their existing admission boundary, but are counted.
        counts, sizes = self._observation_totals(key, value, check=check)
        self.observations[key] = value
        self._observation_counts, self._observation_bytes = counts, sizes

    def _forget_observation(self, key):
        if key in self.observations:
            kind, count, size = self._observation_cost(key, self.observations.pop(key))
            self._observation_counts[kind] -= count
            self._observation_bytes[kind] -= size

    async def _pages(self, prefix, after=''):
        """Every listed object after ``after``, one exact page at a time."""
        while True:
            await self.guard()
            rows, more = await self.adapter.runtime.storage.list_exact_page(
                prefix, start_after=after, max_keys=_PAGE_KEYS)
            for row in rows:
                yield row
            if not more:
                return
            after = rows[-1].key

    async def get_json(self, key):
        text = await self.get(key)
        if text is not None and key == self.space+'/_meta.json':
            self.adapter.safe_metadata(text, self.space)
        return None if text is None else json.loads(text)

    async def exists(self, key):
        return await self.get(key) is not None

    async def list_objects(self, prefix, max_keys=0):
        self.key(prefix)
        result = []
        async for row in self._pages(prefix):
            result.append(dict(Key=row.key, Size=row.size))
            if max_keys and len(result) >= max_keys:
                break
        return result

    async def list_and_get(self, prefix, exclude_keep=True, *, nested=None):
        if prefix == self.space + '/live/':
            return await self._live_window(exclude_keep, nested)
        async def rows():
            if prefix == self.space + '/bank/':
                # Charge each preimage before fetching another page; no whole-bank key list.
                self.key(prefix)
                async for row in self._pages(prefix):
                    yield dict(Key=row.key, Size=row.size)
            else:
                for row in await self.list_objects(prefix):
                    yield row
        result = []
        async for row in rows():
            if exclude_keep and row['Key'].endswith('/.keep'):
                continue
            if nested is not None and '/' in row['Key'][len(prefix):]:
                nested.append(row['Key'])  # #1408: never read
                continue
            content = await self.get(row['Key'])
            result.append(dict(key=row['Key'], size=row['Size'], content=content))
        return result

    async def _live_window(self, exclude_keep, nested):
        """The next window of selected SHORT notes, in key order (#3722).

        Unfinished journal sources come first, by exact key, so no window can
        strand a batch that already holds the bank. Other notes follow from
        ``scan_after``. A note of another selection is read only to be
        filtered, never retained. When the window is full and a further note
        is listed, ``more_after`` names the last key examined: the next run
        starts after it. Nothing is refused because of the backlog size.
        """
        live = self.space + '/live/'
        self.more_after = None
        continuation = getattr(self, 'continuation', None)
        if continuation is not None:
            retained = await continuation.sources()
            if retained is not None:
                # A retried window may hold unfinished journal sources far
                # beyond its scan frontier, which is not persisted. When any
                # other note is listed, the next job scans again from this
                # job's own start: nothing between is ever skipped.
                kept = {row['key'] for row in retained}
                async for row in self._pages(live, self.scan_after):
                    if (row.key not in kept and not row.key.endswith('/.keep')
                            and '/' not in row.key[len(live):]):
                        self.more_after = self.scan_after
                        break
                return retained
        from .auth_authorship import source_reference
        from .consolidation_journal import Journal
        result, size = [], 0

        async def take(key, listed_size):
            nonlocal size
            content = await self.get(key)
            if content is None:
                self._forget_observation(key)
                return
            if not self.selected_note(content):
                self._forget_observation(key)
                return
            result.append(dict(key=key, size=listed_size, content=content))
            size += len(content.encode('utf8'))
            self.note_sources[key] = source_reference(key, content)

        priority = sorted(await Journal(self, self.space).pending_source_keys())
        for key in priority:
            self.key(key)
            await take(key, None)
        for row in result:
            row['size'] = len(row['content'].encode('utf8'))
        held = set(priority)
        last = None
        async for row in self._pages(live, self.scan_after):
            key = row.key
            if key in held or exclude_keep and key.endswith('/.keep'):
                continue
            if nested is not None and '/' in key[len(live):]:
                nested.append(key)  # #1408: never read
                continue
            if len(result) >= NOTE_WINDOW or result and size + row.size > NOTE_WINDOW_BYTES:
                # '' (only unfinished journal sources filled this window): the
                # next run scans from the start once they are consumed.
                self.more_after = last or self.scan_after
                break
            await take(key, row.size)
            last = key
        return result

    def capture_selection(self, keys):
        from .auth_authorship import _source_union
        selected = {key:self.note_sources[key] for key in keys}
        # A run spans multiple batches/envelopes. Validate the whole selection
        # for conflicting identities and count, keeping byte limits on writes.
        _source_union(list(selected.values()))
        self.note_sources = selected

    def consolidation_author_refs(self):
        # capture_selection has reduced note_sources to the worker's inputs.
        instance = self.adapter.runtime.authority_reader().deployment()['instance_id']
        refs = {}
        for source in self.note_sources.values():
            author = source.get('author')
            ref = None
            if author is not None and author['origin_instance_id'] == instance and author['association_kind'] in ('none', 'user'):
                ref = (author['agent_id'], author['associated_principal_id'])
            refs[ref] = None
        return [None if ref is None else list(ref) for ref in refs]

    async def prepare_authorship(self, batch, keys, bank_files, synthesis, *, consolidation_id):
        from .auth_authorship import prepare_journal_sources
        await self.guard()
        prepared, self.synthesis_sources = prepare_journal_sources(
            batch, self.space, consolidation_id, bank_files, synthesis)
        return prepared

    def decorate_synthesis(self, content):
        from .auth_authorship import decorate_sources
        return decorate_sources(content, self.synthesis_sources, version=2)

    def note_provenance(self, key):
        return self.note_sources[key]

    def provenance_result(self, applied, discarded):
        keys = list(self.note_sources)
        return dict(selected_sources=list(self.note_sources.values()),
            applied_sources=[self.note_sources[keys[i-1]] for i in applied],
            discarded_sources=[self.note_sources[keys[i-1]] for i in discarded])

    async def _commit_effect(self, key, operation, content, etag, preimage):
        if type(content) is not str or preimage is not None and type(preimage) is not str:
            raise ControlError('control_input')
        binding = (operation, content, etag, preimage)
        prior = self._write_attempts.get(key)
        if prior is not None and prior[0] != binding:
            raise WritePending()
        if prior is None and len(self._write_attempts) >= 512:
            raise ControlError('control_capacity')
        if prior is None and sum(len(item[0][1].encode()) + len((item[0][3] or '').encode()) for item in self._write_attempts.values()) + len(content.encode()) + len((preimage or '').encode()) > 32 * LIMIT:
            raise ControlError('control_capacity')
        attempt = prior[1] if prior is not None else str(uuid4())
        self._write_attempts[key] = (binding, attempt)
        try:
            continuation = getattr(self, 'continuation', None)
            if continuation is not None:
                await continuation.before_effect(key, operation, content, etag, attempt)
            return await self.adapter.commit(self.identity, self.space, self.selected, key, operation, content, etag, preimage, attempt_id=attempt)
        except (ControlError, LocalCommitError, ExactStorageIOError) as error:
            if prior is None and ((isinstance(error, ControlError) and str(error) != 'control_recovery_required')
                    or isinstance(error, LocalCommitError) or str(error) == 'exact_io_condition_failed'):
                self._write_attempts.pop(key, None)
            raise

    async def put(self, key, content, content_type='text/plain; charset=utf-8'):
        self.key(key)
        if key not in self.observations:
            await self.get(key)
        previous = self.observations[key]
        continuation = getattr(self, 'continuation', None)
        if (continuation is not None and previous is not None and previous.content == content.encode()
                and (key.startswith(self.space + '/bank/') or key == self.space + '/_synthesis.md')
                and await continuation.written(key, content)):
            await self.guard()
            return
        if key.startswith(self.space + '/bank/'):
            # Same charge before/after PUT, including an ETag that does not exist yet.
            if type(content) is not str:
                raise ControlError('control_input')
            self._observation_totals(key, None, content_size=len(content.encode('utf8')))
        await self._commit_effect(key, 'put', content,
            None if previous is None else previous.etag, None if previous is None else previous.content.decode('utf8'))
        observed = await self.adapter.runtime.storage.read_exact_observation(key, max_bytes=LIMIT)
        if observed is None or observed.content != content.encode():
            raise ControlError('control_conflict')
        self._remember_observation(key, observed, check=False)
        self._write_attempts.pop(key, None)

    async def put_json(self, key, data):
        await self.put(key, json.dumps(data, ensure_ascii=False, indent=2), 'application/json')

    async def put_create_once(self, key, content):
        previous = await self._journal_observation(key)
        if previous is not None and key not in self._write_attempts:
            return False
        await self._commit_effect(key, 'put', content, None, None)
        if await self.read_journal_text(key) != content:
            raise ControlError('control_conflict')
        self._write_attempts.pop(key, None)
        return True

    async def copy_create_once(self, source_key, target_key, source_content, content, *, copy_proof=None):
        """Create one store-backed backup copy, retaining its attempt for retry."""
        if getattr(self.adapter.runtime, 'authority', None) is None:
            raise ControlError('control_authority')
        binding = (source_key, source_content, content)
        prior = self._backup_attempts.get(target_key)
        if prior is not None and prior[0] != binding:
            raise WritePending()
        if prior is None and len(self._backup_attempts) >= 512:
            raise ControlError('control_capacity')
        attempt_id = prior[1] if prior is not None else str(uuid4())
        self._backup_attempts[target_key] = (binding, attempt_id)
        try:
            await self.adapter.copy_backup(self.identity, self.space, self.selected, source_key, target_key,
                source_content, content, attempt_id=attempt_id, copy_proof=copy_proof)
        except BackupSourceChanged:
            # No audit row or target exists for this pre-effect refusal. Allow a
            # fresh source snapshot to retry the same create-only destination.
            self._backup_attempts.pop(target_key, None)
            raise ControlError('control_conflict') from None
        observed = await self.adapter.runtime.storage.read_exact_observation(target_key, max_bytes=LIMIT)
        if observed is None or observed.content != content:
            raise ControlError('control_conflict')
        self._backup_attempts.pop(target_key, None)
        return True

    async def _journal_observation(self, key):
        from .consolidation_journal import journal_key, JournalError
        from .short_trash import trash_key
        # #1211: SHORT trash entries share the journal's create-once discipline.
        if not (journal_key(key, self.space) or trash_key(key, self.space)): raise JournalError('journal_identifier')
        self.key(key)
        await self.guard()
        return await self.adapter.runtime.storage.read_exact_observation(key, max_bytes=LIMIT)

    async def read_journal_text(self, key):
        observation = await self._journal_observation(key)
        return None if observation is None else observation.content.decode('utf8')

    async def delete_journal_pending(self, key):
        from .consolidation_journal import journal_key, JournalError
        if not journal_key(key,self.space) or not key.startswith(self.space+'/journal/pending/'):
            raise JournalError('journal_identifier')
        previous = await self._journal_observation(key)
        if previous is None:
            pending = self._write_attempts.get(key)
            if pending is None: return
            operation, text, etag, preimage = pending[0]
            if operation != 'delete': raise ControlError('control_recovery_required')
            await self._commit_effect(key, operation, text, etag, preimage)
        else:
            text = previous.content.decode('utf8')
            await self._commit_effect(key, 'delete', text, previous.etag, text)
        if await self.read_journal_text(key) is not None: raise ControlError('control_conflict')
        self._write_attempts.pop(key, None)

    def release_journal_observation(self, key):
        # Immutable history and already-consumed sources are not active mutable
        # preimages. Live source/bank/metadata observations are never discarded.
        from .consolidation_journal import journal_key
        from .short_trash import trash_key
        if (journal_key(key, self.space) or trash_key(key, self.space)
                or (key.startswith(self.space+'/live/') and self.observations.get(key) is None)):
            self._forget_observation(key)

    async def delete(self, key):
        self.key(key)
        previous = self.observations.get(key)
        if previous is None:
            continuation = getattr(self, 'continuation', None)
            if (continuation is not None and key.startswith((self.space + '/live/', self.space + '/bank/'))
                    and await continuation.removed(key)):
                await self.guard()
                return
            raise ControlError('control_conflict')
        await self._commit_effect(key, 'delete',
            previous.content.decode('utf8'), previous.etag, previous.content.decode('utf8'))
        self._remember_observation(key, None, check=False)
        self._write_attempts.pop(key, None)


class MidWriteConflict(ControlError):
    """The object changed after the caller read the value its write was built from."""

    def __init__(self):
        super().__init__('control_conflict')


class MidWriteSink:
    """#1259: the durable-write sink of one managed tool call on a direct-local space.

    Every put/delete is one MID commit ticket bound to the exact observed
    preimage/ETag and re-authorized on the current root, so a deny-first
    reduction drains it like native consolidation. ``selected`` is the caller
    for a write-level call and ``''`` (explicit manager selection) for manage.
    The route is revalidated before each effect, exactly as the direct sink.
    """

    def __init__(self, adapter, identity, space_id, selected, route_guard):
        self.adapter, self.identity, self.space, self.selected = adapter, identity, space_id, selected
        self._route_guard = route_guard
        self._expected = {}

    def expect(self, key, value):
        """Bind a read-modify-write to the exact JSON value it was built from.

        The conditional PUT then only replaces that value: a concurrent change
        between the caller's read and this put raises ``MidWriteConflict``
        instead of being silently reverted.
        """
        self._key(key)
        self._expected[key] = json.loads(json.dumps(value))

    def _key(self, key):
        if type(key) is not str or not key.startswith(self.space + '/') or '..' in key.split('/'):
            raise ControlError('control_input')

    @catalog_mutation(attribute='space')
    async def put(self, key, content, content_type='text/plain; charset=utf-8'):
        self._key(key)
        await self._route_guard._assert_mutation_allowed([key])
        storage = self.adapter.runtime.storage
        previous = await storage.read_exact_observation(key, max_bytes=LIMIT)
        if key in self._expected:
            try:
                observed = None if previous is None else json.loads(previous.content.decode('utf8'))
            except (ValueError, UnicodeError):
                observed = None
            expected = self._expected[key]
            # None explicitly expects absence; malformed retained JSON never
            # proves absence. The adapter still performs its conditional PUT.
            matches = previous is None if expected is None else observed is not None and observed == expected
            if not matches:
                raise MidWriteConflict()
        await self.adapter.commit(self.identity, self.space, self.selected, key, 'put', content,
            None if previous is None else previous.etag,
            None if previous is None else previous.content.decode('utf8'))

    async def put_json(self, key, data):
        # Same bytes as StorageService.put_json.
        await self.put(key, json.dumps(data, indent=2, ensure_ascii=False), 'application/json')

    @catalog_mutation(attribute='space')
    async def delete(self, key):
        self._key(key)
        await self._route_guard._assert_mutation_allowed([key])
        previous = await self.adapter.runtime.storage.read_exact_observation(key, max_bytes=LIMIT)
        if previous is None:
            return  # Deleting an absent object is a no-op, as in StorageService.
        text = previous.content.decode('utf8')
        await self.adapter.commit(self.identity, self.space, self.selected, key, 'delete', text, previous.etag, text)

    async def delete_many(self, keys):
        count = 0
        for key in keys:
            await self.delete(key)
            count += 1
        return count

    async def commit(self, *, reason='', notes_consumed=None):
        return None
