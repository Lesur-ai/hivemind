"""Exact-byte storage I/O, fresh bucket allocation and the fresh installer CLI.

These cases moved unchanged from the deleted journal test module (#1731)."""
import asyncio
from types import SimpleNamespace

import pytest

from live_mem.core.storage import StorageService
from tests.exact_storage_fixtures import Body, backend, conditioned, U



@pytest.mark.asyncio
async def test_exact_bytes_lazy_client_and_owned_close(backend):
    s = backend.storage
    assert len(backend.clients) == 2
    raw = b'\xef\xbb\xbf{"x":1,"x":2}\xff'
    backend.objects["exact"] = raw
    assert await s.read_exact_bytes("exact", max_bytes=len(raw)) == raw
    assert len(backend.clients) == 3
    config = backend.clients[-1].meta.config
    assert config.signature_version == "s3"
    assert config.retries == {"total_max_attempts": 1, "mode": "standard"}
    assert config.proxies == backend.clients[1].meta.config.proxies
    assert config.connect_timeout == 5 and config.read_timeout == 30
    assert backend.clients[1].meta.config.retries["max_attempts"] == 3
    assert backend.bodies[0].closed == 1
    await s.close_exact_io()
    assert [c.closed for c in backend.clients] == [0, 0, 1]
    with pytest.raises(RuntimeError, match="exact_io_closed"):
        await s.read_exact_bytes("exact", max_bytes=30)


@pytest.mark.parametrize('case,expected', [
    ('new', None), ('existing', 'fresh_install_bucket_exists'),
    # #1827: a provider accepting duplicate creates (QNAP Qobjects) is admitted;
    # novelty rests on known absence and the single create of a fresh UUID name.
    ('denied', 'fresh_install_bucket_unknown'), ('duplicate-success', None),
    ('foreign-conflict', 'exact_io_backend'), ('uncertain', 'exact_io_backend'),
    ('wrong-target', 'fresh_install_target'),
    ('prefixed', None), ('wrong-prefix', 'fresh_install_target'), ('invalid-prefix', 'fresh_install_target'),
], ids=['new', 'existing', 'denied', 'duplicate-success', 'foreign-conflict', 'uncertain', 'wrong-target',
        'prefixed', 'wrong-prefix', 'invalid-prefix'])
async def test_fresh_bucket_allocation_never_adopts_or_replays(backend, monkeypatch, case, expected):
    from uuid import UUID
    from botocore.exceptions import ClientError
    from live_mem.core.exact_io import ExactStorageIOError
    s = backend.storage
    allocation = U
    s.bucket = 'existing' if case == 'wrong-target' else 'hivemind-' + UUID(allocation).hex
    options = dict(region='test')
    if case in ('prefixed', 'wrong-prefix', 'invalid-prefix'):
        options['prefix'] = 'hm1342-' if case != 'invalid-prefix' else 'unsafe/'
        if case != 'wrong-prefix':
            s.bucket = options['prefix'] + UUID(allocation).hex
    calls = []

    def refusal(code, status, operation):
        return ClientError(dict(Error=dict(Code=code), ResponseMetadata=dict(HTTPStatusCode=status)), operation)

    def head(**kw):
        calls.append('head')
        if case == 'existing':
            return {}
        if case == 'denied':
            raise refusal('AccessDenied', 403, 'HeadBucket')
        raise refusal('NoSuchBucket', 404, 'HeadBucket')

    def create(**kw):
        calls.append('create')
        if case == 'uncertain':
            raise TimeoutError('test-only backend diagnostic must not escape')
        if case == 'foreign-conflict':
            raise refusal('BucketAlreadyExists', 409, 'CreateBucket')
        if calls.count('create') == 1 or case == 'duplicate-success':
            return {}
        raise refusal('BucketAlreadyOwnedByYou', 409, 'CreateBucket')

    client = SimpleNamespace(head_bucket=head, create_bucket=create)
    monkeypatch.setattr(s, '_owned_exact_client', lambda **kw: client)
    try:
        if expected:
            with pytest.raises(ExactStorageIOError, match='^' + expected + '$'):
                await s.allocate_fresh_bucket(allocation, **options)
        else:
            await s.allocate_fresh_bucket(allocation, **options)
        assert calls == ([] if case in ('wrong-target', 'wrong-prefix', 'invalid-prefix') else ['head'] if case in ('existing', 'denied')
                         else ['head', 'create'])  # never a second, probing create
        assert backend.objects == {}
    finally:
        await s.close_exact_io()


