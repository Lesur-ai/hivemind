"""Relational state/spool oracles absent from LS1's opaque object tests.

Existing-test search and scope are recorded in PLAN-1487-operational-store.
"""
from contextlib import contextmanager
from datetime import datetime, timezone

import pytest

from hivemind_storage.operational import (
    OperationalStore, CatalogRecord, SourceBinding, Observation, Freshness,
    PendingEvent, ProjectionCheckpoint, ProjectionRow, PersistenceState,
    CommitUnknown,
)
from hivemind_storage.sqlite import StoreError, ConditionFailed
DEPLOYMENT = "00000000-0000-4000-8000-000000001487"

NOW = datetime(2026, 10, 30, tzinfo=timezone.utc)


@pytest.fixture
def store(tmp_path):
    value = OperationalStore(tmp_path / 'operational.db', deployment_id=DEPLOYMENT, create=True)
    yield value
    value.close()


def event(identity='e1', payload=b'{"count":1}'):
    return PendingEvent(identity, 'space', 'incarnation-1', 'core.short', 'source-r1', NOW, payload)


def test_operational_store_reuses_one_sqlite_connection_until_close(tmp_path, monkeypatch):
    import sqlite3
    from hivemind_storage import sqlite as sqlite_module

    opened = []
    connect = sqlite_module.sqlite3.connect

    def counted(*args, **kwargs):
        if args[0] != ':memory:':
            opened.append(args[0])
        return connect(*args, **kwargs)

    monkeypatch.setattr(sqlite_module.sqlite3, 'connect', counted)
    value = OperationalStore(tmp_path / 'operational.db', deployment_id=DEPLOYMENT, create=True)
    connection = value._shared_connection
    assert len(opened) == 1
    record = CatalogRecord('space', 'incarnation-1', 'meta-r1', 'Space', 'owner')
    value.put_catalog(record, expected=None)
    assert value.catalog('space') == record
    assert value.pending_stats().rows == 0
    assert len(opened) == 1

    value.close()
    with pytest.raises(sqlite3.ProgrammingError):
        connection.execute('SELECT 1')


def test_catalog_source_fences_unknown_and_restart(store):
    record = CatalogRecord('space', 'incarnation-1', 'meta-r1', 'Space', 'owner')
    assert store.status.state is PersistenceState.READY
    store.put_catalog(record, expected=None)
    binding = SourceBinding('space', 'incarnation-1', 'meta-r1', 'graph.long', 'graph-epoch-1')
    store.bind_source(binding, expected_epoch=None)
    unknown = Observation(binding, 'documents', 'graph-r1', 1, NOW, None, Freshness.UNKNOWN)
    store.put_observation(unknown)
    store.put_observation(unknown)  # exact replay only
    assert store.observations('space', now=NOW)[0].value is None
    known = Observation(binding, 'documents', 'graph-r2', 2, NOW, 0, Freshness.FRESH)
    store.put_observation(known)
    with pytest.raises(ConditionFailed):
        store.put_observation(unknown)
    with pytest.raises(ConditionFailed):
        store.put_observation(Observation(binding, 'documents', 'other', 2, NOW, 9, Freshness.FRESH))
    assert store.observations('space', now=NOW)[0].value == 0
    newer = CatalogRecord('space', 'incarnation-2', 'meta-r2', 'Recreated', 'owner')
    store.put_catalog(newer, expected=record)
    with pytest.raises(ConditionFailed):
        store.bind_source(binding, expected_epoch=None)
    with pytest.raises(ConditionFailed):
        store.put_observation(known)
    assert store.observations('space', now=NOW) == ()
    assert store.catalog('space') == newer
    reopened = OperationalStore(store.path, deployment_id=DEPLOYMENT)
    try:
        assert reopened.catalog('space') == newer
    finally:
        reopened.close()
    store.append_pending(event())
    with pytest.raises(ConditionFailed):
        store.remove_catalog('space', expected=record)
    store.remove_catalog('space', expected=newer)
    store.remove_catalog('space', expected=newer)  # harmless absence replay
    assert store.catalog('space') is None
    assert store.observations('space', now=NOW) == ()
    assert store.pending() == (event(),)


