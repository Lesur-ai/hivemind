# -*- coding: utf-8 -*-
"""#277 integration locks for the real Graph Memory Qdrant consumer.

The tests use qdrant-client 1.20's local persistence engine rather than a
hand-written fake, so collection metadata, exact counts, filters, payloads and
restart round-trips exercise the same public client API as Qdrant 1.16.
"""

from __future__ import annotations

import os
import sys
import uuid
import warnings
from types import SimpleNamespace

import pytest
from qdrant_client import QdrantClient, models as qmodels

from hivemind_inference import EmbeddingResult
from hivemind_inference.collection_identity import (
    build_embedding_collection_identity,
    canonical_qdrant_collection_name,
)
from mcp_memory.core.models import Chunk
from mcp_memory.core.vector_store import (
    LEGACY_PREFIX_DIAGNOSTIC,
    EmbeddingCollectionReindexRequired,
    EmbeddingCollectionUnavailable,
    VectorStoreService,
    _ResolvedCollection,
    _reset_legacy_prefix_diagnostic_for_tests,
)
from tests.fakes.inference_fakes import make_embedding_profile


def _result(*vectors, resolved_model="provider-model") -> EmbeddingResult:
    return EmbeddingResult(
        vectors=vectors or ((1.0, 0.0, 0.0),),
        configured_model="test-embedding-model",
        resolved_model=resolved_model,
        model_evidence="provider_reported",
        effective_dimensions=3,
    )


def _chunk(text="alpha") -> Chunk:
    return Chunk(
        text=text,
        index=0,
        total_chunks=1,
        char_count=len(text),
        token_estimate=1,
    )


class _CountingClient:
    def __init__(self, client):
        self._client = client
        self.scroll_calls = []

    def __getattr__(self, name):
        return getattr(self._client, name)

    def scroll(self, *args, **kwargs):
        self.scroll_calls.append(kwargs)
        return self._client.scroll(*args, **kwargs)


class _ConcurrentCreateClient(_CountingClient):
    def __init__(self, client, name: str, identity: dict, memory_id: str):
        super().__init__(client)
        self._name = name
        self._identity = identity
        self._memory_id = memory_id
        self._canonical_checks = 0

    def collection_exists(self, name):
        if name == self._name:
            self._canonical_checks += 1
            if self._canonical_checks == 2 and not self._client.collection_exists(name):
                self._client.create_collection(
                    collection_name=name,
                    vectors_config=qmodels.VectorParams(
                        size=3, distance=qmodels.Distance.COSINE
                    ),
                    metadata=self._identity,
                )
                self._client.upsert(
                    collection_name=name,
                    points=[
                        qmodels.PointStruct(
                            id=1,
                            vector=[1.0, 0.0, 0.0],
                            payload={
                                "memory_id": [
                                    self._memory_id,
                                    "foreign-memory",
                                ],
                                "doc_id": "doc-race",
                            },
                        )
                    ],
                )
        return self._client.collection_exists(name)


def _seed_collection(client, profile, memory_id: str, count: int) -> str:
    identity = build_embedding_collection_identity(
        memory_id, profile, _result()
    )
    name = canonical_qdrant_collection_name(memory_id)
    client.create_collection(
        collection_name=name,
        vectors_config=qmodels.VectorParams(
            size=3, distance=qmodels.Distance.COSINE
        ),
        metadata=identity.to_mapping(),
    )
    if count:
        client.upsert(
            collection_name=name,
            points=[
                qmodels.PointStruct(
                    id=index,
                    vector=[1.0, 0.0, 0.0],
                    payload={
                        "memory_id": memory_id,
                        "doc_id": f"doc-{index}",
                        "text": f"point-{index}",
                    },
                )
                for index in range(count)
            ],
        )
    return name


@pytest.fixture
def profile():
    return make_embedding_profile(expected_dimensions=3)


@pytest.fixture
def client(tmp_path):
    instance = QdrantClient(path=str(tmp_path / "qdrant"))
    try:
        yield instance
    finally:
        instance.close()


@pytest.fixture
def store(client, profile):
    return VectorStoreService(
        client=client,
        profile=profile,
        legacy_prefix="memory_",
    )


