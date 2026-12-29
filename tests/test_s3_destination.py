"""Portable destination witnesses; reuse the exact-I/O fake and real storage facade."""
import asyncio
import hashlib
import io
import json
from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError

from hivemind_authority.protocol import AUTHORITY_SCHEMA_VERSION
from tests.exact_storage_fixtures import backend, conditioned, U, V


@pytest.fixture
def destination(conditioned, monkeypatch):
    state = conditioned
    state.pages = None
    state.settings.s3_signature_mode = 'sigv4'
    state.allocations = []
    original = state.storage._owned_exact_client

    def client(**kwargs):
        c = original(**kwargs)
        def missing(code):
            raise ClientError({'Error': {'Code': code}, 'ResponseMetadata': {'HTTPStatusCode': 404}}, 'metadata')
        def unexpected_policy_read(**kw):
            raise AssertionError('installer must not inspect bucket policies, region')
        for method in ('get_bucket_location', 'get_bucket_versioning', 'get_bucket_lifecycle_configuration',
                       'get_bucket_replication', 'get_object_lock_configuration'):
            setattr(c, method, unexpected_policy_read)
        c.list_multipart_uploads = lambda **kw: missing('AccessDenied')
        c.head_bucket = lambda **kw: missing('NoSuchBucket')
        c.create_bucket = lambda **kw: state.allocations.append(kw)
        get, put = c.get_object, c.put_object
        def observed(**kw):
            response = get(**kw)
            response['ETag'] = '"' + hashlib.sha256(state.objects[kw['Key']]).hexdigest() + '"'
            return response
        def conditional(**kw):
            with state.apply_lock:
                current = state.objects.get(kw['Key'])
                etag = '"' + hashlib.sha256(current).hexdigest() + '"' if current is not None else None
                if (kw.get('IfNoneMatch') == '*' and current is not None
                        or 'IfMatch' in kw and kw['IfMatch'] != etag):
                    raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'PutObject')
                # Original fixture uses a global ETag; use its underlying put
                # with the matching global value after our per-object check.
                forwarded = dict(kw)
                if 'IfMatch' in forwarded:
                    forwarded['IfMatch'] = state.etag
                return put(**forwarded)
        def delete(**kw):
            with state.apply_lock:
                current = state.objects.get(kw['Key'])
                etag = '"' + hashlib.sha256(current).hexdigest() + '"' if current is not None else None
                state.calls.append(('delete', kw))
                if kw['IfMatch'] != etag:
                    raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'DeleteObject')
                del state.objects[kw['Key']]
        # RLock supports existing fixture's atomic put section.
        c.get_object, c.put_object, c.delete_object = observed, conditional, delete
        return c
    import threading
    state.apply_lock = threading.RLock()
    cache = {}
    building = threading.Lock()
    def once(**kw):
        metadata = kw.get('metadata', False)
        # Two first writers would otherwise both wrap the one owned client.
        with building:
            if metadata not in cache:
                cache[metadata] = client(**kw)
            return cache[metadata]
    monkeypatch.setattr(state.storage, '_owned_exact_client', once)
    return state


async def prepare(state, operation=U, **kwargs):
    from live_mem.core.s3_destination import prepare_destination
    return await prepare_destination(state.storage, operation_id=operation,
        intent=b'{"test":"private-intent-digest-binding"}', region='us-east-1', **kwargs)


@pytest.mark.asyncio
async def test_process_local_probe_uses_real_storage_facade(destination):
    from live_mem.core.storage_probe import StorageProbe
    probe = StorageProbe(destination.storage)
    result = await probe.establish()
    assert result.qualified and result.reason is None
    assert result.namespace.startswith('_system/storage-probes/')
    assert not any(key.startswith(result.namespace) for key in destination.objects)
    assert await probe.establish() == result
    await probe.drain()
    await destination.storage.close_exact_io()


SNAPSHOT_BASE = '_system/authority/snapshots/20261104T120000.000000Z-0a0b0c0d-0000-4000-8000-000000001825'


