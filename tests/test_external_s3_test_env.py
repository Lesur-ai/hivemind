# -*- coding: utf-8 -*-
"""External S3 test-environment admission and disposable buckets (#823).

Existing-test search: `rg -n "head_bucket|create_bucket|delete_bucket|list_object_versions" tests`
finds only the opt-in MinIO IAM qualification (real server) and the
coordinated-maintenance fakes, which model object stores inside one bucket and
never bucket lifecycle. This module therefore carries a minimal bucket-level
fake: its additional oracle is ownership — destroy touches exactly the
receipt's bucket and nothing else.
"""

from __future__ import annotations

import json
import stat

import pytest
from botocore.exceptions import ClientError

from scripts import external_s3_test_env as tenv


def _error(code, operation):
    return ClientError({"Error": {"Code": code}}, operation)


class FakeBucketS3:
    """Buckets of versioned keys; records every call that changes state."""

    def __init__(self, buckets=None, versions_api=True):
        self.buckets = {name: dict(keys) for name, keys in (buckets or {}).items()}
        self.versions_api = versions_api
        self.mutations = []
        self.uploads = {}

    def head_bucket(self, Bucket):
        if Bucket not in self.buckets:
            raise _error("404", "HeadBucket")
        return {}

    def create_bucket(self, Bucket, **kwargs):
        if Bucket in self.buckets:
            raise _error("BucketAlreadyOwnedByYou", "CreateBucket")
        self.buckets[Bucket] = {}
        self.mutations.append(("create_bucket", Bucket, kwargs))

    def _bucket(self, Bucket, operation):
        if Bucket not in self.buckets:
            raise _error("NoSuchBucket", operation)
        return self.buckets[Bucket]

    def list_object_versions(self, Bucket, MaxKeys, KeyMarker=None, VersionIdMarker=None):
        if not self.versions_api:
            raise _error("NotImplemented", "ListObjectVersions")
        self._bucket(Bucket, "ListObjectVersions")
        rows = sorted((key, version) for key, versions in self.buckets[Bucket].items() for version in versions)
        start = 0 if KeyMarker is None else rows.index((KeyMarker, VersionIdMarker)) + 1
        page = rows[start:start + MaxKeys]
        result = {"Versions": [{"Key": k, "VersionId": v} for k, v in page],
                  "IsTruncated": start + MaxKeys < len(rows)}
        if result["IsTruncated"]:
            result["NextKeyMarker"], result["NextVersionIdMarker"] = page[-1]
        return result

    def list_objects_v2(self, Bucket, MaxKeys, ContinuationToken=None):
        keys = sorted(self._bucket(Bucket, "ListObjectsV2"))
        start = int(ContinuationToken or 0)
        result = {"Contents": [{"Key": k} for k in keys[start:start + MaxKeys]],
                  "IsTruncated": start + MaxKeys < len(keys)}
        if result["IsTruncated"]:
            result["NextContinuationToken"] = str(start + MaxKeys)
        return result

    def delete_object(self, Bucket, Key, VersionId=None):
        self.mutations.append(("delete_object", Bucket, Key, VersionId))
        versions = self.buckets[Bucket].get(Key, [])
        if VersionId is None:
            versions.clear()
        else:
            versions.remove(VersionId)
        if not versions:
            self.buckets[Bucket].pop(Key, None)

    def list_multipart_uploads(self, Bucket):
        return {"Uploads": [{"Key": k, "UploadId": u} for k, u in self.uploads.get(Bucket, [])]}

    def abort_multipart_upload(self, Bucket, Key, UploadId):
        self.mutations.append(("abort_multipart_upload", Bucket, Key, UploadId))
        self.uploads[Bucket].remove((Key, UploadId))

    def delete_bucket(self, Bucket):
        if Bucket not in self.buckets:
            raise _error("NoSuchBucket", "DeleteBucket")
        if self.buckets[Bucket] or self.uploads.get(Bucket):
            raise _error("BucketNotEmpty", "DeleteBucket")
        del self.buckets[Bucket]
        self.mutations.append(("delete_bucket", Bucket))


@pytest.fixture
def credentials(tmp_path):
    path = tmp_path / "s3-credentials"
    path.write_text("S3_ACCESS_KEY_ID=AKIDTEST\nS3_SECRET_ACCESS_KEY=never/printed+42\n")
    path.chmod(0o600)
    return path


@pytest.fixture
def environ(credentials):
    return {tenv.ENV_ENDPOINT: "https://s3.example.test", tenv.ENV_REGION: "eu-west-3",
            tenv.ENV_SIGNATURE_MODE: "sigv4", tenv.ENV_BUCKET_PREFIX: "hm-test-",
            tenv.ENV_CREDENTIALS_FILE: str(credentials)}


def test_admission_reports_not_run_or_refuses_when_absent():
    code, message = tenv.admit(required=False, environ={})
    assert code == tenv.EXIT_NOT_RUN and message.startswith("NOT RUN")
    code, message = tenv.admit(required=True, environ={})
    assert code == tenv.EXIT_REFUSED and "external-s3-test-env-missing" in message


