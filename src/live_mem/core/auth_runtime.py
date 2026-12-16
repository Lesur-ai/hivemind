"""Process-owned authority-store runtime: admission, identity reads and owned effects.

The relational authority store (ADR-0037) is the only identity authority. Core
starts this runtime on it in both ``HIVEMIND_AUTH`` modes (#1731 removed the
native JSON Root ledger runtime).
"""
from hivemind_authority.loader import offload_read
import json
from pathlib import Path
from hivemind_identity.strict_json import _decode_registry_document, registry_budget
from hivemind_identity.values import IdentityValidationError
from .auth_policy import RuntimeRefusal


def decode_root(data, *, native=False):
    try:
        raw = _decode_registry_document(data) if native else json.loads(data.decode('utf8'))
        if type(raw) is not dict or type(raw.get('version')) is not int or raw['version'] not in (1, 2, 3):
            raise ValueError
        if raw['version'] == 3:
            if not native:
                raw = _decode_registry_document(data)
            registry_budget(raw)
    except (ValueError, TypeError, IdentityValidationError):
        raise RuntimeRefusal('auth_runtime_document') from None
    return raw


_runtime = None


def get_auth_runtime():
    return _runtime


async def read_store(storage, *, installed=False):
    from ..config import get_settings
    native = installed or _runtime is not None or bool(get_settings().auth_runtime_install_file)
    if native:
        data = await storage.read_exact_bytes('_system/tokens.json', max_bytes=32 * 1024 * 1024)
    else:
        text = await storage.get('_system/tokens.json')
        data = None if text is None else text.encode('utf8')
    raw = None if data is None else decode_root(data, native=native)
    if native and (raw is None or raw['version'] != 3):
        raise RuntimeRefusal('auth_runtime_document')
    return raw


class RemoteTickets:
    """#1280/#1777: owner of the Graph LONG ticket calls served from the store.

    Each call runs as one owned task, so shutdown drains it before the store and
    the transport close. Authority is decided by ``long_tickets`` per call.
    """

    def __init__(self, runtime):
        self.runtime = runtime
        self.tasks = set()

    def _ready(self, *, report=False):
        # While the runtime drains for close, no new remote work is admitted, but
        # the report of an already registered ticket must still land: shutdown
        # drains it before the transport closes instead of stranding the ticket.
        if report and self.runtime.state == 'draining':
            return
        if self.runtime.state != 'ready' or not self.runtime.native_route_ready:
            raise RuntimeRefusal('auth_runtime_state')

    async def _owned(self, call):
        import asyncio
        from hivemind_inference.selective_maintenance import spawn_owned
        task = spawn_owned(call)
        self.tasks.add(task)
        task.add_done_callback(lambda t: (self.tasks.discard(t), None if t.cancelled() else t.exception()))
        return await asyncio.shield(task)


MAX_AUTHENTICATION_TASKS = 2000


