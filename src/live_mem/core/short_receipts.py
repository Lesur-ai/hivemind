"""P3-A (#1348): durable SHORT event admission and receipt lifecycle.

One bound event becomes at most one SHORT note. On the authority store the
outcome of an event is its audit row (``short_event.short_receipt_audit_id``):
the note write and its audit event re-derive the agent, its credential and its
association revision; nothing here grants authority from a record, and nothing
here is a second commit journal. Imported v1 admission/terminal records are only
read and, once complete and expired, retired.

Evidence and outcome stay distinct. A timeout, an expired deadline or a missing
note is never an acknowledgement and never proof that nothing landed. Pending,
corrupt, conflicting or unreadable evidence is reported as such and is never
success.
"""
from hivemind_authority.loader import offload_read
import asyncio
import logging
import json
from contextlib import contextmanager
from functools import partial
from hashlib import sha256
from uuid import UUID, uuid5

from . import short_event as ev
from .exact_io import ExactStorageIOError
from .auth_policy import RuntimeRefusal
from .control_errors import ControlError
from .publication import SPACE_ID
from .publication_apply import _settled

logger = logging.getLogger(__name__)

# Listing bound: two objects per event plus the fence, with room to see an overflow.
_INVENTORY_LIMIT = 2 * ev.MAX_EVENTS_PER_SPACE + 8
_RECLAIM_BATCH = 32
_RECOVER_BATCH = 64
# Events read per collection pass: bounded reads while the lifecycle lock is held. The position
# rotates, so repeated passes cover the whole namespace.
_EXAMINE = 64
STABLE_CODES = ('unsupported', 'unauthorized', 'event_conflict', 'event_time_invalid', 'capacity_exceeded',
                'receipt_unavailable', 'scope_changed', 'invalid_request', 'maintenance_paused',
                'space_unavailable', 'maintenance_unavailable')


class _Error(Exception):
    """A closed refusal: a stable code and an optional fixed reason, never free text."""

    def __init__(self, code, reason=None, server_ms=None):
        super().__init__(code)
        self.code, self.reason, self.server_ms = code, reason, server_ms