def test_shared_bucket_mode_alone_is_not_a_partial_configuration(environ):
    """The #1467 shared-bucket keys must not make disposable-bucket tests fail."""
    shared = {**environ, "HIVEMIND_TEST_S3_BUCKET": "hivemind-ci-tests", "HIVEMIND_TEST_S3_PREFIX": "ci-1-1/"}
    shared.pop(tenv.ENV_BUCKET_PREFIX)
    code, message = tenv.admit(required=False, environ=shared)
    assert code == tenv.EXIT_NOT_RUN and message.startswith("NOT RUN")
    code, message = tenv.admit(required=True, environ=shared)
    assert code == tenv.EXIT_REFUSED and tenv.ENV_BUCKET_PREFIX in message


def test_admission_accepts_complete_configuration(environ):
    assert tenv.admit(required=True, environ=environ)[0] == 0


@pytest.mark.parametrize("mutate,expected", [
    (lambda e: e.pop(tenv.ENV_REGION), "partially configured"),
    (lambda e: e.update({tenv.ENV_BUCKET_PREFIX: "hm-test"}), "end with '-'"),
    (lambda e: e.update({tenv.ENV_BUCKET_PREFIX: "Hm-Test-"}), tenv.ENV_BUCKET_PREFIX),
    (lambda e: e.update({tenv.ENV_BUCKET_PREFIX: "a" * 36 + "-"}), tenv.ENV_BUCKET_PREFIX),
    (lambda e: e.update({tenv.ENV_SIGNATURE_MODE: "v2"}), "signature mode"),
    (lambda e: e.update({tenv.ENV_ENDPOINT: "s3.example.test"}), "S3 endpoint"),
])
def test_invalid_configuration_is_refused_even_when_optional(environ, mutate, expected):
    mutate(environ)
    code, message = tenv.admit(required=False, environ=environ)
    assert code == tenv.EXIT_REFUSED
    assert expected in message


def test_world_readable_credentials_are_refused(environ, credentials):
    credentials.chmod(0o644)
    code, message = tenv.admit(required=False, environ=environ)
    assert code == tenv.EXIT_REFUSED and "mode 0600" in message
    assert "never/printed" not in message


def test_create_writes_receipt_before_bucket_and_never_records_secrets(environ, tmp_path):
    env = tenv.load(environ)
    fake = FakeBucketS3()
    receipt_path = tmp_path / "receipt.json"
    receipt = tenv.create_bucket(env, receipt_path, client=fake, now=0, token="0123456789ab")

    assert receipt["bucket"] == "hm-test-19700101000000-0123456789ab"
    assert receipt["state"] == "created"
    assert fake.mutations == [("create_bucket", receipt["bucket"],
                               {"CreateBucketConfiguration": {"LocationConstraint": "eu-west-3"}})]
    assert stat.S_IMODE(receipt_path.stat().st_mode) == 0o600
    stored = receipt_path.read_text()
    assert json.loads(stored) == receipt
    assert "AKIDTEST" not in stored and "never/printed" not in stored


def test_create_records_intent_even_if_bucket_creation_fails(environ, tmp_path):
    """Never orphan: a crash or error after the receipt still names the bucket."""
    env = tenv.load(environ)
    fake = FakeBucketS3()
    fake.create_bucket = lambda **_: (_ for _ in ()).throw(_error("InternalError", "CreateBucket"))
    receipt_path = tmp_path / "receipt.json"
    with pytest.raises(ClientError):
        tenv.create_bucket(env, receipt_path, client=fake, now=0, token="0123456789ab")
    assert tenv.read_receipt(receipt_path)["state"] == "creating"


def test_interrupted_receipt_update_keeps_the_bucket_identity(environ, tmp_path, monkeypatch):
    """An update is never truncate-then-write: the old receipt survives a crash."""
    env = tenv.load(environ)
    receipt_path = tmp_path / "receipt.json"
    receipt = tenv.create_bucket(env, receipt_path, client=FakeBucketS3(), now=0, token="0123456789ab")

    real_fdopen = tenv.os.fdopen

    class _Interrupted:
        def __init__(self, handle):
            self._handle = handle

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._handle.close()

        def write(self, data):
            raise KeyboardInterrupt

    monkeypatch.setattr(tenv.os, "fdopen", lambda fd, *a, **k: _Interrupted(real_fdopen(fd, *a, **k)))
    with pytest.raises(KeyboardInterrupt):
        tenv._write_receipt(receipt_path, {**receipt, "state": "destroying"}, create=False)
    monkeypatch.undo()

    assert tenv.read_receipt(receipt_path) == receipt
    assert sorted(p.name for p in tmp_path.iterdir()) == ["receipt.json", "s3-credentials"]


def _render_env_cli(monkeypatch, environ, tmp_path, admin_key_file):
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    receipt_path = tmp_path / "receipt.json"
    tenv.create_bucket(tenv.load(environ), receipt_path, client=FakeBucketS3(), now=0, token="0123456789ab")
    output = tmp_path / "rendered.env"
    code = tenv.main(["render-env", "--receipt", str(receipt_path), "--output", str(output),
                      "--admin-key-file", str(admin_key_file)])
    return code, output


