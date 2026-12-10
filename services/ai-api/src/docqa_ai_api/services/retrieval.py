"""Find the chunks a principal may see that best match a question.

Two candidate searches, chosen by ``retrieval.mode``:

- ``VectorSearch``: the configured vector store alone (the in-memory fake in tests and dev).
- ``HybridSearch``: Qdrant vectors and Postgres full-text search, run together and fused with
  reciprocal rank fusion, then loaded from Postgres (Discussion #164, PR 6).

With a ``QuestionSpeller`` (hybrid mode), the search and the reranker get the spelling-corrected
reading, and keyword search also matches the original words, so a correct rare name the speller
does not know is never lost (Discussion #179, G8).

Both apply the tenant and principal-set filter inside the search, before ranking (ADR 0006),
so nothing the principal may not see can reach the reranker or the model.
"""

import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from opentelemetry.metrics import Counter, Histogram

from docqa_ai_api.services.chunk_store import ChunkStore
from docqa_ai_api.services.spelling import QuestionSpeller
from docqa_core.domain.access import Principal
from docqa_core.domain.documents import ScoredChunk
from docqa_core.domain.errors import ConfigError, ProviderError
from docqa_core.logging import get_logger
from docqa_core.providers import Embedder, Reranker, VectorStore
from docqa_core.qdrant_index import QdrantIndex
from docqa_core.search_index import IndexTarget
from docqa_core.telemetry import get_meter

HIT_BUCKETS = (0, 1, 2, 5, 10, 20, 50, 100, 200)
LATENCY_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5)

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RerankMetrics:
    """Reranker time, and questions answered in search order because the reranker failed."""

    duration: Histogram
    fallbacks: Counter

    @classmethod
    def create(cls) -> "RerankMetrics":
        """Create the instruments on the ai-api meter."""
        meter = get_meter("docqa.ai_api")
        return cls(
            duration=meter.create_histogram(
                "docqa.retrieval.rerank.duration",
                unit="s",
                description="Time to rerank one question's candidates.",
                explicit_bucket_boundaries_advisory=LATENCY_BUCKETS,
            ),
            fallbacks=meter.create_counter(
                "docqa.retrieval.rerank.fallbacks",
                unit="{question}",
                description="Questions kept in search order because the reranker failed.",
            ),
        )


_RERANK_METRICS: RerankMetrics | None = None


def _rerank_metrics() -> RerankMetrics:
    global _RERANK_METRICS  # noqa: PLW0603 - instruments are created once, on first use
    if _RERANK_METRICS is None:
        _RERANK_METRICS = RerankMetrics.create()
    return _RERANK_METRICS


class CandidateSearch(Protocol):
    """Returns the visible chunks that best match a question, before reranking."""

    async def search(
        self, question: str, *, principal: Principal, limit: int, keywords: str = ""
    ) -> list[ScoredChunk]:
        """Return up to ``limit`` visible chunks, best first.

        ``keywords`` is more text whose words keyword search also matches, if it has any.
        """


@dataclass(frozen=True, slots=True)
class Retriever:
    """Search for candidates with the ACL pre-filter, then rerank them."""

    search: CandidateSearch
    reranker: Reranker
    speller: QuestionSpeller | None = None

    async def retrieve(
        self, question: str, *, principal: Principal, candidates: int, top_k: int
    ) -> list[ScoredChunk]:
        """Return up to ``top_k`` chunks, most relevant first."""
        reading = question
        if self.speller is not None:
            reading = await self.speller.correct(question, principal=principal)
        original = question if reading != question else ""
        hits = await self.search.search(
            reading, principal=principal, limit=candidates, keywords=original
        )
        if not hits:
            return []
        return await self._rerank(reading, hits, top_k=top_k)

    async def _rerank(
        self, reading: str, hits: list[ScoredChunk], *, top_k: int
    ) -> list[ScoredChunk]:
        """Rerank, or keep the search order if the reranker fails (a model server is down)."""
        metrics = _rerank_metrics()
        started = time.perf_counter()
        try:
            return await self.reranker.rerank(reading, hits, limit=top_k)
        except ProviderError as exc:
            metrics.fallbacks.add(1, {"error": exc.code})
            _log.warning("rerank.failed", error=exc.code, candidates=len(hits))
            return hits[:top_k]
        finally:
            metrics.duration.record(time.perf_counter() - started)


@dataclass(frozen=True, slots=True)
class VectorSearch:
    """Embed the question and search the configured vector store."""

    embedder: Embedder
    vector_store: VectorStore

    async def search(
        self,
        question: str,
        *,
        principal: Principal,
        limit: int,
        keywords: str = "",  # noqa: ARG002 - CandidateSearch protocol; no keyword search here
    ) -> list[ScoredChunk]:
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

    async def search(
        self, question: str, *, principal: Principal, limit: int, keywords: str = ""
    ) -> list[ScoredChunk]:
        """Return up to ``limit`` visible chunks, best fused rank first.

        Keyword search matches the words of ``question`` and of ``keywords``.
        """
        index = await self._current_index()
        if index is None:  # nothing ingested yet
            return []
        query = await self._timed("embed", self.embedder.embed_query(question))
        text = f"{question} {keywords}" if keywords else question
        hits = await self._timed(
            "qdrant", index.hybrid_search(query, text, principal=principal, limit=limit)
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
