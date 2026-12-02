"""QdrantIndex: collection setup, idempotent upserts, deletes by version."""

import os
import uuid
from dataclasses import replace

import pytest
from qdrant_client import AsyncQdrantClient, models

from docqa_core.domain import Chunk
from docqa_core.domain.access import Principal
from docqa_core.domain.errors import ConfigError, InvalidInputError
from docqa_core.qdrant_index import QdrantIndex, VectorHit, point_payload, visibility_filter
from docqa_core.sparse import encode_query
from docqa_core.value_sets import Distance, UserRole

QDRANT_URL = os.environ.get("DOCQA_TEST_QDRANT_URL")
TENANT = uuid.uuid4()
DOC = uuid.uuid4()
VERSION = uuid.uuid4()


def chunk(ordinal: int, principals: tuple[str, ...] = ("t",)) -> Chunk:
    return Chunk(
        id=uuid.uuid5(VERSION, str(ordinal)),
        tenant_id=TENANT,
        document_id=DOC,
        document_version_id=VERSION,
        ordinal=ordinal,
        text=f"chunk {ordinal}",
        page_start=1,
        page_end=1,
        acl_principals=principals,
    )


class FakeClient:
    """Records calls like AsyncQdrantClient, holding one collection's size."""

    def __init__(
        self,
        existing_size: int | None = None,
        *,
        sparse: bool = True,
        quantized: bool = True,
        flagged_index: bool = True,
    ) -> None:
        self.existing_size = existing_size
        self.sparse = sparse
        self.quantized = quantized
        self.flagged_index = flagged_index
        self.calls: list[tuple[str, tuple, dict]] = []

    def __getattr__(self, name: str):
        async def record(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            if name == "collection_exists":
                return self.existing_size is not None
            if name == "get_collection":
                params = models.CollectionParams(
                    vectors=models.VectorParams(
                        size=self.existing_size, distance=models.Distance.COSINE
                    ),
                    sparse_vectors={"bm25": models.SparseVectorParams()} if self.sparse else None,
                )
                quantization = "int8" if self.quantized else None
                config = type("C", (), {"params": params, "quantization_config": quantization})()
                schema = {"flagged": "bool"} if self.flagged_index else {}
                return type("Info", (), {"config": config, "payload_schema": schema})()
            if name == "count":
                return models.CountResult(count=7)
            if name == "query_points":
                hit = models.ScoredPoint(id=str(VERSION), version=1, score=0.5)
                return type("Response", (), {"points": [hit]})()
            return None

        return record

    def named(self, name: str) -> list[tuple[tuple, dict]]:
        return [(a, k) for n, a, k in self.calls if n == name]


def test_payload_holds_filter_fields_but_no_text() -> None:
    payload = point_payload(chunk(3, ("t", "u:1")))

    assert payload == {
        "tenant_id": str(TENANT),
        "document_id": str(DOC),
        "document_version_id": str(VERSION),
        "ordinal": 3,
        "page_start": 1,
        "page_end": 1,
        "acl_principals": ["t", "u:1"],
        "flagged": False,
    }


async def test_a_missing_collection_is_created_with_keyword_and_ordinal_indexes() -> None:
    client = FakeClient()
    index = QdrantIndex(client, "chunks_test")  # type: ignore[arg-type]  # recording fake

    await index.ensure_collection(dimension=64, distance=Distance.COSINE)

    ((_, kwargs),) = client.named("create_collection")
    assert kwargs["vectors_config"].size == 64
    assert kwargs["vectors_config"].on_disk is True
    assert kwargs["quantization_config"].scalar.type == models.ScalarType.INT8
    assert kwargs["sparse_vectors_config"]["bm25"].modifier == models.Modifier.IDF
    fields = [args[1] for args, _ in client.named("create_payload_index")]
    assert fields == [
        "tenant_id",
        "document_id",
        "document_version_id",
        "acl_principals",
        "ordinal",
        "flagged",
    ]


async def test_an_existing_collection_must_match_the_vector_size() -> None:
    await QdrantIndex(FakeClient(64), "c").ensure_collection(dimension=64, distance=Distance.COSINE)  # type: ignore[arg-type]  # fake

    with pytest.raises(ConfigError, match="768"):
        await QdrantIndex(FakeClient(768), "c").ensure_collection(  # type: ignore[arg-type]  # fake
            dimension=64, distance=Distance.COSINE
        )


async def test_an_unquantized_collection_is_quantized_in_place_once() -> None:
    old, done = FakeClient(64, quantized=False), FakeClient(64)
    for client in (old, done):
        await QdrantIndex(client, "c").ensure_collection(dimension=64, distance=Distance.COSINE)  # type: ignore[arg-type]  # fake

    ((_, kwargs),) = old.named("update_collection")
    assert kwargs["vectors_config"][""].on_disk is True
    assert kwargs["quantization_config"].scalar.always_ram is True
    assert done.named("update_collection") == []


async def test_an_existing_collection_gets_the_flagged_index_once() -> None:
    old, done = FakeClient(64, flagged_index=False), FakeClient(64)
    for client in (old, done):
        await QdrantIndex(client, "c").ensure_collection(dimension=64, distance=Distance.COSINE)  # type: ignore[arg-type]  # fake

    ((args, kwargs),) = old.named("create_payload_index")
    assert args[1] == "flagged"
    assert kwargs["field_schema"] == models.PayloadSchemaType.BOOL
    assert done.named("create_payload_index") == []


async def test_a_collection_from_before_hybrid_search_must_be_reindexed() -> None:
    old = QdrantIndex(FakeClient(64, sparse=False), "c")  # type: ignore[arg-type]  # fake
    with pytest.raises(ConfigError, match="re-indexed"):
        await old.ensure_collection(dimension=64, distance=Distance.COSINE)


async def test_upsert_writes_one_point_per_chunk_keyed_by_chunk_id() -> None:
    client = FakeClient()
    index = QdrantIndex(client, "c")  # type: ignore[arg-type]  # recording fake

    await index.upsert([chunk(0), chunk(1)], [[0.1, 0.2], [0.3, 0.4]])
    await index.upsert([], [])

    ((_, kwargs),) = client.named("upsert")
    assert [p.id for p in kwargs["points"]] == [str(chunk(0).id), str(chunk(1).id)]
    first = kwargs["points"][0].vector
    assert first[""] == [0.1, 0.2]
    assert first["bm25"].indices  # "chunk 0" has keyword terms
    with pytest.raises(InvalidInputError):
        await index.upsert([chunk(0)], [])


async def test_delete_version_can_keep_earlier_ordinals() -> None:
    client = FakeClient()
    index = QdrantIndex(client, "c")  # type: ignore[arg-type]  # recording fake

    await index.delete_version(tenant_id=TENANT, document_version_id=VERSION)
    await index.delete_version(tenant_id=TENANT, document_version_id=VERSION, from_ordinal=5)

    first, second = client.named("delete")
    assert len(first[1]["points_selector"].filter.must) == 2
    assert second[1]["points_selector"].filter.must[2].range.gte == 5
    assert await index.count_version(tenant_id=TENANT, document_version_id=VERSION) == 7
    await index.aclose()


def test_members_are_filtered_by_tenant_and_principal_set() -> None:
    group = uuid.uuid4()
    principal = Principal(tenant_id=TENANT, user_id=DOC, group_ids=frozenset({group}))

    tenant, principals = visibility_filter(principal).must  # type: ignore[misc]

    assert tenant.match.value == str(TENANT)  # type: ignore[union-attr]
    assert principals.match.any == ["t", f"u:{DOC}", f"g:{group}"]  # type: ignore[union-attr]


def test_tenant_admins_are_filtered_by_tenant_only() -> None:
    admin = Principal(tenant_id=TENANT, user_id=DOC, role=UserRole.ADMIN)

    assert len(visibility_filter(admin).must) == 1  # type: ignore[arg-type]


def test_flagged_chunks_are_left_out_for_everyone() -> None:
    admin = Principal(tenant_id=TENANT, user_id=DOC, role=UserRole.ADMIN)

    (flagged,) = visibility_filter(admin).must_not  # type: ignore[misc]

    assert (flagged.key, flagged.match.value) == ("flagged", True)  # type: ignore[union-attr]


async def test_hybrid_search_fuses_dense_and_keyword_candidates_under_the_filter() -> None:
    client = FakeClient(4)
    index = QdrantIndex(client, "c")  # type: ignore[arg-type]  # recording fake

    hits = await index.hybrid_search(
        [1.0, 0.0], "annual leave", principal=Principal(TENANT, DOC), limit=3
    )

    assert hits == [VectorHit(VERSION, 0.5)]
    ((_, kwargs),) = client.named("query_points")
    dense, keyword = kwargs["prefetch"]
    assert keyword.using == "bm25"
    assert len(keyword.query.indices) == 2
    assert dense.filter == keyword.filter == kwargs["query_filter"]
    assert kwargs["query"].fusion == models.Fusion.RRF
    assert (kwargs["limit"], kwargs["with_payload"]) == (3, False)


async def test_a_question_of_only_stopwords_searches_dense_vectors_only() -> None:
    client = FakeClient(4)
    await QdrantIndex(client, "c").hybrid_search(  # type: ignore[arg-type]  # fake
        [1.0, 0.0], "what is the", principal=Principal(TENANT, DOC), limit=3
    )
    ((_, kwargs),) = client.named("query_points")
    assert len(kwargs["prefetch"]) == 1


async def test_set_document_principals_rewrites_one_documents_points() -> None:
    client = FakeClient(4)
    index = QdrantIndex(client, "c")  # type: ignore[arg-type]  # recording fake

    await index.set_document_principals(tenant_id=TENANT, document_id=DOC, principals=("t", "g:1"))

    ((_, kwargs),) = client.named("set_payload")
    assert kwargs["payload"] == {"acl_principals": ["t", "g:1"]}
    tenant, document = kwargs["points"].filter.must
    assert (tenant.key, tenant.match.value) == ("tenant_id", str(TENANT))
    assert (document.key, document.match.value) == ("document_id", str(DOC))


async def test_delete_document_filters_on_tenant_and_document() -> None:
    client = FakeClient(4)
    await QdrantIndex(client, "c").delete_document(tenant_id=TENANT, document_id=DOC)  # type: ignore[arg-type]  # fake

    ((_, kwargs),) = client.named("delete")
    tenant, document = kwargs["points_selector"].filter.must
    assert (tenant.match.value, document.match.value) == (str(TENANT), str(DOC))


async def test_delete_tenant_filters_on_the_tenant() -> None:
    client = FakeClient(4)
    await QdrantIndex(client, "c").delete_tenant(TENANT)  # type: ignore[arg-type]  # fake

    ((_, kwargs),) = client.named("delete")
    assert kwargs["points_selector"].filter.must[0].match.value == str(TENANT)


@pytest.mark.integration
@pytest.mark.skipif(not QDRANT_URL, reason="DOCQA_TEST_QDRANT_URL not set")
async def test_qdrant_index_against_a_real_server() -> None:
    client = AsyncQdrantClient(url=QDRANT_URL)
    collection = f"test_{uuid.uuid4().hex[:12]}"
    index = QdrantIndex(client, collection)
    try:
        await index.ensure_collection(dimension=4, distance=Distance.COSINE)
        await index.ensure_collection(dimension=4, distance=Distance.COSINE)  # idempotent
        chunks = [chunk(n) for n in range(6)]
        vectors = [[1.0, float(n), 0.0, 1.0] for n in range(6)]
        await index.upsert(chunks, vectors)
        await index.upsert(chunks, vectors)  # a retried batch overwrites, never duplicates
        assert await index.count_version(tenant_id=TENANT, document_version_id=VERSION) == 6

        await index.delete_version(tenant_id=TENANT, document_version_id=VERSION, from_ordinal=4)
        assert await index.count_version(tenant_id=TENANT, document_version_id=VERSION) == 4

        # The stored BM25 vectors rank the chunk holding the rare term first ("2" is in one
        # chunk, "chunk" in all of them, so IDF decides)...
        keywords = encode_query("chunk 2")
        by_keyword = await client.query_points(
            collection,
            query=models.SparseVector(indices=keywords.indices, values=keywords.values),
            using="bm25",
            limit=4,
        )
        assert str(by_keyword.points[0].id) == str(chunk(2).id)
        # ...and the fused query returns visible chunks from both prefetches.
        fused = await index.hybrid_search(
            [1.0, 0.0, 0.0, 1.0], "chunk 2", principal=Principal(TENANT, DOC), limit=4
        )
        assert {h.chunk_id for h in fused} == {chunk(n).id for n in range(4)}

        hits = await client.query_points(
            collection,
            query=[1.0, 0.0, 0.0, 1.0],
            query_filter=models.Filter(
                must=[
                    models.FieldCondition(
                        key="tenant_id", match=models.MatchValue(value=str(TENANT))
                    ),
                    models.FieldCondition(key="acl_principals", match=models.MatchAny(any=["t"])),
                ]
            ),
            limit=2,
        )
        assert len(hits.points) == 2
        assert hits.points[0].payload is not None
        assert "text" not in hits.points[0].payload

        # A chunk screening flagged is never retrieved; the benign ones still are.
        await index.upsert([replace(chunk(2), flagged=True)], [[1.0, 2.0, 0.0, 1.0]])
        fused = await index.hybrid_search(
            [1.0, 0.0, 0.0, 1.0], "chunk 2", principal=Principal(TENANT, DOC), limit=4
        )
        assert {h.chunk_id for h in fused} == {chunk(n).id for n in (0, 1, 3)}

        await index.delete_version(tenant_id=TENANT, document_version_id=VERSION)
        assert await index.count_version(tenant_id=TENANT, document_version_id=VERSION) == 0
    finally:
        await client.delete_collection(collection)
        await index.aclose()
