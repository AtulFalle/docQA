"""Hybrid retrieval: rank fusion, the hybrid search flow and its configuration (no services)."""

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from opentelemetry.metrics import NoOpMeter

from docqa_ai_api.container import build_container
from docqa_ai_api.services.chunk_store import KeywordHit
from docqa_ai_api.services.retrieval import HybridSearch, SearchMetrics, reciprocal_rank_fusion
from docqa_core.config import RetrievalSettings, Settings
from docqa_core.domain.access import Principal
from docqa_core.domain.documents import Chunk
from docqa_core.domain.errors import ConfigError
from docqa_core.providers.fakes import FakeEmbedder
from docqa_core.qdrant_index import VectorHit
from docqa_core.search_index import IndexTarget

CORPUS = Path(__file__).resolve().parents[3] / "eval" / "corpus" / "sample"
TENANT_ID = uuid.uuid4()
A, B, C, D = (uuid.UUID(int=n) for n in range(1, 5))


def make_chunk(chunk_id: uuid.UUID) -> Chunk:
    return Chunk(
        id=chunk_id,
        tenant_id=TENANT_ID,
        document_id=uuid.uuid4(),
        document_version_id=uuid.uuid4(),
        ordinal=0,
        text=f"text of {chunk_id}",
    )


def member() -> Principal:
    return Principal(tenant_id=TENANT_ID, user_id=uuid.uuid4())


def metrics() -> SearchMetrics:
    meter = NoOpMeter("test")
    return SearchMetrics(hits=meter.create_histogram("h"), duration=meter.create_histogram("d"))


@dataclass
class StubIndex:
    hits: list[VectorHit]
    searched: list[int] = field(default_factory=list)

    async def search(
        self, vector: Sequence[float], *, principal: Principal, limit: int
    ) -> list[VectorHit]:
        self.searched.append(limit)
        return self.hits[:limit]


@dataclass
class StubChunks:
    keyword: list[KeywordHit]
    visible: set[uuid.UUID]

    async def keyword_search(
        self, question: str, *, principal: Principal, limit: int
    ) -> list[KeywordHit]:
        return self.keyword[:limit]

    async def load(
        self, ids: Sequence[uuid.UUID], *, principal: Principal
    ) -> dict[uuid.UUID, Chunk]:
        return {cid: make_chunk(cid) for cid in ids if cid in self.visible}


def hybrid(index: StubIndex | None, chunks: StubChunks, *, dimension: int = 64) -> HybridSearch:
    async def lookup() -> IndexTarget | None:
        if index is None:
            return None
        return IndexTarget(index_id=uuid.uuid4(), collection="c", dimension=dimension)

    return HybridSearch(
        embedder=FakeEmbedder(dimension=64),
        chunks=chunks,  # type: ignore[arg-type]  # structural stub
        lookup_index=lookup,
        open_index=lambda _collection: index,  # type: ignore[arg-type,return-value]  # stub
        metrics=metrics(),
    )


def test_rank_fusion_rewards_ids_found_by_both_searches() -> None:
    fused = reciprocal_rank_fusion([A, B, C], [C, D], k=60, limit=10)

    assert [cid for cid, _ in fused] == [C, A, B, D]
    assert fused[0][1] == pytest.approx(1 / 63 + 1 / 61)


def test_rank_fusion_breaks_ties_by_id_and_honours_the_limit() -> None:
    assert reciprocal_rank_fusion([B], [A], k=60, limit=1) == [(A, pytest.approx(1 / 61))]


async def test_hybrid_search_fuses_both_sources_and_drops_what_postgres_hides() -> None:
    index = StubIndex([VectorHit(A, 0.9), VectorHit(B, 0.8)])
    chunks = StubChunks([KeywordHit(B, 0.5), KeywordHit(C, 0.4)], visible={B, C})

    found = await hybrid(index, chunks).search("q", principal=member(), limit=5)

    assert [hit.chunk.id for hit in found] == [B, C]  # A: stale vector hit, not visible
    assert index.searched == [5]


async def test_hybrid_search_uses_keywords_alone_before_anything_is_indexed() -> None:
    chunks = StubChunks([KeywordHit(C, 0.4)], visible={C})

    found = await hybrid(None, chunks).search("q", principal=member(), limit=5)

    assert [hit.chunk.id for hit in found] == [C]


async def test_hybrid_search_refuses_an_index_of_another_vector_size() -> None:
    search = hybrid(StubIndex([]), StubChunks([], visible=set()), dimension=768)

    with pytest.raises(ConfigError, match="768"):
        await search.search("q", principal=member(), limit=5)


def test_hybrid_mode_cannot_load_the_in_memory_dev_corpus() -> None:
    with pytest.raises(ValueError, match=r"retrieval\.mode=memory"):
        Settings(  # type: ignore[call-arg]
            dev_corpus_dir=CORPUS, retrieval=RetrievalSettings(mode="hybrid"), _env_file=None
        )


def test_hybrid_mode_needs_the_database_engine() -> None:
    settings = Settings(retrieval=RetrievalSettings(mode="hybrid"), _env_file=None)  # type: ignore[call-arg]

    with pytest.raises(ConfigError, match="engine"):
        build_container(settings)
