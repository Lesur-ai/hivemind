# -*- coding: utf-8 -*-
"""LS2 (#1432): Graph LONG documents on the local SQLite object store.

The durable layer is the REAL shared ``hivemind_storage`` primitive on a tmp file
(never a mock): the claims here are about persistence, absence vs failure,
reference authority and restart. External-S3 behaviour keeps its own suites
(``test_p7_9_vendored_storage_signature``, ``test_storage_bounded_inventory``,
``test_p13_reindex_sources``, ``test_graph_document_ownership``), which stay
untouched; the real-S3 integration assertions are not retired by this file.

Existing-equivalent search (rg over tests/): none of those suites builds a
SQLite-backed Graph service, a logical reference, or a ``GRAPH_*`` setting.
"""
from __future__ import annotations

import asyncio
import hashlib
import multiprocessing
import os
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest
from botocore.exceptions import ClientError

from hivemind_storage.sqlite import SQLiteObjectStore, StoreError

DEPLOYMENT = "7f7d2c4e-4a3b-4f6e-9a39-0d6b5e1c2a10"
MEMORY = "memory-a"
OTHER = "memory-b"


def _env(monkeypatch):
    from tests.fakes.inference_fakes import apply_graph_memory_baseline_env

    apply_graph_memory_baseline_env(monkeypatch)
    # mcp_memory.config builds Settings() at import, under the S3 baseline; only
    # then drop the S3 variables so each test constructs its own local settings.
    import mcp_memory.config  # noqa: F401
    import mcp_memory.core.storage  # noqa: F401
    for name in ("S3_ENDPOINT_URL", "S3_ACCESS_KEY_ID", "S3_SECRET_ACCESS_KEY", "S3_BUCKET_NAME"):
        monkeypatch.delenv(name, raising=False)
    for name in ("GRAPH_STORAGE_BACKEND", "GRAPH_SQLITE_PATH", "GRAPH_SQLITE_DEPLOYMENT_ID",
                 "GRAPH_SQLITE_CREATE", "GRAPH_LEGACY_S3_BUCKETS"):
        monkeypatch.delenv(name, raising=False)


def _settings(path, monkeypatch=None, **overrides):
    from mcp_memory.config import Settings

    values = dict(graph_storage_backend="sqlite", graph_sqlite_path=str(path),
                  graph_sqlite_deployment_id=DEPLOYMENT, graph_sqlite_create=True)
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def service(tmp_path, monkeypatch):
    _env(monkeypatch)
    from mcp_memory.core.storage import SQLiteStorageService

    svc = SQLiteStorageService(_settings(tmp_path / "graph.db"))
    yield svc
    svc._store.close()


def _digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


# ---------------------------------------------------------------- no S3 at all

