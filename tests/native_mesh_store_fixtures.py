"""Store-native browser identities for the retained signed Mesh harness."""
import json
import os
from contextvars import ContextVar
from copy import copy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest

from hivemind_authority.protocol import Audit
from live_mem.core.auth_browser import hashed
from live_mem.core.auth_runtime import AuthRuntime
from live_mem.core.auth_stepup import StepUps
from tests.test_hivemind_state import FakeStorage

# Chromium's cookie jar uses wall time even when page.clock freezes JavaScript.
# Freeze each run near wall time so genuine renewal Expires headers stay valid.
_START = datetime.now(timezone.utc)
AT = _START.strftime('%Y-%m-%dT%H:%M:%S.%fZ')
END = (_START + timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
DEPLOYMENT, TENANT, USER, ORDINARY, SESSION, ORDINARY_SESSION = [str(UUID(int=n)) for n in range(1, 7)]
CURRENT_RUNTIME = ContextVar('mesh_test_runtime', default=None)


def runtime_for(service):
    from live_mem.core.auth_runtime import get_auth_runtime
    root = get_auth_runtime().mesh_root
    if not hasattr(service, '_authority_runtime'):
        service._authority_runtime = root.mesh_new_runtime(service)
    service._authority_runtime.storage = service._storage_factory()
    return service._authority_runtime


def bound_app(service, app):
    runtime = runtime_for(service)
    async def bound(scope, receive, send):
        token = CURRENT_RUNTIME.set(runtime)
        try:
            await app(scope, receive, send)
        finally:
            CURRENT_RUNTIME.reset(token)
    return bound


def uid(n):
    return str(UUID(int=n))


def event(action='fixture', target='deployment', identifier=DEPLOYMENT):
    return Audit(str(uuid4()), AT, 'system', DEPLOYMENT, 'system', DEPLOYMENT, action, target, identifier, 'success')


class LifecycleStorage(FakeStorage):
    """Extend the existing fake with the create-only verb used by native create."""
    async def put_create_once(self, key, content, **kwargs):
        if key in self.objects:
            return False
        await self.put(key, content, **kwargs)
        return True


def confirm(runtime, delivery):
    identity = runtime.authority.read(None, lambda q: q.resolve('session', hashed(delivery['cookie'])))
    row = SimpleNamespace(session_id=identity['session_id'], user_id=identity['user_id'],
                          local_credential_id=identity['user_id'], expires_at_utc=identity['expires_at'])
    runtime.step_ups.record(row, 'local', AT, AT)


@pytest.fixture(params=['fake', 'sqlite', 'postgres'])
def enrollment(request, tmp_path, monkeypatch):
    from live_mem.core import auth_runtime, space, storage
    from live_mem.core.auth_spaces import CommonSpaces
    from live_mem.auth.browser import BrowserRouter
    from live_mem.auth.middleware import AuthMiddleware, StaticFilesMiddleware
    opened = []
    from live_mem.core import consolidation_queue
    monkeypatch.setattr(consolidation_queue, '_queue_service', None)
    if request.param == 'fake':
        import asyncio
        async def fake_to_thread(fn, /, *args, **kwargs):
            return fn(*args, **kwargs)
        monkeypatch.setattr(asyncio, 'to_thread', fake_to_thread)
    if request.param == 'postgres':
        if not os.environ.get('AUTHORITY_POSTGRES_DSN'):
            pytest.skip('PostgreSQL16 author proof requires AUTHORITY_POSTGRES_DSN')
        from hivemind_authority.postgres import PostgresAuthority
        def factory():
            return PostgresAuthority(os.environ['AUTHORITY_POSTGRES_DSN'], DEPLOYMENT, schema='mesh_' + uuid4().hex)
    elif request.param == 'sqlite':
        from hivemind_authority.sqlite import SQLiteAuthority
        def factory():
            return SQLiteAuthority(tmp_path / (uuid4().hex + '.sqlite'), DEPLOYMENT)
    else:
        from hivemind_authority.fake import FakeAuthority
        factory = lambda: FakeAuthority(DEPLOYMENT)
    store = factory()
    physical = LifecycleStorage()
    runtime = AuthRuntime.__new__(AuthRuntime)
    runtime.authority, runtime.storage, runtime.state = store, physical, 'ready'
    runtime.clock, runtime.step_ups = lambda: AT, StepUps(900, 100)
    runtime.standard_sso_connections = frozenset()
    runtime.oidc_connections, runtime.oidc_secrets = {}, {}
    runtime.browser_session_seconds = 3600
    runtime.browser_session_absolute_seconds = 7200
    runtime.browser_idle_seconds = 3600
    from live_mem.core.short_receipts import ShortReceiptService
    runtime.short_receipts = ShortReceiptService(runtime)
    runtime.native = SimpleNamespace(runtime=runtime, human=None, oauth=None)
    runtime.native.spaces = CommonSpaces(runtime.native)
    runtime.native_route_ready = True
    def seed(tx):
        tx.put('tenants', dict(tenant_id=TENANT, name='Mesh test', status='active'))
        for user, email in ((USER, 'operator@example.org'), (ORDINARY, 'ordinary@example.org')):
            tx.put('users', dict(user_id=user, origin='local', status='active', email=email,
                email_normalized=email, created_at=AT, updated_at=AT))
            tx.scoped(TENANT).put('tenant_members', dict(tenant_id=TENANT, user_id=user, role='member'))
        tx.put('operator_grants', dict(user_id=USER, created_by=None, revoked_at=None))
        q = tx.scoped(TENANT)
        for session, user, secret in ((SESSION, USER, 'mesh-operator-cookie'),
                                      (ORDINARY_SESSION, ORDINARY, 'mesh-ordinary-cookie')):
            q.put('browser_sessions', dict(session_id=session, tenant_id=TENANT, user_id=user,
                cookie_hash=hashed(secret), csrf_hash=hashed('mesh-csrf'), connection_id=None, subject=None,
                auth_profile='local', authentication_at=AT, issued_at=AT, expires_at=END,
                original_not_after=END, updated_at=AT, revoked_at=None, parent_session_id=None))
        for name in ('meshspace', 'orphan-proof', 'ordinary'):
            if request.node.originalname == 'test_join_create_accept_uses_real_native_lifecycle' and name == 'meshspace':
                continue
            q.put('spaces', dict(space_id=name, tenant_id=TENANT, owner_user_id=None, kind='common',
                created_at=AT, status_changed_at=AT, retired_at=None, status='active'))
            physical.objects.update({name + '/_meta.json': json.dumps(dict(space_id=name, version=1, created_at=AT)),
                name + '/_rules.md': '', name + '/live/.keep': '', name + '/bank/.keep': ''})
    store.transact(None, 0, event(), seed)
    runtime.mesh_root, runtime.mesh_runtimes = runtime, []
    def new_runtime(service):
        child = copy(runtime)
        child.authority, child.storage = factory(), service._storage_factory()
        opened.append(child.authority)
        # Each peer is a sovereign instance. Copy only the test identities and
        # explicit grants, never another instance's Mesh state or audit history.
        def read(q):
            instance = {t: q.scan(t) for t in ('users', 'tenants', 'operator_grants', 'agent_operator_grants')}
            scoped = {tenant['tenant_id']: {t: q.scoped(tenant['tenant_id']).scan(t) for t in
                ('tenant_members', 'agents', 'credentials', 'spaces', 'grants', 'browser_sessions')}
                for tenant in instance['tenants']}
            return instance, scoped
        instance, scoped = store.read(None, read)
        def seed_child(tx):
            for table in ('users', 'tenants'):
                for row in instance[table]:
                    tx.put(table, row)
            for tenant, tables in scoped.items():
                for table, rows in tables.items():
                    for row in rows:
                        tx.scoped(tenant).put(table, row)
            for table in ('operator_grants', 'agent_operator_grants'):
                for row in instance[table]:
                    tx.put(table, row)
        child.authority.transact(None, 0, event(), seed_child)
        child.native = SimpleNamespace(runtime=child, human=None, oauth=None)
        child.native.spaces = CommonSpaces(child.native)
        child.short_receipts = ShortReceiptService(child)
        runtime.mesh_runtimes.append(child)
        return child
    runtime.mesh_new_runtime = new_runtime
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: CURRENT_RUNTIME.get() or runtime)
    monkeypatch.setattr(storage, 'get_storage', lambda: auth_runtime.get_auth_runtime().storage)
    monkeypatch.setattr(space, 'get_storage', lambda: auth_runtime.get_auth_runtime().storage)
    service = space.SpaceService()
    monkeypatch.setattr(space, 'get_space_service', lambda: service)
    async def fallback(scope, receive, send):
        await send(dict(type='http.response.start', status=404, headers=[]))
        await send(dict(type='http.response.body', body=b''))
    runtime.test_app = AuthMiddleware(BrowserRouter(StaticFilesMiddleware(fallback)))
    fixture = SimpleNamespace(backend=SimpleNamespace(storage=physical, objects=physical.objects, now=AT), store=store)
    yield runtime, fixture
    if request.param != 'fake':
        for instance in [store, *opened]:
            instance.close()