def test_projection_replay_and_reset_preserve_pending(store):
    pending = event()
    assert store.append_pending(pending) is True
    assert store.append_pending(pending) is False
    with pytest.raises(ConditionFailed):
        store.append_pending(event(payload=b'conflict'))
    checkpoint = ProjectionCheckpoint('analytics', 'generation-1', 'segment-r1', 'offset-1')
    row = ProjectionRow('day-1', 'segment-r1', b'{"total":1}')
    store.apply_projection(checkpoint, (row,), expected=None)
    store.apply_projection(checkpoint, (row,), expected=None)
    assert store.checkpoint('analytics') == checkpoint
    assert store.projection_rows('analytics') == (row,)
    with pytest.raises(ConditionFailed):
        store.apply_projection(checkpoint, (ProjectionRow('day-1','segment-r1',b'bad'),), expected=None)
    anchor = store.reset_projection('analytics', expected=checkpoint)
    assert anchor.reset and anchor.generation != checkpoint.generation
    with pytest.raises(ConditionFailed):
        store.apply_projection(checkpoint, (row,), expected=None)
    store.reset_catalog()
    assert store.pending() == (pending,)
    assert store.checkpoint('analytics') == anchor
    assert store.projection_rows('analytics') == ()
    rebuilt = ProjectionCheckpoint('analytics', anchor.generation, 'segment-r2', 'offset-2')
    store.apply_projection(rebuilt, (ProjectionRow('day-1','segment-r2',b'rebuilt'),), expected=anchor)
    store.acknowledge_export((pending,), export_revision='verified-segment-r1')
    assert store.pending() == ()
    assert store.append_pending(pending) is False
    with pytest.raises(ConditionFailed):
        store.acknowledge_export((pending,), export_revision='other-segment')


def test_projection_removal_and_upper_bound_are_atomic_and_replayable(store):
    # OP5 (#1491): additive removal/upper bound; the replay oracle above is unchanged.
    pending = event('keep')
    store.append_pending(pending)
    first = ProjectionCheckpoint('index', 'g1', 'r1', 'p1')
    rows = tuple(ProjectionRow(k, 'r1', k.encode()) for k in ('a', 'b', 'c'))
    store.apply_projection(first, rows, expected=None)
    assert [r.key for r in store.projection_rows('index', before='c')] == ['a', 'b']
    assert [r.key for r in store.projection_rows('index', after='a', before='c')] == ['b']
    second = ProjectionCheckpoint('index', 'g1', 'r2', 'p2')
    with pytest.raises(StoreError, match='^operational_input$'):
        store.apply_projection(second, (ProjectionRow('a', 'r2', b'x'),), expected=first, removed=('a',))
    with pytest.raises(StoreError, match='^operational_limit$'):
        store.apply_projection(second, rows[:1], expected=first, removed=tuple(f'k{i}' for i in range(100)))
    with pytest.raises(StoreError, match='^operational_input$'):
        store.apply_projection(second, (), expected=first, removed=['a'])
    store.apply_projection(second, (ProjectionRow('d', 'r2', b'd'),), expected=first, removed=('a', 'missing'))
    store.apply_projection(second, (ProjectionRow('d', 'r2', b'd'),), expected=first, removed=('a', 'missing'))
    with pytest.raises(ConditionFailed):
        # Same checkpoint, different removals: a replay must match the batch.
        store.apply_projection(second, (ProjectionRow('d', 'r2', b'd'),), expected=first, removed=('b',))
    assert [r.key for r in store.projection_rows('index')] == ['b', 'c', 'd']
    assert store.pending() == (pending,)


