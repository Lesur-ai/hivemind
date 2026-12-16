"""Shared fake/SQLite/PostgreSQL fixtures for store memory effect tests."""
import asyncio
import json
import os
from contextlib import nullcontext
from dataclasses import replace
from hashlib import sha256
from types import MappingProxyType, SimpleNamespace
from uuid import UUID, uuid4, uuid5

import pytest

from hivemind_authority.fake import FakeAuthority
from hivemind_authority.loader import SnapshotLoader
from hivemind_authority.protocol import Audit
from hivemind_authority.sqlite import SQLiteAuthority
from live_mem.core.auth_mid import MidCommitAdapter
from live_mem.core.auth_policy import RequestIdentity
from live_mem.core.auth_session_ticket import SessionIdentity
from live_mem.core.auth_short import ShortCommitAdapter
from live_mem.core.authority_reads import SnapshotQueries
from live_mem.core import short_event
from live_mem.core.short_receipts import ShortReceiptService
from live_mem.core.write_sink import DirectLocalWriteSink

STAMP = '2026-11-03T12:00:00.000000Z'


def append_damaged_memory_evidence(store, audit):
    """Simulate historical/corrupt evidence without weakening read-side checks."""
    from unittest.mock import patch
    with patch('hivemind_authority.audit.validate_memory_audit'), patch('hivemind_authority.fake.validate_memory_audit'):
        store.append_audit(audit)


def after_quarantine(runtime, seconds=41):
    """#1826: move past the producer quarantine that guards an uncertain effect."""
    later = short_event.stamp_text(short_event.milliseconds(STAMP) + seconds * 1000)
    runtime.clock = lambda: later
    return later


def last_mid_event_id(runtime):
    row = runtime.authority.read(None, lambda q: q.audit_event(q.audit_tail()['event_id']))
    assert row['action'] == 'mid.write'
    return row['event_id'] if row['outcome'] == 'committed' else json.loads(row['detail'])['settles_event_id']


async def short_fake_storage_effect_scenario(store_runtime, *, effect_count=1, measure_effect=nullcontext):
    runtime, identity, _ = store_runtime
    if not isinstance(runtime.authority, FakeAuthority):
        pytest.skip('Latency bound is defined for fake authority and fake object storage')
    version = runtime.authority.store_version
    keys = ['team/live/latency.md', *(f'team/live/latency-{i}.md' for i in range(1, effect_count))]
    for index, key in enumerate(keys):
        body = f'body-{index}'
        tail = runtime.authority.read(None, lambda q: q.audit_tail())['seq']
        with measure_effect():
            await runtime.short.commit(identity, 'team', key, body)
        event_id = short_event.store_audit_event_id(
            runtime.authority.deployment_id, 'team', key, sha256(body.encode()).hexdigest(), 'short',
        )
        attempted, committed = runtime.authority.read(None, lambda q: (
            q.audit_event(str(uuid5(UUID(event_id), 'attempted'))), q.audit_event(event_id)))
        assert attempted['seq'] == tail + 1 and committed['seq'] == tail + 2
        assert attempted['outcome'] == 'attempted' and committed['outcome'] == 'committed'
        assert runtime.authority.store_version == version
    assert runtime.storage.puts == keys
    assert len({runtime.storage.objects[key] for key in keys}) == effect_count



class MemoryObjects:
    def __init__(self):
        self.objects = {}
        self.puts = []
        self.deletes = []
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.hold = None
        self.hold_any = False
        self.watch = None
        self.watched = asyncio.Event()
        self.fail_after = None
        # #1826: 'assert' (test bug if a condition fails), 'enforce' (provider 412) or
        # 'ignore' (a provider that ignores If-Match / If-None-Match, like QNAP Qobjects).
        self.conditions = 'assert'

    def condition(self, holds):
        from live_mem.core.exact_io import ExactStorageIOError
        if self.conditions == 'assert':
            assert holds
        elif self.conditions == 'enforce' and not holds:
            raise ExactStorageIOError('exact_io_condition_failed')

    async def read_exact_observation(self, key, *, max_bytes):
        value = self.objects.get(key)
        return None if value is None else SimpleNamespace(content=value, etag='"' + sha256(value).hexdigest() + '"')

    async def read_exact_bytes(self, key, *, max_bytes):
        return self.objects.get(key)

    async def exists(self, key):
        return key in self.objects

    async def list_exact_objects(self, prefix, *, max_objects):
        from live_mem.core.exact_io import ExactStorageIOError
        rows = [SimpleNamespace(key=key, size=len(value)) for key, value in self.objects.items()
                if key.startswith(prefix)]
        if len(rows) > max_objects:
            raise ExactStorageIOError('exact_io_inventory_capacity')
        return rows

    async def list_exact_page(self, prefix, *, start_after, max_keys):
        rows = [SimpleNamespace(key=key, size=len(value), etag=None, modified=None)
                for key, value in sorted(self.objects.items()) if key.startswith(prefix) and key > start_after]
        return rows[:max_keys], len(rows) > max_keys

    async def list_objects(self, prefix, max_keys=1000):
        return [{'Key': key, 'Size': len(value)} for key, value in self.objects.items()
                if key.startswith(prefix)][:max_keys]

    def begin_conditional_delete(self, key, *, if_match):
        storage = self

        class Handle:
            local_done = False

            async def wait_local(self):
                if key == storage.hold or storage.hold_any:
                    storage.entered.set()
                    await storage.release.wait()
                observed = await storage.read_exact_observation(key, max_bytes=1024 * 1024)
                storage.condition(observed is not None and observed.etag == if_match)
                storage.objects.pop(key, None)
                storage.deletes.append(key)
                self.local_done = True
                if key == storage.fail_after:
                    raise TimeoutError('test reply lost')

        return Handle()

    def begin_conditional_put(self, key, content, **kwargs):
        storage = self
        if key == self.watch:
            self.watched.set()

        class Handle:
            local_done = False

            async def wait_local(self):
                if key == storage.hold or storage.hold_any:
                    storage.entered.set()
                    await storage.release.wait()
                observed = await storage.read_exact_observation(key, max_bytes=kwargs['max_bytes'])
                storage.condition(observed is None and kwargs.get('if_none_match') == '*'
                                  or observed is not None and kwargs.get('if_match') == observed.etag)
                storage.objects[key] = content
                storage.puts.append(key)
                self.local_done = True
                if key == storage.fail_after:
                    raise TimeoutError('test reply lost')

        return Handle()


