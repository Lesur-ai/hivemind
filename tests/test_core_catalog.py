"""OP2 integration oracles absent from OP1's store-only qualification.

Search/reuse decisions: PLAN-1488-core-catalog. Real object adapter + real OP1;
no second model of conditional object persistence or catalog transactions.
"""
import asyncio
import json
from types import SimpleNamespace

import pytest

from live_mem.core.operational import OperationalRuntime, initialize
from live_mem.core.storage import SQLiteStorageService
from tests.test_sqlite_storage_integration import DEPLOYMENT, settings


@pytest.fixture
async def catalog(tmp_path, monkeypatch):
    from live_mem.core import core_catalog as module
    directory = tmp_path / 'operational'
    directory.mkdir(mode=0o700)
    config = SimpleNamespace(operational_directory=str(directory))
    initialize(config)
    runtime = OperationalRuntime(config)
    await runtime.start()
    storage = SQLiteStorageService(settings(tmp_path / 'objects.db'))
    value = module.CoreCatalog(runtime, storage, page_size=2)
    monkeypatch.setattr(module, '_catalog', value)
    yield value
    await value.close()
    await runtime.close()
    await storage.close_exact_io()
    await storage.close_legacy_io()


async def seed(catalog, space='alpha', incarnation='first'):
    s = catalog.storage
    await s.put_json(f'{space}/_meta.json', dict(space_id=space, created_at='2026-10-30T00:00:00Z',
        owner='owner', description='description', catalog_incarnation=incarnation,
        graph_memory={'token': 'SECRET'}))
    await s.put(f'{space}/_rules.md', 'rules')
    await s.put(f'{space}/live/.keep', '')
    await s.put(f'{space}/bank/.keep', '')


async def finish(catalog):
    for _ in range(100):
        if await catalog.reconcile_step():
            return
    pytest.fail('bounded fixture did not finish')


async def test_authorized_catalog_query_has_no_request_inventory(catalog, monkeypatch):
    """OP6 adds the public consumer to OP2's real SQLite/no-I/O oracle."""
    from live_mem.core.space import SpaceService
    from live_mem.auth import context
    from live_mem.core import operational
    monkeypatch.setattr(operational, '_runtime', catalog.runtime)
    identity = dict(permissions=['admin'], type='token', client_name='catalog-test')
    monkeypatch.setattr(context, '_get_effective_token_info', lambda: identity)
    for sid in ('alpha', 'beta', 'private'):
        await seed(catalog, sid)
    await finish(catalog)
    async def forbidden(*args, **kwargs):
        pytest.fail('catalog consumer performed request-time canonical I/O')
    for name in ('list_prefixes', 'get_json', 'list_objects', 'list_exact_page'):
        monkeypatch.setattr(catalog.storage, name, forbidden)
    monkeypatch.setattr('live_mem.core.space.get_storage', lambda: catalog.storage)
    service = SpaceService()
    page = await service.page_spaces(allowed_space_ids=['alpha', 'beta'], limit=1, include_long=True)
    assert page['status'] == 'ok' and page['total'] == 2
    assert page['spaces'][0]['space_id'] == 'alpha'
    assert page['spaces'][0]['live_notes_count'] == 0
    assert page['spaces'][0]['long']['documents'] is None
    assert page['spaces'][0]['consolidation_status'] == 'no_recent_history'
    assert page['ordering_version'] == 2
    follow = await service.page_spaces(allowed_space_ids=['alpha', 'beta'], limit=1,
                                      cursor=page['next_cursor'], include_long=True)
    assert [r['space_id'] for r in follow['spaces']] == ['beta']
    legacy = await service.list_spaces(allowed_space_ids=['alpha', 'beta'])
    assert legacy['total'] == 2 and len(legacy['spaces']) == 2
    empty = await service.page_spaces(allowed_space_ids=['alpha'], match_none=True)
    assert empty['status'] == 'ok' and empty['total'] == 0 and empty['spaces'] == []
    catalog.invalidate('alpha', lifecycle=True)
    refused = await service.page_spaces(allowed_space_ids=['alpha', 'beta'], limit=1,
                                       cursor=page['next_cursor'], include_long=True)
    assert refused['code'] == 'cursor_invalid'


async def test_catalog_query_rebuild_is_not_successful_empty(catalog, monkeypatch):
    from live_mem.core.space import SpaceService
    result = await SpaceService().page_spaces()
    assert result['status'] == 'error' and result['code'] == 'listing_unavailable'


async def token_authorizer(monkeypatch, storage, name='alice', email='alice@example.test',
                           *, permissions=('admin',), space_ids=()):
    """Real v2 registry + validate_token shape, without synthetic email claims."""
    from hashlib import sha256
    from live_mem.core import tokens, auth_runtime
    from live_mem.auth import context
    from live_mem.core.models import TokenInfo, TokensStore
    raw = 'lm_restore_authorizer_test_only_'+name
    record = TokenInfo(hash='sha256:'+sha256(raw.encode()).hexdigest(), name=name, email=email,
                       permissions=list(permissions), space_ids=list(space_ids), created_at='2026-10-30T00:00:00Z')
    existing = await storage.get_json('_system/tokens.json')
    assert existing is None or existing['version'] == 2
    store = TokensStore(**existing) if existing else TokensStore(version=2)
    store.tokens = [token for token in store.tokens if token.hash != record.hash] + [record]
    await storage.put_json('_system/tokens.json', store.model_dump())
    service = tokens.TokenService()
    monkeypatch.setattr(tokens, 'get_storage', lambda: storage)
    monkeypatch.setattr(tokens, 'get_token_service', lambda: service)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: None)
    info = await service.validate_token(raw)
    assert info['type'] == 'token' and 'email' not in info
    monkeypatch.setattr(context, 'get_effective_token_info', lambda: info)
    return info, service


async def test_restore_authorizer_registry_snapshot_reference_and_bootstrap(catalog, monkeypatch):
    from live_mem.core.backup import restore_authorization
    from live_mem.auth import context, middleware
    from hivemind_inference.space_archive import ArchiveError
    info, service = await token_authorizer(monkeypatch, catalog.storage, 'admin')
    first = (await restore_authorization())['authorized_by']
    assert first['kind'] == 'credential' and first['owner_email'] == 'alice@example.test'
    assert first['reference'].startswith('credential:v1:')
    store = await service._load_store()
    store.tokens[0].name = 'renamed'
    store.tokens[0].email = 'updated@example.test'
    await service._save_store(store)
    updated = (await restore_authorization())['authorized_by']
    assert updated['reference'] == first['reference'] and updated['name'] == 'renamed'
    assert updated['owner_email'] == 'updated@example.test'
    assert info['token_hash'] not in json.dumps([first, updated])
    store.tokens[0].revoked = True
    await service._save_store(store)
    with pytest.raises(ArchiveError, match='backup_authorizer_unavailable'):
        await restore_authorization()
    configured = SimpleNamespace(admin_bootstrap_key='restore-bootstrap-fixture-only')
    monkeypatch.setattr(middleware, 'get_settings', lambda: configured)
    ingress = middleware.AuthMiddleware.__new__(middleware.AuthMiddleware)
    bootstrap = await ingress._validate_token(configured.admin_bootstrap_key)
    assert bootstrap['type'] == 'bootstrap' and bootstrap['token_hash'] is None
    monkeypatch.setattr(context, 'get_effective_token_info', lambda: bootstrap)
    authorizer = (await restore_authorization())['authorized_by']
    assert authorizer['kind'] == 'bootstrap' and authorizer['reference'] != first['reference']