def test_pending_batch_is_atomic_and_prune_retires_only_acknowledged_rows(store):
    # OP4 (#1490): new batch/retention API; single-row oracles stay above.
    first, second, third = event('b1'), event('b2'), event('b3', b'{"count":3}')
    assert store.append_pending_batch((first, second)) == (True, True)
    assert store.append_pending_batch((first, second)) == (False, False)
    with pytest.raises(ConditionFailed, match='^operational_event_conflict$'):
        store.append_pending_batch((third, event('b2', b'changed')))
    assert store.pending() == (first, second)  # the conflict rolled back b3 too
    with pytest.raises(StoreError, match='^operational_input$'):
        store.append_pending_batch((third, third))
    with pytest.raises(StoreError, match='^operational_limit$'):
        store.append_pending_batch(tuple(event(f'x{i}') for i in range(101)))
    assert store.append_pending_batch((second, third)) == (False, True)
    stats = store.pending_stats()
    assert (stats.rows, stats.bytes, stats.oldest, stats.exported_rows) == (3, 11 + 11 + 11, NOW, 0)
    with pytest.raises(ConditionFailed, match='^operational_export_conflict$'):
        store.prune_exported((first,), export_revision='r1')  # never deletes an unexported row
    store.acknowledge_export((first, second), export_revision='r1')
    with pytest.raises(ConditionFailed, match='^operational_export_conflict$'):
        store.prune_exported((first,), export_revision='other')
    assert [(e.event, e.export_revision) for e in store.exported()] == [(first, 'r1'), (second, 'r1')]
    assert store.pending() == (third,) and store.pending_stats().exported_rows == 2
    assert store.prune_exported((first, second), export_revision='r1') == 2
    assert store.prune_exported((first, second), export_revision='r1') == 0  # lost reply replay
    assert store.exported() == () and store.pending() == (third,)
    assert store.pending_stats() == type(stats)(1, 11, NOW, 0)


def _pending_crash(path, committed, signal):
    import os
    s = OperationalStore(path, deployment_id=DEPLOYMENT)
    original = s._commit
    def crash(c):
        if committed:
            original(c)
        signal.send('committed' if committed else 'uncommitted')
        os._exit(77)
    s._commit = crash
    s.append_pending(event('crash'))


@pytest.mark.parametrize('committed', [False, True])
def test_pending_survives_real_commit_boundary_death(store, committed):
    # LS1's process helper proves object bytes; this proves export obligations.
    import multiprocessing
    ctx = multiprocessing.get_context('spawn')
    reader, writer = ctx.Pipe(duplex=False)
    process = ctx.Process(target=_pending_crash, args=(str(store.path), committed, writer))
    process.start()
    try:
        assert reader.poll(20)
        assert reader.recv() == ('committed' if committed else 'uncommitted')
        process.join(20)
        assert process.exitcode == 77
        reopened = OperationalStore(store.path, deployment_id=DEPLOYMENT)
        try:
            assert reopened.pending() == ((event('crash'),) if committed else ())
        finally:
            reopened.close()
    finally:
        if process.is_alive():
            process.terminate()
            process.join()
        reader.close()
        writer.close()


@contextmanager
def disk_full(store):
    with store._connection() as c:
        previous_limit = c.execute('PRAGMA max_page_count').fetchone()[0]
        pages = c.execute('PRAGMA page_count').fetchone()[0]
        c.execute(f'PRAGMA max_page_count={pages}')
    try:
        yield
    finally:
        with store._connection() as c:
            assert c.execute(f'PRAGMA max_page_count={previous_limit}').fetchone()[0] == previous_limit


