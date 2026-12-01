"""Installed Core READ rendez-vous; Graph remains a derived consumer.

Direct AUTH17 callers only read. Since #1281, Core's authenticated bridge may
also carry one bound managed caller for the Graph mutations Core admitted; each
durable Graph commit then runs under a Core commit ticket (``RemoteCommit``).
"""
import hashlib
import json
import re
from urllib.parse import urlsplit
from hivemind_identity.strict_json import MAX_BYTES
from hivemind_identity.values import canonical_uuid, IdentityValidationError

READ_TOOLS = frozenset({'memory_list','memory_stats', 'memory_embedding_status','memory_search','memory_query',
    'memory_get_context','memory_graph','document_list','document_get','backup_list','system_whoami',
    'ontology_get'})
OBSERVER_TOOLS = frozenset({'memory_list', 'memory_stats'})
PERSONAL_READ_TOOLS = READ_TOOLS | {'ingest_job_status', 'ingest_job_list'}
MAX_RESPONSE = 8 * 1024 * 1024
# #1758: the authority store has no Root. Core's authenticated store answer is the
# authority for a LONG read; its request still carries the digest field, which a
# store Core only shape-checks, so Graph sends the digest of nothing (no Root seen).
NO_ROOT_SHA256 = hashlib.sha256(b'').hexdigest()
STORE_ANSWER_KEYS = frozenset(('version', 'authority', 'deployment_id', 'store_version',
                               'identity', 'readable_space_ids', 'actions', 'auth_mode', 'auth_mode_epoch'))
STAMP = '%Y-%m-%dT%H:%M:%S.%fZ'
# #1777: the closed answers of the commit-ticket routes an authority store serves.
STORE_TICKET_KEYS = {'register': {'ticket_id', 'authority_epochs', 'issued_at_utc', 'deadline_at_utc'},
                     'check': {'decision', 'reason', 'auth_mode', 'auth_mode_epoch'}, 'report': {'status'}}
STORE_TICKET_KEYS['session-register'] = STORE_TICKET_KEYS['register']
STORE_TICKET_KEYS['session-authorize'] = {'decision', 'memory_ids', 'job_access'}
STORE_TICKET_KEYS['backup-authorize'] = {'decision', 'memory_ids', 'auth_mode', 'auth_mode_epoch'}
STORE_TICKET_KEYS['backup-restore-authorize'] = STORE_TICKET_KEYS['backup-authorize']
STORE_TICKET_KEYS['long-observer-authorize'] = STORE_TICKET_KEYS['backup-authorize']
STORE_TICKET_KEYS['capture-register'] = STORE_TICKET_KEYS['register']
STORE_TICKET_KEYS['capture-authorize'] = {'decision', 'memory_ids', 'job_access', 'documents', 'creations'}
STORE_DENIALS = ('control_authority', 'control_state', 'control_ticket')
STORE_IDENTITY_KEYS = frozenset(('mode', 'credential_id', 'token_hash', 'agent_id',
                                 'association_revision', 'capability_id'))
STORE_ACTIONS = frozenset(('read', 'write', 'manage'))
# What a ledger Core answers (403) to a digest it does not hold, and also to any other
# RuntimeRefusal, a bad bearer included. The ledger startup that follows proves or refuses.
LEDGER_REFUSAL = {'error': 'auth_runtime_authority'}
MAX_INT64 = 2 ** 63 - 1
# #1281: the only mutations Core's bridge may carry for a managed caller.
BRIDGE_TOOLS = frozenset({'memory_ingest','memory_ingest_batch_async','ingest_job_cancel',
                          'memory_reindex','memory_ontology_set','document_delete','document_list','memory_list'})
BRIDGE_HEADER = b'x-hivemind-auth17-caller'
BRIDGE_FIELDS = {'agent_id','credential_id','association_revision','space_id','memory_id','level','ingest'}
# #1422: Core's read-only bridge for a converted legacy credential or the
# bootstrap key. Core re-checks that exact identity's v2 rights on every proof.
LEGACY_HEADER = b'x-hivemind-auth17-legacy-caller'
LEGACY_FIELDS = {'mode','credential_id','token_hash','agent_id','association_revision','capability_id',
                 'space_id','memory_id'}
# Hivemind #1592: Core's read-only bridge for one signed-in browser session.
# Core re-checks that session's current read right on every proof.
SESSION_HEADER = b'x-hivemind-auth17-session-caller'
SESSION_FIELDS = {'session_id','user_id','binding_id','space_id','memory_id'}


class TicketDenied(RuntimeError):
    """Core refused or could not grant the commit ticket: nothing was committed."""
    def __init__(self, reason='auth17_ticket_denied'):
        super().__init__(reason)


def legacy_caller(raw):
    """Closed legacy/bootstrap caller binding; Core validates the identity itself."""
    try:
        value = json.loads(raw.decode('utf8')) if type(raw) is bytes and len(raw) <= 2048 else None
        if (type(value) is not dict or set(value) != LEGACY_FIELDS or value['mode'] not in ('legacy', 'bootstrap')
                or any(type(value[k]) is not str or not 1 <= len(value[k]) <= 128 for k in ('space_id', 'memory_id'))
                or any(value[k] is not None and (type(value[k]) is not str or not 1 <= len(value[k]) <= 128)
                       for k in ('credential_id', 'token_hash', 'agent_id', 'capability_id'))
                or not (value['association_revision'] is None or type(value['association_revision']) is int)):
            raise ValueError
        return value
    except (ValueError, UnicodeError, AttributeError):
        raise NativeReadRefusal() from None


