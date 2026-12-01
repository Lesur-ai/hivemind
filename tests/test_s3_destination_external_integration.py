"""Opt-in real M3 witnesses; never launch an S3 server or use production.

See docs/S3_DESTINATION_ADMISSION.md for the required HIVEMIND_TEST_S3_* input.
Explicit opt-in with missing configuration FAILS. Failed/uncertain targets are
kept with private run/attempt custody; only successful owned targets are cleaned.
"""
import asyncio
from contextlib import asynccontextmanager
from io import StringIO
import json
import logging
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit
from uuid import uuid4

from dotenv import dotenv_values
from botocore.exceptions import ClientError
import pytest

from live_mem.config import Settings
from live_mem.core.exact_io import ExactStorageIOError
from live_mem.core.s3_destination import CLAIM, FreshInstallError, prepare_destination
from live_mem.core.storage import StorageService

pytestmark = [pytest.mark.optional, pytest.mark.skipif(
    os.environ.get('HIVEMIND_TEST_S3_DESTINATION') != '1', reason='explicit external destination qualification only')]


async def _close_storage(storage):
    # Former live_mem.core.auth_fresh_publish._close_storage (#1731): always drain both I/O lanes.
    async def close():
        try:
            await storage.close_exact_io()
        finally:
            await storage.close_legacy_io()
    task = asyncio.create_task(close())
    cancelled = False
    while not task.done():
        try:
            await asyncio.shield(task)
        except asyncio.CancelledError:
            cancelled = True
    task.result()
    if cancelled:
        raise asyncio.CancelledError


def private_json(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600), 'w') as stream:
        json.dump(data, stream, sort_keys=True)
        stream.flush()
        os.fsync(stream.fileno())
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)