def test_pending_disk_full_and_commit_response_loss_preserve_state(store, monkeypatch):
    store.append_pending(event())
    exported = event('export')
    store.append_pending(exported)
    small = event('e2')
    large = event('full', b'x' * 65536)
    with disk_full(store):
        with pytest.raises(StoreError, match='^store_full$'):
            store.append_pending(large)
        assert store.pending() == (event(), exported)
        assert store.status.state is PersistenceState.DEGRADED
        assert store.status.code == 'store_full'

        # Export maintenance and a small admission can commit before the
        # store has capacity to allocate pages for the refused admission.
        store.acknowledge_export((exported,), export_revision='receipt')
        assert store.status.code == 'store_full'
        assert store.prune_exported((exported,), export_revision='receipt') == 1
        assert store.status.code == 'store_full'
        assert store.append_pending(small) is True
        assert store.status.code == 'store_full'
        with pytest.raises(StoreError, match='^store_full$'):
            store.append_pending(large)
        assert store.pending() == (event(), small)
        assert store.status.state is PersistenceState.DEGRADED
        assert store.status.code == 'store_full'
    assert store.pending() == (event(), small)
    assert store.append_pending(event()) is False
    assert store.status.code == 'store_full'
    assert store.append_pending(large) is True
    assert store.status.state is PersistenceState.READY
    assert store.status.code == 'validated'
    assert store.pending() == (event(), small, large)

    reused = event('reused', large.payload)
    oversized = tuple(event(f'large-{i}', large.payload) for i in range(4))
    store.acknowledge_export((large,), export_revision='receipt')
    with disk_full(store):
        with pytest.raises(StoreError, match='^store_full$'):
            store.append_pending_batch(oversized)
        assert store.prune_exported((large,), export_revision='receipt') == 1
        assert store.status.code == 'store_full'
        # An admission can use freed pages with the growth cap still set.
        assert store.append_pending(reused) is True
        assert store.status.state is PersistenceState.READY

    calls = []
    original_commit = store._commit
    def lose_response(c):
        calls.append(True)
        original_commit(c)
        raise OSError('must not escape')
    with monkeypatch.context() as patch:
        patch.setattr(store, '_commit', lose_response)
        with pytest.raises(CommitUnknown, match='^operational_commit_unknown$'):
            store.append_pending(event('unknown'))
    assert calls == [True]
    assert store.status.state is PersistenceState.DEGRADED
    assert store.status.code == 'operational_commit_unknown'
    assert store.pending() == (event(), small, reused, event('unknown'))
    later = event('later', b'y' * 65536)
    with disk_full(store):
        with pytest.raises(StoreError, match='^store_full$'):
            store.append_pending_batch(oversized)
        assert store.status.code == 'operational_commit_unknown'
    assert store.append_pending(later) is True
    assert store.status.state is PersistenceState.DEGRADED
    assert store.status.code == 'operational_commit_unknown'
    assert store.pending() == (event(), small, later, reused, event('unknown'))


def test_schema_migration_preserves_pending_and_rejects_foreign_version(store):
    import sqlite3
    from hivemind_storage.operational import V1, V2
    store.append_pending(event())
    store.close()
    with sqlite3.connect(store.path) as c:
        for table in V2.keys() - V1.keys():
            c.execute(f'DROP TABLE {table}')
        c.execute('PRAGMA user_version=1')
    migrated = OperationalStore(store.path, deployment_id=DEPLOYMENT)
    try:
        assert migrated.pending() == (event(),)
        with sqlite3.connect(store.path) as c:
            assert c.execute('PRAGMA user_version').fetchone() == (2,)
    finally:
        migrated.close()
    with sqlite3.connect(store.path) as c:
        c.execute('PRAGMA user_version=999')
    before = store.path.read_bytes()
    with pytest.raises(StoreError, match='^store_schema$'):
        OperationalStore(store.path, deployment_id=DEPLOYMENT, create=True)
    assert store.path.read_bytes() == before


def test_corrupt_pending_payload_refuses_readiness(store):
    import sqlite3
    store.append_pending(event())
    store.close()
    with sqlite3.connect(store.path) as c:
        c.execute("UPDATE pending SET payload=x'00'")
    with pytest.raises(StoreError, match='^store_corrupt$'):
        OperationalStore(store.path, deployment_id=DEPLOYMENT)


