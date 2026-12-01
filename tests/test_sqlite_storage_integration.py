"""Real local-store witnesses missing from the existing in-memory I/O doubles.

Reuse StorageService and LOCAL-2's actual admission rather than a second model.
The pre-implementation search and distinct gaps are in the LS1 PLAN.
"""
import asyncio
from types import SimpleNamespace

import pytest

from hivemind_storage.sqlite import SQLiteObjectStore, StoreError, ConditionFailed
from live_mem.core.storage import SQLiteStorageService, ExactStorageIOError

DEPLOYMENT = '00000000-0000-4000-8000-000000001431'


def settings(path, **overrides):
    return SimpleNamespace(sqlite_path=str(path), sqlite_deployment_id=DEPLOYMENT,
        sqlite_create=True, sqlite_busy_timeout_ms=2000, **overrides)


@pytest.fixture
def store(tmp_path):
    value = SQLiteObjectStore(tmp_path / 'core.db', deployment_id=DEPLOYMENT, create=True)
    yield value
    value.close()


def test_transactional_revisions_preserve_bytes_metadata_and_reject_aba(store):
    # Different from fake tests: SQL transaction + durable reopen, opaque keys.
    key = '../opaque/%_é/\x00.bin'
    one = store.put(key, b'\x00\xff', content_type='application/octet-stream', metadata={'label': 'é'}, absent=True)
    observed = store.get(key)
    assert (observed.content, observed.revision, dict(observed.metadata)) == (b'\x00\xff', one, {'label': 'é'})
    with pytest.raises(ConditionFailed):
        store.put(key, b'bad', absent=True)
    two = store.put(key, b'\x00\xff', revision=one)
    assert two != one
    with pytest.raises(ConditionFailed):
        store.delete(key, revision=one)
    store.delete(key, revision=two)
    three = store.put(key, b'\x00\xff', absent=True)
    assert len({one, two, three}) == 3
    with pytest.raises(ConditionFailed):
        store.put(key, b'bad', revision=two)
    assert store.get(key).content == b'\x00\xff'
    store.delete('absent')
    with pytest.raises(ConditionFailed):
        store.delete('absent', revision=three)


def test_exclusive_initialization_refuses_existing_store_without_changing_it(tmp_path):
    path = tmp_path / 'exclusive.db'
    created = SQLiteObjectStore(path, deployment_id=DEPLOYMENT, create=True, exclusive_create=True)
    created.put('keep', b'kept')
    created.close()
    before = path.read_bytes()
    with pytest.raises(StoreError, match='^store_exists$'):
        SQLiteObjectStore(path, deployment_id=DEPLOYMENT, create=True, exclusive_create=True)
    assert path.read_bytes() == before
    reopened = SQLiteObjectStore(path, deployment_id=DEPLOYMENT)
    assert reopened.get('keep').content == b'kept'
    reopened.close()


async def test_core_factory_no_sdk_and_local_record_restart(tmp_path, monkeypatch):
    # The existing LOCAL-2 tests use ExactMemoryStorage; this exercises SQL.
    import live_mem.core.storage as module
    from live_mem.core import local_mode
    monkeypatch.setattr(local_mode, '_state', None)
    monkeypatch.setattr(module.boto3, 'client', lambda *a, **kw: pytest.fail('local constructed SDK'))
    cfg = settings(tmp_path / 'core.db')
    service = SQLiteStorageService(cfg)
    try:
        # #1731: the S3 mode-record admission is removed (no production caller).
        await service.put_json('space/_meta.json', {'space_id': 'space', 'label': 'é'})
        await service.put('space/bank/context.md', '# Kept\n')
    finally:
        await service.close_exact_io()
        await service.close_legacy_io()
        monkeypatch.setattr(local_mode, '_state', None)
    cfg.sqlite_create = False
    reopened = SQLiteStorageService(cfg)
    try:
        assert await reopened.get('space/bank/context.md') == '# Kept\n'
        assert await reopened.get_json('space/_meta.json') == {'space_id': 'space', 'label': 'é'}
    finally:
        await reopened.close_exact_io()
        await reopened.close_legacy_io()
        monkeypatch.setattr(local_mode, '_state', None)


async def test_bank_read_pairs_content_with_its_object_timestamp(tmp_path, monkeypatch):
    from mcp.server.mcpserver import MCPServer
    from live_mem.auth import context
    from live_mem.core import storage
    from live_mem.tools import bank

    service = SQLiteStorageService(settings(tmp_path / 'core.db'))
    monkeypatch.setattr(context, 'check_access', lambda space_id: None)
    monkeypatch.setattr(storage, 'get_storage', lambda: service)
    mcp = MCPServer(name='test-bank-read')
    bank.register(mcp)
    read = mcp._tool_manager._tools['bank_read'].fn
    original_get = service._client_data.get_object
    calls = []

    def get_object(**kwargs):
        calls.append(kwargs['Key'])
        return original_get(**kwargs)

    monkeypatch.setattr(service._client_data, 'get_object', get_object)
    monkeypatch.setattr(service._client_data, 'head_object',
        lambda **kwargs: pytest.fail('timestamp must come from the object GET'))

    try:
        for name, stored_name in [('context.md', 'context.md'), ('recovered.md', 'recove\u200bred.md')]:
            key = f'space/bank/{stored_name}'
            await service.put(key, '# Report é')
            observed = service._store.get(key)
            result = await read('space', name)
            assert result['status'] == 'ok'
            assert result['filename'] == name
            assert result['content'] == observed.content.decode('utf-8')
            assert result['last_modified'] == observed.modified.isoformat()
            assert result['size'] == len(observed.content)
            assert ('note' in result) == (name != stored_name)
        assert calls == ['space/bank/context.md', 'space/bank/recovered.md', 'space/bank/recove\u200bred.md']

        def get_without_timestamp(**kwargs):
            response = original_get(**kwargs)
            response.pop('LastModified')
            return response

        monkeypatch.setattr(service._client_data, 'get_object', get_without_timestamp)
        result = await read('space', 'context.md')
        assert result['content'] == '# Report é'
        assert 'last_modified' not in result
    finally:
        await service.close_exact_io()
        await service.close_legacy_io()