class SnapshotS3:
    """In-memory multipart S3 for snapshot publication (#1825).

    ``profile`` is how a conditional CompleteMultipartUpload would be treated:
    ``honors`` (412 on an existing key), ``rejects`` (QNAP Qobjects: 503) or
    ``ignores`` (Cloud Temple: 200, existing object replaced). Publication must
    not depend on it. ``uncertain`` keeps a completion unapplied behind a
    timeout; ``land_late()`` applies it afterwards, ignoring any abort.
    """

    def __init__(self, profile, objects=None):
        self.profile, self.objects = profile, {} if objects is None else objects
        self.uploads, self.aborted, self.late, self.deleted = {}, [], [], []
        self.fail_part = self.uncertain = self.corrupt = False

    def etag(self, key):
        return '"' + hashlib.sha256(self.objects[key]).hexdigest() + '"'

    def create_multipart_upload(self, **kw):
        upload = 'upload-' + str(len(self.uploads) + 1)
        self.uploads[upload] = (kw['Key'], {})
        return {'UploadId': upload}

    def upload_part(self, **kw):
        if self.fail_part:
            raise TimeoutError('private backend diagnostic')
        self.uploads[kw['UploadId']][1][kw['PartNumber']] = kw['Body']
        return {'ETag': '"part-' + str(kw['PartNumber']) + '"'}

    def complete_multipart_upload(self, **kw):
        key, parts = self.uploads[kw['UploadId']]
        assert kw['Key'] == key and [p['PartNumber'] for p in kw['MultipartUpload']['Parts']] == sorted(parts)
        if 'IfNoneMatch' in kw and self.profile == 'rejects':
            raise ClientError({'Error': {'Code': 'ServiceUnavailable'}}, 'CompleteMultipartUpload')
        if 'IfNoneMatch' in kw and self.profile == 'honors' and key in self.objects:
            raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'CompleteMultipartUpload')
        data = b''.join(parts[n] for n in sorted(parts))
        def land():
            self.objects[key] = data
        if self.uncertain:
            self.late.append(land)
            raise TimeoutError('private backend diagnostic')
        land()
        return {'ETag': self.etag(key)}

    def land_late(self):
        while self.late:
            self.late.pop(0)()

    def abort_multipart_upload(self, **kw):
        self.aborted.append(kw['UploadId'])

    def _current(self, kw, operation):
        if kw['Key'] not in self.objects:
            code = '404' if operation == 'HeadObject' else 'NoSuchKey'
            raise ClientError({'Error': {'Code': code}}, operation)
        if 'IfMatch' in kw and kw['IfMatch'] != self.etag(kw['Key']):
            raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, operation)
        return self.objects[kw['Key']]

    def head_object(self, **kw):
        data = self._current(kw, 'HeadObject')
        return {'ETag': self.etag(kw['Key']), 'ContentLength': len(data)}

    def get_object(self, **kw):
        data = self._current(kw, 'GetObject')
        response = {'ETag': self.etag(kw['Key'])}
        if 'Range' in kw:
            start, end = map(int, kw['Range'].removeprefix('bytes=').split('-'))
            response['ContentRange'] = f'bytes {start}-{end}/{len(data)}'
            data = data[start:end + 1]
            if self.corrupt:
                data = bytes([data[0] ^ 1]) + data[1:]
        return {**response, 'Body': io.BytesIO(data), 'ContentLength': len(data)}

    def put_object(self, **kw):
        raise AssertionError('snapshot objects are published by multipart only')

    def delete_object(self, **kw):
        self.deleted.append(kw['Key'])
        raise AssertionError('snapshot publication never deletes an object')


@pytest.mark.asyncio
@pytest.mark.parametrize('case,profile', [
    ('success', 'honors'), ('success', 'rejects'), ('success', 'ignores'),
    ('collision', 'honors'), ('collision', 'ignores'), ('corrupt', 'ignores'),
    ('completion-uncertain', 'ignores'), ('reused-key', 'ignores'), ('unverified-manifest', 'ignores')])
async def test_large_snapshot_is_created_once_and_verified(destination, monkeypatch, case, profile):
    from live_mem.core.storage import ExactStorageIOError
    payload = b'x' * (33 * 1024 * 1024 + 1)
    key = SNAPSHOT_BASE + '.sqlite'
    s3 = SnapshotS3(profile, {key: b'foreign'} if case == 'collision' else None)
    monkeypatch.setattr(destination.storage, '_owned_exact_client', lambda **kw: s3)
    storage = destination.storage
    if case == 'success':
        digest = await storage.publish_authority_snapshot(key, payload)
        assert digest == hashlib.sha256(payload).hexdigest() and s3.objects[key] == payload
        assert len(s3.uploads['upload-1'][1]) == 5 and not s3.aborted
        # Its manifest is admitted for exactly the verified object.
        raw = json.dumps({'objects': [dict(key=key, size=len(payload), sha256=digest)]}).encode()
        assert await storage.publish_authority_snapshot(SNAPSHOT_BASE + '.manifest.json', raw) == \
            hashlib.sha256(raw).hexdigest()
        assert s3.objects[SNAPSHOT_BASE + '.manifest.json'] == raw
    elif case == 'unverified-manifest':
        raw = json.dumps({'objects': [dict(key=key, size=len(payload),
                                           sha256=hashlib.sha256(payload).hexdigest())]}).encode()
        with pytest.raises(ExactStorageIOError, match='^exact_io_bytes$'):
            await storage.publish_authority_snapshot(SNAPSHOT_BASE + '.manifest.json', raw)
        assert not s3.uploads and not s3.objects
    else:
        s3.fail_part = case == 'reused-key'
        s3.uncertain = case == 'completion-uncertain'
        s3.corrupt = case == 'corrupt'
        with pytest.raises(ExactStorageIOError) as refusal:
            await storage.publish_authority_snapshot(key, payload)
        assert str(refusal.value) == ('exact_io_condition_failed' if case == 'collision' else 'exact_io_backend')
        if case == 'collision':
            # Refused before any upload: an existing object is never replaced.
            assert s3.objects == {key: b'foreign'} and not s3.uploads and not s3.aborted
        else:
            # Its own known upload is aborted; whatever landed stays, unmanifested.
            assert s3.aborted == ['upload-1']
            assert s3.objects.get(key) == (payload if case == 'corrupt' else None)
        s3.fail_part = s3.uncertain = s3.corrupt = False
        s3.land_late()
        assert s3.objects.get(key) == {'collision': b'foreign', 'reused-key': None}.get(case, payload)
        # The key belonged to that attempt only; it is never submitted again.
        with pytest.raises(ExactStorageIOError, match='^exact_io_key$'):
            await storage.publish_authority_snapshot(key, payload)
        assert len(s3.uploads) == (0 if case == 'collision' else 1)
    assert not s3.deleted
    await storage.close_exact_io()