def test_source_replacement_freshness_and_volatile_restart(store):
    from datetime import timedelta
    record = CatalogRecord('space', 'incarnation-1', 'meta-r1', 'Space', 'owner')
    binding = SourceBinding('space', 'incarnation-1', 'meta-r1', 'core.jobs', 'epoch-1')
    store.put_catalog(record, expected=None)
    assert store.source_epoch('space', 'core.jobs') is None  # OP3: exact CAS input for a replacement
    store.bind_source(binding, expected_epoch=None)
    assert store.source_epoch('space', 'core.jobs') == 'epoch-1'
    assert store.source_epoch('space', 'other.source') is None
    value = Observation(binding, 'running', 'jobs-r1', 1, NOW, 1, Freshness.FRESH, volatile=True)
    store.put_observation(value)
    assert store.observations('space', now=NOW)[0].freshness is Freshness.FRESH
    assert store.observations('space', now=NOW+timedelta(seconds=61))[0].freshness is Freshness.STALE
    reopened = OperationalStore(store.path, deployment_id=DEPLOYMENT)
    try:
        assert reopened.observations('space', now=NOW)[0].freshness is Freshness.STALE
    finally:
        reopened.close()
    replacement = SourceBinding('space', 'incarnation-1', 'meta-r1', 'core.jobs', 'epoch-2')
    with pytest.raises(ConditionFailed):
        store.bind_source(replacement, expected_epoch='wrong')
    store.bind_source(replacement, expected_epoch='epoch-1')
    assert store.source_epoch('space', 'core.jobs') == 'epoch-2'
    with pytest.raises(ConditionFailed):
        store.put_observation(value)
    assert store.observations('space', now=NOW) == ()
    # A catalog revision change retires the binding with the rows.
    store.put_catalog(CatalogRecord('space', 'incarnation-1', 'meta-r2', 'Space', 'owner'), expected=record)
    assert store.source_epoch('space', 'core.jobs') is None


async def test_runtime_owned_cancel_drain_lock_admission_and_restart(tmp_path):
    import asyncio
    import sqlite3
    from types import SimpleNamespace
    from live_mem.core.operational import OperationalRuntime, initialize, get_operational_runtime
    cfg = SimpleNamespace(operational_directory=str(tmp_path))
    initialize(cfg)
    runtime = OperationalRuntime(cfg)
    assert runtime.status.state is PersistenceState.RECONCILING
    await runtime.start()
    assert get_operational_runtime() is runtime
    assert runtime.status.state is PersistenceState.RECONCILING
    runtime.mark_reconciled(token=runtime.reconciliation_token)
    assert runtime.status.state is PersistenceState.READY
    blocker = sqlite3.connect(runtime.store.path, isolation_level=None)
    blocker.execute('BEGIN IMMEDIATE')
    try:
        handle = runtime.begin('append_pending', event())
        waiter = asyncio.create_task(handle.wait())
        await asyncio.sleep(.02)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert not handle.done
        handles = [runtime.begin('append_pending', event(f'e{i+2}')) for i in range(15)]
        with pytest.raises(StoreError, match='^operational_busy$'):
            runtime.begin('pending')
        closing = asyncio.create_task(runtime.close())
        await asyncio.sleep(.01)
        assert not closing.done()
        with pytest.raises(StoreError, match='^operational_closed$'):
            runtime.begin('pending')
        blocker.rollback()
        await closing
        assert await handle.wait() is True
        assert all(h.done for h in handles)
    finally:
        blocker.close()
        await runtime.close()
    reopened = OperationalRuntime(cfg)
    await reopened.start()
    try:
        assert reopened.status.state is PersistenceState.RECONCILING
        assert len(await reopened.begin('pending').wait()) == 16
    finally:
        await reopened.close()


def test_provisioning_never_replaces_missing_database(tmp_path):
    from types import SimpleNamespace
    from live_mem.core.operational import initialize, DATABASE, MARKER
    cfg = SimpleNamespace(operational_directory=str(tmp_path))
    initialize(cfg)
    marker = (tmp_path / MARKER).read_bytes()
    initialize(cfg)  # Existing healthy volume is verified, not replaced.
    (tmp_path / DATABASE).unlink()
    with pytest.raises(StoreError, match='^store_open$'):
        initialize(cfg)
    assert (tmp_path / MARKER).read_bytes() == marker
    assert not (tmp_path / DATABASE).exists()