async def test_exact_conditions_and_owned_readback(tmp_path):
    s = SQLiteStorageService(settings(tmp_path / 'core.db'))
    try:
        handle = s.begin_conditional_put('key', b'one', max_bytes=3,
            content_type='application/json', if_none_match='*')
        await handle.wait_local()
        assert await s.read_exact_bytes('key', max_bytes=3) == b'one'  # #1731: auth-effect reader removed
        observed = await s.read_exact_observation('key', max_bytes=3)
        again = s.begin_conditional_put('key', b'one', max_bytes=3,
            content_type='application/json', if_match=observed.etag)
        await again.wait_local()
        # #1704: a rewrite draws a new revision, so the old one is not "unchanged".
        from live_mem.core.storage import EXACT_NOT_MODIFIED
        rewritten = await s.read_exact_observation_if_changed('key', max_bytes=3, etag=observed.etag)
        assert rewritten.content == b'one' and rewritten.etag != observed.etag
        assert await s.read_exact_observation_if_changed('key', max_bytes=3, etag=rewritten.etag) is EXACT_NOT_MODIFIED
        assert await s.read_exact_observation_if_changed('absent', max_bytes=3, etag=rewritten.etag) is None
        stale = s.begin_conditional_delete('key', if_match=observed.etag)
        with pytest.raises(ExactStorageIOError, match='^exact_io_condition_failed$'):
            await stale.wait_local()
        assert await s.read_exact_bytes('key', max_bytes=3) == b'one'
        with pytest.raises(ExactStorageIOError, match='^exact_io_limit$'):
            await s.read_exact_bytes('key', max_bytes=2)
        audit = s.begin_conditional_put('_system/audit/2026-11-02/1-1.ndjson', b'{}\n', max_bytes=3,
            content_type='application/x-ndjson', if_none_match='*')
        await audit.wait_local()
        assert await s.read_exact_bytes('_system/audit/2026-11-02/1-1.ndjson', max_bytes=3) == b'{}\n'
    finally:
        await s.close_exact_io()
        await s.close_legacy_io()


def _race_worker(path, operation, revision, ready, start, results):
    with_store = SQLiteObjectStore(path, deployment_id=DEPLOYMENT)
    ready.put(True)
    start.wait(10)
    try:
        if operation == 'delete':
            with_store.delete('race', revision=revision)
        else:
            with_store.put('race', b'kept', absent=operation == 'create', revision=revision)
        results.put('committed')
    except ConditionFailed:
        results.put('refused')
    finally:
        with_store.close()


def _initialization_worker(path, ready, start, results):
    ready.put(True)
    start.wait(10)
    try:
        store = SQLiteObjectStore(path, deployment_id=DEPLOYMENT, create=True, exclusive_create=True)
        store.close()
        results.put('created')
    except StoreError as error:
        results.put(str(error))


def test_exclusive_initialization_has_one_winner_across_processes(tmp_path):
    import multiprocessing
    ctx = multiprocessing.get_context('spawn')
    ready, start, results = ctx.Queue(), ctx.Event(), ctx.Queue()
    path = str(tmp_path / 'race.db')
    processes = [ctx.Process(target=_initialization_worker, args=(path, ready, start, results)) for _ in range(4)]
    try:
        for process in processes:
            process.start()
        for _ in processes:
            assert ready.get(timeout=20) is True
        start.set()
        assert sorted(results.get(timeout=20) for _ in processes) == ['created', 'store_exists', 'store_exists', 'store_exists']
        for process in processes:
            process.join(20)
            assert process.exitcode == 0
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join()
    store = SQLiteObjectStore(path, deployment_id=DEPLOYMENT)
    store.close()


@pytest.mark.parametrize('operation', ['create', 'update', 'delete'])
def test_real_processes_have_exactly_one_conditional_winner(store, operation):
    # Existing conditional doubles serialize a Python dict, not independent PIDs.
    import multiprocessing
    ctx = multiprocessing.get_context('spawn')
    ready, start, results = ctx.Queue(), ctx.Event(), ctx.Queue()
    revision = None if operation == 'create' else store.put('race', b'kept')
    processes = [ctx.Process(target=_race_worker,
        args=(str(store.path), operation, revision, ready, start, results)) for _ in range(4)]
    try:
        for p in processes:
            p.start()
        for _ in processes:
            assert ready.get(timeout=20) is True
        start.set()
        assert sorted(results.get(timeout=20) for _ in processes) == ['committed', 'refused', 'refused', 'refused']
        for p in processes:
            p.join(20)
            assert p.exitcode == 0
    finally:
        for p in processes:
            if p.is_alive():
                p.terminate()
                p.join()
    value = store.get('race')
    assert (value is None) == (operation == 'delete')
    if value is not None:
        assert value.content == b'kept' and value.revision != revision