@pytest.mark.asyncio
async def test_cancelled_snapshot_publisher_drains_its_owned_multipart(destination, monkeypatch):
    import threading
    entered, release = threading.Event(), threading.Event()
    s3 = SnapshotS3('ignores')
    def upload_part(**kw):
        entered.set()
        if not release.wait(5):
            raise TimeoutError('test watchdog')
        raise TimeoutError('private backend diagnostic')
    s3.upload_part = upload_part
    monkeypatch.setattr(destination.storage, '_owned_exact_client', lambda **kw: s3)
    task = asyncio.create_task(destination.storage.publish_authority_snapshot(
        SNAPSHOT_BASE + '.sqlite', b'content'))
    assert await asyncio.to_thread(entered.wait, 5)
    task.cancel()
    await asyncio.sleep(0)
    assert not task.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert s3.aborted == ['upload-1'] and not s3.objects
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
@pytest.mark.parametrize('backend_kind', ['s3', 'sqlite'])
async def test_snapshot_attempts_survive_late_completion_and_restore(destination, monkeypatch, tmp_path, backend_kind):
    """Real publication boundary: a failed attempt's late effect never reaches another set."""
    from hivemind_authority import snapshot_remote
    from hivemind_authority.fake import FakeAuthority
    from hivemind_authority.install import bootstrap
    from hivemind_authority.protocol import Audit
    from live_mem.core.storage import ExactStorageIOError, SQLiteStorageService
    deployment, now = '00000000-0000-0000-0000-000000000001', '2026-11-04T12:00:00.000000Z'
    source = FakeAuthority(deployment)
    bootstrap(source, deployment_id=deployment, tenant_id='00000000-0000-0000-0000-000000000002',
              user_id='00000000-0000-0000-0000-000000000003', owner_email='owner@example.org', now=now,
              audit=Audit('00000000-0000-0000-0000-000000000004', now, 'system', deployment,
                          'system', deployment, 'install', 'deployment', deployment, 'success'))
    async def capture():
        return source.snapshot()
    async def verify(snapshot):
        staged = FakeAuthority(deployment)
        staged.restore(snapshot)
        return bool(staged.verify_audit())
    if backend_kind == 's3':
        s3 = SnapshotS3('ignores')
        monkeypatch.setattr(destination.storage, '_owned_exact_client', lambda **kw: s3)
        storage, objects = destination.storage, s3.objects
        # Attempt A: its completion stays in flight behind a timeout (crash before manifest).
        s3.uncertain = True
        with pytest.raises(ExactStorageIOError, match='^exact_io_backend$'):
            await snapshot_remote.publish(source, storage, now=now, capture=capture)
        s3.uncertain = False
        assert not objects and s3.aborted == ['upload-1']
        failed = s3.uploads['upload-1'][0]
    else:
        storage = SQLiteStorageService(SimpleNamespace(sqlite_path=str(tmp_path / 'core.db'),
            sqlite_deployment_id=deployment, sqlite_create=True, sqlite_busy_timeout_ms=2000))
        await snapshot_remote.publish(source, storage, now=now, capture=capture)
        failed = next(key for key in storage._snapshot_keys if key.endswith('.sqlite'))  # earlier attempt
    try:
        # Attempt B uses a fresh UUID and publishes data before its manifest.
        manifest = await snapshot_remote.publish(source, storage, now=now, capture=capture)
        base = manifest.removesuffix('.manifest.json')
        assert not failed.startswith(base)
        def read(key):
            return objects[key] if backend_kind == 's3' else storage._store.get(key, max_bytes=1 << 20).content
        published = {key: read(key) for key in (manifest, base + '.sqlite')}
        if backend_kind == 's3':
            s3.land_late()  # A's completion lands on A's own key only.
            assert set(objects) == {failed, *published}
        assert all(read(key) == value for key, value in published.items())
        target = FakeAuthority(deployment)
        await snapshot_remote.restore(target, storage, manifest, max_bytes=1 << 20, verify=verify)
        assert target.verify_audit() == source.verify_audit()
        # The boundary, not the caller's discipline, refuses a reused attempt UUID.
        monkeypatch.setattr(snapshot_remote, 'uuid4', lambda: failed[len(snapshot_remote.PREFIX) + 24:][:36])
        with pytest.raises(ExactStorageIOError, match='^exact_io_key$'):
            await snapshot_remote.publish(source, storage, now=now, capture=capture)
        assert all(read(key) == value for key, value in published.items())
        if backend_kind == 'sqlite':
            key = base + '.sqlite'
            original = published[key]
            # A valid local object with the same length can still differ from the manifest.
            storage._store.put(key, bytes([original[0] ^ 1]) + original[1:])
            empty = FakeAuthority(deployment)

            async def unexpected_verification(snapshot):
                pytest.fail('manifest digest must be checked before staged verification')

            with pytest.raises(ExactStorageIOError, match='^exact_io_backend$'):
                await snapshot_remote.restore(empty, storage, manifest, max_bytes=1 << 20,
                                              verify=unexpected_verification)
            assert empty.store_version == 0
    finally:
        await (storage.close_exact_io() if backend_kind == 's3' else storage.close_legacy_io())


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['success', 'replaced', 'corrupt', 'capacity'])
async def test_snapshot_read_requires_one_revision_and_full_digest(destination, monkeypatch, case):
    import io
    from live_mem.core.storage import ExactStorageIOError
    payload = b'a' * (33 * 1024 * 1024 + 1)
    class Client:
        def head_object(self, **kw):
            return {'ETag': '"original"', 'ContentLength': len(payload)}
        def get_object(self, **kw):
            if case == 'replaced':
                raise ClientError({'Error': {'Code': 'PreconditionFailed'}}, 'GetObject')
            assert kw['IfMatch'] == '"original"'
            start, end = map(int, kw['Range'].removeprefix('bytes=').split('-'))
            data = payload[start:end + 1]
            if case == 'corrupt':
                data = b'b' + data[1:]
            return {'Body': io.BytesIO(data), 'ContentLength': len(data)}
    monkeypatch.setattr(destination.storage, '_owned_exact_client', lambda **kw: Client())
    args = dict(size=len(payload), sha256=hashlib.sha256(payload).hexdigest(),
                max_bytes=len(payload) - 1 if case == 'capacity' else len(payload))
    key = '_system/authority/snapshots/test.sqlite'
    if case == 'success':
        assert await destination.storage.read_authority_snapshot(key, **args) == payload
    else:
        with pytest.raises(ExactStorageIOError):
            await destination.storage.read_authority_snapshot(key, **args)
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
async def test_portable_empty_preserves_claim_without_policy_reads(destination):
    from live_mem.core.s3_destination import CLAIM
    owned, report = await prepare(destination)
    assert destination.objects == owned and CLAIM in owned
    assert report['region'] == 'us-east-1' and 'versioning' not in report
    assert report['kind'] == 'portable-s3-destination-v1'
    assert not destination.allocations
    with pytest.raises(ValueError, match='s3_destination_not_empty'):
        await prepare(destination, V)
    assert destination.objects == owned
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['empty', 'upload', 'truncated', 'denied', 'unsupported'])
async def test_portable_optional_multipart_check_preserves_observed_uploads(destination, case):
    # Reuses the real-facade destination fixture and existing empty-target guard.
    client = destination.storage._owned_exact_client(metadata=True)
    def listing(**kw):
        if case in ('denied', 'unsupported'):
            raise ClientError({'Error': {'Code': 'AccessDenied' if case == 'denied' else 'NotImplemented'},
                'ResponseMetadata': {'HTTPStatusCode': 403 if case == 'denied' else 501}}, 'ListMultipartUploads')
        return dict(IsTruncated=case == 'truncated', Uploads=[{'Key': 'foreign'}] if case == 'upload' else [])
    client.list_multipart_uploads = listing
    try:
        if case in ('upload', 'truncated'):
            with pytest.raises(ValueError, match='s3_destination_multipart'):
                await prepare(destination)
            assert destination.objects == {}  # no claim, write or abort
        else:
            owned, _ = await prepare(destination)
            assert destination.objects == owned
    finally:
        await destination.storage.close_exact_io()