class AuthRuntime:
    """One process-owned runtime bound to the authority store."""

    # Marker read by modules that also accept runtime doubles or no runtime.
    _store_only = True

    def __init__(self, settings, storage, locks, clock, *, authority):
        """Construct the store runtime; ``start`` opens it with its startup context."""
        from .auth_stepup import StepUps
        from .auth_native import NativeIssuer
        from .auth_short import ShortCommitAdapter
        from .auth_mid import MidCommitAdapter
        from .auth_gc_store import NativeGC
        from .short_receipts import ShortReceiptService
        if authority is None:
            raise RuntimeRefusal('auth_runtime_authority')
        self._configured_auth_mode = settings.hivemind_auth
        self.storage, self.clock, self.authority = storage, clock, authority
        self.state, self.native_route_ready = 'cold', False
        self.storage_delete_qualified, self.storage_delete_reason = False, 'storage_qualification_pending'
        self.storage_delete_probe_namespace = None
        self.browser_session_seconds = settings.auth_browser_session_seconds
        self.browser_session_absolute_seconds = settings.auth_browser_session_absolute_seconds
        self.browser_sessions_per_user = settings.auth_browser_sessions_per_user
        self.browser_sessions_total = settings.auth_browser_sessions_total
        self.standard_sso_connections = frozenset(settings.auth_oidc_standard_sso_connections)
        self._oidc_connections_file = getattr(settings, 'auth_oidc_connections_file', None)
        self._authority_private_root = Path(settings.authority_store_path).parent
        self._private_proxy_url = settings.proxy_url
        self.step_ups = StepUps(settings.auth_browser_step_up_seconds, settings.auth_browser_sessions_total)
        self.native = NativeIssuer(self)
        if getattr(settings, 'auth_runtime_oauth_policy_file', None):
            from .auth_oauth import OAuthAuthority
            from .auth_oauth_values import load_policy
            OAuthAuthority(self, load_policy(Path(settings.auth_runtime_oauth_policy_file).read_bytes()), settings.proxy_url)
        self.short = ShortCommitAdapter(self)
        self.mid = MidCommitAdapter(self)
        self.gc = NativeGC(self, locks)
        self.short_receipts = ShortReceiptService(self)
        self.remote = RemoteTickets(self)
        self._personal_long_url = settings.long_embedded_url
        self._authentication_tasks, self._close_task = set(), None

    def _snapshot_loader(self):
        authority = getattr(self, 'authority', None)
        if authority is None:
            raise RuntimeRefusal('auth_runtime_authority')
        loader = getattr(self, '_authority_snapshot_loader', None)
        if loader is None or loader.store is not authority:
            from hivemind_authority.loader import SnapshotLoader
            loader = SnapshotLoader(authority)
            self._authority_snapshot_loader = loader
        return loader

    def authority_snapshot(self):
        """Return the immutable authority view for synchronous callers."""
        return self._snapshot_loader().load()

    def authority_reader(self):
        """Expose the current snapshot through the store's read-only Queries API."""
        return self._reader_for(self.authority_snapshot())

    def _reader_for(self, snapshot):
        from .authority_reads import SnapshotQueries
        reader = getattr(self, '_authority_reader_cache', None)
        if reader is None or reader.snapshot is not snapshot:
            reader = SnapshotQueries(snapshot)
            self._authority_reader_cache = reader
        return reader

    def maintenance_guard(self, snapshot, tenant_id, space_id, effect_kind):
        """Check the same snapshot used for admission, including local sealing."""
        from .authority_reads import SnapshotQueries
        from .local_mode import current_mode_state
        try:
            if effect_kind not in ('short', 'mid', 'background'):
                raise RuntimeRefusal('maintenance_input')
            state = current_mode_state()
            deployment = snapshot.deployment
            if (state is None or not state.store_bound or state.mode != self._configured_auth_mode
                    or (deployment['auth_mode'], deployment['auth_mode_epoch']) != (state.mode, state.epoch)):
                raise RuntimeRefusal('space_unavailable')
            q = SnapshotQueries(snapshot)
            space = q.scoped(tenant_id).get('spaces', (space_id,))
            if space is None or space['status'] != 'active':
                raise RuntimeRefusal('space_unavailable')
            if state.mode == 'off' and (deployment['instance_id'] != state.origin_instance_id
                    or deployment['default_tenant_id'] != tenant_id or space['kind'] != 'common'
                    or space['mesh_bound'] != 0):
                raise RuntimeRefusal('space_unavailable')
            from .store_maintenance import admit_memory_effect
            admit_memory_effect(q, tenant_id, space_id, background=effect_kind == 'background')
        except RuntimeRefusal as error:
            return 'maintenance_paused' if str(error) == 'maintenance_paused' else 'space_unavailable'
        except Exception:
            return 'space_unavailable'

    async def start(self, *, authority_context=None, worker=False):
        """Open the store, the private stores and the owned jobs, then serve."""
        if self.state == 'starting':
            raise RuntimeRefusal('auth_runtime_state')
        if authority_context is None:
            # The ledger start path is gone (#1731): no context means no store start.
            raise RuntimeRefusal('auth_runtime_authority')
        from uuid import uuid4
        from hivemind_authority.startup import AuthorityStartContext, start_authority, record_startup
        if self.state != 'cold':
            raise RuntimeRefusal('auth_runtime_state')
        self.state = 'starting'
        import asyncio
        self._authority_start_finished = asyncio.Event()
        try:
            if type(authority_context) is not AuthorityStartContext or getattr(self, 'authority', None) is None:
                raise RuntimeRefusal('auth_runtime_authority')
            if authority_context.jobs is None:
                raise RuntimeRefusal('auth_runtime_jobs')
            # Keep ownership even if startup is cancelled while the probe is in flight.
            self._authority_probe = authority_context.probe
            startup_time, startup_event = self.clock(), str(uuid4())
            result = await start_authority(self.authority, self.storage, authority_context.loader,
                deployment_id=self.authority.deployment_id, image_digest=authority_context.image_digest,
                now=startup_time, event_id=startup_event, storage_mode=authority_context.storage_mode,
                probe=authority_context.probe, audit_prefix=authority_context.audit_prefix,
                auth_mode=getattr(self, '_configured_auth_mode', 'on'), defer_audit=True, worker=worker)
            if self.state != 'starting':
                raise RuntimeRefusal('auth_runtime_state')
            from .auth_oidc_secrets import OidcConfigurationRefusal, build_oidc_runtime
            from .auth_private_stores import PrivateStoreError, open_private_stores, StoreHumanAdmission
            oidc_file = getattr(self, '_oidc_connections_file', None)
            try:
                if getattr(self, '_configured_auth_mode', 'on') == 'off' and oidc_file:
                    raise OidcConfigurationRefusal('oidc_config_invalid')
                private_root = getattr(self, '_authority_private_root', None)
                if private_root is not None:
                    self._private_stores = open_private_stores(private_root, self.authority.deployment_id)
                    if getattr(self, '_configured_auth_mode', 'on') == 'on':
                        self.native.human = StoreHumanAdmission(self, self._private_stores, self._private_proxy_url)
                oidc = build_oidc_runtime(self.authority, oidc_file,
                    sealed_store=None if private_root is None else self._private_stores.oidc)
            except OidcConfigurationRefusal as error:
                import logging
                logging.getLogger(__name__).warning('OIDC startup refused: %s', error.code)
                raise
            except PrivateStoreError as error:
                import logging
                code = str(error) if str(error) in ('private_store_missing', 'private_store_foreign') else 'private_store_missing'
                logging.getLogger(__name__).warning('OIDC startup refused: %s', code)
                raise
            self.oidc_connections, self.oidc_secrets = oidc.connections, oidc.secrets
            self.oidc_pending_user_connections = oidc.pending_user_connections
            self.oidc_pending_domain_connections = oidc.pending_domain_connections
            from .auth_oauth import warn_ignored_file_dcr
            warn_ignored_file_dcr(self)
            record_startup(self.authority, deployment_id=self.authority.deployment_id,
                image_digest=authority_context.image_digest, now=startup_time, event_id=startup_event,
                audit_prefix=authority_context.audit_prefix)
            self._authority_jobs = authority_context.jobs
            if self._authority_jobs is not None:
                from hivemind_authority.housekeeping import AuthorityJobs
                if isinstance(self._authority_jobs, AuthorityJobs):
                    self._authority_jobs.reconciler = self.native.spaces
                reconcile = getattr(self._authority_jobs, 'reconcile', None)
                if reconcile is not None:
                    await reconcile()
                self._authority_jobs.start()
            self._initial_authority_snapshot = result.snapshot
            self.storage_delete_qualified = result.probe is None or result.probe.qualified
            self.storage_delete_reason = None if result.probe is None else result.probe.reason
            self.storage_delete_probe_namespace = None if result.probe is None else result.probe.namespace
            self.mid.ready = self.storage_delete_qualified
            self.state, self.native_route_ready = 'ready', getattr(self, '_configured_auth_mode', 'on') == 'on'
        except BaseException:
            self.state, self.native_route_ready = 'quarantine', False
            self.storage_delete_qualified = False
            self.storage_delete_reason = 'storage_qualification_pending'
            if hasattr(self, 'mid'):
                self.mid.ready = False
            raise
        finally:
            self._authority_start_finished.set()

    async def authenticate(self, bearer, *, internal=False):
        import asyncio
        if self.state != 'ready':
            raise RuntimeRefusal('auth_runtime_state')
        if len(self._authentication_tasks) >= MAX_AUTHENTICATION_TASKS:
            raise RuntimeRefusal('auth_runtime_capacity')
        task = asyncio.create_task(self._authenticate(bearer, internal))
        self._authentication_tasks.add(task)
        task.add_done_callback(self._authentication_finished)
        identity = await asyncio.shield(task)
        if self.state != 'ready':
            raise RuntimeRefusal('auth_runtime_state')
        return identity

    def _authentication_finished(self, task):
        self._authentication_tasks.discard(task)
        if not task.cancelled():
            task.exception()

    def _store_internal_identity(self, bearer, internal):
        from hashlib import sha256
        from .auth_policy import store_internal_admit
        if internal is not True or type(bearer) is not str or not bearer:
            raise RuntimeRefusal('auth_runtime_authority')
        try:
            digest = 'sha256:' + sha256(bearer.encode()).hexdigest()
        except UnicodeError:
            raise RuntimeRefusal('auth_runtime_authority') from None
        return self.authority.read(None, lambda q: store_internal_admit(q, digest, self.clock()))

    async def _authenticate(self, bearer, internal):
        return self._store_internal_identity(bearer, internal)

    async def graph_read(self, transport_bearer, caller_bearer, snapshot_sha256, deployment_id):
        from .authority_reads import graph_read
        return await graph_read(self, transport_bearer, caller_bearer, snapshot_sha256, deployment_id)

    async def token_info(self, bearer, *, legacy=True):
        from .auth_policy import store_token_info
        if self.state != 'ready' or type(bearer) is not str:
            raise RuntimeRefusal('auth_runtime_authority')
        oauth = self.native.oauth
        policy = None if oauth is None else oauth.policy
        return store_token_info((await offload_read(getattr(self, 'authority', None), self.authority_reader)), bearer, self.clock(),
            issuer=None if policy is None else policy.issuer, audience=None if policy is None else policy.resource)

    async def session_graph_read(self, value, *, reader=None):
        """Allow a bridged LONG read only within the session's current rights (#1592).

        The session is re-read from the store as for every Portal request:
        logout, expiry, revocation or a removed grant refuse. The memory must be
        that space's embedded LONG memory; the answer also names the space's
        pinned MID archive when the existing archive owner verifies it (R2).
        Nothing is granted.
        """
        from .authority_reads import session_graph_read
        return await session_graph_read(self, value, reader=reader)

    @staticmethod
    async def _pinned_archive(space_id, incarnation=None):
        """The space's verified MID archive memory, else none (never created here)."""
        from .graph_bridge import get_graph_bridge
        return await get_graph_bridge().pinned_archive(space_id, incarnation)

    def managed_actions(self, info, space_id, actions=('read', 'write', 'manage'), blocked=None):
        """Actions the current credential holds on ``space_id`` (``blocked`` is ignored on the store)."""
        from .auth_policy import store_managed_actions
        if self.state != 'ready' or type(info) is not dict:
            raise RuntimeRefusal('auth_runtime_state')
        oauth = self.native.oauth
        policy = None if oauth is None else oauth.policy
        return store_managed_actions(self.authority_reader(), info, self.clock(), space_id, actions,
            issuer=None if policy is None else policy.issuer, audience=None if policy is None else policy.resource)

    def managed_operator(self, info):
        """Reauthenticate the imported system operator for each privileged use."""
        from .auth_policy import store_managed_operator
        if self.state != 'ready' or type(info) is not dict:
            return False
        oauth = self.native.oauth
        policy = None if oauth is None else oauth.policy
        return store_managed_operator(self.authority_reader(), info, self.clock(),
            issuer=None if policy is None else policy.issuer, audience=None if policy is None else policy.resource)

    def managed_capability_flags(self, info):
        """Store credentials have no capability flags (#1281): always ``()``."""
        return ()

    def managed_spaces(self, info):
        from .auth_policy import store_managed_spaces
        if self.state != 'ready' or type(info) is not dict:
            raise RuntimeRefusal('auth_runtime_state')
        oauth = self.native.oauth
        policy = None if oauth is None else oauth.policy
        return store_managed_spaces(self.authority_reader(), info, self.clock(),
            issuer=None if policy is None else policy.issuer, audience=None if policy is None else policy.resource)

    def browser_actions(self, info, space_id, actions=('read', 'write', 'manage')):
        """Current actions of the session on ``space_id``: its frozen ceiling,
        its scope and the user's current grants, as for ACCESS-3 views."""
        from .auth_policy import store_browser_actions
        if self.state != 'ready':
            raise RuntimeRefusal('auth_runtime_state')
        return store_browser_actions(self.authority_reader(), info, self.clock(), space_id, actions)

    def browser_operator(self, info):
        """Whether the session behind a Portal request is a deployment operator now (#1618).

        Like ``browser_actions`` nothing is cached: the session, its operator
        scope, the connection's current evidence policy and the user's active
        deployment grant are all read from the store, so a removed grant,
        logout or expiry applies to the next call. Any refusal raises.
        """
        from .auth_policy import store_browser_operator
        if self.state != 'ready':
            raise RuntimeRefusal('auth_runtime_state')
        return store_browser_operator(self.authority_reader(), info, self.clock(), self)

    def browser_spaces(self, info):
        from .auth_policy import store_browser_spaces
        if self.state != 'ready':
            raise RuntimeRefusal('auth_runtime_state')
        return store_browser_spaces(self.authority_reader(), info, self.clock())

    async def close(self):
        import asyncio
        if self._close_task is None:
            quarantined = self.state == 'quarantine'
            self.state = 'draining'
            self.native_route_ready = False
            self._close_task = asyncio.create_task(self._close_owned(quarantined))
            self._close_task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
        return await asyncio.shield(self._close_task)

    async def _close_owned(self, quarantined):
        import asyncio
        from .exact_io import ExactStorageIOError
        failures = [RuntimeRefusal('auth_runtime_state')] if quarantined else []
        start_finished = getattr(self, '_authority_start_finished', None)
        if start_finished is not None:
            await start_finished.wait()
        probe = getattr(self, '_authority_probe', None)
        if probe is not None and hasattr(probe, 'drain'):
            try:
                await probe.drain()
            except BaseException as exc:
                failures.append(exc)
        jobs = getattr(self, '_authority_jobs', None)
        if jobs is not None:
            try:
                await jobs.stop()
            except BaseException as exc:
                failures.append(exc)
        from . import consolidation_queue
        queue = consolidation_queue._queue_service
        if queue is not None:
            try:
                await queue.close()
                if consolidation_queue._queue_service is queue:
                    consolidation_queue._queue_service = None
            except BaseException as exc:
                failures.append(exc)
        for task in tuple(self._authentication_tasks):
            try:
                await asyncio.shield(task)
            except RuntimeRefusal as exc:
                if str(exc) not in ('auth_runtime_authority', 'auth_runtime_capacity'):
                    failures.append(exc)
            except ExactStorageIOError:
                # This task only performs a GET. Mutation uncertainty is checked
                # below; a failed auth read alone is not an uncertain PUT.
                pass
            except BaseException as exc:
                failures.append(exc)
        drained = set()
        while True:
            tasks = {task for _, task in self.native.tasks.values()}
            tasks.update(self.short.tasks | self.mid.tasks | self.remote.tasks)
            for component in (self.native.human, self.native.oauth):
                if component is not None:
                    for name in ('tasks', 'denials', 'drains'):
                        tasks.update(getattr(component, name, ()))
            pending = tasks - drained
            if not pending:
                break
            for task in pending:
                try:
                    await asyncio.shield(task)
                except BaseException as exc:
                    failures.append(exc)
                drained.add(task)
        if jobs is not None:
            try:
                await jobs.close()
            except BaseException as exc:
                failures.append(exc)
        private = getattr(self, '_private_stores', None)
        if private is not None:
            try:
                await asyncio.to_thread(private.close)
            except BaseException as exc:
                failures.append(exc)
        try:
            await self.storage.close_exact_io()
        except BaseException as exc:
            failures.append(exc)
        lease = getattr(self, '_core_lease', None)
        if lease is not None:
            try:
                await lease.close()
            except BaseException as exc:
                failures.append(exc)
        try:
            close = getattr(self.authority, 'close', None)
            if close is not None:
                await asyncio.to_thread(close)
        except BaseException as exc:
            failures.append(exc)
        if failures:
            self.state = 'quarantine'
            raise failures[0]
        self.state = 'closed'