async def test_local_backend_never_builds_an_s3_client_or_dials_the_network(tmp_path, monkeypatch):
    _env(monkeypatch)
    import socket

    import boto3

    def forbidden(*args, **kwargs):
        raise AssertionError("S3 client or network use under the local backend")

    monkeypatch.setattr(boto3, "client", forbidden)
    monkeypatch.setattr(boto3.session.Session, "client", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    from mcp_memory.core import storage as module

    module._storage_service = None
    monkeypatch.setattr(module, "get_settings", lambda: _settings(tmp_path / "graph.db"))
    svc = module.get_storage_service()
    try:
        assert type(svc) is module.SQLiteStorageService
        uploaded = await svc.upload_document(MEMORY, "a.txt", b"hello", metadata={"source": "t"})
        assert await svc.download_document(MEMORY, uploaded["uri"]) == b"hello"
        assert (await svc.test_connection())["status"] == "ok"
    finally:
        svc._store.close()
        module._storage_service = None


async def test_readonly_graph_export_store_reads_without_startup_or_runtime_writes(tmp_path, monkeypatch):
    _env(monkeypatch)
    from mcp_memory.core.storage import SQLiteStorageService
    path = tmp_path / 'graph.db'
    writer = SQLiteStorageService(_settings(path))
    uploaded = await writer.upload_document(MEMORY, 'original.md', b'original bytes')
    await writer.close()
    before = path.read_bytes()
    reader = SQLiteStorageService(_settings(path, graph_sqlite_create=False), readonly=True)
    try:
        assert await reader.download_document(MEMORY, uploaded['uri']) == b'original bytes'
        with pytest.raises(StoreError, match='store_readonly'):
            reader._store.put('not-allowed', b'data')
    finally:
        await reader.close()
    assert path.read_bytes() == before
    with pytest.raises(StoreError, match='store_configuration'):
        SQLiteStorageService(_settings(path, graph_sqlite_create=True), readonly=True)
    assert path.read_bytes() == before


# ------------------------------------------------------- round trip and listing

async def test_round_trip_preserves_ids_hash_metadata_and_deterministic_listing(service):
    docs = {"b.txt": b"second", "a.pdf": b"%PDF first", "ünï.md": "contenu".encode()}
    refs = {}
    for name, content in docs.items():
        result = await service.upload_document(
            MEMORY, name, content, metadata={"Source_Path": f"/in/{name}", "ontology": "legal"})
        assert result["hash"] == _digest(content)
        assert result["size_bytes"] == len(content)
        assert result["key"] == f"{MEMORY}/documents/{_digest(content)[:8]}_{name}"
        # Opaque backend-neutral reference: no bucket, endpoint or host path.
        assert result["uri"] == f"hivemind-doc:{result['key']}"
        assert not result["uri"].startswith("s3://")
        refs[name] = result["uri"]
    for name, content in docs.items():
        assert await service.download_document(MEMORY, refs[name]) == content
        assert await service.download_document(MEMORY, f"{MEMORY}/documents/{_digest(content)[:8]}_{name}") == content
    head = service._client.head_object(Bucket="x", Key=f"{MEMORY}/documents/{_digest(docs['b.txt'])[:8]}_b.txt")
    assert head["Metadata"]["memory-id"] == MEMORY
    assert head["Metadata"]["doc-hash"] == _digest(docs["b.txt"])
    assert head["Metadata"]["source-path"] == "/in/b.txt"
    listed = await service.list_all_objects(prefix=f"{MEMORY}/documents/")
    assert [o["key"] for o in listed] == sorted(o["key"] for o in listed)
    assert {o["uri"] for o in listed} == set(refs.values())
    inventory = await service.list_reindex_objects(MEMORY)
    assert [o["key"] for o in inventory] == [o["key"] for o in listed]
    assert inventory[0]["metadata"]["memory_id"] == MEMORY      # snake_case contract
    for item in inventory:
        content = await service.read_reindex_object(MEMORY, item["key"], item["size_bytes"])
        assert _digest(content) == item["metadata"]["doc_hash"]


async def test_missing_original_is_absence_never_replaced_by_projection(service):
    with pytest.raises(FileNotFoundError):
        await service.download_document(MEMORY, f"{MEMORY}/documents/deadbeef_gone.txt")
    report = await service.check_documents([(MEMORY, f"hivemind-doc:{MEMORY}/documents/deadbeef_gone.txt")])
    assert (report["missing"], report["errors"], report["accessible"]) == (1, 0, 0)
    assert await service.document_exists(f"{MEMORY}/documents/deadbeef_gone.txt", memory_id=MEMORY) is False


async def test_store_failures_stay_distinct_from_absence(service, monkeypatch):
    uploaded = await service.upload_document(MEMORY, "a.txt", b"data")

    def busy(*args, **kwargs):
        raise StoreError("store_busy")

    monkeypatch.setattr(service._store, "get", busy)
    monkeypatch.setattr(service._store, "head", busy)
    with pytest.raises(ClientError) as raised:               # not FileNotFoundError
        await service.download_document(MEMORY, uploaded["uri"])
    assert raised.value.response["Error"]["Code"] == "store_busy"
    report = await service.check_documents([(MEMORY, uploaded["uri"])])
    assert (report["missing"], report["errors"]) == (0, 1)
    assert "store_busy" in report["details"][0]["error"]


async def test_delete_is_idempotent_and_failure_is_reported_not_swallowed(service, monkeypatch):
    uploaded = await service.upload_document(MEMORY, "a.txt", b"data")
    monkeypatch.setattr(service._store, "delete", lambda *a, **k: (_ for _ in ()).throw(StoreError("store_readonly")))
    assert await service.delete_document(MEMORY, uploaded["uri"]) is False   # not confirmed
    assert await service.download_document(MEMORY, uploaded["uri"]) == b"data"
    monkeypatch.undo()
    assert await service.delete_document(MEMORY, uploaded["uri"]) is True
    assert await service.delete_document(MEMORY, uploaded["uri"]) is True     # absent = no-op, like S3
    with pytest.raises(FileNotFoundError):
        await service.download_document(MEMORY, uploaded["uri"])


# ---------------------------------------------------------------- references

@pytest.mark.parametrize("reference", [
    "hivemind-doc:memory-a/documents/x_a.txt",
    "memory-a/documents/x_a.txt",
])
def test_resolver_accepts_logical_and_raw_keys(reference):
    from mcp_memory.core.validators import DocumentReferenceResolver

    assert DocumentReferenceResolver().key(MEMORY, reference) == "memory-a/documents/x_a.txt"


@pytest.mark.parametrize("reference", [
    "s3://old-bucket/memory-a/documents/x_a.txt",          # unmapped legacy under a local backend
    "hivemind-doc:memory-b/documents/x_a.txt",             # another memory
    "hivemind-doc:memory-a/documents/",
    "hivemind-doc:memory-a/documents/../_meta.json",
    "hivemind-doc:memory-a/bank/activeContext.md",
    "hivemind-doc:s3://old-bucket/memory-a/documents/x_a.txt",
    "hivemind-doc:%6demory-a/documents/x_a.txt",           # never URL-decoded
    "https://old-bucket/memory-a/documents/x_a.txt",
    "file:///etc/passwd",
    "",
])
def test_resolver_refuses_foreign_unmapped_or_unsafe_references(reference):
    from mcp_memory.core.validators import DocumentReferenceResolver

    with pytest.raises(ValueError):
        DocumentReferenceResolver().key(MEMORY, reference)


def test_legacy_mapping_is_explicit_name_only_and_maps_to_the_same_key():
    from mcp_memory.core.validators import DocumentReferenceResolver

    mapped = DocumentReferenceResolver(legacy_s3_buckets={"old-bucket"})
    legacy = "s3://old-bucket/memory-a/documents/x_a.txt"
    assert mapped.key(MEMORY, legacy) == "memory-a/documents/x_a.txt"
    assert mapped.logical_reference(MEMORY, legacy) == "hivemind-doc:memory-a/documents/x_a.txt"
    assert set(mapped.aliases(MEMORY, legacy)) == {
        "memory-a/documents/x_a.txt", "hivemind-doc:memory-a/documents/x_a.txt", legacy,
    }
    with pytest.raises(ValueError):
        mapped.key(MEMORY, "s3://other-bucket/memory-a/documents/x_a.txt")


async def test_mapped_legacy_reference_reads_the_local_copy_of_the_same_key(tmp_path, monkeypatch):
    _env(monkeypatch)
    from mcp_memory.core.storage import SQLiteStorageService

    svc = SQLiteStorageService(_settings(tmp_path / "graph.db", graph_legacy_s3_buckets="old-bucket"))
    try:
        uploaded = await svc.upload_document(MEMORY, "a.txt", b"migrated")
        legacy = f"s3://old-bucket/{uploaded['key']}"
        assert await svc.download_document(MEMORY, legacy) == b"migrated"
        with pytest.raises(ValueError):
            await svc.download_document(MEMORY, f"s3://elsewhere/{uploaded['key']}")
    finally:
        svc._store.close()


async def test_generation_key_preserves_long_unicode_filename_metadata(service):
    from mcp_memory.core.validators import validate_filename

    filename = validate_filename("📄" * 230 + ".txt")
    memory_id = "m" * 64
    uploaded = await service.upload_document(
        memory_id, filename, b"document", document_id=str(uuid4()),
    )
    assert await service.download_document(memory_id, uploaded["uri"]) == b"document"
    objects = await service.list_reindex_objects(memory_id)
    assert objects[0]["metadata"]["original_filename"] == service._sanitize_metadata_value(filename)


async def test_presigned_urls_are_refused_not_fabricated(service):
    from mcp_memory.core.storage import StorageBackendUnsupportedError

    uploaded = await service.upload_document(MEMORY, "a.txt", b"x")
    with pytest.raises(StorageBackendUnsupportedError):
        await service.get_signed_url(uploaded["uri"], memory_id=MEMORY)


async def test_cross_memory_access_is_refused_before_any_read(service):
    uploaded = await service.upload_document(OTHER, "secret.txt", b"other memory")
    with pytest.raises(ValueError):
        await service.download_document(MEMORY, uploaded["uri"])
    with pytest.raises(PermissionError):
        await service.read_reindex_object(MEMORY, uploaded["key"], 12)


def test_orphan_audit_key_parsing_understands_logical_references(service):
    assert service._parse_key("hivemind-doc:memory-a/documents/x_a.txt") == "memory-a/documents/x_a.txt"
    assert service._parse_key("memory-a/documents/x_a.txt") == "memory-a/documents/x_a.txt"


# ------------------------------------------------- retained text and cleanup

async def test_retained_text_round_trip_detects_corruption_and_absence(service):
    from mcp_memory.core.temporal import extracted_text_key

    text = "texte extrait — exact"
    key = await service.put_extracted_text(MEMORY, "doc-1", text)
    assert key == extracted_text_key(MEMORY, "doc-1")
    record = {"sha256": _digest(text.encode()), "encoding": "utf-8", "converter_id": "c",
              "converter_version": "1", "storage_ref": key}
    assert await service.read_extracted_text(MEMORY, "doc-1", record) == text
    with pytest.raises(ValueError):
        await service.read_extracted_text(MEMORY, "doc-1", {**record, "sha256": "0" * 64})
    assert await service.delete_extracted_text(MEMORY, "doc-1") is True
    with pytest.raises(FileNotFoundError):
        await service.read_extracted_text(MEMORY, "doc-1", record)


async def test_memory_cleanup_deletes_only_its_namespace_and_refuses_foreign_shapes(service):
    mine = await service.upload_document(MEMORY, "a.txt", b"mine")
    other = await service.upload_document(OTHER, "a.txt", b"theirs")
    await service.put_extracted_text(MEMORY, "doc-1", "text")
    service._client.put_object(Bucket="x", Key=f"{MEMORY}/extracted_text/not-a-text.bin", Body=b"?")
    with pytest.raises(ValueError):                       # whole batch refused, nothing deleted
        await service.delete_extracted_text_prefix(MEMORY)
    assert await service.download_document(MEMORY, mine["uri"]) == b"mine"
    service._client.delete_object(Bucket="x", Key=f"{MEMORY}/extracted_text/not-a-text.bin")
    assert (await service.delete_extracted_text_prefix(MEMORY))["deleted_count"] == 1
    result = await service.delete_prefix(f"{MEMORY}/documents/")
    assert (result["deleted_count"], result["error_count"]) == (1, 0)
    assert await service.download_document(OTHER, other["uri"]) == b"theirs"
    with pytest.raises(ValueError):
        await service.delete_prefix(f"{MEMORY}/")


async def test_graph_backup_objects_use_the_same_local_store(service):
    prefix = f"_backups/{MEMORY}/2026-01-01T00-00-00"
    for name in ("manifest.json", "graph_data.json"):
        await service._dispatch(service._client.put_object, Bucket=service._bucket,
                                Key=f"{prefix}/{name}", Body=b"{}", ContentType="application/json",
                                Metadata={"memory-id": MEMORY})
    listed = await service.list_all_objects(prefix="_backups/")
    assert [o["key"] for o in listed] == [f"{prefix}/graph_data.json", f"{prefix}/manifest.json"]
    assert await service._dispatch(service._read_object, service._client, listed[1]["key"]) == b"{}"


# ----------------------------------------------------- bounds and large inputs

async def test_largest_accepted_document_round_trips_exactly(service):
    from mcp_memory.core.validators import MAX_INGEST_SIZE_BYTES

    content = os.urandom(MAX_INGEST_SIZE_BYTES)
    uploaded = await service.upload_document(MEMORY, "big.bin", content)
    assert uploaded["size_bytes"] == MAX_INGEST_SIZE_BYTES
    assert _digest(await service.download_document(MEMORY, uploaded["uri"])) == _digest(content)


async def test_oversize_object_is_refused_and_leaves_nothing(service):
    from hivemind_storage.sqlite import MAX_OBJECT_BYTES

    with pytest.raises(ClientError) as raised:
        await service.upload_document(MEMORY, "huge.bin", b"\0" * (MAX_OBJECT_BYTES + 1))
    assert raised.value.response["Error"]["Code"] == "store_limit"
    assert await service.list_all_objects(prefix=f"{MEMORY}/") == []


@pytest.mark.parametrize('retained', [False, True])
async def test_legacy_read_is_head_bounded_before_loading_bytes(service, monkeypatch, retained):
    from mcp_memory.core.temporal import LegacySourceError

    content = b"x" * 2048
    uploaded = await service.upload_document(MEMORY, "a.txt", content)
    if retained:
        from mcp_memory.core.temporal import extracted_text_record
        await service.put_extracted_text(MEMORY, 'doc-a', content.decode())
        record = extracted_text_record(dict(sha256=_digest(content), encoding='utf-8',
            converter_id='test', converter_version='1'), MEMORY, 'doc-a')
    async def read(digest, allowance):
        if retained:
            return await service.read_context_text(MEMORY, 'doc-a', {**record, 'sha256': digest}, allowance,
                                                    time.monotonic() + 30)
        return await service.read_legacy_document(MEMORY, uploaded['uri'], digest, allowance,
                                                   time.monotonic() + 30)

    def loaded(*args, **kwargs):
        raise AssertionError("an over-budget object must not be loaded")

    monkeypatch.setattr(service._store, "get", loaded)
    with pytest.raises(LegacySourceError) as raised:
        await read(_digest(content), 1024)
    assert raised.value.reason == "context_budget_exceeded"
    monkeypatch.undo()
    assert await read(_digest(content), 4096) == content
    with pytest.raises(LegacySourceError) as raised:
        await read("0" * 64, 4096)
    assert raised.value.reason == "source_version_mismatch"


async def test_inventory_pagination_follows_real_store_cursors(service, monkeypatch):
    for index in range(5):
        await service.upload_document(MEMORY, f"d{index}.txt", f"doc {index}".encode())
    original = service._client.list_objects_v2
    calls = []

    def small_pages(**params):
        calls.append(params.get("ContinuationToken"))
        return original(**{**params, "MaxKeys": 2})

    monkeypatch.setattr(service._client, "list_objects_v2", small_pages)
    inventory = await service.list_reindex_objects(MEMORY)
    assert len(inventory) == 5 and len(calls) == 3 and calls[0] is None
    assert [o["key"] for o in inventory] == sorted(o["key"] for o in inventory)


# --------------------------------------------------------------------- reindex

class _GraphRows:
    """Graph side of the reindex snapshot: rows exactly as the Document nodes hold them."""

    def __init__(self, rows):
        self.rows = rows

    async def list_reindex_documents(self, memory_id):
        return self.rows

    async def get_reindex_ontology_uri(self, memory_id):
        return None

    async def list_reindex_text_records(self, memory_id):
        return {}


async def _snapshot(service, rows):
    from mcp_memory.core.reindex import ReindexService

    reindex = ReindexService(graph=_GraphRows(rows), storage=service, chunker=None, embedder=None,
                             vectors=None, text_extractor=None)
    return await reindex._capture_source_snapshot(MEMORY)


def _row(name, content, uri):
    return {"memory_id": MEMORY, "document_id": f"doc-{name}", "filename": name, "uri": uri,
            "sha256": _digest(content), "size_bytes": len(content), "status": "succeeded", "chunk_count": 1}


async def test_reindex_reads_every_original_from_the_local_store(service):
    content = b"source of truth"
    uploaded = await service.upload_document(MEMORY, "a.txt", content)
    snapshot = await _snapshot(service, [_row("a.txt", content, uploaded["uri"])])
    assert [d.content for d in snapshot.documents] == [content]


async def test_reindex_matches_a_mapped_legacy_reference_to_the_same_local_object(tmp_path, monkeypatch):
    _env(monkeypatch)
    from mcp_memory.core.storage import SQLiteStorageService

    svc = SQLiteStorageService(_settings(tmp_path / "graph.db", graph_legacy_s3_buckets="old-bucket"))
    try:
        content = b"migrated source"
        uploaded = await svc.upload_document(MEMORY, "a.txt", content)
        row = _row("a.txt", content, f"s3://old-bucket/{uploaded['key']}")   # as stored by the old S3 install
        assert [d.content for d in (await _snapshot(svc, [row])).documents] == [content]
        from mcp_memory.core.reindex import ReindexValidationError

        with pytest.raises(ReindexValidationError) as raised:                # unmapped bucket: never guessed
            await _snapshot(svc, [{**row, "uri": f"s3://other-bucket/{uploaded['key']}"}])
        assert raised.value.reason == "source_object_mismatch"
    finally:
        svc._store.close()


async def test_reindex_refuses_when_original_bytes_are_gone_even_if_the_graph_still_references_them(service):
    from mcp_memory.core.reindex import ReindexValidationError

    content = b"will vanish"
    uploaded = await service.upload_document(MEMORY, "a.txt", content)
    await service.delete_document(MEMORY, uploaded["uri"])
    with pytest.raises(ReindexValidationError) as raised:
        await _snapshot(service, [_row("a.txt", content, uploaded["uri"])])
    assert raised.value.reason in {"source_object_mismatch", "source_inventory_empty"}


# ------------------------------------- concurrency, sustained load, restart, crash

async def test_concurrent_uploads_downloads_and_listings_stay_consistent(service):
    payloads = {f"f{i:02d}.txt": f"payload {i}".encode() * 50 for i in range(24)}
    results = await asyncio.gather(*(service.upload_document(MEMORY, n, c) for n, c in payloads.items()))
    reads = await asyncio.gather(
        *(service.download_document(MEMORY, r["uri"]) for r in results),
        *(service.list_all_objects(prefix=f"{MEMORY}/documents/") for _ in range(4)),
    )
    assert reads[:len(results)] == list(payloads.values())
    assert all(len(listing) == len(payloads) for listing in reads[len(results):])


def _writer(path, prefix, count):
    # A real Graph process: settings come from GRAPH_* environment variables only.
    from mcp_memory.core.storage import get_storage_service

    svc = get_storage_service()
    for index in range(count):
        asyncio.run(svc.upload_document(MEMORY, f"{prefix}{index:02d}.txt", f"{prefix}{index}".encode()))
    # Hard exit: no close(), as after a process crash following a durable commit.
    os._exit(0)


def test_independent_processes_ingest_sustained_load_and_survive_a_hard_exit(tmp_path, monkeypatch):
    _env(monkeypatch)
    from mcp_memory.core.storage import SQLiteStorageService

    path = tmp_path / "graph.db"
    SQLiteStorageService(_settings(path))._store.close()           # fresh creation, then workers attach
    monkeypatch.setenv("GRAPH_STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("GRAPH_SQLITE_PATH", str(path))
    monkeypatch.setenv("GRAPH_SQLITE_DEPLOYMENT_ID", DEPLOYMENT)
    context = multiprocessing.get_context("spawn")
    workers = [context.Process(target=_writer, args=(str(path), prefix, 12)) for prefix in ("p", "q", "r")]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(120)
        assert worker.exitcode == 0
    reopened = SQLiteStorageService(_settings(path, graph_sqlite_create=False))
    try:
        listed = asyncio.run(reopened.list_all_objects(prefix=f"{MEMORY}/documents/"))
        assert len(listed) == 36                                   # nothing lost, nothing duplicated
        assert [o["key"] for o in listed] == sorted(o["key"] for o in listed)
        for item in listed:
            content = asyncio.run(reopened.download_document(MEMORY, item["uri"]))
            assert item["key"].endswith(f"_{content.decode()[0]}{int(content.decode()[1:]):02d}.txt")
    finally:
        reopened._store.close()


async def test_restart_keeps_documents_and_wrong_deployment_refuses(tmp_path, monkeypatch):
    _env(monkeypatch)
    from mcp_memory.core.storage import SQLiteStorageService

    path = tmp_path / "graph.db"
    first = SQLiteStorageService(_settings(path))
    uploaded = await first.upload_document(MEMORY, "a.txt", b"durable")
    await first.close()
    again = SQLiteStorageService(_settings(path, graph_sqlite_create=False))
    try:
        assert await again.download_document(MEMORY, uploaded["uri"]) == b"durable"
    finally:
        await again.close()
    with pytest.raises(StoreError, match="^store_deployment$"):
        SQLiteStorageService(_settings(path, graph_sqlite_create=False,
                                       graph_sqlite_deployment_id="11111111-1111-4111-8111-111111111111"))
    with pytest.raises(StoreError, match="^store_open$"):        # missing file is never silently recreated
        SQLiteStorageService(_settings(tmp_path / "missing.db", graph_sqlite_create=False))


async def test_cancelled_upload_leaves_a_whole_object_or_none_and_close_drains_it(tmp_path, monkeypatch):
    _env(monkeypatch)
    from mcp_memory.core.storage import SQLiteStorageService

    path = tmp_path / "graph.db"
    svc = SQLiteStorageService(_settings(path))
    content = os.urandom(8 << 20)
    task = asyncio.create_task(svc.upload_document(MEMORY, "big.bin", content))
    await asyncio.sleep(0)                 # the owned worker is dispatched; the waiter is cancelled
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    await svc.close()                      # drains the retained worker before closing the store
    reopened = SQLiteStorageService(_settings(path, graph_sqlite_create=False))
    try:
        listed = await reopened.list_all_objects(prefix=f"{MEMORY}/documents/")
        assert len(listed) in (0, 1)       # never a partial row
        for item in listed:
            assert _digest(await reopened.download_document(MEMORY, item["uri"])) == _digest(content)
    finally:
        await reopened.close()


async def test_disk_full_surfaces_a_distinct_error_and_keeps_prior_state(service, monkeypatch):
    from contextlib import contextmanager

    old = await service.upload_document(MEMORY, "old.txt", b"old")
    original = service._store._connection

    @contextmanager
    def capacity(**kwargs):
        with original(**kwargs) as c:
            c.execute(f"PRAGMA max_page_count={c.execute('PRAGMA page_count').fetchone()[0]}")
            yield c

    monkeypatch.setattr(service._store, "_connection", capacity)
    with pytest.raises(ClientError) as raised:
        await service.upload_document(MEMORY, "new.bin", os.urandom(1 << 20))
    assert raised.value.response["Error"]["Code"] == "store_full"
    monkeypatch.undo()
    assert await service.download_document(MEMORY, old["uri"]) == b"old"
    assert len(await service.list_all_objects(prefix=f"{MEMORY}/documents/")) == 1   # no orphan row


async def test_document_delete_everywhere_never_acknowledges_an_unconfirmed_local_delete(service, monkeypatch):
    from mcp_memory.core import ingest_pipeline

    uploaded = await service.upload_document(MEMORY, "a.txt", b"data")

    class Graph:
        async def get_document(self, memory_id, doc_id):
            return {"uri": uploaded["uri"]}

        async def delete_document(self, memory_id, doc_id):
            return {"deleted": True}

        async def has_other_original_reference(self, memory_id, doc_id, aliases):
            return False

    class Vectors:
        async def delete_document_chunks(self, memory_id, doc_id):
            return 0

    monkeypatch.setattr(ingest_pipeline, "_storage", lambda: service)
    monkeypatch.setattr(ingest_pipeline, "_graph", lambda: Graph())
    monkeypatch.setattr(ingest_pipeline, "_vector_store", lambda: Vectors())
    with monkeypatch.context() as broken:
        broken.setattr(service._store, "delete", lambda *a, **k: (_ for _ in ()).throw(StoreError("store_full")))
        failed = await ingest_pipeline.delete_document_everywhere(MEMORY, "doc-1")
    assert failed["s3_deleted"] is False and failed["errors"]
    assert await service.download_document(MEMORY, uploaded["uri"]) == b"data"      # still there, still reported
    ok = await ingest_pipeline.delete_document_everywhere(MEMORY, "doc-1")
    assert ok["s3_deleted"] is True and not ok["errors"]


# ---------------------------------------------------- health and diagnostics

async def test_health_reports_no_host_path_or_identity_on_failure(service, tmp_path, monkeypatch):
    monkeypatch.setattr(service._store, "put", lambda *a, **k: (_ for _ in ()).throw(StoreError("store_full")))
    result = await service.test_connection()
    assert result["status"] == "error" and "store_full" in result["message"]
    assert str(tmp_path) not in repr(result) and DEPLOYMENT not in repr(result)


# ------------------------------------------------------------ settings and wiring

@pytest.mark.parametrize("overrides", [
    dict(graph_storage_backend="postgres"),
    dict(graph_sqlite_path=""),
    dict(graph_sqlite_path="relative/graph.db"),
    dict(graph_sqlite_deployment_id="not-a-uuid"),
    dict(graph_sqlite_deployment_id=DEPLOYMENT.upper()),
    dict(graph_sqlite_busy_timeout_ms=0),
    dict(graph_sqlite_busy_timeout_ms=10001),
    dict(s3_endpoint_url="http://s3.test.invalid:9000"),
    dict(s3_access_key_id="key"),
    dict(s3_secret_access_key="secret"),
    dict(graph_legacy_s3_buckets="bad bucket!"),
])
def test_local_backend_settings_fail_closed(tmp_path, monkeypatch, overrides):
    _env(monkeypatch)
    with pytest.raises(ValueError):
        _settings(tmp_path / "graph.db", **overrides)


def test_graph_never_reads_cores_storage_variables(tmp_path, monkeypatch):
    """Core and Graph share one .env: Core's names must not select Graph's store."""
    _env(monkeypatch)
    from mcp_memory.config import Settings

    monkeypatch.setenv("STORAGE_BACKEND", "sqlite")
    monkeypatch.setenv("SQLITE_PATH", str(tmp_path / "core.db"))
    monkeypatch.setenv("SQLITE_DEPLOYMENT_ID", DEPLOYMENT)
    monkeypatch.setenv("S3_ENDPOINT_URL", "http://s3.test.invalid:9000")
    monkeypatch.setenv("S3_BUCKET_NAME", "graph-test-bucket")
    monkeypatch.setenv("S3_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("S3_SECRET_ACCESS_KEY", "s")
    settings = Settings(_env_file=None)
    assert settings.graph_storage_backend == "s3" and settings.graph_sqlite_path == ""


def test_s3_backend_requires_an_explicit_location_and_rejects_legacy_mapping(monkeypatch):
    _env(monkeypatch)
    from mcp_memory.config import Settings

    with pytest.raises(RuntimeError, match="S3 storage is not configured"):   # #823 contract kept
        Settings(_env_file=None)
    credentials = dict(s3_access_key_id="k", s3_secret_access_key="s")
    endpoint = "http://s3.test.invalid:9000"
    bucket = "graph-test-bucket"
    with pytest.raises(RuntimeError, match="S3_ENDPOINT_URL"):
        Settings(_env_file=None, **credentials, s3_bucket_name=bucket)
    with pytest.raises(RuntimeError, match="S3_BUCKET_NAME"):
        Settings(_env_file=None, **credentials, s3_endpoint_url=endpoint)
    configured = dict(**credentials, s3_endpoint_url=endpoint, s3_bucket_name=bucket)
    with pytest.raises(ValueError):
        Settings(_env_file=None, **configured, graph_legacy_s3_buckets="old")
    settings = Settings(_env_file=None, **configured)
    assert settings.graph_storage_backend == "s3"
    assert (settings.s3_endpoint_url, settings.s3_bucket_name) == (endpoint, bucket)


@pytest.mark.parametrize("marker", ["_system/tokens.json", "some-space/_meta.json"])
def test_graph_refuses_a_database_that_holds_core_authority(tmp_path, monkeypatch, marker):
    _env(monkeypatch)
    from mcp_memory.core.storage import SQLiteStorageService

    path = tmp_path / "shared.db"
    core = SQLiteObjectStore(path, deployment_id=DEPLOYMENT, create=True)
    core.put(marker, b"{}")
    core.close()
    with pytest.raises(StoreError, match="^store_foreign_namespace$"):
        SQLiteStorageService(_settings(path, graph_sqlite_create=False))
    # The refusal released the store: it can be reopened (and refused) again.
    with pytest.raises(StoreError, match="^store_foreign_namespace$"):
        SQLiteStorageService(_settings(path, graph_sqlite_create=False))


async def test_local_graph_auth_readers_deny_instead_of_dialing_s3(tmp_path, monkeypatch):
    _env(monkeypatch)
    import boto3
    from mcp_memory.auth import local_mode_gate
    from mcp_memory.auth.s3_token_validator import S3TokenValidator
    from mcp_memory import config

    monkeypatch.setattr(config, "get_settings", lambda: _settings(tmp_path / "graph.db"))
    monkeypatch.setattr(boto3, "client", lambda *a, **k: (_ for _ in ()).throw(AssertionError("S3 client")))
    with pytest.raises(RuntimeError, match="^storage_backend_unsupported$"):
        await S3TokenValidator()._read_tokens_json_from_s3()
    with pytest.raises(RuntimeError, match="^storage_backend_unsupported$"):
        local_mode_gate._read_mode_state(bundle=False)


def test_factory_default_remains_s3(monkeypatch):
    _env(monkeypatch)
    from mcp_memory.core import storage as module

    s3 = SimpleNamespace(graph_storage_backend="s3")
    monkeypatch.setattr(module, "get_settings", lambda: s3)
    created = []
    monkeypatch.setattr(module, "StorageService", lambda: created.append("s3") or object())
    module._storage_service = None
    try:
        module.get_storage_service()
    finally:
        module._storage_service = None
    assert created == ["s3"]


@pytest.fixture
def archive_ingestion(service, monkeypatch):
    from unittest.mock import AsyncMock
    from mcp_memory.core import ingest_pipeline as pipeline
    from mcp_memory.core.graph import GraphService
    from mcp_memory.core.models import ExtractionResult

    name, content = "progress.md", b"# Historical capture"
    metadata = {"provenance": "mid_archive", "preimage_id": "capture-1",
                "bank_path": name, "captured_at": "2026-11-22T12:00:00Z"}
    request = dict(memory_id=MEMORY, filename=name, content=content, doc_hash=_digest(content),
                   source_path=f".hivemind/mid-archive/capture-1/bank/{name}", metadata=metadata)
    graph = SimpleNamespace(
        get_memory=AsyncMock(return_value=SimpleNamespace(ontology="general")),
        normalize_source_path=GraphService.normalize_source_path,
        get_document_by_source_path=AsyncMock(return_value=None),
        get_document=AsyncMock(return_value=None),
        has_other_original_reference=AsyncMock(return_value=False),
        add_document=AsyncMock(), add_entities_and_relations=AsyncMock(return_value={}),
        update_document_ingestion=AsyncMock(return_value=True),
    )
    monkeypatch.setattr(pipeline, "_graph", lambda: graph)
    monkeypatch.setattr(pipeline, "_storage", lambda: service)
    monkeypatch.setattr(pipeline, "_extractor", lambda: SimpleNamespace(
        extract_with_ontology_chunked=AsyncMock(return_value=ExtractionResult())))
    monkeypatch.setattr(pipeline, "_chunker", lambda: SimpleNamespace(chunk_document=lambda *_: []))

    return request, graph


async def test_mid_archive_restart_after_original_put(service, archive_ingestion, monkeypatch):
    """Use the pipeline and rebuild inventory on the same persistent object store."""
    from unittest.mock import AsyncMock
    from mcp_memory.core import ingest_pipeline as pipeline
    from mcp_memory.core.reindex import ReindexValidationError

    request, graph = archive_ingestion
    name, content, metadata = request["filename"], request["content"], request["metadata"]
    async def interrupt(step, percent, extra):
        if step == "s3_upload" and percent == 12:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await pipeline.run_ingest_pipeline(**request, progress_cb=interrupt)
    graph.add_document.assert_not_awaited()
    original, = await service.list_reindex_objects(MEMORY)
    # A late catalogue owner, a conflicting provenance header, or altered bytes
    # must survive a retry. Check the stored revision to detect any rewrite.
    key = original["key"]
    saved = service._store.get(key)
    graph.has_other_original_reference.return_value = True
    refused = await pipeline.run_ingest_pipeline(**request)
    assert refused["status"] == "error"
    assert service._store.get(key).revision == saved.revision
    graph.has_other_original_reference.return_value = False
    graph.get_document.return_value = {"id": key.rsplit("/", 1)[1], "uri": "other"}
    refused = await pipeline.run_ingest_pipeline(**request)
    assert refused["status"] == "error"
    assert service._store.get(key).revision == saved.revision
    graph.get_document.return_value = None
    for body, headers in [(b"x" * len(content), saved.metadata),
                          (content, dict(saved.metadata, provenance="other"))]:
        revision = service._store.put(key, body, metadata=dict(headers), content_type=saved.content_type)
        refused = await pipeline.run_ingest_pipeline(**request)
        assert refused["status"] == "error"
        assert service._store.get(key).revision == revision
        graph.add_document.assert_not_awaited()
    service._store.put(key, content, metadata=dict(saved.metadata), content_type=saved.content_type)
    before_resume = service._store.get(key).revision
    resolution = await pipeline.resolve_ingestion(MEMORY, request["source_path"], request["doc_hash"], False)
    assert resolution["action"] == "ingest"
    result = await pipeline.run_ingest_pipeline(**request)
    assert result["status"] == "ok", result
    published = graph.add_document.await_args.kwargs
    row = dict(_row(name, content, published["uri"]), document_id=published["doc_id"],
               chunk_count=graph.update_document_ingestion.await_args.kwargs["chunk_count"])
    assert [doc.content for doc in (await _snapshot(service, [row])).documents] == [content]
    assert await service.list_reindex_objects(MEMORY) == [original]
    assert result["s3_uri"] == original["uri"] == published["uri"]
    assert service._store.get(key).revision == before_resume
    assert original["metadata"]["preimage_id"] == metadata["preimage_id"]
    assert original["metadata"]["doc_hash"] == _digest(content)

    # An interrupted replacement stages its own original and leaves the
    # published generation intact until the existing promotion/purge sequence.
    changed = b"# Revised capture"
    replacement = dict(request, content=changed, doc_hash=_digest(changed),
                       replace_doc_id=published["doc_id"])
    with pytest.raises(asyncio.CancelledError):
        await pipeline.run_ingest_pipeline(**replacement, progress_cb=interrupt)
    inventory = await service.list_reindex_objects(MEMORY)
    assert len(inventory) == 2 and original in inventory
    assert await service.download_document(MEMORY, published["uri"]) == content

    graph.promote_candidate_document = AsyncMock(return_value=True)
    graph.get_document.side_effect = lambda memory, doc_id: (
        {"uri": published["uri"]} if doc_id == published["doc_id"] else None)
    graph.delete_document = AsyncMock(return_value={"deleted": True})
    monkeypatch.setattr(pipeline, "_vector_store", lambda: SimpleNamespace(
        delete_document_chunks=AsyncMock(return_value=0)))
    replaced = await pipeline.run_ingest_pipeline(**replacement)
    assert replaced["purge_status"] == "purged", replaced
    assert replaced["document_id"] != published["doc_id"]
    row = dict(_row(name, changed, replaced["s3_uri"]), document_id=replaced["document_id"])
    assert [doc.content for doc in (await _snapshot(service, [row])).documents] == [changed]

    await service.upload_document(MEMORY, "unexplained.md", b"other")
    with pytest.raises(ReindexValidationError) as caught:
        await _snapshot(service, [row])
    assert caught.value.reason == "source_object_mismatch"


async def test_mid_archive_parallel_attempt_preserves_publisher(service, archive_ingestion):
    from mcp_memory.core import ingest_pipeline as pipeline

    request, graph = archive_ingestion
    staged, resume = asyncio.Event(), asyncio.Event()

    async def pause_after_put(step, percent, extra):
        if step == "s3_upload" and percent == 12:
            staged.set()
            await resume.wait()

    async with asyncio.TaskGroup() as tasks:
        first = tasks.create_task(pipeline.run_ingest_pipeline(**request, progress_cb=pause_after_put))
        await asyncio.wait_for(staged.wait(), timeout=5)
        try:
            original, = await service.list_reindex_objects(MEMORY)
            revision = service._store.get(original["key"]).revision
            refused = await pipeline.run_ingest_pipeline(**request)
            assert refused["status"] == "error" and "already in progress" in refused["message"]
            deleted = await pipeline.delete_document_everywhere(MEMORY, original["key"].rsplit("/", 1)[1])
            assert deleted["errors"] == ["archive generation still in progress"]
            assert not deleted["neo4j_deleted"]
            graph.add_document.assert_not_awaited()
            assert service._store.get(original["key"]).revision == revision
        finally:
            resume.set()
    assert first.result()["status"] == "ok"
    assert first.result()["s3_uri"] == original["uri"]
    assert service._store.get(original["key"]).revision == revision


async def test_mid_archive_create_race_preserves_other_object(service, archive_ingestion, monkeypatch):
    from mcp_memory.core import ingest_pipeline as pipeline

    request, graph = archive_ingestion
    verify = service._verify_archive_original
    winner = {}

    def competing_create(key, *args):
        assert not verify(key, *args)
        winner["key"] = key
        winner["revision"] = service._store.put(key, b"other owner's bytes", absent=True)
        return False

    monkeypatch.setattr(service, "_verify_archive_original", competing_create)
    result = await pipeline.run_ingest_pipeline(**request)
    assert result["status"] == "error" and "PreconditionFailed" in result["message"]
    graph.add_document.assert_not_awaited()
    actual = service._store.get(winner["key"])
    assert actual.content == b"other owner's bytes" and actual.revision == winner["revision"]


async def test_mid_archive_retry_waits_for_unfinished_original_delete(service, archive_ingestion, monkeypatch):
    from mcp_memory.core import ingest_pipeline as pipeline

    request, graph = archive_ingestion
    removing, finish_delete, retry_started = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def interrupt(step, percent, extra):
        if step == "s3_upload" and percent == 12:
            raise asyncio.CancelledError

    with pytest.raises(asyncio.CancelledError):
        await pipeline.run_ingest_pipeline(**request, progress_cb=interrupt)
    original, = await service.list_reindex_objects(MEMORY)
    doc_id = original["key"].rsplit("/", 1)[1]
    graph.get_document.reset_mock()
    graph.get_document.return_value = {"id": doc_id, "uri": original["uri"]}

    async def remove_row(memory_id, deleting_id):
        assert (memory_id, deleting_id) == (MEMORY, doc_id)
        graph.get_document.return_value = None
        removing.set()
        await finish_delete.wait()
        return {"deleted": True}

    async def retry_progress(step, percent, extra):
        if step == "s3_upload" and percent == 10:
            retry_started.set()

    monkeypatch.setattr(graph, "delete_document", remove_row, raising=False)
    async with asyncio.TaskGroup() as tasks:
        cleanup = tasks.create_task(pipeline.delete_document_everywhere(MEMORY, doc_id, delete_vectors=False))
        await asyncio.wait_for(removing.wait(), timeout=5)
        retry = tasks.create_task(pipeline.run_ingest_pipeline(**request, progress_cb=retry_progress))
        try:
            await asyncio.wait_for(retry_started.wait(), timeout=5)
            graph.get_document.assert_awaited_once()
        finally:
            finish_delete.set()
    assert cleanup.result()["s3_deleted"] and retry.result()["status"] == "ok"
    assert await service.download_document(MEMORY, retry.result()["s3_uri"]) == request["content"]