@pytest.fixture(params=('fake', 'sqlite', 'postgres'))
def store_runtime(monkeypatch, request, tmp_path):
    deployment, instance, tenant, agent, credential, grant, user, session, user_grant = [str(uuid4()) for _ in range(9)]
    digest = 'sha256:' + 'a' * 64
    if request.param == 'postgres':
        dsn = os.environ.get('AUTHORITY_POSTGRES_DSN')
        if not dsn:
            pytest.skip('PostgreSQL service proof requires AUTHORITY_POSTGRES_DSN')
        from hivemind_authority.postgres import PostgresAuthority
        store = PostgresAuthority(dsn, deployment, schema='store_memory_' + uuid4().hex,
                                  pg_dump=(os.environ.get('AUTHORITY_PG_DUMP', 'pg_dump'),))
    elif request.param == 'sqlite':
        store = SQLiteAuthority(tmp_path / 'authority.sqlite', deployment)
    else:
        store = FakeAuthority(deployment)

    def seed(tx):
        tx.set_instance_id(instance)
        tx.put('users', dict(user_id=user, status='active', email='writer@example.org',
                             email_normalized='writer@example.org', created_at=STAMP, updated_at=STAMP, origin='install'))
        tx.put('tenants', dict(tenant_id=tenant, name='team', status='active'))
        q = tx.scoped(tenant)
        q.put('tenant_members', dict(tenant_id=tenant, user_id=user, role='member'))
        q.put('agents', dict(agent_id=agent, tenant_id=tenant, name='writer', kind='system', status='active',
                             owner_user_id=None, revision=1))
        q.put('credentials', dict(credential_id=credential, tenant_id=tenant, kind='agent', principal_kind='agent',
                                  principal_id=agent, secret_hash=digest, not_after=None, revoked_at=None))
        q.put('spaces', dict(space_id='team', tenant_id=tenant, owner_user_id=None, kind='common', created_at=STAMP,
                             status_changed_at=STAMP, retired_at=None, status='active'))
        q.put('grants', dict(grant_id=grant, tenant_id=tenant, subject_kind='agent', subject_id=agent,
                             scope_kind='space', scope_id='team', level='write', created_by=None, revoked_at=None))
        q.put('grants', dict(grant_id=user_grant, tenant_id=tenant, subject_kind='user', subject_id=user,
                             scope_kind='space', scope_id='team', level='manage', created_by=None, revoked_at=None))
        expires = short_event.stamp_text(short_event.milliseconds(STAMP) + 3_600_000)
        q.put('browser_sessions', dict(session_id=session, tenant_id=tenant, user_id=user,
              cookie_hash='d' * 64, csrf_hash='e' * 64, auth_profile='local', connection_id=None, subject=None,
              authentication_at=STAMP, issued_at=STAMP, expires_at=expires, original_not_after=expires,
              updated_at=STAMP, revoked_at=None, parent_session_id=None))

    store.transact(None, 0, Audit(str(uuid4()), STAMP, 'system', deployment, 'system', deployment,
                                   'install', 'deployment', deployment, 'success'), seed)
    runtime = SimpleNamespace(authority=store, storage=MemoryObjects(), installed=None, owner=None, control=None,
                              state='ready', native_route_ready=True, storage_delete_qualified=True,
                              native=None, clock=lambda: STAMP, maintenance_guard=lambda *_args: None)
    loader = [None]

    def snapshot():
        if loader[0] is None or loader[0].store is not runtime.authority:
            loader[0] = SnapshotLoader(runtime.authority)
        return loader[0].load()

    runtime.authority_snapshot = snapshot
    runtime.authority_reader = lambda: SnapshotQueries(snapshot())
    runtime.short = ShortCommitAdapter(runtime)
    runtime.short_receipts = ShortReceiptService(runtime)
    runtime.mid = MidCommitAdapter(runtime)
    runtime.mid.ready = True
    runtime.test_user, runtime.test_session, runtime.test_tenant, runtime.test_user_grant = user, session, tenant, user_grant

    async def local_route(_sink, _keys):
        return None

    monkeypatch.setattr(DirectLocalWriteSink, '_assert_mutation_allowed', local_route)
    identity = RequestIdentity('managed', credential, digest, agent, 1, None)

    def managed_actions(_info, space, *, actions):
        current = RequestIdentity(*(_info.get(field) for field in RequestIdentity.__dataclass_fields__))
        runtime.short_receipts._authorize(current, space, 'read')
        return {'read'}

    runtime.managed_actions = managed_actions
    yield runtime, identity, deployment
    if request.param != 'fake':
        store.close()