@pytest.mark.asyncio
async def test_portable_existing_content_and_interrupted_claim_never_reset(destination, monkeypatch):
    from live_mem.core.s3_destination import CLAIM
    destination.objects['keep'] = b'existing'
    with pytest.raises(ValueError, match='s3_destination_not_empty'):
        await prepare(destination)
    assert destination.objects == {'keep': b'existing'}
    destination.objects.clear()  # test-owned setup, never product cleanup
    original = destination.storage.begin_conditional_put
    def interrupted(key, *args, **kw):
        if key != CLAIM:
            raise TimeoutError('test-only raw-secret')
        return original(key, *args, **kw)
    monkeypatch.setattr(destination.storage, 'begin_conditional_put', interrupted)
    with pytest.raises(TimeoutError):
        await prepare(destination)
    assert set(destination.objects) == {CLAIM}
    with pytest.raises(ValueError, match='s3_destination_not_empty'):
        await prepare(destination, V)
    assert set(destination.objects) == {CLAIM}
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
async def test_portable_claim_race_has_one_winner(destination, monkeypatch):
    original = destination.storage.list_exact_objects
    arrived = 0
    both = asyncio.Event()
    async def first_inventory(*args, **kw):
        nonlocal arrived
        rows = await original(*args, **kw)
        if arrived < 2:
            arrived += 1
            if arrived == 2:
                both.set()
            await both.wait()
        return rows
    monkeypatch.setattr(destination.storage, 'list_exact_objects', first_inventory)
    results = await asyncio.gather(prepare(destination), prepare(destination, V), return_exceptions=True)
    assert sum(isinstance(x, tuple) for x in results) == 1
    winner = next(x for x in results if isinstance(x, tuple))
    assert destination.objects == winner[0]
    await destination.storage.close_exact_io()


def _ignore_conditions(destination):
    """A provider that applies every PUT/DELETE and ignores its condition (QNAP Qobjects, #1827)."""
    client = destination.storage._owned_exact_client()
    def put(**kw):
        with destination.apply_lock:
            destination.objects[kw['Key']] = kw['Body']
        return {}
    def delete(**kw):
        with destination.apply_lock:
            destination.calls.append(('delete', kw))
            destination.objects.pop(kw['Key'], None)
        return {}
    client.put_object, client.delete_object = put, delete


# #1827: strict admission requires exact writes, never a provider refusal. The
# former concurrent create-only race witness is removed with that requirement.
@pytest.mark.asyncio
@pytest.mark.parametrize('fault', [None, 'ignores', 'unknown', 'lost-replace'])
async def test_strict_admission_requires_exact_writes_not_provider_refusals(destination, fault):
    from live_mem.core.s3_destination import _backend_admission
    from live_mem.core.storage import ExactStorageIOError
    prefix = f'_system/auth-fresh/{U}/'
    key = prefix + 'conditional.json'
    if fault == 'ignores':
        _ignore_conditions(destination)
    client = destination.storage._owned_exact_client()
    put = client.put_object
    def broken(**kwargs):
        if fault == 'lost-replace' and 'IfMatch' in kwargs:
            return {}  # acknowledged, never applied
        result = put(**kwargs)
        if fault == 'unknown':
            raise TimeoutError('private SDK detail')
        return result
    client.put_object = broken
    try:
        if fault in ('unknown', 'lost-replace'):
            with pytest.raises((ValueError, ExactStorageIOError), match=(
                    'exact_io_backend' if fault == 'unknown' else 'fresh_install_replace_conditions')):
                await _backend_admission(destination.storage, prefix)
            assert '_system/tokens.json' not in destination.objects
            assert not any(op == 'delete' for op, _ in destination.calls)
        else:
            owned = await _backend_admission(destination.storage, prefix)
            assert destination.objects == owned == {key: b'{"generation":2}'}
    finally:
        await destination.storage.close_exact_io()