class ExternalRun:
    def __repr__(self):
        return '<private owned external test run>'

    def __init__(self):
        names = ('ENDPOINT_URL', 'REGION', 'SIGNATURE_MODE', 'BUCKET_PREFIX', 'CREDENTIALS_FILE', 'RECEIPT_DIRECTORY')
        values = {name: os.environ.get('HIVEMIND_TEST_S3_' + name, '') for name in names}
        if not all(values.values()):
            raise ValueError('external_test_configuration_missing')
        endpoint = urlsplit(values['ENDPOINT_URL'])
        if (endpoint.scheme not in ('http', 'https') or not endpoint.hostname
                or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment
                or endpoint.path not in ('', '/') or values['SIGNATURE_MODE'] not in ('sigv4', 'dual')
                or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,29}-', values['BUCKET_PREFIX'])):
            raise ValueError('external_test_configuration_invalid')
        path = Path(values['CREDENTIALS_FILE'])
        if not path.is_absolute() or any(p.is_symlink() for p in (path, *path.parents)):
            raise ValueError('external_test_credentials_private')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
        try:
            observed = os.fstat(fd)
            if (not stat.S_ISREG(observed.st_mode) or stat.S_IMODE(observed.st_mode) != 0o600
                    or observed.st_uid != os.getuid() or observed.st_nlink != 1 or observed.st_size > 8192):
                raise ValueError('external_test_credentials_private')
            secrets = dotenv_values(stream=StringIO(os.read(fd, 8193).decode('utf8')))
        finally:
            os.close(fd)
        if not secrets.get('S3_ACCESS_KEY_ID') or not secrets.get('S3_SECRET_ACCESS_KEY'):
            raise ValueError('external_test_credentials_missing')
        parent = Path(values['RECEIPT_DIRECTORY'])
        if (not parent.is_absolute() or any(p.is_symlink() for p in (parent, *parent.parents))
                or not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(parent)) or '..' in parent.parts):
            raise ValueError('external_test_receipt_directory')
        observed = parent.stat()
        if (not stat.S_ISDIR(observed.st_mode) or stat.S_IMODE(observed.st_mode) != 0o700
                or observed.st_uid != os.getuid()):
            raise ValueError('external_test_receipt_directory')
        self.run, self.prefix = str(uuid4()), values['BUCKET_PREFIX']
        self.attempt = os.environ.get('GITHUB_RUN_ATTEMPT', '1')
        if not re.fullmatch(r'[1-9][0-9]{0,5}', self.attempt):
            raise ValueError('external_test_attempt')
        self.path = parent / self.run
        self.path.mkdir(mode=0o700)
        self.settings = Settings.model_construct().model_copy(update=dict(
            s3_endpoint_url=values['ENDPOINT_URL'], s3_region_name=values['REGION'],
            s3_signature_mode=values['SIGNATURE_MODE'], s3_access_key_id=secrets['S3_ACCESS_KEY_ID'],
            s3_secret_access_key=secrets['S3_SECRET_ACCESS_KEY'], proxy_url='', s3_sse='', s3_sse_kms_key_id=''))
        private_json(self.path / 'run.json', dict(version=1, kind='external-s3-destination-test',
            run=self.run, attempt=self.attempt, prefix=self.prefix, endpoint=values['ENDPOINT_URL']))

    def intent(self, storage, purpose):
        operation = str(uuid4())
        data = dict(run=self.run, attempt=self.attempt, operation=operation,
                    bucket=storage.bucket, purpose=purpose)
        private_json(self.path / (operation + '.json'), data)
        return operation, json.dumps(data, sort_keys=True).encode()

    async def cleanup(self, storage, operations, extra=()):
        """Dedicated owned bucket only; validate the complete version list first."""
        allowed = {CLAIM, '_system/tokens.json', *extra}
        prefixes = tuple(f'_system/{kind}/{op}/' for op in operations for kind in ('auth-fresh', 'auth-journal'))
        def remove():
            client = storage._owned_exact_client(metadata=True)
            versions = []
            for index, page in enumerate(client.get_paginator('list_object_versions').paginate(Bucket=storage.bucket)):
                if index >= 100:
                    raise ValueError('external_test_cleanup_bound')
                for row in page.get('Versions', []) + page.get('DeleteMarkers', []):
                    key, version = row.get('Key'), row.get('VersionId')
                    if (not isinstance(key, str) or (key not in allowed and not key.startswith(prefixes))
                            or not isinstance(version, str) or not version or len(versions) >= 10000):
                        raise ValueError('external_test_cleanup_foreign')
                    versions.append((key, version))
            for key, version in versions:
                client.delete_object(Bucket=storage.bucket, Key=key, VersionId=version)
            client.delete_bucket(Bucket=storage.bucket)
            try:
                client.head_bucket(Bucket=storage.bucket)
            except ClientError as error:
                if error.response.get('ResponseMetadata', {}).get('HTTPStatusCode') != 404:
                    raise
            else:
                raise ValueError('external_test_cleanup_readback')
        await storage._wait_exact_read(storage._submit_exact(remove))

    @asynccontextmanager
    async def target(self, label):
        allocation = str(uuid4())
        bucket = self.prefix + allocation.replace('-', '')
        private_json(self.path / (label + '.json'), dict(run=self.run, attempt=self.attempt,
            allocation_id=allocation, bucket=bucket, phase='before-create'))
        storage = StorageService(self.settings.model_copy(update=dict(s3_bucket_name=bucket)))
        operations, extra = set(), set()
        try:
            await storage.allocate_portable_bucket(allocation, region=self.settings.s3_region_name, prefix=self.prefix)
            yield storage, operations, extra
            await self.cleanup(storage, operations, extra)
            private_json(self.path / (label + '-cleaned.json'), dict(run=self.run, bucket=bucket, cleaned=True))
        finally:
            # On any failure, no destructive cleanup is attempted. The receipt
            # remains available for an operator to settle the exact target.
            await _close_storage(storage)


