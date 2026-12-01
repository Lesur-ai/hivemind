"""Operational state backup, restore and instance binding (OP7 #1493).

Existing-test search and gaps: DESIGN/hivemind/plans/PLAN-1493-operational-recovery.
test_operational_store.py proves the OP1 table contracts, test_authority_snapshot.py
the authority image/manifest rules and test_analytics_intake.py the OP4 writer;
none captures the operational DB, binds it to the object store or restores it.
Every case runs real SQLite operational stores; the binding and remote snapshot
cases run on the real SQLite object backend and an S3-shaped exact-I/O double.
These are process-level witnesses, not power-loss or host-loss certification.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from hivemind_storage.operational import (CatalogRecord, PendingEvent, ProjectionCheckpoint,
                                          ProjectionRow)
from hivemind_storage.sqlite import ConditionFailed, StoreError
from live_mem.core import operational_backup as ob
from live_mem.core.exact_io import ExactStorageIOError
from live_mem.core.operational import DATABASE, MARKER, OperationalRuntime, initialize
# Imported before the autouse isolation replaces the module attribute.
from live_mem.core.operational_backup import verify_binding as REAL_VERIFY_BINDING
from tests.test_local_declared import ExactMemoryStorage

NOW = datetime(2026, 11, 9, 21, 0, tzinfo=timezone.utc)
INDEX, OBLIGATIONS = 'analytics.index', 'analytics.obligations'
STATE, OTHER = 'core.catalog.alpha', 'test.projection'


async def held():
    """The Core lease fence of a process that owns the deployment."""


async def lost():
    raise StoreError('lease_lost')


class SnapshotMemoryStorage(ExactMemoryStorage):
    """S3-shaped double: snapshot objects are created once, never replaced.

    The real S3 multipart publication of these keys is pinned separately in
    test_s3_destination.py; this double keeps the same key admission.
    """

    async def publish_authority_snapshot(self, key, data):
        from live_mem.core.storage import _SNAPSHOT_KEY
        if not _SNAPSHOT_KEY.fullmatch(key) or key in self.objects:
            raise ExactStorageIOError('exact_io_bytes')
        self._store(key, data)
        return hashlib.sha256(self.objects[key]).hexdigest()



@pytest.fixture(params=['s3', 'sqlite'])
def canonical(request, tmp_path):
    if request.param == 's3':
        yield SnapshotMemoryStorage()
        return
    from live_mem.config import get_settings
    from live_mem.core.storage import SQLiteStorageService
    directory = tmp_path / 'objects'
    directory.mkdir(mode=0o700)
    storage = SQLiteStorageService(get_settings().model_copy(update=dict(
        storage_backend='sqlite', sqlite_path=str(directory / 'core.db'),
        sqlite_deployment_id=str(uuid4()), sqlite_create=True)))
    yield storage
    storage._store.close()


def volume(tmp_path, name):
    directory = tmp_path / name
    directory.mkdir(mode=0o700)
    settings = SimpleNamespace(operational_directory=str(directory))
    initialize(settings)
    return settings


def empty_directory(tmp_path, name):
    directory = tmp_path / name
    directory.mkdir(mode=0o700)
    return directory


async def started(settings):
    runtime = OperationalRuntime(settings)
    await runtime.start()
    return runtime


async def call(runtime, method, *args, **kwargs):
    return await runtime.begin(method, *args, **kwargs).wait()


def event(n, payload=b'payload'):
    return PendingEvent(f'analytics/v1/{n:04d}', '_instance', 'writer-a', 'analytics.intake', f'seq-{n}',
                        NOW, payload)


async def seed(runtime):
    """Unexported and exported-not-pruned rows plus catalog-side derived tables.

    OP5's own projections are proven through its real harness in
    tests/test_analytics_persistent.py; opaque rows here would not decode.
    """
    await call(runtime, 'append_pending_batch', (event(1), event(2), event(3)))
    await call(runtime, 'acknowledge_export', (event(1),), export_revision='sha256:' + 'a' * 64)
    await call(runtime, 'put_catalog', CatalogRecord('alpha', 'inc-1', 'r1', 'Alpha', ''), expected=None)
    await call(runtime, 'apply_projection', ProjectionCheckpoint(STATE, 'g1', 'r1', 'state'),
               (ProjectionRow('state', 'r1', b'{}'),), expected=None)
    await call(runtime, 'apply_projection', ProjectionCheckpoint(OTHER, 'g1', 'r1', 'p'),
               (ProjectionRow('k', 'r1', b'other'),), expected=None)


async def rows(runtime, name):
    return [r.payload for r in await call(runtime, 'projection_rows', name)]


async def spool_state(runtime):
    return ([(e.event_id, e.payload) for e in await call(runtime, 'pending')],
            [(e.event.event_id, e.export_revision) for e in await call(runtime, 'exported')])


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


async def test_capture_is_a_validated_image_and_refuses_overwrite_or_corrupt_rows(tmp_path):
    settings = volume(tmp_path, 'live')
    runtime = await started(settings)
    try:
        await seed(runtime)
        out = empty_directory(tmp_path, 'out')
        info = await call(runtime, 'capture', out / 'image.db')
        assert (info.schema_version, info.pending_rows, info.exported_rows) == (2, 2, 1)
        assert info.size == (out / 'image.db').stat().st_size and info.sha256 == sha(out / 'image.db')
        assert (out / 'image.db').stat().st_mode & 0o777 == 0o600
        from hivemind_storage.operational import OperationalStore
        image = OperationalStore(out / 'image.db', deployment_id=info.instance_id, readonly=True)
        try:
            assert [e.event_id for e in image.pending()] == [event(2).event_id, event(3).event_id]
            assert [x.export_revision for x in image.exported()] == ['sha256:' + 'a' * 64]
            assert image.catalog('alpha').revision == 'r1'
            assert [r.payload for r in image.projection_rows(OTHER)] == [b'other']
        finally:
            image.close()
        before = sha(out / 'image.db')
        with pytest.raises(StoreError, match='^operational_input$'):
            await call(runtime, 'capture', out / 'image.db')
        assert sha(out / 'image.db') == before
        # A retained row damaged after open is copied by VACUUM INTO; the image
        # validator must refuse it before any digest is reported (mutation target).
        with sqlite3.connect(Path(settings.operational_directory) / DATABASE) as raw:
            raw.execute("UPDATE pending SET digest=? WHERE event_id=?", ('0' * 64, event(3).event_id))
        with pytest.raises(StoreError, match='^operational_snapshot$'):
            await call(runtime, 'capture', out / 'damaged.db')
    finally:
        await runtime.close()


async def test_reset_derived_keeps_every_pending_row_and_fences_old_batches(tmp_path):
    runtime = await started(volume(tmp_path, 'live'))
    try:
        await seed(runtime)
        for name in (INDEX, OBLIGATIONS):
            await call(runtime, 'apply_projection', ProjectionCheckpoint(name, 'g1', 'r1', 'analytics-index/1'),
                       (ProjectionRow('k', 'r1', name.encode()),), expected=None)
        spool, old = await spool_state(runtime), await call(runtime, 'checkpoint', INDEX)
        token = runtime.reconciliation_token
        assert await call(runtime, 'reset_derived', keep=(OBLIGATIONS,)) == 3
        assert await spool_state(runtime) == spool
        assert await call(runtime, 'catalog', 'alpha') is None
        for name in (INDEX, STATE, OTHER):
            anchor = await call(runtime, 'checkpoint', name)
            assert anchor.reset and anchor.generation != 'g1'
            assert await call(runtime, 'projection_rows', name) == ()
        assert await rows(runtime, OBLIGATIONS) == [OBLIGATIONS.encode()]
        with pytest.raises(ConditionFailed):
            await call(runtime, 'apply_projection', ProjectionCheckpoint(INDEX, 'g1', 'r2', 'analytics-index/1'),
                       (), expected=old)
        assert runtime.reconciliation_token != token
        assert await call(runtime, 'reset_derived') == 4
        assert await rows(runtime, OBLIGATIONS) == [] and await spool_state(runtime) == spool
    finally:
        await runtime.close()


async def test_binding_gate_restarts_unchanged_and_refuses_foreign_or_missing_identity(canonical, tmp_path):
    a = volume(tmp_path, 'a')
    runtime = await started(a)
    try:
        assert await REAL_VERIFY_BINDING(runtime, canonical, fence=held) == 'bound'
        binding = await ob.read_binding(canonical)
        assert binding.instance_id == runtime.status.instance_id
        await seed(runtime)
        spool = await spool_state(runtime)
    finally:
        await runtime.close()
    runtime = await started(a)  # same-instance restart keeps everything
    try:
        assert await REAL_VERIFY_BINDING(runtime, canonical, fence=held) == 'unchanged'
        assert await spool_state(runtime) == spool
        assert await rows(runtime, OTHER) == [b'other']
        assert (await call(runtime, 'catalog', 'alpha')).revision == 'r1'
    finally:
        await runtime.close()
    # A re-initialized or foreign volume never becomes the bound installation.
    b = volume(tmp_path, 'b')
    other = await started(b)
    try:
        with pytest.raises(StoreError, match='^operational_instance_mismatch$'):
            await REAL_VERIFY_BINDING(other, canonical, fence=held)
        assert await call(other, 'checkpoint', ob.BINDING) is None
    finally:
        await other.close()
    assert await ob.read_binding(canonical) == binding
    # A recorded generation whose canonical binding vanished refuses (wrong or
    # wiped object store); nothing is created or reset.
    await canonical.delete(ob.BINDING_KEY)
    runtime = await started(a)
    try:
        with pytest.raises(StoreError, match='^operational_binding_missing$'):
            await REAL_VERIFY_BINDING(runtime, canonical, fence=held)
        assert await ob.read_binding(canonical) is None and await spool_state(runtime) == spool
        assert await rows(runtime, OTHER) == [b'other']
    finally:
        await runtime.close()


async def test_explicit_rebinds_reset_derived_tables_and_keep_pending(canonical, tmp_path):
    a = volume(tmp_path, 'a')
    runtime = await started(a)
    try:
        await REAL_VERIFY_BINDING(runtime, canonical, fence=held)
        await seed(runtime)
        await call(runtime, 'apply_projection', ProjectionCheckpoint(OBLIGATIONS, 'g1', 'r1', 'analytics-index/1'),
                   (ProjectionRow('o', 'r1', b'obligation'),), expected=None)
        spool = await spool_state(runtime)
    finally:
        await runtime.close()
    with pytest.raises(StoreError, match='^operational_rebind_unneeded$'):
        await ob.rebind(a, canonical, acknowledge='object-store-change')
    await canonical.delete(ob.BINDING_KEY)
    rebound = await ob.rebind(a, canonical, acknowledge='object-store-change')
    runtime = await started(a)
    try:
        assert await REAL_VERIFY_BINDING(runtime, canonical, fence=held) == 'generation_changed'
        assert (await call(runtime, 'checkpoint', ob.BINDING)).revision == rebound.generation
        assert await spool_state(runtime) == spool
        # Obligations described the previous object store: rebuilt as well.
        assert await rows(runtime, OTHER) == [] and await rows(runtime, OBLIGATIONS) == []
        assert await call(runtime, 'catalog', 'alpha') is None
    finally:
        await runtime.close()
    # Losing the bound volume: only an explicit acknowledgement binds a new one.
    b = volume(tmp_path, 'b')
    with pytest.raises(StoreError, match='^operational_rebind_unneeded$'):
        await ob.rebind(a, canonical, acknowledge='instance-loss')
    replaced = await ob.rebind(b, canonical, acknowledge='instance-loss')
    runtime = await started(b)
    try:
        assert await REAL_VERIFY_BINDING(runtime, canonical, fence=held) == 'bound'
        assert replaced.instance_id == runtime.status.instance_id
    finally:
        await runtime.close()
    runtime = await started(a)
    try:
        with pytest.raises(StoreError, match='^operational_instance_mismatch$'):
            await REAL_VERIFY_BINDING(runtime, canonical, fence=held)
    finally:
        await runtime.close()


async def test_restored_volume_never_binds_itself_to_another_object_store(canonical, tmp_path):
    """R1-F1: a restore keeps its validated generation as evidence."""
    live = volume(tmp_path, 'live')
    runtime = await started(live)
    try:
        await REAL_VERIFY_BINDING(runtime, canonical, fence=held)
        await seed(runtime)
        spool = await spool_state(runtime)
    finally:
        await runtime.close()
    image = ob.write_local_snapshot(live, empty_directory(tmp_path, 'out'), now=NOW)
    # The configured object store is empty (replaced or wrong): restore itself
    # cannot tell, but startup must refuse instead of creating a binding.
    empty = SnapshotMemoryStorage()
    target = empty_directory(tmp_path, 'restored')
    await ob.restore(empty, target, snapshot_path=image)
    settings = SimpleNamespace(operational_directory=str(target))
    restored = await started(settings)
    try:
        with pytest.raises(StoreError, match='^operational_binding_missing$'):
            await REAL_VERIFY_BINDING(restored, empty, fence=held)
        assert ob.BINDING_KEY not in empty.objects and await rows(restored, OTHER) == [b'other']
    finally:
        await restored.close()
    # Only the explicit acknowledgement adopts it, as a different generation.
    await ob.rebind(settings, empty, acknowledge='object-store-change')
    restored = await started(settings)
    try:
        assert await REAL_VERIFY_BINDING(restored, empty, fence=held) == 'generation_changed'
        assert await spool_state(restored) == spool and await rows(restored, OTHER) == []
    finally:
        await restored.close()


async def test_gate_mutates_nothing_without_the_core_lease(canonical, tmp_path):
    """R1-F2: a competing process that lost the lease never rebinds or rebuilds."""
    live = volume(tmp_path, 'live')
    runtime = await started(live)
    try:
        with pytest.raises(StoreError, match='^lease_lost$'):
            await REAL_VERIFY_BINDING(runtime, canonical, fence=lost)
        assert await ob.read_binding(canonical) is None  # no binding created
        await REAL_VERIFY_BINDING(runtime, canonical, fence=held)
        await seed(runtime)
    finally:
        await runtime.close()
    image = ob.write_local_snapshot(live, empty_directory(tmp_path, 'out'), now=NOW)
    target = empty_directory(tmp_path, 'restored')
    await ob.restore(canonical, target, snapshot_path=image)
    serving = await started(SimpleNamespace(operational_directory=str(target)))
    competing = await started(SimpleNamespace(operational_directory=str(target)))
    try:
        # Both read the restored record; only the lease holder may rebuild.
        with pytest.raises(StoreError, match='^lease_lost$'):
            await REAL_VERIFY_BINDING(competing, canonical, fence=lost)
        record = await call(serving, 'checkpoint', ob.BINDING)
        assert record.position == ob.RESTORED and await rows(serving, OTHER) == [b'other']
        assert await REAL_VERIFY_BINDING(serving, canonical, fence=held) == 'restored'
        await call(serving, 'apply_projection', ProjectionCheckpoint(OTHER, (await call(
            serving, 'checkpoint', OTHER)).generation, 'r2', 'p'), (ProjectionRow('k', 'r2', b'served'),),
            expected=await call(serving, 'checkpoint', OTHER))
        # A delayed contender now finds the recorded binding: nothing to rebuild.
        assert await REAL_VERIFY_BINDING(competing, canonical, fence=lost) == 'unchanged'
        assert await rows(serving, OTHER) == [b'served']
    finally:
        await competing.close()
        await serving.close()


# Fixed canonical UUIDs, not uuid4(): pytest derives the node ID from these
# bytes, and an import-time random value changed the ID at every collection,
# so CI shards failed closed on "full collection changed". The fields stay
# valid UUIDs so this case keeps a binding's shape with an unsupported version.
@pytest.mark.parametrize('raw', [b'{}', b'not json', json.dumps(
    {'version': 2, 'instance_id': '11111111-1111-4111-8111-111111111111',
     'generation': '22222222-2222-4222-8222-222222222222'}).encode()])
async def test_malformed_binding_refuses_without_effect(tmp_path, raw):
    storage = SnapshotMemoryStorage({ob.BINDING_KEY: raw})
    runtime = await started(volume(tmp_path, 'a'))
    try:
        with pytest.raises(StoreError, match='^operational_binding$'):
            await REAL_VERIFY_BINDING(runtime, storage, fence=held)
        assert storage.objects[ob.BINDING_KEY] == raw and await call(runtime, 'checkpoint', ob.BINDING) is None
    finally:
        await runtime.close()


async def test_remote_snapshot_restores_an_isolated_volume_on_both_backends(canonical, tmp_path, monkeypatch):
    monkeypatch.setattr(ob, 'PART_BYTES', 16384)  # several parts for a small DB
    live = volume(tmp_path, 'live')
    runtime = await started(live)
    try:
        await REAL_VERIFY_BINDING(runtime, canonical, fence=held)
        await seed(runtime)
        spool = await spool_state(runtime)
        key = await ob.publish(runtime, canonical, now=NOW)
        assert not [p for p in Path(live.operational_directory).iterdir() if p.name.startswith('.capture-')]
        before = sha(Path(live.operational_directory) / DATABASE)
        manifest = json.loads(await canonical.read_exact_bytes(key, max_bytes=65536))
        assert len(manifest['objects']) > 1 and manifest['pending_rows'] == 2
        target = empty_directory(tmp_path, 'restored')
        summary = await ob.restore(canonical, target, manifest_key=key)
        assert summary['pending_rows'] == 2 and summary['exported_rows'] == 1
        assert sha(Path(live.operational_directory) / DATABASE) == before
        assert sorted(p.name for p in target.iterdir()) == [MARKER, DATABASE]
    finally:
        await runtime.close()
    restored = await started(SimpleNamespace(operational_directory=str(target)))
    try:
        assert restored.status.instance_id == json.loads((target / MARKER).read_bytes())['instance_id']
        record = await call(restored, 'checkpoint', ob.BINDING)
        assert record.position == ob.RESTORED and record.revision == (await ob.read_binding(canonical)).generation
        # Same object store: derived tables rebuilt by their owners, pending kept.
        assert await REAL_VERIFY_BINDING(restored, canonical, fence=held) == 'restored'
        assert await spool_state(restored) == spool
        assert await rows(restored, OTHER) == [] and await call(restored, 'catalog', 'alpha') is None
        assert (await call(restored, 'checkpoint', ob.BINDING)).position == ob.POSITION
    finally:
        await restored.close()
    # A damaged part is never adopted.
    part = manifest['objects'][1]['key']
    if isinstance(canonical, SnapshotMemoryStorage):
        canonical.objects[part] = b'x' + canonical.objects[part][1:]
    else:
        canonical._store.put(part, b'x' * manifest['objects'][1]['size'])
    damaged = empty_directory(tmp_path, 'damaged')
    with pytest.raises(StoreError, match='^operational_snapshot$'):
        await ob.restore(canonical, damaged, manifest_key=key)
    assert not (damaged / MARKER).exists() and not (damaged / DATABASE).exists()


async def test_local_snapshot_restore_refusals_and_interruption(tmp_path, monkeypatch):
    storage = SnapshotMemoryStorage()
    live = volume(tmp_path, 'live')
    runtime = await started(live)
    try:
        await seed(runtime)
        spool = await spool_state(runtime)
    finally:
        await runtime.close()
    out = empty_directory(tmp_path, 'out')
    image = ob.write_local_snapshot(live, out, now=NOW)
    manifest_path = Path(str(image) + '.manifest.json')
    good = manifest_path.read_bytes()
    busy = empty_directory(tmp_path, 'busy')
    (busy / 'note').write_bytes(b'keep')
    with pytest.raises(StoreError, match='^operational_target$'):
        await ob.restore(storage, busy, snapshot_path=image)
    assert [p.name for p in busy.iterdir()] == ['note']
    newer = json.loads(good) | {'schema_version': 3}
    manifest_path.write_bytes(ob._encode(newer))
    with pytest.raises(StoreError, match='^operational_snapshot_schema$'):
        await ob.restore(storage, empty_directory(tmp_path, 'newer'), snapshot_path=image)
    manifest_path.write_bytes(good)
    storage._store(ob.BINDING_KEY, ob._binding_bytes(str(uuid4()), str(uuid4())))
    with pytest.raises(StoreError, match='^operational_instance_mismatch$'):
        await ob.restore(storage, empty_directory(tmp_path, 'foreign'), snapshot_path=image)
    del storage.objects[ob.BINDING_KEY], storage.etags[ob.BINDING_KEY]
    # Interrupted before the completion marker: Core and a rerun both refuse.
    real_write = ob._write_new
    def crash(path, data):
        if path.name == MARKER:
            raise OSError('process died')
        real_write(path, data)
    monkeypatch.setattr(ob, '_write_new', crash)
    partial = empty_directory(tmp_path, 'partial')
    with pytest.raises(OSError):
        await ob.restore(storage, partial, snapshot_path=image)
    monkeypatch.setattr(ob, '_write_new', real_write)
    assert [p.name for p in partial.iterdir()] == [DATABASE]
    with pytest.raises(StoreError, match='^operational_identity$'):
        await started(SimpleNamespace(operational_directory=str(partial)))
    with pytest.raises(StoreError, match='^operational_target$'):
        await ob.restore(storage, partial, snapshot_path=image)
    target = empty_directory(tmp_path, 'target')
    await ob.restore(storage, target, snapshot_path=image)
    restored = await started(SimpleNamespace(operational_directory=str(target)))
    try:
        assert await spool_state(restored) == spool
    finally:
        await restored.close()
    image.write_bytes(image.read_bytes()[:-1] + b'\x01')
    with pytest.raises(StoreError, match='^operational_snapshot$'):
        await ob.restore(storage, empty_directory(tmp_path, 'flipped'), snapshot_path=image)


@pytest.mark.parametrize('argv', [
    ['restore', '--target', '/tmp/x', '--snapshot', '/tmp/y'],
    ['rebind', '--acknowledge', 'instance-loss'],
])
def test_offline_mutations_require_core_stopped_confirmation(argv, capsys):
    with pytest.raises(SystemExit) as refused:
        ob.main(argv)
    assert refused.value.code == 2 and 'requires --confirm-core-stopped' in capsys.readouterr().err


async def test_restored_mixed_pending_and_exported_rows_export_once(tmp_path):
    """Rows exported after the snapshot reappear; re-export and the index deduplicate."""
    from live_mem.core.analytics import records as rec
    from live_mem.core.analytics import spool as sp
    from live_mem.core.analytics.index import AnalyticsIndex
    from tests.analytics_history_support import (SPOOL_DEPLOYMENT, Clock, FakeStorage, make_space,
                                                 make_writer, real_spool, records_of)
    from hivemind_storage.operational import OperationalStore
    a_id, b_id = 'a' * 32, 'b' * 32
    live, restored_dir = empty_directory(tmp_path, 'live'), empty_directory(tmp_path, 'restored')
    spool, runtime = real_spool(live, create=True)
    storage, clock = FakeStorage(), Clock()
    make_space(storage)

    class LostPrune(sp.Spool):
        lose = False
        async def call(self, method, *args, **kwargs):
            if method == 'prune_exported' and self.lose:
                self.lose = False
                raise RuntimeError('prune reply lost')
            return await super().call(method, *args, **kwargs)

    flaky = LostPrune(runtime.begin)
    try:
        # A writer's own open group is exported by the next process (OP4).
        a, registry = make_writer(storage, clock, spool=flaky, writer_id=a_id)
        a.emit(rec.operation, space='alpha', family='consolidation', op='j1', rev=1, state='succeeded')
        clock.advance(seconds=1)
        await a.flush_if_due()  # j1 accepted; this process then dies
        c, _ = make_writer(storage, clock, spool=flaky, writer_id='c' * 32)
        c.emit(rec.operation, space='alpha', family='consolidation', op='j2', rev=1, state='succeeded')
        flaky.lose = True
        clock.advance(seconds=1)
        # j2 accepted in c's open group; j1 exported and acknowledged, its prune
        # reply lost (the next recovery would retire it: capture before that).
        await c.flush_if_due()
        info = await runtime.begin('capture', restored_dir / 'operational.db').wait()
        assert info.pending_rows >= 1 and info.exported_rows >= 1  # the mixed state under test
        d, _ = make_writer(storage, clock, spool=flaky, writer_id='d' * 32)
        clock.advance(seconds=1)
        await d.flush_if_due()
        await d.flush_if_due()
        assert sorted(r['op'] for r in records_of(storage) if r['kind'] == 'operation') == ['j1', 'j2']
        # Only d's own open group remains (exported by the next process).
        assert {e.incarnation for e in await flaky.call('pending')} == {'d' * 32}
        exported_bytes = dict(storage.segments())
    finally:
        await runtime.close()
    # The restored image is adopted as a new process's spool over the same history.
    OperationalStore(restored_dir / 'operational.db', deployment_id=SPOOL_DEPLOYMENT).close()
    spool, runtime = real_spool(restored_dir, create=False)
    try:
        gen, _ = await registry.verified('alpha', '2026-10-01T00:00:00+00:00')
        b, _ = make_writer(storage, clock, spool=spool, writer_id=b_id)
        b.index = AnalyticsIndex()
        b.index.ready = True
        clock.advance(seconds=1)
        await b.flush_if_due()
        await b.flush_if_due()
        rows = [r for r in records_of(storage) if r['kind'] == 'operation']
        # Same keys and bytes for every segment exported before the restore,
        # each record exactly once, and the replayed group indexed.
        assert sorted(r['op'] for r in rows) == ['j1', 'j2'] and len({r['id'] for r in rows}) == 2
        assert {k: v for k, v in storage.segments().items() if k in exported_bytes} == exported_bytes
        assert ('consolidation', 'j2') in b.index.view([('alpha', gen)], admin=True).ops[('alpha', gen)]
        assert {e.incarnation for e in await spool.call('pending')} == {b_id}
        assert await spool.call('exported') == ()
    finally:
        await runtime.close()


@pytest.mark.parametrize('refused', [False, True])
async def test_binding_gate_runs_under_the_lease_before_any_authority_work(monkeypatch, refused):
    """R2-F1: no recovery, reconciliation, snapshot or export before the gate.

    The gate runs once the Core lease is held; authority context (jobs,
    probe), recovery and housekeeping exist only after it, so a refused gate
    leaves nothing that could publish to or reconcile against the store.
    """
    from hivemind_authority import core_lease, schema
    from live_mem.core import auth_runtime, core_lease_runtime, locks, storage as storage_module
    calls = []

    class Store:
        def close(self):
            calls.append('store-close')

    class Lease:
        def __init__(self, *args, **kwargs):
            pass

        async def start(self):
            calls.append('lease')

        def check(self):
            calls.append('lease-check')

    class Runtime:
        def __init__(self, *args, **kwargs):
            self.clock = lambda: '2026-11-09T21:00:00.000000Z'

        async def start(self, *, authority_context):
            calls.append('authority-start')  # recovery, reconcile, jobs

        async def close(self):
            calls.append('runtime-close')

    monkeypatch.setattr(schema, 'open_configured', lambda settings: Store())
    monkeypatch.setattr(core_lease, 'CoreLease', lambda store: None)
    monkeypatch.setattr(core_lease_runtime, 'CoreLeaseSupervisor', Lease)
    monkeypatch.setattr(auth_runtime, 'AuthRuntime', Runtime)
    monkeypatch.setattr(auth_runtime, 'make_authority_context',
                        lambda *a, **k: calls.append('context (jobs, probe)'))
    monkeypatch.setattr(storage_module, 'get_storage', lambda: object())
    monkeypatch.setattr(locks, 'get_lock_manager', lambda: object())
    monkeypatch.setattr(auth_runtime, '_runtime', None)

    async def gate(lease):
        lease.check()
        calls.append('gate')
        if refused:
            raise StoreError('operational_binding_missing')

    if refused:
        with pytest.raises(StoreError, match='^operational_binding_missing$'):
            await auth_runtime.start_auth_runtime(after_lease=gate)
        assert calls == ['lease', 'lease-check', 'gate', 'runtime-close']
        assert auth_runtime.get_auth_runtime() is None
    else:
        await auth_runtime.start_auth_runtime(after_lease=gate)
        assert calls[:5] == ['lease', 'lease-check', 'gate', 'context (jobs, probe)', 'authority-start']
        monkeypatch.setattr(auth_runtime, '_runtime', None)


@pytest.mark.parametrize('refusal', ['operational_binding_missing', 'operational_instance_mismatch', None])
async def test_mesh_migration_writes_only_after_an_accepted_gate_under_the_lease(monkeypatch, refusal):
    """R3-F1: Core's first object-store writes (the #417 Mesh admission-anchor
    migration included) run after the binding gate, under the held lease."""
    from live_mem import server
    calls = []

    class Lease:
        def check(self):
            calls.append('lease-check')

    class Pairing:
        async def migrate_target_pairing_admission_anchors(self):
            calls.append('mesh-migration')  # marker and admission anchors

    async def gate(runtime, storage, *, fence):
        await fence()
        calls.append('gate')
        if refusal:
            raise StoreError(refusal)
        return 'unchanged'

    monkeypatch.setattr(ob, 'verify_binding', gate)
    kwargs = dict(operational=object(), storage=object(), mesh_pairing_service=Pairing())
    if refusal:
        with pytest.raises(StoreError, match=f'^{refusal}$'):
            await server._after_core_lease(Lease(), **kwargs)
        assert calls == ['lease-check', 'gate']
    else:
        await server._after_core_lease(Lease(), **kwargs)
        assert calls == ['lease-check', 'gate', 'lease-check', 'mesh-migration']
    calls.clear()
    await server._after_core_lease(Lease(), **(kwargs | {'mesh_pairing_service': None})) if not refusal else None
    assert 'mesh-migration' not in calls
