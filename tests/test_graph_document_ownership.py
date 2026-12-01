"""#541: imported and persisted references cannot authorize foreign S3 reads."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import tarfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from tests.fakes.inference_fakes import apply_graph_memory_baseline_env
from tests.test_p13_qdrant_backup_identity import (
    BACKUP_ID, DOCUMENT_KEYS, GRAPH_DATA, MEMORY_ID, _artifact_set, _service,
    backup_module,
)
from tests.test_p13_reindex_sources import _GraphSession, _SessionContext


BAD_REFERENCES = [
    "s3://foreign-bucket/memory-one/documents/source.txt",
    "s3://test-bucket/other-memory/documents/source.txt",
    "s3://test-bucket/memory-one/bank/activeContext.md",
    "s3://test-bucket/memory-one/_meta.json",
    "s3://test-bucket/_system/tokens.json",
    "memory-one/documents/",
    "memory-one/documents/../bank/activeContext.md",
    "s3://test-bucket/%6demory-one/documents/source.txt",
    "https://test-bucket/memory-one/documents/source.txt",
]


@pytest.fixture
def storage(monkeypatch):
    apply_graph_memory_baseline_env(monkeypatch)
    from mcp_memory.core.storage import StorageService

    service = StorageService.__new__(StorageService)
    service._bucket = "test-bucket"
    service._client = MagicMock()
    service._client_v4 = service._client
    service._client.get_object.side_effect = lambda **kw: {
        "Body": io.BytesIO(b"document"), "ContentLength": 8,
    }
    return service


@pytest.mark.parametrize("reference", BAD_REFERENCES)
async def test_document_download_rejects_reference_before_s3(storage, reference):
    with pytest.raises((ValueError, PermissionError)):
        await storage.download_document(MEMORY_ID, reference)
    storage._client.get_object.assert_not_called()


@pytest.mark.parametrize("as_uri", [False, True])
@pytest.mark.parametrize("filename", ["source.txt", "résumé 100%?#.txt", "%2e%2e%2fbank.txt"])
async def test_document_download_preserves_literal_valid_keys(storage, as_uri, filename):
    key = f"{MEMORY_ID}/documents/{filename}"
    reference = f"s3://test-bucket/{key}" if as_uri else key
    assert await storage.download_document(MEMORY_ID, reference) == b"document"
    storage._client.get_object.assert_called_once_with(Bucket="test-bucket", Key=key)


async def test_document_generation_has_its_own_storage_key(storage):
    from uuid import uuid4

    generations = [str(uuid4()), str(uuid4())]
    for document_id in generations:
        result = await storage.upload_document(
            MEMORY_ID, "source.txt", b"document", document_id=document_id,
        )
        assert result["key"] == f"{MEMORY_ID}/documents/by-id/{document_id}"
        assert storage.document_key(MEMORY_ID, result["uri"]) == result["key"]
        assert storage._client.put_object.call_args.kwargs["Key"] == result["key"]


@pytest.mark.parametrize("memory_id", ["", "memory-one\n", "memory-one/other", "_system"])
async def test_document_download_requires_canonical_memory_id(storage, memory_id):
    with pytest.raises((ValueError, PermissionError)):
        await storage.download_document(memory_id, f"{memory_id}/documents/source.txt")
    storage._client.get_object.assert_not_called()


def _graph_data(reference):
    data = copy.deepcopy(GRAPH_DATA)
    data["documents"] = [{
        "id": DOCUMENT_KEYS[0]["doc_id"],
        "filename": DOCUMENT_KEYS[0]["filename"],
        "uri": reference,
        "hash": DOCUMENT_KEYS[0]["hash"],
        "size_bytes": DOCUMENT_KEYS[0]["size_bytes"],
    }]
    return data


def _artifacts(reference, *, document_keys=None):
    artifacts = _artifact_set(document_keys=[] if document_keys is None else document_keys)
    graph_bytes = json.dumps(_graph_data(reference), ensure_ascii=False, indent=2).encode()
    artifacts["graph_data.json"] = graph_bytes
    manifest = json.loads(artifacts["manifest.json"])
    manifest["checksums"]["graph_data"] = hashlib.sha256(graph_bytes).hexdigest()
    artifacts["manifest.json"] = json.dumps(manifest).encode()
    return artifacts


def _archive(artifacts):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w:gz") as archive:
        for filename, content in artifacts.items():
            member = tarfile.TarInfo(f"backup/{filename}")
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return output.getvalue()


def _real_storage(service, storage, objects):
    service._storage = storage
    storage._client.get_object.side_effect = lambda *, Bucket, Key: {
        "Body": io.BytesIO(objects[Key]), "ContentLength": len(objects[Key]),
    }


@pytest.mark.parametrize("route", ["archive", "s3"])
@pytest.mark.parametrize("reference", BAD_REFERENCES)
async def test_restore_rejects_graph_uri_without_document_keys_before_effects(
    backup_module, storage, route, reference,
):
    artifacts = _artifacts(reference)
    if route == "archive":
        del artifacts["document_keys.json"]
    service, operations, objects = _service(backup_module, artifacts=artifacts)
    _real_storage(service, storage, objects)
    with pytest.raises((ValueError, PermissionError)):
        if route == "archive":
            await service.restore_from_archive(_archive(artifacts))
        else:
            await service.restore_backup(BACKUP_ID)
    assert not any(op in operations for op in ("graph.import", "vector.import"))
    storage._client.put_object.assert_not_called()
    storage._client.head_object.assert_not_called()
    assert all(call.kwargs["Key"].startswith(f"_backups/{BACKUP_ID}/")
               for call in storage._client.get_object.call_args_list)


@pytest.mark.parametrize("reference", BAD_REFERENCES)
async def test_backup_create_refuses_persisted_graph_uri(backup_module, storage, reference):
    service, operations, objects = _service(backup_module, memory_exists=True)
    _real_storage(service, storage, objects)
    service._graph.export_memory_data = AsyncMock(return_value=_graph_data(reference))
    with pytest.raises((ValueError, PermissionError)):
        await service.create_backup(MEMORY_ID)
    storage._client.get_object.assert_not_called()
    storage._client.put_object.assert_not_called()


@pytest.mark.parametrize("reference", BAD_REFERENCES)
async def test_download_refuses_historical_forged_document_key(backup_module, storage, reference):
    key = reference.split("/", 3)[-1] if reference.startswith("s3://") else reference
    forged = [{**DOCUMENT_KEYS[0], "key": key, "uri": reference}]
    artifacts = _artifacts(DOCUMENT_KEYS[0]["uri"], document_keys=forged)
    service, operations, objects = _service(backup_module, artifacts=artifacts)
    objects[key] = b"foreign bytes must never be read"
    _real_storage(service, storage, objects)
    with pytest.raises((ValueError, PermissionError)):
        await service.download_backup(BACKUP_ID, include_documents=True)
    assert all(call.kwargs["Key"].startswith(f"_backups/{BACKUP_ID}/")
               for call in storage._client.get_object.call_args_list)


@pytest.mark.parametrize("reference", BAD_REFERENCES)
async def test_direct_graph_import_refuses_unsafe_uri(monkeypatch, storage, reference):
    from tests.fakes.neo4j_fakes import bind_fake_neo4j

    graph = bind_fake_neo4j(monkeypatch)

    monkeypatch.setattr(graph, "get_settings", lambda: SimpleNamespace(s3_bucket_name="test-bucket"))
    service = graph.GraphService.__new__(graph.GraphService)
    service.get_memory = AsyncMock(side_effect=AssertionError("unexpected graph access"))
    with pytest.raises((ValueError, PermissionError)):
        await service.import_memory_data(_graph_data(reference))
    service.get_memory.assert_not_awaited()


@pytest.mark.parametrize("route", ["exists", "check", "presign", "reindex"])
@pytest.mark.parametrize("reference", BAD_REFERENCES[:5])
async def test_sibling_document_reads_require_same_ownership(storage, route, reference):
    with pytest.raises((ValueError, PermissionError)):
        if route == "exists":
            await storage.document_exists(reference, memory_id=MEMORY_ID)
        elif route == "check":
            await storage.check_documents([(MEMORY_ID, DOCUMENT_KEYS[0]["uri"]), (MEMORY_ID, reference)])
        elif route == "presign":
            await storage.get_signed_url(reference, memory_id=MEMORY_ID)
        else:
            await storage.read_reindex_object(MEMORY_ID, reference, 8)
    storage._client.get_object.assert_not_called()
    storage._client.head_object.assert_not_called()
    storage._client.generate_presigned_url.assert_not_called()


@pytest.mark.parametrize("full", [False, True])
async def test_valid_archive_round_trip_keeps_references_and_content(backup_module, storage, full):
    reference = DOCUMENT_KEYS[0]["uri"]
    keys = [{**DOCUMENT_KEYS[0], "hash": hashlib.sha256(b"document").hexdigest()}]
    artifacts = _artifacts(reference, document_keys=keys)
    service, operations, objects = _service(backup_module, artifacts=artifacts)
    objects[DOCUMENT_KEYS[0]["key"]] = b"document"
    _real_storage(service, storage, objects)
    downloaded = await service.download_backup(BACKUP_ID, include_documents=full)
    with tarfile.open(fileobj=io.BytesIO(downloaded), mode="r:gz") as archive:
        document_members = [member for member in archive.getmembers() if "/documents/" in member.name]
        assert len(document_members) == int(full)
        if full:
            assert archive.extractfile(document_members[0]).read() == b"document"
    service._graph.import_memory_data = AsyncMock(return_value={"documents": 1})
    result = await service.restore_from_archive(downloaded)
    assert result["status"] == "ok"
    service._graph.import_memory_data.assert_awaited_once_with(_graph_data(reference))
    assert operations == ["vector.preflight", "vector.import"]
    assert storage._client.put_object.call_count == int(full)


async def test_full_archive_refuses_original_bytes_that_fail_verification(backup_module, storage):
    keys = [{**DOCUMENT_KEYS[0], "hash": hashlib.sha256(b"original").hexdigest()}]
    artifacts, _ = _backup(*keys)
    service, _, objects = _service(backup_module, artifacts=artifacts)
    objects[keys[0]["key"]] = b"damaged!"
    _real_storage(service, storage, objects)

    with pytest.raises(ValueError, match="cannot include an original with a mismatched checksum"):
        await service.download_backup(BACKUP_ID, include_documents=True)


@pytest.mark.parametrize("reference", [None, "", DOCUMENT_KEYS[0]["uri"]])
async def test_direct_graph_import_keeps_valid_and_metadata_only_documents(monkeypatch, storage, reference):
    from tests.fakes.neo4j_fakes import bind_fake_neo4j

    graph = bind_fake_neo4j(monkeypatch)
    monkeypatch.setattr(graph, "get_settings", lambda: SimpleNamespace(s3_bucket_name="test-bucket"))
    service = graph.GraphService.__new__(graph.GraphService)
    service.get_memory = AsyncMock(return_value=None)
    session = _GraphSession([])
    service.session = lambda: _SessionContext(session)
    result = await service.import_memory_data(_graph_data(reference))
    assert result["documents"] == 1
    params = [params for query, params in session.calls if "CREATE (d:Document" in query]
    assert params[0]["uri"] == reference


@pytest.mark.parametrize("route", ["s3", "archive"])
async def test_restore_rejects_mismatched_graph_memory_before_effects(backup_module, storage, route):
    artifacts = _artifacts(DOCUMENT_KEYS[0]["uri"])
    data = json.loads(artifacts["graph_data.json"])
    data["memory"]["id"] = "other-memory"
    data["documents"] = []
    artifacts["graph_data.json"] = json.dumps(data, ensure_ascii=False, indent=2).encode()
    manifest = json.loads(artifacts["manifest.json"])
    manifest["checksums"]["graph_data"] = hashlib.sha256(artifacts["graph_data.json"]).hexdigest()
    artifacts["manifest.json"] = json.dumps(manifest).encode()
    service, operations, objects = _service(backup_module, artifacts=artifacts)
    _real_storage(service, storage, objects)
    with pytest.raises(ValueError, match="namespace mismatch"):
        if route == "s3":
            await service.restore_backup(BACKUP_ID)
        else:
            await service.restore_from_archive(_archive(artifacts))
    assert operations == []
    storage._client.put_object.assert_not_called()


async def test_upload_retains_provenance_bytes_without_copying_them_into_http_headers(storage):
    # Existing ownership fixture exercises the real S3 adapter and exact SDK args.
    sources = [{"author": {"agent": "qualification"}}]
    content = b'---\nauthorship_sources: [{"author":{"agent":"qualification"}}]\n---\nOrion'
    metadata = {"authorship_sources": sources, "source_path": "bank/projectbrief.md"}
    result = await storage.upload_document(MEMORY_ID, 'projectbrief.md', content, metadata=metadata)
    sent = storage._client.put_object.call_args.kwargs
    assert sent['Body'] == content
    assert 'authorship-sources' not in sent['Metadata']
    assert sent['Metadata']['source-path'] == 'bank/projectbrief.md'
    assert sent['Metadata']['doc-hash'] == hashlib.sha256(content).hexdigest() == result['hash']
    assert metadata == {"authorship_sources": sources, "source_path": "bank/projectbrief.md"}


# Native archive original identity, integrity, and legacy compatibility (#2535).

def _document(doc_id, filename, content):
    digest = hashlib.sha256(content).hexdigest()
    key = f"{MEMORY_ID}/documents/{digest[:8]}_{filename}"
    return {"doc_id": doc_id, "filename": filename, "uri": f"s3://test-bucket/{key}",
            "key": key, "hash": digest, "size_bytes": len(content)}


def _backup(*documents):
    artifacts = _artifact_set(document_keys=list(documents))
    graph = {**GRAPH_DATA, "documents": [
        {"id": document["doc_id"], **{field: document[field]
         for field in ("filename", "uri", "hash", "size_bytes")}}
        for document in documents
    ]}
    artifacts["graph_data.json"] = json.dumps(graph, ensure_ascii=False, indent=2).encode()
    manifest = json.loads(artifacts["manifest.json"])
    manifest["checksums"]["graph_data"] = hashlib.sha256(artifacts["graph_data.json"]).hexdigest()
    artifacts["manifest.json"] = json.dumps(manifest).encode()
    return artifacts, graph


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize("shared", [False, True])
async def test_repeated_display_names_round_trip(backup_module, storage, full, shared):
    first_content = b"first copy"
    second_content = first_content if shared else b"second copy"
    first = _document("doc-1", "résumé.txt", first_content)
    second = _document("doc-2", first["filename"], second_content)
    originals = {first["key"]: first_content, second["key"]: second_content}
    artifacts, graph = _backup(first, second)
    service, _, objects = _service(backup_module, artifacts=artifacts)
    objects.update(originals)
    _real_storage(service, storage, objects)

    downloaded = await service.download_backup(BACKUP_ID, include_documents=full)
    with tarfile.open(fileobj=io.BytesIO(downloaded), mode="r:gz") as archive:
        members = [name for name in archive.getnames() if "/documents/" in name]
        assert len(members) == (len(originals) if full else 0)
        assert len(set(members)) == len(members)
        assert all(first["filename"] not in name for name in members)
    service._graph.import_memory_data = AsyncMock(return_value={"documents": 2})
    result = await service.restore_from_archive(downloaded)
    actual = {call.kwargs["Key"]: call.kwargs["Body"]
              for call in storage._client.put_object.call_args_list}
    assert actual == (originals if full else {})
    assert result["s3_documents_uploaded"] == (len(originals) if full else 0)
    service._graph.import_memory_data.assert_awaited_once_with(graph)


@pytest.mark.parametrize("fault", ["index_checksum", "missing_original", "original_digest"])
async def test_full_archive_validates_every_original_before_any_write(backup_module, fault):
    first = _document("doc-1", "first.txt", b"one")
    second = _document("doc-2", "second.txt", b"two")
    artifacts, _ = _backup(first, second)
    exporter, _, objects = _service(backup_module, artifacts=artifacts)
    objects.update({first["key"]: b"one", second["key"]: b"two"})
    downloaded = await exporter.download_backup(BACKUP_ID, include_documents=True)
    with tarfile.open(fileobj=io.BytesIO(downloaded), mode="r:gz") as archive:
        files = {member.name.partition("/")[2]: archive.extractfile(member).read()
                 for member in archive.getmembers()}
    last = next(name for name, content in files.items() if content == b"two")
    if fault == "index_checksum":
        files["document_keys.json"] += b"\n"
        error = "document keys checksum"
    elif fault == "missing_original":
        del files[last]
        error = "expected originals"
    else:
        files[last] = b"Two"
        error = "recorded digest"

    restorer, operations, restored = _service(backup_module)
    with pytest.raises(ValueError, match=error):
        await restorer.restore_from_archive(_archive(files))
    assert operations == []
    assert restored == {}


@pytest.mark.parametrize("fault", ["missing", "invalid_digest", "invalid_size"])
async def test_download_requires_intact_originals_for_a_full_archive(backup_module, fault):
    original = _document("doc-1", "document.txt", b"document")
    if fault == "invalid_size":
        original["size_bytes"] += 1
    artifacts, _ = _backup(original)
    service, _, objects = _service(backup_module, artifacts=artifacts)
    if fault != "missing":
        objects[original["key"]] = b"Document" if fault == "invalid_digest" else b"document"
    if fault == "missing":
        service._storage.download_document = AsyncMock(side_effect=FileNotFoundError)
        with pytest.raises(FileNotFoundError):
            await service.download_backup(BACKUP_ID, include_documents=True)
    else:
        message = "mismatched checksum" if fault == "invalid_digest" else "recorded size"
        with pytest.raises(ValueError, match=message):
            await service.download_backup(BACKUP_ID, include_documents=True)


def test_archive_filename_requires_an_exact_safe_basename(backup_module):
    assert backup_module._archive_filename("2026 – résumé.txt") == "2026 – résumé.txt"
    with pytest.raises(ValueError, match="Invalid archive document filename"):
        backup_module._archive_filename("folder/report.txt")


@pytest.mark.parametrize("filename", ["Q3\\report.pdf", "notes\tdraft.md", "."])
@pytest.mark.parametrize("mode", ["light", "full", "legacy"])
async def test_archive_preserves_ingested_display_name_as_metadata(
    backup_module, storage, filename, mode,
):
    from mcp_memory.core.reindex import ReindexService

    content = b"document"
    original = _document("doc-1", filename, content)
    artifacts, graph = _backup(original)
    service, _, objects = _service(backup_module, artifacts=artifacts)
    objects[original["key"]] = content
    _real_storage(service, storage, objects)
    service._graph.import_memory_data = AsyncMock(return_value={"documents": 1})

    if mode == "legacy":
        archive = _archive({**artifacts, f"documents/{filename}": content})
    else:
        archive = await service.download_backup(BACKUP_ID, include_documents=mode == "full")
    result = await service.restore_from_archive(archive)

    service._graph.import_memory_data.assert_awaited_once_with(graph)
    assert result["s3_documents_uploaded"] == int(mode != "light")
    if mode != "light":
        metadata = storage._client.put_object.call_args.kwargs["Metadata"]
        assert metadata["original-filename"] == ReindexService._stored_filename(filename)


async def test_full_archive_original_needs_one_header(backup_module, monkeypatch):
    content = b"document"
    original = _document("doc-1", "report.pdf", content)
    artifacts, _ = _backup(original)
    service, _, objects = _service(backup_module, artifacts=artifacts)
    objects[original["key"]] = content

    alternate = f"{MEMORY_ID}/2026-07-31T00-00-00"
    objects.update({f"_backups/{alternate}/{name}": data for name, data in artifacts.items()})
    monkeypatch.setattr(backup_module, "MAX_ARCHIVE_MEMBERS", 5)
    manifest_paths = set()
    for backup_id in (BACKUP_ID, alternate):
        archive = await service.download_backup(backup_id, include_documents=True)
        assert backup_module.BackupService._archive_memory_id(archive) == MEMORY_ID
        with backup_module._open_bounded_archive(archive) as tar:
            manifest_paths.add(backup_module._archive_manifest_path(tar))
    assert len(manifest_paths) == 2


@pytest.mark.parametrize("full", [False, True])
async def test_archive_original_upload_failure_respects_format(backup_module, storage, full):
    content = b"document"
    original = _document("doc-1", "report.pdf", content)
    artifacts, _ = _backup(original)
    exporter, _, objects = _service(backup_module, artifacts=artifacts)
    objects[original["key"]] = content
    if full:
        archive = await exporter.download_backup(BACKUP_ID, include_documents=True)
    else:
        archive = _archive({**artifacts, "documents/report.pdf": content})

    restorer, operations, restored = _service(backup_module)
    _real_storage(restorer, storage, restored)
    storage._client.put_object.side_effect = OSError("storage offline")
    if full:
        with pytest.raises(OSError, match="storage offline"):
            await restorer.restore_from_archive(archive)
        assert operations == ["vector.preflight"]
    else:
        result = await restorer.restore_from_archive(archive)
        assert operations == ["vector.preflight", "graph.import", "vector.import"]
        assert result["s3_documents_uploaded"] == 0
        assert result["s3_documents_skipped"] == 1
    storage._client.put_object.assert_called_once()


@pytest.mark.parametrize("version", ["1.6.0", "1.6.5"])
def test_historical_full_archive_originals_match_the_archived_index(backup_module, version):
    fixture = Path(__file__).parent / "fixtures" / "backups_16" / f"long-full-{version}.tar.gz"
    service, _, _ = _service(backup_module)
    with backup_module._open_bounded_archive(fixture.read_bytes()) as archive:
        manifest_path = backup_module._archive_manifest_path(archive)
        prefix = manifest_path.removesuffix("manifest.json")
        manifest = json.loads(backup_module._read_archive_member(archive, manifest_path))
        graph = json.loads(backup_module._read_archive_member(archive, prefix + "graph_data.json"))
        raw_keys = backup_module._read_archive_member(archive, prefix + "document_keys.json")
        bucket = json.loads(raw_keys)[0]["uri"].split("/")[2]
        service._storage._bucket = bucket
        document_keys = backup_module._read_document_index(manifest, raw_keys)
        originals = service._archive_originals(manifest["memory_id"], graph, document_keys)
        uploads = service._preflight_originals(archive, prefix, originals, full=False, indexed=True)
    assert {key for _, key in uploads} == originals.keys()
    assert uploads