# #1715, #1824, #1827: each write Hivemind sends must apply exactly (If-Match PUT,
# matching DELETE, read-after-delete, readback); ignoring a condition is admitted.
@pytest.mark.asyncio
@pytest.mark.parametrize('fault,code', [
    ('replace', 'fresh_install_replace_conditions'), ('delete', 'fresh_install_delete_readback'),
    ('delete-readback', 'fresh_install_delete_readback'), ('readback', 'fresh_install_readback')])
async def test_portable_missing_guards_refuse(destination, fault, code):
    client = destination.storage._owned_exact_client()
    put, delete, get = client.put_object, client.delete_object, client.get_object
    deleted = {}
    def broken_put(**kw):
        if fault == 'replace' and 'IfMatch' in kw:
            return {}  # acknowledged, never applied
        return put(**kw)
    def broken_delete(**kw):
        return {}  # acknowledged, never applied
    def stale_read_delete(**kw):
        # The matching DELETE is honoured, but a later GET still serves the bytes.
        deleted[kw['Key']] = destination.objects[kw['Key']]
        return delete(**kw)
    def broken_get(**kw):
        if fault == 'delete-readback' and kw['Key'] in deleted and kw['Key'] not in destination.objects:
            from tests.exact_storage_fixtures import Body
            body = Body(deleted[kw['Key']])
            return {'Body': body, 'ContentLength': len(body.data), 'ETag': '"stale"'}
        response = get(**kw)
        if fault == 'readback' and kw['Key'].endswith('conditional.json'):
            from tests.exact_storage_fixtures import Body
            response['Body'] = Body(b'x' * response['ContentLength'])
        return response
    client.put_object = broken_put
    if fault == 'delete':
        client.delete_object = broken_delete
    elif fault == 'delete-readback':
        client.delete_object = stale_read_delete
    client.get_object = broken_get
    with pytest.raises(ValueError, match='^' + code + '$'):
        await prepare(destination, probe_delete=True)
    assert '_system/tokens.json' not in destination.objects
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
@pytest.mark.parametrize('probe_delete', [False, True])
async def test_portable_admits_provider_ignoring_conditions(destination, probe_delete):
    """#1827: Hivemind serializes its own effects (#1826); the provider only applies them exactly."""
    _ignore_conditions(destination)
    owned, report = await prepare(destination, probe_delete=probe_delete)
    assert destination.objects == owned
    assert report['conditional_delete'] is probe_delete and 'stale_replace_refused' not in report
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
@pytest.mark.parametrize('region', ['us-east-1', 'eu-west-1'])
async def test_portable_allocation_exactly_once_with_region(destination, region):
    from uuid import UUID
    destination.storage.bucket = 'hivemind-' + UUID(U).hex
    await destination.storage.allocate_portable_bucket(U, region=region)
    expected = {'Bucket': destination.storage.bucket}
    if region != 'us-east-1':
        expected['CreateBucketConfiguration'] = {'LocationConstraint': region}
    assert destination.allocations == [expected]
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
@pytest.mark.parametrize('fault', ['exists', 'denied', 'untrusted-absence', 'uncertain'])
async def test_portable_allocation_refuses_existing_and_unknown(destination, fault):
    from uuid import UUID
    destination.storage.bucket = 'hivemind-' + UUID(U).hex
    client = destination.storage._owned_exact_client(metadata=True)
    if fault == 'exists':
        client.head_bucket = lambda **kw: {}
    elif fault in ('denied', 'untrusted-absence'):
        def denied(**kw):
            raise ClientError({'Error': {'Code': 'NoSuchBucket' if fault == 'untrusted-absence' else 'AccessDenied'}, 'ResponseMetadata': {'HTTPStatusCode': 403}}, 'HeadBucket')
        client.head_bucket = denied
    else:
        def uncertain(**kw):
            destination.allocations.append(kw)
            raise TimeoutError('private-backend-detail')
        client.create_bucket = uncertain
    with pytest.raises(RuntimeError, match=('fresh_install_bucket_exists' if fault == 'exists' else
                                           'fresh_install_bucket_unknown' if fault in ('denied', 'untrusted-absence') else 'exact_io_backend')):
        await destination.storage.allocate_portable_bucket(U, region='us-east-1')
    assert len(destination.allocations) == (1 if fault == 'uncertain' else 0)
    await destination.storage.close_exact_io()


