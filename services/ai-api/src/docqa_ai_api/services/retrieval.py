"""Find the chunks a principal may see that best match a question.

Two candidate searches, chosen by ``retrieval.mode``:

- ``VectorSearch``: the configured vector store alone (the in-memory fake in tests and dev).
- ``HybridSearch``: Qdrant vectors and Postgres full-text search, run together and fused with
  reciprocal rank fusion, then loaded from Postgres (Discussion #164, PR 6).

Both apply the tenant and principal-set filter inside the search, before ranking (ADR 0006),
so nothing the principal may not see can reach the reranker or the model.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from opentelemetry.metrics import Histogram

from docqa_ai_api.services.chunk_store import ChunkStore
from docqa_core.domain.access import Principal
from docqa_core.domain.documents import ScoredChunk
from docqa_core.domain.errors import ConfigError
from docqa_core.providers import Embedder, Reranker, VectorStore
from docqa_core.qdrant_index import QdrantIndex, VectorHit
from docqa_core.search_index import IndexTarget
from docqa_core.telemetry import get_meter

HIT_BUCKETS = (0, 1, 2, 5, 10, 20, 50, 100, 200)
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5)


class CandidateSearch(Protocol):
    """Returns the visible chunks that best match a question, before reranking."""

    async def search(self, question: str, *, principal: Principal, limit: int) -> list[ScoredChunk]:
        """Return up to ``limit`` visible chunks, best first."""


@dataclass(frozen=True, slots=True)
class Retriever:
    """Search for candidates with the ACL pre-filter, then rerank them."""

    search: CandidateSearch
    reranker: Reranker

    async def retrieve(
        self, question: str, *, principal: Principal, candidates: int, top_k: int
    ) -> list[ScoredChunk]:
        """Return up to ``top_k`` chunks, most relevant first."""
        hits = await self.search.search(question, principal=principal, limit=candidates)
        if not hits:
            return []
        return await self.reranker.rerank(question, hits, limit=top_k)


@dataclass(frozen=True, slots=True)
class VectorSearch:
    """Embed the question and search the configured vector store."""

    embedder: Embedder
    vector_store: VectorStore

    async def search(self, question: str, *, principal: Principal, limit: int) -> list[ScoredChunk]:
        """Return up to ``limit`` visible chunks, most similar first."""
        query = await self.embedder.embed_query(question)
        return await self.vector_store.search(query, principal=principal, limit=limit)


@dataclass(frozen=True, slots=True)
class SearchMetrics:
    """Per-source hit counts and timings. Labels: source only (vector, keyword, fused)."""

    hits: Histogram
    duration: Histogram

    @classmethod
    def create(cls) -> "SearchMetrics":
        """Create the instruments on the ai-api meter."""
        meter = get_meter("docqa.ai_api")
        return cls(
            hits=meter.create_histogram(
                "docqa.retrieval.hits",
                unit="{chunk}",
                description="Visible candidates per question, by source.",
                explicit_bucket_boundaries_advisory=HIT_BUCKETS,
            ),
            duration=meter.create_histogram(
                "docqa.retrieval.search.duration",
                unit="s",
                description="Time of one candidate search, by source.",
                explicit_bucket_boundaries_advisory=LATENCY_BUCKETS,
            ),
        )


IndexLookup = Callable[[], Awaitable[IndexTarget | None]]
IndexFactory = Callable[[str], QdrantIndex]


@dataclass(slots=True)
class HybridSearch:
    """Qdrant vectors plus Postgres full-text search, fused, then loaded from Postgres.

    Loading re-applies the visibility rule, so a vector hit whose document was deleted,
    replaced or had its grant revoked since it was indexed is dropped.
    """

    embedder: Embedder
    chunks: ChunkStore
    lookup_index: IndexLookup
    open_index: IndexFactory
    metrics: SearchMetrics
    rrf_k: int = 60
    _index: QdrantIndex | None = field(default=None, init=False)

    async def search(self, question: str, *, principal: Principal, limit: int) -> list[ScoredChunk]:
        """Return up to ``limit`` visible chunks, best fused rank first."""
        keyword = self.chunks.keyword_search(question, principal=principal, limit=limit)
        vector_hits, keyword_hits = await asyncio.gather(
            self._vector(question, principal, limit), self._timed("keyword", keyword)
        )
        fused = reciprocal_rank_fusion(
            [hit.chunk_id for hit in vector_hits],
            [hit.chunk_id for hit in keyword_hits],
            k=self.rrf_k,
            limit=limit,
        )
        loaded = await self.chunks.load([chunk_id for chunk_id, _ in fused], principal=principal)
        found = [ScoredChunk(loaded[cid], score) for cid, score in fused if cid in loaded]
        self.metrics.hits.record(len(vector_hits), {"source": "vector"})
        self.metrics.hits.record(len(keyword_hits), {"source": "keyword"})
        self.metrics.hits.record(len(found), {"source": "fused"})
        return found

    async def _vector(self, question: str, principal: Principal, limit: int) -> list[VectorHit]:
        index = await self._current_index()
        if index is None:  # nothing ingested yet
            return []
        query = await self.embedder.embed_query(question)
        return await self._timed("vector", index.search(query, principal=principal, limit=limit))

    async def _current_index(self) -> QdrantIndex | None:
        if self._index is None:
            target = await self.lookup_index()
            if target is None:
                return None
            if target.dimension != self.embedder.dimension:
                raise ConfigError(
                    f"the active search index holds {target.dimension}-dimension vectors, "
                    f"but the embedder returns {self.embedder.dimension}"
                )
            self._index = self.open_index(target.collection)
        return self._index

    async def _timed[T](self, source: str, work: Awaitable[T]) -> T:
        started = time.perf_counter()
        try:
            return await work
        finally:
            self.metrics.duration.record(time.perf_counter() - started, {"source": source})


def reciprocal_rank_fusion(
    *rankings: Sequence[UUID], k: int, limit: int
) -> list[tuple[UUID, float]]:
    """Fuse rankings: each id scores ``sum(1 / (k + rank))``, rank counted from 1.

    Ties are broken by id so the order is deterministic.
    """
    scores: dict[UUID, float] = {}
    for ranking in rankings:
        for rank, chunk_id in enumerate(ranking, start=1):
            scores[chunk_id] = scores.get(chunk_id, 0.0) + 1.0 / (k + rank)
    ordered = sorted(scores.items(), key=lambda item: (-item[1], str(item[0])))
    return ordered[:limit]