def _crash_worker(path, committed, signal):
    import os
    from hashlib import sha256
    s = SQLiteObjectStore(path, deployment_id=DEPLOYMENT)
    with s._connection() as c:
        c.execute('BEGIN IMMEDIATE')
        c.execute('UPDATE objects SET content=?,digest=? WHERE key=?',
            (b'new', sha256(b'new').hexdigest(), b'crash'))
        if committed:
            c.commit()
        signal.send('committed' if committed else 'uncommitted')
        os._exit(77)


@pytest.mark.parametrize('committed', [False, True])
def test_process_death_recovers_at_real_commit_boundary(store, committed):
    import multiprocessing
    ctx = multiprocessing.get_context('spawn')
    reader, writer = ctx.Pipe(duplex=False)
    store.put('crash', b'old')
    process = ctx.Process(target=_crash_worker, args=(str(store.path), committed, writer))
    process.start()
    try:
        assert reader.poll(20)
        assert reader.recv() == ('committed' if committed else 'uncommitted')
        process.join(20)
        assert process.exitcode == 77
        reopened = SQLiteObjectStore(store.path, deployment_id=DEPLOYMENT)
        try:
            assert reopened.get('crash').content == (b'new' if committed else b'old')
        finally:
            reopened.close()
    finally:
        if process.is_alive():
            process.terminate()
            process.join()


def test_prefix_pages_are_bounded_ordered_literal_and_copy_preserves_metadata(store):
    # Extends bounded-inventory oracles with a real byte-sorted database/index.
    for key in ['p/a/x', 'p/a/y', 'p/b', 'p/é', 'p/😀', 'p%_/literal', 'other']:
        store.put(key, key.encode(), metadata={'source': 'kept'}, content_type='text/plain')
    rows, cursor = store.list_page('p/', limit=2)
    assert [r.key for r in rows] == ['p/a/x', 'p/a/y'] and cursor is not None
    assert [r.revision for r in rows] == [store.head(r.key).revision for r in rows]
    tail, cursor2 = store.list_page('p/', limit=3, cursor=cursor)
    assert [r.key for r in tail] == ['p/b', 'p/é', 'p/😀'] and cursor2 is None
    grouped, next_page = store.list_page('p/', limit=1, delimiter='/')
    assert [(r.key, r.is_prefix) for r in grouped] == [('p/a/', True)]
    tail, _ = store.list_page('p/', limit=3, delimiter='/', cursor=next_page)
    assert [r.key for r in tail] == ['p/b', 'p/é', 'p/😀']
    assert [r.key for r in store.list_page('p%_/')[0]] == ['p%_/literal']
    old = store.get('p/b')
    store.copy('p/b', 'copy')
    copied = store.get('copy')
    assert copied.content == old.content and copied.content_type == old.content_type
    assert copied.metadata == old.metadata and copied.revision != old.revision
    from hivemind_storage.sqlite import ObjectMissing
    with pytest.raises(ObjectMissing, match='^store_missing$'):
        store.copy('missing', 'copy')
    assert store.get('copy') == copied
    with pytest.raises(StoreError, match='^store_cursor$'):
        store.list_page('different', cursor=cursor)
    # Additional AC2 gap: valid multibyte prefixes must fit Core's 4096-char
    # opaque continuation-token contract, without weakening the inventory bound.
    wide = '\U0001f600' * 220
    for suffix in ('a', 'b'):
        store.put(wide + suffix, b'kept')
    first, token = store.list_page(wide, limit=1)
    assert token is not None and len(token) <= 4096
    second, exhausted = store.list_page(wide, limit=1, cursor=token)
    assert [r.key for r in first + second] == [wide + 'a', wide + 'b']
    assert exhausted is None


@pytest.mark.parametrize('store_kind', ['objects', 'operational'])
@pytest.mark.parametrize('fault,code', [
    ('missing', 'store_open'), ('empty', 'store_schema'), ('schema', 'store_schema'),
    ('foreign', 'store_deployment'), ('corrupt', 'store_corrupt'),
    ('readonly', 'store_permissions'), ('symlink', 'store_permissions'),
    ('public', 'store_permissions'), ('hardlink', 'store_permissions'),
])
def test_startup_refusals_never_replace_existing_store(tmp_path, fault, code, store_kind):
    import sqlite3
    from hivemind_storage.operational import OperationalStore
    store_type = SQLiteObjectStore if store_kind == "objects" else OperationalStore
    path = tmp_path / 'core.db'
    if fault != 'missing':
        s = store_type(path, deployment_id=DEPLOYMENT, create=True)
        if store_kind == 'objects':
            s.put('keep', b'kept')
        s.close()
        if fault == 'empty':
            path.write_bytes(b'')
        elif fault == 'schema':
            with sqlite3.connect(path) as c:
                c.execute('PRAGMA user_version=99')
        elif fault == 'foreign':
            with sqlite3.connect(path) as c:
                c.execute("UPDATE identity SET deployment='another-installation'")
        elif fault == 'corrupt':
            path.write_bytes(b'this is not a database')
        elif fault == 'readonly':
            path.chmod(0o400)
        elif fault == 'public':
            path.chmod(0o644)
        elif fault == 'hardlink':
            (tmp_path / 'alias').hardlink_to(path)
        elif fault == 'symlink':
            original = tmp_path / 'original.db'
            path.rename(original)
            path.symlink_to(original)
    before = path.read_bytes() if path.exists() else None
    with pytest.raises(StoreError, match='^' + code + '$'):
        store_type(path, deployment_id=DEPLOYMENT)
    assert (path.read_bytes() if path.exists() else None) == before