@pytest.mark.parametrize('intent_started,raised,diagnostic', [
    (False, None, None), (True, None, None),
    # #1824: a fixed witness/admission code reaches the operator as `diagnostic`; free text never does.
    (True, 'fresh_install_replace_conditions', 'fresh_install_replace_conditions'),
    (True, 'exact_io_backend', 'exact_io_backend'),
    (True, 'test-only backend detail must not escape', None)])
def test_fresh_cli_distinguishes_pre_submission_from_retained_intent(monkeypatch, capsys, tmp_path, intent_started, raised, diagnostic):
    import json
    from live_mem import auth_install_cli
    from hivemind_authority.install import InstallError
    from live_mem.core.s3_destination import FreshInstallError
    from live_mem.core.storage import ExactStorageIOError

    async def stopped(settings, output, target, owner, secret, *, progress, **options):
        progress['intent'] = intent_started
        if raised:
            raise (ExactStorageIOError if raised.startswith('exact_io_') else FreshInstallError)(raised)
        if intent_started:
            raise TimeoutError('test-only backend detail must not escape')
        raise InstallError('install_input')

    from types import SimpleNamespace
    monkeypatch.setattr('live_mem.config.get_settings', lambda: SimpleNamespace(hivemind_auth='on'))
    monkeypatch.setattr('live_mem.core.embedded_secret.resolve_embedded_token', lambda *a, **kw: 'synthetic-secret')
    monkeypatch.setattr(auth_install_cli, 'install_destination', stopped)
    assert auth_install_cli.main(['--store-path', str(tmp_path / 'store.sqlite'), '--owner-email',
                                  'owner@example.org', '--output-directory', str(tmp_path / 'private')]) == 1
    output = capsys.readouterr().out
    assert 'test-only backend detail' not in output
    assert json.loads(output).get('diagnostic') == diagnostic
    if intent_started:
        assert 'install_retained_intent' in output
        assert 'retain the private operation directory and bucket; do not replay' in output
    else:
        assert 'install_refused_before_submission' in output
        assert 'before backend submission' in output and 'do not replay' not in output


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,bound", [(b"", 1), (b"abc", 3), (b"a" * 65536, 65536)], ids=["empty", "equal", "chunk"])
async def test_read_boundary_positive(backend, raw, bound):
    backend.objects["key"] = raw
    assert await backend.storage.read_exact_bytes("key", max_bytes=bound) == raw
    assert backend.bodies[-1].closed == 1


@pytest.mark.asyncio
async def test_overlimit_closes_without_truncation(backend):
    backend.objects["key"] = b"abcd"
    with pytest.raises(RuntimeError, match="exact_io_limit"):
        await backend.storage.read_exact_bytes("key", max_bytes=3)
    assert backend.bodies[-1].closed == 1
    assert backend.objects["key"] == b"abcd"


@pytest.mark.asyncio
async def test_cancel_before_headers_still_closes_later_body(backend):
    backend.objects["key"] = b"abc"
    backend.delay_get = True
    t = asyncio.create_task(backend.storage.read_exact_bytes("key", max_bytes=3))
    assert await asyncio.to_thread(backend.entered.wait, 2)
    t.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t
    assert not backend.bodies
    backend.release.set()
    await backend.storage.close_exact_io()
    assert backend.bodies[-1].closed == 1


@pytest.mark.asyncio
async def test_put_local_lifetime_and_sse(backend):
    backend.delay_put = True
    s = backend.storage
    h = s.begin_exact_put("key", b"abc", max_bytes=3, content_type="application/octet-stream")
    assert await asyncio.to_thread(backend.entered.wait, 2)
    assert not h.local_done
    waiter = asyncio.create_task(h.wait_local())
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    assert not h.local_done
    backend.release.set()
    assert await h.wait_local() is None
    assert h.local_done and backend.objects["key"] == b"abc"
    kwargs = [kw for op, kw in backend.calls if op == "put"][0]
    assert kwargs["ServerSideEncryption"] == "aws:kms"
    assert kwargs["SSEKMSKeyId"] == "test-kms"
    assert len([1 for op, _ in backend.calls if op == "put"]) == 1