def session_caller(raw):
    """Closed browser-session caller binding; Core validates the session itself."""
    try:
        value = json.loads(raw.decode('utf8')) if type(raw) is bytes and len(raw) <= 2048 else None
        from .session_writer import FIELDS, validate
        if type(value) is not dict or set(value) not in (SESSION_FIELDS, SESSION_FIELDS | FIELDS):
            raise ValueError
        if 'operation' in value:
            validate(value)
        for key in ('session_id', 'user_id'):
            canonical_uuid(value[key])
        if value['binding_id'] is not None:
            canonical_uuid(value['binding_id'])
        if any(type(value[k]) is not str or not 1 <= len(value[k]) <= 128 for k in ('space_id', 'memory_id')):
            raise ValueError
        return value
    except Exception:
        raise NativeReadRefusal() from None


def bridge_caller(raw):
    """Closed caller binding Core's bridge sends with a managed Graph mutation."""
    from hivemind_identity._directory_validation import integer
    try:
        value = json.loads(raw.decode('utf8')) if type(raw) is bytes and len(raw) <= 2048 else None
        if isinstance(value, dict) and value.get('kind') == 'mid_capture':
            from .capture_writer import validate_reference
            return validate_reference(value)
        if isinstance(value, dict) and value.get('kind') == 'long_observer':
            if (set(value) != {'kind', 'proof'} or type(value['proof']) is not str
                    or not re.fullmatch(r'[0-9a-f]{64}', value['proof'])):
                raise ValueError
            return value
        if type(value) is not dict or set(value) - {'publication'} != BRIDGE_FIELDS:
            raise ValueError
        if 'publication' in value:
            # #715: an opaque publication reference Core binds to this caller;
            # every commit ticket of the work echoes it so Core re-derives the
            # publication's parties at each LONG commit.
            publication = value['publication']
            if (type(publication) is not dict or set(publication) != {'id', 'revision'}
                    or value['level'] != 'write' or value['ingest'] is not True):
                raise ValueError
            canonical_uuid(publication['id'])
            integer(publication['revision'], 1)
        canonical_uuid(value['agent_id'])
        canonical_uuid(value['credential_id'])
        integer(value['association_revision'], 0)
        for key in ('space_id', 'memory_id'):
            if type(value[key]) is not str or not 1 <= len(value[key]) <= 128:
                raise ValueError
        if value['level'] not in ('read', 'write', 'manage') or type(value['ingest']) is not bool:
            raise ValueError
        return value
    except Exception:
        raise NativeReadRefusal() from None


class NativeReadRefusal(RuntimeError):
    def __init__(self):
        super().__init__('auth17_read_refused')


class _CoreRefused(RuntimeError):
    """Core answered a store check with a refusal: final, never retried."""


class _WindowChanged(RuntimeError):
    """#1777: Core's store answer left the pinned mode/epoch: refused until restart."""


def _store_ticket(route, value):
    """#1777: a store ticket answer with exactly its closed fields, else ``TicketDenied``."""
    from datetime import datetime
    try:
        if set(value) != STORE_TICKET_KEYS[route]:
            raise ValueError
        if route in ('register', 'session-register', 'capture-register'):
            _store_uuid(value['ticket_id'])
            issued, deadline = (datetime.strptime(value[k], STAMP) for k in ('issued_at_utc', 'deadline_at_utc'))
            if value['authority_epochs'] != [] or not issued <= deadline:
                raise ValueError
        elif route == 'capture-authorize':
            if (value['decision'] != 'allowed' or type(value['memory_ids']) is not list
                    or len(value['memory_ids']) != 2 or value['job_access'] != 'own'
                    or type(value['documents']) is not list or not value['documents']
                    or type(value['creations']) is not dict
                    or set(value['creations']) != set(value['memory_ids'])):
                raise ValueError
            for memory in value['memory_ids']:
                _store_text(memory, 128)
        elif route == 'long-observer-authorize':
            memories = value['memory_ids']
            if (value['decision'] != 'allowed' or value['auth_mode'] != 'on'
                    or type(memories) is not list or not 1 <= len(memories) <= 25):
                raise ValueError
            for memory in memories:
                _store_text(memory, 64)
            if memories != sorted(set(memories)):
                raise ValueError
            _store_int(value['auth_mode_epoch'])
        elif route in ('session-authorize', 'backup-authorize', 'backup-restore-authorize'):
            if (value['decision'] != 'allowed' or type(value['memory_ids']) is not list
                    or len(value['memory_ids']) != 1):
                raise ValueError
            _store_text(value['memory_ids'][0], 128)
            if route == 'session-authorize':
                if value['job_access'] not in ('own', 'manage'):
                    raise ValueError
            else:
                if value['auth_mode'] not in ('on', 'off'):
                    raise ValueError
                _store_int(value['auth_mode_epoch'])
        elif route == 'check':
            if (value['decision'], value['reason']) != ('allowed', None) and (
                    value['decision'] != 'denied' or value['reason'] not in STORE_DENIALS):
                raise ValueError
            if value['auth_mode'] not in ('on', 'off'):
                raise ValueError
            _store_int(value['auth_mode_epoch'])
        elif value['status'] not in ('settled', 'conflict'):
            raise ValueError
    except (ValueError, TypeError, KeyError):
        raise TicketDenied('auth17_ticket_unavailable') from None
    return value


def _store_json(data):
    """Strict decoding of a store answer: UTF-8 and no duplicate key.

    Floats and NaN need no hook: every number the answer may carry is checked to be an int.
    """
    def pairs(items):
        value = dict(items)
        if len(value) != len(items):
            raise ValueError
        return value
    try:
        return json.loads(data.decode('utf8'), object_pairs_hook=pairs)
    except RecursionError:
        raise ValueError from None


