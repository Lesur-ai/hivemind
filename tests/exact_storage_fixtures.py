"""Shared exact-I/O test transport independent of the legacy authority journal."""
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from live_mem.core.storage import StorageService

U = "00000000-0000-4000-8000-000000000001"
V = "00000000-0000-4000-8000-000000000002"

class Body:
    def __init__(self, data, *, failure=None):
        self.data = data
        self.failure = failure
        self.closed = 0
        self.amounts = []

    def read(self, amount=None):
        # Ordinary Mesh reads use StreamingBody.read() as well as exact I/O's
        # bounded read(n); preserve the same consumptive behavior for both.
        if amount is None:
            amount = len(self.data)
        self.amounts.append(amount)
        if self.failure:
            raise self.failure
        part, self.data = self.data[:amount], self.data[amount:]
        return part

    def close(self):
        self.closed += 1


@pytest.fixture
def backend(monkeypatch):
    import live_mem.core.storage as mod
    state = SimpleNamespace(objects={}, calls=[], bodies=[], clients=[],
                            entered=threading.Event(), release=threading.Event(),
                            delay_get=False, delay_put=False, error=None)
    settings = SimpleNamespace(storage_backend="s3", s3_bucket_name="test", s3_endpoint_url="https://test.invalid",
        s3_signature_mode="dual", s3_sse="aws:kms", s3_sse_kms_key_id="test-kms",
        proxy_url="http://user:secret@proxy.invalid:3128", s3_region_name="test",
        s3_access_key_id="access", s3_secret_access_key="secret")
    monkeypatch.setattr(mod, "get_settings", lambda: settings)
    def client(*args, **kwargs):
        c = SimpleNamespace(meta=SimpleNamespace(config=kwargs["config"], events=Mock()), closed=0)
        def get(**kw):
            state.calls.append(("get", kw))
            if state.delay_get:
                state.entered.set(); state.release.wait(5)
            if state.error:
                raise state.error
            if kw["Key"] not in state.objects:
                from botocore.exceptions import ClientError
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
            b = Body(state.objects[kw["Key"]]); state.bodies.append(b)
            return {"Body": b, "ContentLength": len(b.data)}
        def put(**kw):
            state.calls.append(("put", kw))
            if state.delay_put:
                state.entered.set(); state.release.wait(5)
            if state.error:
                raise state.error
            state.objects[kw["Key"]] = kw["Body"]
            return {"unsafe": "must-not-escape"}
        def close():
            c.closed += 1
        c.get_object, c.put_object, c.close = get, put, close
        state.clients.append(c)
        return c
    monkeypatch.setattr(mod.boto3, "client", client)
    state.storage = StorageService()
    state.settings = settings
    try:
        yield state
    finally:
        state.release.set()


@pytest.fixture
def conditioned(backend, monkeypatch, request):
    import live_mem.core.storage as mod
    original = mod.boto3.client
    if getattr(request, "param", None) == "sigv4":
        backend.settings.s3_signature_mode = "sigv4"
        backend.storage = mod.StorageService()
    backend.etag = '"first"'
    backend.etag_sequence = 0
    backend.apply_lock = threading.Lock()
    backend.pages = [{"IsTruncated": False}]
    backend.root_delay, backend.root_fault, backend.root_delay_once = False, 0, False
    # (key, ETag) -> bytes served with it: an S3 ETag changes with content, so a
    # direct test mutation of ``objects`` is never answered 304 (#1704).
    backend.served = {}
    def create(*args, **kwargs):
        client = original(*args, **kwargs)
        get, put = client.get_object, client.put_object
        def observed(**kw):
            if backend.delay_get:
                backend.entered.set(); backend.release.wait(5)
            with backend.apply_lock:
                condition = kw.get("IfNoneMatch")
                if (condition is not None and backend.error is None and condition == backend.etag and kw["Key"] in backend.objects
                        and backend.served.get((kw["Key"], condition)) == backend.objects[kw["Key"]]):
                    backend.calls.append(("get", kw))
                    from botocore.exceptions import ClientError
                    raise ClientError({"Error": {"Code": "304", "Message": "Not Modified"},
                                       "ResponseMetadata": {"HTTPStatusCode": 304}}, "GetObject")
                response = get(**kw)
                response["ETag"] = backend.etag
                backend.served[(kw["Key"], backend.etag)] = backend.objects[kw["Key"]]
                return response
        def conditional(**kw):
            if kw['Key'] == '_system/tokens.json' and backend.root_fault:
                backend.root_fault -= 1
                raise TimeoutError('http://user:secret@proxy.invalid')
            if backend.delay_put or (backend.root_delay and kw['Key'] == '_system/tokens.json'):
                if backend.root_delay_once:
                    backend.root_delay = False
                backend.entered.set(); backend.release.wait(5)
            # Qualified fake evaluates AND applies under the SAME application lock.
            with backend.apply_lock:
                if "IfMatch" in kw and kw["IfMatch"] != backend.etag:
                    from botocore.exceptions import ClientError
                    raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
                if kw.get("IfNoneMatch") == "*" and kw["Key"] in backend.objects:
                    from botocore.exceptions import ClientError
                    raise ClientError({"Error": {"Code": "PreconditionFailed"}}, "PutObject")
                result = put(**kw)
                if kw["Key"] in {"root", "_system/tokens.json"}:
                    backend.etag_sequence += 1
                    backend.etag = f'"revision-{backend.etag_sequence}"'
                return result
        def listing(**kw):
            backend.calls.append(("list", kw))
            if backend.pages is None:
                from datetime import datetime, timezone
                entries = [{"Key": k, "Size": len(v), "ETag": backend.etag,
                            "LastModified": datetime(2026, 1, 1, tzinfo=timezone.utc)} for k, v in sorted(backend.objects.items())
                           if k.startswith(kw["Prefix"])]
                start = (int(kw['ContinuationToken']) if kw.get('ContinuationToken') else
                         sum(row['Key'] <= kw.get('StartAfter','') for row in entries))
                end = start + kw["MaxKeys"]
                page = {"IsTruncated": end < len(entries), "Contents": entries[start:end]}
                if page["IsTruncated"]:
                    page["NextContinuationToken"] = str(end)
                return page
            return backend.pages.pop(0)
        client.get_object, client.put_object = observed, conditional
        client.list_objects_v2 = listing
        return client
    monkeypatch.setattr(mod.boto3, "client", create)
    return backend