def test_portable_cli_routes_explicit_target(monkeypatch, capsys):
    from live_mem import auth_install_cli
    from live_mem.core import embedded_secret
    calls, capability = [], {}
    async def install(settings, output, target, owner, secret, **options):
        assert options.pop('progress') == {'intent': False}
        calls.append((output, target, owner, options))
        return dict(deployment_id=U, bucket='empty-test', **capability)
    monkeypatch.setattr('live_mem.config.get_settings', lambda: SimpleNamespace(hivemind_auth='on'))
    monkeypatch.setattr(embedded_secret, 'resolve_embedded_token', lambda settings, *, generate: 'synthetic-test-token')
    monkeypatch.setattr(auth_install_cli, 'install_destination', install)
    required = ['--store-path', '/data/store.sqlite', '--owner-email', 'owner@example.org']
    assert auth_install_cli.main(required + ['--output-directory', '/new', '--storage-profile', 'portable',
                                 '--destination-bucket', 'empty-test']) == 0
    assert calls == [('/new', '/data/store.sqlite', 'owner@example.org', dict(storage_profile='portable',
                     destination_bucket='empty-test', allocation_prefix='hivemind-'))]
    with pytest.raises(SystemExit):
        auth_install_cli.main(required + ['--output-directory', '/new', '--destination-bucket', 'empty-test'])
    assert len(calls) == 1
    assert auth_install_cli.main(required + ['--output-directory', '/allocated', '--storage-profile', 'portable',
                                 '--bucket-prefix', 'hivemind-ci-tests-guillaume-']) == 0
    assert calls[-1] == ('/allocated', '/data/store.sqlite', 'owner@example.org', dict(storage_profile='portable',
        destination_bucket=None, allocation_prefix='hivemind-ci-tests-guillaume-'))
    with pytest.raises(SystemExit):
        auth_install_cli.main(required + ['--output-directory', '/new', '--bucket-prefix', ''])
    with pytest.raises(SystemExit):
        auth_install_cli.main(required + ['--output-directory', '/new', '--storage-profile', 'portable',
                              '--destination-bucket', 'empty-test', '--bucket-prefix', 'owned-'])
    assert len(calls) == 2
    capability.update(storage_delete_qualified=False, storage_delete_reason='storage_delete_unqualified')
    assert auth_install_cli.main(required + ['--output-directory', '/strict', '--bucket-prefix', 'hm1342-']) == 0
    assert 'warning: MID commits unavailable: storage_delete_unqualified' in capsys.readouterr().out
    assert calls[-1] == ('/strict', '/data/store.sqlite', 'owner@example.org', dict(storage_profile='strict',
        destination_bucket=None, allocation_prefix='hm1342-'))
    capability.clear(); capability.update(storage_conditions_honored=False)
    assert auth_install_cli.main(required + ['--output-directory', '/warned', '--bucket-prefix', 'hm1342-']) == 0
    warning = capsys.readouterr().out
    assert 'warning: the S3 service applies stale conditional writes' in warning
    assert 'local/development use only, not production' in warning
    capability.update(storage_conditions_honored=True)
    assert auth_install_cli.main(required + ['--output-directory', '/quiet', '--bucket-prefix', 'hm1342-']) == 0
    assert 'warning' not in capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize('field,value', [
    ('_endpoint', 'https://user:private@test.invalid'),
    ('_endpoint', 'https://test.invalid/?private'),
    ('_endpoint', 'https://test.invalid/foreign'),
    ('signature_mode', 'unsigned'),
    ('region', 'bad\nregion'),
    ('operation_id', 'not-a-uuid'),
])
async def test_portable_direct_inputs_refuse_before_sdk(destination, field, value):
    from live_mem.core.s3_destination import prepare_destination
    args = dict(operation_id=U, intent=b'private', region='us-east-1')
    if field in args:
        args[field] = value
    else:
        setattr(destination.storage, field, value)
    with pytest.raises(ValueError, match='s3_destination_input'):
        await prepare_destination(destination.storage, **args)
    assert not destination.calls and not destination.objects
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
@pytest.mark.parametrize('region', ['us-east-1', 'eu-west-1'])
async def test_portable_reports_configured_region_without_location_lookup(destination, region):
    from live_mem.core.s3_destination import prepare_destination
    owned, report = await prepare_destination(destination.storage, operation_id=U,
        intent=b'private', region=region)
    assert report['region'] == region and destination.objects == owned
    await destination.storage.close_exact_io()


def test_external_witness_explicit_config_is_required(monkeypatch):
    from tests.test_s3_destination_external_integration import ExternalRun
    for name in ('ENDPOINT_URL', 'REGION', 'SIGNATURE_MODE', 'BUCKET_PREFIX', 'CREDENTIALS_FILE', 'RECEIPT_DIRECTORY'):
        monkeypatch.delenv('HIVEMIND_TEST_S3_' + name, raising=False)
    with pytest.raises(ValueError, match='external_test_configuration_missing'):
        ExternalRun()


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', ['UPPER-', '../', 'missing-hyphen', 'x' * 32 + '-'])
async def test_portable_allocation_prefix_refuses_before_sdk(destination, prefix):
    from uuid import UUID
    destination.storage.bucket = prefix + UUID(U).hex
    with pytest.raises(RuntimeError, match='fresh_install_target'):
        await destination.storage.allocate_portable_bucket(U, region='us-east-1', prefix=prefix)
    assert not destination.allocations and not destination.calls
    await destination.storage.close_exact_io()


@pytest.mark.asyncio
@pytest.mark.parametrize('bad_row', [{'Key': 'foreign-data', 'VersionId': 'v2'},
    {'Key': '_system/auth-destination-claim.json'}, {'Key': '_system/auth-destination-claim.json', 'VersionId': ''}])
async def test_external_cleanup_checks_entire_inventory_before_delete(bad_row):
    from unittest.mock import Mock
    from tests.test_s3_destination_external_integration import ExternalRun
    from live_mem.core.s3_destination import CLAIM
    client = SimpleNamespace(get_paginator=Mock(), delete_object=Mock(), delete_bucket=Mock())
    client.get_paginator.return_value.paginate.return_value = [dict(Versions=[dict(Key=CLAIM, VersionId='v1'), bad_row])]
    async def wait(value):
        return value
    storage = SimpleNamespace(bucket='test-owned', _owned_exact_client=lambda **kw: client,
                              _submit_exact=lambda call: call(), _wait_exact_read=wait)
    with pytest.raises(ValueError, match='external_test_cleanup_foreign'):
        await ExternalRun.__new__(ExternalRun).cleanup(storage, {U})
    client.delete_object.assert_not_called()
    client.delete_bucket.assert_not_called()


@pytest.mark.asyncio
async def test_external_cleanup_never_certifies_ignored_bucket_delete():
    from unittest.mock import Mock
    from tests.test_s3_destination_external_integration import ExternalRun
    client = SimpleNamespace(get_paginator=Mock(), delete_object=Mock(), delete_bucket=Mock(), head_bucket=Mock(return_value={}))
    client.get_paginator.return_value.paginate.return_value = [dict(Versions=[])]
    async def wait(value):
        return value
    storage = SimpleNamespace(bucket='test-owned', _owned_exact_client=lambda **kw: client,
                              _submit_exact=lambda call: call(), _wait_exact_read=wait)
    with pytest.raises(ValueError, match='external_test_cleanup_readback'):
        await ExternalRun.__new__(ExternalRun).cleanup(storage, {U})
    client.delete_object.assert_not_called()
    client.delete_bucket.assert_called_once_with(Bucket='test-owned')


