"""Find the chunks a principal may see that best match a question.

Two candidate searches, chosen by ``retrieval.mode``:

- ``VectorSearch``: the configured vector store alone (the in-memory fake in tests and dev).
- ``HybridSearch``: Qdrant vectors and Postgres full-text search, run together and fused with
  reciprocal rank fusion, then loaded from Postgres (Discussion #164, PR 6).

Both apply the tenant and principal-set filter inside the search, before ranking (ADR 0006),
so nothing the principal may not see can reach the reranker or the model.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from opentelemetry.metrics import Histogram

from docqa_ai_api.services.chunk_store import ChunkStore
from docqa_core.domain.access import Principal
from docqa_core.domain.documents import ScoredChunk
from docqa_core.domain.errors import ConfigError
from docqa_core.providers import Embedder, Reranker, VectorStore
from docqa_core.qdrant_index import QdrantIndex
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
    """Dense and keyword (BM25) search fused inside Qdrant, then loaded from Postgres.

    One Qdrant query prefetches dense and sparse candidates, each under the visibility filter,
    and fuses them with RRF (``QdrantIndex.hybrid_search``), so keyword search costs an inverted
    index lookup instead of ranking every matching row. Loading from Postgres re-applies the
    visibility rule, so a hit whose document was deleted, replaced or had its grant revoked
    since it was indexed is dropped.
    """

    embedder: Embedder
    chunks: ChunkStore
    lookup_index: IndexLookup
    open_index: IndexFactory
    metrics: SearchMetrics
    _index: QdrantIndex | None = field(default=None, init=False)

    async def search(self, question: str, *, principal: Principal, limit: int) -> list[ScoredChunk]:
        """Return up to ``limit`` visible chunks, best fused rank first."""
        index = await self._current_index()
        if index is None:  # nothing ingested yet
            return []
        query = await self._timed("embed", self.embedder.embed_query(question))
        hits = await self._timed(
            "qdrant", index.hybrid_search(query, question, principal=principal, limit=limit)
        )
        loaded = await self._timed(
            "load", self.chunks.load([hit.chunk_id for hit in hits], principal=principal)
        )
        found = [ScoredChunk(loaded[h.chunk_id], h.score) for h in hits if h.chunk_id in loaded]
        self.metrics.hits.record(len(hits), {"source": "fused"})
        self.metrics.hits.record(len(found), {"source": "visible"})
        return found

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
