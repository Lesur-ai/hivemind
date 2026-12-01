"""Standard-S3 preparation of an operator-controlled empty destination.

This is capability admission, never a certificate of producer exclusion. Claims
and interrupted staging are deliberately permanent until operator recovery.
"""
import os
from pathlib import Path
from hashlib import sha256
from uuid import UUID
from urllib.parse import urlsplit
import re

from botocore.exceptions import ClientError

from .exact_io import ExactStorageIOError
from .canonical_json import encode

BOUND = 32 * 1024 * 1024


class FreshInstallError(ValueError):
    """Stable private-operation refusal; never include input/SDK diagnostics."""


async def _create(storage, key, data):
    """One immutable submission, no retry; readback settles the exact postimage."""
    handle = storage.begin_conditional_put(key, data, max_bytes=BOUND,
                                          content_type='application/json', if_none_match='*')
    await handle.wait_local()
    if await storage.read_exact_bytes(key, max_bytes=BOUND) != data:
        raise FreshInstallError('fresh_install_readback')


async def _backend_admission(storage, prefix):
    """Fail before store publication on providers that do not apply Hivemind's writes exactly."""
    if await storage.list_exact_objects('', max_objects=100):
        raise FreshInstallError('fresh_install_bucket_not_empty')
    return await _put_condition_witness(storage, prefix)


async def _put_condition_witness(storage, prefix):
    key = prefix + 'conditional.json'
    first, second = encode(dict(generation=1)), encode(dict(generation=2))
    # #1827: the conditional calls Hivemind sends must succeed and read back exactly;
    # no step requires the provider to refuse a duplicate or stale write.
    await _create(storage, key, first)
    before = await storage.read_exact_observation(key, max_bytes=BOUND)
    if before is None or before.content != first:
        raise FreshInstallError('fresh_install_readback')
    handle = storage.begin_conditional_put(key, second, max_bytes=BOUND,
        content_type='application/json', if_match=before.etag)
    await handle.wait_local()
    after = await storage.read_exact_observation(key, max_bytes=BOUND)
    if after is None or after.content != second or after.etag == before.etag:
        raise FreshInstallError('fresh_install_replace_conditions')
    return {key: second}


async def observe_stale_condition(storage, owned):
    """Whether the provider refuses a stale ``If-Match`` on the owned witness key (#1827).

    Admission never requires that refusal; the installer only reports it, so an
    operator running on a provider that applies stale writes (QNAP Qobjects)
    gets a non-blocking warning. An applied write updates ``owned`` so the
    caller's exact inventory and readback checks stay true.
    """
    key = next(k for k in owned if k.endswith('/conditional.json'))
    third = encode(dict(generation=3))
    handle = storage.begin_conditional_put(key, third, max_bytes=BOUND,
        content_type='application/json', if_match='"stale-witness-never-current"')
    try:
        await handle.wait_local()
    except ExactStorageIOError as error:
        if str(error) == 'exact_io_condition_failed':
            return True
        raise
    after = await storage.read_exact_observation(key, max_bytes=BOUND)
    if after is None or after.content not in (owned[key], third):
        raise FreshInstallError('fresh_install_readback')
    if after.content == owned[key]:
        return True  # acknowledged but not applied: nothing stale survived
    owned[key] = third
    return False


def _directory(path):
    import re
    path = Path(path)
    # These paths also become dotenv/Compose inputs; refuse interpolation and
    # control syntax rather than depending on several parsers' escaping rules.
    if (not path.is_absolute() or '..' in path.parts
            or not re.fullmatch(r'/[A-Za-z0-9_./-]+', str(path))
            or any(p.is_symlink() for p in (path, *path.parents))):
        raise FreshInstallError('fresh_install_private_directory')
    # Exclusive mkdir deliberately refuses replay, including an empty directory.
    os.mkdir(path, 0o700)
    parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(parent)
    finally:
        os.close(parent)
    return path, os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


CLAIM = '_system/auth-destination-claim.json'


def check_incomplete_uploads(client, bucket):
    """Optional observation only; never abort a foreign upload."""
    try:
        result = client.list_multipart_uploads(Bucket=bucket)
    except ClientError as error:
        code = error.response.get('Error', {}).get('Code')
        status = error.response.get('ResponseMetadata', {}).get('HTTPStatusCode')
        if code in ('AccessDenied', 'NotImplemented', 'AccessDeniedException') or status in (403, 501):
            return False
        raise
    if type(result) is not dict or type(result.get('IsTruncated')) is not bool or type(result.get('Uploads', [])) is not list:
        return True
    return bool(result['IsTruncated'] or result.get('Uploads'))