async def test_canonical_equality_warm_reads_and_unknown(catalog, monkeypatch):
    await seed(catalog)
    # A valid creation-sized UTF-8 ontology must fit OP1's payload bound;
    # escaping each Unicode character would spuriously exceed 64 KiB.
    from hashlib import sha256
    meta = await catalog.storage.get_json('alpha/_meta.json')
    content = '# ' + 'é' * 12000
    meta['ontology_setup'] = dict(mode='named', name='fixture', content=content,
                                  sha256=sha256(content.encode()).hexdigest())
    await catalog.storage.put_json('alpha/_meta.json', meta)
    for path, body in [('live/20261029T120000_a_progress_abcd.md', 'é'),
            ('live/old.md', 'abc'), ('live/_origin/x.json', 'internal'),
            ('live/.hidden.md', 'hidden'), ('bank/context.md', 'hello'),
            ('bank/MANIFEST.json', '{}'), ('bank/_meta.json', '{}'),
            ('bank/_internal/note.md', 'internal')]:
        await catalog.storage.put('alpha/' + path, body)
    await finish(catalog)
    result = await catalog.query()
    assert result.complete
    row, = result.rows
    assert row.freshness == 'fresh'
    assert row.metadata['description'] == 'description'
    assert row.metadata['ontology_setup']['content'] == content
    assert (row.short_count, row.short_bytes, row.mid_count, row.mid_bytes) == (2, 5, 1, 5)
    assert 'SECRET' not in json.dumps(row.metadata)
    assert row.incarnation == 'first'
    from hivemind_storage.operational import SourceBinding, Observation, Freshness
    from datetime import datetime, timezone
    binding = SourceBinding('alpha', row.incarnation, row.revision, 'graph.long', 'graph-epoch')
    await catalog.runtime.begin('bind_source', binding, expected_epoch=None).wait()
    await catalog.runtime.begin('put_observation', Observation(binding, 'documents', 'graph-r1',
        1, datetime.now(timezone.utc), 1, Freshness.FRESH)).wait()
    # Actual measured warmed query contract: forbid every inventory operation.
    async def forbidden(*a, **kw):
        pytest.fail('warmed catalog read performed canonical inventory I/O')
    with monkeypatch.context() as patch:
        for method in ['list_exact_page', 'list_objects', 'list_prefixes', 'get',
                'get_json', 'exists', 'read_exact_observation']:
            patch.setattr(catalog.storage, method, forbidden)
        assert (await catalog.query()).rows == result.rows
        gauges = await catalog.core_gauges('alpha')
        assert gauges['short_pending'] == 2 and gauges['mid_files'] == 1
    catalog.invalidate('alpha')
    unknown, = (await catalog.query()).rows
    assert unknown.freshness == 'stale' and unknown.short_count == 2
    assert unknown.metadata['description'] == 'description'
    assert unknown.observed_at == row.observed_at  # never relabel old values current
    await catalog.storage.delete('alpha/live/old.md')  # missed-source repair
    await finish(catalog)
    assert (await catalog.query()).rows[0].short_count == 1
    # Core count changes and Graph-only metadata updates cannot retire OP3's
    # source binding. Core metadata has its own revision, separate from gauges.
    meta = await catalog.storage.get_json('alpha/_meta.json')
    meta['graph_memory']['push_count'] = 1
    await catalog.storage.put_json('alpha/_meta.json', meta)
    await finish(catalog)
    assert (await catalog.query()).rows[0].revision == row.revision
    observations = await catalog.runtime.begin('observations', 'alpha', now=datetime.now(timezone.utc)).wait()
    assert [o.value for o in observations if o.binding.source == 'graph.long'] == [1]
    # Interrupted delete with all commit prerequisites still present: canonical
    # lifecycle evidence must prevent falsely certifying the surviving payload.
    await catalog.storage.put_json('alpha/_catalog_transition.json',
                                   {'version': 1, 'operation': 'delete'})
    await finish(catalog)
    interrupted, = (await catalog.query()).rows
    assert interrupted.freshness == 'stale' and interrupted.short_count == 1
    assert not (await catalog.query()).complete


async def test_restart_progress_delete_recreate_and_uncertain_listing(catalog, monkeypatch):
    from live_mem.core.core_catalog import CoreCatalog
    await seed(catalog)
    await seed(catalog, 'beta', 'second')
    await catalog.reconcile_step()
    checkpoint = await catalog.runtime.begin('checkpoint', 'core.catalog.scan').wait()
    assert checkpoint is not None and checkpoint.position
    restarted = CoreCatalog(catalog.runtime, catalog.storage, page_size=2)
    assert not (await restarted.query()).complete
    assert all(r.freshness == 'stale' for r in (await restarted.query()).rows)
    # A missed creation before the persisted cursor must be found before
    # restart coverage can become complete, rather than waiting a repair period.
    await seed(catalog, 'aardvark', 'missed-create')
    await finish(restarted)
    assert len((await restarted.query()).rows) == 3
    await catalog.storage.delete('alpha/_meta.json')
    restarted.invalidate('alpha')
    await finish(restarted)
    assert [r.space_id for r in (await restarted.query()).rows] == ['aardvark', 'beta']
    await seed(catalog, incarnation='replacement')
    await finish(restarted)
    assert next(r for r in (await restarted.query()).rows if r.space_id == 'alpha').incarnation == 'replacement'
    original = catalog.storage.list_exact_page
    async def unavailable(prefix, **kw):
        if prefix.startswith('alpha/'):
            raise RuntimeError('SECRET provider outage')
        return await original(prefix, **kw)
    monkeypatch.setattr(catalog.storage, 'list_exact_page', unavailable)
    restarted.invalidate('alpha')
    await finish(restarted)
    row = next(r for r in (await restarted.query()).rows if r.space_id == 'alpha')
    assert row.freshness == 'stale' and row.short_count == 0
    await restarted.close()


async def test_mutation_epoch_and_single_flight_fence_publication(catalog, monkeypatch):
    from live_mem.core.core_catalog import catalog_mutation
    await seed(catalog)
    await finish(catalog)
    entered, release = asyncio.Event(), asyncio.Event()
    @catalog_mutation()
    async def effect(space_id):
        await catalog.storage.put(f'{space_id}/live/new.md', 'new')
        entered.set()
        await release.wait()
    task = asyncio.create_task(effect('alpha'))
    await entered.wait()
    await asyncio.gather(catalog.reconcile_step(), catalog.reconcile_step())
    assert (await catalog.query()).rows[0].freshness == 'stale'
    release.set()
    await task
    await finish(catalog)
    assert (await catalog.query()).rows[0].short_count == 1
    original = catalog.storage.list_exact_page
    changed = False
    async def race(prefix, **kw):
        nonlocal changed
        result = await original(prefix, **kw)
        if prefix == 'alpha/' and not changed:
            changed = True
            catalog.invalidate('alpha')
        return result
    monkeypatch.setattr(catalog.storage, 'list_exact_page', race)
    await catalog.reconcile_space('alpha')
    assert (await catalog.query()).rows[0].freshness == 'stale'
    await finish(catalog)
    # Publication itself awaits SQL: a notification in that window must not
    # stamp an older canonical observation with a post-mutation observation time.
    from datetime import datetime, timezone
    begin, mutation_at = catalog.runtime.begin, None
    def during_publication(method, *args, **kwargs):
        nonlocal mutation_at
        if method == 'put_catalog' and mutation_at is None:
            mutation_at = datetime.now(timezone.utc)
            catalog.invalidate('alpha')
        return begin(method, *args, **kwargs)
    monkeypatch.setattr(catalog.runtime, 'begin', during_publication)
    await catalog.reconcile_space('alpha')
    retained, = (await catalog.query()).rows
    assert retained.freshness == 'stale'
    assert datetime.fromisoformat(retained.observed_at) <= mutation_at


async def test_committed_effect_survives_publication_failure(catalog, monkeypatch):
    from live_mem.core import live, storage as storage_module
    from live_mem.auth import context
    await seed(catalog)
    await finish(catalog)
    monkeypatch.setattr(live, 'get_storage', lambda: catalog.storage)
    monkeypatch.setattr(storage_module, 'get_storage', lambda: catalog.storage)
    monkeypatch.setattr(context, 'get_current_agent_name', lambda: 'catalog-test')
    original = catalog.runtime.begin
    def unavailable(method, *args, **kwargs):
        if method in ('put_catalog', 'apply_projection', 'put_observation'):
            raise RuntimeError('SECRET publication error')
        return original(method, *args, **kwargs)
    monkeypatch.setattr(catalog.runtime, 'begin', unavailable)
    result = await live.LiveService().write_note('alpha', 'progress', 'once')
    assert result['status'] == 'created'
    await catalog.reconcile_space('alpha')
    row, = (await catalog.query()).rows
    assert row.freshness == 'stale' and row.short_count == 0
    assert (await catalog.storage.get('alpha/live/' + result['filename'])).endswith('once')


