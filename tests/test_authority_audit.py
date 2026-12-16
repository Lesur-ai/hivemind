"""Missing chain evidence and export crashes fail closed on both backends."""
import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from hivemind_authority.audit import verify_chain
from hivemind_authority.export import AuditExporter, _events, verify_store_and_exports
from hivemind_authority.protocol import StoreError
from tests.test_authority_store import authority_factory, store
from tests.test_authority_fake import DEPLOYMENT, TENANT, event, group


@pytest.mark.parametrize('damage', ['alter', 'delete', 'reorder'])
def test_chain_corruption(store, damage):
    store.transact(TENANT, 1, event(2), lambda tx: tx.put('groups', group()))
    store.append_audit(event(3))
    rows = _events(store)
    assert verify_chain(DEPLOYMENT, rows)[0] == store.verify_audit()
    if damage == 'alter':
        rows[1]['action'] = 'tampered'
    elif damage == 'delete':
        del rows[1]
    else:
        rows[1], rows[2] = rows[2], rows[1]
    with pytest.raises(StoreError, match='^audit$'):
        verify_chain(DEPLOYMENT, rows)
    with store._session(True):
        if damage == 'alter':
            store._db.execute("UPDATE audit_events SET action='tampered' WHERE seq=2")
        elif damage == 'delete':
            store._db.execute('DELETE FROM audit_events WHERE seq=2')
        else:
            store._db.execute('UPDATE audit_events SET seq=seq+10 WHERE seq IN (2,3)')
            store._db.execute('UPDATE audit_events SET seq=3 WHERE seq=12')
            store._db.execute('UPDATE audit_events SET seq=2 WHERE seq=13')
    with pytest.raises(StoreError, match='^audit$'):
        store.verify_audit()
    with pytest.raises(StoreError, match='^audit$'):
        if store.dialect == 'sqlite':
            from hivemind_authority.sqlite import SQLiteAuthority
            SQLiteAuthority(store.path, DEPLOYMENT)
        else:
            from hivemind_authority.postgres import PostgresAuthority
            PostgresAuthority(store._dsn, DEPLOYMENT, schema=store.schema)


class Sink:
    def __init__(self):
        self.objects, self.attempts, self.crash, self.late = {}, [], None, {}
        self.ignore = False  # #1826: a provider that ignores If-None-Match

    async def keys(self):
        return sorted(self.objects)

    async def get(self, key):
        return self.objects[key]

    async def create(self, key, data):
        self.attempts.append(key)
        if (self.crash == 'late_data' and key.endswith('.ndjson')
                or self.crash == 'late_claim' and '/_batches/' in key):
            self.late[key] = data
            raise RuntimeError('unknown')
        if self.crash == 'collision' and key.endswith('.ndjson'):
            self.objects[key] = b'wrong'
            return False
        if self.crash == 'before':
            raise RuntimeError('crash')
        if key in self.objects and not self.ignore:
            return False
        self.objects[key] = data
        if self.crash == 'land_after_claim' and key in self.late:
            self.objects[key] = self.late.pop(key)  # A late PUT lands right after this create.
        if self.crash == 'after' or self.crash == 'after_data' and key.endswith('.ndjson'):
            raise RuntimeError('crash')
        return True


@pytest.mark.parametrize('crash', ['before','after','after_data'])
async def test_export_crash_resume_create_only_and_joint_chain(store, crash):
    sink = Sink()
    store.append_audit(event(2))
    first_hour = datetime(2026,11,2,20,30,tzinfo=timezone.utc)
    assert await AuditExporter(store,sink).export(now=first_hour) == ()
    sink.crash = crash
    with pytest.raises(RuntimeError, match='crash'):
        await AuditExporter(store,sink).export(shutdown=True)
    sink.crash = None
    await AuditExporter(store,sink).export(shutdown=True)
    store.append_audit(replace(event(3), at_utc='2026-11-02T21:00:00.000000Z'))
    await AuditExporter(store,sink).export(now=datetime(2026,11,2,22,tzinfo=timezone.utc))
    assert sorted(sink.objects) == ['_system/audit/2026-11-02/1-2.ndjson','_system/audit/2026-11-02/3-3.ndjson',
                                    '_system/audit/_batches/1.json','_system/audit/_batches/3.json']
    assert await AuditExporter(store,sink).export(shutdown=True) == ()
    with store._export_lock(), pytest.raises(StoreError, match='^conflict$'):
        await AuditExporter(store,sink).export(shutdown=True)
    assert await verify_store_and_exports(store,sink) == store.verify_audit()
    # Exports and live storage must agree; never hide an altered retained row.
    key = sorted(sink.objects)[0]
    original = sink.objects[key]
    sink.objects[key] = original.replace(b'"action":"test"', b'"action":"changed"',1)
    with pytest.raises(StoreError, match='^audit$'):
        await verify_store_and_exports(store,sink)
    sink.objects[key] = original
    del sink.objects[key]
    with pytest.raises(StoreError, match='^audit$'):
        await verify_store_and_exports(store,sink)
    assert len(_events(store)) == 3  # Export never prunes local/unexported evidence.


@pytest.mark.parametrize('prefix', ['_system/audit/', '_system/audit-namespaces/recovery-1/'])
async def test_storage_adapter_uses_exact_complete_io_and_never_overwrites(prefix, store):
    from types import SimpleNamespace
    from hivemind_authority.export import StorageAuditSink
    class Storage:
        data = {}
        async def list_exact_page(self,prefix,*,start_after,max_keys):
            assert prefix == expected_prefix and max_keys >= 1
            rows = [SimpleNamespace(key=k) for k in sorted(self.data) if k.startswith(prefix) and k > start_after]
            return tuple(rows[:max_keys]), len(rows) > max_keys
        async def read_exact_bytes(self,key,*,max_bytes):
            assert max_bytes == 32*1024*1024
            return self.data.get(key)
        def begin_conditional_put(self,key,content,*,max_bytes,content_type,if_none_match):
            assert if_none_match == '*' and content_type == 'application/x-ndjson'
            assert max_bytes == 32*1024*1024
            async def wait():
                if key in self.data:
                    raise RuntimeError('exact_io_condition_failed')
                self.data[key] = content
            return SimpleNamespace(wait_local=wait)
    expected_prefix = prefix
    sink = StorageAuditSink(Storage(), prefix=prefix)
    assert await sink.create(prefix + 'example',b'first') is True
    assert await sink.create(prefix + 'example',b'other') is False
    assert await sink.get(prefix + 'example') == b'first'
    assert await sink.keys() == [prefix + 'example']
    assert sink.storage.data == {prefix + 'example': b'first'}
    sink.storage.data.clear()
    await AuditExporter(store, sink).export(shutdown=True)
    assert all(key.startswith(prefix) for key in sink.storage.data)
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    with pytest.raises(StoreError, match='^input$'):
        await sink.create('_system/foreign/object', b'wrong')
    with pytest.raises(StoreError, match='^input$'):
        await sink.get('_system/foreign/object')


@pytest.mark.parametrize('prefix', ['', '_system/audit/nested/', '_system/audit-namespaces/../', '_system/other/'])
def test_storage_adapter_rejects_unsafe_or_overlapping_prefixes(prefix):
    from hivemind_authority.export import StorageAuditSink
    with pytest.raises(StoreError, match='^input$'):
        StorageAuditSink(None, prefix=prefix)


async def test_export_collision_between_listing_and_put_preserves_local_chain(store):
    sink = Sink()
    sink.crash = 'collision'
    with pytest.raises(StoreError,match='^audit$'):
        await AuditExporter(store,sink).export(shutdown=True)
    assert len(_events(store)) == 1 and store.store_version == 1
    assert store.verify_audit()


def test_changed_deployment_header_refuses_reads_writes_and_restore(authority_factory):
    from uuid import UUID
    store = authority_factory(DEPLOYMENT)
    image = store.snapshot()
    other = str(UUID(int=999))
    with store._session(True):
        store._db.execute('UPDATE deployment SET deployment_id=?',(other,))
    for operation in (lambda: store.read(None,lambda q: q.scan('users')),
                      lambda: store.transact(None,0,event(),lambda tx: None)):
        with pytest.raises(StoreError,match='^audit$'):
            operation()
    with pytest.raises(StoreError,match='^snapshot$'):
        store.restore(image)
    with store._session():
        assert store._db.execute('SELECT deployment_id FROM deployment').fetchone()[0] == other


def test_default_tenant_tampering_is_detected(store):
    from tests.test_authority_fake import OTHER
    store.transact(None, 1, event(2), lambda tx: tx.set_default_tenant(TENANT))
    with store._session(True):
        store._db.execute('UPDATE deployment SET default_tenant_id=? WHERE singleton=1', (OTHER,))
    with pytest.raises(StoreError, match='^audit$'):
        store.verify_audit()