@pytest.mark.asyncio
async def test_store_fresh_install_admits_portable_destination_without_v3_root(destination, tmp_path, monkeypatch):
    from live_mem import auth_install_cli
    from live_mem.config import Settings
    from hivemind_authority.schema import open_sqlite
    settings = Settings.model_construct().model_copy(update=dict(storage_backend='s3', hivemind_auth='on',
        s3_endpoint_url=destination.storage._endpoint, s3_bucket_name=destination.storage.bucket,
        s3_region_name='us-east-1', s3_signature_mode=destination.storage.signature_mode))
    monkeypatch.setattr('live_mem.core.storage.StorageService', lambda target: destination.storage)
    target = tmp_path / 'authority.sqlite'
    output = tmp_path / 'private-intent'
    with pytest.raises(ValueError, match='^install_input$'):
        await auth_install_cli.install_destination(settings, output, target, 'bad',
            'synthetic-internal-secret', storage_profile='portable', destination_bucket=destination.storage.bucket)
    assert not output.exists() and not destination.objects
    result = await auth_install_cli.install_destination(settings, output, target, 'owner@example.org',
        'synthetic-internal-secret', storage_profile='portable', destination_bucket=destination.storage.bucket)
    assert result['status'] == 'ok' and result['bucket'] == destination.storage.bucket
    assert result['local_setup'] and result['local_setup'].encode() not in (output / 'complete.json').read_bytes()
    # #1796: Graph's binding is on the Core volume, never in the host intent directory.
    assert not (output / 'graph.env').exists()
    graph_env = target.parent / 'graph' / 'graph.env'
    assert graph_env.stat().st_mode & 0o777 == 0o600
    assert result['deployment_id'].encode() in graph_env.read_bytes()
    assert b'synthetic-internal-secret' in graph_env.read_bytes()
    assert b'synthetic-internal-secret' not in (output / 'complete.json').read_bytes()
    assert all(result['local_setup'].encode() not in content for content in destination.objects.values())
    assert '_system/auth-destination-claim.json' in destination.objects
    assert '_system/tokens.json' not in destination.objects
    assert output.stat().st_mode & 0o777 == 0o700
    store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
    assert store.read(None, lambda q: q.instance_id) == result['instance_id']
    assert store.read(None, lambda q: q.get('users', (result['owner_id'],)))['status'] == 'pending'
    assert store.verify_audit()
    store.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('case', ['strict', 'strict-uncertain', 'portable-allocated', 'portable-occupied',
                                  'strict-conditions-ignored', 'portable-conditions-ignored', 'portable-late-foreign'])
async def test_store_fresh_install_preserves_intent_and_never_reuses_target(destination, tmp_path, monkeypatch, case):
    from live_mem import auth_install_cli
    from live_mem.config import Settings
    settings = Settings.model_construct().model_copy(update=dict(storage_backend='s3', hivemind_auth='on',
        s3_endpoint_url=destination.storage._endpoint, s3_bucket_name=destination.storage.bucket,
        s3_region_name='us-east-1', s3_signature_mode=destination.storage.signature_mode))
    def constructed(target):
        destination.storage.bucket = target.s3_bucket_name
        return destination.storage
    monkeypatch.setattr('live_mem.core.storage.StorageService', constructed)
    if case.startswith('strict'):
        allocator = destination.storage._owned_exact_client(metadata=True)
        def allocate(**kwargs):
            if destination.allocations:
                raise ClientError(dict(Error=dict(Code='BucketAlreadyOwnedByYou'),
                                       ResponseMetadata=dict(HTTPStatusCode=409)), 'CreateBucket')
            destination.allocations.append(kwargs)
        allocator.create_bucket = allocate
        if case == 'strict-uncertain':
            client = destination.storage._owned_exact_client()
            put = client.put_object
            def uncertain(**kwargs):
                result = put(**kwargs)
                if kwargs['Key'].endswith('/conditional.json'):
                    raise TimeoutError('synthetic ambiguous result')
                return result
            client.put_object = uncertain
        options = dict(storage_profile='strict', allocation_prefix='hm1342-')
    elif case == 'portable-occupied':
        destination.objects['foreign'] = b'preserve'
        options = dict(storage_profile='portable', destination_bucket=destination.storage.bucket)
    else:
        options = dict(storage_profile='portable', allocation_prefix='hm1342-')
    if case == 'portable-late-foreign':
        listing, count = destination.storage.list_exact_objects, 0
        async def late_object(*args, **kwargs):
            nonlocal count
            count += 1
            if count == 4:
                destination.objects['keep-foreign'] = b'unchanged'
            return await listing(*args, **kwargs)
        monkeypatch.setattr(destination.storage, 'list_exact_objects', late_object)
    if case.endswith('conditions-ignored'):
        _ignore_conditions(destination)
    output, target = tmp_path / 'intent', tmp_path / 'authority.sqlite'
    if case in ('strict', 'portable-allocated', 'strict-conditions-ignored', 'portable-conditions-ignored'):
        result = await auth_install_cli.install_destination(settings, output, target, 'owner@example.org',
            'synthetic-internal-secret', **options)
        assert result['bucket'].startswith('hm1342-') and target.exists()
        assert (output / 'complete.json').exists()
        # #1827: ignoring a stale condition is reported, never refused.
        assert result['storage_conditions_honored'] is (not case.endswith('conditions-ignored'))
        if case.endswith('conditions-ignored'):
            from uuid import uuid4
            from hivemind_authority.loader import SnapshotLoader
            from hivemind_authority.schema import open_sqlite
            from hivemind_authority.startup import start_authority
            from live_mem.core.storage_probe import StorageProbe
            store = open_sqlite(target, supported_version=AUTHORITY_SCHEMA_VERSION)
            serving_storage = type(destination.storage)(destination.settings)
            serving_storage.bucket = result['bucket']
            monkeypatch.setattr(serving_storage, '_owned_exact_client', destination.storage._owned_exact_client)
            try:
                started = await start_authority(store, serving_storage, SnapshotLoader(store),
                    deployment_id=result['deployment_id'], image_digest='sha256:' + 'a' * 64,
                    now='2026-11-03T17:00:00.000000Z', event_id=str(uuid4()), storage_mode='s3',
                    probe=StorageProbe(serving_storage))
                # #1827: the same provider passes Core's startup witness, so MID is admitted.
                assert started.probe.qualified is True and started.probe.reason is None
                assert started.snapshot.deployment['instance_id'] == result['instance_id']
            finally:
                store.close()
                await serving_storage.close_exact_io()
                await serving_storage.close_legacy_io()
    else:
        with pytest.raises(Exception):
            await auth_install_cli.install_destination(settings, output, target, 'owner@example.org',
                'synthetic-internal-secret', **options)
        assert not target.exists() and not (output / 'complete.json').exists()
        if case == 'portable-occupied':
            assert destination.objects['foreign'] == b'preserve'
        if case == 'portable-late-foreign':
            assert count == 4 and destination.objects['keep-foreign'] == b'unchanged'
    assert (output / 'intent.json').exists() and '_system/tokens.json' not in destination.objects