async def test_mesh_staging_tombstones_and_critical_evidence(catalog):
    # Reuse the canonical bootstrap fixture rather than inventing protocol
    # state. New oracle: the operational catalog's committed-view boundary.
    from tests.test_hivemind_bootstrap import _seed_source, SOURCE
    from live_mem.core.analytics.snapshots import SpaceSampler
    from live_mem.core.hivemind import HivemindStateStore, Tombstone
    await _seed_source(catalog.storage)
    await finish(catalog)
    row, = (await catalog.query()).rows
    assert row.freshness == 'fresh' and (row.short_count, row.mid_count) == (1, 2)
    staged = f'{SOURCE}/_hivemind/staging/uncommitted/bank/leak.md'
    await catalog.storage.put(staged, 'uncommitted')
    catalog.invalidate(SOURCE)
    await finish(catalog)
    assert (await catalog.query()).rows[0].freshness == 'stale'
    gauges = await SpaceSampler(SimpleNamespace(_storage=catalog.storage)).gauges(SOURCE)
    assert not gauges['short_available'] and gauges['short_pending'] is None
    await catalog.storage.delete(staged)
    protocol = HivemindStateStore(catalog.storage, SOURCE)
    note = '20260101T000000_alice_observation_ab12cd34'
    await protocol.add_tombstone(Tombstone(note_id=note, deleted_by_node_id='source'))
    gauges = await SpaceSampler(SimpleNamespace(_storage=catalog.storage)).gauges(SOURCE)
    assert gauges['short_pending'] == 0  # cold fallback uses the same tombstones
    await finish(catalog)
    row, = (await catalog.query()).rows
    assert row.freshness == 'fresh' and row.short_count == 0
    gauges = await SpaceSampler(SimpleNamespace(_storage=catalog.storage)).gauges(SOURCE)
    assert gauges['short_pending'] == 0 and gauges['mid_files'] == 2
    await catalog.storage.put(f'{SOURCE}/_hivemind/bank_version.json', '{invalid')
    catalog.invalidate(SOURCE)
    await finish(catalog)
    assert (await catalog.query()).rows[0].freshness == 'stale'