class TestCanonicalCollectionResolution:
    async def test_status_exposes_persisted_model_and_current_profile_without_adopting_drift(self, store, client, profile):
        from dataclasses import replace
        await store.store_chunks("memory-provenance", "doc-1", "source.md", [_chunk()], embedding_result=_result())
        status = await store.get_collection_info("memory-provenance", include_identity=True)
        identity = status["embedding_identity"]
        assert status["state"] == "ready"
        assert identity["configured"] == {"provider": "openai-compatible", "model": "test-embedding-model", "dimensions": 3}
        assert identity["persisted"]["model"] == "test-embedding-model"
        assert identity["persisted"]["resolved_model"] == "provider-model"
        assert identity["persisted"]["model_evidence"] == "provider_reported"
        assert identity["persisted"]["dimensions"] == 3
        assert identity["persisted"]["profile_fingerprint"] == status["profile_fingerprint"]
        changed = replace(profile, configured_model="replacement-model")
        restarted = VectorStoreService(client=client, profile=changed, legacy_prefix="memory_")
        incompatible = await restarted.get_collection_info("memory-provenance", include_identity=True)
        assert incompatible["state"] == "reindex_required"
        assert incompatible["reason"] == "static_profile_mismatch"
        assert incompatible["embedding_identity"]["configured"]["model"] == "replacement-model"
        assert incompatible["embedding_identity"]["persisted"] == identity["persisted"]
        with pytest.raises(EmbeddingCollectionReindexRequired):
            await restarted.search("memory-provenance", embedding_result=_result())
        assert (await store.get_collection_info("memory-provenance"))["points_count"] == 1
        assert "endpoint" not in str(identity) and "api_key" not in str(identity)

    async def test_fresh_store_creates_exact_metadata_and_survives_restart(
        self, tmp_path, profile
    ):
        path = tmp_path / "restart"
        memory_id = "a-b"
        result = _result()

        first_client = QdrantClient(path=str(path))
        first = VectorStoreService(
            client=first_client, profile=profile, legacy_prefix="memory_"
        )
        assert await first.store_chunks(
            memory_id,
            "doc-1",
            "source.txt",
            [_chunk()],
            embedding_result=result,
        ) == 1
        name = canonical_qdrant_collection_name(memory_id)
        info = first_client.get_collection(name)
        assert info.config.metadata == build_embedding_collection_identity(
            memory_id, profile, result
        ).to_mapping()
        assert not first_client.collection_exists("memory_a_b")
        first_client.close()

        second_client = QdrantClient(path=str(path))
        try:
            second = VectorStoreService(
                client=second_client, profile=profile, legacy_prefix="memory_"
            )
            status = await second.get_collection_info(memory_id)
            assert status["state"] == "ready"
            assert status["points_count"] == 1
            assert "collection_name" not in status
        finally:
            second_client.close()

    async def test_empty_legacy_is_untouched_and_canonical_is_distinct(
        self, client, profile
    ):
        client.create_collection(
            collection_name="memory_a_b",
            vectors_config=qmodels.VectorParams(
                size=3, distance=qmodels.Distance.COSINE
            ),
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        await service.store_chunks(
            "a-b",
            "doc-1",
            "source.txt",
            [_chunk()],
            embedding_result=_result(),
        )

        assert client.collection_exists("memory_a_b")
        assert client.count("memory_a_b", exact=True).count == 0
        assert client.collection_exists(canonical_qdrant_collection_name("a-b"))

    async def test_nonempty_legacy_blocks_without_canonical_mutation(
        self, client, profile
    ):
        client.create_collection(
            collection_name="memory_a_b",
            vectors_config=qmodels.VectorParams(
                size=3, distance=qmodels.Distance.COSINE
            ),
        )
        client.upsert(
            collection_name="memory_a_b",
            points=[
                qmodels.PointStruct(
                    id=1,
                    vector=[1.0, 0.0, 0.0],
                    payload={"memory_id": "a_b"},
                )
            ],
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await service.store_chunks(
                "a-b",
                "doc-1",
                "source.txt",
                [_chunk()],
                embedding_result=_result(),
            )

        assert excinfo.value.reason == "legacy_nonempty"
        assert not client.collection_exists(
            canonical_qdrant_collection_name("a-b")
        )
        assert client.count("memory_a_b", exact=True).count == 1

    @pytest.mark.optional
    async def test_pinned_qdrant_server_contract_when_available(self, profile):
        url = os.environ.get("HIVEMIND_QDRANT_TEST_URL")
        if not url:
            pytest.skip("set HIVEMIND_QDRANT_TEST_URL for Qdrant 1.16 server proof")
        server_client = QdrantClient(url=url, timeout=10)
        memory_id = f"P13_{uuid.uuid4().hex}"
        name = canonical_qdrant_collection_name(memory_id)
        service = VectorStoreService(
            client=server_client,
            profile=profile,
            legacy_prefix="memory_",
        )
        try:
            assert await service.store_chunks(
                memory_id,
                "doc-1",
                "source.txt",
                [_chunk()],
                embedding_result=_result(),
            ) == 1
            info = server_client.get_collection(name)
            assert info.config.metadata["memory_namespace"] == memory_id
            assert set(info.payload_schema) >= {"memory_id", "doc_id"}
            found = await service.search(
                memory_id,
                embedding_result=_result(),
            )
            assert [item.chunk.text for item in found] == ["alpha"]
            assert await service.delete_document_chunks(memory_id, "doc-1") == 1
            assert await service.delete_collection(memory_id) is True
            assert not server_client.collection_exists(name)
        finally:
            if server_client.collection_exists(name):
                server_client.delete_collection(name)
            server_client.close()

    async def test_live_profile_failure_is_typed_unavailable_without_mutation(
        self, client, profile, monkeypatch
    ):
        memory_id = "memory-one"
        name = _seed_collection(client, profile, memory_id, 1)

        def fail_profile():
            raise RuntimeError("secret-live-profile")

        monkeypatch.setitem(
            sys.modules,
            "mcp_memory.core.inference_runtime",
            SimpleNamespace(resolved_embedding_profile=fail_profile),
        )
        service = VectorStoreService(
            client=client, profile=None, legacy_prefix="memory_"
        )

        with pytest.raises(EmbeddingCollectionUnavailable) as search_error:
            await service.search(memory_id, embedding_result=_result())
        assert search_error.value.reason == "embedding_profile_unavailable"

        assert await service.get_collection_info(memory_id) == {
            "state": "unavailable",
            "reason": "embedding_profile_unavailable",
        }

        with pytest.raises(EmbeddingCollectionUnavailable) as store_error:
            await service.store_chunks(
                memory_id,
                "doc-new",
                "source.txt",
                [_chunk()],
                embedding_result=_result(),
            )
        assert store_error.value.reason == "embedding_profile_unavailable"
        assert client.count(name, exact=True).count == 1


class TestDriftAndOwnershipGuards:
    async def test_copied_fingerprint_does_not_validate_tampered_metadata(
        self, client, profile
    ):
        memory_id = "memory-one"
        result = _result()
        identity = build_embedding_collection_identity(
            memory_id, profile, result
        ).to_mapping()
        identity["configured_model"] = "foreign-model"
        name = canonical_qdrant_collection_name(memory_id)
        client.create_collection(
            collection_name=name,
            vectors_config=qmodels.VectorParams(
                size=3, distance=qmodels.Distance.COSINE
            ),
            metadata=identity,
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        status = await service.get_collection_info(memory_id)

        assert status == {
            "state": "reindex_required",
            "reason": "fingerprint_mismatch",
        }

    async def test_multivalue_owner_returned_by_search_blocks_all_results(
        self, client, profile
    ):
        memory_id = "memory-one"
        result = _result()
        identity = build_embedding_collection_identity(
            memory_id, profile, result
        ).to_mapping()
        name = canonical_qdrant_collection_name(memory_id)
        client.create_collection(
            collection_name=name,
            vectors_config=qmodels.VectorParams(
                size=3, distance=qmodels.Distance.COSINE
            ),
            metadata=identity,
        )
        client.upsert(
            collection_name=name,
            points=[
                qmodels.PointStruct(
                    id=1,
                    vector=[1.0, 0.0, 0.0],
                    payload={
                        "memory_id": memory_id,
                        "doc_id": "doc-1",
                        "text": "owned",
                        "chunk_index": 0,
                        "total_chunks": 1,
                    },
                ),
                qmodels.PointStruct(
                    id=2,
                    vector=[1.0, 0.0, 0.0],
                    payload={
                        "memory_id": [memory_id, "foreign-memory"],
                        "doc_id": "doc-2",
                        "text": "foreign",
                        "chunk_index": 0,
                        "total_chunks": 1,
                    },
                ),
            ],
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await service.search(memory_id, embedding_result=result)

        assert excinfo.value.reason == "payload_ownership_mismatch"

    async def test_multivalue_owner_cannot_pass_before_collection_deletion(
        self, client, profile
    ):
        memory_id = "memory-one"
        identity = build_embedding_collection_identity(
            memory_id, profile, _result()
        ).to_mapping()
        name = canonical_qdrant_collection_name(memory_id)
        client.create_collection(
            collection_name=name,
            vectors_config=qmodels.VectorParams(
                size=3, distance=qmodels.Distance.COSINE
            ),
            metadata=identity,
        )
        client.upsert(
            collection_name=name,
            points=[
                qmodels.PointStruct(
                    id=1,
                    vector=[1.0, 0.0, 0.0],
                    payload={
                        "memory_id": [memory_id, "foreign-memory"],
                        "doc_id": "doc-1",
                    },
                )
            ],
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await service.delete_collection(memory_id)

        assert excinfo.value.reason == "payload_ownership_mismatch"
        assert client.collection_exists(name)
        assert client.count(name, exact=True).count == 1

    async def test_multivalue_owner_blocks_append_and_import_mutations(
        self, client, profile
    ):
        memory_id = "memory-one"
        identity = build_embedding_collection_identity(
            memory_id, profile, _result()
        )
        name = canonical_qdrant_collection_name(memory_id)
        client.create_collection(
            collection_name=name,
            vectors_config=qmodels.VectorParams(
                size=3, distance=qmodels.Distance.COSINE
            ),
            metadata=identity.to_mapping(),
        )
        client.upsert(
            collection_name=name,
            points=[
                qmodels.PointStruct(
                    id=1,
                    vector=[1.0, 0.0, 0.0],
                    payload={
                        "memory_id": [memory_id, "foreign-memory"],
                        "doc_id": "doc-1",
                    },
                )
            ],
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        with pytest.raises(EmbeddingCollectionReindexRequired):
            await service.store_chunks(
                memory_id,
                "doc-new",
                "source.txt",
                [_chunk()],
                embedding_result=_result(),
            )
        with pytest.raises(EmbeddingCollectionReindexRequired):
            await service.import_collection(
                memory_id,
                [
                    {
                        "id": 2,
                        "vector": [1.0, 0.0, 0.0],
                        "payload": {
                            "memory_id": memory_id,
                            "doc_id": "doc-new",
                        },
                    }
                ],
                identity=identity.to_mapping(),
            )

        assert client.count(name, exact=True).count == 1

    async def test_multivalue_doc_id_cannot_be_counted_or_deleted(
        self, client, profile
    ):
        memory_id = "memory-one"
        name = _seed_collection(client, profile, memory_id, 0)
        client.upsert(
            collection_name=name,
            points=[
                qmodels.PointStruct(
                    id=1,
                    vector=[1.0, 0.0, 0.0],
                    payload={
                        "memory_id": memory_id,
                        "doc_id": ["doc-1", "foreign-doc"],
                    },
                )
            ],
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        with pytest.raises(EmbeddingCollectionReindexRequired) as count_error:
            await service.count_document_chunks(memory_id, "doc-1")
        assert count_error.value.reason == "payload_schema_mismatch"

        with pytest.raises(EmbeddingCollectionReindexRequired) as delete_error:
            await service.delete_document_chunks(memory_id, "doc-1")
        assert delete_error.value.reason == "payload_schema_mismatch"
        assert client.count(name, exact=True).count == 1

    async def test_unrelated_ownership_contradiction_blocks_document_delete(
        self, client, profile
    ):
        memory_id = "memory-one"
        name = _seed_collection(client, profile, memory_id, 0)
        client.upsert(
            collection_name=name,
            points=[
                qmodels.PointStruct(
                    id=1,
                    vector=[1.0, 0.0, 0.0],
                    payload={"memory_id": memory_id, "doc_id": "target"},
                ),
                qmodels.PointStruct(
                    id=2,
                    vector=[1.0, 0.0, 0.0],
                    payload={
                        "memory_id": [memory_id, "foreign-memory"],
                        "doc_id": "unrelated",
                    },
                ),
            ],
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await service.delete_document_chunks(memory_id, "target")

        assert excinfo.value.reason == "payload_ownership_mismatch"
        assert client.count(name, exact=True).count == 2

    async def test_list_doc_ids_detects_foreign_scalar_in_canonical_collection(
        self, client, profile
    ):
        memory_id = "memory-one"
        name = _seed_collection(client, profile, memory_id, 1)
        client.upsert(
            collection_name=name,
            points=[
                qmodels.PointStruct(
                    id=1000,
                    vector=[1.0, 0.0, 0.0],
                    payload={
                        "memory_id": "foreign-memory",
                        "doc_id": "foreign-doc",
                    },
                )
            ],
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await service.list_doc_ids(memory_id)

        assert excinfo.value.reason == "payload_ownership_mismatch"

    async def test_dynamic_model_evidence_drift_blocks_query(self, store):
        await store.store_chunks(
            "memory-one",
            "doc-1",
            "source.txt",
            [_chunk()],
            embedding_result=_result(),
        )

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await store.search(
                "memory-one",
                embedding_result=_result(resolved_model="changed-model"),
            )

        assert excinfo.value.reason == "dynamic_evidence_mismatch"


class TestBackupIdentityBoundary:
    async def test_export_import_round_trips_identity_and_points(
        self, tmp_path, profile
    ):
        source_client = QdrantClient(path=str(tmp_path / "source"))
        target_client = QdrantClient(path=str(tmp_path / "target"))
        try:
            source = VectorStoreService(
                client=source_client, profile=profile, legacy_prefix="memory_"
            )
            target = VectorStoreService(
                client=target_client, profile=profile, legacy_prefix="memory_"
            )
            result = _result()
            await source.store_chunks(
                "memory-one",
                "doc-1",
                "source.txt",
                [_chunk()],
                embedding_result=result,
            )

            bundle = await source.export_collection("memory-one")
            await target.preflight_import(
                "memory-one", bundle["identity"], bundle["points"]
            )
            assert await target.import_collection(
                "memory-one",
                bundle["points"],
                identity=bundle["identity"],
            ) == 1
            restored = await target.export_collection("memory-one")

            assert restored == bundle
        finally:
            source_client.close()
            target_client.close()

    async def test_incompatible_backup_is_refused_before_collection_creation(
        self, client, profile
    ):
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )
        identity = build_embedding_collection_identity(
            "memory-one", profile, _result()
        ).to_mapping()
        identity["dimensions"] = 4

        with pytest.raises(EmbeddingCollectionReindexRequired):
            await service.preflight_import("memory-one", identity, [])

        assert not client.collection_exists(
            canonical_qdrant_collection_name("memory-one")
        )

    @pytest.mark.parametrize(
        "point_id",
        ["1", "not-a-uuid", -1, 1 << 64, True],
    )
    async def test_preflight_rejects_point_ids_qdrant_cannot_accept(
        self, client, profile, point_id
    ):
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )
        identity = build_embedding_collection_identity(
            "memory-one", profile, _result()
        ).to_mapping()
        points = [
            {
                "id": point_id,
                "vector": [1.0, 0.0, 0.0],
                "payload": {"memory_id": "memory-one", "doc_id": "doc-1"},
            }
        ]

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await service.preflight_import("memory-one", identity, points)

        assert excinfo.value.reason == "backup_point_invalid"
        assert not client.collection_exists(
            canonical_qdrant_collection_name("memory-one")
        )

    async def test_integer_point_ids_remain_restorable_in_export(
        self, client, profile
    ):
        memory_id = "memory-one"
        identity = build_embedding_collection_identity(
            memory_id, profile, _result()
        )
        name = canonical_qdrant_collection_name(memory_id)
        client.create_collection(
            collection_name=name,
            vectors_config=qmodels.VectorParams(
                size=3, distance=qmodels.Distance.COSINE
            ),
            metadata=identity.to_mapping(),
        )
        client.upsert(
            collection_name=name,
            points=[
                qmodels.PointStruct(
                    id=1,
                    vector=[1.0, 0.0, 0.0],
                    payload={"memory_id": memory_id, "doc_id": "doc-1"},
                )
            ],
        )
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )

        bundle = await service.export_collection(memory_id)
        await service.preflight_import(
            memory_id,
            bundle["identity"],
            bundle["points"],
        )

        assert bundle["points"][0]["id"] == 1
        assert type(bundle["points"][0]["id"]) is int

    async def test_preflight_rejects_multivalue_document_identity(
        self, client, profile
    ):
        memory_id = "memory-one"
        service = VectorStoreService(
            client=client, profile=profile, legacy_prefix="memory_"
        )
        identity = build_embedding_collection_identity(
            memory_id, profile, _result()
        ).to_mapping()

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await service.preflight_import(
                memory_id,
                identity,
                [
                    {
                        "id": 1,
                        "vector": [1.0, 0.0, 0.0],
                        "payload": {
                            "memory_id": memory_id,
                            "doc_id": ["doc-1", "foreign-doc"],
                        },
                    }
                ],
            )

        assert excinfo.value.reason == "payload_schema_mismatch"

    async def test_import_scans_a_concurrently_created_exact_collection(
        self, client, profile
    ):
        memory_id = "memory-one"
        identity = build_embedding_collection_identity(
            memory_id, profile, _result()
        )
        name = canonical_qdrant_collection_name(memory_id)
        racing_client = _ConcurrentCreateClient(
            client,
            name,
            identity.to_mapping(),
            memory_id,
        )
        service = VectorStoreService(
            client=racing_client,
            profile=profile,
            legacy_prefix="memory_",
        )

        with pytest.raises(EmbeddingCollectionReindexRequired) as excinfo:
            await service.import_collection(
                memory_id,
                [
                    {
                        "id": 2,
                        "vector": [1.0, 0.0, 0.0],
                        "payload": {
                            "memory_id": memory_id,
                            "doc_id": "doc-new",
                        },
                    }
                ],
                identity=identity.to_mapping(),
            )

        assert excinfo.value.reason == "payload_ownership_mismatch"
        assert client.count(name, exact=True).count == 1


class TestLegacyPrefixDiagnostic:
    def test_nondefault_prefix_warns_once_without_echoing_value(
        self, client, profile
    ):
        _reset_legacy_prefix_diagnostic_for_tests()
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            VectorStoreService(
                client=client,
                profile=profile,
                legacy_prefix="secret-tenant-value",
            )
            VectorStoreService(
                client=client,
                profile=profile,
                legacy_prefix="another-value",
            )

        assert [str(item.message) for item in caught] == [
            LEGACY_PREFIX_DIAGNOSTIC
        ]
        assert "secret-tenant-value" not in str(caught[0].message)


class TestResolverCostBounds:
    async def test_status_and_search_do_not_scroll_the_collection(
        self, client, profile
    ):
        memory_id = "memory-one"
        _seed_collection(client, profile, memory_id, 700)
        counting_client = _CountingClient(client)
        service = VectorStoreService(
            client=counting_client,
            profile=profile,
            legacy_prefix="memory_",
        )

        status = await service.get_collection_info(memory_id)
        assert status["state"] == "ready"
        assert status["points_count"] == 700
        assert counting_client.scroll_calls == []

        results = await service.search(
            memory_id,
            embedding_result=_result(),
        )
        assert len(results) == 5
        assert counting_client.scroll_calls == []

    async def test_import_scans_existing_ownership_once_not_per_batch(
        self, client, profile
    ):
        memory_id = "memory-one"
        _seed_collection(client, profile, memory_id, 600)
        identity = build_embedding_collection_identity(
            memory_id, profile, _result()
        )
        points = [
            {
                "id": 1000 + index,
                "vector": [1.0, 0.0, 0.0],
                "payload": {
                    "memory_id": memory_id,
                    "doc_id": f"new-doc-{index}",
                },
            }
            for index in range(600)
        ]
        counting_client = _CountingClient(client)
        service = VectorStoreService(
            client=counting_client,
            profile=profile,
            legacy_prefix="memory_",
        )

        imported = await service.import_collection(
            memory_id,
            points,
            identity=identity.to_mapping(),
            batch_size=100,
        )

        assert imported == 600
        assert len(counting_client.scroll_calls) == 3
        assert client.count(
            canonical_qdrant_collection_name(memory_id),
            exact=True,
        ).count == 1200


class TestDeleteCollectionSelectorRevalidation:
    @pytest.mark.parametrize(
        ("second_name", "second_alias", "expected_reason"),
        [
            (
                "collection-one",
                "active-alias",
                "active_alias_delete_unsupported",
            ),
            ("collection-two", None, "collection_race"),
        ],
        ids=("alias-appears", "physical-target-changes"),
    )
    async def test_refuses_before_delete(
        self,
        profile,
        second_name,
        second_alias,
        expected_reason,
    ):
        identity = build_embedding_collection_identity(
            "memory-one",
            profile,
            _result(),
        )

        class Client:
            def __init__(self):
                self.delete_calls = []

            def delete_collection(self, *, collection_name):
                self.delete_calls.append(collection_name)

        client = Client()
        service = VectorStoreService(
            client=client,
            profile=profile,
            legacy_prefix="memory_",
        )
        resolutions = iter(
            [
                _ResolvedCollection(
                    name="collection-one",
                    identity=identity,
                    points_count=0,
                ),
                _ResolvedCollection(
                    name=second_name,
                    identity=identity,
                    points_count=0,
                    active_alias=second_alias,
                ),
            ]
        )
        service._resolve_collection = lambda *_args, **_kwargs: next(
            resolutions
        )
        service._validate_owner = lambda *_args, **_kwargs: None

        with pytest.raises(EmbeddingCollectionUnavailable) as refusal:
            await service.delete_collection("memory-one")

        assert refusal.value.reason == expected_reason
        assert client.delete_calls == []


class TestSingleResolverCoverage:
    @pytest.mark.parametrize(
        ("method_name", "args", "kwargs"),
        [
            ("ensure_collection", ("memory-one",), {}),
            ("delete_collection", ("memory-one",), {}),
            (
                "store_chunks",
                ("memory-one", "doc-1", "source.txt", [_chunk()]),
                {"embedding_result": _result()},
            ),
            (
                "search",
                ("memory-one",),
                {"embedding_result": _result()},
            ),
            (
                "delete_document_chunks",
                ("memory-one", "doc-1"),
                {},
            ),
            (
                "count_document_chunks",
                ("memory-one", "doc-1"),
                {},
            ),
            ("list_doc_ids", ("memory-one",), {}),
            ("export_collection", ("memory-one",), {}),
            (
                "preflight_import",
                ("memory-one",),
                {"identity": None, "points": []},
            ),
            (
                "import_collection",
                ("memory-one", []),
                {"identity": None},
            ),
            ("get_collection_info", ("memory-one",), {}),
        ],
    )
    async def test_every_semantic_method_reaches_the_one_resolver_before_io(
        self,
        method_name,
        args,
        kwargs,
        profile,
    ):
        class NoIoClient:
            def __getattr__(self, name):
                raise AssertionError("Qdrant I/O bypassed the resolver")

        class ResolverReached(Exception):
            pass

        service = VectorStoreService(
            client=NoIoClient(),
            profile=profile,
            legacy_prefix="memory_",
        )
        calls = []

        def stop_at_resolver(*resolver_args, **resolver_kwargs):
            calls.append((resolver_args, resolver_kwargs))
            raise ResolverReached

        service._resolve_collection = stop_at_resolver
        if method_name in {"preflight_import", "import_collection"}:
            kwargs["identity"] = build_embedding_collection_identity(
                "memory-one", profile, _result()
            ).to_mapping()

        with pytest.raises(ResolverReached):
            await getattr(service, method_name)(*args, **kwargs)

        assert len(calls) == 1


async def test_empty_active_document_set_excludes_populated_collection(store):
    """An empty allowlist must never become a memory-wide candidate search."""
    result = _result()
    assert await store.store_chunks(
        "memory-one", "candidate-doc", "candidate.md", [_chunk("candidate evidence")],
        embedding_result=result,
    ) == 1
    # Positive control: the collection contains a searchable owned passage.
    found = await store.search("memory-one", embedding_result=result, doc_ids=None)
    assert [row.chunk.doc_id for row in found] == ["candidate-doc"]
    assert await store.search("memory-one", embedding_result=result, doc_ids=[]) == []


@pytest.mark.parametrize("question", ["How was #17 delivered?", "How are #17 and #28 related?"])
async def test_explicit_reference_recovers_source_outside_dense_top8(store, question):
    active = []
    for index in range(9):
        doc_id = f"ordinary-{index}"
        active.append(doc_id)
        await store.store_chunks("memory-one", doc_id, "ordinary.md", [_chunk("Similar delivery and review wording.")], embedding_result=_result())
    active.append("answer-doc")
    await store.store_chunks("memory-one", "answer-doc", "answer.md", [_chunk("#17 was delivered by #28 after review.")], embedding_result=_result((0.8, 0.6, 0.0)))
    baseline = await store.search("memory-one", embedding_result=_result(), doc_ids=active, limit=8)
    assert len(baseline) == 8 and all(row.chunk.doc_id != "answer-doc" for row in baseline)
    found = await store.search("memory-one", embedding_result=_result(), doc_ids=active, limit=8, query_text=question)
    assert found[0].chunk.doc_id == "answer-doc"
    assert found[0].score == pytest.approx(0.8)
    assert len(found) == 8 and len({row.chunk.doc_id for row in found}) == 8
    # A reference match must not exclude ordinary context or alter its scores.
    assert all(row.score == pytest.approx(1.0) for row in found[1:])
    # The identical reference in an inactive source must stay excluded.
    denied = await store.search("memory-one", embedding_result=_result(), doc_ids=active[:-1], limit=8, query_text=question)
    assert len(denied) == 8 and all(row.chunk.doc_id != "answer-doc" for row in denied)


@pytest.mark.parametrize("question", ["How was #999 delivered?", "What is the delivery process?"])
async def test_unknown_or_missing_reference_keeps_semantic_results(store, question):
    await store.store_chunks("memory-one", "answer-doc", "answer.md", [_chunk("#17 delivery process.")], embedding_result=_result())
    found = await store.search("memory-one", embedding_result=_result(), doc_ids=["answer-doc"], limit=8, query_text=question)
    assert [row.chunk.doc_id for row in found] == ["answer-doc"]
    assert found[0].score == pytest.approx(1.0)


async def test_reference_search_deduplicates_and_preserves_empty_and_model_guards(store, monkeypatch):
    await store.store_chunks("memory-one", "answer-doc", "answer.md", [_chunk("#17 delivery process.")], embedding_result=_result())
    found = await store.search("memory-one", embedding_result=_result(), doc_ids=["answer-doc"], query_text="#17")
    assert len(found) == 1
    monkeypatch.setattr(store._client, "query_points", lambda **kwargs: pytest.fail("Guard was bypassed before reference search"))
    assert await store.search("memory-one", embedding_result=_result(), doc_ids=[], query_text="#17") == []
    with pytest.raises(EmbeddingCollectionReindexRequired):
        await store.search("memory-one", embedding_result=_result(resolved_model="changed-model"), doc_ids=["answer-doc"], query_text="#17")


async def test_reference_prefix_is_not_promoted_as_an_exact_match(store):
    await store.store_chunks("memory-one", "prefix-doc", "prefix.md", [_chunk("#170 delivery process.")], embedding_result=_result())
    await store.store_chunks("memory-one", "answer-doc", "answer.md", [_chunk("#17 delivery process.")], embedding_result=_result((0.8, 0.6, 0.0)))
    found = await store.search("memory-one", embedding_result=_result(), doc_ids=["prefix-doc", "answer-doc"], limit=2, query_text="#17")
    assert [row.chunk.doc_id for row in found] == ["answer-doc", "prefix-doc"]
    assert [row.score for row in found] == pytest.approx([0.8, 1.0])


@pytest.mark.parametrize('failure_kind', ['http', 'timeout', 'unknown', 'acknowledged', 'none', 'partial'])
async def test_upsert_failure_is_safe_and_never_replayed(store, client, monkeypatch, failure_kind):
    import httpx
    from qdrant_client.http.exceptions import UnexpectedResponse, ResponseHandlingException
    secret = 'SECRET-SOURCE-AND-CREDENTIAL'
    calls = []
    real_upsert = client.upsert

    def fail(**kwargs):
        calls.append(kwargs)
        if failure_kind == 'partial':
            real_upsert(**{**kwargs, 'points': kwargs['points'][:1]})
            raise TimeoutError(secret)
        if failure_kind == 'http':
            raise UnexpectedResponse(413, secret, secret.encode(), httpx.Headers({'x-secret': secret}))
        if failure_kind == 'timeout':
            raise ResponseHandlingException(httpx.ReadTimeout(secret))
        if failure_kind == 'unknown':
            raise RuntimeError(secret)
        if failure_kind == 'none':
            return None
        return qmodels.UpdateResult(operation_id=1, status=qmodels.UpdateStatus.ACKNOWLEDGED)

    monkeypatch.setattr(client, 'upsert', fail)
    with pytest.raises(EmbeddingCollectionUnavailable) as caught:
        await store.store_chunks('upsert-diagnostic', 'doc', 'source', [_chunk(secret), _chunk(secret)],
                                 embedding_result=_result((1., 0., 0.), (1., 0., 0.)))
    assert len(calls) == 1
    error = caught.value
    assert error.reason == 'upsert_failed'
    assert error.diagnostic['category'] in {'http_rejected', 'transport_ambiguous', 'unknown', 'ack_ambiguous'}
    assert len(error.diagnostic['correlation_id']) == 32
    assert secret not in str(error)
    assert secret not in repr(error.diagnostic)
    assert error.diagnostic.get('status_code') == (413 if failure_kind == 'http' else None)
    if failure_kind == 'partial':
        assert client.count(calls[0]['collection_name'], exact=True).count == 1


@pytest.mark.parametrize('text', ['x' * 90, '界🙂' * 25], ids=['ascii', 'unicode'])
async def test_upsert_batches_bound_actual_sdk_json_and_preserve_every_point(store, client, monkeypatch, text):
    from qdrant_client.http.api.points_api import jsonable_encoder
    import mcp_memory.core.vector_store as module

    monkeypatch.setattr(module, 'MAX_QDRANT_UPSERT_BYTES', 1400, raising=False)
    chunks = [_chunk(text + str(i)) for i in range(9)]
    for i, chunk in enumerate(chunks):
        chunk.index, chunk.total_chunks = i, len(chunks)
    calls = []
    real = client.upsert

    def record(**kwargs):
        wire = jsonable_encoder(qmodels.PointsList(points=kwargs['points'])).encode('utf-8')
        assert len(wire) <= 1400
        assert kwargs['wait'] is True
        calls.append(kwargs['points'])
        return real(**kwargs)

    monkeypatch.setattr(client, 'upsert', record)
    assert await store.store_chunks('bounded-write', 'doc', 'source', chunks,
                                   embedding_result=_result(*((1., 0., 0.) for _ in chunks))) == len(chunks)
    assert len(calls) > 1
    points = [point for batch in calls for point in batch]
    assert len({point.id for point in points}) == len(chunks)
    assert [point.payload['text'] for point in points] == [c.text for c in chunks]
    assert [point.payload['chunk_index'] for point in points] == list(range(len(chunks)))
    assert client.count(store._canonical_name('bounded-write'), exact=True).count == len(chunks)


async def test_upsert_prevalidates_oversized_later_point_before_first_write(store, client, monkeypatch):
    import mcp_memory.core.vector_store as module
    monkeypatch.setattr(module, 'MAX_QDRANT_UPSERT_BYTES', 1000, raising=False)
    calls = []
    monkeypatch.setattr(client, 'upsert', lambda **kwargs: calls.append(kwargs))
    with pytest.raises(EmbeddingCollectionUnavailable) as caught:
        await store.store_chunks('oversized-point', 'doc', 'source', [_chunk('small'), _chunk('界' * 1000)],
                                 embedding_result=_result((1., 0., 0.), (1., 0., 0.)))
    assert calls == []
    assert caught.value.reason == 'upsert_failed'
    assert caught.value.diagnostic['category'] == 'request_too_large'


@pytest.mark.parametrize('failure_kind', ['timeout', 'acknowledged'])
async def test_later_upsert_batch_failure_never_replays_or_reports_success(store, client, monkeypatch, failure_kind):
    from qdrant_client.http.api.points_api import jsonable_encoder
    import mcp_memory.core.vector_store as module

    one = qmodels.PointStruct(id=str(uuid.uuid4()), vector=[1., 0., 0.],
                             payload=store._chunk_payload('partial-batches', 'doc', 'source', _chunk('x')))
    ceiling = len(jsonable_encoder(qmodels.PointsList(points=[one])).encode())
    monkeypatch.setattr(module, 'MAX_QDRANT_UPSERT_BYTES', ceiling, raising=False)
    calls = []
    real = client.upsert

    def fail_second(**kwargs):
        calls.append(kwargs)
        if len(calls) == 2:
            if failure_kind == 'acknowledged':
                return qmodels.UpdateResult(operation_id=1, status=qmodels.UpdateStatus.ACKNOWLEDGED)
            raise TimeoutError('private source must never escape')
        return real(**kwargs)

    monkeypatch.setattr(client, 'upsert', fail_second)
    with pytest.raises(EmbeddingCollectionUnavailable) as caught:
        await store.store_chunks('partial-batches', 'doc', 'source', [_chunk('x'), _chunk('x'), _chunk('x')],
                                 embedding_result=_result((1., 0., 0.), (1., 0., 0.), (1., 0., 0.)))
    assert len(calls) == 2
    assert len(calls[0]['points']) == 1
    assert len(calls[1]['points']) == 1
    assert calls[0]['points'][0].id != calls[1]['points'][0].id
    assert client.count(store._canonical_name('partial-batches'), exact=True).count == 1
    assert caught.value.diagnostic['category'] == ('ack_ambiguous' if failure_kind == 'acknowledged' else 'transport_ambiguous')
    assert 'private source' not in str(caught.value)


async def test_upsert_budget_counts_native_dimensions_in_actual_sdk_json(store, client, monkeypatch):
    from qdrant_client.http.api.points_api import jsonable_encoder
    import mcp_memory.core.vector_store as module
    monkeypatch.setattr(module, 'MAX_QDRANT_UPSERT_BYTES', 100000)
    points = [qmodels.PointStruct(id=str(uuid.uuid4()), vector=[0.012345678901234567] * 3072,
                                 payload={'text': 'inert'}) for _ in range(3)]
    calls = []

    def record(**kwargs):
        wire = jsonable_encoder(qmodels.PointsList(points=kwargs['points'])).encode('utf-8')
        assert len(wire) <= 100000
        calls.append(kwargs['points'])
        return qmodels.UpdateResult(operation_id=1, status=qmodels.UpdateStatus.COMPLETED)

    monkeypatch.setattr(client, 'upsert', record)
    store._upsert_confirmed(collection_name='inert', points=points, reason='upsert_failed')
    assert len(calls) == 3
    assert [point.id for batch in calls for point in batch] == [point.id for point in points]


async def test_upsert_prevalidates_invalid_later_payload_without_leaking_source(store, client, monkeypatch):
    import mcp_memory.core.vector_store as module
    monkeypatch.setattr(module, 'MAX_QDRANT_UPSERT_BYTES', 1000)
    secret = 'private-unserializable-source'

    class Invalid:
        def __repr__(self):
            return secret

    points = [qmodels.PointStruct(id=str(uuid.uuid4()), vector=[1., 0., 0.], payload=payload)
              for payload in ({'text': 'valid'}, {'text': Invalid()})]
    calls = []
    monkeypatch.setattr(client, 'upsert', lambda **kwargs: calls.append(kwargs))
    with pytest.raises(EmbeddingCollectionUnavailable) as caught:
        store._upsert_confirmed(collection_name='inert', points=points, reason='upsert_failed')
    assert calls == []
    assert caught.value.diagnostic['category'] == 'invalid_payload'
    assert secret not in str(caught.value)


async def test_complete_backup_vector_export_is_bounded_before_materialization(store):
    for document in ('doc-1', 'doc-2'):
        await store.store_chunks('memory-one', document, 'source.txt', [_chunk()], embedding_result=_result())
    with pytest.raises(EmbeddingCollectionUnavailable) as refusal:
        await store.export_collection('memory-one', max_points=1, max_bytes=4096)
    assert refusal.value.reason == 'backup_export_capacity'
    with pytest.raises(EmbeddingCollectionUnavailable) as refusal:
        await store.export_collection('memory-one', max_points=10, max_bytes=8)
    assert refusal.value.reason == 'backup_export_capacity'
    assert len((await store.export_collection('memory-one'))['points']) == 2


@pytest.mark.asyncio
async def test_backup_export_keeps_event_loop_available_until_physical_scroll_finishes(store, client, monkeypatch):
    import asyncio
    import threading
    await store.store_chunks('backup-availability', 'doc-1', 'source.md', [_chunk()], embedding_result=_result())
    entered, release = threading.Event(), threading.Event()
    scroll = client.scroll
    def blocked_scroll(*args, **kwargs):
        entered.set()
        release.wait(1)
        return scroll(*args, **kwargs)
    monkeypatch.setattr(client, 'scroll', blocked_scroll)
    task = asyncio.create_task(store.export_collection('backup-availability', max_points=100, max_bytes=1024*1024))
    try:
        for _ in range(100):
            if entered.is_set(): break
            await asyncio.sleep(.001)
        assert entered.is_set() and not task.done(), 'export blocked the event loop until scroll finished'
    finally:
        release.set()
        result = await task
    assert len(result['points']) == 1


async def test_snapshot_pages_roundtrip_uses_bounded_scroll_and_one_final_owner_scan(tmp_path, profile):
    # The old whole-bundle identity test above cannot observe multi-page scroll
    # or quadratic rescans. Use the same concrete local Qdrant client here.
    source_client = QdrantClient(path=str(tmp_path/'paged-source'))
    target_client = QdrantClient(path=str(tmp_path/'paged-target'))
    try:
        _seed_collection(source_client, profile, 'memory-one', 201)
        counted_source, counted_target = _CountingClient(source_client), _CountingClient(target_client)
        source = VectorStoreService(client=counted_source, profile=profile, legacy_prefix='memory_')
        target = VectorStoreService(client=counted_target, profile=profile, legacy_prefix='memory_')
        pages, offset = [], None
        while True:
            page = await source.export_snapshot_page('memory-one',offset)
            pages.append(page['points']); offset = page['next']
            assert len(page['points']) <= 100 and page['count'] == 201
            if offset is None: break
        assert [len(p) for p in pages] == [100,100,1]
        assert all(c['limit'] == 100 and c['with_vectors'] for c in counted_source.scroll_calls)
        for batch in pages: await target.preflight_import('memory-one',page['identity'],batch)
        assert await target.restore_snapshot_pages('memory-one',page['identity'],iter(pages)) == 201
        assert len(counted_target.scroll_calls) == 1, 'whole target was rescanned on each import page'
        assert (await target.export_collection('memory-one'))['points'] == [point for page in pages for point in page]
        with pytest.raises(EmbeddingCollectionUnavailable,match='backup_restore_target'):
            await target.restore_snapshot_pages('memory-one',page['identity'],iter(pages))
    finally:
        source_client.close(); target_client.close()
