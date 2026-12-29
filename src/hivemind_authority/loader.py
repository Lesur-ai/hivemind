"""Coherent immutable authority snapshots, rebuilt only after a version change."""
from dataclasses import dataclass
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from functools import partial
from threading import Lock
from types import MappingProxyType
from typing import Mapping, get_args

from .protocol import Row, Table


# Storage/analytics use the loop's default executor. Authority must never queue
# behind unrelated S3 calls. Bound its workers independently of that pool.
_READ_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix='authority-read')
# The OAuth consent page resolves the rights of every owned agent on every space.
# Reopened pages queue here, one at a time, and never take a shared thread (#4104).
_CONSENT_EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix='authority-consent')


async def offload_read(store, call, /, *args, **kwargs):
    """Run a synchronous authority read off-loop with its request context.

    The in-memory fake is thread-affine and performs no filesystem IO.
    A missing store supports pure policy doubles and uninstalled runtimes.
    """
    return await _offload(_READ_EXECUTOR, store, call, *args, **kwargs)


async def offload_consent_read(store, call, /, *args, **kwargs):
    """``offload_read`` for the consent inventory, on its own single thread.

    A lock around ``offload_read`` would not hold the bound: a cancelled request
    releases it while its thread still runs.
    """
    return await _offload(_CONSENT_EXECUTOR, store, call, *args, **kwargs)


async def _offload(executor, store, call, /, *args, **kwargs):
    import asyncio
    from .fake import FakeAuthority
    if store is None or isinstance(store, FakeAuthority):
        return call(*args, **kwargs)
    operation = partial(copy_context().run, call, *args, **kwargs)
    return await asyncio.get_running_loop().run_in_executor(executor, operation)


@dataclass(frozen=True, repr=False)
class AuthoritySnapshot:
    store_version: int
    tables: Mapping[str, tuple[Row, ...]]
    deployment: Mapping[str, object]
    audit_clock: str = ''


class SnapshotLoader:
    def __init__(self, store):
        self.store, self._snapshot, self._publish = store, None, Lock()
        self._token = None
        self._refresh = Lock()

    async def aload(self):
        """Load without running database IO or waiting for publication on the loop."""
        return await offload_read(self.store, self.load)

    def load(self):
        observe = getattr(self.store, 'snapshot_token', None)
        # Capture BEFORE the read. A commit racing the read must cause
        # another validation, never become an unchecked cache token.
        token = observe() if observe is not None else None
        with self._publish:
            if token is not None and token == self._token:
                return self._snapshot
        # Coalesce misses; a waiter must observe again after acquiring the gate.
        # Cache hits never wait for this gate. Publication stays free of IO.
        with self._refresh:
            token = observe() if observe is not None else None
            with self._publish:
                if token is not None and token == self._token:
                    return self._snapshot
            candidate = self._load()
            with self._publish:
                if self._snapshot is None or self._snapshot.store_version <= candidate.store_version:
                    self._snapshot = candidate
                    self._token = token
                return self._snapshot

    def _load(self):
        def build(q):
            version = q.store_version
            current = self._snapshot
            audit_clock = q.claude_replay_clock()
            if current is not None and current.store_version == version:
                if current.audit_clock == audit_clock:
                    return current
                return AuthoritySnapshot(version, current.tables, current.deployment, audit_clock)
            tenants = q.scan('tenants')
            tables = {}
            for t in get_args(Table):
                if t in ('jobs', 'worker_lease', 'claude_replays'):
                    continue
                if t == 'tenants':
                    rows = tenants
                elif t in ('users','oidc_connections','oidc_bindings','local_credentials','local_challenges','operator_grants','agent_operator_grants','oidc_challenges','legacy_imports','audit_bindings','claude_verified_emails'):
                    rows = q.scan(t)
                else:
                    rows = q.scan(t) if t == 'browser_sessions' else ()
                    rows += tuple(r for tenant in tenants for r in q.scoped(tenant['tenant_id']).scan(t))
                tables[t] = rows if all(type(r) is MappingProxyType for r in rows) else tuple(MappingProxyType(dict(r)) for r in rows)
            deployment = MappingProxyType(dict(q.deployment()))
            if deployment['store_version'] != version:
                raise RuntimeError('authority deployment version changed during snapshot load')
            return AuthoritySnapshot(version, MappingProxyType(tables), deployment, audit_clock)
        return self.store.read(None, build)