@pytest.mark.asyncio
async def test_unawaited_producer_error_is_redacted(backend):
    backend.error = RuntimeError("http://user:secret@proxy.invalid raw-secret")
    s = backend.storage
    h = s.begin_exact_put("sensitive-key", b"raw-secret", max_bytes=10,
                          content_type="application/json")
    await s.close_exact_io()
    with pytest.raises(RuntimeError, match="exact_io_backend") as exc:
        await h.wait_local()
    assert exc.value.__context__ is None
    for forbidden in ("secret", "proxy", "sensitive-key"):
        assert forbidden not in str(exc.value) + repr(h)


@pytest.mark.asyncio
@pytest.mark.parametrize("key,bound", [("", 1), ("bad\x00key", 1), ("\ud800", 1), ("a" * 1025, 1),
    ("key", True), ("key", 0), ("key", 32 * 1024 * 1024 + 1)],
    ids=["empty", "control", "surrogate", "long", "bool", "zero", "large"])
async def test_invalid_inputs_no_backend(backend, key, bound):
    with pytest.raises(RuntimeError, match="exact_io_(key|bound)"):
        await backend.storage.read_exact_bytes(key, max_bytes=bound)
    assert not backend.calls and len(backend.clients) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("content,content_type", [(bytearray(b"x"), "application/json"),
    (b"long", "application/json"), (b"x", "text/plain")], ids=["mutable", "over", "type"])
async def test_put_input_refuses_without_effect(backend, content, content_type):
    with pytest.raises(RuntimeError, match="exact_io_(bytes|content_type)"):
        backend.storage.begin_exact_put("key", content, max_bytes=1, content_type=content_type)
    assert not backend.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("response,code", [({"Body": None}, "body"),
    ({"ContentLength": True}, "length"), ({"ContentLength": -1}, "length"),
    ({"ContentLength": 2}, "length")], ids=["body", "bool", "negative", "mismatch"])
async def test_bad_response_closes_owned_body(backend, response, code):
    s = backend.storage
    assert await s.read_exact_bytes("absent", max_bytes=3) is None
    body = Body(b"abc")
    returned = {"Body": body, **response}
    backend.clients[-1].get_object = lambda **kw: returned
    with pytest.raises(RuntimeError, match=f"exact_io_{code}"):
        await s.read_exact_bytes("key", max_bytes=3)
    assert body.closed == (0 if returned["Body"] is None else 1)


@pytest.mark.asyncio
async def test_read_failure_and_close_failure_redacted(backend):
    s = backend.storage
    await s.read_exact_bytes("absent", max_bytes=1)
    body = Body(b"x", failure=RuntimeError("proxy-secret"))
    def fail_close():
        body.closed += 1
        raise RuntimeError("close-secret")
    body.close = fail_close
    backend.clients[-1].get_object = lambda **kw: {"Body": body}
    with pytest.raises(RuntimeError, match="exact_io_backend") as exc:
        await s.read_exact_bytes("key", max_bytes=1)
    assert body.closed == 1 and exc.value.__context__ is None
    body.failure = None
    with pytest.raises(RuntimeError, match="exact_io_backend"):
        await s.read_exact_bytes("key", max_bytes=1)
    assert body.closed == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("mode,sse,kms", [("dual", "", ""), ("sigv4", "AES256", ""),
    ("sigv4", "aws:kms", "key")], ids=["dual-none", "v4-s3", "v4-kms"])