def test_disk_full_rolls_back_and_lock_wait_is_bounded(store, monkeypatch):
    from contextlib import contextmanager
    import sqlite3
    import time
    store.put('key', b'old')
    original = store._connection
    @contextmanager
    def capacity(**kwargs):
        with original(**kwargs) as c:
            pages = c.execute('PRAGMA page_count').fetchone()[0]
            c.execute(f'PRAGMA max_page_count={pages}')
            yield c
    with monkeypatch.context() as patch:
        patch.setattr(store, '_connection', capacity)
        with pytest.raises(StoreError, match='^store_full$'):
            store.put('key', b'x' * 1048576)
    assert store.get('key').content == b'old'
    import fcntl
    import os
    store.busy_timeout_ms = 50
    descriptor = os.open(str(store.path) + '.writer-lock', os.O_CREAT | os.O_RDWR, 0o600)
    with os.fdopen(descriptor, 'r+b') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        start = time.monotonic()
        with pytest.raises(StoreError, match='^store_busy$'):
            store.put('key', b'new')
        assert .03 <= time.monotonic() - start < 1
    with sqlite3.connect(store.path, isolation_level=None) as blocker:
        blocker.execute('BEGIN IMMEDIATE')
        store.busy_timeout_ms = 50
        start = time.monotonic()
        with pytest.raises(StoreError, match='^store_busy$'):
            store.put('key', b'new')
        assert .03 <= time.monotonic() - start < 1
        blocker.rollback()
    assert store.get('key').content == b'old'


async def test_cancelled_waiter_keeps_real_database_worker_and_commit(tmp_path):
    import sqlite3
    s = SQLiteStorageService(settings(tmp_path / 'core.db'))
    blocker = sqlite3.connect(s._store.path, isolation_level=None)
    blocker.execute('BEGIN IMMEDIATE')
    try:
        handle = s.begin_conditional_put('cancel', b'kept', max_bytes=4,
            content_type='application/json', if_none_match='*')
        waiter = asyncio.create_task(handle.wait_local())
        await asyncio.sleep(.02)
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        assert not handle.local_done
        blocker.rollback()
        await handle.wait_local()
        assert await s.read_exact_bytes('cancel', max_bytes=4) == b'kept'  # #1731: auth-effect reader removed
    finally:
        blocker.close()
        await s.close_legacy_io()


async def test_committed_response_loss_is_unknown_and_never_retried(tmp_path, monkeypatch):
    s = SQLiteStorageService(settings(tmp_path / 'core.db'))
    original = s._store.put
    calls = []
    def lose_response(*args, **kw):
        calls.append(args[0])
        original(*args, **kw)
        raise OSError('backend detail must not escape')
    monkeypatch.setattr(s._store, 'put', lose_response)
    try:
        handle = s.begin_conditional_put('unknown', b'kept', max_bytes=4,
            content_type='application/json', if_none_match='*')
        with pytest.raises(ExactStorageIOError, match='^exact_io_backend$'):
            await handle.wait_local()
        assert calls == ['unknown']
        assert await s.read_exact_bytes('unknown', max_bytes=4) == b'kept'
    finally:
        await s.close_legacy_io()


async def test_factory_captures_startup_selection_and_configuration_is_backend_scoped(tmp_path, monkeypatch):
    from tests.test_config import _make_settings
    import live_mem.core.storage as module
    cfg = _make_settings(storage_backend='sqlite', sqlite_path=str(tmp_path / 'core.db'),
        sqlite_deployment_id=DEPLOYMENT, sqlite_create=True, hivemind_mesh_enabled='false',
        s3_signature_mode='unused-on-local')
    monkeypatch.setattr(module, '_storage', None)
    monkeypatch.setattr(module, 'get_settings', lambda: cfg)
    monkeypatch.setattr(module.boto3, 'client', lambda *a, **kw: pytest.fail('SDK constructed'))
    s = module.get_storage()
    try:
        assert isinstance(s, SQLiteStorageService)
        cfg.storage_backend = 's3'
        assert module.get_storage() is s
        for override, message in [({'s3_access_key_id': 'configured'}, 'migration is explicit'),
                ({'hivemind_mesh_enabled': 'true'}, 'MESH_ENABLED'),
                ({'sqlite_path': ':memory:'}, 'absolute'),
                ({'sqlite_deployment_id': ''}, 'canonical UUID')]:
            base = dict(storage_backend='sqlite', sqlite_path=str(tmp_path / 'core.db'),
                sqlite_deployment_id=DEPLOYMENT, hivemind_mesh_enabled='false')
            base.update(override)
            with pytest.raises(ValueError, match=message):
                _make_settings(**base)
    finally:
        await s.close_legacy_io()


