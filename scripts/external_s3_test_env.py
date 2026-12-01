#!/usr/bin/env python3
"""Admission and disposable buckets for the external S3 test environment (#823).

Hivemind bundles no S3 server. Real-storage tests, the release smoke and the
provider certification use an operator-authorized external S3 service named by:

    HIVEMIND_TEST_S3_ENDPOINT_URL     https origin of the test service
    HIVEMIND_TEST_S3_REGION           provider region
    HIVEMIND_TEST_S3_SIGNATURE_MODE   sigv4 | dual
    HIVEMIND_TEST_S3_BUCKET_PREFIX    dedicated bucket-name prefix, e.g. hm-test-
    HIVEMIND_TEST_S3_CREDENTIALS_FILE 0600 file: S3_ACCESS_KEY_ID= / S3_SECRET_ACCESS_KEY=

One Hivemind instance owns a whole bucket (Core and Graph keep ``_system/`` at
the bucket root), so every whole-stack run gets its own disposable bucket:

* ``create`` writes a 0600 receipt first, proves the random name is absent,
  then creates the bucket. A crash after creation still leaves a receipt.
* ``destroy`` removes only the bucket recorded in that receipt, after checking
  it still matches the configured prefix and endpoint. It never lists or
  touches any other bucket.

``check`` exits 0 when configured, 3 (``NOT RUN``) when absent for an optional
run, and 2 when ``--required`` and absent or when the configuration is invalid.
Credentials are never printed or written to receipts.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

try:
    from scripts import configure_dev_env as _dev_env
except ImportError:  # Executed as scripts/external_s3_test_env.py.
    import configure_dev_env as _dev_env

ConfigurationError = _dev_env.ConfigurationError

ENV_ENDPOINT = "HIVEMIND_TEST_S3_ENDPOINT_URL"
ENV_REGION = "HIVEMIND_TEST_S3_REGION"
ENV_SIGNATURE_MODE = "HIVEMIND_TEST_S3_SIGNATURE_MODE"
ENV_BUCKET_PREFIX = "HIVEMIND_TEST_S3_BUCKET_PREFIX"
ENV_CREDENTIALS_FILE = "HIVEMIND_TEST_S3_CREDENTIALS_FILE"
ENV_KEYS = (ENV_ENDPOINT, ENV_REGION, ENV_SIGNATURE_MODE, ENV_BUCKET_PREFIX, ENV_CREDENTIALS_FILE)

EXIT_REFUSED = 2
EXIT_NOT_RUN = 3
RECEIPT_VERSION = 1
# prefix + 14-digit UTC timestamp + "-" + 12 hex must fit the 63-char bucket limit.
_PREFIX_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,34}-$")
_SUFFIX_RE = r"[0-9]{14}-[0-9a-f]{12}"


@dataclass(frozen=True)
class TestEnvironment:
    endpoint_url: str
    region: str
    signature_mode: str
    bucket_prefix: str
    credentials_file: Path

    def target(self, bucket: str) -> "_dev_env.S3Target":
        """S3 settings for one disposable bucket (reads the credentials file)."""
        return _dev_env.s3_target(endpoint_url=self.endpoint_url, bucket=bucket, region=self.region,
                                  signature_mode=self.signature_mode,
                                  credentials_file=self.credentials_file)

    def owns_bucket_name(self, bucket: str) -> bool:
        return re.fullmatch(re.escape(self.bucket_prefix) + _SUFFIX_RE, bucket or "") is not None


def load(environ: Mapping[str, str] | None = None) -> TestEnvironment | None:
    """Return the configured environment, ``None`` if absent; refuse partial input."""
    environ = os.environ if environ is None else environ
    values = {key: (environ.get(key) or "").strip() for key in ENV_KEYS}
    # The bucket prefix alone selects this disposable-bucket mode. The shared
    # bucket mode (HIVEMIND_TEST_S3_BUCKET + _PREFIX, nightly CI #1467) reuses
    # the endpoint, region, signature and credentials keys, so those alone
    # are not a partial configuration of this mode.
    if not values[ENV_BUCKET_PREFIX]:
        return None
    present = [key for key, value in values.items() if value]
    if len(present) != len(ENV_KEYS):
        missing = ", ".join(key for key in ENV_KEYS if not values[key])
        raise ConfigurationError(f"external S3 test environment is partially configured; missing {missing}")
    prefix = values[ENV_BUCKET_PREFIX]
    if not _PREFIX_RE.fullmatch(prefix):
        raise ConfigurationError(
            f"{ENV_BUCKET_PREFIX} must be 3-36 lowercase letters, digits or '-' and end with '-'")
    credentials_file = Path(values[ENV_CREDENTIALS_FILE])
    _dev_env.read_s3_credentials(credentials_file)  # Validate now; never keep the secret here.
    return TestEnvironment(
        endpoint_url=_dev_env.validate_endpoint(values[ENV_ENDPOINT]),
        region=_dev_env.validate_region(values[ENV_REGION]),
        signature_mode=_dev_env.validate_signature_mode(values[ENV_SIGNATURE_MODE]),
        bucket_prefix=prefix,
        credentials_file=credentials_file,
    )


def admit(*, required: bool, environ: Mapping[str, str] | None = None) -> tuple[int, str]:
    """Return (exit code, message) for a caller deciding whether real S3 runs."""
    try:
        env = load(environ)
    except ConfigurationError as exc:
        return EXIT_REFUSED, f"external-s3-test-env-invalid: {exc}"
    if env is None:
        hint = f"set {', '.join(ENV_KEYS)} (see docs/testing/external-s3.md)"
        if required:
            return EXIT_REFUSED, f"external-s3-test-env-missing: required real-S3 evidence cannot run; {hint}"
        return EXIT_NOT_RUN, f"NOT RUN: no external S3 test environment configured; {hint}"
    return 0, f"external S3 test environment configured: {env.endpoint_url} prefix {env.bucket_prefix}"


def s3_client(env: TestEnvironment):
    """SigV4, path-style client for bucket administration in the test service."""
    import boto3
    from botocore.config import Config

    access_key_id, secret_access_key = _dev_env.read_s3_credentials(env.credentials_file)
    return boto3.client(
        "s3", endpoint_url=env.endpoint_url, region_name=env.region,
        aws_access_key_id=access_key_id, aws_secret_access_key=secret_access_key,
        config=Config(signature_version="s3v4", s3={"addressing_style": "path"},
                      retries={"max_attempts": 3, "mode": "standard"}),
    )


def _error_code(exc) -> str:
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code", ""))


def _write_receipt(path: Path, receipt: dict, *, create: bool) -> None:
    data = (json.dumps(receipt, sort_keys=True, indent=2) + "\n").encode()
    path = Path(path)
    if create:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        target = path
    else:
        # The receipt is the only record of a live bucket: an update never
        # truncates it. The new state is made durable beside it and swapped in
        # atomically, so an interruption leaves the old or the new receipt.
        if not path.is_file():
            raise ConfigurationError(f"bucket receipt is missing: {path}")
        target = path.with_name(f".{path.name}.{secrets.token_hex(4)}.tmp")
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if target != path:
            os.replace(target, path)
    except BaseException:
        if target != path:
            target.unlink(missing_ok=True)
        raise
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def read_receipt(path: Path) -> dict:
    try:
        receipt = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise ConfigurationError(f"bucket receipt is unreadable: {path}") from None
    if not isinstance(receipt, dict) or receipt.get("version") != RECEIPT_VERSION:
        raise ConfigurationError("bucket receipt has an unsupported format")
    return receipt


def create_bucket(env: TestEnvironment, receipt_path: Path, *, client=None,
                  now: float | None = None, token: str | None = None) -> dict:
    """Create one disposable bucket; the receipt exists before the bucket does."""
    stamp = time.strftime("%Y%m%d%H%M%S", time.gmtime(time.time() if now is None else now))
    token = token or secrets.token_hex(6)
    bucket = f"{env.bucket_prefix}{stamp}-{token}"
    if not env.owns_bucket_name(bucket):
        raise ConfigurationError("generated bucket name does not match the configured prefix")
    receipt = {"version": RECEIPT_VERSION, "bucket": bucket, "endpoint_url": env.endpoint_url,
               "region": env.region, "created_at": stamp, "state": "creating"}
    _write_receipt(receipt_path, receipt, create=True)
    client = client or s3_client(env)
    from botocore.exceptions import ClientError

    try:
        client.head_bucket(Bucket=bucket)
    except ClientError as exc:
        if _error_code(exc) not in {"404", "NoSuchBucket", "NotFound"}:
            raise
    else:
        # Someone else holds this random name: never adopt a bucket we did not create.
        receipt["state"] = "refused-existing"
        _write_receipt(receipt_path, receipt, create=False)
        raise ConfigurationError(f"disposable bucket name already exists: {bucket}")
    kwargs = {"Bucket": bucket}
    if env.region != "us-east-1":
        kwargs["CreateBucketConfiguration"] = {"LocationConstraint": env.region}
    client.create_bucket(**kwargs)
    receipt["state"] = "created"
    _write_receipt(receipt_path, receipt, create=False)
    return receipt


def _delete_contents(client, bucket: str) -> int:
    """Delete every object version and pending upload of a task-owned bucket."""
    from botocore.exceptions import ClientError

    # Each pass re-lists from the start: continuation markers are not portable
    # across providers once the listed keys have been deleted.
    deleted = 0
    try:
        while True:
            page = client.list_object_versions(Bucket=bucket, MaxKeys=1000)
            rows = page.get("Versions", []) + page.get("DeleteMarkers", [])
            if not rows:
                break
            for row in rows:
                client.delete_object(Bucket=bucket, Key=row["Key"], VersionId=row["VersionId"])
                deleted += 1
    except ClientError as exc:
        if _error_code(exc) not in {"NotImplemented", "501"}:
            raise
        # Providers without the versions API: plain listing covers an unversioned bucket.
        while True:
            rows = client.list_objects_v2(Bucket=bucket, MaxKeys=1000).get("Contents", [])
            if not rows:
                break
            for row in rows:
                client.delete_object(Bucket=bucket, Key=row["Key"])
                deleted += 1
    try:
        uploads = client.list_multipart_uploads(Bucket=bucket).get("Uploads", [])
    except ClientError as exc:
        if _error_code(exc) not in {"NotImplemented", "501"}:
            raise
        uploads = []
    for upload in uploads:
        client.abort_multipart_upload(Bucket=bucket, Key=upload["Key"], UploadId=upload["UploadId"])
    return deleted


def destroy_bucket(env: TestEnvironment, receipt_path: Path, *, client=None) -> dict:
    """Delete exactly the receipt's bucket; idempotent once it is absent."""
    receipt = read_receipt(receipt_path)
    bucket = receipt.get("bucket", "")
    if receipt.get("endpoint_url") != env.endpoint_url or not env.owns_bucket_name(bucket):
        raise ConfigurationError("bucket receipt does not belong to the configured test environment")
    if receipt.get("state") == "refused-existing":
        return receipt  # Never created by this run: nothing of ours to remove.
    client = client or s3_client(env)
    from botocore.exceptions import ClientError

    try:
        receipt["deleted_objects"] = _delete_contents(client, bucket)
        client.delete_bucket(Bucket=bucket)
    except ClientError as exc:
        if _error_code(exc) not in {"404", "NoSuchBucket"}:
            raise
    receipt["state"] = "destroyed"
    _write_receipt(receipt_path, receipt, create=False)
    return receipt