async def test_compatibility_new_path_modes(backend, monkeypatch, mode, sse, kms):
    backend.settings.s3_signature_mode = mode
    backend.settings.s3_sse = sse
    backend.settings.s3_sse_kms_key_id = kms
    monkeypatch.setenv("AWS_CA_BUNDLE", "/test/custom-ca.pem")
    s = StorageService()
    legacy_count = len(backend.clients)
    await s.begin_exact_put("key", b"", max_bytes=1, content_type="application/json").wait_local()
    assert len(backend.clients) == legacy_count + 1
    c = backend.clients[-1]
    assert c.meta.config.signature_version == ("s3" if mode == "dual" else "s3v4")
    c.meta.events.register_last.assert_called_once()
    kw = [kw for op, kw in backend.calls if op == "put"][-1]
    assert kw.get("ServerSideEncryption") == (sse or None)
    assert kw.get("SSEKMSKeyId") == (kms or None)
    await s.close_exact_io()
    await s.close_exact_io()
    assert c.closed == 1


@pytest.mark.asyncio
async def test_producer_cannot_preserve_untrusted_error_code(backend):
    from live_mem.core.exact_io import ExactStorageIOError
    backend.error = ExactStorageIOError("raw-proxy-secret")
    h = backend.storage.begin_exact_put("key", b"x", max_bytes=1, content_type="application/json")
    with pytest.raises(RuntimeError, match="^exact_io_backend$") as exc:
        await h.wait_local()
    assert exc.value.__context__ is None


@pytest.mark.asyncio
async def test_real_client_preserves_custom_ca_without_network(backend, monkeypatch):
    import boto3.session
    import live_mem.core.storage as mod
    monkeypatch.setenv("AWS_CA_BUNDLE", "/test/custom-ca.pem")
    monkeypatch.setattr(mod.boto3, "client", boto3.session.Session().client)
    client = backend.storage._owned_exact_client()
    assert client._endpoint.http_session._verify == "/test/custom-ca.pem"
    assert client.meta.config.signature_version == "s3"
    await backend.storage.close_exact_io()


@pytest.mark.asyncio
async def test_stream_limit_without_length(backend):
    s = backend.storage
    await s.read_exact_bytes("absent", max_bytes=1)
    b = Body(b"ab")
    backend.clients[-1].get_object = lambda **kw: {"Body": b}
    with pytest.raises(RuntimeError, match="exact_io_limit"):
        await s.read_exact_bytes("key", max_bytes=1)
    assert b.closed == 1


@pytest.mark.asyncio
async def test_invalid_chunk_and_unreadable_body_still_close(backend):
    s = backend.storage
    await s.read_exact_bytes("absent", max_bytes=1)
    for read in (lambda size: bytearray(b"x"), None):
        body = Body(b"x"); body.read = read
        backend.clients[-1].get_object = lambda **kw: {"Body": body}
        with pytest.raises(RuntimeError, match="exact_io_(chunk|body)"):
            await s.read_exact_bytes("key", max_bytes=1)
        assert body.closed == 1


# Search: no existing listing case covers a provider that URL-encodes listed keys,
# with or without echoing EncodingType, or directory markers left after a DELETE
# (#1827, QNAP). botocore decodes only an EncodingType it inserted itself, so
# an echoed response must be decoded here as well (review round 2, F2).
@pytest.mark.asyncio
async def test_listing_decodes_url_encoding_once_and_ignores_directory_markers(conditioned, caplog):
    caplog.set_level('INFO')
    key = 'space/_prepare/2026-11-04T21:51:30.964205Z.json'
    conditioned.objects[key] = b'{}'
    encoded = 'space/_prepare/2026-11-04T21%3A51%3A30.964205Z.json'
    for echoed in (False, True):
        page = {'IsTruncated': False, 'Contents': [{'Key': encoded, 'Size': 2}, {'Key': 'space/', 'Size': 0}]}
        if echoed:
            page['EncodingType'] = 'url'
        conditioned.pages = [page]
        listed = await conditioned.storage.list_exact_objects('space/', max_objects=10)
        assert [(row.key, row.size) for row in listed] == [(key, 2)], echoed
        assert conditioned.calls[-1][1]['EncodingType'] == 'url'
    assert 'storage_listing marker_ignored key=space/' in caplog.text
    # Decoded exactly once: a literal percent sequence in a key survives as sent by the provider.
    conditioned.pages = [{'IsTruncated': False, 'EncodingType': 'url', 'Contents': [{'Key': 'space/a%2525b', 'Size': 1}]}]
    assert [row.key for row in await conditioned.storage.list_exact_objects('space/', max_objects=10)] == ['space/a%25b']
    await conditioned.storage.close_exact_io()