async def test_cold_aged_sampling_and_retired_core_observations(catalog, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from live_mem.core import core_catalog as module
    from live_mem.core.analytics.snapshots import SpaceSampler
    from hivemind_storage.operational import SourceBinding, Observation, Freshness
    from tests.test_operational_store import event
    await seed(catalog)
    await catalog.storage.put('alpha/live/20261029T120000_a_progress_abcd.md', 'x')
    sampler = SpaceSampler(SimpleNamespace(_storage=catalog.storage))
    assert (await sampler.gauges('alpha'))['short_pending'] == 1
    await finish(catalog)
    real = datetime
    class Later(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(seconds=600)
    monkeypatch.setattr(module, 'datetime', Later)
    assert (await catalog.query()).rows[0].freshness == 'fresh'
    assert (await sampler.gauges('alpha'))['short_pending'] == 1
    @module.catalog_mutation()
    async def effect(space_id):
        await catalog.storage.put(f'{space_id}/live/new.md', 'new')
    await effect('alpha')
    observations = await catalog.runtime.begin('observations', 'alpha', now=real.now(timezone.utc)).wait()
    assert not [o for o in observations if o.binding.source in ('core.short', 'core.mid')]
    assert (await catalog.query()).rows[0].freshness == 'stale'
    assert (await sampler.gauges('alpha'))['short_pending'] == 2
    await seed(catalog, 'beta', 'second')
    await finish(catalog)
    # Retire an older publisher's rows at startup, preserving foreign rows and
    # durable pending events. Reuse OP1's typed binding/event oracles.
    record = await catalog.runtime.begin('catalog', 'alpha').wait()
    for source in ('core.short', 'graph.long'):
        binding = SourceBinding('alpha', record.incarnation, record.revision, source, 'old')
        await catalog.runtime.begin('bind_source', binding, expected_epoch=None).wait()
        await catalog.runtime.begin('put_observation', Observation(binding, 'count', 'old', 1,
            real.now(timezone.utc), 9, Freshness.FRESH)).wait()
    beta = await catalog.runtime.begin('catalog', 'beta').wait()
    binding = SourceBinding('beta', beta.incarnation, beta.revision, 'core.mid', 'old')
    await catalog.runtime.begin('bind_source', binding, expected_epoch=None).wait()
    await catalog.runtime.begin('put_observation', Observation(binding, 'count', 'old', 1,
        real.now(timezone.utc), 9, Freshness.FRESH)).wait()
    pending = event()
    await catalog.runtime.begin('append_pending', pending).wait()
    restarted = module.CoreCatalog(catalog.runtime, catalog.storage)
    await restarted.start()
    try:
        observations = await catalog.runtime.begin('observations', 'alpha', now=real.now(timezone.utc)).wait()
        assert [o.binding.source for o in observations] == ['graph.long']
        assert await catalog.runtime.begin('observations', 'beta', now=real.now(timezone.utc)).wait() == ()
        assert await catalog.runtime.begin('pending').wait() == (pending,)
    finally:
        await restarted.close()


async def test_slow_inventory_does_not_hold_lifecycle_and_bad_progress_recovers(catalog, monkeypatch):
    from live_mem.core.core_catalog import CoreCatalog
    from live_mem.core.locks import get_lock_manager
    await seed(catalog)
    await finish(catalog)
    entered, release = asyncio.Event(), asyncio.Event()
    original = catalog.storage.list_exact_page
    async def slow(prefix, **kwargs):
        if prefix == 'alpha/':
            entered.set()
            await release.wait()
        return await original(prefix, **kwargs)
    monkeypatch.setattr(catalog.storage, 'list_exact_page', slow)
    scan = asyncio.create_task(catalog.reconcile_space('alpha'))
    await entered.wait()
    async def lifecycle():
        async with get_lock_manager().space_lifecycle('alpha'):
            catalog.invalidate('alpha')
    try:
        await asyncio.wait_for(lifecycle(), .5)
    finally:
        release.set()
        await scan
    assert (await catalog.query()).rows[0].freshness == 'stale'
    bad = await catalog._save('core.catalog.scan', {'version': 'bad'})
    restarted = CoreCatalog(catalog.runtime, catalog.storage)
    await finish(restarted)
    repaired = await catalog.runtime.begin('checkpoint', 'core.catalog.scan').wait()
    assert repaired.generation != bad.generation
    assert (await restarted.query()).complete


async def test_last_step_notification_is_served_without_root_restart(catalog, monkeypatch):
    await seed(catalog)
    await seed(catalog, 'beta', 'second')
    injected, repaired = asyncio.Event(), asyncio.Event()
    hot, beta_repaired = asyncio.Event(), asyncio.Event()
    busy, busy_seen, busy_attempts = asyncio.Event(), asyncio.Event(), []
    root_calls = []
    original_step, original_space = catalog.reconcile_step, catalog._bounded_space
    original_list = catalog.storage.list_exact_page
    async def listing(prefix, **kwargs):
        if prefix == '':
            root_calls.append(kwargs)
        return await original_list(prefix, **kwargs)
    async def step(*args, **kwargs):
        result = await original_step(*args, **kwargs)
        if result and not injected.is_set():
            catalog.invalidate('alpha')  # exactly the former lost-wake window
            injected.set()
        return result
    async def space(space_id):
        await original_space(space_id)
        if busy.is_set() and space_id == 'beta':
            busy_attempts.append(space_id)
            busy_seen.set()
        if injected.is_set():
            repaired.set()
        if hot.is_set():
            if space_id == 'alpha':
                catalog.invalidate('alpha')  # sustained leading-ID producer
            else:
                beta_repaired.set()
    monkeypatch.setattr(catalog.storage, 'list_exact_page', listing)
    monkeypatch.setattr(catalog, 'reconcile_step', step)
    monkeypatch.setattr(catalog, '_bounded_space', space)
    await catalog.start()
    try:
        await asyncio.wait_for(repaired.wait(), 2)
        initial_calls = len(root_calls)
        repaired.clear()
        for _ in range(10):
            catalog.invalidate('alpha')
        await asyncio.wait_for(repaired.wait(), 2)
        await asyncio.sleep(.02)
        assert len(root_calls) == initial_calls
        from live_mem.core.core_catalog import catalog_mutation
        from live_mem.core.locks import get_lock_manager
        @catalog_mutation()
        async def write(space_id):
            await catalog.storage.put(space_id + '/live/new.md', 'new')
        async with get_lock_manager().consolidation('beta'):
            busy.set()
            await write('beta')
            await asyncio.wait_for(busy_seen.wait(), 2)
            await asyncio.sleep(.05)  # follow-up awaits under the business lock
            assert len(busy_attempts) <= 2  # deferral must not busy-spin
        async def refreshed(count):
            while True:
                row = next(row for row in (await catalog.query()).rows if row.space_id == 'beta')
                if row.freshness == 'fresh' and row.short_count == count:
                    return
                await asyncio.sleep(.01)
        await asyncio.wait_for(refreshed(1), 3)
        busy.clear()
        assert (await catalog.query()).complete
        assert len(root_calls) == initial_calls
        original_inventory = catalog._inventory
        changed = False
        async def unstable(space_id):
            nonlocal changed
            result = await original_inventory(space_id)
            if space_id == 'beta' and not changed:
                changed = True
                # Canonical contents change between the double observations,
                # without a second notification to rescue a dropped entry.
                await catalog.storage.put('beta/live/second.md', 'second')
            return result
        with monkeypatch.context() as patch:
            patch.setattr(catalog, '_inventory', unstable)
            catalog.invalidate('beta')
            await asyncio.wait_for(refreshed(2), 3)
        assert changed and (await catalog.query()).complete
        assert not catalog.deferred
        assert len(root_calls) == initial_calls
        hot.set()
        catalog.invalidate('alpha')
        catalog.invalidate('beta')
        await asyncio.wait_for(beta_repaired.wait(), 2)
        assert len(root_calls) == initial_calls
    finally:
        await catalog.close()


async def test_restore_retires_old_delete_receipt_for_new_incarnation(catalog, monkeypatch):
    from live_mem.core import backup, storage as storage_module
    from live_mem.auth import context
    await token_authorizer(monkeypatch, catalog.storage)
    await seed(catalog)
    await catalog.storage.put('alpha/live/one.md', 'one')
    backup_id = 'alpha/2026-10-30T10-00-00'
    prefix = f'_backups/{backup_id}/'
    objects = await catalog.storage.list_objects('alpha/')
    for item in objects:
        await catalog.storage.copy_object(item['Key'], prefix + item['Key'][len('alpha/'):])
        await catalog.storage.delete(item['Key'])
    await catalog.storage.put_json(prefix + '_catalog_transition.json', {'operation': 'delete'})
    monkeypatch.setattr(backup, 'get_storage', lambda: catalog.storage)
    monkeypatch.setattr(storage_module, 'get_storage', lambda: catalog.storage)
    result = await backup.BackupService().restore(backup_id)
    assert result['status'] == 'ok'
    assert not await catalog.storage.exists('alpha/_catalog_transition.json')
    await finish(catalog)
    row, = (await catalog.query()).rows
    assert row.freshness == 'fresh' and row.short_count == 1 and row.incarnation != 'first'
    private_origin = result['catalog_restore_origin']
    origin = row.metadata['catalog_restore_origin']
    assert origin['source'] == 'backup' and origin['backup_ref'] == backup_id
    assert 'authorized_by' not in origin
    assert 'authorized_by' not in (await catalog._state('alpha'))['metadata']['catalog_restore_origin']
    assert private_origin['authorized_by']['name'] == 'alice'
    assert private_origin['authorized_by']['owner_email'] == 'alice@example.test'
    assert private_origin['authorized_by']['reference'].startswith('credential:v1:')
    assert 'SECRET' not in json.dumps(origin)
    meta = await catalog.storage.get_json('alpha/_meta.json')
    meta['catalog_restore_origin']['unexpected_secret'] = 'SECRET'
    meta['catalog_restore_origin']['authorized_by']['unexpected_secret'] = 'SECRET'
    await catalog.storage.put_json('alpha/_meta.json', meta)
    catalog.invalidate('alpha')
    await finish(catalog)
    assert (await catalog.query()).rows[0].metadata['catalog_restore_origin'] == origin
    # Older persisted rows may still contain attribution; even stale reads
    # must project it away before OP6 can consume this public surface.
    state = await catalog._state('alpha')
    state['metadata']['catalog_restore_origin'] = private_origin
    await catalog._save('core.catalog.alpha', state)
    from live_mem.core.core_catalog import CoreCatalog
    restarted = CoreCatalog(catalog.runtime, catalog.storage)
    retained = (await restarted.query()).rows[0]
    assert retained.freshness == 'stale'
    assert retained.metadata['catalog_restore_origin'] == origin


async def test_300_space_event_freshness_with_injected_read_latency(catalog, monkeypatch):
    """Synthetic API latency witness, not a live S3 throughput claim.

    Each read boundary advances a virtual clock by 25 ms and yields with 1 ms
    physical delay. The pass takes >60 virtual seconds, exposing the former
    per-row expiry without making regression qualification sleep for minutes.
    """
    from datetime import datetime, timedelta
    import time
    from live_mem.core import core_catalog as module
    for index in range(300):
        await seed(catalog, f's{index:03}', f'incarnation-{index}')
    counters = dict(calls=0, virtual_seconds=0.0)
    real = datetime
    class VirtualTime(real):
        @classmethod
        def now(cls, tz=None):
            return real.now(tz) + timedelta(seconds=counters['virtual_seconds'])
    monkeypatch.setattr(module, 'datetime', VirtualTime)
    for name in ('read_exact_observation', 'exists', 'get_json', 'get', 'list_exact_page'):
        original = getattr(catalog.storage, name)
        async def delayed(*args, _original=original, **kwargs):
            counters['calls'] += 1
            counters['virtual_seconds'] += .025
            await asyncio.sleep(.001)
            return await _original(*args, **kwargs)
        monkeypatch.setattr(catalog.storage, name, delayed)
    started = time.monotonic()
    for _ in range(1000):
        if await catalog.reconcile_step():
            break
    else:
        pytest.fail('300-space bounded repair did not finish')
    calls = counters['calls']
    assert counters['virtual_seconds'] > 60
    rows, cursor = [], ''
    for _ in range(4):
        page = await catalog.query(after=cursor)
        assert page.complete
        rows.extend(page.rows)
        if not page.after:
            break
        cursor = page.after
    assert len(rows) == 300
    assert sum(row.freshness == 'fresh' for row in rows) == 300
    assert counters['calls'] == calls  # warmed 300-space reads add no inventory
    print(f'CATALOG_LATENCY N=300 calls={calls} virtual_seconds={counters["virtual_seconds"]:.2f} '
          f'elapsed_seconds={time.monotonic()-started:.3f} fresh=300/300; synthetic, not provider latency')


@pytest.mark.parametrize('count', [36, 300])
async def test_catalog_query_whole_service_latency_and_zero_remote_io(catalog, monkeypatch, count):
    """One trial per size, real SQLite OP1/objects; excludes ingress/root latency."""
    import time
    from live_mem.core import operational
    from live_mem.core.space import SpaceService
    from live_mem.auth import context
    monkeypatch.setattr(operational, '_runtime', catalog.runtime)
    monkeypatch.setattr(context, '_get_effective_token_info', lambda: dict(permissions=['admin']))
    catalog.page_size = 100
    for i in range(count):
        await seed(catalog, f'space-{i:03}')
    for _ in range(count * 3 + 10):
        if await catalog.reconcile_step():
            break
    else:
        pytest.fail('measurement fixture did not finish')
    async def forbidden(*args, **kwargs):
        pytest.fail('query performed remote inventory/Graph I/O')
    for name in ('list_prefixes', 'list_objects', 'list_exact_page', 'get_json', 'get', 'exists'):
        monkeypatch.setattr(catalog.storage, name, forbidden)
    monkeypatch.setattr('live_mem.core.graph_bridge.GraphBridgeService.document_counts', forbidden)
    service = SpaceService()
    started = time.perf_counter()
    page = await service.page_spaces(limit=20, include_long=True)
    first_ms = (time.perf_counter() - started) * 1000
    assert page['status'] == 'ok' and page['total'] == count
    started = time.perf_counter()
    second = await service.page_spaces(limit=20, include_long=True, cursor=page['next_cursor'])
    next_ms = (time.perf_counter() - started) * 1000
    assert second['status'] == 'ok' and second['spaces'][0]['space_id'] == 'space-020'
    started = time.perf_counter()
    selected = await service.page_spaces(query='space-02', sort='mid')
    filter_ms = (time.perf_counter() - started) * 1000
    assert selected['total'] == 10
    print(f'OP6_SQLITE n={count} first_ms={first_ms:.2f} next_ms={next_ms:.2f} filter_ms={filter_ms:.2f} remote_reads=0')


async def test_catalog_lists_during_active_writes_and_keeps_frozen_pages(catalog, monkeypatch):
    from live_mem.auth import context
    from live_mem.core import operational
    from live_mem.core.core_catalog import catalog_mutation
    from live_mem.core.space import SpaceService
    monkeypatch.setattr(operational, '_runtime', catalog.runtime)
    monkeypatch.setattr(context, '_get_effective_token_info', lambda: dict(permissions=['admin']))
    for sid in ('alpha', 'beta', 'gamma'):
        await seed(catalog, sid)
    await finish(catalog)
    service = SpaceService()
    first = await service.page_spaces(limit=1)
    from live_mem.core.consolidation_queue import ConsolidationQueueService, ConsolidationJob
    queue = ConsolidationQueueService()
    queue._jobs['active'] = ConsolidationJob('active', 'alpha', 'agent', 'agent', status='running')
    queue._active_jobs['alpha'] = 'active'
    monkeypatch.setattr('live_mem.core.consolidation_queue.peek_consolidation_queue', lambda: queue)
    entered, release = asyncio.Event(), asyncio.Event()
    @catalog_mutation()
    async def writing(space_id):
        entered.set()
        await release.wait()
        await catalog.storage.put(space_id + '/live/new.md', 'note')
    task = asyncio.create_task(writing('alpha'))
    await entered.wait()
    try:
        # An actual active producer scope must not take all viewers offline.
        during = await service.page_spaces(include_long=True)
        assert during['status'] == 'ok' and during['total'] == 3
        alpha = next(row for row in during['spaces'] if row['space_id'] == 'alpha')
        assert alpha['catalog_freshness'] == 'stale' and alpha['live_notes_count'] is None
        assert alpha['bank_files_count'] is None and alpha['consolidation_status'] == 'running'
        numeric = await service.page_spaces(sort='short')
        assert [row['space_id'] for row in numeric['spaces']] == ['beta', 'gamma', 'alpha']
        restricted = await service.page_spaces(allowed_space_ids=['beta'])
        assert restricted['status'] == 'ok' and restricted['spaces'][0]['live_notes_count'] == 0
        follow = await service.page_spaces(limit=1, cursor=first['next_cursor'])
        assert follow['status'] == 'ok' and follow['spaces'][0]['space_id'] == 'beta'
        assert (await service.list_spaces())['total'] == 3
    finally:
        release.set()
        await task
    assert (await service.page_spaces(limit=1, cursor=first['next_cursor']))['status'] == 'ok'
    await catalog.reconcile_space('alpha')
    fresh = await service.page_spaces()
    assert fresh['spaces'][0]['live_notes_count'] == 1
    # Publishing a new gauge for unchanged metadata leaves the frozen view valid.
    assert (await service.page_spaces(limit=1, cursor=first['next_cursor']))['status'] == 'ok'


@pytest.mark.parametrize('mutation', ['lifecycle', 'metadata'])
async def test_catalog_lifecycle_fences_only_affected_snapshots(catalog, monkeypatch, mutation):
    from live_mem.core import operational
    from live_mem.auth import context
    from live_mem.core.space import SpaceService
    monkeypatch.setattr(operational, '_runtime', catalog.runtime)
    monkeypatch.setattr(context, '_get_effective_token_info', lambda: dict(permissions=['admin']))
    for sid in ('alpha', 'beta', 'gamma'): await seed(catalog, sid)
    await finish(catalog)
    service = SpaceService()
    whole = await service.page_spaces(limit=1)
    args = dict(allowed_space_ids=['beta', 'gamma'], limit=1)
    scoped = await service.page_spaces(**args)
    if mutation == 'lifecycle':
        catalog.invalidate('alpha', lifecycle=True)
    else:
        from unittest.mock import AsyncMock
        from live_mem.core import engines, space
        from live_mem.core.write_sink import DirectLocalWriteSink
        monkeypatch.setattr(space, 'get_storage', lambda: catalog.storage)
        registry = SimpleNamespace(resolve_sink=AsyncMock(return_value=DirectLocalWriteSink(catalog.storage, space_id='alpha')))
        monkeypatch.setattr(engines, 'get_engine_registry', lambda: registry)
        result = await service.update('alpha', display_name='E\u0301quipe Recherche')
        assert result['status'] == 'ok' and result['display_name'] == 'Équipe Recherche'
        # #2810: a legacy owner key already stored stays inert, never returned or rewritten.
        assert result['updated_fields'] == ['display_name'] and 'owner' not in result
        assert (await catalog.storage.get_json('alpha/_meta.json'))['owner'] == 'owner'
    assert (await service.page_spaces(limit=1, cursor=whole['next_cursor']))['code'] == 'cursor_invalid'
    assert (await service.page_spaces(**args, cursor=scoped['next_cursor']))['status'] == 'ok'
    assert (await service.page_spaces(allowed_space_ids=['beta']))['status'] == 'ok'
    uncertain = await service.page_spaces()
    assert uncertain['total'] == 3 and uncertain['spaces'][0]['catalog_freshness'] == 'unknown'
    assert uncertain['spaces'][0]['live_notes_count'] is None
    if mutation == 'metadata':
        save = catalog._save
        entered, release = asyncio.Event(), asyncio.Event()
        async def publishing(name, payload, **kwargs):
            if name == 'core.catalog.alpha':
                entered.set()
                await release.wait()
            return await save(name, payload, **kwargs)
        monkeypatch.setattr(catalog, '_save', publishing)
        publication = asyncio.create_task(catalog.reconcile_space('alpha'))
        await entered.wait()
        try:
            window = await service.page_spaces(include_long=True)
            alpha = window['spaces'][0]
            assert window['total'] == 3 and alpha['catalog_freshness'] == 'unknown'
            assert alpha['description'] is None and alpha['observed_at'] is None and 'owner' not in alpha
            assert alpha['created_by'] is None  # #2810: unknown metadata stays unknown
            assert alpha['long']['documents'] is None
        finally:
            release.set()
            await publication
    else:
        await catalog.reconcile_space('alpha')
    assert (await service.page_spaces())['total'] == 3
    if mutation == 'metadata':
        named = (await service.page_spaces(query='équipe'))['spaces']
        assert [(row['space_id'], row['display_name']) for row in named] == [('alpha', 'Équipe Recherche')]
    assert (await service.page_spaces(limit=1, cursor=whole['next_cursor']))['code'] == 'cursor_invalid'
    if mutation == 'lifecycle':
        catalog.invalidate('not-yet-in-inventory', lifecycle=True)
        provisional = await service.page_spaces(limit=1)
        whole_pending = await service.page_spaces()
        pending = next(row for row in whole_pending['spaces'] if row['space_id'] == 'not-yet-in-inventory')
        assert whole_pending['total'] == 4 and pending['catalog_presence'] == 'unverified'
        assert pending['catalog_freshness'] == 'unknown' and pending['description'] is None and 'owner' not in pending
        assert (await service.page_spaces(allowed_space_ids=['beta']))['total'] == 1
        await catalog.reconcile_space('not-yet-in-inventory')
        assert (await service.page_spaces())['total'] == 3
        assert (await service.page_spaces(limit=1, cursor=provisional['next_cursor']))['code'] == 'cursor_invalid'


async def test_direct_local_space_update_changes_and_clears_the_display_name(catalog, monkeypatch):
    """#3424: on the direct-local sink a display name is set, changed and cleared.

    Search: test_catalog_lifecycle_fences_only_affected_snapshots[metadata] sets a name on
    this sink, but its oracle is catalog fencing and it never changes or clears one; the
    store-path service test is in test_store_integration_consolidation.py.
    """
    from unittest.mock import AsyncMock
    from live_mem.core import engines, operational, space
    from live_mem.core.space import SpaceService
    from live_mem.core.write_sink import DirectLocalWriteSink
    monkeypatch.setattr(operational, '_runtime', catalog.runtime)
    await seed(catalog)
    monkeypatch.setattr(space, 'get_storage', lambda: catalog.storage)
    registry = SimpleNamespace(resolve_sink=AsyncMock(
        side_effect=lambda space_id: DirectLocalWriteSink(catalog.storage, space_id=space_id)))
    monkeypatch.setattr(engines, 'get_engine_registry', lambda: registry)
    service = SpaceService()
    original = await catalog.storage.get_json('alpha/_meta.json')
    for name, stored in (('Old name', 'Old name'), ('New name', 'New name'), ('', None)):
        result = await service.update('alpha', display_name=name)
        assert (result['status'], result['updated_fields'], result['display_name']) == ('ok', ['display_name'], name)
        expected = dict(original) if stored is None else original | {'display_name': stored}
        assert await catalog.storage.get_json('alpha/_meta.json') == expected


@pytest.mark.parametrize('kind,retained', [
    ('staging', False), ('legacy_identity', False), ('resync_required', False),
    ('unsafe', False), ('staging', True),
])
async def test_unverifiable_catalog_row_is_unknown_not_a_listing_outage(catalog, monkeypatch, kind, retained):
    from live_mem.auth import context
    from live_mem.core import operational, operational_observers
    from live_mem.core.space import SpaceService
    from tests.test_hivemind_bootstrap import _seed_source, SOURCE
    monkeypatch.setattr(operational, '_runtime', catalog.runtime)
    monkeypatch.setattr(context, '_get_effective_token_info', lambda: dict(permissions=['admin']))
    for sid in ('alpha', 'beta', 'gamma'): await seed(catalog, sid)
    service = SpaceService()
    if kind in ('unsafe', 'resync_required'):
        from live_mem.core.hivemind import HivemindStateStore, NodeHealth, HiveNodeStatus
        await _seed_source(catalog.storage)
        bad = SOURCE
        await HivemindStateStore(catalog.storage, bad).set_node_status(NodeHealth(status=HiveNodeStatus(kind)))
    else:
        bad = 'delta'
        await seed(catalog, bad)
        if retained: await finish(catalog)
        if kind == 'legacy_identity':
            meta = await catalog.storage.get_json(bad + '/_meta.json')
            meta.pop('catalog_incarnation'); meta.pop('created_at')
            await catalog.storage.put_json(bad + '/_meta.json', meta)
        else:
            await catalog.storage.put(bad + '/_hivemind/staging/uncommitted/bank/hidden.md', 'uncommitted')
    if retained: catalog.invalidate(bad, lifecycle=True)
    for _ in range(3): await finish(catalog)
    original = operational_observers.observed
    async def observations(sid):
        assert sid != bad, 'unverified incarnation must not reuse a LONG observation'
        return await original(sid)
    monkeypatch.setattr(operational_observers, 'observed', observations)
    result = await service.page_spaces(include_long=True)
    assert result['status'] == 'ok' and result['total'] == 4
    row = next(row for row in result['spaces'] if row['space_id'] == bad)
    assert row['catalog_freshness'] == 'unknown'
    assert row['live_notes_count'] is None and row['bank_files_count'] is None
    assert row['long']['documents'] is None and row['long']['freshness'] == 'unknown'
    if not retained: assert row['description'] is None and row['observed_at'] is None
    else: assert row['description'] == 'description' and row['observed_at'] is not None
    # #2810: a stored legacy owner label is never listed.
    assert all('owner' not in listed for listed in result['spaces'])
    # #2810: the stored label is output as "created by"; unknown metadata stays unknown.
    assert row['created_by'] == ({'source': 'legacy_owner', 'kind': None, 'id': None, 'name': 'owner'} if retained else None)
    assert (await service.list_spaces())['total'] == 4
    assert (await service.page_spaces(allowed_space_ids=['beta']))['total'] == 1
    assert (await service.page_spaces(query=bad))['spaces'][0]['space_id'] == bad
    # #2810: the owner facet and the owner sort no longer exist.
    assert 'owner_options' not in result
    assert (await service.page_spaces(sort='owner'))['code'] == 'invalid_argument'
    numeric = await service.page_spaces(sort='short')
    assert numeric['spaces'][-1]['space_id'] == bad
    frozen = await service.page_spaces(limit=1)
    assert (await service.page_spaces(limit=1, cursor=frozen['next_cursor']))['status'] == 'ok'
    assert 'SECRET' not in json.dumps(result) and 'uncommitted' not in json.dumps(result)
    monkeypatch.setattr(operational_observers, 'observed', original)
    if kind in ('unsafe', 'resync_required'):
        await HivemindStateStore(catalog.storage, bad).set_node_status(NodeHealth(status=HiveNodeStatus.HEALTHY))
    elif kind == 'staging':
        await catalog.storage.delete(bad + '/_hivemind/staging/uncommitted/bank/hidden.md')
    else:
        await seed(catalog, bad)
    await catalog.reconcile_space(bad)
    repaired = await service.page_spaces(include_long=True)
    assert next(row for row in repaired['spaces'] if row['space_id'] == bad)['catalog_freshness'] == 'fresh'
    if not retained:
        assert (await service.page_spaces(limit=1, cursor=frozen['next_cursor']))['code'] == 'cursor_invalid'


async def test_unknown_incarnation_long_guard_is_mutation_proven(catalog, monkeypatch):
    import inspect
    from live_mem.core import space_query
    source = inspect.getsource(space_query.rows)
    mutant = source.replace('            if unknown:\n', '            if False:\n', 1)
    assert mutant != source
    namespace = vars(space_query).copy()
    exec(compile(mutant, '<unknown-long-guard-mutant>', 'exec'), namespace)
    monkeypatch.setattr(space_query, 'rows', namespace['rows'])
    with pytest.raises(AssertionError):
        await test_unverifiable_catalog_row_is_unknown_not_a_listing_outage(catalog, monkeypatch, 'staging', False)


@pytest.mark.parametrize('count', [3, 43])
async def test_managed_space_list_has_constant_authority_connections(catalog, monkeypatch, tmp_path, count):
    from tests.test_authority_reads import _graph_runtime, DEPLOYMENT
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.auth import context
    from live_mem.core import auth_runtime, operational
    from live_mem.core.space import SpaceService
    store = SQLiteAuthority(tmp_path / 'authority.sqlite', DEPLOYMENT)
    runtime, *_ = _graph_runtime(store, spaces=count + 1)
    try:
        identity = await runtime.token_info('caller')
        monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
        monkeypatch.setattr(context, '_get_effective_token_info', lambda: identity)
        monkeypatch.setattr(operational, '_runtime', catalog.runtime)
        for i in range(count + 1):
            await seed(catalog, f'space-{i:02}')
        await finish(catalog)
        opened = []
        connect = store._connect
        def counted():
            opened.append(None)
            return connect()
        monkeypatch.setattr(store, '_connect', counted)
        import threading
        loop_thread = threading.get_ident()
        read = store.read
        def off_loop(*args):
            assert threading.get_ident() != loop_thread
            return read(*args)
        monkeypatch.setattr(store, 'read', off_loop)
        runtime._authority_snapshot_loader = None
        service = SpaceService()
        for _ in range(2):
            result = await service.list_spaces(include_counts=True)
            assert result['status'] == 'ok'
            assert len(result['spaces']) == count
        assert len(opened) == 1
    finally:
        store.close()


class WorkerEnv:
    """Core here, the durable worker in another OS process (#1938).

    Search: `rg 'catalog_mutation|JobWorker|lane_snapshot' tests`. Every existing
    catalog case runs its effect beside `CoreCatalog`, where the module-level
    `_catalog` is set, so none can see that a worker's scope is a no-op. This adds
    a child process, the real SQLite authority and the real JobObserver sweep.
    """

    def __init__(self, catalog, store, tenant, deployment, path):
        from hivemind_authority.jobs import JobRepository
        from live_mem.core.operational_observers import JobObserver
        self.catalog, self.store, self.tenant, self.deployment, self.path = catalog, store, tenant, deployment, path
        self.offset, self.children = 0, []
        self.jobs = JobRepository(store, clock=self.clock)
        self.observer = JobObserver(catalog.runtime)

    def clock(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc) + timedelta(seconds=self.offset)
        return now.isoformat(timespec='microseconds').replace('+00:00', 'Z')

    def note(self, index):
        return f'alpha/live/20261107T00000{index}_writer_observation_{index}.md'

    async def seed(self, notes=3):
        await seed(self.catalog)
        for index in range(notes):
            await self.catalog.storage.put(self.note(index), 'note')
        await finish(self.catalog)

    def enqueue(self, kind='consolidation', *, requested_by='writer', generation=None):
        from uuid import uuid4
        return self.jobs.enqueue(self.tenant, str(uuid4()), 'alpha', kind,
                                 dict(requested_by=requested_by, selected='', options={'selected_keys': None})
                                 if kind == 'gc' else dict(requested_by=requested_by, selected=''), self.clock(),
                                 analytics_generation=generation)

    def spawn(self, kind='consolidation', *, first=(), rest=(), pause=False, result='ok', activity=None):
        import subprocess
        import sys
        from pathlib import Path
        child = subprocess.Popen([sys.executable, '-m', 'tests.catalog_worker_process'],
            cwd=Path(__file__).resolve().parent.parent, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        self.children.append(child)
        child.stdin.write(json.dumps(dict(authority=str(self.path), deployment=self.deployment,
            objects=str(self.path.parent / 'objects.db'), objects_deployment=DEPLOYMENT,
            tenant=self.tenant, kind=kind, first=list(first), rest=list(rest), pause=pause, result=result, activity=activity)) + '\n')
        child.stdin.flush()
        return child

    @staticmethod
    async def stage(child, expected):
        line = await asyncio.wait_for(asyncio.to_thread(child.stdout.readline), 60)
        report = json.loads(line)
        assert report['stage'] == expected, report
        return report

    async def run(self, kind='consolidation', **options):
        """A complete job in the child, asserted to have run without any catalog."""
        import os
        child = self.spawn(kind, **options)
        running = await self.stage(child, 'running')
        assert running['no_catalog'] is True and running['pid'] != os.getpid()
        done = await self.stage(child, 'done')
        await asyncio.to_thread(child.wait, 60)
        return done['outcome']

    async def sweep(self):
        self.observer._next_sweep = 0
        await self.observer._step()

    async def row(self):
        (row,) = (await self.catalog.query()).rows
        return row

    async def listed(self):
        from live_mem.core.space import SpaceService
        page = await SpaceService().page_spaces(allowed_space_ids=['alpha'])
        assert page['status'] == 'ok', page
        (row,) = page['spaces']
        return row


@pytest.fixture
async def worker_env(catalog, tmp_path, monkeypatch):
    from uuid import uuid4
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.auth import context
    from live_mem.config import get_settings
    from live_mem.core import auth_runtime, consolidation_queue, operational
    from live_mem.core.durable_queue import DurableConsolidationQueue
    deployment, tenant, path = str(uuid4()), str(uuid4()), tmp_path / 'authority.sqlite'
    store = SQLiteAuthority(path, deployment)
    env = WorkerEnv(catalog, store, tenant, deployment, path)
    stamp = env.created_at = env.clock()
    def install(tx):
        tx.set_instance_id(str(uuid4()))
        tx.put('tenants', dict(tenant_id=tenant, name='team', status='active'))
        tx.scoped(tenant).put('spaces', dict(space_id='alpha', tenant_id=tenant, owner_user_id=None, kind='common',
            created_at=stamp, status_changed_at=stamp, retired_at=None, status='active'))
    store.transact(None, 0, Audit(str(uuid4()), stamp, 'system', deployment, 'system', deployment,
                                  'install', 'deployment', deployment, 'success'), install)
    class Reader:  # the part of an authority snapshot the queue's lane reads use
        def scan(self, table):
            return store.read(None, lambda q: q.scan(table))
        def scoped(self, scope):
            return SimpleNamespace(get=lambda table, key: store.read(None, lambda q: q.scoped(scope).get(table, key)))
    runtime = SimpleNamespace(authority=store, clock=env.clock, authority_reader=Reader)
    settings = get_settings().model_copy(update=dict(hivemind_auth='on'))
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr(auth_runtime, 'get_auth_runtime', lambda: runtime)
    monkeypatch.setattr(consolidation_queue, '_queue_service', DurableConsolidationQueue(runtime))
    monkeypatch.setattr(operational, '_runtime', catalog.runtime)
    monkeypatch.setattr(context, '_get_effective_token_info',
                        lambda: dict(permissions=['admin'], type='token', client_name='catalog-test'))
    monkeypatch.setattr('live_mem.core.space.get_storage', lambda: catalog.storage)
    yield env
    for child in env.children:
        child.kill()
        child.stdin.close()
        child.stdout.close()
        await asyncio.to_thread(child.wait)
    store.close()


@pytest.mark.parametrize('kind', ['consolidation', 'compaction', 'gc'])
async def test_worker_process_job_reaches_the_list_without_a_repair_pass(worker_env, kind):
    env = worker_env
    await env.seed()
    assert (await env.listed())['live_notes_count'] == 3
    env.enqueue(kind)
    await env.sweep()
    await env.catalog.reconcile_step(repair=False)
    epoch = env.catalog.epochs.get('alpha', 0)
    assert await env.run(kind, rest=[env.note(0), env.note(1), env.note(2)]) == 'succeeded'
    # The child's own scope reached nothing: this is the reported defect's window.
    assert env.catalog.epochs.get('alpha', 0) == epoch and (await env.row()).freshness == 'fresh'
    await env.sweep()
    assert (await env.listed())['catalog_freshness'] == 'stale'
    await env.catalog.reconcile_step(repair=False)
    row = await env.listed()
    assert (row['live_notes_count'], row['catalog_freshness']) == (0, 'fresh')


async def test_running_core_tasks_follow_a_worker_job_within_the_stated_bound(worker_env):
    """The real loops, unassisted: the other cases step them by hand."""
    import time
    from live_mem.core.operational_observers import OperationalObservers, SWEEP_PAGE_SECONDS
    env = worker_env
    await env.seed()
    seeded = env.catalog._coverage_at
    await env.catalog.start()
    observers = OperationalObservers(env.catalog.runtime)
    await observers.start()
    try:
        while env.catalog._coverage_at == seeded:  # the startup repair pass
            await asyncio.sleep(0.01)
        coverage = env.catalog._coverage_at
        env.enqueue()
        assert await env.run(rest=[env.note(0), env.note(1), env.note(2)]) == 'succeeded'
        finished = time.monotonic()
        while True:
            row = await env.row()
            if row.freshness == 'fresh' and row.short_count == 0:
                break
            assert time.monotonic() - finished < SWEEP_PAGE_SECONDS + 10, row
            await asyncio.sleep(0.01)
        assert env.catalog._coverage_at == coverage  # no repair pass completed meanwhile
    finally:
        await observers.close()


async def test_job_that_starts_and_ends_between_two_sweeps_reaches_the_list(worker_env):
    env = worker_env
    await env.seed()
    await env.sweep()
    env.enqueue()
    assert await env.run(first=[env.note(0)]) == 'succeeded'
    await env.sweep()
    await env.catalog.reconcile_step(repair=False)
    row = await env.listed()
    assert (row['live_notes_count'], row['catalog_freshness']) == (2, 'fresh')


async def test_running_worker_job_is_never_certified_even_by_a_repair_pass(worker_env):
    env = worker_env
    await env.seed()
    env.enqueue()
    child = env.spawn(first=[env.note(0)], rest=[env.note(1), env.note(2)], pause=True)
    await env.stage(child, 'running')
    await env.sweep()
    await env.catalog.reconcile_step(repair=False)
    row = await env.listed()
    assert (row['live_notes_count'], row['catalog_freshness']) == (None, 'stale')
    await finish(env.catalog)  # a concurrent repair must not record the partial state
    row = await env.listed()
    assert (row['live_notes_count'], row['catalog_freshness']) == (None, 'stale')
    assert 'alpha' not in env.catalog.dirty and 'alpha' not in env.catalog.deferred  # no spin during the job
    child.stdin.write('\n')
    child.stdin.flush()
    assert (await env.stage(child, 'done'))['outcome'] == 'succeeded'
    await env.sweep()
    await env.catalog.reconcile_step(repair=False)
    row = await env.listed()
    assert (row['live_notes_count'], row['catalog_freshness']) == (0, 'fresh')


@pytest.mark.parametrize('result,outcome,state', [('partial', 'failed', 'dead_letter'), ('retry', 'failed', 'queued')])
async def test_failed_worker_job_leaves_no_stale_count_presented_as_fresh(worker_env, result, outcome, state):
    env = worker_env
    await env.seed()
    job = env.enqueue()
    await env.sweep()
    await env.catalog.reconcile_step(repair=False)
    assert await env.run(first=[env.note(0)], result=result) == outcome
    assert env.jobs.get(env.tenant, job['job_id'])['state'] == state
    await env.sweep()
    assert (await env.row()).freshness == 'stale'
    await env.catalog.reconcile_step(repair=False)
    row = await env.listed()
    assert (row['live_notes_count'], row['catalog_freshness']) == (2, 'fresh')


async def test_lost_signal_converges_through_the_repair_pass(worker_env):
    env = worker_env
    await env.seed()
    env.enqueue()
    assert await env.run(first=[env.note(0)]) == 'succeeded'
    await finish(env.catalog)  # no sweep at all: the observer never ran
    row = await env.listed()
    assert (row['live_notes_count'], row['catalog_freshness']) == (2, 'fresh')


async def test_crashed_worker_does_not_hold_the_space_past_its_lease(worker_env):
    env = worker_env
    await env.seed()
    env.enqueue()
    child = env.spawn(first=[env.note(0)], pause=True)
    await env.stage(child, 'running')
    child.kill()
    await asyncio.to_thread(child.wait)
    await env.sweep()
    await env.catalog.reconcile_step(repair=False)
    assert (await env.row()).freshness == 'stale'  # the lease is still live: Core cannot know yet
    env.offset = 61
    await env.sweep()
    await env.catalog.reconcile_step(repair=False)
    row = await env.listed()
    assert (row['live_notes_count'], row['catalog_freshness']) == (2, 'fresh')


async def test_job_claimed_during_an_inventory_is_not_certified(worker_env, monkeypatch):
    env = worker_env
    await env.seed()
    env.enqueue()
    await env.sweep()
    inventory, calls = env.catalog._inventory, []
    async def claimed_meanwhile(space):
        result = await inventory(space)
        calls.append(space)
        if len(calls) == 1:  # no object changes yet, so the two inventories agree
            env.jobs.claim(env.tenant, 'worker', env.clock(), lease_seconds=60)
        return result
    monkeypatch.setattr(env.catalog, '_inventory', claimed_meanwhile)
    await env.catalog.reconcile_step(repair=False)
    assert len(calls) == 2 and (await env.row()).freshness == 'stale' and 'alpha' in env.catalog.deferred


async def test_sampler_makes_no_observation_of_a_running_worker_job(worker_env):
    env = worker_env
    await env.seed()
    collected = []
    async def collect():
        collected.append(True)
        if len(collected) == 2:
            env.jobs.claim(env.tenant, 'worker', env.clock(), lease_seconds=60)
        return dict(short_available=True)
    assert await env.catalog.sample_current('alpha', collect) == dict(short_available=True)
    env.enqueue()
    assert await env.catalog.sample_current('alpha', collect) is None  # claimed while sampling
    assert await env.catalog.sample_current('alpha', collect) is None and len(collected) == 2  # no read at all


async def test_stable_worker_marks_cost_no_canonical_read_or_invalidation(worker_env, monkeypatch):
    env = worker_env
    await env.seed()
    await env.sweep()
    epoch = env.catalog.epochs.get('alpha', 0)
    async def forbidden(*args, **kwargs):
        pytest.fail('a sweep performed canonical I/O')
    for name in ('list_prefixes', 'get_json', 'list_objects', 'list_exact_page', 'read_exact_observation'):
        monkeypatch.setattr(env.catalog.storage, name, forbidden)
    for _ in range(3):
        await env.sweep()
    assert env.catalog.epochs.get('alpha', 0) == epoch and not env.catalog.dirty
    assert (await env.row()).freshness == 'fresh'


async def test_failing_reconciliation_is_left_to_repair_not_retried_each_sweep(worker_env, monkeypatch):
    env = worker_env
    await env.seed()
    env.enqueue()
    await env.sweep()
    assert 'alpha' in env.catalog.dirty and 'alpha' not in env.catalog.job_marks
    async def down(*args, **kwargs):
        raise OSError('object store down')
    monkeypatch.setattr(env.catalog.storage, 'read_exact_observation', down)
    await env.catalog.reconcile_step(repair=False)
    env.jobs.claim(env.tenant, 'worker', env.clock(), lease_seconds=60)
    await env.sweep()
    assert not env.catalog.dirty and (await env.row()).freshness == 'stale'


async def test_worker_process_maintenance_reaches_operations_and_summary(worker_env, monkeypatch):
    """The worker's fenced SQL commits are visible without a writer in its process."""
    import os
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from live_mem.core import analytics
    from live_mem.core.analytics import durable_activity
    from live_mem.tools.space import register
    from mcp.server.mcpserver import MCPServer
    from tests.analytics_history_support import make_space
    from tests.test_analytics_read import ADMIN, Env, reader

    env = worker_env
    await env.seed()
    core = Env()
    core.clock.now = datetime.now(timezone.utc)
    make_space(core.storage, 'alpha', created_at=env.created_at)
    generation = await core.registry.for_write('alpha')
    assert generation
    monkeypatch.setattr(analytics, '_read', core.surface)
    monkeypatch.setattr('live_mem.auth.context._get_effective_token_info', lambda: reader('alpha'))
    mcp = MCPServer('durable-maintenance')
    register(mcp)
    operations = mcp._tool_manager._tools['space_activity_operations'].fn
    summary = mcp._tool_manager._tools['space_activity_summary'].fn

    requester = str(uuid4())
    expected = {}
    for kind, family, origin, result, outcome, activity in (
        ('consolidation', 'consolidation', 'manual', 'ok', 'succeeded', {'notes_total': 3, 'notes_processed': 3}),
        ('compaction', 'compaction', 'manual', 'ok', 'succeeded', {'files_total': 2, 'files_over_limit': 1}),
        ('gc', 'consolidation', 'gc', 'ok', 'succeeded', {'deleted_note_keys': [env.note(0)]}),
        ('gc', 'consolidation', 'gc', 'gc_consolidation', 'succeeded', {'deleted_note_keys': [env.note(1)]}),
        ('gc', 'consolidation', 'gc', 'gc_refused', 'failed', {}),
    ):
        job = env.enqueue(kind, requested_by=requester, generation=generation)
        state = 'skipped' if result == 'gc_refused' else 'succeeded'
        expected[job['job_id']] = (family, origin, state)
        child = env.spawn(kind, activity={'status': 'ok', **activity}, result=result, pause=True)
        started = await env.stage(child, 'running')
        assert started['pid'] != os.getpid() and started['no_writer'] and started['no_catalog']
        child.stdin.write('\n')
        child.stdin.flush()
        assert (await env.stage(child, 'done'))['outcome'] == outcome
        assert await asyncio.to_thread(child.wait, 60) == 0

    # Every job finished between Core reads, and every worker process exited.
    core.clock.now = datetime.now(timezone.utc) + timedelta(seconds=1)
    result = await operations(space_ids='alpha')
    assert {row['op_id']: (row['family'], row['origin'], row['state']) for row in result['rows']} == expected
    assert len(result['rows']) == len(expected)
    assert all(row['requested_by'] == requester and row['queued_at'] <= row['started_at'] <= row['finished_at']
               for row in result['rows'])
    gc = [row for row in result['rows'] if row['origin'] == 'gc']
    assert {row['measures'].get('gc_consolidation') for row in gc} == {True, False}
    assert sum(row['measures'].get('notes_deleted', 0) for row in gc) == 2
    refused, = [row for row in gc if row['state'] == 'skipped']
    assert refused['error'] == 'gc_reviewed_set_changed'
    assert env.note(0) not in json.dumps(result)
    counters = await summary(window='24h', space_ids='alpha', compare=False)
    assert counters['families']['consolidation']['outcomes']['succeeded'] == 2
    assert counters['families']['consolidation']['outcomes']['failed'] == 0
    assert counters['families']['compaction']['outcomes']['succeeded'] == 1
    assert counters['kpis']['consolidations_executed']['value'] == 2
    assert counters['kpis']['success_rate']['failures'] == 0
    assert counters['kpis']['success_rate']['denominator'] == 4  # Overall: includes successful delete-only GC.
    assert sum(counters['series']['consolidation']) == 2
    assert sum(b['operations'] for b in counters['consolidation_activity']['buckets']) == 2
    assert sum(counters['distributions']['consolidation']['histogram']['counts']) == 2
    assert counters['ranking']['rows'][0]['value'] == len(expected)
    assert not counters['coverage']['families']['consolidation']['complete']
    assert core.surface._cache  # A scoped generation gap does not disable summary caching.

    unbound = env.enqueue('compaction', requested_by=requester)
    claimed = env.jobs.claim(env.tenant, 'process-worker', env.clock(), lease_seconds=10)
    env.jobs.succeed(env.tenant, unbound['job_id'], 'process-worker', claimed['lease_term'],
                     env.clock(), {'status': 'ok'})
    core.clock.advance(seconds=16)
    coverage = (await core.surface.summary(ADMIN, window='24h', space_ids='alpha'))['coverage']
    gap, = [gap for gap in coverage['gaps'] if gap['cause'] == 'maintenance_unbound']
    assert gap['space_id'] == 'alpha'
    assert timedelta(0) < datetime.fromisoformat(gap['to']) - datetime.fromisoformat(gap['from']) < timedelta(seconds=1)
    assert not any(gap['cause'] == 'source_unreachable' for gap in coverage['gaps'])
    assert not coverage['families']['compaction']['complete']

    async def unavailable(*args, **kwargs):
        raise OSError('authority read refused')

    monkeypatch.setattr(durable_activity, 'read', unavailable)
    core.clock.advance(seconds=16)  # Bypass the earlier summary's valid cache entry.
    page = await operations(space_ids='alpha')
    assert page['status'] == 'partial' and not page['coverage']['complete']
    counters = await summary(window='24h', space_ids='alpha', compare=False)
    assert counters['status'] == 'partial'
    assert counters['kpis']['consolidations_executed']['value'] is None
    assert counters['families']['consolidation']['collected'] is False