def test_pending_lock_timeout_refuses_without_effect(store):
    import sqlite3
    import time
    store.busy_timeout_ms = 40
    with sqlite3.connect(store.path, isolation_level=None) as blocker:
        blocker.execute('BEGIN IMMEDIATE')
        start = time.monotonic()
        with pytest.raises(StoreError, match='^store_busy$'):
            store.append_pending(event())
        assert .02 <= time.monotonic()-start < 1
        blocker.rollback()
    assert store.pending() == ()
    assert store.status.state is PersistenceState.DEGRADED
    assert store.status.code == 'store_busy'

    large = event(payload=b'x' * 65536)
    with disk_full(store):
        with pytest.raises(StoreError, match='^store_full$'):
            store.append_pending(large)
        assert store.status.code == 'store_full'
        with sqlite3.connect(store.path, isolation_level=None) as blocker:
            blocker.execute('BEGIN IMMEDIATE')
            with pytest.raises(StoreError, match='^store_busy$'):
                store.append_pending(large)
            blocker.rollback()
        assert store.status.code == 'store_full'
        assert store.pending() == ()
    assert store.append_pending(large) is True
    assert store.status.state is PersistenceState.READY




async def test_runtime_failed_validation_is_degraded_without_replacement(tmp_path):
    from types import SimpleNamespace
    from live_mem.core.operational import OperationalRuntime
    runtime = OperationalRuntime(SimpleNamespace(operational_directory=str(tmp_path)))
    try:
        with pytest.raises(StoreError, match='^operational_identity$'):
            await runtime.start()
        assert runtime.status.state is PersistenceState.DEGRADED
        assert list(tmp_path.iterdir()) == []
    finally:
        await runtime.close()


@pytest.mark.parametrize('method,kwargs', [
    ('catalog_page', {'limit': 101}), ('catalog_page', {'after': 'x'*1025}),
    ('pending', {'limit': 0}), ('checkpoint', {'name': ''}),
    ('projection_rows', {'name': 'p', 'after': 'x'*1025}),
])
def test_invalid_read_arguments_preserve_ready(store, method, kwargs):
    with pytest.raises(StoreError, match='^operational_(input|limit)$'):
        getattr(store, method)(**kwargs)
    assert store.status.state is PersistenceState.READY
    assert store.pending() == ()


def test_observation_capacity_refuses_101st_without_poisoning_reads(store):
    record = CatalogRecord('space', 'incarnation-1', 'r1', 'Space', '')
    binding = SourceBinding('space', 'incarnation-1', 'r1', 'core.jobs', 'e1')
    store.put_catalog(record, expected=None)
    store.bind_source(binding, expected_epoch=None)
    for i in range(100):
        store.put_observation(Observation(binding, f'm{i:03}', 'r1', 1, NOW, i, Freshness.FRESH))
    with pytest.raises(StoreError, match='^operational_limit$'):
        store.put_observation(Observation(binding, 'overflow', 'r1', 1, NOW, 1, Freshness.FRESH))
    assert len(store.observations('space', now=NOW)) == 100
    store.put_observation(Observation(binding, 'm000', 'r2', 2, NOW, 7, Freshness.FRESH))
    assert store.observations('space', now=NOW)[0].value == 7
    assert store.status.state is PersistenceState.READY
    # A preexisting/out-of-band overflow is corruption, not a caller error.
    import sqlite3
    with sqlite3.connect(store.path) as c:
        c.execute("INSERT INTO observations SELECT space_id,incarnation,catalog_revision,source,source_epoch,'raw-overflow',source_revision,sequence,observed_at,value,freshness,process_epoch,volatile FROM observations LIMIT 1")
    with pytest.raises(StoreError, match='^store_corrupt$'):
        store.observations('space', now=NOW)
    assert store.status.state is PersistenceState.DEGRADED
    store.close()
    with pytest.raises(StoreError, match='^store_corrupt$'):
        OperationalStore(store.path, deployment_id=DEPLOYMENT)


@pytest.mark.parametrize('rows', [(None,), (object(),), (ProjectionRow([], 'r1', b'kept'),)])
def test_malformed_projection_rows_have_fixed_errors_without_effect(store, rows):
    checkpoint = ProjectionCheckpoint('p', 'g', 'r1', 'offset')
    with pytest.raises(StoreError, match='^operational_input$'):
        store.apply_projection(checkpoint, rows, expected=None)
    assert store.checkpoint('p') is None
    assert store.status.state is PersistenceState.READY