def make_authority_context(store, storage, *, image_digest, storage_mode, jobs_factory=None,
                           audit_prefix='_system/audit/', mesh_reconcile=None):
    """Assemble the store loader, process-local witness and owned jobs for startup."""
    import re
    from hivemind_authority.startup import AuthorityStartContext
    if (type(image_digest) is not str or not re.fullmatch(r'sha256:[0-9a-f]{64}', image_digest)
            or storage_mode not in ('s3', 'sqlite')):
        raise RuntimeRefusal('auth_runtime_authority')
    from hivemind_authority.export import StorageAuditSink
    try:
        StorageAuditSink(storage, prefix=audit_prefix)
    except ValueError:
        raise RuntimeRefusal('auth_runtime_authority') from None
    from hivemind_authority.loader import SnapshotLoader
    options = dict(audit_prefix=audit_prefix)
    if jobs_factory is None:
        from hivemind_authority.housekeeping import AuthorityJobs
        from .operational_backup import scheduled_job
        jobs_factory = AuthorityJobs
        # OP7 (#1493): Core's started operational runtime is captured by the
        # same schedule; processes without one (worker, tools) get no job.
        operational = scheduled_job(storage)
        if operational is not None:
            options['operational'] = operational
        if getattr(store, '_checkpoint_path', None) is not None:
            # #3433: the daily full verification that keeps the checkpoint usable.
            from .audit_verify import run_full_verification
            options['full_verification'] = run_full_verification
    probe = None
    if storage_mode == 's3':
        from .storage_probe import StorageProbe
        probe = StorageProbe(storage)
    if mesh_reconcile is not None:
        options['mesh_reconcile'] = mesh_reconcile
    return AuthorityStartContext(SnapshotLoader(store), image_digest, storage_mode, probe,
                                 jobs_factory(store, storage, **options), audit_prefix)