def _store_text(value, maximum):
    if type(value) is not str or not 1 <= len(value.encode()) <= maximum:
        raise ValueError
    return value


def _store_int(value):
    if type(value) is not int or not 0 <= value <= MAX_INT64:
        raise ValueError
    return value


def _store_uuid(value):
    import uuid
    # The store does not constrain the UUID variant, so Graph must not be stricter than it.
    if type(value) is not str or str(uuid.UUID(value)) != value:
        raise ValueError
    return value


def configured(settings):
    return any(getattr(settings,k,None) for k in ('hivemind_auth_core_url',
        'hivemind_auth_deployment_id','hivemind_auth_transport_token'))


class AuthModeRefused(RuntimeError):
    """#2776: fixed operator text; never carries a configured value."""


AUTH_UNBOUND = (
    'Graph Memory has no Core authority binding: neither HIVEMIND_AUTH_ENV_FILE nor '
    'HIVEMIND_AUTH_CORE_URL, HIVEMIND_AUTH_DEPLOYMENT_ID and HIVEMIND_AUTH_TRANSPORT_TOKEN are set. '
    'Start Graph with the Compose overlay of the deployment (docker-compose.auth17.yml, or '
    'docker-compose.local.yml for the local profile), which mounts the installer-written '
    'graph.env. Graph does not fall back to 1.6 authentication; see docs/SECURITY.md.')
AUTH_CONFLICT = ('GRAPH_AUTH_MODE=legacy conflicts with a configured Core authority binding '
                 '(HIVEMIND_AUTH_*): remove GRAPH_AUTH_MODE to use the binding.')
AUTH_UNKNOWN = 'GRAPH_AUTH_MODE must be exactly native or legacy'


def auth_mode(settings):
    """#2776: the declared mode, checked against the binding; a missing binding selects nothing.

    ``native`` (default) with a binding, or ``legacy`` without one. Every other
    combination refuses: an unbound Graph, an ambiguous one, an unknown value.
    """
    declared, bound = getattr(settings, 'graph_auth_mode', 'native'), configured(settings)
    if declared == 'native':
        if bound:
            return 'native'
        raise AuthModeRefused(AUTH_UNBOUND)
    if declared == 'legacy':
        if not bound:
            return 'legacy'
        raise AuthModeRefused(AUTH_CONFLICT)
    raise AuthModeRefused(AUTH_UNKNOWN)


def _core_http_limits():
    import httpx
    # Bundled Core Uvicorn closes idle sockets at 5s. Expire before that
    # boundary without changing HTTPX's existing total/idle connection caps.
    return httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=4.0)