# Review rounds 2 and 3, F3: a truncated page holding only markers must not end
# the inventory nor reach a caller as ``((), True)``: ``list_exact_page`` resumes
# from the last physical key itself (the catalog callers resume from rows[-1]).
@pytest.mark.asyncio
async def test_marker_only_truncated_page_advances_pagination(conditioned, caplog):
    caplog.set_level('INFO')
    from datetime import datetime, timezone
    when = datetime(2026, 1, 1, tzinfo=timezone.utc)
    real = {'Key': 'space/bank/activeContext.md', 'Size': 5, 'ETag': conditioned.etag, 'LastModified': when}
    marker = {'Key': 'space/bank/', 'Size': 0, 'ETag': conditioned.etag, 'LastModified': when}
    conditioned.pages = [{'IsTruncated': True, 'NextContinuationToken': 't1', 'Contents': [marker]},
                         {'IsTruncated': False, 'Contents': [real]}]
    listed = await conditioned.storage.list_exact_objects('space/', max_objects=10)
    assert [(row.key, row.size) for row in listed] == [('space/bank/activeContext.md', 5)]
    assert conditioned.calls[-1][1]['ContinuationToken'] == 't1'
    # list_exact_page: two marker-only truncated pages, then the real object on the third.
    conditioned.pages = [{'IsTruncated': True, 'Contents': [marker]},
                         {'IsTruncated': True, 'Contents': [{**marker, 'Key': 'space/live/'}]},
                         {'IsTruncated': False, 'Contents': [{**real, 'Key': 'space/live/n.md'}]}]
    rows, truncated = await conditioned.storage.list_exact_page('space/', start_after='', max_keys=1)
    assert [row.key for row in rows] == ['space/live/n.md'] and truncated is False
    assert [c[1].get('StartAfter') for c in conditioned.calls[-3:]] == [None, 'space/bank/', 'space/live/']
    # A marker-only final page ends the listing without rows.
    conditioned.pages = [{'IsTruncated': False, 'Contents': [marker]}]
    assert await conditioned.storage.list_exact_page('space/', start_after='', max_keys=5) == ((), False)
    # Markers never move the cursor backwards: an out-of-order marker is an inventory fault.
    conditioned.pages = [{'IsTruncated': False, 'Contents': [{**real, 'Key': 'space/z.md'}, marker]}]
    with pytest.raises(RuntimeError, match='exact_io_inventory'):
        await conditioned.storage.list_exact_page('space/', start_after='', max_keys=5)
    assert caplog.text.count('marker_ignored key=space/bank/') == 3
    await conditioned.storage.close_exact_io()


# Review round 3, F4: the local SQLite adapter takes no EncodingType; every
# inherited listing path must still work there, with ':' and literal '%' keys.
@pytest.mark.asyncio
async def test_sqlite_listings_take_no_encoding_and_keep_keys_verbatim(tmp_path):
    from types import SimpleNamespace
    from live_mem.core.storage import SQLiteStorageService
    storage = SQLiteStorageService(SimpleNamespace(sqlite_path=str(tmp_path / 'core.db'),
        sqlite_deployment_id='11111111-1111-4111-8111-111111111111', sqlite_create=True, sqlite_busy_timeout_ms=2000))
    keys = ['space/_prepare/2026-11-04T21:51:30.964205Z.json', 'space/bank/a%25b.md']
    try:
        for key in keys:
            await storage.begin_conditional_put(key, b'{}', max_bytes=10, content_type='application/json',
                                                if_none_match='*').wait_local()
        assert [row.key for row in await storage.list_exact_objects('space/', max_objects=10)] == keys
        rows, truncated = await storage.list_exact_page('space/', start_after='', max_keys=10)
        assert [row.key for row in rows] == keys and truncated is False
        assert [obj['Key'] for obj in await storage.list_objects('space/')] == keys
        assert await storage.list_prefixes('space/') == ['space/_prepare/', 'space/bank/']
    finally:
        await storage.close_exact_io()
        await storage.close_legacy_io()