def _require(environ=None) -> TestEnvironment:
    code, message = admit(required=True, environ=environ)
    if code:
        raise ConfigurationError(message)
    return load(environ)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="report whether real-S3 evidence can run")
    check.add_argument("--required", action="store_true", help="fail instead of reporting NOT RUN")
    create = commands.add_parser("create", help="create one disposable bucket")
    create.add_argument("--receipt", type=Path, required=True)
    render = commands.add_parser("render-env", help="write a 0600 .env for the receipt's bucket")
    render.add_argument("--receipt", type=Path, required=True)
    render.add_argument("--output", type=Path, required=True)
    render.add_argument("--template", type=Path, default=_dev_env.DEFAULT_TEMPLATE)
    render.add_argument("--admin-key-file", type=Path, required=True,
                        help="0600 file receiving ADMIN_BOOTSTRAP_KEY for the caller")
    destroy = commands.add_parser("destroy", help="delete the receipt's bucket only")
    destroy.add_argument("--receipt", type=Path, required=True)
    args = parser.parse_args(argv)

    if args.command == "check":
        code, message = admit(required=args.required)
        print(message, file=sys.stderr if code else sys.stdout)
        return code
    try:
        env = _require()
        if args.command == "create":
            receipt = create_bucket(env, args.receipt)
            print(f"created disposable bucket {receipt['bucket']}")
        elif args.command == "render-env":
            receipt = read_receipt(args.receipt)
            if receipt.get("state") != "created" or not env.owns_bucket_name(receipt.get("bucket", "")):
                raise ConfigurationError("receipt does not record a created disposable bucket")
            output = args.output.resolve()
            values = _dev_env.create_dev_env(args.template.resolve(), output,
                                             env.target(receipt["bucket"]))
            # A non-zero exit means the caller owns no .env: remove the one
            # created here rather than leave credentials it will not clean up.
            try:
                fd = os.open(args.admin_key_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(values["ADMIN_BOOTSTRAP_KEY"])
            except BaseException:
                output.unlink(missing_ok=True)
                raise
            print(f"wrote {args.output} for disposable bucket {receipt['bucket']}")
        else:
            receipt = destroy_bucket(env, args.receipt)
            print(f"destroyed disposable bucket {receipt['bucket']} "
                  f"({receipt.get('deleted_objects', 0)} object versions)")
    except FileExistsError as exc:
        print(f"refusing to overwrite existing file: {exc.filename}", file=sys.stderr)
        return EXIT_REFUSED
    except ConfigurationError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_REFUSED
    except Exception as exc:  # Provider errors: name the class, never echo request data.
        print(f"external S3 test operation failed: {type(exc).__name__} {_error_code(exc)}".rstrip(),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
