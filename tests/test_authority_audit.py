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
        async def list_exact_objects(self,prefix,*,max_objects):
            assert prefix == expected_prefix and max_objects == 100000
            return tuple(SimpleNamespace(key=k) for k in self.data if k.startswith(prefix))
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


async def test_live_note_inventory_is_bounded_and_prefix_scoped():
    from types import SimpleNamespace
    from hivemind_authority.export import StorageAuditSink
    class Storage:
        calls = []
        async def list_exact_objects(self, prefix, *, max_objects):
            self.calls.append((prefix, max_objects))
            return [SimpleNamespace(key='team/live/a.md'), SimpleNamespace(key='team/live/b.md')]
    storage = Storage()
    sink = StorageAuditSink(storage, max_objects=500)
    assert await sink.live_notes('team') == {'team/live/a.md', 'team/live/b.md'}
    assert storage.calls == [('team/live/', 500)]
    with pytest.raises(StoreError, match='^input$'):
        await sink.live_notes('../other')
    async def foreign(prefix, *, max_objects):
        return [SimpleNamespace(key='other/live/a.md')]
    storage.list_exact_objects = foreign
    with pytest.raises(StoreError, match='^audit$'):
        await sink.live_notes('team')
    async def over_limit(prefix, *, max_objects):
        return [SimpleNamespace(key=f'team/live/{i}.md') for i in range(max_objects + 1)]
    storage.list_exact_objects = over_limit
    with pytest.raises(StoreError, match='^audit$'):
        await sink.live_notes('team')


def test_ambiguous_short_receipt_is_never_treated_as_consumed():
    from hivemind_authority.export import _short_receipt
    assert _short_receipt({'detail': '{"request_sha256":"' + 'a'*64 + '"}'}) is False
    assert _short_receipt({'detail': 'not json'}) is False


async def test_prune_releases_only_consumed_short_receipts(store):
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
    sink = Sink()
    async def live_notes(space):
        assert space == 'team'
        # A note written after the LIST has a fresh audit row and cannot be
        # a candidate for this retention run, even though audit-only appends
        # do not increment the store version.
        store.append_audit(fresh)
        return {'team/live/current.md'}
    sink.live_notes = live_notes
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    result = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 3, 2, tzinfo=timezone.utc))
    assert 2 in result.retained_receipts and 3 not in result.retained_receipts
    events = _events(store)
    assert any(row['event_id'] == live.event_id for row in events)
    assert not any(row['event_id'] == consumed.event_id for row in events)
    assert any(row['event_id'] == fresh.event_id for row in events)
    assert await verify_store_and_exports(store, sink) == store.verify_audit()
    async def empty(space):
        assert space == 'team'
        return set()
    sink.live_notes = empty
    result = await exporter.prune(event(91, at_utc='2027-03-03T00:00:00.000000Z', action='audit.prune'),
                                  now=datetime(2027, 3, 3, tzinfo=timezone.utc))
    assert 2 not in result.retained_receipts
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
async def test_prune_pins_unsettled_uncertainty_until_committed(store, mismatch, outcome, explicit):
    import json
    from uuid import UUID, uuid5
    committed = event(42, outcome='committed')
    detail = {'settles_event_id': committed.event_id} if explicit else {}
    uncertain = replace(committed, event_id=str(uuid5(UUID(committed.event_id), outcome)),
                        outcome=outcome, detail=json.dumps(detail, sort_keys=True, separators=(',', ':')))
    store.append_audit(uncertain)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    first = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert 2 in first.retained_receipts
    with store._session():
        assert store._db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (uncertain.event_id,)).fetchone()
    store.append_audit(replace(committed, actor_id='another-actor') if mismatch else committed)
    await exporter.export(shutdown=True)
    await exporter.prune(event(91, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    with store._session():
        retained = store._db.execute('SELECT 1 FROM audit_events WHERE event_id=?', (uncertain.event_id,)).fetchone()
        assert bool(retained) is mismatch
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


@pytest.mark.parametrize('case', ['matching', 'wrong-actor', 'wrong-detail', 'wrong-event', 'earlier', 'uncertain', 'short'])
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
    attempt_seq = next(row['seq'] for row in _events(store) if row['event_id'] == attempted.event_id)
    pending = store.read(None, lambda q: unsettled_scopes(store, {'team'}))
    assert pending == (0 if case == 'matching' else 2 if case == 'uncertain' else 1)
    sink = Sink()
    exporter = AuditExporter(store, sink)
    await exporter.export(shutdown=True)
    now = datetime(2027, 3, 2, tzinfo=timezone.utc)
    result = await exporter.prune(event(90, at_utc='2027-03-02T00:00:00.000000Z', action='audit.prune'), now=now)
    assert (attempt_seq in result.retained_receipts) == (case != 'matching')
    assert await verify_store_and_exports(store, sink) == store.verify_audit()


@pytest.mark.parametrize('arrival', ['names_pending', 'unrelated'])
async def test_prune_rechecks_only_rows_added_after_its_pin_snapshot(store, monkeypatch, arrival):
    """#3187: prune pins in a read snapshot and never repeats that pass under the writer lock."""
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
    def arrive_then_transact(*args, **kwargs):
        store.append_audit(late)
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


async def test_late_unknown_put_cannot_overlap_restarted_batch_after_new_events(store):
    sink = Sink()
    store.append_audit(event(2))
    sink.crash = 'late_data'
    with pytest.raises(RuntimeError,match='unknown'):
        await AuditExporter(store,sink).export(shutdown=True)
    assert set(sink.late) == {'_system/audit/2026-11-02/1-2.ndjson'}
    # The previous request remains unresolved while the database grows in the same hour.
    store.append_audit(event(3))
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