@pytest.mark.asyncio
async def test_external_destination_full_contract(monkeypatch):
    previous_logging = logging.root.manager.disable
    logging.disable(logging.CRITICAL)
    try:
        run = ExternalRun()
        # Real concurrent fixed-key claim: exactly one winner and no Root.
        async with run.target('claim-race') as (storage, operations, extra):
            intents = [run.intent(storage, 'concurrent-claim') for _ in range(2)]
            operations.update(op for op, _ in intents)
            listing = storage.list_exact_objects
            arrived, both = 0, asyncio.Event()
            async def initial_inventory(*args, **kwargs):
                nonlocal arrived
                rows = await listing(*args, **kwargs)
                if arrived < 2:
                    assert rows == ()
                    arrived += 1
                    if arrived == 2:
                        both.set()
                    await both.wait()
                return rows
            with monkeypatch.context() as patched:
                patched.setattr(storage, 'list_exact_objects', initial_inventory)
                results = await asyncio.gather(*(prepare_destination(storage, operation_id=op, intent=intent,
                    region=run.settings.s3_region_name) for op, intent in intents), return_exceptions=True)
            assert sum(isinstance(result, tuple) for result in results) == 1
            assert sum(type(result) is ExactStorageIOError and str(result) == 'exact_io_condition_failed'
                       for result in results) == 1
            assert await storage.read_exact_bytes('_system/tokens.json', max_bytes=1) is None
        # Existing objects never become "empty" and are never reset.
        async with run.target('populated') as (storage, operations, extra):
            extra.add('owned-populated-marker')
            await storage.begin_conditional_put('owned-populated-marker', b'keep', max_bytes=4,
                content_type='application/json', if_none_match='*').wait_local()
            operation, intent = run.intent(storage, 'populated')
            operations.add(operation)
            with pytest.raises(FreshInstallError, match='s3_destination_not_empty'):
                await prepare_destination(storage, operation_id=operation, intent=intent, region=run.settings.s3_region_name)
            assert await storage.read_exact_bytes('owned-populated-marker', max_bytes=4) == b'keep'
            assert await storage.read_exact_bytes(CLAIM, max_bytes=4096) is None
        # Deterministic interruption after a real claim; no claim expiry/takeover.
        async with run.target('interrupted') as (storage, operations, extra):
            import live_mem.core.s3_destination as module
            async def interrupt(*args, **kwargs):
                raise asyncio.CancelledError
            operation, intent = run.intent(storage, 'interrupted')
            operations.add(operation)
            with monkeypatch.context() as patched:
                patched.setattr(module, 'probe_destination_conditions', interrupt)
                with pytest.raises(asyncio.CancelledError):
                    await prepare_destination(storage, operation_id=operation, intent=intent, region=run.settings.s3_region_name)
            assert await storage.read_exact_bytes(CLAIM, max_bytes=4096) is not None
            contender, intent = run.intent(storage, 'after-interruption')
            operations.add(contender)
            with pytest.raises(FreshInstallError, match='s3_destination_not_empty'):
                await prepare_destination(storage, operation_id=contender, intent=intent, region=run.settings.s3_region_name)
            assert await storage.read_exact_bytes('_system/tokens.json', max_bytes=1) is None
        private_json(run.path / 'complete.json', dict(run=run.run, attempt=run.attempt, result='PASS'))
    except BaseException as error:
        if isinstance(error, (KeyboardInterrupt, SystemExit)):
            raise
        # Never put raw config/SDK exceptions or fixture secrets in pytest output.
        code = str(error) if type(error) in (FreshInstallError, ExactStorageIOError) else 'external_test_refused'
        if type(error) is ValueError and str(error) in {'external_test_configuration_missing', 'external_test_configuration_invalid', 'external_test_credentials_private', 'external_test_credentials_missing', 'external_test_receipt_directory', 'external_test_attempt'}:
            code = str(error)
        pytest.fail(code + '; retain the private run receipts and targets', pytrace=False)
    finally:
        logging.disable(previous_logging)