async def test_default_tenant_survives_audit_checkpoint_and_restore(store, authority_factory):
    store.transact(None, 1, event(2), lambda tx: tx.set_default_tenant(TENANT))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    assert await exporter.prune(event(99, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now) == 2
    assert store.read(None, lambda q: q.default_tenant_id) == TENANT and store.verify_audit()
    restored = authority_factory(DEPLOYMENT)
    restored.restore(store.snapshot())
    assert restored.read(None, lambda q: q.default_tenant_id) == TENANT and restored.verify_audit()


async def test_auth_mode_epoch_survives_audit_checkpoint_and_restore(authority_factory):
    from hivemind_authority.install import bootstrap
    from tests.test_authority_fake import USER, AT
    store = authority_factory(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER,
              owner_email='owner@example.org', now=AT, audit=event(1, action='install'))
    store.transact(None, 1, event(2, action='authority.auth_mode'), lambda tx: tx.set_auth_mode('off'))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    pruned = await exporter.prune(event(99, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert pruned == 1 and pruned.retained_receipts == (2,)
    with store._session():
        assert store._checkpoint_metadata()['audit_anchor_at_utc'] == AT
    assert store.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch)) == ('off', 1) and store.verify_audit()
    restored = authority_factory(DEPLOYMENT)
    restored.restore(store.snapshot())
    assert restored.read(None, lambda q: (q.auth_mode, q.auth_mode_epoch)) == ('off', 1) and restored.verify_audit()
    with restored._session(True):
        restored._db.execute("UPDATE deployment SET audit_anchor_at_utc='2025-01-01T00:00:00.000000Z'")
    with pytest.raises(StoreError, match='^audit$'):
        restored.verify_audit()


@pytest.mark.parametrize('creator', ['local', 'agent'])
async def test_prune_keeps_preparation_proof_until_space_resolves(store, creator):
    from tests.test_authority_fake import AT, USER
    actor = 'local-actor' if creator == 'local' else USER
    prepare = event(42, action='space_prepare', actor_kind='system' if creator == 'local' else 'agent',
                    actor_id=actor, credential_kind='local_declared' if creator == 'local' else 'credential',
                    credential_id=actor, target_kind='space', target_id='partial')
    row = dict(space_id='partial', tenant_id=TENANT, owner_user_id=None, kind='common', created_at=AT,
               retired_at=None, status='preparing', status_changed_at=AT)
    store.transact(TENANT, 1, prepare, lambda q: q.put('spaces', row))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    result = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert 2 in result.retained_receipts
    assert any(e['event_id'] == prepare.event_id for e in _events(store))
    if creator == 'local':
        from live_mem.core.auth_spaces import _local_prepare_audit
        preparing = dict(store.read(TENANT, lambda q: q.get('spaces', ('partial',))))
        assert store.read(None, lambda q: _local_prepare_audit(q, preparing)) == prepare.event_id
    else:
        from hivemind_authority.repository import agent_prepare_event
        proof = store.read(None, lambda q: agent_prepare_event(q, 'partial', AT))
        assert (proof['actor_id'], proof['credential_id']) == (actor, actor)
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    at = '2027-03-02T00:00:00.000000Z'
    store.transact(TENANT, store.store_version, event(91, at_utc=at, action='space_activate'),
                   lambda q: q.put('spaces', dict(q.get('spaces', ('partial',))) | {'status': 'active', 'status_changed_at': at}))
    await exporter.export(shutdown=True)
    result = await exporter.prune(event(92, at_utc='2027-07-02T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 7, 2, tzinfo=timezone.utc))
    assert 2 not in result.retained_receipts and not any(e['event_id'] == prepare.event_id for e in _events(store))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_prune_pins_latest_mode_transition_until_the_next_change(authority_factory):
    from hivemind_authority.install import bootstrap
    from tests.test_authority_fake import AT, USER
    store = authority_factory(DEPLOYMENT)
    bootstrap(store, deployment_id=DEPLOYMENT, tenant_id=TENANT, user_id=USER, owner_email='owner@example.org',
              now=AT, audit=event(1, action='install'), auth_mode='off')
    transition = event(42, action='authority.auth_mode')
    store.transact(None, 1, transition, lambda tx: tx.set_auth_mode('on'))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    result = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    assert 2 in result.retained_receipts and any(e['event_id'] == transition.event_id for e in _events(store))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    at = '2027-03-02T00:00:00.000000Z'
    new = event(91, at_utc=at, action='authority.auth_mode')
    store.transact(None, store.store_version, new, lambda q: q.set_auth_mode('off'))
    await exporter.export(shutdown=True)
    result = await exporter.prune(event(92, at_utc='2027-07-02T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 7, 2, tzinfo=timezone.utc))
    assert 2 not in result.retained_receipts and not any(e['event_id'] == transition.event_id for e in _events(store))
    assert any(e['event_id'] == new.event_id for e in _events(store))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_prune_keeps_committed_short_proof_without_consumption_evidence(store):
    import json
    detail = dict(space_id='team', object_key='team/live/test.md', content_sha256='b'*64,
                  request_sha256='a'*64, content_bytes=10, space_incarnation='2026-11-02T20:00:00.000000Z')
    committed = event(42, action='short.write', target_kind='object', target_id='team/live/test.md', outcome='committed',
                      detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    store.append_audit(committed)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    result = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    assert 2 in result.retained_receipts
    assert any(row['event_id'] == committed.event_id for row in _events(store))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_prune_does_not_retain_ordinary_short_write(store):
    import json
    detail = dict(space_id='team', object_key='team/live/test.md', content_sha256='b'*64,
                  content_bytes=10, space_incarnation='2026-11-02T20:00:00.000000Z')
    ordinary = event(42, action='short.write', outcome='committed', detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    store.append_audit(ordinary)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    result = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    assert 2 not in result.retained_receipts
    assert not any(row['event_id'] == ordinary.event_id for row in _events(store))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


class _Pages:
    """Paged exact listing with counted calls; no ``list_exact_objects`` at all (#3748)."""
    def __init__(self, keys):
        from types import SimpleNamespace
        self.rows, self.calls = [SimpleNamespace(key=k) for k in sorted(keys)], []

    async def list_exact_page(self, prefix, *, start_after, max_keys):
        self.calls.append((prefix, start_after, max_keys))
        rows = [row for row in self.rows if row.key.startswith(prefix) and row.key > start_after]
        return tuple(rows[:max_keys]), len(rows) > max_keys


async def test_live_note_inventory_is_complete_paged_and_prefix_scoped(monkeypatch):
    from types import SimpleNamespace
    from hivemind_authority import export
    from hivemind_authority.export import StorageAuditSink
    monkeypatch.setattr(export, 'PAGE_KEYS', 4)
    notes = [f'team/live/{i:03}.md' for i in range(23)]
    storage = _Pages(notes + ['team/bank/x.md', 'teamx/live/a.md'])
    sink = StorageAuditSink(storage)
    assert await sink.live_notes('team') == frozenset(notes)
    assert {call[0] for call in storage.calls} == {'team/live/'} and len(storage.calls) == 6
    assert [call[1] for call in storage.calls[1:]] == notes[3:23:4]
    with pytest.raises(StoreError, match='^input$'):
        await sink.live_notes('../other')
    async def foreign(prefix, *, start_after, max_keys):
        return (SimpleNamespace(key='other/live/a.md'),), False
    storage.list_exact_page = foreign
    with pytest.raises(Exception, match='inventory'):
        await sink.live_notes('team')


async def test_audit_listing_has_no_object_ceiling(monkeypatch):
    from hivemind_authority import export
    from hivemind_authority.export import StorageAuditSink
    monkeypatch.setattr(export, 'PAGE_KEYS', 5)
    keys = [f'_system/audit/2026-12-15/{n}-{n}.ndjson' for n in range(1, 38)] + ['_system/other']
    storage = _Pages(keys)
    assert await StorageAuditSink(storage).keys() == sorted(keys[:-1])
    assert len(storage.calls) == 8
    async def backwards(prefix, *, start_after, max_keys):
        import asyncio
        from types import SimpleNamespace
        await asyncio.sleep(0)  # yield, so the deadline below can end a walk that never stops
        return (SimpleNamespace(key=prefix + 'a'),), True
    storage.list_exact_page = backwards
    import asyncio
    with pytest.raises(Exception, match='inventory'):  # refused, never an endless walk
        await asyncio.wait_for(StorageAuditSink(storage).keys(), 5)


def test_ambiguous_short_receipt_is_never_treated_as_consumed():
    from hivemind_authority.export import _short_receipt
    assert _short_receipt({'detail': '{"request_sha256":"' + 'a'*64 + '"}'}) is False
    assert _short_receipt({'detail': 'not json'}) is False


async def test_prune_releases_only_consumed_short_receipts(store, monkeypatch):
    import json
    def receipt(number, key):
        return event(number, action='short.write', target_kind='object', target_id=key, outcome='committed',
                     detail=json.dumps(dict(space_id='team', object_key=key, request_sha256='a'*64,
                                            content_sha256='b'*64, content_bytes=10,
                                            space_incarnation='2026-11-02T20:00:00.000000Z'),
                                       sort_keys=True, separators=(',', ':')))
    live, consumed = receipt(42, 'team/live/current.md'), receipt(43, 'team/live/consumed.md')
    fresh = replace(receipt(44, 'team/live/new.md'), at_utc='2027-03-02T00:00:00.000000Z')
    store.append_audit(live)
    store.append_audit(consumed)
    other = receipt(45, 'team/live/other.md')
    store.append_audit(other)
    sink = Sink()
    async def live_notes(space):
        assert space == 'team'
        # A note written after the LIST has a fresh audit row and cannot be
        # a candidate for this retention run, even though audit-only appends
        # do not increment the store version.
        store.append_audit(fresh)
        return {live.target_id, other.target_id}
    sink.live_notes = live_notes
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    result = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    assert set(result.retained_receipts) == {2, 4}
    events = _events(store)
    assert any(row['event_id'] == live.event_id for row in events)
    assert not any(row['event_id'] == consumed.event_id for row in events)
    assert any(row['event_id'] == fresh.event_id for row in events)
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    async def empty(space):
        assert space == 'team'
        return set()
    sink.live_notes = empty
    monkeypatch.setattr('hivemind_authority.export.MAX_PRUNE_ROWS', 1)
    result = await exporter.prune(event(91, at_utc='2027-03-03T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 3, 3, tzinfo=timezone.utc))
    assert result.more and len(result.retained_receipts) == 1
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    result = await exporter.prune(event(92, at_utc='2027-03-03T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 3, 3, tzinfo=timezone.utc))
    assert not result.more and not result.retained_receipts
    assert not any(row['event_id'] == live.event_id for row in _events(store))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_short_receipt_inventory_failure_does_not_prune(store):
    import json
    detail = dict(space_id='team', object_key='team/live/note.md', request_sha256='a'*64,
                  content_sha256='b'*64, content_bytes=10, space_incarnation='2026-11-02T20:00:00.000000Z')
    committed = event(42, action='short.write', outcome='committed', detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    store.append_audit(committed)
    sink = Sink()
    async def failed(_):
        raise RuntimeError('inventory unavailable')
    sink.live_notes = failed
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    before = _events(store)
    with pytest.raises(RuntimeError, match='inventory unavailable'):
        await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                             now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    assert _events(store) == before
    assert store.verify_audit()


async def test_prune_does_not_release_pinned_receipt_after_clock_regression(store):
    import json
    detail = dict(space_id='team', object_key='team/live/note.md', request_sha256='a'*64,
                  content_sha256='b'*64, content_bytes=10, space_incarnation='2026-11-02T20:00:00.000000Z')
    receipt = event(42, action='short.write', outcome='committed', detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    store.append_audit(receipt)
    sink = Sink()
    async def present(_): return {'team/live/note.md'}
    sink.live_notes = present
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                         now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    async def absent(_): return set()
    sink.live_notes = absent
    await exporter.prune(event(91, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                         now=datetime(2026, 11, 10, tzinfo=timezone.utc))
    assert any(row['event_id'] == receipt.event_id for row in _events(store))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_clock_regression_keeps_recently_settled_attempt_until_retention(store):
    import json
    from uuid import UUID, uuid5
    detail = dict(space_id='team', object_key='team/bank/example.md', content_sha256='b'*64, content_bytes=10,
                  space_incarnation='2026-11-02T20:00:00.000000Z', expected_prior_version=None, effect='put')
    committed = event(42, action='mid.write', outcome='committed',
                      detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    attempted = replace(committed, event_id=str(uuid5(UUID(committed.event_id), 'attempted')), outcome='attempted',
                        detail=json.dumps(detail | {'settles_event_id': committed.event_id}, sort_keys=True, separators=(',', ':')))
    store.append_audit(attempted)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                         now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    store.append_audit(replace(committed, at_utc='2027-03-02T00:00:00.000000Z'))
    await exporter.prune(event(91, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                         now=datetime(2026, 11, 10, tzinfo=timezone.utc))
    assert any(row['event_id'] == attempted.event_id for row in _events(store))


@pytest.mark.parametrize('mismatch', [False, True])
@pytest.mark.parametrize('outcome,explicit', [('uncertain', True), ('attempted', False), ('attempted', True)])
async def test_prune_pins_unsettled_uncertainty_until_committed(store, mismatch, outcome, explicit, monkeypatch):
    import json
    from uuid import UUID, uuid5
    committed = event(42, outcome='committed')
    detail = {'settles_event_id': committed.event_id} if explicit else {}
    uncertain = replace(committed, event_id=str(uuid5(UUID(committed.event_id), outcome)),
                        outcome=outcome, detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    store.append_audit(uncertain)
    other = event(43, outcome='committed')
    store.append_audit(replace(other, event_id=str(uuid5(UUID(other.event_id), 'attempted')),
                               outcome='attempted', detail='{"settles_event_id":"' + other.event_id + '"}'))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    first = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert set(first.retained_receipts) == {2, 3}
    with store._session():
        assert store._db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (uncertain.event_id,)).fetchone()
    store.append_audit(other)
    store.append_audit(replace(committed, actor_id='another-actor') if mismatch else committed)
    if not explicit:
        from hivemind_authority import export
        monkeypatch.setattr(export, 'AUDIT_PAGE', 1)
        mark = store.read(None, lambda q: export.settled_mark(store, None, pending_upto=3))
        assert committed.event_id in mark.links
    await exporter.export(shutdown=True)
    monkeypatch.setattr('hivemind_authority.export.MAX_PRUNE_ROWS', 1)
    batch = await exporter.prune(event(91, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert batch == 1 and batch.more is (not mismatch)
    if batch.more:
        assert await verify_store_and_exports(store, sink) == store.verify_audit()
        batch = await exporter.prune(event(92, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
        assert batch == 1 and not batch.more
    with store._session():
        retained = store._db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (uncertain.event_id,)).fetchone()
        assert bool(retained) is mismatch
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


@pytest.mark.parametrize('case', ['matching', 'wrong-actor', 'wrong-detail', 'wrong-event', 'earlier', 'uncertain', 'short', 'duplicate', 'id-veto'])
@pytest.mark.parametrize('action', ['mid.write'])
async def test_definitive_mid_refusal_settles_attempt_only_without_uncertainty(store, case, action, monkeypatch):
    import json
    from uuid import UUID, uuid5
    from hivemind_authority.export import unsettled_scopes
    base = event(42, action=action, outcome='committed', detail='{"space_id":"team"}')
    if case == 'short':
        base = replace(base, action='short.write')
    detail = json.dumps({'space_id': 'team', 'object_key': base.target_id, 'settles_event_id': base.event_id}, sort_keys=True, separators=(',', ':'))
    attempted = replace(base, event_id=str(uuid5(UUID(base.event_id), 'attempted')), outcome='attempted', detail=detail)
    refused = replace(base, event_id=str(uuid5(UUID(base.event_id), 'refused')), outcome='refused', detail=detail)
    if case == 'wrong-actor':
        refused = replace(refused, actor_id='another-actor')
    elif case == 'wrong-detail':
        refused = replace(refused, detail=json.dumps({'space_id': 'other', 'object_key': base.target_id, 'settles_event_id': base.event_id},
                                                     sort_keys=True, separators=(',', ':')))
    elif case == 'wrong-event':
        refused = replace(refused, detail=json.dumps({'space_id': 'team', 'object_key': base.target_id, 'settles_event_id': event(43).event_id},
                                                     sort_keys=True, separators=(',', ':')))
    if case == 'earlier':
        store.append_audit(refused)
    store.append_audit(attempted)
    if case == 'uncertain':
        store.append_audit(replace(base, event_id=str(uuid5(UUID(base.event_id), 'uncertain')),
                                   outcome='uncertain', detail=detail))
    if case != 'earlier':
        if case in ('wrong-actor', 'wrong-detail'):
            # Inject contradictory historical evidence without weakening the read-side guard.
            with monkeypatch.context() as corrupt:
                corrupt.setattr('hivemind_authority.audit.validate_memory_audit', lambda *args: None)
                store.append_audit(refused)
        else:
            store.append_audit(refused)
    if case in ('duplicate', 'id-veto'):
        # Contradictory legacy evidence. Only the derived id links the veto.
        with monkeypatch.context() as corrupt:
            corrupt.setattr('hivemind_authority.audit.validate_memory_audit', lambda *args: None)
            if case == 'duplicate':
                store.append_audit(replace(refused, event_id=event(44).event_id))
            else:
                store.append_audit(replace(base, event_id=str(uuid5(UUID(base.event_id), 'uncertain')),
                                           outcome='uncertain'))
    attempt_seq = next(row['seq'] for row in _events(store) if row['event_id'] == attempted.event_id)
    # The refusal and any veto may be beyond the next adoption boundary.
    from hivemind_authority.export import _pin_state
    monkeypatch.setattr('hivemind_authority.export.AUDIT_PAGE', 1)
    pins, settled, _ = store.read(None, lambda q: _pin_state(store, attempt_seq))
    assert (attempt_seq in dict(pins)) == (case != 'matching')
    assert (attempt_seq in settled) == (case == 'matching')
    pending = store.read(None, lambda q: unsettled_scopes(store, {'team'}))
    assert pending == (0 if case == 'matching' else 2 if case in ('uncertain', 'id-veto') else 1)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    result = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert (attempt_seq in result.retained_receipts) == (case != 'matching')
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


def test_malformed_settlement_link_stays_pinned(store):
    from hivemind_authority.export import _pin_state
    store.append_audit(event(2))
    with store._session(True) as db:
        # Simulate damaged history. The normal writer rejects this detail.
        db.execute("UPDATE audit_events SET outcome='attempted', detail=? WHERE seq=2",
                   (r'{"settles_event_id":"\ud800"}',))
    with store._session():
        pins, settled, _ = _pin_state(store, 2)
        assert 2 in dict(pins) and 2 not in settled


@pytest.mark.parametrize('arrival', ['names_pending', 'unrelated', 'authority_write'])
async def test_prune_rechecks_only_rows_added_after_its_pin_snapshot(store, monkeypatch, arrival):
    """#3187: prune pins in a read snapshot and never repeats that pass under the writer lock.

    #3433: an ordinary authority write that lands meanwhile only moves the
    store version; the commit retries cheaply instead of failing the job.
    """
    import json
    import threading
    from uuid import UUID, uuid5
    from hivemind_authority import export
    base = event(42, action='mid.write', outcome='committed', detail='{"space_id":"team"}')
    detail = json.dumps({'space_id': 'team', 'object_key': base.target_id, 'settles_event_id': base.event_id},
                        sort_keys=True, separators=(',', ':'))
    attempted = replace(base, event_id=str(uuid5(UUID(base.event_id), 'attempted')), outcome='attempted', detail=detail)
    store.append_audit(attempted)
    store.append_audit(replace(base, event_id=str(uuid5(UUID(base.event_id), 'refused')), outcome='refused', detail=detail))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    # A definitive refusal settled the attempt; a later uncertainty for the same
    # effect would make it unresolved again and must keep it.
    late = (replace(base, event_id=str(uuid5(UUID(base.event_id), 'uncertain')), outcome='uncertain',
                    at_utc='2027-03-02T00:00:00.000000Z', detail=detail) if arrival == 'names_pending'
            else event(43, at_utc='2027-03-02T00:00:00.000000Z'))
    writing, passes, transact, pin_state = threading.local(), [], store.transact, export._pin_state
    commits = []
    def arrive_then_transact(*args, **kwargs):
        if not commits:
            if arrival == 'authority_write':
                transact(TENANT, store.store_version, late, lambda tx: tx.put('groups', group()))
            else:
                store.append_audit(late)
        commits.append(args[1])
        writing.active = True
        try:
            return transact(*args, **kwargs)
        finally:
            writing.active = False
    def pin(*args, **kwargs):
        passes.append('write' if getattr(writing, 'active', False) else 'read')
        return pin_state(*args, **kwargs)
    monkeypatch.setattr(store, 'transact', arrive_then_transact)
    monkeypatch.setattr(export, '_pin_state', pin)
    prune = exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                           now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    if arrival == 'names_pending':
        with pytest.raises(StoreError, match='^conflict$'):
            await prune
    else:
        assert (await prune).checkpoint_seq > 0
    assert passes == ['read']
    # One commit, or one cheap retry after a version race; never a second pass.
    assert len(commits) == (2 if arrival == 'authority_write' else 1)
    kept = store.read(None, lambda q: q.audit_event(attempted.event_id))
    assert (kept is not None) == (arrival == 'names_pending')
    monkeypatch.setattr(store, 'transact', transact)
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


@pytest.mark.parametrize('history', ['pruned', 'rewritten'])
async def test_settlement_mark_refuses_a_history_changed_under_it(store, history):
    """#3187: a delta check is valid only on the exact history its snapshot read."""
    from hivemind_authority.export import settled_mark, settled_since
    store.append_audit(event(2))
    # The tail is recent, so the prune below keeps it and moves only the anchor.
    store.append_audit(event(3, at_utc='2027-03-02T00:00:00.000000Z'))
    mark = store.read(None, lambda q: settled_mark(q.store, {'team'}))
    if history == 'pruned':
        sink = Sink()
        exporter = AuditExporter(store, sink)
        await exporter.export(shutdown=True)
        await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                             now=datetime(2027, 3, 2, tzinfo=timezone.utc))
        assert store.read(None, lambda q: q.store._checkpoint_metadata()) != mark.anchor
        assert store.read(None, lambda q: q.audit_event(event(3).event_id)) is not None
    else:
        with store._session(True):
            store._db.execute("UPDATE audit_events SET hash=? WHERE seq=?", ('0' * 64, mark.seq))
    with store._session():
        with pytest.raises(StoreError, match='^conflict$'):
            settled_since(store, mark)


@pytest.mark.parametrize('chain_only', [False, True])
async def test_late_unknown_put_cannot_overlap_restarted_batch_after_new_events(store, tmp_path, chain_only):
    sink = Sink()
    store.append_audit(event(2))
    sink.crash = 'late_data'
    with pytest.raises(RuntimeError,match='unknown'):
        await AuditExporter(store,sink).export(shutdown=True)
    assert set(sink.late) == {'_system/audit/2026-11-02/1-2.ndjson'}
    # The previous request remains unresolved while the database grows in the same hour.
    store.append_audit(event(3))
    if chain_only:
        _checkpointed(store, tmp_path)
        store.verify_audit()
        sink.ignore = True  # A second reservation would overwrite the outstanding one.
    sink.crash = None
    await AuditExporter(store,sink).export(shutdown=True)
    for key,data in sink.late.items():
        sink.objects.setdefault(key,data)  # The old conditional PUT eventually completes.
    assert sorted(k for k in sink.objects if k.endswith('.ndjson')) == [
        '_system/audit/2026-11-02/1-2.ndjson','_system/audit/2026-11-02/3-3.ndjson']
    assert await verify_store_and_exports(store,sink) == store.verify_audit()


async def test_late_claim_and_data_from_another_exporter_only_duplicate_identical_rows(store):
    """#1827 (F2 of PR #1834): without provider conditions, exporters of separate processes can race on one claim.

    Each export uses a fresh exporter, as maintenance_cli, a snapshot seed or a restarted Core do.
    """
    sink = Sink()
    sink.ignore = True
    store.append_audit(event(2))
    sink.crash = 'late_claim'
    with pytest.raises(RuntimeError, match='unknown'):
        await AuditExporter(store, sink).export(shutdown=True)  # claim 1-2, outcome unknown
    old_claim = dict(sink.late)
    sink.late.clear()
    store.append_audit(event(3))
    sink.crash = 'late_data'
    with pytest.raises(RuntimeError, match='unknown'):
        await AuditExporter(store, sink).export(shutdown=True)  # replacement claim 1-3, data 1-3 delayed
    late_data = dict(sink.late)
    assert set(late_data) == {'_system/audit/2026-11-02/1-3.ndjson'}
    sink.objects.update(old_claim)  # the old claim lands over the replacement
    sink.crash = None
    await AuditExporter(store, sink).export(shutdown=True)
    sink.objects.update(late_data)  # the delayed data lands last
    assert sorted(k for k in sink.objects if k.endswith('.ndjson')) == [
        '_system/audit/2026-11-02/1-2.ndjson', '_system/audit/2026-11-02/1-3.ndjson',
        '_system/audit/2026-11-02/3-3.ndjson']
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    assert await AuditExporter(store, sink).export(shutdown=True) == ()
    # A duplicated row is accepted only when identical, whichever copy is read first.
    for key in ('_system/audit/2026-11-02/1-2.ndjson', '_system/audit/2026-11-02/1-3.ndjson'):
        original = sink.objects[key]
        sink.objects[key] = original.replace(b'"action":"test"', b'"action":"changed"', 1)
        assert sink.objects[key] != original
        with pytest.raises(StoreError, match='^audit$'):
            await verify_store_and_exports(store, sink)
        sink.objects[key] = original


async def test_late_larger_claim_over_an_exported_batch_does_not_block_export(store):
    """#1827: a claim computed with more rows lands after the batch of the smaller claim was written."""
    sink = Sink()
    sink.ignore = True
    store.append_audit(event(2))
    sink.crash = 'late_claim'
    with pytest.raises(RuntimeError, match='unknown'):
        await AuditExporter(store, sink).export(shutdown=True)  # claim 1-2 still in flight
    small = dict(sink.late)
    sink.late.clear()
    store.append_audit(event(3))
    with pytest.raises(RuntimeError, match='unknown'):
        await AuditExporter(store, sink).export(shutdown=True)  # claim 1-3, also in flight
    large = dict(sink.late)
    assert small.keys() == large.keys() and small != large
    sink.objects.update(small)  # the smaller claim lands and its batch is written
    sink.crash = 'after_data'
    with pytest.raises(RuntimeError, match='crash'):
        await AuditExporter(store, sink).export(shutdown=True)
    assert '_system/audit/2026-11-02/1-2.ndjson' in sink.objects
    sink.objects.update(large)  # the larger claim lands over the exported batch
    sink.crash = None
    assert await AuditExporter(store, sink).export(shutdown=True) == ('_system/audit/2026-11-02/3-3.ndjson',)
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_claim_is_owned_only_when_its_exact_bytes_read_back(store):
    """#1826: a provider's create success is not ownership; the claim present on the key wins."""
    sink = Sink()
    sink.ignore = True
    exporter = AuditExporter(store, sink)
    store.append_audit(event(2))
    sink.crash = 'late_claim'
    with pytest.raises(RuntimeError, match='unknown'):
        await exporter.export(shutdown=True)
    store.append_audit(event(3))
    sink.crash = 'land_after_claim'
    await exporter.export(shutdown=True)
    assert sorted(k for k in sink.objects if k.endswith('.ndjson')) == [
        '_system/audit/2026-11-02/1-2.ndjson', '_system/audit/2026-11-02/3-3.ndjson']
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_retention_checkpoint_prunes_only_exported_prefix_and_restores(store, authority_factory):
    from hivemind_authority.loader import SnapshotLoader
    from hivemind_authority.sqlite import SQLiteAuthority
    sink = Sink()
    exporter = AuditExporter(store,sink)
    store.append_audit(event(2))
    await exporter.export(shutdown=True)
    store.append_audit(event(3))  # Old, but unexported: must remain.
    young = event(7, at_utc='2027-02-01T00:00:00.000000Z')
    store.append_audit(young)  # A 29-day-old receipt remains within the 90-day retention.
    now = datetime(2027,3,2,tzinfo=timezone.utc)
    prune = event(99,at_utc='2027-03-02T00:00:00.000000Z',action='audit.prune')
    assert await exporter.prune(prune,now=now) == 2
    assert [r['seq'] for r in _events(store)] == [3,4,5]
    assert store.read(None, lambda q: q.audit_event(event(2).event_id)) is None
    assert store.read(None, lambda q: q.audit_event(event(3).event_id))['event_id'] == event(3).event_id
    assert store.read(None, lambda q: q.audit_event(young.event_id))['event_id'] == young.event_id
    assert store.store_version == 2  # Exactly one version-changing maintenance command.
    assert _events(store)[-1]['event_id'] == prune.event_id
    assert await verify_store_and_exports(store,sink) == store.verify_audit()
    if store.dialect == 'sqlite':
        reopened = SQLiteAuthority(store.path,DEPLOYMENT)
    else:
        from hivemind_authority.postgres import PostgresAuthority
        reopened = PostgresAuthority(store._dsn,DEPLOYMENT,schema=store.schema,pg_dump=store.pg_dump)
    try:
        assert reopened.verify_audit() == store.verify_audit()
        image = reopened.snapshot()
        restored = authority_factory(DEPLOYMENT)
        restored.restore(image)
        assert SnapshotLoader(restored).load().tables == SnapshotLoader(store).load().tables
        assert restored.verify_audit() == store.verify_audit()
        if store.dialect == 'sqlite':
            assert restored.snapshot().data == image.data
    finally:
        reopened.close()
    # The unexported event was not pruned; exporting it permits the next prefix advance.
    await exporter.export(shutdown=True)
    assert await exporter.prune(event(100,at_utc=prune.at_utc,action='audit.prune'),now=now) == 1
    assert [r['seq'] for r in _events(store)] == [4,5,6]
    assert store.read(None, lambda q: q.audit_event(event(3).event_id)) is None
    assert store.read(None, lambda q: q.audit_event(young.event_id))['event_id'] == young.event_id
    assert await verify_store_and_exports(store,sink) == store.verify_audit()
    with store._session(True):
        store._db.execute("UPDATE deployment SET audit_anchor_digest='ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff'")
    with pytest.raises(StoreError,match='^audit$'):
        store.verify_audit()


async def test_retention_checkpoint_failure_leaves_local_audit_intact(store, monkeypatch):
    sink = Sink()
    exporter = AuditExporter(store,sink)
    await exporter.export(shutdown=True)
    now = datetime(2027,3,2,tzinfo=timezone.utc)
    audit = event(99,at_utc='2027-03-02T00:00:00.000000Z',action='audit.prune')
    before = store.verify_audit()
    sink.crash = 'before'
    with pytest.raises(RuntimeError,match='crash'):
        await exporter.prune(audit,now=now)
    assert store.verify_audit() == before and store.store_version == 1
    sink.crash = None
    original = store._append
    monkeypatch.setattr(store,'_append',lambda *args:None)
    with pytest.raises(StoreError,match='^audit$'):
        await exporter.prune(audit,now=now)
    assert [r['seq'] for r in _events(store)] == [1]
    assert store.verify_audit() == before and store.store_version == 1
    monkeypatch.setattr(store,'_append',original)
    assert await exporter.prune(audit,now=now) == 1
    assert await verify_store_and_exports(store,sink) == store.verify_audit()


async def test_retention_preserves_audit_rows_referenced_by_publication_receipts(store, authority_factory):
    from uuid import UUID
    from tests.test_authority_fake import USER, AGENT, AT
    publication = str(UUID(int=300))
    def publish(tx):
        for name,kind,owner in [('personal','personal',USER),('team','common',None)]:
            tx.put('spaces',dict(space_id=name,tenant_id=TENANT,owner_user_id=owner,kind=kind,created_at=AT,status_changed_at=AT,retired_at=None, status='active'))
        tx.put('publications',dict(publication_id=publication,tenant_id=TENANT,source_space_id='personal',owner_user_id=USER,
            author_agent_id=AGENT,destination_space_id='team',revision=1,state='completed',record_version=1,
            confirmed_by=USER,submitted_at=AT,approved_by=USER,receipt_event_id=event().event_id))
        tx.put('publication_revisions',dict(publication_id=publication,revision=1,tenant_id=TENANT,payload_sha256='a'*64,
            snapshot_ref='immutable/pin',destination_space_id='team',created_at=AT))
    store.transact(TENANT,1,event(2),publish)
    sink = Sink()
    exporter = AuditExporter(store,sink)
    await exporter.export(shutdown=True)
    now = datetime(2027,3,2,tzinfo=timezone.utc)
    result = await exporter.prune(event(99,at_utc='2027-03-02T00:00:00.000000Z',action='audit.prune'),now=now)
    assert result == 1 and result.checkpoint_seq == 2 and result.retained_receipts == (1,)
    assert [r['seq'] for r in _events(store)] == [1,3]  # Retain the receipt, prune later old events.
    assert store.store_version == 3
    assert await verify_store_and_exports(store,sink) == store.verify_audit()
    image = store.snapshot()
    restored = authority_factory(DEPLOYMENT)
    restored.restore(image)
    assert restored.verify_audit() == store.verify_audit()
    assert await verify_store_and_exports(restored,sink) == restored.verify_audit()
    with store._session(True):
        original = store._db.execute('SELECT hash FROM audit_events WHERE seq=1').fetchone()[0]
        store._db.execute("UPDATE audit_events SET hash=? WHERE seq=1",('f'*64,))
    with pytest.raises(StoreError,match='^audit$'):
        store.verify_audit()
    with store._session(True):
        store._db.execute('UPDATE audit_events SET hash=? WHERE seq=1',(original,))
    await exporter.export(shutdown=True)
    assert await exporter.prune(event(100,at_utc='2027-07-02T00:00:00.000000Z',action='audit.prune'),
                                now=datetime(2027,7,2,tzinfo=timezone.utc)) == 1
    assert [r['seq'] for r in _events(store)] == [1,4]
    assert await verify_store_and_exports(store,sink) == store.verify_audit()
    def move_receipt(tx):
        record = tx.get('publications',(publication,))
        tx.put('publications',dict(record) | {'receipt_event_id':event(100).event_id})
    store.transact(TENANT,4,event(101,at_utc='2027-07-02T00:00:00.000000Z'),move_receipt)
    result = await exporter.prune(event(102,at_utc='2027-07-02T00:00:00.000000Z',action='audit.prune'),
                                  now=datetime(2027,7,2,tzinfo=timezone.utc))
    assert result == 1 and result.checkpoint_seq == 3 and result.retained_receipts == ()
    assert [r['seq'] for r in _events(store)] == [4,5,6]
    assert await verify_store_and_exports(store,sink) == store.verify_audit()


@pytest.mark.parametrize('closure', ['recovered', 'superseded'])
async def test_retention_preserves_unfinished_mesh_admission_until_reconciled(store, authority_factory, closure):
    """Publication pinning cannot prove the separate space admission reference."""
    from tests.test_authority_fake import AT
    admission = event(2, action='mesh.accept.admit', target_kind='space', target_id='meshspace', outcome='admitted',
        detail=json.dumps(dict(space_id='meshspace', space_incarnation=AT), sort_keys=True, separators=(',', ':')))
    space = dict(space_id='meshspace', tenant_id=TENANT, owner_user_id=None, kind='common',
        created_at=AT, status_changed_at=AT, retired_at=None, status='active', mesh_bound=1,
        mesh_transition_id=admission.event_id)
    store.transact(TENANT, 1, admission, lambda q: q.put('spaces', space))
    replacement = event(3, action='mesh.accept.admit', target_kind='space', target_id='meshspace', outcome='admitted',
        detail=json.dumps(dict(space_id='meshspace', space_incarnation=AT), sort_keys=True, separators=(',', ':')))
    with pytest.raises(StoreError, match='constraint'):
        store.transact(TENANT, store.store_version, replacement,
            lambda q: q.put('spaces', space | {'mesh_transition_id': replacement.event_id}))
    assert store.read(TENANT, lambda q: q.get('spaces', ('meshspace',)))['mesh_transition_id'] == admission.event_id
    attempt = event(3, action='mesh.recovery.attempt', target_kind='space', target_id='meshspace', outcome='attempted',
        detail=json.dumps(dict(space_id='meshspace', space_incarnation=AT, settles_event_id=admission.event_id), sort_keys=True, separators=(',', ':')))
    store.append_audit(attempt)
    sink, now = Sink(), datetime(2027, 3, 2, tzinfo=timezone.utc)
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    result = await exporter.prune(event(99, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert result == 1 and result.retained_receipts == (2, 3)
    assert store.read(None, lambda q: q.audit_event(admission.event_id))['outcome'] == 'admitted'
    restored = authority_factory(DEPLOYMENT)
    restored.restore(store.snapshot())
    assert restored.read(TENANT, lambda q: q.get('spaces', ('meshspace',)))['mesh_transition_id'] == admission.event_id
    assert await verify_store_and_exports(restored, sink) == restored.verify_audit()
    pending = admission.event_id
    if closure == 'superseded':
        replacement = event(100, at_utc='2027-03-02T00:00:00.000000Z', action='mesh.cancel.admit', outcome='admitted',
            target_kind='space', target_id='meshspace',
            detail=json.dumps(dict(space_id='meshspace', space_incarnation=AT, supersedes_event_id=pending), sort_keys=True, separators=(',', ':')))
        store.transact(TENANT, store.store_version, replacement,
            lambda q: q.put('spaces', space | {'mesh_transition_id': replacement.event_id}))
        pending = replacement.event_id
    completed = event(101, at_utc='2027-03-02T00:00:00.000000Z',
        action='mesh.recovery.reconcile' if closure == 'recovered' else 'mesh.cancel.reconcile', outcome='committed',
        target_kind='space', target_id='meshspace',
        detail=json.dumps(dict(space_id='meshspace', space_incarnation=AT, settles_event_id=pending), sort_keys=True, separators=(',', ':')))
    store.transact(TENANT, store.store_version, completed, lambda q: q.put('spaces', space | {'mesh_transition_id': None}))
    result = await exporter.prune(event(102, at_utc=completed.at_utc, action='audit.prune'), now=now)
    assert result == 2 and result.retained_receipts == ()
    assert store.read(None, lambda q: q.audit_event(attempt.event_id)) is None
    assert store.read(None, lambda q: q.audit_event(admission.event_id)) is None
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_postgres_async_close_allows_export_to_drain(store):
    if store.dialect != 'postgres':
        pytest.skip('Postgres driver-loop close boundary')
    import asyncio
    started, release = asyncio.Event(), asyncio.Event()
    sink = Sink()
    original = sink.create
    async def paused(key, data):
        started.set()
        await release.wait()
        return await original(key,data)
    sink.create = paused
    exporting = asyncio.create_task(AuditExporter(store,sink).export(shutdown=True))
    await asyncio.wait_for(started.wait(),5)
    with pytest.raises(StoreError,match='^conflict$'):
        store.close()  # Blocking the exporter event loop must refuse before closing admission.
    closing = asyncio.create_task(store.aclose())
    try:
        def closing_started():
            with store._lifecycle:
                return store._lifecycle.wait_for(lambda:store._closing,timeout=2)
        assert await asyncio.to_thread(closing_started)
        assert not closing.done()
        release.set()
        assert await asyncio.wait_for(exporting,5)
        await asyncio.wait_for(closing,5)
    finally:
        release.set()
    assert not store._thread.is_alive()


async def test_prune_keeps_unresolved_worker_attempt_for_restart(store):
    import json
    from uuid import UUID, uuid5
    from hivemind_authority.jobs import JobRepository
    from tests.test_authority_fake import AT
    space = dict(space_id='team', tenant_id=TENANT, owner_user_id=None, kind='common',
                 created_at=AT, status_changed_at=AT, retired_at=None, status='active')
    store.transact(TENANT, 1, event(900), lambda tx: tx.put('spaces', space))
    jobs = JobRepository(store)
    jobs.enqueue(TENANT, 'pending-job', 'team', 'consolidation', {}, AT)
    jobs.acquire_worker('old', AT, lease_seconds=60, quarantine_seconds=40)
    jobs.claim(TENANT, 'old', AT, lease_seconds=60)
    parent = str(UUID(int=901))
    detail = dict(settles_event_id=parent, content_sha256='a' * 64, content_bytes=4,
                  effect='put', job_id='pending-job', job_term=1, worker_id='old', worker_term=1)
    attempt = replace(event(902, action='mid.write', outcome='attempted', detail=json.dumps(detail)),
                      event_id=str(uuid5(UUID(parent), 'attempted')))
    store.append_audit(attempt, fence=('pending-job', 1, 'old', 1))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    await exporter.prune(event(903, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                         now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    assert store.read(None, lambda q: q.audit_event(attempt.event_id)) is not None
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


# #3433: the verification checkpoint. Search recorded before adding these
# (rg 'checkpoint|_verify_current|verify_audit' tests/): the existing tests
# cover the prune anchor ("retention checkpoint") and full-chain corruption,
# never a start point recorded beside the store, so they are new cases; the
# prune convergence cases extend #3187's test below.
def _checkpointed(store, tmp_path, clock=None):
    from pathlib import Path
    clock = clock if clock is not None else [datetime(2026, 12, 4, 12, tzinfo=timezone.utc)]
    store._checkpoint_path = Path(tmp_path) / ('verified-' + store.dialect + '.json')
    store._verification_clock = lambda: clock[0]
    return clock


def _hashed(monkeypatch):
    """Count the audit rows a verification replays (each one is validated once)."""
    from hivemind_authority import audit
    count, validate = [0], audit.validate_audit
    def counted(value):
        count[0] += 1
        return validate(value)
    monkeypatch.setattr(audit, 'validate_audit', counted)
    def replayed(call):
        count[0] = 0
        result = call()
        return result, count[0]
    return replayed


def test_checkpoint_shortens_the_replay_and_full_verification_still_sees_old_damage(store, tmp_path, monkeypatch):
    import os
    import stat
    from datetime import timedelta
    clock = _checkpointed(store, tmp_path)
    for n in range(2, 12):
        store.append_audit(event(n))
    replayed = _hashed(monkeypatch)
    head, rows = replayed(store.verify_audit)
    assert rows == 11 and head == _events(store)[-1]['hash']
    assert stat.S_IMODE(os.stat(store._checkpoint_path).st_mode) == 0o600
    store.transact(TENANT, 1, event(12), lambda tx: tx.put('groups', group()))
    store.append_audit(event(13))
    head, rows = replayed(store.verify_audit)
    assert rows == 2 and head == verify_chain(DEPLOYMENT, _events(store))[0]
    # Every check other than the replay still runs: a live row changed outside
    # the chain fails closed at once.
    with store._session(True):
        store._db.execute("UPDATE groups SET name='tampered'")
    with pytest.raises(StoreError, match='^audit$'):
        store.verify_audit()
    with store._session(True):
        store._db.execute("UPDATE groups SET name=?", (group()['name'],))
    assert store.verify_audit() == head
    # The accepted trade-off: damage below the checkpoint waits for the full pass,
    # which never uses the checkpoint, or for the checkpoint to expire.
    with store._session(True):
        store._db.execute("UPDATE audit_events SET action='tampered' WHERE seq=3")
    assert store.verify_audit() == head
    with pytest.raises(StoreError, match='^audit$'):
        store.verify_audit(full=True)
    clock[0] += timedelta(hours=23)
    with pytest.raises(StoreError, match='^audit$'):
        store.verify_audit()


@pytest.mark.parametrize('where', ['checkpoint_row', 'after'])
def test_checkpoint_never_accepts_damage_at_or_after_its_row(store, tmp_path, where):
    _checkpointed(store, tmp_path)
    for n in range(2, 6):
        store.append_audit(event(n))
    store.verify_audit()
    store.append_audit(event(6))
    with store._session(True):
        store._db.execute("UPDATE audit_events SET action='tampered' WHERE seq=?", (5 if where == 'checkpoint_row' else 6,))
    with pytest.raises(StoreError, match='^audit$'):
        store.verify_audit()


@pytest.mark.parametrize('case', ['missing', 'not_json', 'not_canonical', 'digest', 'deployment', 'store',
                                  'future', 'expired', 'projection', 'ahead', 'anchor_moved', 'symlink', 'directory',
                                  'fifo'])
def test_unusable_checkpoint_means_a_full_replay(store, tmp_path, monkeypatch, case):
    import os
    from datetime import timedelta
    from types import SimpleNamespace
    from hivemind_authority import checkpoint
    clock = _checkpointed(store, tmp_path)
    for n in range(2, 8):
        store.append_audit(event(n))
    store.verify_audit()
    target = store._checkpoint_path
    record = json.loads(target.read_bytes())
    def seal(chain, *, deployment=DEPLOYMENT, kind=None):
        other = SimpleNamespace(deployment_id=deployment, dialect=store.dialect, schema=getattr(store, 'schema', None))
        body = checkpoint._seal(other, chain, record['exports'])
        if kind is not None:
            body = checkpoint._seal(other, chain, record['exports']) | {'store': kind}
            body['digest'] = checkpoint._digest(['verification-checkpoint', {k: v for k, v in body.items() if k != 'digest'}])
        target.write_bytes(checkpoint._encode(body))
    if case == 'missing':
        target.unlink()
    elif case == 'not_json':
        target.write_bytes(b'{')
    elif case == 'not_canonical':
        target.write_bytes(json.dumps(record, indent=1).encode())
    elif case == 'digest':
        target.write_bytes(checkpoint._encode(record | {'chain': record['chain'] | {'seq': 8}}))
    elif case == 'deployment':
        seal(record['chain'], deployment=TENANT)
    elif case == 'store':
        seal(record['chain'], kind='postgres:other' if store.dialect == 'sqlite' else 'sqlite')
    elif case == 'future':
        seal(record['chain'] | {'verified_at': checkpoint.utc(clock[0] + timedelta(minutes=6))})
    elif case == 'expired':
        clock[0] += timedelta(hours=23)
    elif case == 'projection':
        seal(record['chain'] | {'rows': [['groups', [TENANT, 'x'], 'a' * 64]]})
    elif case == 'ahead':
        seal(record['chain'] | {'seq': 9})
    elif case == 'anchor_moved':
        seal(record['chain'] | {'anchor_seq': 1})
    elif case == 'symlink':
        real = tmp_path / 'real.json'
        real.write_bytes(target.read_bytes())
        target.unlink()
        os.symlink(real, target)
    elif case == 'fifo':
        target.unlink()
        os.mkfifo(target)
    else:
        target.unlink()
        target.mkdir()
    store.append_audit(event(8))
    replayed = _hashed(monkeypatch)
    head, rows = replayed(store.verify_audit)
    assert rows == 8 and head == _events(store)[-1]['hash']
    if case not in ('directory', 'fifo'):
        # The full replay recorded a fresh, usable checkpoint in its place.
        store.append_audit(event(9))
        assert replayed(store.verify_audit)[1] == 1


def test_start_replay_cost_depends_on_new_events_not_on_trail_length(authority_factory, tmp_path, monkeypatch):
    """#3433 criterion 1: with a checkpoint, a start hashes only the events added since."""
    replayed = _hashed(monkeypatch)
    costs = []
    for size in (20, 200):
        store = authority_factory(DEPLOYMENT)
        store.transact(None, 0, event(), lambda tx: None)
        for n in range(2, size + 1):
            store.append_audit(event(n))
        _checkpointed(store, tmp_path / str(size))
        (tmp_path / str(size)).mkdir()
        assert replayed(store.verify_audit)[1] == size
        for n in range(size + 1, size + 6):
            store.append_audit(event(n))
        costs.append(replayed(store.verify_audit)[1])
        assert replayed(lambda: store.verify_audit(full=True))[1] == size + 5
    assert costs == [5, 5]


async def test_prune_refuses_a_pin_relevant_table_change_under_its_snapshot(store, monkeypatch):
    """#3433: the commit re-proves, under the writer lock, the pins its snapshot read from tables."""
    from uuid import UUID
    from tests.test_authority_fake import USER, AGENT, AT
    publication = str(UUID(int=300))
    def publish(tx):
        for name, kind, owner in [('personal', 'personal', USER), ('team', 'common', None)]:
            tx.put('spaces', dict(space_id=name, tenant_id=TENANT, owner_user_id=owner, kind=kind, created_at=AT,
                                  status_changed_at=AT, retired_at=None, status='active'))
        tx.put('publications', dict(publication_id=publication, tenant_id=TENANT, source_space_id='personal',
            owner_user_id=USER, author_agent_id=AGENT, destination_space_id='team', revision=1, state='completed',
            record_version=1, confirmed_by=USER, submitted_at=AT, approved_by=USER, receipt_event_id=event().event_id))
        tx.put('publication_revisions', dict(publication_id=publication, revision=1, tenant_id=TENANT,
            payload_sha256='a'*64, snapshot_ref='immutable/pin', destination_space_id='team', created_at=AT))
    store.transact(TENANT, 1, event(2), publish)
    store.append_audit(event(3))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    transact, commits = store.transact, []
    def move_then_transact(*args, **kwargs):
        if not commits:
            def move(tx):
                record = tx.get('publications', (publication,))
                tx.put('publications', dict(record) | {'receipt_event_id': event(3).event_id})
            transact(TENANT, store.store_version, event(4, at_utc='2027-03-02T00:00:00.000000Z'), move)
        commits.append(args[1])
        return transact(*args, **kwargs)
    monkeypatch.setattr(store, 'transact', move_then_transact)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    with pytest.raises(StoreError, match='^conflict$'):
        await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    # The version race was retried once; the changed pin was then refused, not retried.
    assert len(commits) == 2
    assert [r['seq'] for r in _events(store)] == [1, 2, 3, 4]
    monkeypatch.setattr(store, 'transact', transact)
    result = await exporter.prune(event(91, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert result.retained_receipts == (3,) and [r['seq'] for r in _events(store)] == [3, 4, 5]
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_window_prune_rereads_what_it_drops_and_full_verification_reads_the_rest(store, tmp_path, monkeypatch):
    """#3433: after a full export verification, export and prune read only what follows it,
    except that a prune re-reads every object covering the rows it deletes."""
    _checkpointed(store, tmp_path)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    for n in range(2, 6):
        store.append_audit(event(n))
    await exporter.export(shutdown=True)
    old = next(key for key in sink.objects if key.endswith('/1-5.ndjson'))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    for n in range(6, 9):
        store.append_audit(event(n, at_utc='2027-03-01T00:00:00.000000Z'))
    reads, get = [], sink.get
    async def counted(key):
        reads.append(key)
        return await get(key)
    monkeypatch.setattr(sink, 'get', counted)
    await exporter.export(shutdown=True)
    assert old not in reads and any(key.endswith('/6-8.ndjson') for key in sink.objects)
    # Any change to the set of objects the checkpoint covers means a full assembly,
    # which reads them all: here a second, altered copy of the verified range.
    stray = old.rsplit('/', 2)[0] + '/2026-11-03/1-5.ndjson'
    sink.objects[stray] = sink.objects[old].replace(b'"action":"test"', b'"action":"tampered"', 1)
    with pytest.raises(StoreError, match='^audit$'):
        await exporter.export(shutdown=True)
    del sink.objects[stray]
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    original = sink.objects[old]
    sink.objects[old] = original.replace(b'"action":"test"', b'"action":"tampered"', 1)
    reads.clear()
    with pytest.raises(StoreError, match='^audit$'):
        await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert old in reads and [r['seq'] for r in _events(store)] == list(range(1, 9))
    sink.objects[old] = original
    assert await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now) == 5
    assert [r['seq'] for r in _events(store)] == [6, 7, 8, 9]
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    # The accepted trade-off: an object below the verified prefix is not reread
    # by the hourly export, only by the full verification.
    sink.objects[old] = original.replace(b'"action":"test"', b'"action":"tampered"', 1)
    await exporter.export(shutdown=True)
    with pytest.raises(StoreError, match='^audit$'):
        await verify_store_and_exports(store, sink)


def test_restore_verifies_in_full_even_beside_a_usable_checkpoint(store, authority_factory, tmp_path):
    clock = _checkpointed(store, tmp_path)
    for n in range(2, 6):
        store.append_audit(event(n))
    store.verify_audit()
    with store._session(True):
        store._db.execute("UPDATE audit_events SET action='tampered' WHERE seq=3")
    image = store.snapshot()  # The accepted trade-off: a snapshot replays from the checkpoint.
    restored = authority_factory(DEPLOYMENT)
    restored._checkpoint_path, restored._verification_clock = store._checkpoint_path, lambda: clock[0]
    with pytest.raises(StoreError, match='^snapshot$'):
        restored.restore(image)
    assert restored.store_version == 0


async def test_window_prune_rereads_the_exports_of_the_pins_it_releases(store, tmp_path):
    """#3433 round 1: a prune also deletes old retained rows whose pins it releases;
    their export objects lie inside the verified prefix and must be re-read first."""
    from uuid import UUID
    from tests.test_authority_fake import USER, AGENT, AT
    _checkpointed(store, tmp_path)
    publication = str(UUID(int=300))
    def publish(tx):
        for name, kind, owner in [('personal', 'personal', USER), ('team', 'common', None)]:
            tx.put('spaces', dict(space_id=name, tenant_id=TENANT, owner_user_id=owner, kind=kind, created_at=AT,
                                  status_changed_at=AT, retired_at=None, status='active'))
        tx.put('publications', dict(publication_id=publication, tenant_id=TENANT, source_space_id='personal',
            owner_user_id=USER, author_agent_id=AGENT, destination_space_id='team', revision=1, state='completed',
            record_version=1, confirmed_by=USER, submitted_at=AT, approved_by=USER, receipt_event_id=event().event_id))
        tx.put('publication_revisions', dict(publication_id=publication, revision=1, tenant_id=TENANT,
            payload_sha256='a'*64, snapshot_ref='immutable/pin', destination_space_id='team', created_at=AT))
    store.transact(TENANT, 1, event(2), publish)
    store.append_audit(event(3))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    old = next(key for key in sink.objects if key.endswith('/1-3.ndjson'))
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    now, at = datetime(2027, 3, 2, tzinfo=timezone.utc), '2027-03-02T00:00:00.000000Z'
    result = await exporter.prune(event(90, at_utc=at, action='audit.prune'), now=now)
    assert result.retained_receipts == (1,) and [r['seq'] for r in _events(store)] == [1, 4]
    def move(tx):
        record = tx.get('publications', (publication,))
        tx.put('publications', dict(record) | {'receipt_event_id': event(90).event_id})
    store.transact(TENANT, store.store_version, event(91, at_utc=at), move)
    await exporter.export(shutdown=True)
    original = sink.objects[old]
    sink.objects[old] = original.replace(b'"action":"test"', b'"action":"tampered"', 1)
    with pytest.raises(StoreError, match='^audit$'):
        await exporter.prune(event(92, at_utc=at, action='audit.prune'), now=now)
    assert [r['seq'] for r in _events(store)] == [1, 4, 5]
    sink.objects[old] = original
    result = await exporter.prune(event(92, at_utc=at, action='audit.prune'), now=now)
    assert result.retained_receipts == () and [r['seq'] for r in _events(store)] == [4, 5, 6]
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


def test_export_selection_matches_a_brute_force_scan_at_listing_scale():
    """#3433 round 2: overlap selection is one binary search per object."""
    import random
    import re
    from hivemind_authority.export import PREFIX, _DATA_KEY, _covering
    pattern = re.compile(re.escape(PREFIX) + _DATA_KEY)
    def listing(ranges):
        return {key: pattern.fullmatch(key) for key in
                (f'{PREFIX}2026-11-02/{first}-{last}.ndjson' for first, last in ranges)}
    # The reviewer's shape: 10 000 historical objects, 100 000 candidates after them.
    old = listing((10 * n + 1, 10 * n + 10) for n in range(10000))
    assert _covering(old, list(range(100001, 200001))) == []
    assert _covering(old, [5, 99995]) == [f'{PREFIX}2026-11-02/1-10.ndjson', f'{PREFIX}2026-11-02/99991-100000.ndjson']
    rng = random.Random(3433)
    for _ in range(50):
        data = listing(sorted({(first, first + rng.randrange(0, 40)) for first in rng.sample(range(1, 2000), 60)}))
        seqs = sorted(rng.sample(range(1, 2100), rng.randrange(0, 80)))
        brute = [key for key, match in data.items() if any(int(match[2]) <= seq <= int(match[3]) for seq in seqs)]
        assert _covering(data, seqs) == brute


async def test_window_export_and_prune_keep_listing_and_candidate_work_off_the_loop(store, tmp_path, monkeypatch):
    """#3433 round 2 (#3104 rule): scans linear in the listing, the checkpoint or the
    candidates never run on the event loop that renews Core's lease."""
    import threading
    from hivemind_authority import checkpoint, export
    _checkpointed(store, tmp_path)
    loop_thread, calls = threading.current_thread(), []
    for module, name in ((export, '_covering'), (export, '_window_tip'), (export, '_compare_exported'),
                         (checkpoint, 'load')):
        original = getattr(module, name)
        def traced(*args, _original=original, _name=name, **kwargs):
            calls.append((_name, threading.current_thread() is loop_thread))
            return _original(*args, **kwargs)
        monkeypatch.setattr(module, name, traced)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    for n in range(2, 6):
        store.append_audit(event(n))
    await exporter.export(shutdown=True)  # Full assembly: records the export checkpoint.
    assert [name for name, on_loop in calls if on_loop] == []
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    store.append_audit(event(6, at_utc='2027-03-01T00:00:00.000000Z'))
    calls.clear()  # The synchronous verify_audit() above runs on this thread by design.
    await exporter.export(shutdown=True)
    assert await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                                now=datetime(2027, 3, 2, tzinfo=timezone.utc)) == 5
    assert {name for name, _ in calls} == {'_covering', '_window_tip', '_compare_exported', 'load'}
    assert [name for name, on_loop in calls if on_loop] == []


@pytest.mark.parametrize('warm', [False, True])
async def test_prune_advances_in_bounded_verified_batches(store, monkeypatch, tmp_path, warm):
    from hivemind_authority import export
    monkeypatch.setattr(export, 'MAX_PRUNE_ROWS', 2)
    for i in range(2, 6):
        store.append_audit(event(i))
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    if warm:
        _checkpointed(store, tmp_path)
        await verify_store_and_exports(store, sink)
    attempts, candidates = export._local_attempts, export._pin_candidates
    limits = []

    def bounded_attempts(store, last):
        limits.append(last)
        return attempts(store, last)

    def bounded_candidates(rows, last):
        assert all(row['seq'] <= last for row in rows)
        return candidates(rows, last)

    monkeypatch.setattr(export, '_local_attempts', bounded_attempts)
    monkeypatch.setattr(export, '_pin_candidates', bounded_candidates)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    for i, (seq, count, more) in enumerate(((2, 2, True), (4, 2, True), (5, 1, False))):
        before = store._prepare_effects()
        audit = event(90+i, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune')
        batch = await exporter.prune(audit, now=now)
        from hivemind_authority.effect_window import reconcile
        with store._session() as db:
            assert reconcile(db, before) is None
        assert store._prepare_effects().anchor != before.anchor
        if warm:
            assert limits == [2, 4, 5][:i+1]
        assert (batch.checkpoint_seq, int(batch), batch.more) == (seq, count, more)
        assert await verify_store_and_exports(store, sink) == store.verify_audit()


async def test_paged_audit_replay_and_scratch_failure(store, tmp_path, monkeypatch):
    from hivemind_authority import audit, checkpoint, export
    _checkpointed(store, tmp_path)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    from contextlib import contextmanager
    from types import SimpleNamespace
    connection, starts = store._connection, []

    @contextmanager
    def observed(write=False):
        with connection(write) as db:
            def execute(sql, params=()):
                if sql.startswith('SELECT * FROM audit_events WHERE seq>? ORDER BY seq'):
                    assert 'LIMIT' in sql and params[1] == 2
                    starts.append(params[0])
                return db.execute(sql, params)
            yield SimpleNamespace(execute=execute)

    monkeypatch.setattr(store, '_connection', observed)
    monkeypatch.setattr(audit, 'AUDIT_PAGE', 2)
    for n in range(2, 6):
        store.append_audit(event(n))
    await exporter.export(shutdown=True)
    for n in range(6, 11):
        store.append_audit(event(n))
    assert await exporter.export(shutdown=True) == ('_system/audit/2026-11-02/6-10.ndjson',)
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    assert {0, 2, 4, 5, 7, 9} <= set(starts)
    covered = checkpoint.load(store)['exports']
    assert covered['tip'] == 10
    for n in (11, 12):
        store.append_audit(event(n))
    await exporter.export(shutdown=True)
    # S3 lists by key. The third batch precedes the second lexicographically.
    assert [key.rsplit('/', 1)[1] for key in await sink.keys() if key.endswith('.ndjson')] == [
        '1-5.ndjson', '11-12.ndjson', '6-10.ndjson']
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    covered = checkpoint.load(store)['exports']
    assert covered['tip'] == 12
    for n in range(13, 23):
        store.append_audit(event(n))
    before = dict(sink.objects)
    init = export._StagedRows.__init__

    def tiny(self, db):
        init(self, db)
        db.execute('PRAGMA max_page_count=2')

    monkeypatch.setattr(export._StagedRows, '__init__', tiny)
    with pytest.raises(StoreError, match='^verification_failed$'):
        await verify_store_and_exports(store, sink)
    assert checkpoint.load(store)['exports'] == covered
    with pytest.raises(StoreError, match='^verification_failed$'):
        await exporter.export(shutdown=True)
    assert sink.objects == before
    assert checkpoint.load(store)['exports'] == covered


async def test_cancel_export_settles_scratch_reader_before_close(store, monkeypatch):
    import asyncio
    import threading
    sink = Sink()
    exporter = AuditExporter(store, sink)
    entered, release, finished = threading.Event(), threading.Event(), threading.Event()
    candidate = exporter._candidate

    def blocked(*args):
        entered.set()
        assert release.wait(5)
        result = candidate(*args)
        finished.set()
        return result

    monkeypatch.setattr(exporter, '_candidate', blocked)
    task = asyncio.create_task(exporter.export(shutdown=True))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        task.cancel()
        await asyncio.sleep(0)
        assert not task.done()
    finally:
        release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set() and not sink.attempts