@pytest.mark.optional
async def test_direct_s3_parity_on_authorized_external_storage(record_property):
    """Distinct gap: actual external provider semantics; never a fake-S3 PASS.

    Opt-in configuration names are shared with developer onboarding/#823.
    Only acknowledged objects in a fresh run namespace are cleaned up.
    """
    import os
    from uuid import uuid4
    from live_mem.core.storage import StorageService
    profile = os.environ.get('HIVEMIND_TEST_S3_PROFILE', 'minimum')
    if profile not in ('minimum', 'strict'):
        pytest.fail('external S3 test profile must be minimum or strict')
    record_property('storage_profile', profile)
    if profile == 'minimum':
        record_property('strict_profile', 'NOT RUN (strict profile not requested)')
    names = ('ENDPOINT_URL', 'REGION', 'SIGNATURE_MODE', 'CREDENTIALS_FILE', 'BUCKET', 'PREFIX')
    values = {name: os.environ.get('HIVEMIND_TEST_S3_' + name) for name in names}
    if not all(values.values()):
        pytest.skip('authorized external S3 configuration unavailable; parity is unqualified')
    prefix = values['PREFIX']
    if not prefix.rstrip('/') or prefix.startswith('v1/') or prefix.rstrip('/') in {'v1', '.', '..'}:
        pytest.fail('external test prefix is not isolated from artifact/root namespaces')
    from dotenv import dotenv_values
    import stat
    if values['SIGNATURE_MODE'] not in {'dual', 'sigv4'}:
        pytest.fail('external S3 signature mode is invalid')
    fd = os.open(values['CREDENTIALS_FILE'], os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, encoding='utf8') as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or info.st_mode & 0o077 or info.st_nlink != 1 or info.st_size > 4096):
            pytest.fail('external S3 credential file must be private and bounded')
        credentials = dotenv_values(stream=stream, interpolate=False)
    if not credentials.get('S3_ACCESS_KEY_ID') or not credentials.get('S3_SECRET_ACCESS_KEY'):
        pytest.fail('external S3 credential pair is incomplete')
    run = prefix.rstrip('/') + '/ls1-' + uuid4().hex + '/'
    cfg = SimpleNamespace(s3_bucket_name=values['BUCKET'], s3_endpoint_url=values['ENDPOINT_URL'],
        s3_region_name=values['REGION'], s3_signature_mode=values['SIGNATURE_MODE'],
        s3_access_key_id=credentials['S3_ACCESS_KEY_ID'], s3_secret_access_key=credentials['S3_SECRET_ACCESS_KEY'],
        s3_sse=None, s3_sse_kms_key_id=None, proxy_url=None)
    service = StorageService(cfg)
    owned = []
    try:
        first = service.begin_conditional_put(run + 'bytes', b'\x00\xff', max_bytes=3,
            content_type='application/octet-stream', if_none_match='*')
        await first.wait_local()
        owned.append(run + 'bytes')
        observed = await service.read_exact_observation(run + 'bytes', max_bytes=3)
        assert observed is not None and observed.content == b'\x00\xff'
        assert [(o['Key'], o['Size']) for o in await service.list_objects(run, max_keys=2)] == [(run + 'bytes', 2)]
        if profile == 'strict':
            collision = service.begin_conditional_put(run + 'bytes', b'bad', max_bytes=3,
                content_type='application/octet-stream', if_none_match='*')
            with pytest.raises(ExactStorageIOError, match='^exact_io_condition_failed$'):
                await collision.wait_local()
            assert await service.read_exact_bytes(run + 'bytes', max_bytes=3) == observed.content
        updated = service.begin_conditional_put(run + 'bytes', b'new', max_bytes=3,
            content_type='application/octet-stream', if_match=observed.etag)
        await updated.wait_local()
        replacement = await service.read_exact_observation(run + 'bytes', max_bytes=3)
        assert replacement is not None and replacement.content == b'new' and replacement.etag != observed.etag
        if profile == 'strict':
            stale = service.begin_conditional_delete(run + 'bytes', if_match=observed.etag)
            with pytest.raises(ExactStorageIOError, match='^exact_io_condition_failed$'):
                await stale.wait_local()
            assert await service.read_exact_bytes(run + 'bytes', max_bytes=3) == replacement.content
        await service.put(run + 'text', 'é\n')
        owned.append(run + 'text')
        await service.copy_object(run + 'text', run + 'copy')
        owned.append(run + 'copy')
        assert await service.get(run + 'copy') == 'é\n'
        assert [o['Key'] for o in await service.list_objects(run, max_keys=2)] == [run + 'bytes', run + 'copy']
        await service.delete(run + 'copy')
        owned.remove(run + 'copy')
        assert await service.get(run + 'copy') is None
        matching = service.begin_conditional_delete(run + 'bytes', if_match=replacement.etag)
        await matching.wait_local()
        assert await service.read_exact_observation(run + 'bytes', max_bytes=3) is None
        assert [o['Key'] for o in await service.list_objects(run, max_keys=2)] == [run + 'text']
        owned.remove(run + 'bytes')
        if profile == 'strict':
            record_property('strict_profile', 'passed')
    finally:
        try:
            for key in owned:
                await service.delete(key)
        finally:
            await service.close_exact_io()
            await service.close_legacy_io()