async def operator_login(enrollment, *, spaces=('meshspace', 'orphan-proof'), actions=('read', 'write', 'manage'), step_up=True):
    runtime, fixture = enrollment
    level = 'manage' if 'manage' in actions else 'write' if 'write' in actions else 'read'
    def grant(tx):
        q = tx.scoped(TENANT)
        for name in spaces:
            for user in (USER, ORDINARY):
                q.put('grants', dict(grant_id=str(uuid4()), tenant_id=TENANT, subject_kind='user', subject_id=user,
                    scope_kind='space', scope_id=name, level=level, created_by=USER, revoked_at=None))
    runtime.authority.transact(None, runtime.authority.store_version, event(), grant)
    delivery = dict(cookie='mesh-operator-cookie', csrf='mesh-csrf')
    if step_up:
        confirm(runtime, delivery)
    return {'user_id': USER}, dict(cookie='mesh-ordinary-cookie', csrf='mesh-csrf'), delivery


def revoke(runtime, *, space=None):
    def change(tx):
        if space is None:
            tx.put('operator_grants', dict(tx.get('operator_grants', (USER,))) | {'revoked_at': AT})
        else:
            q = tx.scoped(TENANT)
            row = next(g for g in q.scan('grants') if g['subject_id'] == USER and g['scope_kind'] == 'space' and g['scope_id'] == space)
            q.put('grants', dict(row) | {'revoked_at': AT})
    root = runtime.mesh_root
    targets = [root, *root.mesh_runtimes] if runtime is root else [runtime]
    for current in targets:
        current.authority.transact(None, current.authority.store_version, event(), change)