def test_render_env_creates_private_env_and_admin_key(environ, tmp_path, monkeypatch):
    admin_key = tmp_path / "admin-key"
    code, output = _render_env_cli(monkeypatch, environ, tmp_path, admin_key)
    assert code == 0
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert stat.S_IMODE(admin_key.stat().st_mode) == 0o600
    assert "S3_BUCKET_NAME=hm-test-19700101000000-0123456789ab" in output.read_text()


def test_render_env_failure_leaves_no_env_behind(environ, tmp_path, monkeypatch):
    """A failed render owns nothing, so it must not leave a credentials file."""
    admin_key = tmp_path / "admin-key"
    admin_key.write_text("pre-existing")
    code, output = _render_env_cli(monkeypatch, environ, tmp_path, admin_key)
    assert code == tenv.EXIT_REFUSED
    assert not output.exists()
    assert admin_key.read_text() == "pre-existing"


def test_create_refuses_to_adopt_an_existing_bucket(environ, tmp_path):
    env = tenv.load(environ)
    taken = "hm-test-19700101000000-0123456789ab"
    fake = FakeBucketS3({taken: {"someone-else": ["v1"]}})
    receipt_path = tmp_path / "receipt.json"
    with pytest.raises(tenv.ConfigurationError, match="already exists"):
        tenv.create_bucket(env, receipt_path, client=fake, now=0, token="0123456789ab")
    assert fake.mutations == []
    # The receipt says "not ours", so destroy must leave the foreign bucket intact.
    tenv.destroy_bucket(env, receipt_path, client=fake)
    assert fake.buckets[taken] == {"someone-else": ["v1"]}


def test_create_refuses_an_existing_receipt(environ, tmp_path):
    env = tenv.load(environ)
    receipt_path = tmp_path / "receipt.json"
    receipt_path.write_text("{}")
    with pytest.raises(FileExistsError):
        tenv.create_bucket(env, receipt_path, client=FakeBucketS3(), now=0, token="0123456789ab")


@pytest.mark.parametrize("versions_api", [True, False])
def test_destroy_removes_only_the_receipt_bucket(environ, tmp_path, versions_api):
    env = tenv.load(environ)
    neighbour = "hm-test-19700101000000-ffffffffffff"
    fake = FakeBucketS3({neighbour: {"keep": ["n1"]}, "production": {"_system/tokens.json": ["p1"]}},
                        versions_api=versions_api)
    receipt_path = tmp_path / "receipt.json"
    receipt = tenv.create_bucket(env, receipt_path, client=fake, now=0, token="0123456789ab")
    bucket = receipt["bucket"]
    fake.buckets[bucket] = {f"spaces/s/{i}.md": ["a", "b"] if versions_api else ["a"] for i in range(1205)}
    fake.uploads[bucket] = [("pending.bin", "u1")]

    result = tenv.destroy_bucket(env, receipt_path, client=fake)

    assert bucket not in fake.buckets
    assert fake.buckets[neighbour] == {"keep": ["n1"]}
    assert fake.buckets["production"] == {"_system/tokens.json": ["p1"]}
    assert {m[1] for m in fake.mutations if m[0] != "create_bucket"} == {bucket}
    assert result["state"] == "destroyed"
    assert result["deleted_objects"] == (2410 if versions_api else 1205)
    # Idempotent: a second destroy of an absent bucket is a no-op success.
    tenv.destroy_bucket(env, receipt_path, client=fake)


@pytest.mark.parametrize("tamper", [
    lambda r: r.update(bucket="production"),
    lambda r: r.update(bucket="hm-test-other"),
    lambda r: r.update(endpoint_url="https://other.example.test"),
])
def test_destroy_refuses_a_receipt_outside_the_test_environment(environ, tmp_path, tamper):
    env = tenv.load(environ)
    fake = FakeBucketS3({"production": {"_system/tokens.json": ["p1"]}, "hm-test-other": {"k": ["v"]}})
    receipt_path = tmp_path / "receipt.json"
    receipt = tenv.create_bucket(env, receipt_path, client=fake, now=0, token="0123456789ab")
    tamper(receipt)
    receipt_path.write_text(json.dumps(receipt))
    before = {name: dict(keys) for name, keys in fake.buckets.items()}

    with pytest.raises(tenv.ConfigurationError, match="does not belong"):
        tenv.destroy_bucket(env, receipt_path, client=fake)
    assert fake.buckets == before


def test_cli_check_exit_codes(monkeypatch, capsys, environ):
    for key in tenv.ENV_KEYS:
        monkeypatch.delenv(key, raising=False)
    assert tenv.main(["check"]) == tenv.EXIT_NOT_RUN
    assert tenv.main(["check", "--required"]) == tenv.EXIT_REFUSED
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    assert tenv.main(["check", "--required"]) == 0
    assert "never/printed" not in capsys.readouterr().out