async def test_reset_invalidates_runtime_readiness(tmp_path):
    import sqlite3
    from types import SimpleNamespace
    from live_mem.core.operational import OperationalRuntime, initialize
    cfg = SimpleNamespace(operational_directory=str(tmp_path))
    initialize(cfg)
    runtime = OperationalRuntime(cfg)
    await runtime.start()
    try:
        cp = ProjectionCheckpoint('p','g','r1','pos')
        await runtime.begin('apply_projection', cp, (), expected=None).wait()
        before = runtime.reconciliation_token
        runtime.mark_reconciled(token=before)
        assert runtime.status.state is PersistenceState.READY
        blocker = sqlite3.connect(runtime.store.path, isolation_level=None)
        blocker.execute('BEGIN IMMEDIATE')
        try:
            reset = runtime.begin('reset_projection', 'p', expected=cp)
            assert runtime.status.state is PersistenceState.RECONCILING
            with pytest.raises(StoreError, match='^operational_reconciliation$'):
                runtime.mark_reconciled(token=before)
            with pytest.raises(StoreError, match='^operational_reconciliation$'):
                _ = runtime.reconciliation_token
            blocker.rollback()
            await reset.wait()
        finally:
            blocker.close()
        with pytest.raises(StoreError, match='^operational_reconciliation$'):
            runtime.mark_reconciled(token=before)
        current = runtime.reconciliation_token
        runtime.mark_reconciled(token=current)
        assert runtime.status.state is PersistenceState.READY
        await runtime.begin('reset_catalog').wait()
        assert runtime.status.state is PersistenceState.RECONCILING
        with pytest.raises(StoreError, match='^operational_reconciliation$'):
            runtime.mark_reconciled(token=current)
    finally:
        await runtime.close()


@pytest.mark.parametrize('boundary', ['catalog', 'catalog_page', 'put_catalog',
    'observations', 'put_observation', 'bind_source', 'checkpoint', 'projection_rows',
    'append_pending', 'acknowledge_export'])
def test_corrupt_retained_rows_degrade_at_runtime(store, boundary):
    import sqlite3
    record = CatalogRecord('space', 'i', 'r1', 'Space', '')
    binding = SourceBinding('space', 'i', 'r1', 'jobs', 'e1')
    observation = Observation(binding, 'running', 'r1', 1, NOW, 1, Freshness.FRESH)
    checkpoint = ProjectionCheckpoint('p', 'g', 'r1', 'pos')
    store.append_pending(event())
    store.put_catalog(record, expected=None)
    store.bind_source(binding, expected_epoch=None)
    store.put_observation(observation)
    store.apply_projection(checkpoint, (ProjectionRow('k', 'r1', b'ok'),), expected=None)
    table, column = (('catalog', 'name') if boundary in {'catalog', 'catalog_page', 'put_catalog'} else
        ('observations', 'source_revision') if boundary in {'observations', 'put_observation'} else
        ('source_bindings', 'epoch') if boundary == 'bind_source' else
        ('checkpoints', 'position') if boundary == 'checkpoint' else
        ('pending', 'export_revision') if boundary in {'append_pending', 'acknowledge_export'} else
        ('projections', 'source_revision'))
    with sqlite3.connect(store.path) as c:
        c.execute(f'UPDATE {table} SET {column}=?', ('x'*2000,))
    calls = {
        'catalog': lambda: store.catalog('space'), 'catalog_page': store.catalog_page,
        'put_catalog': lambda: store.put_catalog(record, expected=record),
        'observations': lambda: store.observations('space', now=NOW),
        'put_observation': lambda: store.put_observation(observation),
        'bind_source': lambda: store.bind_source(binding, expected_epoch='e1'),
        'checkpoint': lambda: store.checkpoint('p'),
        'projection_rows': lambda: store.projection_rows('p'),
        'append_pending': lambda: store.append_pending(event()),
        'acknowledge_export': lambda: store.acknowledge_export((event(),), export_revision='export-1'),
    }
    with pytest.raises(StoreError, match='^store_corrupt$'):
        calls[boundary]()
    assert store.status.state is PersistenceState.DEGRADED
    assert store.status.code == 'store_corrupt'