class NativeCoreReader:
    def __init__(self, settings, *, validator=None, client=None):
        from .s3_token_validator import S3TokenValidator
        self.settings, self.validator, self.client = settings, validator or S3TokenValidator(), client
        self.native, self.started = configured(settings), False
        # #1433: with the local backend Core authority comes only from Core's
        # machine listener, observed on demand (never at startup, never cached).
        from .core_authority import selected
        self.local = selected(settings)
        self.local_epoch = None
        self.mode_context = None
        self._reads, self._checks = set(), set()
        # #1758: pinned by start() from Core's own answer, never from the Root. In store
        # mode Core answers every check; ``_store_version`` is the highest version accepted.
        self.store, self._store_version = False, None
        # #1777: a store answer outside the pinned window latches every later call closed.
        self._window_changed, self._machine = False, None
        self._close_task = None
        import uuid
        # #1281: this Graph process's worker identity in Core commit tickets; a
        # restart is a new worker, so its unreported tickets need explicit resolution.
        self.worker_instance_id = str(uuid.uuid4())

    async def raw(self, *, allow_absent=False):
        if self.local:
            # #1433: Core-local authority is never read from a bucket; callers
            # use observe(), which authenticates and binds the copy.
            raise NativeReadRefusal()
        reader = self.validator._read_tokens_json or self.validator._read_tokens_json_from_s3
        if self.validator._read_tokens_json is not None:
            text = await reader()
        else:
            import asyncio
            task = asyncio.create_task(asyncio.to_thread(lambda: asyncio.run(reader())))
            self._reads.add(task)
            task.add_done_callback(lambda t: self._reads.discard(t))
            task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            text = await asyncio.shield(task)
        if text is None and allow_absent:
            return None
        if type(text) is not str:
            raise NativeReadRefusal()
        data = text.encode('utf8')
        if self.native and len(data) > MAX_BYTES:
            raise NativeReadRefusal()
        return data

    async def start(self):
        if self.started or self._close_task is not None:
            raise NativeReadRefusal()
        auth_mode(self.settings)  # #2776: refuses before any Core or storage read
        try:
            if self.local:
                # Readiness never waits for Core: Core starts after a healthy
                # Graph, and the first machine call pins the serving window.
                # Only the machine origin is checked here, before serving.
                url = urlsplit(self.settings.hivemind_core_internal_url or '')
                if (url.scheme not in ('http', 'https') or not url.hostname or url.port is None
                        or url.username or url.password or url.path or url.query or url.fragment):
                    raise ValueError
                if self.native:
                    s = self.settings
                    canonical_uuid(s.hivemind_auth_deployment_id)
                    url = urlsplit(s.hivemind_auth_core_url)
                    if (url.scheme not in ('http','https') or not url.hostname or url.username or url.password
                            or url.query or url.fragment or url.path or not s.hivemind_auth_transport_token):
                        raise ValueError
                    if self.client is None:
                        import httpx
                        self.client = httpx.AsyncClient(base_url=s.hivemind_auth_core_url, trust_env=False,
                                                       follow_redirects=False, timeout=10, limits=_core_http_limits())
                self.started = True
                return
            if self.native:
                s = self.settings
                canonical_uuid(s.hivemind_auth_deployment_id)
                url = urlsplit(s.hivemind_auth_core_url)
                if (url.scheme not in ('http','https') or not url.hostname or url.username or url.password
                        or url.query or url.fragment or url.path or not s.hivemind_auth_transport_token):
                    raise ValueError
                if self.client is None:
                    import httpx
                    self.client = httpx.AsyncClient(base_url=s.hivemind_auth_core_url,trust_env=False,
                                                   follow_redirects=False,timeout=10,limits=_core_http_limits())
                # #1758 (pilot f0c854c8): Core's authenticated answer selects the mode, never
                # the Root, which an imported deployment keeps. Store mode reads no Root.
                # #1777: a store answer pins the mode and epoch; the S3 mode record is never read.
                # #1731: Core has no other authority, so any other answer refuses startup.
                if not await self._probe_store():
                    raise ValueError
                self.store = True
            else:
                await self._admit_job_mode()
            if self._close_task is not None:
                # close() began while startup awaited Core or storage: never revive the reader.
                raise ValueError
            self.started = True
            if not self.native:  # a native reader's store probe was its startup check
                await self.legacy_ready()
        except Exception:
            await self.close()
            raise NativeReadRefusal() from None

    async def close(self):
        import asyncio
        if self._close_task is None:
            self.started = False
            self._close_task = asyncio.create_task(self._close_owned())
            self._close_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return await asyncio.shield(self._close_task)

    async def _close_owned(self):
        import asyncio
        from .core_authority import AuthorityUnavailable
        failed = False
        drained = set()
        while True:
            tasks = (self._checks | self._reads) - drained
            if not tasks:
                break
            for task in tasks:
                try:
                    await asyncio.shield(task)
                except (NativeReadRefusal, AuthorityUnavailable):
                    pass  # Ordinary READ denial never establishes a mutation.
                except Exception:
                    failed = True
                drained.add(task)
        for name in ('client', '_machine'):
            try:
                if getattr(self, name) is not None:
                    await getattr(self, name).aclose()
            except Exception:
                failed = True
            finally:
                setattr(self, name, None)
        if failed:
            raise NativeReadRefusal()

    async def legacy_ready(self):
        import asyncio
        if not self.started or self.native or len(self._checks) >= 2000:
            raise NativeReadRefusal()
        async def read():
            try:
                data = await self.raw(allow_absent=True)
                if data is not None:
                    # Preserve the legacy JSON/size semantics while binding the
                    # version check to this one exact observation, not a reread.
                    from .s3_token_validator import S3TokenValidator
                    async def captured():
                        return data.decode('utf8')
                    if await S3TokenValidator(read_tokens_json=captured)._load_store() is None:
                        raise ValueError
                if not self.started:
                    raise ValueError
            except Exception:
                raise NativeReadRefusal() from None
        task = asyncio.create_task(read())
        self._checks.add(task)
        task.add_done_callback(lambda t: self._checks.discard(t))
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return await asyncio.shield(task)

    async def bridge(self, transport, header):
        """#1281: admit Core's bridge carrying one bound managed caller.

        The bearer must be a Core internal transport: Core proves it by
        answering the READ rendez-vous authenticated with that bearer (no
        caller). The binding names the caller and target Core already admitted;
        every durable commit still needs a Core ticket for that caller.
        """
        if self.local_epoch is not None:
            raise NativeReadRefusal()
        caller = bridge_caller(header)
        if type(transport) is not str or not 1 <= len(transport.encode()) <= 4096:
            raise NativeReadRefusal()
        if caller.get('kind') == 'long_observer':
            await self._prove_transport_with_ticket(transport)
            if not self.store or self.local_epoch is not None:
                raise NativeReadRefusal()
            try:
                proof = await self.ticket('long-observer-authorize', {'proof': caller['proof']})
            except TicketDenied:
                raise NativeReadRefusal() from None
            if not self.started:
                raise NativeReadRefusal()
            return dict(type='auth17-long-observer', client_name='long-observer',
                        permissions=['read'], memory_ids=proof['memory_ids'])
        if caller.get('kind') == 'mid_capture':
            await self._prove_transport_with_ticket(transport)
            try:
                proof = await self.ticket('capture-authorize', caller)
            except TicketDenied:
                raise NativeReadRefusal() from None
            return dict(type='auth17-bridge', client_name='capture:' + caller['capture_sha256'],
                        permissions=['read', 'write'], memory_ids=proof['memory_ids'],
                        caller=dict(caller, level='write'), capture=proof, job_access='own')
        await self.check(None, _startup=True, transport=transport)
        if self.local_epoch is not None:
            raise NativeReadRefusal()  # A local window pins at its first observation.
        if caller['level'] == 'read':
            try:
                result = await self.ticket('personal-read', {k: caller[k] for k in (
                    'agent_id', 'credential_id', 'association_revision', 'space_id', 'memory_id')})
            except TicketDenied:
                raise NativeReadRefusal() from None
            memories = result.get('memory_ids')
            if (result.get('decision') != 'allowed' or type(memories) is not list or not 1 <= len(memories) <= 2
                    or caller['memory_id'] not in memories
                    or any(type(m) is not str or not 1 <= len(m) <= 128 for m in memories)):
                raise NativeReadRefusal()
        permissions = ['read'] + ([] if caller['level'] == 'read' else ['write']) + (['manage'] if caller['level'] == 'manage' else [])
        auth = dict(type='auth17-bridge', client_name=caller['agent_id'], permissions=permissions,
                    memory_ids=[caller['memory_id']], caller=caller)
        if caller['level'] == 'read':
            auth.update(memory_ids=list(memories))
        return auth

    async def legacy_bridge(self, transport, header):
        """#1422: admit Core's read-only bridge for one legacy or bootstrap caller.

        Like ``bridge``, the bearer must prove Core's internal transport. Core then
        re-derives that caller's exact v2 rights on the current registry and must
        allow ``read`` of this space and its bound memory; no write is ever admitted.
        """
        if self.local_epoch is not None:
            raise NativeReadRefusal()
        caller = legacy_caller(header)
        if type(transport) is not str or not 1 <= len(transport.encode()) <= 4096:
            raise NativeReadRefusal()
        await self._prove_transport_with_ticket(transport)
        try:
            result = await self.ticket('legacy-read', caller)
        except TicketDenied:
            raise NativeReadRefusal() from None
        if result.get('decision') != 'allowed':
            raise NativeReadRefusal()
        return dict(type='auth17-legacy-bridge', client_name=caller['credential_id'] or 'bootstrap',
                    permissions=['read'], memory_ids=[caller['memory_id']], caller=caller)

    async def session_bridge(self, transport, header):
        """Hivemind #1592: admit Core's read-only bridge for one browser session.

        As for ``legacy_bridge``, the bearer must prove Core's internal transport;
        Core then re-checks the session's current read right on this space and its
        bound memory. No write is ever admitted.
        """
        if self.local_epoch is not None:
            raise NativeReadRefusal()
        caller = session_caller(header)
        if type(transport) is not str or not 1 <= len(transport.encode()) <= 4096:
            raise NativeReadRefusal()
        await self._prove_transport_with_ticket(transport)
        writing = 'operation' in caller
        try:
            result = await self.ticket('session-authorize' if writing else 'session-read', caller)
        except TicketDenied:
            raise NativeReadRefusal() from None
        # Core names the memories this session may read for the space: its own
        # LONG memory and, when pinned and verified, the space's MID archive.
        memories = result.get('memory_ids')
        if (result.get('decision') != 'allowed' or type(memories) is not list or not 1 <= len(memories) <= 2
                or caller['memory_id'] not in memories
                or any(type(m) is not str or not 1 <= len(m) <= 128 for m in memories)):
            raise NativeReadRefusal()
        if writing and memories != [caller['memory_id']]:
            raise NativeReadRefusal()
        permissions = ['read']
        if writing and caller['level'] != 'read':
            permissions += ['write'] + (['manage'] if caller['level'] == 'manage' else [])
        return dict(type='auth17-session-bridge', client_name=caller['user_id'],
                    permissions=permissions, memory_ids=list(memories), caller=caller,
                    job_access=result.get('job_access', 'own'))

    async def _prove_transport_with_ticket(self, transport):
        """Prove a bridge bearer is Core's transport when a Core ticket follows.

        #1704: the ticket call is authenticated by Core with this Graph's own
        transport token on a current Root observation. When the bearer is that
        exact token, the ticket answer is the proof; any other bearer is still
        proven by the READ rendez-vous first. Callers must make the ticket call
        and refuse on its failure. A local reader always keeps the rendez-vous:
        its first Core observation pins the serving window and opens its client.
        """
        import hmac
        configured = self.settings.hivemind_auth_transport_token
        if (not self.local and type(configured) is str and configured
                and hmac.compare_digest(transport.encode(), configured.encode())):
            return
        await self.check(None, _startup=True, transport=transport)

    async def close_session(self, transport, bridged, legacy, session):
        """#1704: admit Core's DELETE of one MCP session on proof of its transport.

        Terminating a session reads and writes no memory, so no caller proof
        (and no Core ticket) is spent on it. The carried binding must still be
        well formed, and the returned identity can reach no memory.
        """
        if self.local_epoch is not None:
            raise NativeReadRefusal()
        if bridged is not None:
            bridge_caller(bridged)
        elif legacy is not None:
            legacy_caller(legacy)
        else:
            session_caller(session)
        if type(transport) is not str or not 1 <= len(transport.encode()) <= 4096:
            raise NativeReadRefusal()
        await self.check(None, _startup=True, transport=transport)
        return dict(type='auth17-session-close', client_name='auth17-session-close', permissions=[], memory_ids=[])

    async def ticket(self, route, body):
        """One call to Core's remote-ticket protocol (#1280) with this Graph's transport."""
        # A latched window still lets a report settle what was registered (fenced: nothing committed).
        if (not self.started or not self.native or (self._window_changed and route != 'report')
                or route not in ('register', 'personal-register', 'personal-read', 'legacy-read', 'session-read',
                                 'session-authorize', 'session-register', 'capture-authorize',
                                 'capture-register', 'backup-authorize', 'backup-restore-authorize',
                                 'long-observer-authorize', 'check', 'report')):
            raise TicketDenied('auth17_ticket_unavailable')
        payload = dict(version=1, deployment_id=self.settings.hivemind_auth_deployment_id, **body)
        headers = {'Authorization': 'Bearer ' + self.settings.hivemind_auth_transport_token}
        client = self.client
        if self.local and self.local_epoch is not None and route in ('backup-authorize', 'backup-restore-authorize'):
            # #2914: under ``off`` Core serves the complete-archive proofs only on its
            # machine socket, the one it already serves ``check`` on; its ingress never does.
            if self._machine is None:
                import httpx
                self._machine = httpx.AsyncClient(base_url=self.settings.hivemind_core_internal_url,
                                                  trust_env=False, follow_redirects=False, timeout=10,
                                                  limits=_core_http_limits())
            client = self._machine
        from hivemind_inference.selective_maintenance import CURRENT, PARENT_HEADER
        parent = CURRENT.get()
        if parent is not None and not parent.closed:
            headers[PARENT_HEADER] = parent.identifier
        try:
            response = await client.post('/_internal/auth17/tickets/' + route, json=payload, headers=headers)
            ceiling = MAX_RESPONSE if route == 'capture-authorize' else 65536
            value = response.json() if len(response.content) <= ceiling else None
        except Exception:
            raise TicketDenied('auth17_ticket_unavailable') from None
        if response.status_code != 200 or type(value) is not dict:
            raise TicketDenied('auth17_ticket_denied' if response.status_code in (400, 403) else 'auth17_ticket_unavailable')
        if not self.store or route not in STORE_TICKET_KEYS:
            return value
        _store_ticket(route, value)
        if route in ('check', 'backup-authorize', 'backup-restore-authorize', 'long-observer-authorize'):
            # #1777: Core's decision names its window; a commit outside the pinned one is refused.
            try:
                self._pin((value['auth_mode'], value['auth_mode_epoch']))
            except _WindowChanged:
                raise TicketDenied('mode_changed') from None
        return value

    async def check(self, bearer, *, _startup=False, transport=None):
        import asyncio
        if not self.started or len(self._checks) >= 2000:
            raise NativeReadRefusal()
        task = asyncio.create_task(self._check(bearer, _startup=_startup, transport=transport))
        self._checks.add(task)
        task.add_done_callback(lambda t: self._checks.discard(t))
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return await asyncio.shield(task)

    async def _check_store(self, bearer, *, _startup, transport):
        """#1758: one check against the authority store, with no Root anywhere.

        Core's authenticated answer is the authority. Graph still refuses an answer
        that is malformed, for another deployment, bound to another bearer, internally
        inconsistent or older than one it already accepted. Such a 200 gets exactly one
        retry; a Core refusal is final, so a denied caller costs a single request.
        """
        try:
            if (not self.started or not self.native or self._window_changed or (_startup and bearer is not None)
                    or (not _startup and (type(bearer) is not str or not 1 <= len(bearer.encode()) <= 4096))):
                raise ValueError
            # #1777: under off nobody is a caller. Core proves the presented machine bearer as
            # its transport and Graph accepts only a caller-less answer in the pinned window.
            machine = not _startup and self.mode_context[0] == 'off'
            caller, proof = (None, bearer) if machine else (bearer, transport)
            for attempt in (1, 2):
                try:
                    status, body = await self._store_post(caller, proof)
                    if status != 200:
                        raise _CoreRefused
                    result = self._store_answer(body, caller)
                except ValueError:
                    if attempt == 2:
                        raise
                    continue
                if not self.started:
                    raise ValueError
                if machine:
                    return dict(type='local-internal', client_name='internal-long', permissions=['read', 'write'],
                                memory_ids=[], mode_epoch=self.mode_context[1])
                return result
        except Exception:
            raise NativeReadRefusal() from None

    async def store_window(self):
        """#1777: Core's current store answer, as the pinned ``(mode, epoch)`` while it holds."""
        from .core_authority import AuthorityUnavailable
        try:
            await self.check(None, _startup=True)
        except NativeReadRefusal:
            raise AuthorityUnavailable('mode_changed' if self._window_changed else 'authority_unavailable') from None
        return self.mode_context

    async def _store_post(self, bearer, transport):
        """One bounded POST of the check, caller-less when ``bearer`` is None: (status, body).

        A refusal's body (the ledger's fixed 403 is tiny) is read up to 4 KiB; a larger one
        is still a refusal, never an answer to retry.
        """
        headers = {'Authorization': 'Bearer ' + (transport or self.settings.hivemind_auth_transport_token)}
        payload = dict(version=1, deployment_id=self.settings.hivemind_auth_deployment_id,
                       snapshot_sha256=NO_ROOT_SHA256, caller_bearer=bearer)
        client = self.client
        if self.local:
            # #1777: the local profile asks Core's machine socket, the one route it shares in both modes.
            if self._machine is None:
                import httpx
                self._machine = httpx.AsyncClient(base_url=self.settings.hivemind_core_internal_url,
                                                  trust_env=False, follow_redirects=False, timeout=10,
                                                  limits=_core_http_limits())
            client = self._machine
        async with client.stream('POST', '/_internal/auth17/check', json=payload, headers=headers) as response:
            status = response.status_code
            limit = MAX_RESPONSE if status == 200 else 4096
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=65536):
                body.extend(chunk)
                if len(body) > limit:
                    raise ValueError if status == 200 else _CoreRefused
            return status, bytes(body)

    async def _probe_store(self):
        """#1758: does Core answer from the authority store? Core's reply selects the mode.

        The probe is the caller-less check with the internal bearer and no Root digest.
        200 with a valid store answer: store. Anything else (the fixed 403 refusal, a
        transport error, any other status, body or shape) is not a store answer and the
        caller refuses with no Root read (#1731: there is no other authority to fall back to).
        """
        import asyncio
        task = asyncio.create_task(self._probe())
        self._checks.add(task)
        task.add_done_callback(lambda t: self._checks.discard(t))
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return await asyncio.shield(task)

    async def _probe(self):
        import httpx
        try:
            for attempt in (1, 2):
                try:
                    status, body = await self._store_post(None, None)
                    if status == 403 and _store_json(body) == LEDGER_REFUSAL:
                        return False
                    if status != 200:
                        raise _CoreRefused
                    self._store_answer(body, None)
                    return True
                except ValueError:
                    if attempt == 2:
                        raise
                except httpx.TransportError:
                    return False
        except Exception:
            raise NativeReadRefusal() from None

    def _store_answer(self, data, bearer):
        """Validate one store answer against itself and the bearer Graph sent; no Root is read."""
        value = _store_json(data)
        if type(value) is not dict or set(value) - {'personal_memory_ids'} != STORE_ANSWER_KEYS:
            raise ValueError
        if (type(value['version']) is not int or value['version'] != 1 or value['authority'] != 'store'
                or value['deployment_id'] != self.settings.hivemind_auth_deployment_id):
            raise ValueError
        version = _store_int(value['store_version'])
        if self._store_version is not None and version < self._store_version:
            raise ValueError  # stale: Core never moves the store backwards
        window = (value['auth_mode'], _store_int(value['auth_mode_epoch']))
        if window[0] not in ('on', 'off'):
            raise ValueError
        identity, ids, actions = value['identity'], value['readable_space_ids'], value['actions']
        if bearer is None:
            if identity is not None or ids != [] or actions != {} or 'personal_memory_ids' in value:
                raise ValueError
            self._pin(window)
            self._store_version = version
            return None
        if (type(identity) is not dict or set(identity) != STORE_IDENTITY_KEYS or identity['mode'] != 'managed'
                or identity['capability_id'] is not None
                or identity['token_hash'] != 'sha256:' + hashlib.sha256(bearer.encode()).hexdigest()):
            raise ValueError
        _store_uuid(identity['agent_id'])
        _store_uuid(identity['credential_id'])
        _store_int(identity['association_revision'])
        if type(ids) is not list or len(ids) > 2000:
            raise ValueError
        for identifier in ids:
            _store_text(identifier, 128)
        if len(set(ids)) != len(ids) or type(actions) is not dict or set(actions) != set(ids):
            raise ValueError
        for granted in actions.values():
            # Core lists only spaces the caller may read, with sorted, distinct actions.
            if (type(granted) is not list or any(type(a) is not str or a not in STORE_ACTIONS for a in granted)
                    or 'read' not in granted or granted != sorted(set(granted))):
                raise ValueError
        personal = value.get('personal_memory_ids', {})
        if (type(personal) is not dict or not set(personal) <= set(ids)
                or any(type(v) is not str or not 1 <= len(v) <= 64 for v in personal.values())):
            raise ValueError
        self._pin(window)
        self._store_version = version
        return dict(type='auth17', client_name=identity['agent_id'], permissions=['read'],
                    memory_ids=[personal.get(identifier, identifier) for identifier in ids],
                    token_hash=identity['token_hash'], identity=identity)

    def _pin(self, window):
        """#1777: the first valid store answer pins this process's window; any other one latches."""
        if self.mode_context is None and not self._window_changed:
            self.mode_context = window
            self.local_epoch = window[1] if window[0] == 'off' else None
        elif self.mode_context != window or self._window_changed:
            self._window_changed = True
            raise _WindowChanged

    async def _check(self, bearer, *, _startup=False, transport=None):
        if self.store:
            return await self._check_store(bearer, _startup=_startup, transport=transport)
        try:
            if (not self.started or not self.native or (_startup and bearer is not None)
                    or (not _startup and (type(bearer) is not str or not 1 <= len(bearer.encode()) <= 4096))):
                raise ValueError
            if self.local:
                from .core_authority import AuthorityUnavailable
                try:
                    await self.observe('authority',
                        bearer=transport or self.settings.hivemind_auth_transport_token)
                except AuthorityUnavailable:
                    # #1777: a store Core refuses Root observations; its store answer then pins
                    # the window (Graph first: an absent Core pins nothing and caches nothing).
                    if not self.native or self.mode_context is not None or not await self._probe():
                        raise
                    self.store = True
                    return await self._check_store(bearer, _startup=_startup, transport=transport)
            # #1731: a Root answer can only come from a non-store Core, which no longer
            # exists; without the registry parser it is never validated, only refused.
            raise ValueError
        except Exception:
            raise NativeReadRefusal() from None

    async def observe(self, scope, bearer=None):
        """#1433: one owned Core observation; the first one pins this serving window.

        A later observation of another mode/epoch refuses: transitions need a
        stopped deployment, so this process never straddles two windows.
        """
        import asyncio
        from . import core_authority
        if not self.started or not self.local or self.store or len(self._reads) >= 2000:
            raise core_authority.AuthorityUnavailable()  # #1777: a store window is never observed
        if bearer is None and self.native:
            bearer = self.settings.hivemind_auth_transport_token
        task = asyncio.create_task(asyncio.to_thread(core_authority.observe, scope,
                                                     bearer=bearer, settings=self.settings))
        self._reads.add(task)
        task.add_done_callback(lambda t: self._reads.discard(t))
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        observation = await asyncio.shield(task)
        if not self.started:
            raise core_authority.AuthorityUnavailable()
        if self.mode_context is None:
            self.mode_context = observation.context
            self.local_epoch = observation.context[1] if observation.context[0] == 'off' else None
        elif self.mode_context != observation.context:
            raise core_authority.AuthorityUnavailable('mode_changed')
        return observation

    async def _mode_bundle(self):
        """Owned bounded reads; shutdown drains them just like native root reads."""
        import asyncio
        from .local_mode_gate import read_transport_bundle
        task = asyncio.create_task(asyncio.to_thread(read_transport_bundle))
        self._reads.add(task)
        task.add_done_callback(lambda t: self._reads.discard(t))
        task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return await asyncio.shield(task)

    async def _admit_job_mode(self):
        """Pin this serving window; a legitimate transition stops/drains it."""
        from hivemind_identity.local_mode_values import parse_mode_record, record_mode
        bundle = await self._mode_bundle()
        self.mode_context = record_mode(None if bundle is None else parse_mode_record(bundle['record']))