async def start_auth_runtime(*, reconcile_mesh=None, after_lease=None):
    """Open the authority, take the Core lease, then start authority work.

    ``after_lease(lease)`` (OP7 #1493) runs once the lease is held and before
    any authority context, recovery, reconciliation or housekeeping job exists,
    so a refusal there leaves nothing that could write to the object store.
    """
    global _runtime
    from datetime import datetime, timezone
    from ..config import get_settings
    from .storage import get_storage
    from .locks import get_lock_manager
    settings, storage = get_settings(), get_storage()
    if _runtime is not None:
        raise RuntimeRefusal('auth_runtime_state')
    from hivemind_authority.schema import open_configured
    store = open_configured(settings)
    runtime = None
    try:
        runtime = AuthRuntime(settings, storage, get_lock_manager(),
            lambda: datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ'), authority=store)
        from hivemind_authority.core_lease import CoreLease
        from .core_lease_runtime import CoreLeaseSupervisor
        runtime._core_lease = CoreLeaseSupervisor(CoreLease(store), clock=runtime.clock)
        await runtime._core_lease.start()
        if after_lease is not None:
            await after_lease(runtime._core_lease)
        context = make_authority_context(store, storage, image_digest=settings.authority_image_digest,
            storage_mode=settings.storage_backend, audit_prefix=settings.authority_audit_prefix, mesh_reconcile=reconcile_mesh)
        _runtime = runtime
        await runtime.start(authority_context=context)
        import asyncio
        await asyncio.to_thread(runtime._core_lease.check)
    except BaseException:
        _runtime = None
        if runtime is None:
            store.close()
        else:
            try:
                await runtime.close()
            except BaseException:
                pass
        raise


async def close_auth_runtime():
    global _runtime
    if _runtime is not None:
        await _runtime.close()
        _runtime = None