@pytest.mark.parametrize('after_intent', [False, True, 'existing'])
def test_store_cli_distinguishes_retained_intent_on_backend_failure(destination, tmp_path, monkeypatch, capsys, after_intent):
    from live_mem import auth_install_cli
    from live_mem.config import Settings
    settings = Settings.model_construct().model_copy(update=dict(storage_backend='s3', hivemind_auth='on',
        s3_endpoint_url=destination.storage._endpoint, s3_bucket_name=destination.storage.bucket,
        s3_region_name='us-east-1', s3_signature_mode=destination.storage.signature_mode))
    monkeypatch.setattr('live_mem.config.get_settings', lambda: settings)
    monkeypatch.setattr('live_mem.core.embedded_secret.resolve_embedded_token', lambda *a, **kw: 'synthetic-secret')
    monkeypatch.setattr('live_mem.core.storage.StorageService', lambda target: destination.storage)
    async def uncertain(*args, **kwargs):
        raise TimeoutError('synthetic backend detail')
    monkeypatch.setattr(destination.storage, 'allocate_fresh_bucket', uncertain)
    output, target = tmp_path / 'intent', tmp_path / 'authority.sqlite'
    if after_intent == 'existing':
        output.mkdir(mode=0o700)
        (output / 'intent.json').write_bytes(b'previous-operation')
    owner = 'owner@example.org' if after_intent else 'invalid-email'
    assert auth_install_cli.main(['--store-path', str(target), '--owner-email', owner,
        '--output-directory', str(output), '--storage-profile', 'strict']) == 1
    message = capsys.readouterr().out
    assert 'synthetic backend detail' not in message
    assert (output / 'intent.json').exists() is bool(after_intent)
    if after_intent == 'existing':
        assert (output / 'intent.json').read_bytes() == b'previous-operation'
        assert destination.calls == []
        assert 'install_output_exists' in message
    assert not target.exists() and not (output / 'complete.json').exists()
    if after_intent:
        assert 'retain the private operation directory and bucket; do not replay' in message
    else:
        assert 'before backend submission' in message and 'do not replay' not in message


@pytest.mark.asyncio
async def test_operational_snapshot_parts_use_the_same_verified_publication(destination, monkeypatch):
    # OP7 (#1493): numbered parts under their own prefix, created once and read
    # back like authority objects; the manifest lists only this attempt's parts.
    from live_mem.core.storage import ExactStorageIOError
    base = '_system/operational/snapshots/20261109T210000.000000Z-0a0b0c0d-0000-4000-8000-000000001493'
    s3 = SnapshotS3('ignores')
    monkeypatch.setattr(destination.storage, '_owned_exact_client', lambda **kw: s3)
    storage = destination.storage
    payload = b'p' * (9 * 1024 * 1024)
    digest = await storage.publish_authority_snapshot(base + '.part-0000', payload)
    assert digest == hashlib.sha256(payload).hexdigest() and s3.objects[base + '.part-0000'] == payload
    for key in (base + '.sqlite', base + '.part-0', '_system/operational/other/x.part-0000',
                base.replace('operational', 'authority') + '.part-0000'):
        with pytest.raises(ExactStorageIOError, match='^exact_io_bytes$'):
            await storage.publish_authority_snapshot(key, payload)
    with pytest.raises(ExactStorageIOError, match='^exact_io_key$'):
        await storage.publish_authority_snapshot(base + '.part-0000', payload)  # never submitted twice
    foreign = json.dumps({'objects': [dict(key=base + '.part-0001', size=1, sha256='0' * 64)]}).encode()
    with pytest.raises(ExactStorageIOError, match='^exact_io_bytes$'):
        await storage.publish_authority_snapshot(base + '.manifest.json', foreign)
    raw = json.dumps({'objects': [dict(key=base + '.part-0000', size=len(payload), sha256=digest)]}).encode()
    assert await storage.publish_authority_snapshot(base + '.manifest.json', raw) == hashlib.sha256(raw).hexdigest()
    await storage.close_exact_io()