class _Recovery(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _unavailable(reason):
    return _Error('receipt_unavailable', reason)


class ShortReceiptService:
    """Runtime-owned entry point consumed by P3-B; adds no MCP tool."""

    def __init__(self, runtime):
        self.runtime = runtime
        self._locks = {}
        self._lock_users = {}
        self._cursors = {}

    # --- Public API -------------------------------------------------------------------

    def capabilities(self):
        """Versioned discovery. It is not authorization: every call is checked again."""
        return dict(version=1, profile=ev.PROFILE, operation=ev.OPERATION,
                    event=dict(grammar='v1:<13-digit unix ms>:<uuid4>', window_ms=ev.ADMISSION_WINDOW_MS,
                               future_skew_ms=ev.FUTURE_SKEW_MS),
                    retention=dict(terminal_min_ms=ev.MIN_RETENTION_MS),
                    capacity=dict(events_per_agent=ev.MAX_EVENTS_PER_AGENT, events_per_space=ev.MAX_EVENTS_PER_SPACE,
                                  event_bytes=ev.MAX_EVENT_BYTES, space_bytes=ev.MAX_SPACE_BYTES),
                    payload=dict(content_chars=100_000, note_bytes=ev.MAX_NOTE_BYTES, tags=ev.MAX_TAGS,
                                 tag_chars=ev.MAX_TAG_CHARS),
                    codes=list(STABLE_CODES))

    async def supports(self, info, space_id):
        """The supported-route and identity predicate: ``True`` only when ``admit`` could run."""
        try:
            identity = self._identity(info)
            self._space(space_id)
            (await offload_read(getattr(self.runtime, 'authority', None), self._authorize, identity, space_id))
            await self._route(space_id)
        except (_Error, ev.ReceiptError):
            return False
        return True

    async def admit(self, info, space_id, event_id, category, content, tags='', *, wire=False):
        """Admit one bound event, or resume the same one; idempotent, never a false ``committed``."""
        event = check = None
        context = {} if wire else None
        try:
            identity = self._identity(info)
            event = ev.parse_event_id(event_id)
            parsed = ev.parse_payload(category, content, tags)
            self._space(space_id)
            digest = ev.request_digest(space_id, event.text, parsed)
            (await offload_read(getattr(self.runtime, 'authority', None), self._authorize, identity, space_id))
            check = partial(self._authorize, identity, space_id)
            mode_epoch = (await offload_read(getattr(self.runtime, 'authority', None), self.runtime.authority_snapshot)).deployment.get('auth_mode_epoch', 0)
            if type(mode_epoch) is not int or mode_epoch < 0:
                raise _Error('unsupported')
            await self._route(space_id)
            with self._lock(('store-space', space_id)) as lock:
                async with lock:
                    options = {'response_context': context} if wire else {}
                    options['mode_epoch'] = mode_epoch
                    # Retain the whole admission, including its lifecycle lock,
                    # until the conditional effect has actually settled.
                    from hivemind_inference.selective_maintenance import spawn_owned
                    task = spawn_owned(self._admit(identity, space_id, event, parsed, digest, **options),
                                       scope=space_id, kind='short')
                    self.runtime.short.tasks.add(task)
                    def finished(owned):
                        self.runtime.short.tasks.discard(owned)
                        if not owned.cancelled():
                            owned.exception()
                    task.add_done_callback(finished)
                    try:
                        result = await asyncio.shield(task)
                    except asyncio.CancelledError:
                        from hivemind_authority.snapshot_remote import _settle
                        task.cancel()
                        try:
                            await _settle(task)
                        except (Exception, asyncio.CancelledError):
                            pass
                        raise
        except asyncio.CancelledError:
            raise
        except Exception as error:
            result = self._fail(error, event)
        return self._disclosed(self._wire(result, event, context), event, check)

    async def receipt(self, info, space_id, event_id, *, wire=False):
        """Read-only lookup of one event; it never admits, writes or settles."""
        event = check = None
        context = {} if wire else None
        try:
            identity = self._identity(info)
            event = ev.parse_event_id(event_id)
            self._space(space_id)
            self._authorize_read(info, space_id)
            check = partial(self._authorize_read, info, space_id)
            await self._route(space_id)
            with self._lock((space_id, identity.agent_id, event.digest)) as lock:
                async with lock:
                    result = await self._receipt(info, identity, space_id, event,
                                                 **({'response_context': context} if wire else {}))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            result = self._fail(error, event)
        return self._disclosed(self._wire(result, event, context), event, check)

    def _bind_response(self, context, identity, space_id, incarnation):
        if context is not None:
            # Capture under the existing lifecycle lock. Reading metadata after
            # the call could attach a recreated space to a historical outcome.
            instance_id = self.runtime.authority_snapshot().deployment['instance_id']
            context['binding'] = dict(deployment_id=self._deployment(),
                instance_id=instance_id, space_id=space_id,
                incarnation_sha256=incarnation, agent_id=identity.agent_id,
                association_revision=identity.association_revision)

    @staticmethod
    def _wire(result, event, context):
        if context is not None and result.get('status') == 'ok':
            if 'binding' not in context or event is None:
                return dict(status='error', code='receipt_unavailable')
            result = dict(result, binding=context['binding'], event_id=event.text,
                          request_sha256=result.get('request_sha256'))
        return result

    async def recover(self, space_id, *, limit=_RECOVER_BATCH):
        """Evidence-only settlement of already proven effects; needs no caller authority.

        It creates only terminal records from durable evidence. It never reauthorizes
        a write, never starts an effect and never discloses a receipt. A pass examines at
        most ``limit`` unsettled events from a rotating position, so repeating it reaches
        every event even when the first ones cannot be settled yet.
        """
        try:
            self._space(space_id)
            # Imported v1 notes must already have terminal proof; never drive the old ledger.
            return dict(status='ok', scanned=0, settled=0, server_time=ev.stamp_text(self._clock_ms()))
        except asyncio.CancelledError:
            raise
        except Exception as error:
            return self._fail(error)

    async def collect(self, space_id, *, limit=_RECLAIM_BATCH):
        """Bounded, resumable removal of expired terminal records; see :meth:`_collect`."""
        try:
            self._space(space_id)
            from .locks import get_lock_manager
            async with get_lock_manager().space_lifecycle(space_id):
                return await self.reclaim_locked(space_id, limit=limit)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            return self._fail(error)

    async def reclaim_locked(self, space_id, *, limit=_RECLAIM_BATCH, examine=_EXAMINE):
        """:meth:`collect` for a caller that already holds ``space_lifecycle(space_id)``.

        Settles the events that can already be settled from evidence (an admission nobody
        resumed becomes ``rejected`` once its window closed with nothing in flight), then
        collects what has expired. Raises its closed errors instead of mapping them. The time
        fence is never removed: it is what keeps a collected event from being readmitted.
        """
        return await self._reclaim_store_v1(space_id, limit, examine)

    async def _reclaim_store_v1(self, space_id, limit, examine):
        """Retire only complete, expired v1 pairs without using the retired ledger."""
        from .live import VALID_CATEGORIES
        if self.runtime.state != 'ready':
            raise _unavailable('native')
        inc = await self._incarnation(space_id)
        events, _ = await self._events(space_id, inc)
        candidates = sorted(event for event, parts in events.items() if parts == {'admission', 'terminal'})
        collected = 0
        for agent_id, digest in self._window('store-v1-collect', space_id, candidates, examine):
            if collected >= limit or (space_id, agent_id, digest) in self._locks:
                continue
            akey, tkey = (ev.admission_key(space_id, inc, agent_id, digest),
                          ev.terminal_key(space_id, inc, agent_id, digest))
            admission_obs = await self._observe(akey, ev.MAX_ADMISSION_BYTES)
            terminal_obs = await self._observe(tkey, ev.MAX_TERMINAL_BYTES)
            if admission_obs is None or terminal_obs is None:
                continue
            try:
                data = ev.decode(admission_obs.content, ev.MAX_ADMISSION_BYTES)
                event = ev.parse_event_id(data['event_id'])
                if event.digest != digest:
                    continue
                admission = ev.parse_admission(admission_obs.content, deployment_id=(await offload_read(getattr(self.runtime, 'authority', None), self._deployment)),
                    space_id=space_id, incarnation=inc, agent_id=agent_id, event=event)
                terminal = ev.parse_terminal(terminal_obs.content, event=event)
                note = admission['note']
                if (terminal['outcome'] != 'committed'
                        or terminal['admission_sha256'] != sha256(admission_obs.content).hexdigest()
                        or terminal['note'] != {name: note[name] for name in ('key', 'sha256', 'body_sha256')}):
                    continue
            except (ev.ReceiptError, KeyError, TypeError):
                continue
            targets = {note['key'], *(ev.note_key(space_id, agent_id, category, admission['admitted_at_ms'], note['id'])
                                      for category in VALID_CATEGORIES)}
            async def safe():
                prefix = note['key'].rsplit('_', 2)[0] + '_'
                candidates = await self._list(prefix)
                tail, pending = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: (
                    q.audit_tail(), sum(q.audit_count(None, space_id, '1970-01-01T00:00:00.000000Z',
                        outcomes=('attempted', 'uncertain'), unsettled_only=True, target_id=target)[0] for target in targets))))
                now = self._clock_ms()
                return (tail is not None and ev.milliseconds(tail['at_utc']) > terminal['retention_until_ms']
                        and now >= ev.milliseconds(tail['at_utc']) and not pending
                        and not any(row.key.endswith('_' + note['id'] + '.md') for row in candidates))
            for key, observed in ((akey, admission_obs), (tkey, terminal_obs)):
                if not await safe():
                    break
                handle = self.runtime.storage.begin_conditional_delete(key, if_match=observed.etag)
                await _settled(handle.wait_local())
                if await self._observe(key, ev.MAX_ADMISSION_BYTES) is not None:
                    raise _unavailable('delete')
            else:
                collected += 1
        return dict(status='ok', collected=collected, retained=len(events) - collected,
                    server_time=ev.stamp_text(self._clock_ms()))

    async def note_settled(self, space_id, marker, key, content):
        """Whether a durable terminal record names exactly this marked note, settling it from evidence if needed.

        Reads go through the runtime's own storage on purpose: a consumer's facade records
        every key it reads against a small budget and freezes what it saw, so one terminal
        read per receipted note would exhaust it.
        """
        try:
            if marker is ev.INVALID or marker is None or not SPACE_ID.fullmatch(space_id):
                return False
            if marker.get('v') == 1:
                if (self.runtime.state != 'ready' or ev.note_marker(content) != marker
                        or await self._incarnation(space_id) != marker['incarnation_sha256']):
                    return False
                raw = await self._read(ev.terminal_key(space_id, marker['incarnation_sha256'], marker['agent_id'],
                                                       marker['event_sha256']), ev.MAX_TERMINAL_BYTES)
                if raw is None or not _names(raw, marker, key, content):
                    return False
                terminal = ev.parse_terminal(raw, event_digest=marker['event_sha256'])
                return terminal['note']['sha256'] == sha256(content.encode('utf8')).hexdigest()
            return await self._store_note_settled(space_id, marker, key, content)
        except asyncio.CancelledError:
            raise
        except Exception:
            return False

    async def _store_note_settled(self, space_id, marker, key, content):
        from datetime import datetime, timezone
        from .store_effect_guard import space_incarnation
        from .live import VALID_CATEGORIES
        from .live_note_format import split_live_note_front_matter
        if self.runtime.state != 'ready' or marker.get('v') != 2 or ev.note_marker(content) != marker:
            return False
        parsed = split_live_note_front_matter(content)
        if parsed is None:
            return False
        times = [line.partition(':')[2].strip() for line in parsed[0].split('\n')
                 if line.partition(':')[0].strip() == 'timestamp']
        if len(times) != 1:
            return False
        stamp = datetime.fromisoformat(json.loads(times[0]))
        if stamp.tzinfo != timezone.utc or stamp.microsecond % 1000:
            return False
        delta = stamp - datetime(1970, 1, 1, tzinfo=timezone.utc)
        ms = delta.days * 86_400_000 + delta.seconds * 1000 + delta.microseconds // 1000
        identifier = key.rsplit('_', 1)[-1].removesuffix('.md')
        event = ev.parse_event_id(f'v1:{ms:013d}:{identifier}')
        if (event.digest != marker['event_sha256'] or await self._incarnation(space_id) != marker['incarnation_sha256']
                or key not in {ev.receipt_note_key(space_id, marker['agent_id'], category, event.text)
                               for category in VALID_CATEGORIES}):
            return False
        event_id = ev.short_receipt_audit_id((await offload_read(getattr(self.runtime, 'authority', None), self._deployment)), space_id, marker['agent_id'],
                                             marker['incarnation_sha256'], event.text)
        row = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_event(event_id)))
        if row is None or row['outcome'] != 'committed' or row['action'] != 'short.write' or row['actor_kind'] != 'agent':
            return False
        detail = json.loads(row['detail'])
        digest = sha256(content.encode('utf8')).hexdigest()
        return (row['actor_id'] == marker['agent_id'] and row['target_kind'] == 'object' and row['target_id'] == key
                and set(detail) == {'space_id', 'space_incarnation', 'object_key', 'content_sha256',
                                    'request_sha256', 'content_bytes', 'revision'}
                and type(detail['revision']) is int and detail['revision'] >= 0
                and detail.get('space_id') == space_id and detail.get('object_key') == key
                and detail.get('space_incarnation') == (await offload_read(getattr(self.runtime, 'authority', None), space_incarnation, self.runtime, space_id))
                and detail.get('content_sha256') == digest and detail.get('content_bytes') == len(content.encode('utf8'))
                and detail.get('request_sha256') == marker['request_sha256'])

    # --- Gates -------------------------------------------------------------------------------

    def _profile(self):
        """The supported profile: a ready native runtime and lane, an owner that is ready or pending, exact storage."""
        rt = self.runtime
        if rt.state != 'ready' or not rt.native_route_ready:
            raise _Error('unsupported')
        if getattr(rt, 'authority', None) is None:
            raise _Error('unsupported')
        for name in ('begin_conditional_put', 'begin_conditional_delete', 'read_exact_observation',
                     'read_exact_bytes', 'list_exact_objects'):
            if not callable(getattr(rt.storage, name, None)):
                raise _Error('unsupported')

    def _identity(self, info):
        self._profile()
        try:
            return self.runtime.short.identity(info)
        except (RuntimeRefusal, ControlError):
            raise _Error('unsupported') from None

    @staticmethod
    def _space(space_id):
        if type(space_id) is not str or not SPACE_ID.fullmatch(space_id):
            raise ev.ReceiptError('invalid_request')

    def authorize_effect(self, identity, space_id):
        from .auth_policy import RuntimeRefusal
        try:
            return self._authorize(identity, space_id)
        except _Error:
            raise RuntimeRefusal('short_refused') from None

    def _authorize(self, identity, space_id, action='write'):
        """Current write authority, derived from the snapshot exactly as a ticket will be."""
        try:
            from .auth_policy import store_admit, store_credential_actions, store_job_admit
            reader = self.runtime.authority_reader()
            oauth = getattr(getattr(self.runtime, 'native', None), 'oauth', None)
            policy = None if oauth is None else oauth.policy
            bounds = dict(issuer=None if policy is None else policy.issuer,
                          audience=None if policy is None else policy.resource)
            if identity.mode == 'job':
                # #2925: the agent of a durable job, under its request's authorization.
                actual = store_job_admit(reader, identity, self.runtime.clock(), **bounds)
            else:
                actual = store_admit(reader, 'credential', identity.token_hash, self.runtime.clock(), **bounds)
            if ((actual.principal_id, actual.credential_id, actual.association_revision) !=
                    (identity.agent_id, identity.credential_id, identity.association_revision)
                    or action not in store_credential_actions(reader, actual, space_id)):
                raise _Error('unauthorized')
            return actual
        except (RuntimeRefusal, ControlError, AttributeError):
            raise _Error('unauthorized') from None

    def _authorize_read(self, info, space_id):
        """Current read authority on the store."""
        try:
            allowed = self.runtime.managed_actions(info, space_id, actions=('read',))
        except (RuntimeRefusal, ControlError):
            raise _Error('unauthorized') from None
        if 'read' not in allowed:
            raise _Error('unauthorized')

    async def _route(self, space_id):
        """Only a ``DIRECT_LOCAL`` space is supported; the same fence as ``LiveService``."""
        from .hivemind.lifecycle import WriteRoute, resolve_write_route
        from .reservation_guard import assert_direct_local_allowed, assert_space_not_reserved
        try:
            await assert_space_not_reserved(space_id)
            route = await resolve_write_route(self.runtime.storage, space_id)
            if route is not WriteRoute.DIRECT_LOCAL:
                raise _Error('unsupported')
            await assert_direct_local_allowed(space_id)
        except _Error:
            raise
        except asyncio.CancelledError:
            raise
        except Exception:
            raise _Error('unsupported') from None

    # --- Admission --------------------------------------------------------------------------------

    async def _admit(self, identity, space_id, event, parsed, digest, *, response_context=None, mode_epoch=None):
        from .locks import get_lock_manager
        # Held across admission, effect and terminal, like PUB-2's commit: space create,
        # delete and restore take it, so the incarnation read below stays current.
        async with get_lock_manager().space_lifecycle(space_id):
            # Current write authority, again: the first check preceded a wait for this lock, and
            # even a replay discloses an outcome.
            (await offload_read(getattr(self.runtime, 'authority', None), self._authorize, identity, space_id))
            await self._route(space_id)  # Mesh preparation holds this lock: the route may have changed meanwhile.
            inc = await self._incarnation(space_id)
            (await offload_read(getattr(self.runtime, 'authority', None), self._bind_response, response_context, identity, space_id, inc))
            return await self._store_admit(identity, space_id, inc, event, parsed, digest, mode_epoch=mode_epoch)

    async def _store_admit(self, identity, space_id, inc, event, parsed, digest, *, mode_epoch):
        """Write one event-bound note, then recover its outcome from the audit."""
        from hivemind_authority.protocol import Audit
        now = self._clock_ms()
        existing = self._store_receipt(identity, space_id, inc, event)
        if existing['outcome'] in ('committed', 'pending', 'rejected'):
            if existing.get('request_sha256') != digest:
                raise _Error('event_conflict')
            if existing['outcome'] in ('committed', 'rejected'):
                return existing
            audit_id = ev.short_receipt_audit_id((await offload_read(getattr(self.runtime, 'authority', None), self._deployment)), space_id, identity.agent_id, inc, event.text)
            uncertain_id = str(uuid5(UUID(audit_id), 'uncertain'))
            try:
                uncertain = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_event(uncertain_id)))
            except Exception:
                raise _unavailable('unreadable') from None
            # A replacement credential can read the outcome, but cannot attest
            # to the original credential's unresolved submission.
            if uncertain is not None and uncertain['credential_id'] != identity.credential_id:
                return existing
        else:
            try:
                tail = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: q.audit_tail()))
                if tail is not None and ev.milliseconds(tail['at_utc']) > now:
                    raise _unavailable('clock_regressed')
            except _Error:
                raise
            except Exception:
                raise _unavailable('clock') from None
            if event.ms > now + ev.FUTURE_SKEW_MS or now > event.ms + ev.ADMISSION_WINDOW_MS:
                raise _Error('event_time_invalid', server_ms=now)
        key = ev.receipt_note_key(space_id, identity.agent_id, parsed.category, event.text)
        marker = ev.receipt_marker_value(identity.agent_id, event.digest, inc, digest)
        content = ev.render_note(space_id, identity.agent_id, parsed, event.ms, marker)
        content = (await offload_read(getattr(self.runtime, 'authority', None), self.runtime.short.label, identity, key, content))
        if len(content.encode('utf8')) > ev.MAX_NOTE_BYTES:
            raise ev.ReceiptError('invalid_request')
        if existing['outcome'] not in ('committed', 'pending'):
            try:
                from hivemind_authority.audit import RECEIPT_EVENT_HEADROOM
                from .auth_short import store_short_audit_details
                from .store_effect_guard import space_incarnation
                created_at = (await offload_read(getattr(self.runtime, 'authority', None), space_incarnation, self.runtime, space_id))
                detail = store_short_audit_details(space_id, key, content.encode('utf8'), marker, identity.association_revision, created_at)
                reserved_bytes = len(json.dumps(detail, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode('utf8')) + RECEIPT_EVENT_HEADROOM
                since = ev.stamp_text(max(0, now - ev.MIN_RETENTION_MS))
                agent_count, space_count = (await offload_read(self.runtime.authority, self.runtime.authority.read, None, lambda q: (
                    q.audit_count(identity.agent_id, space_id, since, incarnation=created_at),
                    q.audit_count(None, space_id, since, incarnation=created_at))))
            except Exception:
                raise _unavailable('inventory') from None
            reason = ('agent' if agent_count[0] >= ev.MAX_EVENTS_PER_AGENT else
                      'space' if space_count[0] >= ev.MAX_EVENTS_PER_SPACE else
                      'bytes' if space_count[1] + reserved_bytes > ev.MAX_SPACE_BYTES else None)
            if reason is not None:
                raise _Error('capacity_exceeded', reason)
        audit_id = ev.short_receipt_audit_id((await offload_read(getattr(self.runtime, 'authority', None), self._deployment)), space_id, identity.agent_id, inc, event.text)
        audit = Audit(audit_id, self.runtime.clock(), 'agent', identity.agent_id, 'credential',
                      identity.credential_id, 'short.write', 'object', key, 'committed')
        from .auth_short import ReceiptClockRegressed, ReceiptDeadlineExpired
        from .short_capacity import ShortCapacityRefused
        def revalidate():
            self._authorize(identity, space_id)
            current = self._clock_ms()
            tail = self.runtime.authority.read(None, lambda q: q.audit_tail())
            if tail is not None and ev.milliseconds(tail['at_utc']) > current:
                raise ReceiptClockRegressed()
            if event.ms > current + ev.FUTURE_SKEW_MS or current > event.ms + ev.ADMISSION_WINDOW_MS:
                raise ReceiptDeadlineExpired()
        try:
            await self.runtime.short._store_effect(space_id, key, content, audit,
                client_event_id=event.text, association_revision=identity.association_revision, mode_epoch=mode_epoch,
                revalidate=revalidate, revalidate_recovery=lambda: self._authorize(identity, space_id))
        except ControlError as error:
            if isinstance(error, ShortCapacityRefused):
                raise _Error('capacity_exceeded', error.reason) from None
            if str(error) == 'control_conflict':
                raise _Error('event_conflict') from None
            if isinstance(error, ReceiptDeadlineExpired):
                return self._store_receipt(identity, space_id, inc, event)
            if isinstance(error, ReceiptClockRegressed):
                raise _unavailable('clock_regressed') from None
            raise
        return self._store_receipt(identity, space_id, inc, event)

    # --- Inventory ---------------------------------------------------------------------------------------

    async def _events(self, space_id, inc):
        """``(events, other)`` from one bounded listing: the parts of each event, and whether anything
        unrecognized is present."""
        prefix = ev.root(space_id, inc)
        events, other = {}, False
        for entry in await self._list(prefix):
            kind = ev.classify(prefix, entry.key)
            if kind is None:
                other = True
            elif kind[0] != 'fence':
                events.setdefault((kind[1], kind[2]), set()).add(kind[0])
        return events, other

    def _window(self, name, space_id, items, size):
        """The next ``size`` of the sorted ``items`` after the saved position; it wraps around."""
        if not items:
            return []
        start = self._cursors.get((name, space_id), 0) % len(items)
        chosen = (items[start:] + items[:start])[:size]
        self._cursors[(name, space_id)] = (start + len(chosen)) % len(items)
        return chosen

    # --- Lookup -------------------------------------------------------------------------------------------

    async def _receipt(self, info, identity, space_id, event, *, response_context=None):
        from .locks import get_lock_manager
        async with get_lock_manager().space_lifecycle(space_id):
            self._authorize_read(info, space_id)  # Again: the first check preceded a wait for this lock.
            await self._route(space_id)
            inc = await self._incarnation(space_id)
            (await offload_read(getattr(self.runtime, 'authority', None), self._bind_response, response_context, identity, space_id, inc))
            return self._store_receipt(identity, space_id, inc, event)

    def _store_receipt(self, identity, space_id, inc, event):
        """Resolve the client event through retained audit, including consumed notes."""
        from .live import VALID_CATEGORIES
        from .store_effect_guard import space_incarnation
        audit_id = ev.short_receipt_audit_id(self._deployment(), space_id, identity.agent_id, inc, event.text)
        uncertain_id = str(uuid5(UUID(audit_id), 'uncertain'))
        refused_id = str(uuid5(UUID(audit_id), 'refused'))
        deadline_id = str(uuid5(UUID(audit_id), 'deadline'))
        try:
            committed, uncertain, deadline, refused = self.runtime.authority.read(
                None, lambda q: (q.audit_event(audit_id), q.audit_event(uncertain_id),
                                 q.audit_event(deadline_id), q.audit_event(refused_id)))
            now = self._clock_ms()
            row = committed if committed is not None else uncertain if uncertain is not None else deadline if deadline is not None else refused
            if row is None:
                return self._view('expired' if now > event.ms + ev.ADMISSION_WINDOW_MS else 'not_admitted', event, now)
            detail = json.loads(row['detail'])
            expected_fields = {'space_id', 'space_incarnation', 'object_key', 'content_sha256',
                               'request_sha256', 'content_bytes', 'revision'}
            if row['outcome'] != 'committed':
                expected_fields.add('settles_event_id')
            if row['outcome'] == 'refused':
                expected_fields.add('reason')
            keys = {ev.receipt_note_key(space_id, identity.agent_id, category, event.text)
                    for category in VALID_CATEGORIES}
            if (row['actor_kind'] != 'agent' or row['actor_id'] != identity.agent_id
                    or row['action'] != 'short.write' or row['target_kind'] != 'object'
                    or type(detail) is not dict or set(detail) != expected_fields or detail.get('space_id') != space_id
                    or detail.get('space_incarnation') != space_incarnation(self.runtime, space_id)
                    or detail.get('object_key') not in keys or row['target_id'] != detail.get('object_key')
                    or type(detail.get('revision')) is not int or type(detail.get('content_bytes')) is not int
                    or not 0 <= detail['content_bytes'] <= ev.MAX_NOTE_BYTES
                    or row['outcome'] != 'committed' and detail.get('settles_event_id') != audit_id):
                raise _Recovery('receipt_conflict')
            if detail['revision'] != identity.association_revision:
                raise _Error('scope_changed')
            for field in ('request_sha256', 'content_sha256'):
                if type(detail.get(field)) is not str or not ev.HEX64.fullmatch(detail[field]):
                    raise _Recovery('corrupt')
            if committed is None and uncertain is None:
                if row['outcome'] != 'refused':
                    raise _Recovery('receipt_conflict')
                if detail.get('reason') != ('deadline' if row is deadline else 'not_admitted'):
                    raise _Recovery('receipt_conflict')
                if row is not deadline:
                    return self._view('expired' if now > event.ms + ev.ADMISSION_WINDOW_MS else 'not_admitted', event, now)
                settled = ev.milliseconds(row['at_utc'])
                admission = {'request_sha256': detail['request_sha256']}
                terminal = {'retention_until_ms': ev._retention(settled, event)}
                return self._view('rejected', event, now, admission, terminal)
            if committed is None:
                if row['outcome'] != 'uncertain':
                    raise _Recovery('receipt_conflict')
                return dict(self._view('pending', event, now, reason='effect_unresolved'),
                            request_sha256=detail['request_sha256'])
            if row['outcome'] != 'committed':
                raise _Recovery('receipt_conflict')
            settled = ev.milliseconds(row['at_utc'])
            admission = {'request_sha256': detail['request_sha256'], 'note': {'id': event.uuid}}
            terminal = {'settled_at_ms': settled, 'retention_until_ms': ev._retention(settled, event)}
            return self._view('committed', event, now, admission, terminal)
        except (_Error, _Recovery):
            raise
        except Exception:
            raise _unavailable('unreadable') from None

    # --- Time ------------------------------------------------------------------------------------------------------

    def _clock_ms(self):
        try:
            return ev.milliseconds(self.runtime.clock())
        except Exception:
            raise _unavailable('clock') from None

    # --- Storage -------------------------------------------------------------------------------------------------------

    def _deployment(self):
        return self.runtime.authority_snapshot().deployment['deployment_id']

    async def _incarnation(self, space_id):
        raw = await self._read(f'{space_id}/_meta.json', 65536)
        if raw is None:
            raise _unavailable('space')
        try:
            from datetime import datetime
            from .store_effect_guard import space_incarnation
            physical = datetime.fromisoformat(json.loads(raw)['created_at'])
            recorded = datetime.fromisoformat((await offload_read(getattr(self.runtime, 'authority', None), space_incarnation, self.runtime, space_id)))
            if physical.utcoffset() is None or physical != recorded:
                raise ValueError
            return ev.incarnation(raw, space_id)
        except (ev.ReceiptError, ValueError, TypeError, KeyError, UnicodeError):
            raise _unavailable('space') from None

    async def _read(self, key, limit):
        try:
            return await self.runtime.storage.read_exact_bytes(key, max_bytes=limit)
        except asyncio.CancelledError:
            raise
        except Exception:
            raise _unavailable('unreadable') from None  # Unreadable is never absence.

    async def _observe(self, key, limit):
        try:
            return await self.runtime.storage.read_exact_observation(key, max_bytes=limit)
        except asyncio.CancelledError:
            raise
        except Exception:
            raise _unavailable('unreadable') from None

    async def _list(self, prefix):
        try:
            return await self.runtime.storage.list_exact_objects(prefix, max_objects=_INVENTORY_LIMIT)
        except asyncio.CancelledError:
            raise
        except ExactStorageIOError as error:
            if str(error) == 'exact_io_inventory_capacity':
                raise _Error('capacity_exceeded', 'inventory') from None
            raise _unavailable('inventory') from None
        except Exception:
            raise _unavailable('inventory') from None

    # --- Plumbing --------------------------------------------------------------------------------------------------------

    @contextmanager
    def _lock(self, tag):
        lock = self._locks.setdefault(tag, asyncio.Lock())
        self._lock_users[tag] = self._lock_users.get(tag, 0) + 1
        try:
            yield lock
        finally:
            self._lock_users[tag] -= 1
            if not self._lock_users[tag]:
                del self._lock_users[tag], self._locks[tag]

    def _view(self, outcome, event, now, admission=None, terminal=None, reason=None):
        result = dict(status='ok', outcome=outcome, event_id=event.text, server_time=ev.stamp_text(now))
        if admission is not None:
            result['request_sha256'] = admission['request_sha256']
        if outcome == 'committed':
            result.update(note_id=admission['note']['id'], committed_at=ev.stamp_text(terminal['settled_at_ms']),
                          retention_until=ev.stamp_text(terminal['retention_until_ms']))
        elif outcome == 'rejected':
            result.update(retention_until=ev.stamp_text(terminal['retention_until_ms']))
        if reason is not None:
            result['reason'] = reason
        return result

    def _disclosed(self, result, event, check):
        """The one place a result leaves ``admit`` or ``receipt``: authority is judged again, synchronously.

        Every await between the first authorization and the return (the route, the incarnation, the
        time, each stored record, the commit itself) can outlast a revocation, and the lifecycle lock
        does not serialize registry changes. What a result discloses (an outcome, a note id, a
        conflict, a recovery reason) comes from stored records the caller may no longer see, so the
        result is withheld, errors included, unless the supported profile still holds (an owner can
        become recovery-required during the reads, with the lane still serving) and the caller is
        still authorized as it is returned. An effect that already landed stays settled from
        evidence; only this caller stops learning about it. ``check`` is ``None`` before the first
        authorization: nothing stored was read yet.
        """
        if check is None:
            return result
        try:
            self._profile()
            check()
        except Exception as error:
            return self._fail(error, event)
        return result

    def _fail(self, error, event=None):
        """Map any failure to a closed result; nothing but a stable code and a fixed reason leaves."""
        from .store_effect_guard import MaintenanceRefusal
        if isinstance(error, MaintenanceRefusal):
            result = dict(status='error', code=str(error))
        elif isinstance(error, _Recovery):
            result = dict(status='ok', outcome='recovery_required', reason=error.reason)
            if event is not None:
                result['event_id'] = event.text
        elif isinstance(error, _Error):
            result = dict(status='error', code=error.code)
            if error.reason is not None:
                result['reason'] = error.reason
        elif isinstance(error, ev.ReceiptError):
            result = dict(status='error', code='invalid_request' if str(error) == 'invalid_request'
                          else 'receipt_unavailable')
        else:
            logger.warning('SHORT event receipt failed unexpectedly (%s)', type(error).__name__)
            result = dict(status='error', code='receipt_unavailable', reason='internal')
        try:
            result['server_time'] = ev.stamp_text(getattr(error, 'server_ms', None) or self._clock_ms())
        except Exception:
            pass
        return result


# --- Consumer guard and critical-namespace predicates ----------------------------------------------------------


async def deferred_receipted_notes(storage, space_id, notes):
    """Keys of receipted notes that no consumer may remove yet.

    A marked note is eligible only once its terminal record is durable and names exactly
    that key and body. A missing record triggers one evidence-only settlement attempt
    (the effect already landed, so settling is a fact, not a new write). Deferral never
    deletes; an unreadable, invalid or contradictory record keeps the note in SHORT, and so
    does the absence of a native runtime, where no receipt can exist.

    ``storage`` is accepted for symmetry with ``publication.deferred_notes`` and is
    deliberately not read: a consumer's facade budgets and freezes every key it reads, and
    one terminal read per receipted note would exhaust that budget on a large backlog.
    """
    from .auth_runtime import get_auth_runtime
    service = getattr(get_auth_runtime(), 'short_receipts', None)
    deferred = set()
    for note in notes:
        marker = ev.note_marker(note.get('content'))
        if marker is None:
            continue
        key, content = note['key'], note.get('content')
        if service is not None and await service.note_settled(space_id, marker, key, content):
            continue
        deferred.add(key)
    return deferred


def _names(raw, marker, key, content):
    """Whether terminal bytes ``raw`` are a committed outcome naming exactly this note."""
    try:
        terminal = ev.parse_terminal(raw, event_digest=marker['event_sha256'])
    except ev.ReceiptError:
        return False
    return (terminal['outcome'] == 'committed' and terminal['note']['key'] == key
            and terminal['note']['body_sha256'] == ev.body_digest(content))


async def holds_receipts(storage, prefix=''):
    """Whether critical receipt state exists under ``prefix`` (a space as ``"{space}/"`` or a backup).

    The time fence alone is not critical: an event record, or any unrecognized object, is.
    """
    from .auth_runtime import get_auth_runtime
    runtime = get_auth_runtime()
    service = getattr(runtime, 'short_receipts', None)
    if prefix.endswith('/') and SPACE_ID.fullmatch(prefix[:-1]) and getattr(runtime, 'authority', None) is not None:
        try:
            if runtime.state != 'ready' or service is None:
                return True
            space = prefix[:-1]
            from .store_effect_guard import space_incarnation
            inc = (await offload_read(getattr(runtime, 'authority', None), space_incarnation, runtime, space))
            now = service._clock_ms()
            tail = (await offload_read(runtime.authority, runtime.authority.read, None, lambda q: q.audit_tail()))
            if tail is not None and ev.milliseconds(tail['at_utc']) > now:
                return True
            since = ev.stamp_text(max(0, now - ev.MIN_RETENTION_MS))
            pending, recent = (await offload_read(runtime.authority, runtime.authority.read, None, lambda q: (
                q.audit_count(None, space, '1970-01-01T00:00:00.000000Z',
                              outcomes=('attempted', 'uncertain'), unsettled_only=True),
                q.audit_count(None, space, since, outcomes=('committed',), incarnation=inc))))
            if pending[0] or recent[0]:
                return True
        except Exception:
            return True  # Missing or contradictory evidence must not open the Mesh transition.
    root = prefix + ev.NAMESPACE_DIR + '/'
    rows = await storage.list_objects(root, max_keys=1000)
    return any(ev.blocks_restore(row['Key'][len(root):]) for row in rows)