async def prepare_destination(storage, *, operation_id, intent, region, allocation_id=None,
                              allocation_prefix='hivemind-', probe_delete=True):
    """Claim and probe once, returning exact owned bytes plus a typed report.

    Caller persists its private intent BEFORE this call, owns transport drainage,
    and validates the final owned inventory before authority-store publication.
    """
    try:
        value = UUID(operation_id)
        if str(value) != operation_id or value.version not in (4, 5) or type(intent) is not bytes or not intent:
            raise ValueError
        if (type(region) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,62}', region)
                or len(intent) > BOUND):
            raise ValueError
        endpoint = urlsplit(storage._endpoint)
        if (endpoint.scheme not in ('http', 'https') or not endpoint.hostname
                or endpoint.username is not None or endpoint.password is not None
                or endpoint.query or endpoint.fragment or endpoint.path not in ('', '/')
                or storage.signature_mode not in ('sigv4', 'dual')):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise FreshInstallError('s3_destination_input') from None
    if allocation_id is not None:
        await storage.allocate_portable_bucket(allocation_id, region=region, prefix=allocation_prefix)
    if await storage.list_exact_objects('', max_objects=100):
        raise FreshInstallError('s3_destination_not_empty')
    if await storage.check_incomplete_uploads():
        raise FreshInstallError('s3_destination_multipart')
    claim = encode(dict(version=1, kind='portable-s3-destination-claim',
        operation_id=operation_id, intent_sha256=sha256(intent).hexdigest(),
        endpoint=storage._endpoint, bucket=storage.bucket, region=region,
        signature_mode=storage.signature_mode))
    await _create(storage, CLAIM, claim)
    owned = {CLAIM: claim}
    entries = await storage.list_exact_objects('', max_objects=100)
    if {row.key: row.size for row in entries} != {CLAIM: len(claim)}:
        raise FreshInstallError('fresh_install_bucket_not_empty')
    # Fresh identity installation needs PUT admission only; its real Core
    # consumer establishes the process-local DELETE capability after publication.
    if probe_delete:
        owned.update(await probe_destination_conditions(storage, operation_id=operation_id))
    else:
        owned.update(await _put_condition_witness(storage, f'_system/auth-fresh/{operation_id}/'))
    entries = await storage.list_exact_objects('', max_objects=100)
    if {row.key: row.size for row in entries} != {key: len(data) for key, data in owned.items()}:
        raise FreshInstallError('fresh_install_foreign_objects')
    for key, content in owned.items():
        if await storage.read_exact_bytes(key, max_bytes=BOUND) != content:
            raise FreshInstallError('fresh_install_readback')
    return owned, dict(version=1, kind='portable-s3-destination-v1',
        operation_id=operation_id, intent_sha256=sha256(intent).hexdigest(),
        supplied=allocation_id is None, region=region,
        conditional_create=True, conditional_replace=True, conditional_delete=probe_delete,
        producer_exclusion=False)


async def probe_destination_conditions(storage, *, operation_id):
    """Witness only one fresh owned UUID namespace; never certify emptiness.

    Also usable by external test qualification with an isolated run UUID, and
    by the Core startup capability probe (#1723). The caller owns
    cleanup, and receives the exact surviving probe bytes. A probe cannot
    establish provider-wide atomicity or exclude external writers.
    """
    try:
        value = UUID(operation_id)
        if str(value) != operation_id or value.version not in (4, 5):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise FreshInstallError('s3_destination_input') from None
    prefix = f'_system/auth-fresh/{operation_id}/'
    owned = await _put_condition_witness(storage, prefix)
    await _delete_condition_witness(storage, prefix + 'conditional.json', owned)
    return owned


async def _delete_condition_witness(storage, key, owned):
    """Matching conditional DELETE on an owned key whose current bytes are `owned[key]`.

    The bytes must be gone afterwards (`fresh_install_delete_readback`).
    """
    current = await storage.read_exact_observation(key, max_bytes=BOUND)
    if current is None or current.content != owned[key]:
        raise FreshInstallError('fresh_install_readback')
    await storage.begin_conditional_delete(key, if_match=current.etag).wait_local()
    if await storage.read_exact_bytes(key, max_bytes=BOUND) is not None:
        raise FreshInstallError('fresh_install_delete_readback')
    del owned[key]
    # Reuse the existing create witness after DELETE. Versioned providers keep
    # the probe's historical versions; no VersionId delete is ever sent.
    await _create(storage, key, encode(dict(generation=4)))
    owned[key] = encode(dict(generation=4))