_reader = None


def get_native_reader():
    return _reader


async def start_native_reader():
    global _reader
    from ..config import get_settings
    if _reader is not None:
        raise NativeReadRefusal()
    _reader = NativeCoreReader(get_settings())
    await _reader.start()


async def close_native_reader():
    global _reader
    if _reader is not None:
        await _reader.close()
        _reader = None


class RemoteCommit:
    """#1281: one Core commit ticket around exactly one durable Graph commit.

    ``open`` registers and checks the ticket for the bound caller immediately
    before the commit and raises ``TicketDenied`` (after fencing a registered
    ticket) when Core refuses. The caller then commits and calls ``settled``,
    or ``fenced`` when the commit definitely did not happen. An ambiguous
    commit is never reported: the ticket stays pending, Core keeps the
    reduction waiting and new work denied until an explicit resolution.
    """

    def __init__(self, caller, actions, *, personal=False):
        import uuid
        self.caller, self.actions, self.personal = caller, tuple(actions), personal
        self.archive_target = ({'archive_memory_id': caller['memory_id']}
                               if caller.get('operation') in ('long_archive_reindex', 'long_archive_ontology_set', 'operator_archive_rebuild') else {})
        self.reader = get_native_reader()
        self.worker = None if self.reader is None else dict(kind='graph',
            worker_instance_id=self.reader.worker_instance_id, channel_session_id=str(uuid.uuid4()))
        self.ticket_id = self.issued_at = self._opened = None
        self.confirmed = False

    async def open(self):
        import time, uuid
        if self.reader is None:
            raise TicketDenied('auth17_ticket_unavailable')
        c = self.caller
        if c.get('kind') == 'mid_capture':
            from .capture_writer import FIELDS
            body = {key: c[key] for key in FIELDS}
            body.update(parent_request_id=str(uuid.uuid4()), worker=self.worker)
            route = 'capture-register'
        elif 'session_id' in c:
            body = dict(c, parent_request_id=str(uuid.uuid4()), worker=self.worker)
            route = 'session-register'
        else:
            body = dict(parent_request_id=str(uuid.uuid4()),
                agent_id=c['agent_id'], credential_id=c['credential_id'],
                association_revision=c['association_revision'], space_id=c['space_id'],
                worker=self.worker)
            body.update({'memory_id': c['memory_id']} if self.personal else {'actions': list(self.actions)})
            route = 'personal-register' if self.personal else 'register'
        bound = {'publication': c['publication']} if 'publication' in c else {}
        ticket = await self.reader.ticket(route, {**body, **bound})
        self.ticket_id, self.issued_at, self._opened = ticket.get('ticket_id'), ticket.get('issued_at_utc'), time.monotonic()
        try:
            decision = await self.reader.ticket('check', dict(ticket_id=self.ticket_id, worker=self.worker,
                                                             **bound, **self.archive_target))
        except TicketDenied:
            decision = {}
        if decision.get('decision') != 'allowed':
            await self.fenced()
            raise TicketDenied()
        return self

    def _finished(self):
        # Core's issue stamp plus local elapsed time: never ahead of Core's clock by skew.
        from datetime import datetime, timedelta, timezone
        import time
        issued = datetime.strptime(self.issued_at, '%Y-%m-%dT%H:%M:%S.%fZ').replace(tzinfo=timezone.utc)
        return (issued + timedelta(seconds=max(0.0, time.monotonic() - self._opened))).strftime('%Y-%m-%dT%H:%M:%S.%fZ')

    async def _report(self, disposition, outcome):
        report = hashlib.sha256(json.dumps(outcome, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        body = dict(ticket_id=self.ticket_id, worker=self.worker, disposition=disposition,
                    report_sha256=report, finished_at_utc=self._finished(), **self.archive_target)
        for _ in range(3):  # a lost report leaves the ticket pending, never wrongly settled
            try:
                result = await self.reader.ticket('report', body)
                if result.get('status') in ('settled', 'reported'):
                    self.confirmed = True
                    return result
            except TicketDenied:
                continue
        return None

    async def settled(self, outcome):
        return await self._report('settled', outcome)

    async def fenced(self, outcome=None):
        return await self._report('fenced', outcome or {'committed': False})


# A ticket re-proves the caller's current authority at the level Core admitted
# the call for (manage for volatile or reindex work), never a lower one.
LEVEL_ACTIONS = {'write': ('read', 'write'), 'manage': ('manage', 'read', 'write')}


def caller_commit(caller):
    """The Core commit ticket for a bound caller, at its admitted level."""
    return RemoteCommit(caller, LEVEL_ACTIONS[caller['level']])


def bridge_commit():
    """The ticket for the current bridged managed call, or ``None`` outside the bridge."""
    from .context import current_auth
    auth = current_auth.get()
    if isinstance(auth, dict) and auth.get('type') == 'auth17-bridge':
        return caller_commit(auth['caller'])
    if (isinstance(auth, dict) and auth.get('type') == 'auth17-session-bridge'
            and 'operation' in auth['caller']):
        return caller_commit(auth['caller'])
    return None
