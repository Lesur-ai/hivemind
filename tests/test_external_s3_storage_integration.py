# -*- coding: utf-8 -*-
"""Real external-S3 contract of ``StorageService`` (#823).

Hivemind bundles no S3 server, so this is the storage evidence that replaces
the retired local MinIO: it runs against the operator-authorized external test
service named by ``HIVEMIND_TEST_S3_*`` (docs/testing/external-s3.md), inside
one disposable bucket that is created for the module and destroyed afterwards.

Without that environment the module is reported as NOT RUN. A required
qualification sets ``HIVEMIND_REQUIRE_EXTERNAL_S3=1`` so missing storage fails
instead of producing a pass without evidence.

Existing-test search: `rg -n "IfNoneMatch|begin_conditional_put|conditional_delete" tests`
finds only fakes and the MinIO-IAM-specific opt-in qualification; no test sends
these operations to a real provider through ``StorageService``. Oracles here:
atomic create-once under a concurrent race, stale-ETag refusal for update and
delete with exact readback, multi-page listing, and refusal of bad credentials.
"""

from __future__ import annotations

import asyncio
import os
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from scripts import external_s3_test_env as tenv

pytestmark = [pytest.mark.integration, pytest.mark.optional]

_REQUIRED = os.environ.get("HIVEMIND_REQUIRE_EXTERNAL_S3") == "1"


def _environment():
    code, message = tenv.admit(required=_REQUIRED)
    if code == tenv.EXIT_NOT_RUN:
        pytest.skip(message)
    if code:
        pytest.fail(message, pytrace=False)
    return tenv.load()


@pytest.fixture(scope="module")
def bucket(tmp_path_factory):
    env = _environment()
    receipt = tmp_path_factory.mktemp("external-s3") / "bucket-receipt.json"
    created = tenv.create_bucket(env, receipt)
    try:
        yield env, env.target(created["bucket"])
    finally:
        tenv.destroy_bucket(env, receipt)


def _storage(target, **override):
    from live_mem.core.storage import StorageService

    values = dict(s3_endpoint_url=target.endpoint_url, s3_access_key_id=target.access_key_id,
                  s3_secret_access_key=target.secret_access_key, s3_bucket_name=target.bucket,
                  s3_region_name=target.region, s3_signature_mode=target.signature_mode,
                  s3_sse=None, s3_sse_kms_key_id=None, proxy_url=None)
    values.update(override)
    return StorageService(SimpleNamespace(**values))


async def _put(storage, key, body, **condition):
    handle = storage.begin_conditional_put(key, body, max_bytes=len(body),
                                           content_type="application/octet-stream", **condition)
    await handle.wait_local()


async def _read(storage, key):
    return await storage.read_exact_observation(key, max_bytes=1024)


async def test_create_once_refuses_an_existing_key_and_keeps_the_original(bucket):
    from live_mem.core.storage import ExactStorageIOError

    storage = _storage(bucket[1])
    await _put(storage, "contract/create-once", b"first", if_none_match="*")
    with pytest.raises(ExactStorageIOError, match="exact_io_condition_failed"):
        await _put(storage, "contract/create-once", b"second", if_none_match="*")
    assert (await _read(storage, "contract/create-once")).content == b"first"


async def test_concurrent_create_once_has_exactly_one_winner(bucket):
    """The guarantee Garage lacks: racing writers cannot both succeed."""
    from live_mem.core.storage import ExactStorageIOError

    storage = _storage(bucket[1])
    bodies = [f"writer-{index}".encode() for index in range(8)]

    def attempt(body):
        try:
            asyncio.run(_put(_storage(bucket[1]), "contract/race", body, if_none_match="*"))
            return body
        except ExactStorageIOError as exc:
            assert str(exc) == "exact_io_condition_failed"
            return None

    with ThreadPoolExecutor(len(bodies)) as pool:
        winners = [body for body in pool.map(attempt, bodies) if body is not None]
    assert len(winners) == 1
    assert (await _read(storage, "contract/race")).content == winners[0]


async def test_stale_etag_update_is_refused_and_current_etag_wins(bucket):
    from live_mem.core.storage import ExactStorageIOError

    storage = _storage(bucket[1])
    await _put(storage, "contract/cas", b"v1", if_none_match="*")
    first = await _read(storage, "contract/cas")
    await _put(storage, "contract/cas", b"v2", if_match=first.etag)
    with pytest.raises(ExactStorageIOError, match="exact_io_condition_failed"):
        await _put(storage, "contract/cas", b"lost-update", if_match=first.etag)
    second = await _read(storage, "contract/cas")
    assert second.content == b"v2" and second.etag != first.etag


async def test_stale_etag_delete_is_refused_and_current_etag_deletes(bucket):
    from live_mem.core.storage import ExactStorageIOError

    storage = _storage(bucket[1])
    await _put(storage, "contract/delete", b"v1", if_none_match="*")
    stale = await _read(storage, "contract/delete")
    await _put(storage, "contract/delete", b"v2", if_match=stale.etag)
    with pytest.raises(ExactStorageIOError, match="exact_io_condition_failed"):
        await storage.begin_conditional_delete("contract/delete", if_match=stale.etag).wait_local()
    current = await _read(storage, "contract/delete")
    assert current.content == b"v2"
    await storage.begin_conditional_delete("contract/delete", if_match=current.etag).wait_local()
    assert await _read(storage, "contract/delete") is None


async def test_listing_spans_pages_exactly_once(bucket):
    storage = _storage(bucket[1])
    keys = [f"contract/pages/{index:05d}" for index in range(1003)]

    def put(key):
        asyncio.run(_put(_storage(bucket[1]), key, key.encode(), if_none_match="*"))

    with ThreadPoolExecutor(16) as pool:
        list(pool.map(put, keys))
    listed = [row["Key"] for row in await storage.list_objects("contract/pages/")]
    assert listed == keys
    assert [row["Key"] for row in await storage.list_objects(
        "contract/pages/", start_after=keys[999])] == keys[1000:]


async def test_wrong_credentials_are_refused_without_effect(bucket):
    storage = _storage(bucket[1], s3_secret_access_key="wrong" + bucket[1].secret_access_key[5:])
    with pytest.raises(Exception) as caught:
        await _put(storage, "contract/unauthorized", b"x", if_none_match="*")
    assert type(caught.value).__name__ in {"ClientError", "ExactStorageIOError"}
    assert await _read(_storage(bucket[1]), "contract/unauthorized") is None