def test_each_connection_uses_durable_delete_commit_and_existing_path_has_no_raw_close(store, monkeypatch):
    # R1 F1/F6: real pragmas; a second handle must not close a live DB descriptor.
    with store._connection() as c:
        assert c.execute('PRAGMA journal_mode').fetchone()[0] == 'delete'
        assert c.execute('PRAGMA synchronous').fetchone()[0] == 3
        assert c.execute('PRAGMA fullfsync').fetchone()[0] == 1
    import os
    original = os.open
    def guarded(path, *args, **kwargs):
        assert str(path) != str(store.path), 'database file descriptor opened outside SQLite'
        return original(path, *args, **kwargs)
    monkeypatch.setattr(os, 'open', guarded)
    second = SQLiteObjectStore(store.path, deployment_id=DEPLOYMENT)
    second.put('second-handle', b'kept')
    assert store.get('second-handle').content == b'kept'
    second.close()


def test_overlay_fresh_creation_refuses_before_creating_a_file(tmp_path, monkeypatch):
    # R1 F5; the real Linux overlay refusal is also exercised in the image proof.
    import hivemind_storage.sqlite as module
    monkeypatch.setattr(module, '_local_filesystem', lambda _: 'overlay')
    path = tmp_path / 'missing.db'
    with pytest.raises(StoreError, match='^store_filesystem$'):
        SQLiteObjectStore(path, deployment_id=DEPLOYMENT, create=True)
    assert not path.exists()


def test_head_reads_only_metadata_and_matches_get(store, monkeypatch):
    from live_mem.core.sqlite_objects import SQLiteObjects
    store.put('binary', b'\x00\xff', metadata={'kept': 'é'})
    value = store.get('binary')
    monkeypatch.setattr(store, 'get', lambda *_a, **_k: pytest.fail('HEAD loaded object bytes'))
    head = SQLiteObjects(store).head_object(Bucket='local-core', Key='binary')
    assert head['ContentLength'] == 2 and head['ETag'] == value.revision
    assert head['Metadata'] == {'kept': 'é'}
    assert 'Body' not in head


async def test_s3_only_constructors_and_operator_paths_refuse_without_sdk(tmp_path, monkeypatch):
    import live_mem.core.storage as module
    cfg = settings(tmp_path / 'core.db', storage_backend='sqlite')
    monkeypatch.setattr(module.boto3, 'client', lambda *_a, **_k: pytest.fail('unsupported path constructed SDK'))
    with pytest.raises(module.StorageBackendUnsupportedError, match='^storage_backend_unsupported$'):
        module.StorageService(cfg)
    # #1731: the legacy maintenance installation and the ledger fresh installer are removed.


async def test_authority_scheduler_publishes_on_real_sqlite_storage(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from hivemind_authority.housekeeping import AuthorityJobs
    from hivemind_authority.sqlite import SQLiteAuthority
    service = SQLiteStorageService(settings(tmp_path / 'objects.db'))
    authority = SQLiteAuthority(tmp_path / 'authority.db', DEPLOYMENT)
    class Exporter:
        async def export(self, **kwargs): pass
        async def prune(self, *args, **kwargs): pass
    async def no_prune(*args): pass
    monkeypatch.setattr('hivemind_authority.housekeeping.prune_command_receipts', no_prune)
    jobs = AuthorityJobs(authority, service, exporter=Exporter(),
                         wall=lambda: datetime(2026, 11, 2, tzinfo=timezone.utc))
    try:
        await jobs.schedule.tick()
        objects = await service.list_exact_objects('_system/authority/', max_objects=100)
        keys = {row.key for row in objects}
        assert len([key for key in keys if key.endswith('.sqlite')]) == 1
        assert len([key for key in keys if key.endswith('.manifest.json')]) == 1
        assert not any('/snapshot-probes/' in key for key in keys)
        assert jobs.schedule._due['snapshot'] > 0
    finally:
        authority.close()
        await service.close_legacy_io()


async def test_sqlite_authority_snapshot_read_enforces_snapshot_and_object_bounds(tmp_path):
    from hashlib import sha256
    from hivemind_storage.sqlite import MAX_OBJECT_BYTES

    service = SQLiteStorageService(settings(tmp_path / 'objects.db'))
    key = '_system/authority/snapshots/test.sqlite'
    # Snapshot objects can exceed the generic 32 MiB exact-read limit.
    payload = b'a' * (32 * 1024 * 1024 + 1)
    digest = sha256(payload).hexdigest()
    try:
        service._store.put(key, payload)
        assert await service.read_authority_snapshot(
            key, size=len(payload), sha256=digest, max_bytes=len(payload)) == payload
        with pytest.raises(ExactStorageIOError, match='^exact_io_bound$'):
            await service.read_authority_snapshot(
                key, size=len(payload), sha256=digest, max_bytes=len(payload) - 1)
        with pytest.raises(ExactStorageIOError, match='^exact_io_bound$'):
            await service.read_authority_snapshot(
                key, size=MAX_OBJECT_BYTES + 1, sha256=digest, max_bytes=MAX_OBJECT_BYTES + 1)
        with pytest.raises(ExactStorageIOError, match='^exact_io_limit$'):
            await service.read_authority_snapshot(
                key, size=1, sha256=digest, max_bytes=len(payload))
        with pytest.raises(ExactStorageIOError, match='^exact_io_length$'):
            await service.read_authority_snapshot(
                key, size=len(payload) + 1, sha256=digest, max_bytes=len(payload) + 1)
        with pytest.raises(ExactStorageIOError, match='^exact_io_body$'):
            await service.read_authority_snapshot(
                key + '.missing', size=1, sha256=digest, max_bytes=1)
    finally:
        await service.close_legacy_io()
@pytest.mark.parametrize('operation', ['put', 'delete'])
@pytest.mark.parametrize('stale', [False, True])
async def test_worker_fence_is_checked_in_sdk_thread_immediately_before_effect(tmp_path, operation, stale):
    from hashlib import sha256
    from threading import Event
    from uuid import uuid4, uuid5, UUID
    import json
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.protocol import Audit
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.job_fence import CURRENT_WORKER_FENCE, CURRENT_JOB_FENCE, CURRENT_EFFECT_ATTEMPT
    authority = SQLiteAuthority(tmp_path / 'authority.db', DEPLOYMENT)
    service = SQLiteStorageService(settings(tmp_path / 'objects.db'))
    entered, release, stopped = Event(), Event(), Event()
    clock = ['2026-11-02T20:00:00.000000Z']
    tenant = str(uuid4())
    def fail_stop():
        stopped.set()
        raise RuntimeError('worker stopped')
    try:
        def seed(tx):
            tx.put('tenants', dict(tenant_id=tenant, name='team', status='active'))
            tx.scoped(tenant).put('spaces', dict(space_id='space', tenant_id=tenant, owner_user_id=None,
                kind='common', created_at=clock[0], status_changed_at=clock[0], retired_at=None, status='active'))
        seed_audit = Audit(str(uuid4()), clock[0], 'system', 'test', 'system', 'test',
                           'seed', 'deployment', DEPLOYMENT, 'committed')
        authority.transact(None, 0, seed_audit, seed)
        init = service.begin_conditional_put('space/key', b'old', max_bytes=3,
                    content_type='application/json', if_none_match='*')
        await init.wait_local()
        observed = await service.read_exact_observation('space/key', max_bytes=3)
        jobs = JobRepository(authority)
        jobs.enqueue(tenant, 'job', 'space', 'consolidation', {}, clock[0])
        jobs.acquire_worker('old', clock[0], lease_seconds=3, quarantine_seconds=40)
        jobs.claim(tenant, 'old', clock[0], lease_seconds=60)
        event_id = str(uuid4())
        detail = dict(space_id='space', object_key='space/key', content_sha256=sha256(b'new').hexdigest(),
                      content_bytes=3, effect=operation, settles_event_id=event_id,
                      job_id='job', job_term=1, worker_id='old', worker_term=1)
        attempt = Audit(str(uuid5(UUID(event_id), 'attempted')), clock[0], 'user', str(uuid4()), 'consent', str(uuid4()),
                        'mid.write', 'object', 'space/key', 'attempted',
                        json.dumps(detail, sort_keys=True, separators=(',', ':')))
        authority.append_audit(attempt, fence=('job', 1, 'old', 1))
        original = service._owned_exact_client
        def delayed(*args, **kwargs):
            client = original(*args, **kwargs)
            entered.set()
            assert release.wait(5)
            return client
        service._owned_exact_client = delayed
        worker_token = CURRENT_WORKER_FENCE.set((jobs, 'old', 1, lambda: clock[0], fail_stop))
        job_token = CURRENT_JOB_FENCE.set(('job', 1))
        attempt_token = CURRENT_EFFECT_ATTEMPT.set(event_id)
        try:
            if operation == 'put':
                pending = service.begin_conditional_put('space/key', b'new', max_bytes=3,
                    content_type='application/json', if_match=observed.etag)
            else:
                pending = service.begin_conditional_delete('space/key', if_match=observed.etag)
        finally:
            CURRENT_EFFECT_ATTEMPT.reset(attempt_token)
            CURRENT_JOB_FENCE.reset(job_token)
            CURRENT_WORKER_FENCE.reset(worker_token)
        assert await asyncio.to_thread(entered.wait, 3)
        if stale:
            clock[0] = '2026-11-02T20:00:04.000000Z'
            jobs.acquire_worker('new', clock[0], lease_seconds=30, quarantine_seconds=40)
        release.set()
        if stale:
            with pytest.raises(ExactStorageIOError):
                await pending.wait_local()
            assert stopped.is_set()
        else:
            await pending.wait_local()
            assert not stopped.is_set()
        service._owned_exact_client = original
        expected = b'old' if stale else b'new' if operation == 'put' else None
        assert await service.read_exact_bytes('space/key', max_bytes=3) == expected
    finally:
        release.set()
        await service.close_exact_io()
        await service.close_legacy_io()
        authority.close()


@pytest.mark.parametrize('operation', ['put', 'delete', 'put_create_once', 'copy_object'])
async def test_worker_rejects_untracked_legacy_storage_mutations(tmp_path, operation):
    from live_mem.core.job_fence import CURRENT_WORKER_FENCE
    service = SQLiteStorageService(settings(tmp_path / 'objects.db'))
    try:
        await service.put('space/key', 'old')
        token = CURRENT_WORKER_FENCE.set((None, 'worker', 1, None, None))
        try:
            with pytest.raises(RuntimeError, match='worker_untracked_effect'):
                if operation == 'put':
                    await service.put('space/key', 'new')
                elif operation == 'delete':
                    await service.delete('space/key')
                elif operation == 'put_create_once':
                    await service.put_create_once('space/new', '{}')
                else:
                    await service.copy_object('space/key', 'space/new')
        finally:
            CURRENT_WORKER_FENCE.reset(token)
        assert await service.get('space/key') == 'old'
        assert await service.get('space/new') is None
    finally:
        await service.close_exact_io()
        await service.close_legacy_io()


async def test_worker_exact_put_requires_a_matching_attempted_audit(tmp_path):
    from hivemind_authority.jobs import JobRepository
    from hivemind_authority.sqlite import SQLiteAuthority
    from live_mem.core.job_fence import CURRENT_WORKER_FENCE
    authority = SQLiteAuthority(tmp_path / 'authority.db', DEPLOYMENT)
    service = SQLiteStorageService(settings(tmp_path / 'objects.db'))
    stopped = []
    def fail_stop():
        stopped.append(True)
        raise RuntimeError('worker stopped')
    try:
        jobs = JobRepository(authority)
        clock = lambda: '2026-11-02T20:00:00.000000Z'
        jobs.acquire_worker('worker', clock(), lease_seconds=60, quarantine_seconds=40)
        token = CURRENT_WORKER_FENCE.set((jobs, 'worker', 1, clock, fail_stop))
        try:
            handle = service.begin_conditional_put('space/key', b'unsafe', max_bytes=6,
                                                  content_type='application/json', if_none_match='*')
            with pytest.raises(ExactStorageIOError):
                await handle.wait_local()
        finally:
            CURRENT_WORKER_FENCE.reset(token)
        assert stopped and await service.read_exact_bytes('space/key', max_bytes=6) is None
    finally:
        await service.close_exact_io()
        await service.close_legacy_io()
        authority.close()


def test_worker_effect_deadline_terminates_the_process():
    import subprocess
    import sys
    source = '''
import os, time
from live_mem.core import job_fence
job_fence.WORKER_REQUEST_TIMEOUT_SECONDS = 0.1
job_fence.check_worker_before_effect = lambda *args: None
job_fence.CURRENT_WORKER_FENCE.set((None, "worker", 1, None, lambda: os._exit(70)))
job_fence.run_worker_effect(lambda: time.sleep(5), "space/key", b"x", "put")
'''
    result = subprocess.run([sys.executable, '-c', source], capture_output=True, timeout=3)
    assert result.returncode == 70
    completed = source.replace('lambda: time.sleep(5)', 'lambda: None') + '\ntime.sleep(0.3)\n'
    normal = subprocess.run([sys.executable, '-c', completed], capture_output=True, timeout=3)
    assert normal.returncode == 0


def test_runtime_refuses_a_sqlite_whose_integrity_check_misreports_valid_rows(monkeypatch):
    # #2214. No earlier test covered runtime_info's refusals (searched
    # runtime_info, store_runtime, sqlite_version). SQLite 3.40 reports a valid
    # row as "NULL value in ..." when a WITHOUT ROWID table declares a NOT NULL
    # column outside the key before a key column; a store using that shape
    # (the authority's group_members) then refuses to open.
    import sqlite3
    from hivemind_storage import sqlite as storage
    healthy = storage.runtime_info()
    assert healthy == {'version': sqlite3.sqlite_version, 'source_id': healthy['source_id']}
    assert healthy['source_id']

    # The probe must keep the affected shape, or it would pass on an affected build.
    create, insert = storage._INTEGRITY_PROBE
    assert create.endswith('STRICT, WITHOUT ROWID')
    with sqlite3.connect(':memory:') as db:
        db.execute(create)
        db.execute(insert)
        columns = db.execute('PRAGMA table_info(probe)').fetchall()
        assert db.execute('SELECT count(*) FROM probe').fetchone() == (1,)
    db.close()
    last_key = max(column[0] for column in columns if column[5])
    assert [column[1] for column in columns
            if column[3] and not column[5] and column[0] < last_key] == ['payload_a', 'payload_b']
    assert [column[1] for column in columns if column[5]] == ['key_a', 'key_b']

    # A release line measured affected is refused by its version alone.
    monkeypatch.setattr(sqlite3, 'sqlite_version_info', (3, 40, 1))
    with pytest.raises(StoreError, match='^store_runtime$'):
        storage.runtime_info()
    monkeypatch.setattr(sqlite3, 'sqlite_version_info', (3, 41, 0))
    assert storage.runtime_info() == healthy

    # Any other build is judged by what its own integrity check answers.
    connect, closed = sqlite3.connect, []

    class Misreporting:
        def __init__(self, target):
            self._db = connect(target)

        def execute(self, sql):
            if sql == 'PRAGMA quick_check':
                return self._db.execute("SELECT 'NULL value in probe.payload_a'")
            return self._db.execute(sql)

        def close(self):
            closed.append(True)
            self._db.close()

    monkeypatch.setattr(sqlite3, 'connect', Misreporting)
    with pytest.raises(StoreError, match='^store_runtime$'):
        storage.runtime_info()
    assert closed == [True]
